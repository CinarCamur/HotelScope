from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    desc,
    text,
)
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

from . import enums
from .common import Timestamps, UUIDPrimaryKey, code_check, nonblank, reference

if TYPE_CHECKING:
    from .analysis import AnalysisRun
    from .complaints import Complaint
    from .organization import Hotel, HotelMembership


class ReviewSource(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "review_sources"

    code: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(100))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))

    reviews: Mapped[list[Review]] = relationship(viewonly=True)

    __table_args__ = (
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        UniqueConstraint("code"),
        code_check(),
        nonblank("name"),
    )


class Review(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "reviews"
    immutable_fields = (
        "source_id",
        "external_review_id",
        "idempotency_key",
        "original_text",
        "rating",
        "rating_scale",
        "language_code",
        "reviewed_at",
        "created_by",
        "stay_status",
    )

    hotel_id: Mapped[UUID] = mapped_column(PG_UUID)
    source_id: Mapped[UUID] = mapped_column(PG_UUID)
    external_review_id: Mapped[str | None] = mapped_column(String(255))
    idempotency_key: Mapped[UUID] = mapped_column(PG_UUID)
    original_text: Mapped[str] = mapped_column(Text)
    rating: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    rating_scale: Mapped[int | None] = mapped_column(SmallInteger)
    language_code: Mapped[str | None] = mapped_column(String(35))
    analysis_status: Mapped[enums.AnalysisStatus] = mapped_column(
        enums.ANALYSIS_STATUS,
        server_default="PENDING",
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    created_by: Mapped[UUID] = mapped_column(PG_UUID)
    deleted_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), sort_order=92)
    deleted_by: Mapped[UUID | None] = mapped_column(PG_UUID, sort_order=92)
    stay_status: Mapped[enums.StayStatus] = mapped_column(
        enums.STAY_STATUS, server_default="UNKNOWN", sort_order=93,
    )

    hotel: Mapped[Hotel] = relationship(viewonly=True)
    source: Mapped[ReviewSource] = relationship(viewonly=True)
    creator: Mapped[HotelMembership] = relationship(
        foreign_keys=[hotel_id, created_by],
        viewonly=True,
    )
    deleted_by_membership: Mapped[HotelMembership | None] = relationship(
        foreign_keys=[hotel_id, deleted_by],
        viewonly=True,
    )
    complaints: Mapped[list[Complaint]] = relationship(viewonly=True)
    analysis_runs: Mapped[list[AnalysisRun]] = relationship(
        viewonly=True,
        order_by="AnalysisRun.attempt_number",
    )

    __table_args__ = (
        reference(["hotel_id"], ["hotels.id"]),
        reference(["source_id"], ["review_sources.id"]),
        reference(
            ["hotel_id", "created_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
        ),
        reference(
            ["hotel_id", "deleted_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
        ),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        CheckConstraint("(deleted_at IS NULL) = (deleted_by IS NULL)", name="deletion"),
        UniqueConstraint("hotel_id", "id"),
        UniqueConstraint("hotel_id", "source_id", "external_review_id"),
        UniqueConstraint("hotel_id", "idempotency_key"),
        nonblank("original_text"),
        nonblank("external_review_id", optional=True),
        nonblank("language_code", optional=True),
        CheckConstraint(
            "num_nonnulls(rating, rating_scale) IN (0, 2) AND "
            "(rating IS NULL OR (rating_scale BETWEEN 1 AND 999 "
            "AND rating BETWEEN 0 AND rating_scale))",
            name="rating_range",
        ),
        Index("ix_reviews_recent", "hotel_id", desc("created_at")),
        Index("ix_reviews_analysis_queue", "hotel_id", "analysis_status"),
    )
