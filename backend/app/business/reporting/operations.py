"""Point-in-time workload and creation cohorts under current classification."""

from collections import Counter, defaultdict

from app.models.enums import ComplaintStatus

from ..policies import ACTIONABLE
from ..sla import utc
from .calendar import local_day
from .contracts import Intake, Workload


def matches(state, timing, status):
    if not state:
        return True
    if not timing:
        return state == "unavailable"
    clocks = timing.response, timing.resolution
    critical = timing.critical
    if critical:
        clocks += (critical.response,)
    if state == "overdue":
        if status == ComplaintStatus.CANCELLED:
            return False
        return any(clock.outcome == "OVERDUE" for clock in clocks) or (
            critical is not None and (
                critical.action_outcome == "MISSED" or critical.final_outcome == "OVERDUE"
                or (critical.deadline_missing and critical.establishment_late)
            )
        )
    if state == "breached":
        return any(clock.ever_breached for clock in clocks) or (
            critical is not None and (
                critical.action_missed or critical.final_ever_breached or critical.establishment_late
            )
        )
    if state == "unmeasured":
        return any(clock.outcome == "UNMEASURED" for clock in clocks)
    return state == "measured" and any(clock.base_due_at for clock in clocks)


def _status():
    return Counter(dict.fromkeys(ComplaintStatus, 0))


class Volume:
    def __init__(self):
        self.status = _status()
        self.daily = Counter()
        self.source = Counter()
        self.groups = defaultdict(lambda: Counter(UNCLASSIFIED=0, UNKNOWN=0))

    def add(self, row, zone, window):
        self.status[row.status] += 1
        self.daily[local_day(row.created_at, zone, window)] += 1
        if hasattr(row, "source"):
            self.source[row.source] += 1
        for name in ("department_id", "category_id", "severity", "complaint_type"):
            self.groups[name][str(getattr(row, name) or "UNCLASSIFIED")] += 1

    def result(self):
        return Intake(
            complaints=self.status.total(), current_status=self.status,
            by_day=dict(sorted(self.daily.items())), current_department=self.groups["department_id"],
            current_category=self.groups["category_id"], current_severity=self.groups["severity"],
            current_type=self.groups["complaint_type"],
        )


def _state(clock):
    if not clock:
        return "UNAVAILABLE"
    return {"RUNNING": "PENDING", "PAUSED": "PENDING"}.get(clock.outcome, clock.outcome)


class Operations:
    def __init__(self, roster):
        self.status = _status()
        self.count = Counter()
        self.department = Counter(UNASSIGNED=0)
        self.assignment = Counter(dict.fromkeys(map(str, roster), 0))
        self.assignment.update(UNASSIGNED=0, INELIGIBLE=0)
        self.waits = {}
        self.response = Counter()
        self.staff = Counter()

    def add(self, row, evaluation, events):
        t = evaluation.timing
        n = self.count
        self.status[row.status] += 1
        if row.status in (*ACTIONABLE, "PENDING_APPROVAL"):
            self.department[str(row.department_id or "UNASSIGNED")] += 1
            key = str(row.assigned_to or "UNASSIGNED")
            self.assignment[key if key in self.assignment else "INELIGIBLE"] += 1
            if row.status == "PENDING_APPROVAL":
                if t:
                    proposal = evaluation.evidence.submission
                    self.waits[row.complaint_id] = (t.evaluated_at - utc(proposal.created_at)).total_seconds()
                else:
                    n["unavailable_waits"] += 1
        if not t:
            n["unavailable_ledgers"] += 1
        if row.status == "CANCELLED":
            self.response["CANCELLED"] += 1
            self.staff["CANCELLED"] += 1
            return
        self.response[_state(t and t.response)] += 1
        self.staff[_state(t and t.resolution)] += 1
        if not t:
            return
        n["response_ever_breached"] += t.response.ever_breached
        n["staff_ever_breached"] += t.resolution.ever_breached
        c = t.critical
        if c:
            n["critical_response_overdue"] += c.response.outcome == "OVERDUE"
            n["provisional_actions"] += c.action_outcome == "PROVISIONAL"
            n["missed_actions"] += c.action_missed
            n["missing_deadlines"] += c.deadline_missing
            n["late_establishments"] += c.establishment_late and c.established_at is not None
            n["outstanding_final_breaches"] += c.final_outcome == "OVERDUE"
            n["historical_final_breaches"] += c.final_ever_breached
            n["revised_deadlines"] += sum(e.event_type == "FINAL_DEADLINE" for e in events) > 1

    def result(self):
        return Workload(
            by_status=self.status, actionable=sum(self.status[s] for s in ACTIONABLE),
            backlog=self.department.total(), unassigned=self.assignment["UNASSIGNED"],
            department=self.department, assignment=self.assignment, outstanding_approval_seconds=self.waits,
            response_overdue=self.response["OVERDUE"], staff_overdue=self.staff["OVERDUE"],
            response_states=self.response, staff_states=self.staff,
            **{key: self.count[key] for key in (
                "unavailable_waits", "unavailable_ledgers", "response_ever_breached", "staff_ever_breached",
                "critical_response_overdue", "provisional_actions", "missed_actions", "missing_deadlines",
                "late_establishments", "outstanding_final_breaches", "historical_final_breaches",
                "revised_deadlines",
            )},
        )
