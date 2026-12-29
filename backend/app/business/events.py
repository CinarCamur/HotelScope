"""Internal writers. The caller owns the hotel and review locks and the transaction."""

import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Complaint, ComplaintAssignmentHistory, ComplaintHistory, ComplaintMention, Department,
    HotelMembership, Notification, Role, User,
)
from app.models.enums import ComplaintEventType, ComplaintStatus, ComplaintType, SeverityLevel

from .errors import Conflict
from .policies import RoleCode

logger = logging.getLogger(__name__)


async def update_snapshot(
    session: AsyncSession, ticket: Complaint, instant: datetime, values: dict,
) -> Complaint:
    return await session.scalar(
        update(Complaint)
        .where(Complaint.hotel_id == ticket.hotel_id, Complaint.id == ticket.id)
        .values(**values, updated_at=func.greatest(Complaint.created_at, Complaint.updated_at, instant))
        .returning(Complaint).execution_options(populate_existing=True, synchronize_session=False)
    )


async def append_history(
    session: AsyncSession, complaint: Complaint, event: ComplaintHistory, *,
    actor_id: UUID | None, instant: datetime, expected_last: int,
    previous_assignment: tuple[UUID | None, UUID | None] | None = None,
) -> None:
    """Append under a locked (or freshly inserted) complaint, never lock history."""
    if actor_id is None and (complaint.created_by is not None or not (
        (expected_last == 0 and event.event_type == ComplaintEventType.STATUS
         and event.new_status == ComplaintStatus.OPEN)
        or (expected_last == 1 and event.event_type == ComplaintEventType.ASSIGNMENT
            and previous_assignment == (None, None) and complaint.department_id is not None
            and complaint.assigned_to is None)
    )):
        raise Conflict()
    last = (await session.execute(
        select(ComplaintHistory.event_number, ComplaintHistory.created_at)
        .where(ComplaintHistory.hotel_id == complaint.hotel_id,
               ComplaintHistory.complaint_id == complaint.id)
        .order_by(ComplaintHistory.event_number.desc()).limit(1)
    )).one_or_none()
    if (last.event_number if last else 0) != expected_last or (
        instant < (last.created_at if last else complaint.created_at)
    ):
        raise Conflict()
    if (event.event_type == ComplaintEventType.ASSIGNMENT) != (previous_assignment is not None):
        raise ValueError("Only assignment events require assignment detail")

    event.hotel_id = complaint.hotel_id
    event.complaint_id = complaint.id
    event.event_number = expected_last + 1
    event.changed_by = actor_id
    event.created_at = instant
    session.add(event)
    await session.flush()
    if previous_assignment is not None:
        session.add(ComplaintAssignmentHistory(
            id=event.id, hotel_id=complaint.hotel_id,
            previous_department_id=previous_assignment[0],
            previous_assignee_id=previous_assignment[1],
            new_department_id=complaint.department_id, new_assignee_id=complaint.assigned_to,
        ))
        await session.flush()


def active_members(hotel_id: UUID):
    """The caller holds the shared hotel lock against eligibility changes."""
    return (
        select(HotelMembership.id)
        .join(HotelMembership.user).join(HotelMembership.role)
        .outerjoin(HotelMembership.department)
        .where(HotelMembership.hotel_id == hotel_id, HotelMembership.is_active,
               User.is_active, User.deleted_at.is_(None))
    )


def eligible_owners(hotel_id: UUID, department_id: UUID):
    return active_members(hotel_id).where(
        Role.code.in_((RoleCode.STAFF, RoleCode.DEPARTMENT_MANAGER)),
        HotelMembership.department_id == department_id,
        Department.is_active, Department.deleted_at.is_(None),
    )


async def notify_owner(
    session: AsyncSession, complaint: Complaint, event: ComplaintHistory,
) -> None:
    if (event.event_type != ComplaintEventType.ASSIGNMENT or complaint.assigned_to is None
            or complaint.department_id is None):
        raise ValueError("Invalid assignment source")
    owner = await session.scalar(eligible_owners(complaint.hotel_id, complaint.department_id)
                                 .where(HotelMembership.id == complaint.assigned_to))
    if owner is None:
        raise Conflict()
    await _deliver(session, complaint, event, "ASSIGNED", {owner})


def critical_notice(event: ComplaintHistory) -> str | None:
    before, after = event.previous_values, event.new_values
    if after.get("severity") != SeverityLevel.CRITICAL:
        return None
    if before.get("severity") != SeverityLevel.CRITICAL:
        return "CRITICAL"
    if (before.get("complaint_type") != ComplaintType.IMPROVEMENT
            and after.get("complaint_type") == ComplaintType.IMPROVEMENT):
        return "IMPROVEMENT"
    return None


async def notify_managers(
    session: AsyncSession, complaint: Complaint, event: ComplaintHistory,
) -> None:
    """Deliver only immediate alerts applicable to the just-written event."""
    eligible = and_(
        Role.code == RoleCode.DEPARTMENT_MANAGER,
        HotelMembership.department_id == complaint.department_id,
        Department.is_active, Department.deleted_at.is_(None),
    )
    if event.event_type == ComplaintEventType.ASSIGNMENT and complaint.department_id is not None:
        kind = "ROUTED"
    elif event.event_type == ComplaintEventType.TRANSFER_REQUEST:
        kind = "TRANSFER_REQUESTED"
    else:
        if event.event_type == ComplaintEventType.CORRECTION:
            kind = critical_notice(event)
            if kind is None:
                return
        elif (event.event_type == ComplaintEventType.STATUS and event.event_number == 1
              and event.new_status == ComplaintStatus.OPEN
              and complaint.severity == SeverityLevel.CRITICAL):
            kind = "CRITICAL"
        else:
            raise ValueError("Unexpected manager notification source")
        eligible = or_(eligible, and_(
            Role.code == RoleCode.HOTEL_MANAGER, HotelMembership.department_id.is_(None),
        ))

    recipients = set(await session.scalars(active_members(complaint.hotel_id).where(eligible)))
    await _deliver(session, complaint, event, kind, recipients)


