"""Pure lifecycle policy and checks on ordered, immutable event evidence."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.models import Complaint, ComplaintHistory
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
    submission: ComplaintHistory | None
    submitter_user: UUID | None
    interim: bool
    final_due_at: datetime | None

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
                and (self.interim or instant >= boundary)):
            raise Conflict()


def inspect_history(ticket: Complaint, rows) -> Evidence:
    """Never infer a missing start, proposal, or deadline from the current status."""
    status = first = submission = submitter = deadline = None
    interim = False
    previous_time = ticket.created_at
    for number, (event, user_id, role) in enumerate(rows, 1):
        if event.event_number != number or event.created_at < previous_time:
            raise Conflict()
        previous_time = event.created_at
        if event.event_type == Event.FINAL_DEADLINE:
            if role != RoleCode.HOTEL_MANAGER:
                raise Conflict()
            deadline = event.final_due_at
        elif event.event_type == Event.ACTION_PLAN:
            interim = True
        elif event.event_type == Event.STATUS:
            if event.previous_status != status:
                raise Conflict()
            if status == Status.PENDING_APPROVAL:
                if not submission or event.submission_event_id != submission.id:
                    raise Conflict()
                submission = submitter = None
            status = event.new_status
            if status == Status.PENDING_APPROVAL:
                submission, submitter = event, user_id
            if status == Status.IN_PROGRESS and first is None:
                first = event.created_at
    if status != ticket.status or first != ticket.first_response_at:
        raise Conflict()
    return Evidence(submission, submitter, interim, deadline)
