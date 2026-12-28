from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import CheckConstraint, Integer, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

from . import enums
from .common import UUIDPrimaryKey, nonblank, reference

if TYPE_CHECKING:
    from .complaints import Complaint
    from .organization import Department, Hotel, HotelMembership


class ComplaintHistory(UUIDPrimaryKey, Base):
    __tablename__ = "complaint_history"

    hotel_id: Mapped[UUID] = mapped_column(PG_UUID)
    complaint_id: Mapped[UUID] = mapped_column(PG_UUID)
    event_number: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[enums.ComplaintEventType] = mapped_column(enums.COMPLAINT_EVENT_TYPE)
    previous_status: Mapped[enums.ComplaintStatus | None] = mapped_column(enums.COMPLAINT_STATUS)
    new_status: Mapped[enums.ComplaintStatus | None] = mapped_column(enums.COMPLAINT_STATUS)
    resolution_note: Mapped[str | None] = mapped_column(Text)
    previous_values: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))
    new_values: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))
    changed_by: Mapped[UUID | None] = mapped_column(PG_UUID)
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        server_default=text("clock_timestamp()"),
    )

    hotel: Mapped[Hotel] = relationship(viewonly=True)
    complaint: Mapped[Complaint] = relationship(viewonly=True)
    actor: Mapped[HotelMembership | None] = relationship(viewonly=True)

    assignment: Mapped[ComplaintAssignmentHistory | None] = relationship(
        primaryjoin=(
            "and_(ComplaintHistory.hotel_id == ComplaintAssignmentHistory.hotel_id, "
            "ComplaintHistory.id == foreign(ComplaintAssignmentHistory.id))"
        ),
        back_populates="event",
        uselist=False,
        cascade="",
        passive_deletes="all",
    )

    __table_args__ = (
        reference(["hotel_id"], ["hotels.id"]),
        reference(["hotel_id", "complaint_id"], ["complaints.hotel_id", "complaints.id"]),
        reference(
            ["hotel_id", "changed_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
        ),
        UniqueConstraint("hotel_id", "id"),
        UniqueConstraint("complaint_id", "event_number"),
        nonblank("reason", optional=True),
        nonblank("resolution_note", optional=True),
        CheckConstraint("event_number > 0", name="sequence"),
        CheckConstraint(
            "CASE WHEN event_number = 1 THEN "
            "event_type = 'STATUS' AND previous_status IS NULL "
            "AND new_status IS NOT NULL AND new_status = 'OPEN' "
            "WHEN event_type = 'STATUS' THEN "
            "previous_status IS NOT NULL AND new_status IS NOT NULL AND ("
            "  (previous_status = 'OPEN' AND new_status IN ('IN_PROGRESS', 'CANCELLED')) "
            "  OR (previous_status = 'IN_PROGRESS' AND new_status IN ('RESOLVED', 'CANCELLED')) "
            "  OR (previous_status = 'RESOLVED' AND new_status = 'REOPENED') "
            "  OR (previous_status = 'REOPENED' AND new_status IN ('IN_PROGRESS', 'CANCELLED'))"
            ") ELSE previous_status IS NULL AND new_status IS NULL END",
            name="transition",
        ),
        CheckConstraint(
            "resolution_note IS NULL OR (event_type = 'STATUS' AND new_status = 'RESOLVED')",
            name="resolution_note",
        ),
        CheckConstraint(
            "CASE WHEN event_type = 'CORRECTION' THEN "
            "previous_values IS NOT NULL AND new_values IS NOT NULL "
            "AND jsonb_typeof(previous_values) = 'object' AND jsonb_typeof(new_values) = 'object' "
            "AND previous_values <> '{}'::jsonb AND new_values <> '{}'::jsonb "
            "AND previous_values <> new_values "
            "ELSE previous_values IS NULL AND new_values IS NULL END",
            name="correction",
        ),
        CheckConstraint(
            "reason IS NOT NULL OR (event_type = 'STATUS' AND new_status <> 'CANCELLED')",
            name="reason_required",
        ),
        CheckConstraint(
            "changed_by IS NOT NULL OR event_number = 1 "
            "OR (event_type = 'ASSIGNMENT' AND event_number = 2)",
            name="actor",
        ),
    )


class ComplaintAssignmentHistory(Base):
    __tablename__ = "complaint_assignment_history"

    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True)
    hotel_id: Mapped[UUID] = mapped_column(PG_UUID)
    previous_department_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    new_department_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    previous_assignee_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    new_assignee_id: Mapped[UUID | None] = mapped_column(PG_UUID)

    hotel: Mapped[Hotel] = relationship(viewonly=True)
    previous_department: Mapped[Department | None] = relationship(
        foreign_keys=[hotel_id, previous_department_id],
        viewonly=True,
    )
    new_department: Mapped[Department | None] = relationship(
        foreign_keys=[hotel_id, new_department_id],
        viewonly=True,
    )
    previous_assignee: Mapped[HotelMembership | None] = relationship(
        foreign_keys=[hotel_id, previous_department_id, previous_assignee_id],
        viewonly=True,
    )
    new_assignee: Mapped[HotelMembership | None] = relationship(
        foreign_keys=[hotel_id, new_department_id, new_assignee_id],
        viewonly=True,
    )

    # Only the event UUID is synchronized. The caller must supply the hotel.
    event: Mapped[ComplaintHistory] = relationship(
        primaryjoin=(
            "and_(ComplaintHistory.hotel_id == ComplaintAssignmentHistory.hotel_id, "
            "ComplaintHistory.id == foreign(ComplaintAssignmentHistory.id))"
        ),
        back_populates="assignment",
        cascade="",
    )

    __table_args__ = (
        reference(["hotel_id", "id"], ["complaint_history.hotel_id", "complaint_history.id"]),
        reference(["hotel_id"], ["hotels.id"]),
        reference(
            ["hotel_id", "previous_department_id"],
            ["departments.hotel_id", "departments.id"],
        ),
        reference(["hotel_id", "new_department_id"], ["departments.hotel_id", "departments.id"]),
        reference(
            ["hotel_id", "previous_department_id", "previous_assignee_id"],
            [
                "hotel_memberships.hotel_id",
                "hotel_memberships.department_id",
                "hotel_memberships.id",
            ],
        ),
        reference(
            ["hotel_id", "new_department_id", "new_assignee_id"],
            [
                "hotel_memberships.hotel_id",
                "hotel_memberships.department_id",
                "hotel_memberships.id",
            ],
        ),
        CheckConstraint(
            "previous_assignee_id IS NULL OR previous_department_id IS NOT NULL",
            name="previous_department",
        ),
        CheckConstraint(
            "new_assignee_id IS NULL OR new_department_id IS NOT NULL",
            name="new_department",
        ),
        CheckConstraint(
            "ROW(previous_department_id, previous_assignee_id) IS DISTINCT FROM "
            "ROW(new_department_id, new_assignee_id)",
            name="pair_changed",
        ),
    )
