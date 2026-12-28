from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import BYTEA, TIMESTAMP, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

from . import enums
from .common import Timestamps, UUIDPrimaryKey, code_check, nonblank, reference

if TYPE_CHECKING:
    from .analysis import AnalysisIssue
    from .history import ComplaintHistory
    from .notifications import ComplaintMention, Notification
    from .organization import Department, Hotel, HotelMembership
    from .reviews import Review


class ComplaintCategory(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "complaint_categories"

    hotel_id: Mapped[UUID] = mapped_column(PG_UUID)
    department_id: Mapped[UUID] = mapped_column(PG_UUID)
    code: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))

    hotel: Mapped[Hotel] = relationship(viewonly=True)
    department: Mapped[Department] = relationship(viewonly=True)

    __table_args__ = (
        reference(["hotel_id"], ["hotels.id"]),
        reference(["hotel_id", "department_id"], ["departments.hotel_id", "departments.id"]),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        UniqueConstraint("hotel_id", "department_id", "id"),
        UniqueConstraint("hotel_id", "department_id", "code"),
        code_check(),
        nonblank("name"),
    )


# Scope zero keeps legacy severity-only references subject to MATCH SIMPLE.
POLICY_SCOPE = (
    "CAST(CASE WHEN complaint_type IS NULL THEN 0 "
    "WHEN complaint_type = 'OPERATIONAL' THEN 1 ELSE 2 END AS smallint)"
)


