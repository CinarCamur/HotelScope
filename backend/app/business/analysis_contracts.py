"""Untrusted provider boundary and pure, versioned backend routing."""

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Annotated, Literal, Protocol, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from app.models.enums import AnalysisLayer, SeverityLevel

from .schemas import DomainInput

# Synthetic examples only. Never treat a successful substitution as clearance to export.
_IDENTIFIERS = re.compile(
    r"[\w.+-]+@[\w.-]+\.\w+|(?:room|oda|booking|reservation|passport|phone)\s*[:#-]?\s*[\w-]*\d[\w-]*"
    r"|\+?\d(?:[\s().-]*\d){5,}|\d+", re.I,
)


def mask(text: str) -> str:
    seen = {}

    def replace(match):
        return seen.setdefault(match[0].casefold(), f"[PRIVATE_{len(seen) + 1}]")

    return _IDENTIFIERS.sub(replace, text)


def measurement(value):
    if isinstance(value, bool) or not isinstance(value, (str, Decimal, int, float)):
        raise ValueError("Invalid measurement")
    if isinstance(value, Decimal):
        if not value.is_finite() or abs(value.as_tuple().exponent) > 30:
            raise ValueError("Invalid decimal")
        return value
    if not re.fullmatch(r"[01](?:\.\d{1,30})?", str(value)):
        raise ValueError("Expected a finite unit measurement")
    return Decimal(str(value))


Unit = Annotated[Decimal, Field(ge=0, le=1), BeforeValidator(measurement)]
Code = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{0,49}$")]
Failure = Literal["TIMEOUT", "UNAVAILABLE", "EXPIRED", "REFUSED", "INVALID_RESULT"]


class Policy(DomainInput):
    """Illustrative fixture settings only. Version any replacement as a unit."""
    version: Code = "MOCK_V1"
    mapping: Code = "QUARTILES_V1"
    choice_min: Unit = Decimal("0.90")
    single_max: Unit = Decimal("0.2")
    multiple_min: Unit = Decimal("0.8")
    severity_cuts: tuple[Unit, Unit, Unit] = (Decimal("0.25"), Decimal("0.5"), Decimal("0.75"))
    attempt_seconds: int = Field(default=60, strict=True, ge=1, le=86400)
    call_seconds: int = Field(default=10, strict=True, ge=1, le=86400)
    retry_delay: int = Field(default=5, strict=True, ge=0, le=86400)
    retry_limit: int = Field(default=2, strict=True, ge=0, le=100)
    retryable: frozenset[Literal["TIMEOUT", "UNAVAILABLE", "EXPIRED"]] = frozenset(
        {"TIMEOUT", "UNAVAILABLE", "EXPIRED"}
    )
    decisions_model: Code = "MOCK_DECISIONS"
    reasoning_model: Code = "MOCK_REASONING"
    prompt: Code = "MOCK_PROMPT_V1"

    @model_validator(mode="after")
    def ordered(self) -> Self:
        a, b, c = self.severity_cuts
        if self.single_max >= self.multiple_min or not 0 < a < b < c < 1:
            raise ValueError("Invalid cutoffs")
        return self


@dataclass(frozen=True)
class Request:
    layer: AnalysisLayer
    model: str
    prompt: str
    language: str | None
    text: str = field(repr=False)
    departments: tuple[str, ...]
    categories: tuple[tuple[str, str], ...]

    @property
    def questions(self):
        return ("Choice", "Predicate", "Score") if self.layer == AnalysisLayer.DECISIONS_API else ()


class Provider(Protocol):
    async def analyze(self, request: Request) -> dict: ...


class Refusal(Exception):
    pass


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True,
                              revalidate_instances="always", strict=True)


class Choice(Payload):
    code: Code
    confidence: Unit


class Predicate(Payload):
    signal: Literal["SINGLE", "MULTIPLE", "AMBIGUOUS"]
    score: Unit | None = None


class Decisions(Payload):
    choice: Choice
    predicate: Predicate
    score: Unit | None


# An allowlist keeps free provider prose and identifiers out of downstream views.
# Separate actionable topics, never a text comparison or a cross-run identity.
TOPICS = {
    "LINEN": ("HOUSEKEEPING", "Replace dirty linen"),
    "AC": ("MAINTENANCE", "Repair air conditioning"),
    "LEAK": ("MAINTENANCE", "Repair leaking shower"),
    "WIFI": ("IT", "Investigate Wi-Fi disconnections"),
}


class Prediction(Payload):
    topic: Literal["LINEN", "AC", "LEAK", "WIFI", "GENERAL"]
    department: Code | None
    severity: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"] | None
    category: Code | None = None
    complaint_type: Literal["OPERATIONAL", "IMPROVEMENT"] | None = None

    @model_validator(mode="after")
    def compatible(self) -> Self:
        if self.category and not self.department:
            raise ValueError("Missing category department")
        if self.topic in TOPICS and self.department and TOPICS[self.topic][0] != self.department:
            raise ValueError("Conflicting route")
        return self


