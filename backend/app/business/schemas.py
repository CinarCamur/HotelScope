"""Lookup inputs and explicit projections for the baseline read operations."""

from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, UUID4, ValidationError

from app.models.enums import AnalysisStatus, ComplaintStatus

from .errors import InvalidInput


class Lookup(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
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
