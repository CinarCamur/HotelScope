from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

from . import enums
from .common import UUIDPrimaryKey, nonblank, reference

if TYPE_CHECKING:
    from .complaints import Complaint, ComplaintCategory
    from .organization import Department, Hotel, HotelMembership
    from .reviews import Review


class AnalysisRun(UUIDPrimaryKey, Base):
    __tablename__ = "analysis_runs"
    immutable_fields = (
        "attempt_number",
        "trigger_type",
        "triggered_by",
        "started_at",
        "expires_at",
    )

    hotel_id: Mapped[UUID] = mapped_column(PG_UUID)
    review_id: Mapped[UUID] = mapped_column(PG_UUID)
    attempt_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[enums.AnalysisStatus] = mapped_column(
        enums.ANALYSIS_STATUS,
        server_default="PROCESSING",
    )
    trigger_type: Mapped[enums.TriggerType] = mapped_column(enums.TRIGGER_TYPE)
    triggered_by: Mapped[UUID | None] = mapped_column(PG_UUID)
    started_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(100))
    error_message: Mapped[str | None] = mapped_column(Text)
    manual_decision: Mapped[enums.ManualDecision | None] = mapped_column(enums.MANUAL_DECISION)
    reviewed_by: Mapped[UUID | None] = mapped_column(PG_UUID)
    reviewed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    review_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        server_default=text("now()"),
    )

    hotel: Mapped[Hotel] = relationship(viewonly=True)
    review: Mapped[Review] = relationship(viewonly=True)
    initiator: Mapped[HotelMembership | None] = relationship(
        foreign_keys=[hotel_id, triggered_by],
        viewonly=True,
    )
    reviewer: Mapped[HotelMembership | None] = relationship(
        foreign_keys=[hotel_id, reviewed_by],
        viewonly=True,
    )
    steps: Mapped[list[AnalysisStep]] = relationship(
        viewonly=True,
        order_by="AnalysisStep.step_number",
    )

    __table_args__ = (
        reference(["hotel_id"], ["hotels.id"]),
        reference(["hotel_id", "review_id"], ["reviews.hotel_id", "reviews.id"]),
        reference(
            ["hotel_id", "triggered_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
        ),
        reference(
            ["hotel_id", "reviewed_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
        ),
        UniqueConstraint("hotel_id", "review_id", "id"),
        UniqueConstraint("review_id", "attempt_number"),
        CheckConstraint("attempt_number > 0", name="attempt"),
        CheckConstraint("trigger_type <> 'MANUAL' OR triggered_by IS NOT NULL", name="initiator"),
        CheckConstraint("expires_at > started_at", name="expiry"),
        CheckConstraint("status <> 'PENDING'", name="status"),
        CheckConstraint(
            "(status = 'PROCESSING') = (completed_at IS NULL) "
            "AND (completed_at IS NULL OR completed_at >= started_at)",
            name="completion",
        ),
        CheckConstraint("(status = 'FAILED') = (error_code IS NOT NULL)", name="failure"),
        CheckConstraint("error_message IS NULL OR status = 'FAILED'", name="failure_message"),
        nonblank("error_code", optional=True),
        nonblank("error_message", optional=True),
        CheckConstraint(
            "num_nonnulls(manual_decision, reviewed_by, reviewed_at, review_reason) IN (0, 4) "
            "AND (reviewed_at IS NULL OR (completed_at IS NOT NULL "
            "AND reviewed_at >= completed_at))",
            name="manual_decision",
        ),
        nonblank("review_reason", optional=True),
        Index(
            "uq_run_active", "review_id", unique=True,
            postgresql_where=text("status = 'PROCESSING'"),
        ),
        Index("ix_runs_expiry", "expires_at", postgresql_where=text("status = 'PROCESSING'")),
    )


class AnalysisStep(UUIDPrimaryKey, Base):
    __tablename__ = "analysis_steps"
    immutable_fields = ("analysis_run_id", "step_number", "layer", "model_name", "prompt_version")

    hotel_id: Mapped[UUID] = mapped_column(PG_UUID)
    review_id: Mapped[UUID] = mapped_column(PG_UUID)
    analysis_run_id: Mapped[UUID] = mapped_column(PG_UUID)
    step_number: Mapped[int] = mapped_column(Integer)
    layer: Mapped[enums.AnalysisLayer] = mapped_column(enums.ANALYSIS_LAYER)
    model_name: Mapped[str] = mapped_column(String(100))
    prompt_version: Mapped[str] = mapped_column(String(50))
    status: Mapped[enums.StepStatus] = mapped_column(
        enums.STEP_STATUS,
        server_default="PROCESSING",
    )
    confidence_score: Mapped[Decimal | None] = mapped_column(Numeric)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    structured_result: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))
    error_code: Mapped[str | None] = mapped_column(String(100))
    completed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        server_default=text("now()"),
    )

    hotel: Mapped[Hotel] = relationship(viewonly=True)
    review: Mapped[Review] = relationship(viewonly=True)
    analysis_run: Mapped[AnalysisRun] = relationship(viewonly=True)
    issues: Mapped[list[AnalysisIssue]] = relationship(viewonly=True)
    feedback: Mapped[list[AIFeedback]] = relationship(viewonly=True)

    __table_args__ = (
        reference(["hotel_id"], ["hotels.id"]),
        reference(["hotel_id", "review_id"], ["reviews.hotel_id", "reviews.id"]),
        reference(
            ["hotel_id", "review_id", "analysis_run_id"],
            ["analysis_runs.hotel_id", "analysis_runs.review_id", "analysis_runs.id"],
        ),
        UniqueConstraint("hotel_id", "review_id", "id"),
        UniqueConstraint("analysis_run_id", "step_number"),
        CheckConstraint(
            "(step_number = 1 AND layer = 'DECISIONS_API') "
            "OR (step_number = 2 AND layer = 'REASONING_MODEL')",
            name="layer_order",
        ),
        nonblank("model_name"),
        nonblank("prompt_version"),
        CheckConstraint(
            "(input_tokens IS NULL OR input_tokens >= 0) "
            "AND (output_tokens IS NULL OR output_tokens >= 0) "
            "AND (duration_ms IS NULL OR duration_ms >= 0)",
            name="measurements",
        ),
        CheckConstraint(
            "confidence_score IS NULL OR (step_number = 1 AND confidence_score BETWEEN 0 AND 1)",
            name="confidence",
        ),
        CheckConstraint(
            "(status = 'PROCESSING') = (completed_at IS NULL) "
            "AND (completed_at IS NULL OR completed_at >= created_at)",
            name="completion",
        ),
        CheckConstraint("(status = 'FAILED') = (error_code IS NOT NULL)", name="failure"),
        nonblank("error_code", optional=True),
        CheckConstraint(
            "CASE WHEN status = 'COMPLETED' THEN structured_result IS NOT NULL "
            "AND jsonb_typeof(structured_result) = 'object' ELSE structured_result IS NULL END",
            name="result",
        ),
        Index(
            "uq_step_active", "analysis_run_id", unique=True,
            postgresql_where=text("status = 'PROCESSING'"),
        ),
    )


