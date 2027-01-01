"""Manager-only comparison and one atomic human decision per terminal attempt."""

from dataclasses import dataclass
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, UUID4, model_validator
from sqlalchemy import func, select

from app.models import (
    AIFeedback, AnalysisIssue, AnalysisRun, AnalysisStep, Complaint, ComplaintAssignmentHistory,
    ComplaintHistory,
)
from app.models.enums import AnalysisStatus, ComplaintStatus, ManualDecision, StepStatus

from .actors import IdentityProvider, recheck_actor, resolve_actor
from .analysis import Attempt, lock_review, lock_rows
from .classification import validate_route
from .errors import AccessDenied, Conflict, InvalidInput
from .intake import _create
from .intake_requests import ManualComplaint
from .policies import RoleCode
from .queues import event_number
from .schemas import DomainInput, ReviewLookup, Text, Timestamp
from .sessions import run_write


class Decision(DomainInput):
    issue_id: UUID4
    disposition: Literal["MATCHED", "CREATED", "REJECTED"]
    reason: Text = Field(repr=False)
    complaint_id: UUID4 | None = None
    complaint: ManualComplaint | None = None

    @model_validator(mode="after")
    def target(self) -> Self:
        if ((self.disposition == "MATCHED") != (self.complaint_id is not None)
                or (self.disposition == "CREATED") != (self.complaint is not None)):
            raise ValueError("Invalid disposition target")
        return self


class Reconcile(Attempt):
    expected_complaints: dict[UUID4, tuple[Timestamp, int]]
    manual_decision: ManualDecision
    reason: Text = Field(repr=False)
    decisions: tuple[Decision, ...]
    additions: tuple[ManualComplaint, ...] = ()


@dataclass(frozen=True, repr=False)
class Comparison:
    original_text: str
    status: AnalysisStatus
    attempts: tuple[dict, ...]
    steps: tuple[dict, ...]
    predictions: tuple[dict, ...]
    complaints: tuple[dict, ...]
    history: tuple[dict, ...]
    feedback: tuple[dict, ...]

    @property
    def versions(self):
        last = {e["complaint_id"]: e["event_number"] for e in self.history}
        return {c["id"]: (c["updated_at"], last.get(c["id"], 0)) for c in self.complaints}


def _project(rows, fields):
    return tuple({name: getattr(row, name) for name in fields.split()} for row in rows)


async def _manager(session, identity, scope):
    actor = await resolve_actor(session, identity, scope.hotel_id)
    if actor.role != RoleCode.HOTEL_MANAGER:
        raise AccessDenied()
    return actor, await lock_review(session, scope)


