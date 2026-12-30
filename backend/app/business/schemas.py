"""Shared input validation, scoped lookups and explicit read projections."""

import re
from datetime import UTC, datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import (
    AfterValidator, AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, UUID4, ValidationError,
)

from app.models.enums import AnalysisStatus, ComplaintStatus

from .errors import InvalidInput


def nonblank(value: str) -> str:
    if not value.strip() or "\x00" in value:
        raise ValueError("Invalid text")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Invalid text") from None
    return value


Text = Annotated[str, AfterValidator(nonblank)]


def _timestamp(value):
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or ":" not in value or re.search(r"[.,]\d{7}", value):
        raise ValueError("Expected a timestamp with at most microsecond precision")
    return value


def _as_utc(value: datetime) -> datetime:
    try:
        instant = value.astimezone(UTC)
        if instant.astimezone(value.tzinfo).replace(tzinfo=None) != value.replace(tzinfo=None):
            raise ValueError("Nonexistent local time")
        return instant
    except OverflowError:
        raise ValueError("Timestamp out of range") from None


Timestamp = Annotated[AwareDatetime, BeforeValidator(_timestamp), AfterValidator(_as_utc)]


class DomainInput(BaseModel):
    # Internal callers may pass pre-built models, including unchecked copies.
    model_config = ConfigDict(
        extra="forbid", frozen=True, hide_input_in_errors=True, revalidate_instances="always",
    )


class Lookup(DomainInput):
    hotel_id: UUID4

    @classmethod
    def parse(cls, data: dict) -> Self:
        try:
            return cls.model_validate(data)
        except ValidationError:
            raise InvalidInput() from None


class ReviewLookup(Lookup):
    review_id: UUID4


class ComplaintLookup(Lookup):
    complaint_id: UUID4


class ReviewStatus(BaseModel, frozen=True):
    review_id: UUID
    analysis_status: AnalysisStatus


class OriginalReview(ReviewStatus):
    original_text: str = Field(repr=False)


class ComplaintSummary(BaseModel, frozen=True):
    complaint_id: UUID
    status: ComplaintStatus


class IntakeReceipt(ReviewStatus):
    complaints: tuple[ComplaintSummary, ...]


class ComplaintAccess(ComplaintSummary):
    is_owner: bool
    can_claim: bool
    can_supervise: bool
