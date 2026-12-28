"""Accepted human inputs and immutable manual complaint identity."""

import hashlib
import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Self
from uuid import UUID

from pydantic import (
    AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints,
    UUID4, field_validator, model_validator,
)

from app.models.enums import ComplaintType, SeverityLevel, StayStatus

from .errors import Conflict
from .policies import Actor
from .schemas import Lookup, ReviewLookup, Text, nonblank

Location = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120),
                     AfterValidator(nonblank)]


class ManualComplaint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    manual_request_key: UUID4
    title: Text = Field(max_length=200, repr=False)
    description: Text = Field(repr=False)
    department_id: UUID4 | None = None
    location: Location | None = Field(default=None, repr=False)
    category_id: UUID4 | None = None
    severity: SeverityLevel | None = None
    complaint_type: ComplaintType | None = None

    @model_validator(mode="after")
    def check_category(self) -> Self:
        if self.category_id is not None and self.department_id is None:
            raise ValueError("A category requires a department")
        return self


class SubmitReview(Lookup):
    model_config = ConfigDict(hide_input_in_errors=True)
    idempotency_key: UUID4
    source_id: UUID4
    original_text: Text = Field(repr=False)
    external_review_id: Text | None = Field(default=None, max_length=255, repr=False)
    stay_status: StayStatus = StayStatus.UNKNOWN
    rating: Decimal | None = Field(default=None, ge=0, le=999, allow_inf_nan=False)
    rating_scale: Annotated[int, Field(strict=True, ge=1, le=999)] | None = None
    # Support language, optional script, region and variants (e.g. zh-Hant-TW).
    language_code: str | None = Field(
        default=None, max_length=35,
        pattern=r"^[A-Za-z]{2,3}(-[A-Za-z]{4})?(-([A-Za-z]{2}|[0-9]{3}))?"
                r"(-([A-Za-z0-9]{5,8}|[0-9][A-Za-z0-9]{3}))*$",
    )
    reviewed_at: AwareDatetime | None = None
    complaints: tuple[ManualComplaint, ...] = ()

    @field_validator("reviewed_at", mode="before")
    @classmethod
    def require_timestamp(cls, value):
        if value is not None and not isinstance(value, (str, datetime)):
            raise ValueError("Expected an aware timestamp")
        if isinstance(value, str) and (":" not in value or re.search(r"[.,]\d{7}", value)):
            raise ValueError("Expected a timestamp with at most microsecond precision")
        return value

    @field_validator("reviewed_at")
    @classmethod
    def as_utc(cls, value):
        try:
            return value.astimezone(UTC) if value is not None else None
        except OverflowError:
            raise ValueError("Timestamp out of range") from None

    @model_validator(mode="after")
    def check_submission(self) -> Self:
        if (self.rating is None) != (self.rating_scale is None):
            raise ValueError("Incomplete rating")
        if self.rating is not None and (
            self.rating.as_tuple().exponent < -2 or self.rating > self.rating_scale
        ):
            raise ValueError("Invalid rating")
        if len({item.manual_request_key for item in self.complaints}) != len(self.complaints):
            raise ValueError("Repeated complaint key")
        return self


class AddComplaint(ReviewLookup):
    expected_complaint_ids: tuple[UUID4, ...]
    complaint: ManualComplaint


def fingerprint(
    item: ManualComplaint, actor: Actor, review_id: UUID, *, is_intake: bool, version: int,
) -> bytes:
    # Prediction acceptance belongs to guarded reconciliation. These manual
    # operations never carry an originating prediction.
    fields = [
        version, actor.hotel_id, review_id, actor.membership_id, is_intake,
        item.title, item.description, item.department_id, item.category_id, item.severity, None,
    ]
    if version == 2:
        fields.extend((item.location, item.complaint_type))
    elif version != 1 or item.location is not None or item.complaint_type is not None:
        raise Conflict()
    encoded = json.dumps(fields, default=str, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).digest()
