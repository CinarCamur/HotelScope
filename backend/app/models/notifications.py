"""Membership-scoped mention and inbox identities. No stored previews."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import CheckConstraint, Index, SmallInteger, String, UniqueConstraint, desc, text
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

from .common import UUIDPrimaryKey, reference

if TYPE_CHECKING:
    from .complaints import Complaint, ComplaintComment
    from .history import ComplaintHistory
    from .organization import Hotel, HotelMembership


class ComplaintMention(UUIDPrimaryKey, Base):
    __tablename__ = "complaint_mentions"
    immutable_fields = ("complaint_id", "comment_id", "mentioned_membership_id")

    hotel_id: Mapped[UUID] = mapped_column(PG_UUID)
    complaint_id: Mapped[UUID] = mapped_column(PG_UUID)
    comment_id: Mapped[UUID] = mapped_column(PG_UUID)
    mentioned_membership_id: Mapped[UUID] = mapped_column(PG_UUID)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    removed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))

    hotel: Mapped[Hotel] = relationship(viewonly=True)
    comment: Mapped[ComplaintComment] = relationship(viewonly=True)
    mentioned_membership: Mapped[HotelMembership] = relationship(viewonly=True)

    __table_args__ = (
        reference(["hotel_id"], ["hotels.id"]),
        reference(
            ["hotel_id", "complaint_id", "comment_id"],
            ["complaint_comments.hotel_id", "complaint_comments.complaint_id", "complaint_comments.id"],
        ),
        reference(
            ["hotel_id", "mentioned_membership_id"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
        ),
        UniqueConstraint(
            "hotel_id", "complaint_id", "mentioned_membership_id", "id",
            name="uq_complaint_mentions_hotel_id_complaint_id_member_id_id",
        ),
        CheckConstraint("removed_at IS NULL OR removed_at >= created_at", name="removal_time"),
        Index(
            "uq_mention_active", "comment_id", "mentioned_membership_id", unique=True,
            postgresql_where=text("removed_at IS NULL"),
        ),
    )


class Notification(UUIDPrimaryKey, Base):
    __tablename__ = "notifications"
    immutable_fields = (
        "recipient_membership_id", "complaint_id", "kind", "history_event_id", "mention_id",
        "clock", "threshold",
    )

    hotel_id: Mapped[UUID] = mapped_column(PG_UUID)
    recipient_membership_id: Mapped[UUID] = mapped_column(PG_UUID)
    complaint_id: Mapped[UUID] = mapped_column(PG_UUID)
    kind: Mapped[str] = mapped_column(String(32))
    history_event_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    mention_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    clock: Mapped[str | None] = mapped_column(String(16))
    threshold: Mapped[int | None] = mapped_column(SmallInteger)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    read_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))

    hotel: Mapped[Hotel] = relationship(viewonly=True)
    recipient: Mapped[HotelMembership] = relationship(viewonly=True)
    complaint: Mapped[Complaint] = relationship(viewonly=True)
    history_event: Mapped[ComplaintHistory | None] = relationship(viewonly=True)
    mention: Mapped[ComplaintMention | None] = relationship(viewonly=True)

    __table_args__ = (
        reference(["hotel_id"], ["hotels.id"]),
        reference(["hotel_id", "complaint_id"], ["complaints.hotel_id", "complaints.id"]),
        reference(
            ["hotel_id", "recipient_membership_id"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
        ),
        reference(
            ["hotel_id", "complaint_id", "history_event_id"],
            ["complaint_history.hotel_id", "complaint_history.complaint_id", "complaint_history.id"],
        ),
        reference(
            ["hotel_id", "complaint_id", "recipient_membership_id", "mention_id"],
            [
                "complaint_mentions.hotel_id", "complaint_mentions.complaint_id",
                "complaint_mentions.mentioned_membership_id", "complaint_mentions.id",
            ],
        ),
        CheckConstraint("read_at IS NULL OR read_at >= created_at", name="read_time"),
        CheckConstraint(
            "CASE WHEN kind = 'MENTION' THEN mention_id IS NOT NULL "
            "AND history_event_id IS NULL AND clock IS NULL AND threshold IS NULL "
            "WHEN kind = 'THRESHOLD' THEN history_event_id IS NOT NULL AND mention_id IS NULL "
            "AND clock IS NOT NULL AND clock = 'STAFF_RESOLUTION' "
            "AND threshold IS NOT NULL AND threshold IN (75, 90, 100, 150) "
            "ELSE kind IN ("
            "  'ASSIGNED', 'ROUTED', 'TRANSFER_REQUESTED', 'SUBMITTED', 'APPROVED', 'REJECTED', "
            "  'WITHDRAWN', 'REOPENED', 'REACTIVATED', 'CRITICAL', 'IMPROVEMENT', 'FROZEN', "
            "  'ACTION_MISSED', 'DEADLINE_REQUIRED', 'FINAL_MISSED'"
            ") AND history_event_id IS NOT NULL AND mention_id IS NULL "
            "AND clock IS NULL AND threshold IS NULL END",
            name="source_shape",
        ),
        Index(
            "uq_notice_event", "hotel_id", "recipient_membership_id", "kind", "history_event_id",
            unique=True, postgresql_where=text("kind NOT IN ('MENTION', 'THRESHOLD')"),
        ),
        Index(
            "uq_notice_mention", "hotel_id", "recipient_membership_id", "mention_id",
            unique=True, postgresql_where=text("kind = 'MENTION'"),
        ),
        Index(
            "uq_notice_threshold", "hotel_id", "complaint_id", "recipient_membership_id",
            "history_event_id", "clock", "threshold",
            unique=True, postgresql_where=text("kind = 'THRESHOLD'"),
        ),
        Index(
            "ix_notice_inbox", "hotel_id", "recipient_membership_id", desc("created_at"), desc("id"),
        ),
    )
