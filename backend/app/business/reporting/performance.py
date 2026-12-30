"""Consume verified ledgers once. Durations and deadline outcomes come from SLA replay."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import timedelta

from .contracts import CriticalPerformance, Mean, Outcomes, Performance, Rate


def outcomes(values):
    counts = Counter(dict.fromkeys((
        "ON_TIME", "LATE", "OVERDUE", "UNMEASURED", "UNAVAILABLE", "NOT_APPLICABLE",
        "PENDING", "CANCELLED", "PROVISIONAL", "MISSING",
    ), 0))
    counts.update({k: v for k, v in values.items() if k != "ever"})
    success = counts["ON_TIME"]
    breach = counts["LATE"] + counts["OVERDUE"]
    args = success + breach, counts.total()
    return Outcomes(compliance=Rate.of(success, *args), breach=Rate.of(breach, *args),
                    counts=counts, ever_breached=values["ever"])


@dataclass
class Durations:
    total: timedelta = timedelta()
    count: int = 0
    excluded: int = 0

    def add(self, duration):
        if duration is None:
            self.excluded += 1
        else:
            self.total += duration
            self.count += 1

    def mean(self):
        return Mean(seconds=self.total.total_seconds() / self.count if self.count else None,
                    count=self.count, excluded=self.excluded)


@dataclass
class Activity:
    events: Counter = field(default_factory=Counter)
    response: Counter = field(default_factory=Counter)
    staff: Counter = field(default_factory=Counter)
    durations: dict = field(default_factory=lambda: defaultdict(Durations))

    def responded(self, timing, cancelled):
        self.durations["response"].add(timing.first_response if timing else None)
        clock = timing.response if timing else None
        state = clock.outcome if clock else "UNAVAILABLE"
        self.response["CANCELLED" if cancelled else state] += 1
        if clock and clock.ever_breached and not cancelled:
            self.response["ever"] += 1

    def closed(self, timing, submitted):
        self.durations["staff"].add(timing.staff if timing else None)
        self.durations["approval"].add(timing.approval if timing and submitted else None)
        self.durations["total"].add(timing.closure_durations[-1] if timing else None)
        self.staff[timing.resolution.outcome if timing else "UNAVAILABLE"] += 1
        if timing and timing.resolution.ever_breached:
            self.staff["ever"] += 1

    def result(self):
        e = self.events
        return Performance(
            first_response=self.durations["response"].mean(),
            staff_resolution=self.durations["staff"].mean(),
            approval_wait=self.durations["approval"].mean(),
            total_closure=self.durations["total"].mean(),
            response_sla=outcomes(self.response), staff_sla=outcomes(self.staff),
            resolutions=e["RESOLVED"], cancellations=e["CANCELLED"],
            reopenings=e["REOPENED"], reactivations=e["reactivated"],
            transfers=e["transfers"], severity_changes=e["severity_changes"],
            reopened_tickets=Rate.of(e["reopened_once"], e["first"], e["first"] + e["unknown"]),
        )


UNKNOWN = ("UNKNOWN", "UNKNOWN")


def _owners(row, events):
    # Legacy imports can omit the initial route. Never project the current
    # snapshot backwards over such a gap. An assignment proves its prior pair.
    first = next((e for e in events if e.event_type == "ASSIGNMENT"), None)
    if first:
        owner = (str(first.previous_department_id or "UNASSIGNED"),
                 str(first.previous_assignee_id or "UNASSIGNED"))
    else:
        gap = events[0].evidence_version == 1 or row.department_id is not None
        owner = UNKNOWN if gap else ("UNASSIGNED", "UNASSIGNED")
    for event in events:
        if event.event_type == "ASSIGNMENT":
            owner = (str(event.new_department_id or "UNASSIGNED"),
                     str(event.new_assignee_id or "UNASSIGNED"))
        yield event, owner


def _due_owner(history, at):
    return next((owner for e, owner in reversed(history) if e.created_at <= at), UNKNOWN)


def _record(counts, state, cancelled, ever=False):
    if cancelled:
        counts["CANCELLED"] += 1
    else:
        counts[{"OPEN": "PENDING", "RUNNING": "PENDING", "CONFIRMED": "ON_TIME",
                "MISSED": "OVERDUE"}.get(state, state)] += 1
        counts["ever"] += int(ever)


class History:
    def __init__(self, window, department, hotel):
        self.window = window
        self.department = str(department) if department else None
        self.hotel = hotel
        self.total = Activity()
        self.departments = defaultdict(Activity)
        self.assignees = defaultdict(Activity)
        self.critical = defaultdict(Counter)

    def permitted(self, owner):
        return self.department is None or self.department == owner[0]

    def groups(self, owner):
        if self.permitted(owner):
            yield self.total
            if self.hotel:
                yield self.departments[owner[0]]
                yield self.assignees[owner[1]]

    def add(self, row, events, timing):
        inside = self.window.contains
        cancelled = row.status == "CANCELLED"
        if timing is None:
            # Snapshot timestamps identify exclusions only, never completed activity.
            if self.department is None or str(row.department_id) == self.department:
                if inside(row.first_response_at):
                    self.total.responded(None, cancelled)
                if inside(row.resolved_at):
                    self.total.closed(None, False)
                    self.total.events["unknown"] += 1
            return

        history = list(_owners(row, events))
        responses = [(e, o) for e, o in history if e.new_status == "IN_PROGRESS"]
        resolutions = [(e, o) for e, o in history if e.new_status == "RESOLVED"]
        if responses and inside(row.first_response_at):
            for group in self.groups(responses[0][1]):
                group.responded(timing, cancelled)
        if row.status == "RESOLVED" and inside(row.resolved_at):
            submitted = any(e.new_status == "PENDING_APPROVAL" for e in events)
            for group in self.groups(resolutions[-1][1]):
                group.closed(timing, submitted)
        if resolutions and inside(resolutions[0][0].created_at):
            reopened = any(e.new_status == "REOPENED" for e in events)
            for group in self.groups(resolutions[0][1]):
                group.events["first"] += 1
                group.events["reopened_once"] += int(reopened)

        for event, owner in history:
            if not inside(event.created_at):
                continue
            if event.new_status in ("RESOLVED", "REOPENED", "CANCELLED"):
                key = event.new_status
            elif event.previous_status == "CANCELLED" and event.new_status == "OPEN":
                key = "reactivated"
            elif (event.event_type == "ASSIGNMENT" and event.previous_department_id
                  and event.new_department_id and event.previous_department_id != event.new_department_id):
                key = "transfers"
            elif (event.event_type == "CORRECTION" and event.previous_values.get("severity")
                  and event.previous_values["severity"] != event.new_values.get("severity")):
                key = "severity_changes"
            else:
                continue
            for group in self.groups(owner):
                group.events[key] += 1

        if timing.critical:
            self.obligations(history, timing.critical, cancelled)

    def obligations(self, history, c, cancelled):
        def due(instant):
            return self.window.contains(instant) and self.permitted(_due_owner(history, instant))

        counts = self.critical
        # Completed responses use actual response time. Unanswered cases enter
        # on the effective due date, including the still-timely equality instant.
        first = next(((e, o) for e, o in history if e.new_status == "IN_PROGRESS"), None)
        if (first and self.window.contains(first[0].created_at) and self.permitted(first[1])
                or not first and due(c.response.effective_due_at)):
            _record(counts["response"], c.response.outcome, cancelled, c.response.ever_breached)
        if due(c.action_due_at):
            _record(counts["action"], c.action_outcome, cancelled, c.action_missed)
        if due(c.final_due_at or c.required_at):
            _record(counts["final"], c.final_outcome, cancelled, c.final_ever_breached)
        if due(c.original_due_at):
            _record(counts["original"], c.original_outcome, cancelled,
                    c.original_outcome in ("OVERDUE", "LATE"))
        deadlines = [(e, o) for e, o in history if e.event_type == "FINAL_DEADLINE"]
        for index, (event, owner) in enumerate(deadlines):
            if self.window.contains(event.created_at) and self.permitted(owner):
                if index:
                    counts["events"]["revisions"] += 1
                elif c.establishment_late:
                    counts["events"]["late"] += 1

    def critical_result(self):
        c = self.critical
        return CriticalPerformance(
            response=outcomes(c["response"]), action=outcomes(c["action"]),
            final=outcomes(c["final"]), original_final=outcomes(c["original"]),
            late_establishments=c["events"]["late"], revisions=c["events"]["revisions"],
        )
