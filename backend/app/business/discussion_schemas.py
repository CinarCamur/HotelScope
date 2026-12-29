"""Internal notes and safe membership inbox projections."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, Field, UUID4

from .schemas import ComplaintLookup, DomainInput, Lookup, Text


def distinct(ids: tuple[UUID, ...]) -> tuple[UUID, ...]:
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate IDs")
    return ids


Identifiers = Annotated[tuple[UUID4, ...], Field(max_length=100), AfterValidator(distinct)]
PageSize = Annotated[int, Field(strict=True, ge=1, le=100)]


class NoteLookup(ComplaintLookup):
    comment_id: UUID4


class AddNote(ComplaintLookup):
    content: Text = Field(strict=True, repr=False)
    mentions: Identifiers = ()


class EditNote(NoteLookup):
    expected_updated_at: AwareDatetime
    expected_content: Text = Field(strict=True, repr=False)
    content: Text = Field(strict=True, repr=False)
    mentions: Identifiers


class NoteCursor(DomainInput):
    created_at: AwareDatetime
    comment_id: UUID4


class DiscussionLookup(ComplaintLookup):
    limit: PageSize = 25
    after: NoteCursor | None = None


class Note(BaseModel, frozen=True):
    comment_id: UUID
    author_id: UUID
    content: str = Field(repr=False)
    mentions: tuple[UUID, ...]
    created_at: datetime
    updated_at: datetime
    edited_at: datetime | None


class DiscussionPage(BaseModel, frozen=True):
    items: tuple[Note, ...]
    next_cursor: NoteCursor | None


class NoticeLookup(Lookup):
    notification_id: UUID4


class BatchRead(Lookup):
    notification_ids: Identifiers = Field(min_length=1)


class InboxCursor(DomainInput):
    created_at: AwareDatetime
    notification_id: UUID4


class InboxLookup(Lookup):
    state: Literal["all", "read", "unread"] = "all"
    limit: PageSize = 25
    after: InboxCursor | None = None


class Notice(BaseModel, frozen=True):
    notification_id: UUID
    kind: str
    complaint_id: UUID
    comment_id: UUID | None
    clock: str | None
    threshold: int | None
    created_at: datetime
    read_at: datetime | None


class InboxPage(BaseModel, frozen=True):
    items: tuple[Notice, ...]
    next_cursor: InboxCursor | None
