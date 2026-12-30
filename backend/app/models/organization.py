from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CHAR,
    CheckConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

from .common import Timestamps, UUIDPrimaryKey, code_check, nonblank, reference

if TYPE_CHECKING:
    from .complaints import Complaint, ComplaintCategory, SLAPolicy
    from .reviews import Review


class User(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "users"
    # Ordinary entity and relationship loads must fit the runtime SELECT grant.
    restrict_timestamps = True

    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    email: Mapped[str] = mapped_column(String(254), deferred_raiseload=True)
    password_hash: Mapped[str] = mapped_column(Text, deferred_raiseload=True)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    last_login_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), deferred_raiseload=True,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), sort_order=92)
    deleted_by: Mapped[UUID | None] = mapped_column(PG_UUID, sort_order=92, deferred_raiseload=True)
    activated_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), sort_order=93, deferred_raiseload=True,
    )

    deleted_by_user: Mapped[User | None] = relationship(remote_side="User.id", viewonly=True)
    memberships: Mapped[list[HotelMembership]] = relationship(viewonly=True)

    __table_args__ = (
        reference(["deleted_by"], ["users.id"]),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        CheckConstraint("(deleted_at IS NULL) = (deleted_by IS NULL)", name="deletion"),
        CheckConstraint("deleted_at IS NULL OR NOT is_active", name="deleted_inactive"),
        nonblank("first_name"),
        nonblank("last_name"),
        nonblank("password_hash"),
        CheckConstraint(
            "activated_at IS NULL OR (isfinite(activated_at) AND activated_at >= created_at)",
            name="activation",
        ),
        CheckConstraint("email <> '' AND email !~ '[[:space:]]'", name="email_format"),
        Index("uq_users_email_ci", func.lower(email), unique=True),
    )


class Hotel(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "hotels"

    name: Mapped[str] = mapped_column(String(150))
    country_code: Mapped[str] = mapped_column(CHAR(2))
    city: Mapped[str] = mapped_column(String(100))
    address: Mapped[str | None] = mapped_column(Text)
    timezone: Mapped[str] = mapped_column(String(64))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    deleted_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), sort_order=92)
    deleted_by: Mapped[UUID | None] = mapped_column(PG_UUID, sort_order=92)
    working_language: Mapped[str | None] = mapped_column(String(35), sort_order=93)

    deleted_by_user: Mapped[User | None] = relationship(viewonly=True)
    departments: Mapped[list[Department]] = relationship(viewonly=True)
    memberships: Mapped[list[HotelMembership]] = relationship(viewonly=True)
    reviews: Mapped[list[Review]] = relationship(viewonly=True)
    sla_policies: Mapped[list[SLAPolicy]] = relationship(viewonly=True)

    __table_args__ = (
        reference(["deleted_by"], ["users.id"]),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        CheckConstraint("(deleted_at IS NULL) = (deleted_by IS NULL)", name="deletion"),
        CheckConstraint("deleted_at IS NULL OR NOT is_active", name="deleted_inactive"),
        CheckConstraint("country_code ~ '^[A-Z]{2}$'", name="country_code"),
        nonblank("name"),
        nonblank("city"),
        nonblank("timezone"),
        nonblank("working_language", optional=True),
    )


class Role(UUIDPrimaryKey, Base):
    __tablename__ = "roles"

    code: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        server_default=text("now()"),
    )

    memberships: Mapped[list[HotelMembership]] = relationship(viewonly=True)

    __table_args__ = (
        UniqueConstraint("code"),
        code_check(),
        nonblank("name"),
    )


class Department(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "departments"

    hotel_id: Mapped[UUID] = mapped_column(PG_UUID)
    name: Mapped[str] = mapped_column(String(100))
    code: Mapped[str] = mapped_column(String(50))
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    deleted_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), sort_order=92)
    deleted_by: Mapped[UUID | None] = mapped_column(PG_UUID, sort_order=92)

    hotel: Mapped[Hotel] = relationship(viewonly=True)
    deleted_by_user: Mapped[User | None] = relationship(viewonly=True)
    memberships: Mapped[list[HotelMembership]] = relationship(viewonly=True)
    categories: Mapped[list[ComplaintCategory]] = relationship(viewonly=True)
    complaints: Mapped[list[Complaint]] = relationship(viewonly=True)

    __table_args__ = (
        reference(["hotel_id"], ["hotels.id"]),
        reference(["deleted_by"], ["users.id"]),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        CheckConstraint("(deleted_at IS NULL) = (deleted_by IS NULL)", name="deletion"),
        CheckConstraint("deleted_at IS NULL OR NOT is_active", name="deleted_inactive"),
        UniqueConstraint("hotel_id", "id"),
        UniqueConstraint("hotel_id", "code"),
        code_check(),
        nonblank("name"),
    )


class HotelMembership(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "hotel_memberships"
    immutable_fields = ("user_id", "role_id", "department_id", "joined_at")

    hotel_id: Mapped[UUID] = mapped_column(PG_UUID)
    user_id: Mapped[UUID] = mapped_column(PG_UUID)
    role_id: Mapped[UUID] = mapped_column(PG_UUID)
    department_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    joined_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    deactivated_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))

    hotel: Mapped[Hotel] = relationship(viewonly=True)
    user: Mapped[User] = relationship(viewonly=True)
    role: Mapped[Role] = relationship(viewonly=True)
    department: Mapped[Department | None] = relationship(viewonly=True)

    __table_args__ = (
        reference(["hotel_id"], ["hotels.id"]),
        reference(["user_id"], ["users.id"]),
        reference(["role_id"], ["roles.id"]),
        reference(["hotel_id", "department_id"], ["departments.hotel_id", "departments.id"]),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        UniqueConstraint("hotel_id", "id"),
        UniqueConstraint("hotel_id", "department_id", "id"),
        CheckConstraint("is_active = (deactivated_at IS NULL)", name="active_state"),
        CheckConstraint("deactivated_at IS NULL OR deactivated_at >= joined_at", name="dates"),
        Index(
            "uq_membership_active", "user_id", "hotel_id", unique=True,
            postgresql_where=text("is_active"),
        ),
    )
