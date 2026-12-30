"""Exact interval accounting. No database, local clock or mutable policy lookups."""

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.models.enums import ComplaintStatus as Status, ComplaintType, SeverityLevel

from .lifecycle_rules import EDGES, Evidence, inspect_history
from .policies import ACTIONABLE, RoleCode

ZERO = timedelta()
DAY = timedelta(hours=24)
FIVE = timedelta(minutes=5)
FIELDS = {"severity", "complaint_type", "sla_policy_id", "response_due_at", "due_at"}
EDGES_ALLOWED = {(source, target) for sources, target in EDGES.values() for source in sources}


def utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("An aware instant is required")
    return value.astimezone(UTC)


@dataclass(frozen=True)
class Clock:
    outcome: str
    base_due_at: datetime | None
    effective_due_at: datetime | None
    remaining: timedelta | None
    ever_breached: bool


@dataclass(frozen=True)
class Critical:
    response: Clock
    action_due_at: datetime
    action_outcome: str
    action_at: datetime | None
    action_missed: bool
    required_at: datetime | None
    deadline_missing: bool
    established_at: datetime | None
    establishment_late: bool
    original_due_at: datetime | None
    final_due_at: datetime | None
    original_outcome: str
    final_outcome: str
    final_ever_breached: bool


@dataclass(frozen=True)
class Timing:
    evaluated_at: datetime
    elapsed: timedelta
    staff: timedelta
    approval: timedelta
    closed: timedelta
    cancelled: timedelta
    excluded: timedelta
    first_response: timedelta
    response_excluded: timedelta
    closure_durations: tuple[timedelta, ...]
    staff_threshold: int | None
    response: Clock
    resolution: Clock
    critical: Critical | None


@dataclass(frozen=True)
class Evaluation:
    # Delivery keys remain internal. Only timing is included in scoped reads.
    timing: Timing | None
    assessment_id: UUID | None = None
    critical_id: UUID | None = None
    deadline_id: UUID | None = None
    evidence: Evidence | None = None


