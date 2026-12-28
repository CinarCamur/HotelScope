"""Internal writers. The caller owns the hotel and review locks and the transaction."""

import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Complaint, ComplaintAssignmentHistory, ComplaintHistory, Department,
    HotelMembership, Notification, Role, User,
)
from app.models.enums import ComplaintEventType, ComplaintStatus, ComplaintType, SeverityLevel

from .errors import Conflict
from .policies import RoleCode

logger = logging.getLogger(__name__)


async def append_history(
    session: AsyncSession, complaint: Complaint, event: ComplaintHistory, *,
    actor_id: UUID, instant: datetime, expected_last: int,
    previous_assignment: tuple[UUID | None, UUID | None] | None = None,
) -> None:
    """Append under a locked (or freshly inserted) complaint, never lock history."""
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
    kind: str, recipients: set[UUID],
) -> None:
    if (event.hotel_id, event.complaint_id) != (complaint.hotel_id, complaint.id):
        raise ValueError("Mismatched event scope")
    if not recipients:
        logger.warning("No eligible manager for %s notification", kind)
        return

    await session.execute(
        insert(Notification).on_conflict_do_nothing(
            index_elements=["hotel_id", "recipient_membership_id", "kind", "history_event_id"],
            index_where=text("kind NOT IN ('MENTION', 'THRESHOLD')"),
        ),
        [dict(hotel_id=complaint.hotel_id, complaint_id=complaint.id,
              recipient_membership_id=recipient, kind=kind,
              history_event_id=event.id, created_at=event.created_at)
         for recipient in sorted(recipients)],
    )
