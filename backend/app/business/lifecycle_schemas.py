"""Operation-specific lifecycle inputs. The command determines the event shape."""

from typing import Self

from pydantic import AwareDatetime, Field, StrictBool, UUID4, model_validator

from app.models.enums import CancellationCode

from .schemas import ComplaintLookup, Lookup, Text


class Transition(ComplaintLookup):
    expected_event_number: int = Field(strict=True, ge=1)


class Solution(Transition):
    solution: Text = Field(repr=False)


class Decision(Transition):
    submission_event_id: UUID4


class ReturnDecision(Decision):
    reason: Text = Field(repr=False)


class Reasoned(Transition):
    reason: Text = Field(repr=False)


class Cancellation(Reasoned):
    cancellation_code: CancellationCode
    duplicate_of_id: UUID4 | None = None

    @model_validator(mode="after")
    def check_original(self) -> Self:
        duplicate = self.cancellation_code == CancellationCode.DUPLICATE
        if duplicate != (self.duplicate_of_id is not None) or self.duplicate_of_id == self.complaint_id:
            raise ValueError("Only a duplicate requires a distinct original")
        return self


class Deadline(Reasoned):
    final_due_at: AwareDatetime


class ActionPlan(Reasoned):
    interim_measure: Text = Field(repr=False)
    action_plan: Text = Field(repr=False)
    final_due_at: AwareDatetime | None = None


class Deactivation(Lookup):
    membership_id: UUID4
    emergency: StrictBool = False
    reason: Text = Field(repr=False)


class Retirement(Lookup):
    department_id: UUID4
