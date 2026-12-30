"""Internal aggregate contracts. Team projections have no review or analysis fields."""

from datetime import date, datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictBool, UUID4, field_validator, model_validator

from app.models.enums import ComplaintStatus, ComplaintType, SeverityLevel

from ..schemas import Lookup


class ReportRequest(Lookup):
    period: Literal["today", "last_7", "last_30", "custom"] = "today"
    start: date | None = None
    end: date | None = None
    compare: StrictBool = False
    department_id: UUID4 | None = None
    category_id: UUID4 | None = None
    source_id: UUID4 | None = None
    severity: SeverityLevel | None = None
    complaint_type: ComplaintType | None = None
    status: ComplaintStatus | None = None
    sla_state: Literal["overdue", "unmeasured", "unavailable", "measured", "breached"] | None = None

    @field_validator("start", "end", mode="before")
    @classmethod
    def calendar_date(cls, value):
        if value is None or type(value) is date:
            return value
        if isinstance(value, str) and len(value) == 10 and value[4] == value[7] == "-":
            return date.fromisoformat(value)
        raise ValueError("Calendar date required")

    @model_validator(mode="after")
    def dates(self) -> Self:
        if self.period == "custom":
            if not self.start or not self.end or self.start > self.end:
                raise ValueError("Invalid range")
        elif self.start or self.end:
            raise ValueError("Unexpected range")
        return self


class Output(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Window(Output):
    first_day: date
    last_day: date
    start: datetime
    stop: datetime

    def contains(self, instant):
        return instant is not None and self.start <= instant < self.stop


class Rate(Output):
    numerator: int
    denominator: int
    excluded: int
    percent: float | None

    @classmethod
    def of(cls, numerator, denominator, total):
        return cls(numerator=numerator, denominator=denominator, excluded=total - denominator,
                   percent=100 * numerator / denominator if denominator else None)


class Outcomes(Output):
    compliance: Rate
    breach: Rate
    counts: dict[str, int]
    ever_breached: int


class Mean(Output):
    seconds: float | None
    count: int
    excluded: int


class Performance(Output):
    first_response: Mean
    staff_resolution: Mean
    approval_wait: Mean
    total_closure: Mean
    response_sla: Outcomes
    staff_sla: Outcomes
    resolutions: int
    reopenings: int
    reactivations: int
    cancellations: int
    transfers: int
    severity_changes: int
    reopened_tickets: Rate


class CriticalPerformance(Output):
    response: Outcomes
    action: Outcomes
    final: Outcomes
    original_final: Outcomes
    late_establishments: int
    revisions: int


class Workload(Output):
    by_status: dict[ComplaintStatus, int]
    actionable: int
    backlog: int
    unassigned: int
    department: dict[str, int]
    assignment: dict[str, int]
    outstanding_approval_seconds: dict[UUID, float]
    unavailable_waits: int
    response_overdue: int
    staff_overdue: int
    response_states: dict[str, int]
    staff_states: dict[str, int]
    response_ever_breached: int
    staff_ever_breached: int
    unavailable_ledgers: int
    critical_response_overdue: int
    provisional_actions: int
    missed_actions: int
    missing_deadlines: int
    late_establishments: int
    outstanding_final_breaches: int
    historical_final_breaches: int
    revised_deadlines: int


class Intake(Output):
    complaints: int
    by_day: dict[date, int]
    current_status: dict[ComplaintStatus, int]
    current_department: dict[str, int]
    current_category: dict[str, int]
    current_severity: dict[str, int]
    current_type: dict[str, int]


class Period(Output):
    window: Window
    intake: Intake
    performance: Performance
    critical: CriticalPerformance


class Reviews(Output):
    submitted: int
    by_source: dict[str, int]
    by_day: dict[date, int]
    analysis_status: dict[str, int]
    completed_without_valid_complaints: int
    confirmed_no_complaint: int
    cancelled_only: int


class Version(Output):
    layer: str
    model: str
    prompt: str
    policy: str
    provider_profile: Literal["synthetic_mock", "unknown"]
    executions: int
    completed: int
    failed: int
    mean_latency_ms: float | None


class Analysis(Output):
    attempts: int
    outcomes: dict[str, int]
    successful: int
    failed: int
    mean_completed_seconds: float | None
    layer_one: int
    layer_two: int
    escalation: Rate
    versions: tuple[Version, ...]
    predictions: int
    dispositions: dict[str, int]
    automatic_created: int
    human_acceptance: Rate
    human_rejection: Rate
    feedback_records: dict[str, int]
    correction: Rate
    department_correction: Rate
    severity_correction: Rate


class HotelPeriod(Period):
    reviews: Reviews
    complaints_by_source: dict[str, int]
    analysis: Analysis
    departments: dict[str, Performance]
    assignees: dict[str, Performance]


class Changes(Output):
    count_difference: dict[str, int]
    percent_change: dict[str, float | None]
    percentage_points: dict[str, float | None]


class Snapshot(Output):
    observed_at: datetime
    timezone: str
    workload: Workload


class TeamReport(Snapshot):
    department_id: UUID
    selected: Period


class HotelReport(Snapshot):
    review_status: dict[str, int]
    selected: HotelPeriod
    previous: HotelPeriod | None
    changes: Changes | None