class ReconciliationService:
    def __init__(self, identity: IdentityProvider):
        self.identity = identity

    async def compare(self, data: dict) -> Comparison:
        scope = ReviewLookup.parse(data)

        async def operation(session):
            actor, review = await _manager(session, self.identity, scope)
            await recheck_actor(session, actor)

            async def rows(model, *order):
                return await session.scalars(select(model).where(
                    model.hotel_id == scope.hotel_id, model.review_id == review.id,
                ).order_by(*order))

            attempts = await rows(AnalysisRun, AnalysisRun.attempt_number)
            steps = await rows(AnalysisStep, AnalysisStep.created_at, AnalysisStep.step_number)
            issues = await rows(AnalysisIssue, AnalysisIssue.created_at, AnalysisIssue.id)
            tickets = await rows(Complaint, Complaint.id)
            events = await session.execute(select(
                ComplaintHistory.complaint_id, ComplaintHistory.event_number,
                ComplaintHistory.event_type, ComplaintHistory.changed_by, ComplaintHistory.created_at,
                ComplaintHistory.reason, ComplaintHistory.previous_values, ComplaintHistory.new_values,
                ComplaintHistory.classification_issue_id, ComplaintHistory.new_status,
                ComplaintAssignmentHistory.previous_department_id,
                ComplaintAssignmentHistory.new_department_id,
            ).select_from(ComplaintHistory).join(ComplaintHistory.complaint)
                .outerjoin(ComplaintAssignmentHistory, ComplaintAssignmentHistory.id == ComplaintHistory.id)
                .where(Complaint.hotel_id == scope.hotel_id, Complaint.review_id == review.id)
                .order_by(Complaint.id, ComplaintHistory.event_number))
            feedback = await rows(AIFeedback, AIFeedback.created_at)
            return Comparison(
                review.original_text, review.analysis_status,
                _project(attempts, "id attempt_number status trigger_type triggered_by started_at "
                         "completed_at error_code manual_decision reviewed_by reviewed_at review_reason"),
                _project(steps, "id analysis_run_id step_number layer model_name prompt_version "
                         "status structured_result error_code"),
                _project(issues, "id analysis_step_id issue_key title description predicted_department_id "
                         "predicted_category_id predicted_severity predicted_type disposition "
                         "complaint_id decided_by decided_at reason"),
                _project(tickets, "id title description department_id assigned_to severity category_id "
                         "complaint_type status deleted_at updated_at created_by created_at"),
                tuple(dict(row) for row in events.mappings()),
                _project(feedback, "id analysis_step_id analysis_issue_id complaint_id feedback_type "
                         "corrected_department_id corrected_severity comment reviewed_by created_at"),
            )

        return await run_write(operation, identity=self.identity)

    async def reconcile(self, data: dict) -> tuple[UUID, ...]:
        request = Reconcile.parse(data)

        async def operation(session):
            actor, review = await _manager(session, self.identity, request)
            runs = await lock_rows(session, request, AnalysisRun)
            if not runs or review.analysis_status not in (AnalysisStatus.NEEDS_REVIEW,
                                                          AnalysisStatus.FAILED):
                raise Conflict()
            run = max(runs, key=lambda r: r.attempt_number)
            if (run.attempt_number != request.expected_attempt or run.manual_decision is not None
                    or any(r.status == AnalysisStatus.PROCESSING for r in runs)
                    or (run.status == AnalysisStatus.FAILED) != (
                        review.analysis_status == AnalysisStatus.FAILED)):
                raise Conflict()
            steps = await lock_rows(session, request, AnalysisStep,
                                    AnalysisStep.analysis_run_id == run.id)
            if not steps or any(s.status == StepStatus.PROCESSING for s in steps):
                raise Conflict()
            final = max(steps, key=lambda s: s.step_number)
            issues = await lock_rows(session, request, AnalysisIssue,
                                     AnalysisIssue.analysis_step_id.in_([s.id for s in steps]))
            decisions = {d.issue_id: d for d in request.decisions}
            if (len(decisions) != len(request.decisions) or decisions.keys() != {i.id for i in issues}
                    or any(i.disposition != "PENDING" or i.analysis_step_id != final.id for i in issues)
                    or {i.issue_key for i in issues} != set(
                        (final.structured_result or {}).get("issue_keys", [])
                    )):
                raise Conflict()
            tickets = await lock_rows(session, request, Complaint)
            await recheck_actor(session, actor)
            current = await session.execute(select(Complaint.id, Complaint.updated_at, event_number())
                                            .where(Complaint.hotel_id == actor.hotel_id,
                                                   Complaint.review_id == review.id))
            if request.expected_complaints != {key: (at, n) for key, at, n in current}:
                raise Conflict()
            valid = {t.id for t in tickets if t.deleted_at is None
                     and t.status != ComplaintStatus.CANCELLED}
            items = [(d.complaint, d.issue_id) for d in request.decisions if d.complaint]
            items.extend((item, None) for item in request.additions)
            if len({item.manual_request_key for item, _ in items}) != len(items):
                raise InvalidInput()
            for choice in request.decisions:
                if choice.complaint_id and choice.complaint_id not in valid:
                    raise InvalidInput()
            if bool(valid or items) != (request.manual_decision == ManualDecision.COMPLAINTS_CONFIRMED):
                raise InvalidInput()
            for item, _ in items:
                await validate_route(session, actor.hotel_id, item.department_id, item.category_id)

            now = await session.scalar(select(func.clock_timestamp()))
            created = []
            origins = {}
            for item, origin in sorted(items, key=lambda pair: pair[0].manual_request_key):
                ticket = await _create(session, actor, review.id, item, now, is_intake=False,
                                       origin=origin)
                created.append(ticket.id)
                if origin:
                    origins[origin] = ticket.id
            for issue in issues:
                choice = decisions[issue.id]
                issue.disposition = choice.disposition
                issue.complaint_id = origins.get(issue.id, choice.complaint_id)
                issue.reason = choice.reason
                issue.decided_by = actor.membership_id
                issue.decided_at = now
            run.manual_decision = request.manual_decision
            run.reviewed_by = actor.membership_id
            run.reviewed_at = now
            run.review_reason = request.reason
            review.analysis_status = AnalysisStatus.COMPLETED
            return tuple(created)

        return await run_write(operation, identity=self.identity)