async def _deliver(
    session: AsyncSession, complaint: Complaint, event: ComplaintHistory,
    kind: str, recipients: set[UUID], *, instant: datetime | None = None,
) -> None:
    if (event.hotel_id, event.complaint_id) != (complaint.hotel_id, complaint.id):
        raise ValueError("Mismatched event scope")
    if not recipients:
        logger.warning("No eligible recipient for %s notification", kind)
        return

    await _insert_notices(
        session,
        [dict(hotel_id=complaint.hotel_id, complaint_id=complaint.id,
              recipient_membership_id=recipient, kind=kind,
              history_event_id=event.id, created_at=instant or event.created_at)
         for recipient in sorted(recipients)],
    )


async def notify_mentions(session: AsyncSession, links: list[ComplaintMention]) -> None:
    """Only newly validated and flushed links are delivery sources."""
    if links:
        await _insert_notices(session, [
            dict(hotel_id=link.hotel_id, complaint_id=link.complaint_id,
                 recipient_membership_id=link.mentioned_membership_id, kind="MENTION",
                 mention_id=link.id, created_at=link.created_at)
            for link in links
        ], mention=True)


async def _insert_notices(session: AsyncSession, rows: list[dict], *, mention=False) -> None:
    source = ["mention_id"] if mention else ["kind", "history_event_id"]
    predicate = "kind = 'MENTION'" if mention else "kind NOT IN ('MENTION', 'THRESHOLD')"
    await session.execute(
        insert(Notification).on_conflict_do_nothing(
            index_elements=["hotel_id", "recipient_membership_id", *source],
            index_where=text(predicate),
        ), rows,
    )


def managers(hotel_id, department_id):
    return active_members(hotel_id).where(or_(
        and_(Role.code == RoleCode.HOTEL_MANAGER, HotelMembership.department_id.is_(None)),
        and_(Role.code == RoleCode.DEPARTMENT_MANAGER, HotelMembership.department_id == department_id,
             Department.is_active, Department.deleted_at.is_(None)),
    ))


async def notify_pending(
    session: AsyncSession, ticket: Complaint, submission: ComplaintHistory,
    submitter_user: UUID, *, instant: datetime | None = None,
) -> None:
    """Eligibility changes can flag a frozen proposal without sending SUBMITTED again."""
    if submission.new_status != ComplaintStatus.PENDING_APPROVAL:
        raise ValueError("Expected a submission")
    rows = (await session.execute(
        managers(ticket.hotel_id, ticket.department_id).add_columns(Role.code, HotelMembership.user_id)
    )).all()
    reviewers = {member for member, _, user in rows if user != submitter_user}
    if instant is None:
        await _deliver(session, ticket, submission, "SUBMITTED", reviewers)
    disabled_owner = ticket.assigned_to is not None and not await session.scalar(
        eligible_owners(ticket.hotel_id, ticket.department_id).where(HotelMembership.id == ticket.assigned_to)
    )
    if disabled_owner or not reviewers:
        hotel = {member for member, role, _ in rows if role == RoleCode.HOTEL_MANAGER}
        await _deliver(session, ticket, submission, "FROZEN", hotel, instant=instant)


async def notify_decision(
    session: AsyncSession, ticket: Complaint, event: ComplaintHistory, submission: ComplaintHistory,
) -> None:
    if event.submission_event_id != submission.id:
        raise ValueError("Decision does not match submission")
    if event.decision == "WITHDRAW":
        previous = select(Notification.recipient_membership_id).where(
            Notification.hotel_id == ticket.hotel_id, Notification.complaint_id == ticket.id,
            Notification.kind == "SUBMITTED", Notification.history_event_id == submission.id,
        )
        recipients = managers(ticket.hotel_id, ticket.department_id).where(
            HotelMembership.id.in_(previous)
        )
        kind = "WITHDRAWN"
    else:
        readers = managers(ticket.hotel_id, ticket.department_id).union(
            eligible_owners(ticket.hotel_id, ticket.department_id)
        ).subquery()
        recipients = select(readers.c.id).where(readers.c.id == submission.changed_by)
        kind = {"APPROVE": "APPROVED", "REJECT": "REJECTED"}[event.decision]
    await _deliver(session, ticket, event, kind, set(await session.scalars(recipients)))


async def notify_return(
    session: AsyncSession, ticket: Complaint, event: ComplaintHistory,
) -> None:
    kind = {ComplaintStatus.REOPENED: "REOPENED", ComplaintStatus.OPEN: "REACTIVATED"}[
        event.new_status
    ]
    if ticket.assigned_to is not None:
        # Return commands have just repaired the owner under the same hotel lock.
        recipients = {ticket.assigned_to}
    else:
        rows = (await session.execute(
            managers(ticket.hotel_id, ticket.department_id).add_columns(Role.code)
        )).all()
        team = {member for member, role in rows if role == RoleCode.DEPARTMENT_MANAGER}
        recipients = team or {member for member, _ in rows}
    await _deliver(session, ticket, event, kind, recipients)