class Reasoning(Payload):
    outcome: Literal["ISSUES", "NO_COMPLAINT", "UNCERTAIN"]
    issues: list[Prediction] = Field(max_length=50)
    translation_uncertain: bool

    @model_validator(mode="after")
    def coherent(self) -> Self:
        if self.outcome == "ISSUES" and (not self.issues or any(
            not issue.department or not issue.severity for issue in self.issues
        )):
            raise ValueError("Incomplete issues")
        if self.outcome == "NO_COMPLAINT" and self.issues:
            raise ValueError("Unexpected issues")
        return self


class Evidence(DomainInput):
    schema_version: Literal[1] = 1
    policy_version: Code
    layer: AnalysisLayer
    outcome: Literal["ISSUES", "ESCALATE", "UNCERTAIN", "NO_COMPLAINT"]
    reason_codes: tuple[Code, ...]
    issue_keys: tuple[str, ...]

    @model_validator(mode="after")
    def check_keys(self) -> Self:
        if len(set(self.issue_keys)) != len(self.issue_keys) or (
            self.outcome == "ISSUES" and not self.issue_keys
        ) or (self.outcome in ("ESCALATE", "NO_COMPLAINT") and self.issue_keys):
            raise ValueError("Invalid result keys")
        return self


class DecisionsEvidence(Evidence):
    layer: Literal[AnalysisLayer.DECISIONS_API]
    outcome: Literal["ISSUES", "ESCALATE", "NO_COMPLAINT"]
    choice: Code
    choice_confidence: Unit
    predicate: Literal["SINGLE", "MULTIPLE", "AMBIGUOUS"]
    predicate_score: Unit | None
    severity_score: Unit | None
    thresholds: dict[str, Unit]
    severity_mapping_version: Code
    severity_cuts: tuple[Unit, Unit, Unit]
    requires_escalation: bool

    @model_validator(mode="after")
    def check_routing(self) -> Self:
        if self.requires_escalation != (self.outcome == "ESCALATE") or (
            self.requires_escalation and not self.reason_codes
        ) or set(self.thresholds) != {"choice_min", "single_max", "multiple_min"}:
            raise ValueError("Inconsistent routing evidence")
        if self.outcome == "ISSUES" and (self.severity_score is None or len(self.issue_keys) != 1):
            raise ValueError("Missing single issue evidence")
        return self


class ReasoningEvidence(Evidence):
    layer: Literal[AnalysisLayer.REASONING_MODEL]
    outcome: Literal["ISSUES", "NO_COMPLAINT", "UNCERTAIN"]
    translation_uncertain: bool


@dataclass(frozen=True)
class Result:
    outcome: str
    predictions: tuple[Prediction, ...]
    details: dict
    reasons: tuple[str, ...]


def route(request: Request, payload: dict, policy: Policy) -> Result:
    if request.layer == AnalysisLayer.REASONING_MODEL:
        answer = Reasoning.model_validate(payload)
        reasons = []
        if answer.translation_uncertain:
            reasons.append("TRANSLATION")
        topics = [i.topic for i in answer.issues]
        if len(set(topics)) != len(topics) or "GENERAL" in topics:
            reasons.append("UNVERIFIED_DISTINCTNESS")
        return Result(answer.outcome, tuple(answer.issues),
                      dict(translation_uncertain=answer.translation_uncertain), tuple(reasons))

    answer = Decisions.model_validate(payload)
    code, confidence = answer.choice.code, answer.choice.confidence
    signal, probability = answer.predicate.signal, answer.predicate.score
    if code not in ("OTHER", "MULTIPLE_ISSUES", "NO_COMPLAINT", *request.departments):
        raise ValueError("Unknown choice")
    reasons = []
    if code in ("OTHER", "MULTIPLE_ISSUES"):
        reasons.append(code)
    if confidence < policy.choice_min:
        reasons.append("LOW_CONFIDENCE")
    if signal != "SINGLE":
        reasons.append(signal)
    if probability is not None:
        measured = ("SINGLE" if probability <= policy.single_max else
                    "MULTIPLE" if probability >= policy.multiple_min else "AMBIGUOUS")
        if measured != signal:
            reasons.append("PREDICATE_CONFLICT")
    if (code == "MULTIPLE_ISSUES") != (signal == "MULTIPLE") and code != "OTHER":
        reasons.append("CHOICE_CONFLICT")

    severity = None if code == "NO_COMPLAINT" else answer.score
    predictions = ()
    if reasons:
        outcome = "ESCALATE"
    elif code == "NO_COMPLAINT":
        outcome = "NO_COMPLAINT"
    else:
        if severity is None:
            raise ValueError("Missing severity")
        level = tuple(SeverityLevel)[sum(severity >= cut for cut in policy.severity_cuts)]
        predictions = (Prediction(topic="GENERAL", department=code, severity=level.value),)
        outcome = "ISSUES"
    return Result(outcome, predictions, dict(
        choice=code, choice_confidence=confidence, predicate=signal, predicate_score=probability,
        severity_score=severity, severity_mapping_version=policy.mapping,
        severity_cuts=policy.severity_cuts, requires_escalation=bool(reasons),
        thresholds=dict(choice_min=policy.choice_min, single_max=policy.single_max,
                        multiple_min=policy.multiple_min),
    ), tuple(reasons))
