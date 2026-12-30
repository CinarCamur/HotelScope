"""Pure lifecycle policy and checks on ordered, immutable event evidence."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import Row

from app.models import Complaint
from app.models.enums import ComplaintEventType as Event, ComplaintStatus as Status, SeverityLevel

from .errors import AccessDenied, Conflict
from .policies import ACTIONABLE, Actor, ComplaintScope, RoleCode


EDGES = {
    "start": ((Status.OPEN, Status.REOPENED), Status.IN_PROGRESS),
    "resolve": ((Status.IN_PROGRESS,), Status.RESOLVED),
    "submit": ((Status.IN_PROGRESS,), Status.PENDING_APPROVAL),
    "approve": ((Status.PENDING_APPROVAL,), Status.RESOLVED),
    "reject": ((Status.PENDING_APPROVAL,), Status.IN_PROGRESS),
    "withdraw": ((Status.PENDING_APPROVAL,), Status.IN_PROGRESS),
    "cancel": (ACTIONABLE, Status.CANCELLED),
    "reactivate": ((Status.CANCELLED,), Status.OPEN),
    "reopen": ((Status.RESOLVED,), Status.REOPENED),
}


def transition(command: str, scope: ComplaintScope, actor: Actor) -> Status:
    sources, destination = EDGES[command]
    if not scope.can_supervise(actor):
        if command not in ("start", "resolve", "submit", "withdraw") or not scope.owns(actor):
            raise AccessDenied()
    if command == "reactivate" and actor.role != RoleCode.HOTEL_MANAGER:
        raise AccessDenied()
    if scope.status not in sources:
        raise Conflict()
    return destination


@dataclass(frozen=True)
class Evidence:
    submission: Row | None
    submitter_user: UUID | None
    interim: bool
    final_due_at: datetime | None
    confirmed: bool = False
    reception: bool = False
    critical: bool = False
    event_number: int = 0

    def check_decision(self, command: str, submission_id: UUID, actor: Actor) -> None:
        if not self.submission or self.submission.id != submission_id or not self.submitter_user:
            raise Conflict()
        if (command == "withdraw") != (actor.user_id == self.submitter_user):
            raise AccessDenied()

    def check_solution(
        self, command: str, ticket: Complaint, needs_confirmation: bool,
        critical: bool, instant: datetime,
    ) -> None:
        if needs_confirmation or None in (ticket.department_id, ticket.severity, ticket.complaint_type):
            raise Conflict()
        permanent = critical or self.interim or self.final_due_at is not None
        independent = permanent or ticket.severity in (SeverityLevel.HIGH, SeverityLevel.CRITICAL)
        if independent != (command != "resolve"):
            raise Conflict()
        boundary = ticket.created_at.astimezone(UTC) + timedelta(hours=24)
        if (command == "approve" and permanent and self.final_due_at is None
                and (self.interim or instant.astimezone(UTC) >= boundary)):
            raise Conflict()


def _check_actor(event):
    # The event points at the original, possibly closed membership. Replacements
    # never change its role, user or department. Equal instants are possible.
    at = event.created_at.astimezone(UTC)
    if (event.user_id is None or at < event.joined_at.astimezone(UTC)
            or event.deactivated_at is not None and at > event.deactivated_at.astimezone(UTC)
            or (event.role == RoleCode.HOTEL_MANAGER) != (event.actor_department is None)):
        raise ValueError


def _check_assignment(rows, index, department, owner, status, supervisor):
    event = rows[index]
    if (event.previous_department_id, event.previous_assignee_id) != (department, owner):
        raise ValueError
    if event.evidence_version == 1:
        return
    if (index == 1 and department is None and event.new_assignee_id is None
            and event.changed_by == rows[0].changed_by):
        return  # Initial route by the intake actor.
    _check_actor(event)
    if status in ACTIONABLE:
        claim = (event.role == RoleCode.STAFF and event.actor_department == department
                 and event.new_department_id == department and owner is None
                 and event.new_assignee_id == event.changed_by)
        if not supervisor and not claim:
            raise ValueError
        if event.new_department_id != department and event.new_assignee_id is not None:
            raise ValueError
        return
    # A repair precedes the return event, with an optional category clearing in between.
    following = rows[index + 1:index + 3]
    if following and following[0].event_type == Event.CORRECTION:
        following = following[1:]
    if (not supervisor or event.new_assignee_id is not None
            or event.new_department_id not in (department, None) or not following
            or following[0].new_status not in ACTIONABLE
            or following[0].changed_by != event.changed_by
            or following[0].created_at != event.created_at):
        raise ValueError


def inspect_history(ticket, rows, changes) -> Evidence:
    """Validate authority against the route and ownership at each event number.

    The clock replay separately checks the transition graph, times, references
    and the applicability of each Critical Improvement obligation.
    """
    opening = rows[0]
    reception = opening.role == RoleCode.RECEPTIONIST
    terms = changes[opening.id]
    if ticket.created_by is not None:
        if opening.changed_by != ticket.created_by:
            raise ValueError
        if opening.evidence_version == 2:
            _check_actor(opening)
            if not reception and opening.role != RoleCode.HOTEL_MANAGER:
                raise ValueError
            if reception and (terms.severity or terms.kind):
                raise ValueError
    # Older imports may have an initial department without a route event.
    department = None
    legacy = opening.evidence_version == 1 or (terms.kind is None and terms.policy is not None)
    if legacy:
        department = next((e.previous_department_id for e in rows if e.event_type == Event.ASSIGNMENT),
                          ticket.department_id)
    owner = submission = deadline = resolution = None
    confirmed = interim = critical = False
    status = previous = None
    for index, event in enumerate(rows):
        kind = event.event_type
        if (kind == Event.ASSIGNMENT) != (event.detail_id is not None):
            raise ValueError
        supervisor = event.role == RoleCode.HOTEL_MANAGER or (
            event.role == RoleCode.DEPARTMENT_MANAGER and department is not None
            and event.actor_department == department
        )
        worker = supervisor or (event.role == RoleCode.STAFF and owner is not None
                                and event.changed_by == owner and event.actor_department == department)
        if event.id in changes:
            new = changes[event.id]
            if (terms.severity, terms.kind) != (new.severity, new.kind):
                confirmed = False
            terms = new
            critical |= terms.critical
        complete = None not in (department, terms.severity, terms.kind)
        if kind == Event.ASSIGNMENT:
            _check_assignment(rows, index, department, owner, status, supervisor)
            if event.new_department_id != department:
                confirmed = False
            department, owner = event.new_department_id, event.new_assignee_id
        elif kind == Event.CORRECTION:
            before, after = event.previous_values, event.new_values
            category_change = before.get("category_id") != after.get("category_id")
            # Transfers and link repairs clear the departing category after the
            # route event, before the return-to-work status event.
            clearing = (category_change and after.get("category_id") is None
                        and set(after) == {"category_id"} and previous is not None
                        and previous.event_type == Event.ASSIGNMENT
                        and previous.previous_department_id != previous.new_department_id
                        and previous.changed_by == event.changed_by
                        and previous.created_at == event.created_at)
            if not clearing and (not supervisor or status not in ACTIONABLE):
                raise ValueError
            if event.evidence_version == 2:
                _check_actor(event)
            if category_change:
                confirmed = False
        elif kind == Event.CLASSIFIED:
            _check_actor(event)
            if not supervisor or status not in ACTIONABLE or not complete:
                raise ValueError
            confirmed = True
        elif kind == Event.FINAL_DEADLINE:
            _check_actor(event)
            if event.role != RoleCode.HOTEL_MANAGER:
                raise ValueError
            deadline = event.final_due_at
        elif kind == Event.ACTION_PLAN:
            _check_actor(event)
            if not worker:
                raise ValueError
            interim = True
        elif kind == Event.STATUS:
            target = event.new_status
            if status == Status.PENDING_APPROVAL:
                _check_actor(event)
                if submission is None or event.submission_event_id != submission.id:
                    raise ValueError
                same_user = event.user_id == submission.user_id
                if event.decision == "WITHDRAW":
                    if not same_user or not worker:
                        raise ValueError
                elif same_user or not supervisor or (event.decision == "APPROVE" and not event.matches_proposal):
                    raise ValueError
                submission = None
            elif event.evidence_version == 2 and target in (Status.CANCELLED, Status.REOPENED):
                _check_actor(event)
                if not supervisor:
                    raise ValueError
            elif event.evidence_version == 2 and status == Status.CANCELLED:
                _check_actor(event)
                if event.role != RoleCode.HOTEL_MANAGER:
                    raise ValueError
            elif target == Status.IN_PROGRESS and event.evidence_version == 2:
                if not worker:
                    raise ValueError
                if not legacy:
                    _check_actor(event)
            elif event.evidence_version == 2 and target in (Status.PENDING_APPROVAL, Status.RESOLVED):
                _check_actor(event)
                independent = critical or terms.severity in (SeverityLevel.HIGH, SeverityLevel.CRITICAL)
                if (not worker or not complete or (reception and not confirmed)
                        or independent != (target == Status.PENDING_APPROVAL)):
                    raise ValueError
                if target == Status.PENDING_APPROVAL:
                    submission = event
            status = target
            resolution = event if status == Status.RESOLVED else None
        previous = event
    if status != ticket.status or (department, owner) != (ticket.department_id, ticket.assigned_to):
        raise ValueError
    if resolution is not None:
        snapshot = ticket if hasattr(ticket, "matches_resolution") else resolution
        if not snapshot.matches_resolution:
            raise ValueError
    return Evidence(submission, submission.user_id if submission else None, interim, deadline,
                    confirmed, reception, critical, len(rows))
