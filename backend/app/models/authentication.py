"""v1.4 persistence only. No reverse navigation from business entities."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, Index, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import BYTEA, TIMESTAMP, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

from .common import UUIDPrimaryKey, reference
from .organization import Hotel, HotelMembership, User


class AuthSession(UUIDPrimaryKey, Base):
    __tablename__ = "auth_sessions"
    immutable_fields = ("user_id", "token_digest", "absolute_expires_at")

    user_id: Mapped[UUID] = mapped_column(PG_UUID)
    token_digest: Mapped[bytes] = mapped_column(BYTEA, deferred_raiseload=True)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    idle_expires_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    absolute_expires_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    revocation_reason: Mapped[str | None] = mapped_column(String(24))

    user: Mapped[User] = relationship(viewonly=True, lazy="raise")

    __table_args__ = (
        reference(["user_id"], ["users.id"]),
        UniqueConstraint("token_digest"),
        CheckConstraint("octet_length(token_digest) = 32", name="digest"),
        CheckConstraint("""
            isfinite(created_at) AND isfinite(absolute_expires_at)
            AND created_at <= last_seen_at AND last_seen_at < idle_expires_at
            AND idle_expires_at <= absolute_expires_at
            AND idle_expires_at <= last_seen_at + interval '30 minutes'
            AND absolute_expires_at = created_at + interval '8 hours'
        """, name="lifetime"),
        CheckConstraint("""
            (revoked_at IS NULL AND revocation_reason IS NULL)
            OR (revoked_at IS NOT NULL AND isfinite(revoked_at) AND revoked_at >= last_seen_at
                AND revocation_reason IS NOT NULL AND revocation_reason IN
                ('LOGOUT','LOGOUT_ALL','REPLACEMENT','CAPACITY','PASSWORD_CHANGE','PASSWORD_RESET',
                 'SUSPENSION','EMERGENCY','RESTORE'))
        """, name="revocation"),
        Index("ix_auth_sessions_user", "user_id", "created_at", "id",
              postgresql_where=text("revoked_at IS NULL")),
        Index("ix_auth_sessions_expiry", "idle_expires_at"),
    )


class AuthToken(UUIDPrimaryKey, Base):
    __tablename__ = "auth_tokens"
    immutable_fields = ("user_id", "purpose", "token_digest", "expires_at")

    user_id: Mapped[UUID] = mapped_column(PG_UUID)
    purpose: Mapped[str] = mapped_column(String(20))
    token_digest: Mapped[bytes] = mapped_column(BYTEA, deferred_raiseload=True)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))

    user: Mapped[User] = relationship(viewonly=True, lazy="raise")

    __table_args__ = (
        reference(["user_id"], ["users.id"]),
        UniqueConstraint("token_digest"),
        CheckConstraint("octet_length(token_digest) = 32", name="digest"),
        CheckConstraint("purpose IN ('ACTIVATION','PASSWORD_RESET','SUSPENDED_RESET')", name="purpose"),
        CheckConstraint(
            "isfinite(created_at) AND isfinite(expires_at) AND created_at < expires_at",
            name="expiry",
        ),
        CheckConstraint("""
            num_nonnulls(used_at, revoked_at) <= 1
            AND (used_at IS NULL OR (used_at >= created_at AND used_at < expires_at))
            AND (revoked_at IS NULL OR (isfinite(revoked_at) AND revoked_at >= created_at))
        """, name="terminal"),
        Index("uq_auth_tokens_outstanding", "user_id", "purpose", unique=True,
              postgresql_where=text("used_at IS NULL AND revoked_at IS NULL")),
        Index("ix_auth_tokens_expiry", "expires_at"),
    )


class AuthEvent(UUIDPrimaryKey, Base):
    __tablename__ = "auth_events"
    append_only = True

    occurred_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    request_id: Mapped[UUID] = mapped_column(PG_UUID)
    event_type: Mapped[str] = mapped_column(String(32))
    outcome: Mapped[str] = mapped_column(String(8))
    reason_code: Mapped[str | None] = mapped_column(String(32))
    subject_user_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    actor_user_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    operator_ref: Mapped[UUID | None] = mapped_column(PG_UUID)
    hotel_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    membership_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    lifecycle_order: Mapped[int | None] = mapped_column(BigInteger)

    subject_user: Mapped[User | None] = relationship(
        foreign_keys=[subject_user_id], viewonly=True, lazy="raise",
    )
    actor_user: Mapped[User | None] = relationship(
        foreign_keys=[actor_user_id], viewonly=True, lazy="raise",
    )
    hotel: Mapped[Hotel | None] = relationship(viewonly=True, lazy="raise")
    membership: Mapped[HotelMembership | None] = relationship(viewonly=True, lazy="raise")

    __table_args__ = (
        reference(["subject_user_id"], ["users.id"]),
        reference(["actor_user_id"], ["users.id"]),
        reference(["hotel_id"], ["hotels.id"]),
        reference(["hotel_id", "membership_id"], ["hotel_memberships.hotel_id", "hotel_memberships.id"]),
        CheckConstraint("isfinite(occurred_at)", name="time"),
        CheckConstraint("outcome IN ('SUCCESS','DENIAL','FAILURE')", name="outcome"),
        CheckConstraint("""
            reason_code IN ('INVALID_PROOF','INELIGIBLE','LIMIT','EXPIRED','REPLAY','CONFLICT',
                            'UNAVAILABLE','CAPACITY','COMPROMISE','PLANNED','EMERGENCY','RESTORE','REPLACEMENT')
        """, name="reason"),
        CheckConstraint("""
            (event_type IN ('MEMBERSHIP_CREATE','MEMBERSHIP_CLOSE','MEMBERSHIP_REPLACE',
                            'MEMBERSHIP_EMERGENCY','HOTEL_BOOTSTRAP','HOTEL_RECOVERY')
             AND hotel_id IS NOT NULL AND membership_id IS NOT NULL)
            OR (event_type NOT IN ('MEMBERSHIP_CREATE','MEMBERSHIP_CLOSE','MEMBERSHIP_REPLACE',
                                   'MEMBERSHIP_EMERGENCY','HOTEL_BOOTSTRAP','HOTEL_RECOVERY')
                AND hotel_id IS NULL AND membership_id IS NULL)
            OR (event_type = 'ENROLLMENT' AND hotel_id IS NOT NULL AND (
                (membership_id IS NULL AND reason_code IS NULL)
                OR (membership_id IS NOT NULL AND reason_code IS NOT DISTINCT FROM 'RESTORE')
            ))
        """, name="scope"),
        CheckConstraint("""
            CASE
                WHEN event_type IN ('LOGIN','THROTTLE','ACTIVATION','PASSWORD_RESET') THEN
                    operator_ref IS NULL AND actor_user_id IS NULL
                    AND (outcome <> 'SUCCESS' OR (subject_user_id IS NOT NULL AND event_type <> 'THROTTLE'))
                WHEN event_type IN ('LOGOUT','LOGOUT_ALL','PASSWORD_CHANGE','REHASH') THEN
                    actor_user_id IS NOT NULL AND subject_user_id IS NOT NULL
                    AND actor_user_id = subject_user_id AND operator_ref IS NULL
                WHEN event_type IN ('MEMBERSHIP_CREATE','MEMBERSHIP_CLOSE','MEMBERSHIP_REPLACE',
                                    'MEMBERSHIP_EMERGENCY') THEN
                    actor_user_id IS NOT NULL AND subject_user_id IS NOT NULL AND operator_ref IS NULL
                WHEN event_type = 'SESSION_REVOKE' THEN
                    subject_user_id IS NOT NULL AND num_nonnulls(operator_ref, actor_user_id) = 1
                WHEN event_type IN ('ACCOUNT_CREATE','ENROLLMENT','ACTIVATION_ISSUE','RESET_ISSUE',
                                    'SUSPENSION','RESTORATION','HOTEL_BOOTSTRAP','HOTEL_RECOVERY') THEN
                    operator_ref IS NOT NULL AND actor_user_id IS NULL AND subject_user_id IS NOT NULL
                ELSE false
            END
        """, name="attribution"),
        Index("ix_auth_events_subject", "subject_user_id", occurred_at.desc()),
        Index("ix_auth_events_time", "occurred_at"),
        Index("uq_auth_events_lifecycle", "subject_user_id", "lifecycle_order", unique=True,
              postgresql_where=text("lifecycle_order IS NOT NULL")),
    )
