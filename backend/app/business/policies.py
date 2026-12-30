"""Decisions on current, database-resolved facts. Never bind these to request data."""

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from app.models.enums import ComplaintStatus


ACTIONABLE = (ComplaintStatus.OPEN, ComplaintStatus.IN_PROGRESS, ComplaintStatus.REOPENED)


class RoleCode(StrEnum):
    HOTEL_MANAGER = "HOTEL_MANAGER"
    DEPARTMENT_MANAGER = "DEPARTMENT_MANAGER"
    STAFF = "STAFF"
    RECEPTIONIST = "RECEPTIONIST"


@dataclass(frozen=True)
class Actor:
    user_id: UUID
    membership_id: UUID
    hotel_id: UUID
    department_id: UUID | None
    role: RoleCode

    def can_submit_review(self, *, with_complaints: bool) -> bool:
        if self.role == RoleCode.DEPARTMENT_MANAGER:
            return not with_complaints
        return self.role in (RoleCode.HOTEL_MANAGER, RoleCode.RECEPTIONIST)

    def can_read_original(self) -> bool:
        return self.role == RoleCode.HOTEL_MANAGER

    def can_add_complaint(self) -> bool:
        return self.role == RoleCode.HOTEL_MANAGER

    def eligible_assignee(self, hotel_id: UUID, department_id: UUID | None) -> bool:
        return (
            self.role in (RoleCode.DEPARTMENT_MANAGER, RoleCode.STAFF)
            and self.hotel_id == hotel_id
            and department_id is not None
            and self.department_id == department_id
        )


@dataclass(frozen=True)
class ComplaintScope:
    """Current assignment and route of a live complaint under a live review."""

    hotel_id: UUID
    department_id: UUID | None
    assigned_to: UUID | None
    status: ComplaintStatus

    def owns(self, actor: Actor) -> bool:
        return self.assigned_to == actor.membership_id and actor.eligible_assignee(
            self.hotel_id, self.department_id
        )

    def can_claim(self, actor: Actor) -> bool:
        return (
            self.assigned_to is None
            and self.status in ACTIONABLE
            and actor.eligible_assignee(self.hotel_id, self.department_id)
        )

    def can_supervise(self, actor: Actor) -> bool:
        if actor.role == RoleCode.HOTEL_MANAGER:
            return self.hotel_id == actor.hotel_id
        return actor.role == RoleCode.DEPARTMENT_MANAGER and actor.eligible_assignee(
            self.hotel_id, self.department_id
        )
