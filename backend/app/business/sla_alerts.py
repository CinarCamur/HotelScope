"""SLA evidence reads and delivery inside the caller's transaction."""

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import case, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models import (
    Complaint, ComplaintAssignmentHistory, ComplaintHistory, HotelMembership, Notification, Role, SLAPolicy,
)
from app.models.enums import ComplaintStatus

from .errors import Conflict
from .events import _deliver, eligible_owners, managers
from .policies import ACTIONABLE, RoleCode
from .sla import Evaluation, calculate, reached_level

logger = logging.getLogger(__name__)


@dataclass
class Ledger:
    events: list
    policies: dict

    def evaluate(self, ticket, instant):
        return calculate(ticket, self.events, instant, live=True, policies=self.policies)


async def ledgers(session: AsyncSession, hotel_id: UUID, tickets: dict):
    """Batch authorized versions and their original policy IDs, including retired versions."""
    if not tickets:
        return {}
    h, assignment = ComplaintHistory, ComplaintAssignmentHistory
    proposal = aliased(h)
    versions = {key: getattr(row, "event_number", None) for key, row in tickets.items()}
    query = (
        select(h.hotel_id, h.complaint_id, h.id, h.event_number, h.event_type, h.evidence_version, h.created_at,
               h.previous_status, h.new_status, h.decision, h.submission_event_id, h.final_due_at,
               h.changed_by, Role.code.label("role"), HotelMembership.user_id,
               HotelMembership.department_id.label("actor_department"),
               HotelMembership.joined_at, HotelMembership.deactivated_at,
               assignment.id.label("detail_id"), assignment.previous_department_id,
               assignment.previous_assignee_id, assignment.new_department_id, assignment.new_assignee_id,
               h.resolution_note.is_not_distinct_from(proposal.submitted_solution).label("matches_proposal"),
               (h.previous_values - "title" - "description").label("previous_values"),
               (h.new_values - "title" - "description").label("new_values"))
        .select_from(h).outerjoin(h.actor).outerjoin(HotelMembership.role)
        .outerjoin(h.assignment).outerjoin(proposal, h.submission_event.of_type(proposal))
        .where(h.hotel_id == hotel_id, h.complaint_id.in_(versions))
        .order_by(h.complaint_id, h.event_number)
    )
    if all(number is not None for number in versions.values()):
        query = query.where(h.event_number <= case(versions, value=h.complaint_id))
    else:
        # Locked command snapshots cannot change between this read and the write.
        query = query.join(h.complaint).add_columns(
            h.resolution_note.is_not_distinct_from(Complaint.resolution_note).label("matches_resolution")
        )
    result = defaultdict(list)
    ids = {row.sla_policy_id for row in tickets.values() if row.sla_policy_id}
    for event in await session.execute(query):
        result[event.complaint_id].append(event)
        for fields in (event.previous_values, event.new_values):
            if fields and fields.get("sla_policy_id") is not None:
                try:
                    ids.add(UUID(str(fields["sla_policy_id"])))
                except ValueError:
                    # Parsing the event will reject just this ledger, not the page.
                    pass
    policies = {}
    if ids:
        policy = SLAPolicy
        rows = await session.execute(select(
            policy.id, policy.severity, policy.complaint_type,
            policy.response_time_minutes, policy.resolution_time_minutes,
        ).where(policy.hotel_id == hotel_id, policy.id.in_(ids)))
        policies = {row.id: row for row in rows}
    return {key: Ledger(result[key], policies) for key in tickets}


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
    deliver: bool = True, ledger: Ledger | None = None,
) -> Evaluation:
    """Caller holds hotel, review and complaint locks. No notification can grant access."""
    if ledger is None:
        ledger = (await ledgers(session, ticket.hotel_id, {ticket.id: ticket}))[ticket.id]
    result = ledger.evaluate(ticket, instant)
    if result.timing is None:
        logger.warning("SLA evidence unavailable for complaint %s", ticket.id)
        if strict:
            raise Conflict()
        return Evaluation(None)
    if not deliver or ticket.status not in (*ACTIONABLE, ComplaintStatus.PENDING_APPROVAL):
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
        sources = {event.id: event for event in ledger.events}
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
