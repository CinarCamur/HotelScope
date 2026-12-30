"""Inputs and allowlisted results for scoped complaint work."""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime, BaseModel, Field, StrictBool, UUID4, model_validator,
)

from app.models.enums import ComplaintType, SeverityLevel

from .schemas import ComplaintLookup, ComplaintSummary, DomainInput, Lookup, Text
from .sla import Timing


class Change(ComplaintLookup):
    expected_event_number: int = Field(strict=True, ge=1)
    reason: Text = Field(repr=False)


class Assignment(Change):
    assigned_to: UUID4 | None


class Routing(Change):
    department_id: UUID4


class Classification(Change):
    department_id: UUID4 | None = None
    category_id: UUID4 | None = None
    severity: SeverityLevel | None = None
    complaint_type: ComplaintType | None = None
    confirm: StrictBool = False
    classification_issue_id: UUID4 | None = None
    reassess: StrictBool = False

    @model_validator(mode="after")
    def check_options(self) -> Self:
        if "department_id" in self.model_fields_set and self.department_id is None:
            raise ValueError("Select a department")
        if self.classification_issue_id is not None and not self.confirm:
            raise ValueError("A linked suggestion requires confirmation")
        return self


class ChangeReceipt(BaseModel, frozen=True):
    complaint_id: UUID
    event_number: int


class QueueCursor(DomainInput):
    created_at: AwareDatetime
    complaint_id: UUID4


class QueueLookup(Lookup):
    department_id: UUID4 | None = None
    assignment: Literal["all", "mine", "unassigned"] = "all"
    limit: int = Field(default=25, ge=1, le=100, strict=True)
    after: QueueCursor | None = None


class QueueItem(ComplaintSummary):
    sla: Timing | None
    event_number: int
    submission_event_id: UUID | None
    frozen: bool
    cleanup_required: bool
    first_response_at: datetime | None
    final_due_at: datetime | None
    created_at: datetime
    department_id: UUID | None
    department_code: str | None
    category_id: UUID | None
    category_code: str | None
    severity: SeverityLevel | None
    complaint_type: ComplaintType | None
    assigned_to: UUID | None
    confirmed: bool
    needs_confirmation: bool
    response_due_at: datetime | None
    due_at: datetime | None
    critical_improvement_response_base: datetime | None
    critical_improvement_action_due_at: datetime | None
    unmeasured_reason: Literal["INCOMPLETE", "NO_POLICY"] | None


class QueuePage(BaseModel, frozen=True):
    items: tuple[QueueItem, ...]
    next_cursor: QueueCursor | None


class Suggestion(BaseModel, frozen=True):
    issue_id: UUID
    department_id: UUID | None
    category_id: UUID | None
    severity: SeverityLevel | None
    complaint_type: ComplaintType | None


class ComplaintDetail(QueueItem):
    location: str | None = Field(repr=False)


class ManagerDetail(ComplaintDetail):
    suggestions: tuple[Suggestion, ...]


class HotelDetail(ManagerDetail):
    review_id: UUID
    title: str = Field(repr=False)
    description: str = Field(repr=False)