def reached_level(staff: timedelta, budget: timedelta | None) -> int | None:
    if budget is None:
        return None
    tick = timedelta(microseconds=1)
    used = 100 * (staff // tick)
    return next((p for p in (150, 100, 90, 75, 50) if used >= p * (budget // tick)), None)


def _instant(value):
    if value is None:
        return None
    if isinstance(value, str):
        # The correction writer stores UTC ISO instants. Never truncate fractions.
        if re.search(r"[.,]\d{7}", value):
            raise ValueError
        value = datetime.fromisoformat(value)
    return utc(value)


@dataclass(frozen=True)
class Terms:
    severity: SeverityLevel | None
    kind: ComplaintType | None
    policy: UUID | None
    response: datetime | None
    due: datetime | None

    @property
    def critical(self):
        return self.severity == SeverityLevel.CRITICAL and self.kind == ComplaintType.IMPROVEMENT

    def validate_policy(self, policies, created):
        if self.policy is None:
            return
        policy = policies[self.policy]
        if (policy.severity != self.severity or policy.complaint_type != self.kind
                or self.response != created + timedelta(minutes=policy.response_time_minutes)
                or self.due != created + timedelta(minutes=policy.resolution_time_minutes)):
            raise ValueError

    @classmethod
    def parse(cls, fields, created):
        severity, kind, policy = (fields[k] for k in ("severity", "complaint_type", "sla_policy_id"))
        response, due = _instant(fields["response_due_at"]), _instant(fields["due_at"])
        if policy is None:
            if response is not None or due is not None:
                raise ValueError
        elif severity is None or not (created < response <= due):
            raise ValueError
        return cls(SeverityLevel(severity) if severity is not None else None,
                   ComplaintType(kind) if kind is not None else None,
                   UUID(str(policy)) if policy is not None else None, response, due)


def _assessments(ticket, events, created):
    # The initial OPEN carries no JSON. Walk corrections backwards from the
    # snapshot, checking continuity before using either side of a reassessment.
    values = {key: getattr(ticket, key) for key in FIELDS}
    terms = Terms.parse(values, created)
    category = getattr(ticket, "category_id", None)
    changes = {}
    for event in reversed(events):
        if event.event_type != "CORRECTION":
            continue
        before, after = event.previous_values, event.new_values
        if not isinstance(before, dict) or not isinstance(after, dict) or before.keys() != after.keys():
            raise ValueError
        if "category_id" in before:
            if after["category_id"] != (str(category) if category else None):
                raise ValueError
            category = UUID(str(before["category_id"])) if before["category_id"] is not None else None
        keys = FIELDS.intersection(before)
        if not keys:
            continue
        legacy = event.evidence_version == 1
        required = FIELDS - {"complaint_type", "severity"} if legacy else FIELDS
        if (not required <= keys or Terms.parse(values | after, created) != terms
                or not legacy and terms.policy is not None and terms.kind is None):
            raise ValueError
        changes[event.id] = terms
        values.update(before)
        prior = Terms.parse(values, created)
        if prior == terms:
            raise ValueError
        terms = prior
    changes[events[0].id] = terms
    return changes


def _clock(base, budget, consumed, excluded, complete, running, breached, *, applicable=True):
    if not applicable or budget is None:
        return Clock("NOT_APPLICABLE" if not applicable else "UNMEASURED", None, None, None, breached)
    remaining = budget - consumed
    if complete:
        outcome = "LATE" if remaining < ZERO else "ON_TIME"
    elif running:
        outcome = "OVERDUE" if remaining < ZERO else "RUNNING"
    else:
        outcome = "PAUSED"
    return Clock(outcome, base + budget, base + budget + excluded if running else None,
                 remaining, breached or remaining < ZERO)


def _final_outcome(target, closure, now, cancelled):
    if target is None:
        return "NOT_APPLICABLE"
    if closure is not None:
        return "LATE" if closure > target else "ON_TIME"
    if cancelled:
        return "PAUSED"
    return "OVERDUE" if now > target else "OPEN"


@dataclass
class _Obligation:
    source: UUID
    boundary: datetime
    action: datetime | None = None
    proposal: datetime | None = None
    required: datetime | None = None
    established: datetime | None = None
    original: datetime | None = None
    target: datetime | None = None
    deadline_id: UUID | None = None
    breached: bool = False
    closed_at: datetime | None = None

    def advance(self, at):
        if self.closed_at is None:
            if at >= self.boundary and self.required is None:
                self.required = self.boundary
            if self.target is not None and at > self.target:
                self.breached = True

    def apply(self, event, at):
        self.advance(at)
        if event.event_type == "FINAL_DEADLINE":
            target = utc(event.final_due_at)
            if event.role != RoleCode.HOTEL_MANAGER or target <= at or target == self.target:
                raise ValueError
            self.established = self.established or at
            self.original = self.original or target
            self.target, self.deadline_id = target, event.id
        elif event.event_type == "ACTION_PLAN":
            if self.target is None:
                raise ValueError
            self.action = self.action or at
            self.required = self.required or at
        elif event.new_status == Status.PENDING_APPROVAL:
            self.proposal = at
        elif event.decision:
            if self.proposal is None:
                raise ValueError
            if event.decision == "APPROVE":
                if self.required is not None and self.target is None:
                    raise ValueError
                self.action = self.action or self.proposal
                self.closed_at = at
            self.proposal = None
        elif event.new_status == Status.REOPENED:
            self.closed_at = None
            if self.required is None and at >= self.boundary:
                self.required = at
        elif event.new_status == Status.RESOLVED:
            raise ValueError  # Permanent closure always needs independent approval.

    def view(self, now, status, response):
        self.advance(now)
        action = self.action or self.proposal
        # An action at equality is timely even if a scan gets the lock first.
        missed = now > self.boundary and (action is None or action > self.boundary)
        if action is None:
            outcome = "MISSED" if missed else "OPEN"
        elif missed:
            outcome = "LATE"
        else:
            outcome = "CONFIRMED" if self.action else "PROVISIONAL"
        missing = self.required is not None and self.established is None
        late = self.required is not None and (self.established or now) > self.required
        cancelled = status == Status.CANCELLED
        return Critical(
            response, self.boundary, outcome, action, missed, self.required, missing,
            self.established, late, self.original, self.target,
            _final_outcome(self.original, self.closed_at, now, cancelled),
            "MISSING" if missing else _final_outcome(self.target, self.closed_at, now, cancelled),
            self.breached,
        )


@dataclass
class _Timeline:
    created: datetime
    status: Status | None = None
    totals: dict = field(default_factory=lambda: dict.fromkeys(Status, ZERO))
    first: datetime | None = None
    excluded_before_start: timedelta = ZERO
    closures: list = field(default_factory=list)
    response_budget: timedelta | None = None
    staff_budget: timedelta | None = None
    response_breach: bool = False
    staff_breach: bool = False
    critical: _Obligation | None = None
    assessment: UUID | None = None
    submission: UUID | None = None

    @property
    def staff(self):
        return sum((self.totals[s] for s in ACTIONABLE), ZERO)

    def response(self, at):
        return (self.first or at) - self.created - self.excluded_before_start

    def score(self, at):
        if self.response_budget is not None and self.response(at) > self.response_budget:
            self.response_breach = True
        if self.staff_budget is not None and self.staff > self.staff_budget:
            self.staff_breach = True

    def advance(self, start, stop):
        if self.status is not None:
            self.totals[self.status] += stop - start
            if self.first is None and self.status == Status.CANCELLED:
                self.excluded_before_start += stop - start
            self.score(stop)

    def assess(self, identity, terms, at):
        self.assessment = identity
        if terms.critical and self.critical is None:
            self.critical = _Obligation(identity, self.created + DAY)
        # Once a response has been scored, later terms cannot rewrite it.
        if self.first is None or self.response_budget is None:
            if terms.critical:
                self.response_budget = FIVE
            else:
                self.response_budget = terms.response - self.created if terms.response else None
        self.staff_budget = terms.due - self.created if terms.due and not terms.critical else None
        self.score(at)

    def apply(self, event, at):
        if event.event_type == "ACTION_PLAN" and self.status not in ACTIONABLE:
            raise ValueError
        if event.event_type == "FINAL_DEADLINE" and self.status not in (*ACTIONABLE, Status.PENDING_APPROVAL):
            raise ValueError
        if event.event_type == "STATUS":
            if event.previous_status != self.status:
                raise ValueError
            new = Status(event.new_status)
            if self.status is not None and (self.status, new) not in EDGES_ALLOWED:
                raise ValueError
            if self.status == Status.PENDING_APPROVAL:
                decisions = ("APPROVE",) if new == Status.RESOLVED else ("REJECT", "WITHDRAW")
                if (not self.submission or event.submission_event_id != self.submission
                        or event.decision not in decisions):
                    raise ValueError
                self.submission = None
            elif event.submission_event_id is not None or event.decision is not None:
                raise ValueError
            if new == Status.PENDING_APPROVAL:
                self.submission = event.id
            elif new == Status.IN_PROGRESS:
                self.first = self.first or at
            elif new == Status.RESOLVED:
                self.closures.append(at - self.created)
            self.status = new
        if self.critical:
            self.critical.apply(event, at)
        elif event.event_type in ("FINAL_DEADLINE", "ACTION_PLAN"):
            raise ValueError

    def result(self, now, terms, evidence=None):
        running = self.status in ACTIONABLE
        elapsed = now - self.created
        excluded = elapsed - self.staff
        response_args = (self.response(now), self.excluded_before_start,
                         self.first is not None, running and self.first is None)
        critical = None
        if self.critical:
            fixed = _clock(self.created, FIVE, *response_args, False)
            critical = self.critical.view(now, self.status, fixed)
        timing = Timing(
            now, elapsed, self.staff, self.totals[Status.PENDING_APPROVAL], self.totals[Status.RESOLVED],
            self.totals[Status.CANCELLED], excluded, self.response(now), self.excluded_before_start,
            tuple(self.closures), reached_level(self.staff, self.staff_budget),
            _clock(self.created, self.response_budget, *response_args, self.response_breach),
            _clock(self.created, self.staff_budget, self.staff, excluded,
                   self.status == Status.RESOLVED, running, self.staff_breach,
                   applicable=not terms.critical),
            critical,
        )
        return Evaluation(timing, self.assessment, self.critical.source if critical else None,
                          self.critical.deadline_id if critical else None, evidence)


def calculate(ticket, events, instant: datetime, *, live=False, policies=None) -> Evaluation:
    """Replay through T, validating the complete ledger, including any historical suffix."""
    now = utc(instant)
    try:
        created = utc(ticket.created_at)
        if (not events or now < created or events[0].event_type != "STATUS"
                or events[0].new_status != Status.OPEN
                or utc(events[0].created_at) != created):
            return Evaluation(None)
        changes = _assessments(ticket, events, created)
        if live and policies is None:
            raise ValueError
        if policies is not None:
            for terms in changes.values():
                terms.validate_policy(policies, created)
        evidence = inspect_history(ticket, events, changes) if live else None
        timeline = _Timeline(created)
        last = created
        past = None
        for number, event in enumerate(events, 1):
            at = utc(event.created_at)
            if at < last or number != event.event_number:
                return Evaluation(None)
            if at > now and past is None:
                timeline.advance(last, now)
                past = timeline.result(now, terms)
                last = now
            timeline.advance(last, at)
            if event.id in changes:
                terms = changes[event.id]
                timeline.assess(event.id, terms, at)
            timeline.apply(event, at)
            last = at
        resolved = created + timeline.closures[-1] if timeline.status == Status.RESOLVED else None
        if (timeline.status != ticket.status or timeline.first != _instant(ticket.first_response_at)
                or resolved != _instant(ticket.resolved_at)):
            return Evaluation(None)
        if live and past is not None:
            # Keep validated snapshot references for display, never mix them with past timing.
            return Evaluation(None, evidence=evidence)
        if past is not None:
            return past
        timeline.advance(last, now)
        return timeline.result(now, terms, evidence)
    except (KeyError, ValueError, TypeError, OverflowError):
        return Evaluation(None)