class SLAPolicy(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "sla_policies"
    immutable_fields = (
        "severity", "response_time_minutes", "resolution_time_minutes", "complaint_type",
        "policy_scope",
    )

    hotel_id: Mapped[UUID] = mapped_column(PG_UUID)
    severity: Mapped[enums.SeverityLevel] = mapped_column(enums.SEVERITY_LEVEL)
    response_time_minutes: Mapped[int] = mapped_column(Integer)
    resolution_time_minutes: Mapped[int] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    complaint_type: Mapped[enums.ComplaintType | None] = mapped_column(
        enums.COMPLAINT_TYPE, sort_order=93,
    )
    policy_scope: Mapped[int] = mapped_column(
        SmallInteger, Computed(POLICY_SCOPE, persisted=True), sort_order=94,
    )

    hotel: Mapped[Hotel] = relationship(viewonly=True)

    __table_args__ = (
        reference(["hotel_id"], ["hotels.id"]),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        UniqueConstraint("hotel_id", "policy_scope", "severity", "id"),
        CheckConstraint(
            "complaint_type IS DISTINCT FROM 'IMPROVEMENT' OR severity <> 'CRITICAL' "
            "OR (response_time_minutes = 5 AND resolution_time_minutes = 1440)",
            name="critical_improvement",
        ),
        CheckConstraint(
            "response_time_minutes > 0 AND resolution_time_minutes >= response_time_minutes",
            name="limits",
        ),
        Index(
            "uq_policy_active", "hotel_id", "policy_scope", "severity", unique=True,
            postgresql_where=text("is_active"),
        ),
    )


class Complaint(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "complaints"
    immutable_fields = (
        "created_by", "manual_request_key", "manual_request_hash", "is_intake",
        "location", "manual_request_version", "policy_scope",
    )

    hotel_id: Mapped[UUID] = mapped_column(PG_UUID)
    review_id: Mapped[UUID] = mapped_column(PG_UUID)
    created_by: Mapped[UUID | None] = mapped_column(PG_UUID)
    manual_request_key: Mapped[UUID | None] = mapped_column(PG_UUID)
    manual_request_hash: Mapped[bytes | None] = mapped_column(BYTEA)
    is_intake: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    department_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    category_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    severity: Mapped[enums.SeverityLevel | None] = mapped_column(enums.SEVERITY_LEVEL)
    status: Mapped[enums.ComplaintStatus] = mapped_column(
        enums.COMPLAINT_STATUS,
        server_default="OPEN",
    )
    assigned_to: Mapped[UUID | None] = mapped_column(PG_UUID)
    assigned_by: Mapped[UUID | None] = mapped_column(PG_UUID)
    assigned_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    resolution_note: Mapped[str | None] = mapped_column(Text)
    sla_policy_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    response_due_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    first_response_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    due_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), sort_order=92)
    deleted_by: Mapped[UUID | None] = mapped_column(PG_UUID, sort_order=92)
    complaint_type: Mapped[enums.ComplaintType | None] = mapped_column(
        enums.COMPLAINT_TYPE, sort_order=93,
    )
    location: Mapped[str | None] = mapped_column(String(120), sort_order=94)
    manual_request_version: Mapped[int | None] = mapped_column(SmallInteger, sort_order=95)
    policy_scope: Mapped[int] = mapped_column(
        SmallInteger, Computed(POLICY_SCOPE, persisted=True), sort_order=96,
    )

    hotel: Mapped[Hotel] = relationship(viewonly=True)
    review: Mapped[Review] = relationship(viewonly=True)
    creator: Mapped[HotelMembership | None] = relationship(
        foreign_keys=[hotel_id, created_by],
        viewonly=True,
    )
    department: Mapped[Department | None] = relationship(viewonly=True)
    category: Mapped[ComplaintCategory | None] = relationship(viewonly=True)
    assignee: Mapped[HotelMembership | None] = relationship(
        foreign_keys=[hotel_id, department_id, assigned_to],
        viewonly=True,
    )
    assigner: Mapped[HotelMembership | None] = relationship(
        foreign_keys=[hotel_id, assigned_by],
        viewonly=True,
    )
    sla_policy: Mapped[SLAPolicy | None] = relationship(viewonly=True)
    deleted_by_membership: Mapped[HotelMembership | None] = relationship(
        foreign_keys=[hotel_id, deleted_by],
        viewonly=True,
    )
    history: Mapped[list[ComplaintHistory]] = relationship(
        foreign_keys="[ComplaintHistory.hotel_id, ComplaintHistory.complaint_id]",
        viewonly=True,
        order_by="ComplaintHistory.event_number",
    )
    comments: Mapped[list[ComplaintComment]] = relationship(viewonly=True)
    predictions: Mapped[list[AnalysisIssue]] = relationship(viewonly=True)
    notifications: Mapped[list[Notification]] = relationship(viewonly=True)

    __table_args__ = (
        reference(["hotel_id"], ["hotels.id"]),
        reference(["hotel_id", "review_id"], ["reviews.hotel_id", "reviews.id"]),
        reference(
            ["hotel_id", "created_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
        ),
        reference(["hotel_id", "department_id"], ["departments.hotel_id", "departments.id"]),
        reference(
            ["hotel_id", "department_id", "category_id"],
            [
                "complaint_categories.hotel_id",
                "complaint_categories.department_id",
                "complaint_categories.id",
            ],
        ),
        reference(
            ["hotel_id", "department_id", "assigned_to"],
            [
                "hotel_memberships.hotel_id",
                "hotel_memberships.department_id",
                "hotel_memberships.id",
            ],
        ),
        reference(
            ["hotel_id", "assigned_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
        ),
        reference(
            ["hotel_id", "policy_scope", "severity", "sla_policy_id"],
            [
                "sla_policies.hotel_id", "sla_policies.policy_scope",
                "sla_policies.severity", "sla_policies.id",
            ],
        ),
        reference(
            ["hotel_id", "deleted_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
        ),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        CheckConstraint("(deleted_at IS NULL) = (deleted_by IS NULL)", name="deletion"),
        UniqueConstraint("hotel_id", "id"),
        UniqueConstraint("hotel_id", "review_id", "id"),
        UniqueConstraint("hotel_id", "manual_request_key"),
        nonblank("title"),
        nonblank("description"),
        nonblank("resolution_note", optional=True),
        nonblank("location", optional=True),
        CheckConstraint(
            "CASE WHEN created_by IS NULL THEN manual_request_version IS NULL "
            "ELSE manual_request_version IS NOT NULL AND manual_request_version IN (1, 2) END",
            name="request_version",
        ),
        CheckConstraint(
            "num_nonnulls(created_by, manual_request_key, manual_request_hash) IN (0, 3) "
            "AND (manual_request_hash IS NULL OR octet_length(manual_request_hash) = 32) "
            "AND (NOT is_intake OR created_by IS NOT NULL)",
            name="manual_request",
        ),
        CheckConstraint(
            "num_nonnulls(assigned_to, assigned_by, assigned_at) IN (0, 3)", name="assignment",
        ),
        CheckConstraint(
            "department_id IS NOT NULL OR (assigned_to IS NULL AND category_id IS NULL)",
            name="department_required",
        ),
        CheckConstraint(
            "(assigned_at IS NULL OR assigned_at >= created_at) "
            "AND (first_response_at IS NULL OR first_response_at >= created_at) "
            "AND (resolved_at IS NULL OR resolved_at >= created_at)",
            name="event_times",
        ),
        CheckConstraint(
            "(status = 'RESOLVED') = (resolved_at IS NOT NULL) "
            "AND (resolution_note IS NULL OR status = 'RESOLVED')",
            name="resolution",
        ),
        CheckConstraint(
            "num_nonnulls(sla_policy_id, response_due_at, due_at) IN (0, 3) "
            "AND (sla_policy_id IS NULL OR (severity IS NOT NULL "
            "AND created_at < response_due_at AND response_due_at <= due_at))",
            name="sla",
        ),
        Index("ix_complaints_hotel_status", "hotel_id", "status"),
        Index("ix_complaints_department_status", "department_id", "status"),
        Index("ix_complaints_assignee_status", "assigned_to", "status"),
        Index("ix_complaints_review", "review_id"),
        Index("ix_complaints_due", "hotel_id", "due_at"),
    )


class ComplaintComment(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "complaint_comments"
    immutable_fields = ("complaint_id", "author_id")

    hotel_id: Mapped[UUID] = mapped_column(PG_UUID)
    complaint_id: Mapped[UUID] = mapped_column(PG_UUID)
    author_id: Mapped[UUID] = mapped_column(PG_UUID)
    content: Mapped[str] = mapped_column(Text)
    deleted_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), sort_order=92)
    deleted_by: Mapped[UUID | None] = mapped_column(PG_UUID, sort_order=92)
    edited_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), sort_order=93)

    mentions: Mapped[list[ComplaintMention]] = relationship(viewonly=True)
    hotel: Mapped[Hotel] = relationship(viewonly=True)
    complaint: Mapped[Complaint] = relationship(viewonly=True)
    author: Mapped[HotelMembership] = relationship(
        foreign_keys=[hotel_id, author_id],
        viewonly=True,
    )
    deleted_by_membership: Mapped[HotelMembership | None] = relationship(
        foreign_keys=[hotel_id, deleted_by],
        viewonly=True,
    )

    __table_args__ = (
        reference(["hotel_id"], ["hotels.id"]),
        reference(["hotel_id", "complaint_id"], ["complaints.hotel_id", "complaints.id"]),
        reference(
            ["hotel_id", "author_id"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
        ),
        reference(
            ["hotel_id", "deleted_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
        ),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        CheckConstraint("(deleted_at IS NULL) = (deleted_by IS NULL)", name="deletion"),
        nonblank("content"),
        UniqueConstraint("hotel_id", "complaint_id", "id"),
        CheckConstraint(
            "edited_at IS NULL OR edited_at BETWEEN created_at AND updated_at",
            name="edit_time",
        ),
        Index("ix_complaint_comments_timeline", "complaint_id", "created_at", "id"),
    )
