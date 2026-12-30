from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import CheckConstraint, Index, Integer, SmallInteger, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

from . import enums
from .common import UUIDPrimaryKey, nonblank, reference

if TYPE_CHECKING:
    from .analysis import AnalysisIssue
    from .complaints import Complaint
    from .organization import Department, Hotel, HotelMembership


class ComplaintHistory(UUIDPrimaryKey, Base):
    __tablename__ = "complaint_history"
    append_only = True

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
    evidence_version: Mapped[int] = mapped_column(SmallInteger, server_default=text("2"))
    submitted_solution: Mapped[str | None] = mapped_column(Text)
    submission_event_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    decision: Mapped[str | None] = mapped_column(String(8))
    cancellation_code: Mapped[enums.CancellationCode | None] = mapped_column(enums.CANCELLATION_CODE)
    duplicate_of_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    interim_measure: Mapped[str | None] = mapped_column(Text)
    action_plan: Mapped[str | None] = mapped_column(Text)
    final_due_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    requested_department_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    classification_issue_id: Mapped[UUID | None] = mapped_column(PG_UUID)

    hotel: Mapped[Hotel] = relationship(viewonly=True)
    complaint: Mapped[Complaint] = relationship(
        foreign_keys=[hotel_id, complaint_id], viewonly=True,
    )
    duplicate_of: Mapped[Complaint | None] = relationship(
        foreign_keys=[hotel_id, duplicate_of_id], viewonly=True,
    )
    submission_event: Mapped[ComplaintHistory | None] = relationship(
        remote_side=lambda: [ComplaintHistory.hotel_id, ComplaintHistory.complaint_id,
                             ComplaintHistory.id],
        viewonly=True,
    )
    requested_department: Mapped[Department | None] = relationship(viewonly=True)
    classification_issue: Mapped[AnalysisIssue | None] = relationship(viewonly=True)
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
        UniqueConstraint("hotel_id", "complaint_id", "id"),
        reference(
            ["hotel_id", "complaint_id", "submission_event_id"],
            ["complaint_history.hotel_id", "complaint_history.complaint_id", "complaint_history.id"],
        ),
        reference(["hotel_id", "duplicate_of_id"], ["complaints.hotel_id", "complaints.id"]),
        reference(
            ["hotel_id", "requested_department_id"],
            ["departments.hotel_id", "departments.id"],
        ),
        reference(
            ["hotel_id", "complaint_id", "classification_issue_id"],
            ["analysis_issues.hotel_id", "analysis_issues.complaint_id", "analysis_issues.id"],
        ),
        Index(
            "uq_history_decision", "submission_event_id", unique=True,
            postgresql_where=text("submission_event_id IS NOT NULL"),
        ),
        UniqueConstraint("complaint_id", "event_number"),
        nonblank("reason", optional=True),
        nonblank("resolution_note", optional=True),
        CheckConstraint("event_number > 0", name="sequence"),
        CheckConstraint(
            "evidence_version = 2 OR (evidence_version = 1 "
            "AND event_type IN ('STATUS', 'ASSIGNMENT', 'CORRECTION', 'DELETED', 'RESTORED') "
            "AND submitted_solution IS NULL AND submission_event_id IS NULL AND decision IS NULL "
            "AND cancellation_code IS NULL AND duplicate_of_id IS NULL "
            "AND interim_measure IS NULL AND action_plan IS NULL AND final_due_at IS NULL "
            "AND requested_department_id IS NULL AND classification_issue_id IS NULL)",
            name="version",
        ),
        CheckConstraint(
            "CASE WHEN event_number = 1 THEN "
            "event_type = 'STATUS' AND previous_status IS NULL "
            "AND new_status IS NOT NULL AND new_status = 'OPEN' "
            "WHEN event_type = 'STATUS' THEN "
            "previous_status IS NOT NULL AND new_status IS NOT NULL AND ("
            "  (previous_status = 'OPEN' AND new_status IN ('IN_PROGRESS', 'CANCELLED')) "
            "  OR (previous_status = 'IN_PROGRESS' AND new_status IN ('RESOLVED', 'CANCELLED')) "
            "  OR (previous_status = 'RESOLVED' AND new_status = 'REOPENED') "
            "  OR (previous_status = 'REOPENED' AND new_status IN ('IN_PROGRESS', 'CANCELLED')) "
            "  OR (evidence_version = 2 AND ("
            "    (previous_status = 'IN_PROGRESS' AND new_status = 'PENDING_APPROVAL') "
            "    OR (previous_status = 'PENDING_APPROVAL' AND new_status IN ('RESOLVED', 'IN_PROGRESS')) "
            "    OR (previous_status = 'CANCELLED' AND new_status = 'OPEN')"
            "  ))"
            ") ELSE previous_status IS NULL AND new_status IS NULL END",
            name="transition",
        ),
        CheckConstraint(
            "CASE WHEN event_type = 'STATUS' AND new_status = 'RESOLVED' "
            "THEN evidence_version = 1 OR resolution_note IS NOT NULL "
            "ELSE resolution_note IS NULL END",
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
            "reason IS NOT NULL OR (event_type = 'STATUS' "
            "AND new_status IS NOT NULL AND new_status <> 'CANCELLED' "
            "AND (evidence_version = 1 OR (new_status <> 'REOPENED' "
            "AND previous_status IS DISTINCT FROM 'CANCELLED' "
            "AND (previous_status IS DISTINCT FROM 'PENDING_APPROVAL' OR new_status = 'RESOLVED'))))",
            name="reason_required",
        ),
        CheckConstraint(
            "CASE WHEN event_type = 'STATUS' AND new_status = 'PENDING_APPROVAL' "
            "THEN submitted_solution IS NOT NULL AND submitted_solution ~ '[^[:space:]]' "
            "ELSE submitted_solution IS NULL END",
            name="submission",
        ),
        CheckConstraint(
            "CASE WHEN event_type = 'STATUS' AND previous_status = 'PENDING_APPROVAL' "
            "THEN submission_event_id IS NOT NULL AND submission_event_id <> id "
            "AND decision IS NOT NULL AND new_status IS NOT NULL AND ("
            "  (new_status = 'RESOLVED' AND decision = 'APPROVE') "
            "  OR (new_status = 'IN_PROGRESS' AND decision IN ('REJECT', 'WITHDRAW'))"
            ") ELSE submission_event_id IS NULL AND decision IS NULL END",
            name="decision",
        ),
        CheckConstraint(
            "CASE WHEN evidence_version = 2 AND event_type = 'STATUS' AND new_status = 'CANCELLED' "
            "THEN cancellation_code IS NOT NULL AND "
            "  CASE WHEN cancellation_code = 'DUPLICATE' "
            "  THEN duplicate_of_id IS NOT NULL AND duplicate_of_id <> complaint_id "
            "  ELSE duplicate_of_id IS NULL END "
            "ELSE cancellation_code IS NULL AND duplicate_of_id IS NULL END",
            name="cancellation",
        ),
        CheckConstraint(
            "classification_issue_id IS NULL OR event_type = 'CLASSIFIED'",
            name="classification",
        ),
        CheckConstraint(
            "(event_type = 'TRANSFER_REQUEST') = (requested_department_id IS NOT NULL)",
            name="request",
        ),
        CheckConstraint(
            "CASE WHEN event_type = 'ACTION_PLAN' THEN "
            "interim_measure IS NOT NULL AND interim_measure ~ '[^[:space:]]' "
            "AND action_plan IS NOT NULL AND action_plan ~ '[^[:space:]]' "
            "ELSE interim_measure IS NULL AND action_plan IS NULL END",
            name="action",
        ),
        CheckConstraint(
            "CASE WHEN event_type = 'FINAL_DEADLINE' "
            "THEN final_due_at IS NOT NULL AND final_due_at > created_at "
            "ELSE final_due_at IS NULL END",
            name="deadline",
        ),
        CheckConstraint(
            "changed_by IS NOT NULL OR event_number = 1 "
            "OR (event_type = 'ASSIGNMENT' AND event_number = 2)",
            name="actor",
        ),
    )


class ComplaintAssignmentHistory(Base):
    __tablename__ = "complaint_assignment_history"
    append_only = True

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