class AnalysisIssue(UUIDPrimaryKey, Base):
    __tablename__ = "analysis_issues"
    immutable_fields = (
        "analysis_step_id",
        "issue_key",
        "title",
        "description",
        "predicted_department_id",
        "predicted_severity",
        "predicted_category_id",
        "predicted_type",
    )

    hotel_id: Mapped[UUID] = mapped_column(PG_UUID)
    review_id: Mapped[UUID] = mapped_column(PG_UUID)
    analysis_step_id: Mapped[UUID] = mapped_column(PG_UUID)
    issue_key: Mapped[str] = mapped_column(String(100))
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    predicted_department_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    predicted_severity: Mapped[enums.SeverityLevel | None] = mapped_column(enums.SEVERITY_LEVEL)
    disposition: Mapped[enums.IssueDisposition] = mapped_column(
        enums.ISSUE_DISPOSITION,
        server_default="PENDING",
    )
    complaint_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    decided_by: Mapped[UUID | None] = mapped_column(PG_UUID)
    decided_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        server_default=text("now()"),
    )
    predicted_category_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    predicted_type: Mapped[enums.ComplaintType | None] = mapped_column(enums.COMPLAINT_TYPE)

    hotel: Mapped[Hotel] = relationship(viewonly=True)
    review: Mapped[Review] = relationship(viewonly=True)
    analysis_step: Mapped[AnalysisStep] = relationship(viewonly=True)
    predicted_department: Mapped[Department | None] = relationship(viewonly=True)
    predicted_category: Mapped[ComplaintCategory | None] = relationship(viewonly=True)
    complaint: Mapped[Complaint | None] = relationship(viewonly=True)
    decider: Mapped[HotelMembership | None] = relationship(viewonly=True)
    feedback: Mapped[list[AIFeedback]] = relationship(viewonly=True)

    __table_args__ = (
        reference(["hotel_id"], ["hotels.id"]),
        reference(["hotel_id", "review_id"], ["reviews.hotel_id", "reviews.id"]),
        reference(
            ["hotel_id", "review_id", "analysis_step_id"],
            ["analysis_steps.hotel_id", "analysis_steps.review_id", "analysis_steps.id"],
        ),
        reference(
            ["hotel_id", "predicted_department_id"],
            ["departments.hotel_id", "departments.id"],
        ),
        reference(
            ["hotel_id", "predicted_department_id", "predicted_category_id"],
            [
                "complaint_categories.hotel_id",
                "complaint_categories.department_id",
                "complaint_categories.id",
            ],
        ),
        CheckConstraint(
            "predicted_category_id IS NULL OR predicted_department_id IS NOT NULL",
            name="category_department",
        ),
        UniqueConstraint("hotel_id", "complaint_id", "id"),
        reference(
            ["hotel_id", "review_id", "complaint_id"],
            ["complaints.hotel_id", "complaints.review_id", "complaints.id"],
        ),
        reference(
            ["hotel_id", "decided_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
        ),
        UniqueConstraint("hotel_id", "review_id", "analysis_step_id", "id"),
        UniqueConstraint("analysis_step_id", "issue_key"),
        nonblank("issue_key"),
        nonblank("title"),
        nonblank("description"),
        nonblank("reason", optional=True),
        CheckConstraint(
            "(disposition IN ('CREATED', 'MATCHED')) = (complaint_id IS NOT NULL)",
            name="ticket",
        ),
        CheckConstraint(
            "(disposition = 'PENDING') = (decided_at IS NULL) "
            "AND (decided_at IS NULL OR decided_at >= created_at)",
            name="decision_time",
        ),
        CheckConstraint(
            "(decided_by IS NULL) = (reason IS NULL) AND ("
            "  (disposition = 'PENDING' AND decided_by IS NULL) "
            "  OR (disposition IN ('MATCHED', 'REJECTED') AND decided_by IS NOT NULL) "
            "  OR (disposition = 'CREATED' AND (decided_by IS NOT NULL "
            "      OR (predicted_department_id IS NOT NULL AND predicted_severity IS NOT NULL)))"
            ")",
            name="decision",
        ),
        Index(
            "uq_issue_origin", "complaint_id", unique=True,
            postgresql_where=text("disposition = 'CREATED'"),
        ),
        Index(
            "ix_issues_complaint", "complaint_id", postgresql_where=text("complaint_id IS NOT NULL")
        ),
    )


class AIFeedback(UUIDPrimaryKey, Base):
    __tablename__ = "ai_feedback"
    append_only = True

    hotel_id: Mapped[UUID] = mapped_column(PG_UUID)
    review_id: Mapped[UUID] = mapped_column(PG_UUID)
    analysis_step_id: Mapped[UUID] = mapped_column(PG_UUID)
    analysis_issue_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    complaint_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    reviewed_by: Mapped[UUID] = mapped_column(PG_UUID)
    feedback_type: Mapped[enums.FeedbackType] = mapped_column(enums.FEEDBACK_TYPE)
    corrected_department_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    corrected_severity: Mapped[enums.SeverityLevel | None] = mapped_column(enums.SEVERITY_LEVEL)
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        server_default=text("now()"),
    )

    hotel: Mapped[Hotel] = relationship(viewonly=True)
    review: Mapped[Review] = relationship(viewonly=True)
    analysis_step: Mapped[AnalysisStep] = relationship(viewonly=True)
    analysis_issue: Mapped[AnalysisIssue | None] = relationship(viewonly=True)
    complaint: Mapped[Complaint | None] = relationship(viewonly=True)
    reviewer: Mapped[HotelMembership] = relationship(viewonly=True)
    corrected_department: Mapped[Department | None] = relationship(viewonly=True)

    __table_args__ = (
        reference(["hotel_id"], ["hotels.id"]),
        reference(["hotel_id", "review_id"], ["reviews.hotel_id", "reviews.id"]),
        reference(
            ["hotel_id", "review_id", "analysis_step_id"],
            ["analysis_steps.hotel_id", "analysis_steps.review_id", "analysis_steps.id"],
        ),
        reference(
            ["hotel_id", "review_id", "analysis_step_id", "analysis_issue_id"],
            [
                "analysis_issues.hotel_id",
                "analysis_issues.review_id",
                "analysis_issues.analysis_step_id",
                "analysis_issues.id",
            ],
        ),
        reference(
            ["hotel_id", "review_id", "complaint_id"],
            ["complaints.hotel_id", "complaints.review_id", "complaints.id"],
        ),
        reference(
            ["hotel_id", "reviewed_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
        ),
        reference(
            ["hotel_id", "corrected_department_id"],
            ["departments.hotel_id", "departments.id"],
        ),
        nonblank("comment", optional=True),
        CheckConstraint(
            "CASE WHEN feedback_type = 'MISSED_COMPLAINT' THEN analysis_issue_id IS NULL "
            "WHEN feedback_type IN ('WRONG_DEPARTMENT', 'WRONG_SEVERITY', 'FALSE_POSITIVE') "
            "THEN analysis_issue_id IS NOT NULL ELSE true END",
            name="target",
        ),
        CheckConstraint(
            "feedback_type = 'MISSED_COMPLAINT' OR ("
            "  (feedback_type = 'WRONG_DEPARTMENT') = (corrected_department_id IS NOT NULL) "
            "  AND (feedback_type = 'WRONG_SEVERITY') = (corrected_severity IS NOT NULL)"
            ")",
            name="corrections",
        ),
        Index("ix_feedback_step", "analysis_step_id"),
    )
