"""Shared column and constraint definitions for the HotelScope schema."""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, column, event, func, inspect, select
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PG_UUID
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapped, Mapper, declared_attr, mapped_column

from app.database import Base


def reference(local: list[str], remote: list[str]) -> ForeignKeyConstraint:
    """Keep the complete scoped tuple together, including for optional references."""
    return ForeignKeyConstraint(local, remote, ondelete="RESTRICT", onupdate="NO ACTION")


def nonblank(field: str, *, optional: bool = False) -> CheckConstraint:
    condition = f"{field} ~ '[^[:space:]]'"
    if optional:
        condition = f"{field} IS NULL OR {condition}"
    return CheckConstraint(condition, name=f"{field}_nonblank")


def code_check() -> CheckConstraint:
    return CheckConstraint(
        "code = upper(code) AND code !~ '^[[:space:]]|[[:space:]]$' AND code <> ''",
        name="code_format",
    )


class UUIDPrimaryKey:
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, default=uuid4, sort_order=-100)


def insert_timestamps(instant: datetime) -> dict[str, datetime]:
    """Bind a single post-lock database instant, also for bulk mappings and seeds."""
    if instant.utcoffset() is None:
        raise ValueError("An aware database timestamp is required")
    instant = instant.astimezone(timezone.utc)
    return {"created_at": instant, "updated_at": instant}


class Timestamps:
    restrict_timestamps = False

    # No independent insert defaults. Bulk inserts must supply insert_timestamps().
    @declared_attr
    def created_at(cls) -> Mapped[datetime]:
        return mapped_column(
            TIMESTAMP(timezone=True), sort_order=90, deferred_raiseload=cls.restrict_timestamps,
        )

    @declared_attr
    def updated_at(cls) -> Mapped[datetime]:
        return mapped_column(
            TIMESTAMP(timezone=True), sort_order=91, deferred_raiseload=cls.restrict_timestamps,
            onupdate=func.greatest(column("created_at"), column("updated_at"), func.clock_timestamp()),
        )


@event.listens_for(Timestamps, "before_insert", propagate=True)
def _stamp_insert(mapper: Mapper, connection: Connection, row: Timestamps) -> None:
    # A writer creating related events/deadlines can supply its captured instant.
    instant = row.created_at
    if instant is None:
        instant = connection.scalar(select(func.clock_timestamp(type_=TIMESTAMP(timezone=True))))
    if row.updated_at is not None and row.updated_at != instant:
        raise ValueError("Insert timestamps must match")
    values = insert_timestamps(instant)
    row.created_at = values["created_at"]
    row.updated_at = values["updated_at"]


@event.listens_for(Base, "before_update", propagate=True)
def _protect_identity(mapper: Mapper, connection: Connection, row: Base) -> None:
    # ORM flush guard. Future grants must also cover direct SQL and bulk writes.
    state = inspect(row)
    protected = ("id", "hotel_id", "review_id", "created_at", *getattr(row, "immutable_fields", ()))
    if getattr(row, "append_only", False):
        protected = mapper.column_attrs.keys()
    for key in protected:
        if key in state.attrs and state.attrs[key].history.has_changes():
            raise ValueError(f"{mapper.local_table.name}.{key} is immutable")
    if isinstance(row, Timestamps) and state.attrs.updated_at.history.has_changes():
        raise ValueError("updated_at is maintained by the update statement")
