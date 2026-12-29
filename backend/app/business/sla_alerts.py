"""SLA evidence reads and delivery inside the caller's transaction."""

import logging
from collections import defaultdict
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import case, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Complaint, ComplaintHistory, HotelMembership, Notification, Role
from app.models.enums import ComplaintStatus

from .errors import Conflict
from .events import _deliver, eligible_owners, managers
from .policies import ACTIONABLE, RoleCode
from .sla import Evaluation, calculate, reached_level

logger = logging.getLogger(__name__)


async def ledgers(session: AsyncSession, hotel_id: UUID, versions: dict):
    """Read only immutable timing evidence through the authorized snapshot's event number."""
    h = ComplaintHistory
    query = (
        select(h.hotel_id, h.complaint_id, h.id, h.event_number, h.event_type, h.evidence_version, h.created_at,
               h.previous_status, h.new_status, h.decision, h.submission_event_id, h.final_due_at,
               Role.code.label("role"),
               (h.previous_values - "title" - "description").label("previous_values"),
               (h.new_values - "title" - "description").label("new_values"))
        .select_from(h).outerjoin(h.actor).outerjoin(HotelMembership.role)
        .where(h.hotel_id == hotel_id, h.complaint_id.in_(versions))
        .order_by(h.complaint_id, h.event_number)
    )
    if all(number is not None for number in versions.values()):
        query = query.where(h.event_number <= case(versions, value=h.complaint_id))
    result = defaultdict(list)
    for event in await session.execute(query):
        result[event.complaint_id].append(event)
    return result


def thresholds(staff: timedelta, budget: timedelta, owner: set, team: set, hotel: set,
               *, completing: bool = False) -> dict[UUID, int]:
    highest = reached_level(staff, budget) or 0
    reached = {}
    for level, recipients in ((75, owner or team or hotel), (90, team or hotel),
                              (100, hotel), (150, hotel)):
        if level > highest or (level == 100 and completing and staff == budget):
            continue
        if not recipients:
            logger.warning("No eligible recipient for SLA threshold %s", level)
        for recipient in recipients:
            reached[recipient] = level
    return reached


async def _thresholds(session, ticket, source, instant, reached):
    if not reached:
        return
    previous = dict((await session.execute(
        select(Notification.recipient_membership_id, func.max(Notification.threshold))
        .where(Notification.hotel_id == ticket.hotel_id, Notification.complaint_id == ticket.id,
               Notification.kind == "THRESHOLD", Notification.history_event_id == source,
               Notification.clock == "STAFF_RESOLUTION")
        .group_by(Notification.recipient_membership_id)
    )).all())
    rows = [
        dict(hotel_id=ticket.hotel_id, complaint_id=ticket.id, recipient_membership_id=member,
             history_event_id=source, clock="STAFF_RESOLUTION", threshold=level,
             kind="THRESHOLD", created_at=instant)
        for member, level in sorted(reached.items()) if previous.get(member, 0) < level
    ]
    if rows:
        await session.execute(insert(Notification).on_conflict_do_nothing(
            index_elements=["hotel_id", "complaint_id", "recipient_membership_id",
                            "history_event_id", "clock", "threshold"],
            index_where=text("kind = 'THRESHOLD'"),
        ), rows)


async def evaluate_locked(
    session: AsyncSession, ticket: Complaint, instant: datetime, *,
    completing: bool = False, strict: bool = True, outgoing_staff_only: bool = False,
) -> Evaluation:
    """Caller holds hotel, review and complaint locks. No notification can grant access."""
    history = (await ledgers(session, ticket.hotel_id, {ticket.id: None}))[ticket.id]
    result = calculate(ticket, history, instant)
    if not history or history[-1].created_at > instant or result.timing is None:
        if strict:
            raise Conflict()
        return Evaluation(None)
    if ticket.status not in (*ACTIONABLE, ComplaintStatus.PENDING_APPROVAL):
        return result
    timing = result.timing
    critical = timing.critical
    alerts = []
    if critical and not outgoing_staff_only:
        if critical.action_missed:
            alerts.append(("ACTION_MISSED", result.critical_id))
        if critical.deadline_missing:
            alerts.append(("DEADLINE_REQUIRED", result.critical_id))
        if critical.final_outcome == "OVERDUE":
            alerts.append(("FINAL_MISSED", result.deadline_id))

    remaining = timing.resolution.remaining
    warn = ticket.status in ACTIONABLE and (timing.staff_threshold or 0) >= 75
    if not alerts and not warn:
        return result

    recipients = (await session.execute(
        managers(ticket.hotel_id, ticket.department_id).add_columns(Role.code)
    )).all()
    hotel = {member for member, role in recipients if role == RoleCode.HOTEL_MANAGER}
    if alerts:
        sources = {event.id: event for event in history}
        for kind, source in alerts:
            await _deliver(session, ticket, sources[source], kind, hotel, instant=instant)
    if warn:
        team = {member for member, role in recipients if role == RoleCode.DEPARTMENT_MANAGER}
        owner = set()
        if ticket.assigned_to:
            owner = set(await session.scalars(
                eligible_owners(ticket.hotel_id, ticket.department_id)
                .where(HotelMembership.id == ticket.assigned_to)
            ))
        levels = thresholds(timing.staff, timing.staff + remaining, owner, team, hotel,
                            completing=completing)
        await _thresholds(session, ticket, result.assessment_id, instant, levels)
    return result
