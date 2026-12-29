"""Shared input validation, scoped lookups and explicit read projections."""

from typing import Annotated, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, UUID4, ValidationError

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
