"""Append-only AI evaluation. No complaint mutations or inferred acceptance."""

from typing import Self
from uuid import UUID

from pydantic import Field, UUID4, model_validator
from sqlalchemy import func, select

from app.models import AIFeedback, AnalysisIssue, AnalysisStep, Complaint, Review
from app.models.enums import FeedbackType, SeverityLevel, StepStatus

from .access import visible_complaint
from .actors import IdentityProvider, recheck_actor, resolve_actor
from .classification import validate_route
from .errors import AccessDenied, InvalidInput, NotFound
from .policies import RoleCode
from .queues import linked_issue
from .schemas import Lookup, Text
from .sessions import run_write


class Evaluation(Lookup):
    analysis_step_id: UUID4 | None = None
    analysis_issue_id: UUID4 | None = None
    complaint_id: UUID4 | None = None
    feedback_type: FeedbackType
    corrected_department_id: UUID4 | None = None
    corrected_severity: SeverityLevel | None = None
    comment: Text | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def consistent(self) -> Self:
        kind = self.feedback_type
        if self.analysis_issue_id is None and self.analysis_step_id is None:
            raise ValueError("Missing target")
        if kind == FeedbackType.MISSED_COMPLAINT:
            if self.analysis_issue_id or not (self.complaint_id or self.comment):
                raise ValueError("A miss requires evidence")
        elif ((kind == FeedbackType.WRONG_DEPARTMENT) != bool(self.corrected_department_id)
              or (kind == FeedbackType.WRONG_SEVERITY) != bool(self.corrected_severity)
              or (kind in (FeedbackType.WRONG_DEPARTMENT, FeedbackType.WRONG_SEVERITY,
                           FeedbackType.FALSE_POSITIVE) and self.analysis_issue_id is None)):
            raise ValueError("Incompatible correction")
        return self


class FeedbackService:
    def __init__(self, identity: IdentityProvider):
        self.identity = identity

    async def record(self, data: dict) -> UUID:
        request = Evaluation.parse(data)

        async def operation(session):
            actor = await resolve_actor(session, self.identity, request.hotel_id)
            team = actor.role == RoleCode.DEPARTMENT_MANAGER
            if team:
                if not request.analysis_issue_id or not request.complaint_id:
                    raise AccessDenied()
            elif actor.role != RoleCode.HOTEL_MANAGER:
                raise AccessDenied()

            target = select(Review.id, AnalysisStep.id).select_from(Review).join(
                AnalysisStep, (Review.hotel_id == AnalysisStep.hotel_id)
                & (Review.id == AnalysisStep.review_id)
            ).where(Review.hotel_id == actor.hotel_id, Review.deleted_at.is_(None),
                    AnalysisStep.status == StepStatus.COMPLETED)
            if request.analysis_step_id:
                target = target.where(AnalysisStep.id == request.analysis_step_id)
            if request.analysis_issue_id:
                target = target.join(AnalysisIssue, AnalysisIssue.analysis_step_id == AnalysisStep.id
                                     ).where(AnalysisIssue.id == request.analysis_issue_id)
            if team:
                target = target.join(Complaint, linked_issue(actor)).where(
                    *visible_complaint(actor), Complaint.id == request.complaint_id,
                )
            row = (await session.execute(target.with_for_update(of=Review))).one_or_none()
            if not row:
                raise NotFound()
            review_id, step_id = row
            step = await session.scalar(select(AnalysisStep).where(
                AnalysisStep.hotel_id == actor.hotel_id, AnalysisStep.review_id == review_id,
                AnalysisStep.id == step_id, AnalysisStep.status == StepStatus.COMPLETED,
            ).with_for_update())
            if step is None:
                raise NotFound()
            if request.analysis_issue_id:
                issue = await session.scalar(select(AnalysisIssue).where(
                    AnalysisIssue.hotel_id == actor.hotel_id, AnalysisIssue.review_id == review_id,
                    AnalysisIssue.analysis_step_id == step.id,
                    AnalysisIssue.id == request.analysis_issue_id,
                ).with_for_update())
                if not issue or (request.complaint_id and issue.complaint_id != request.complaint_id):
                    raise NotFound()
                if ((request.corrected_severity and request.corrected_severity == issue.predicted_severity)
                        or (request.corrected_department_id
                            and request.corrected_department_id == issue.predicted_department_id)):
                    raise InvalidInput()
            if request.complaint_id:
                ticket = select(Complaint.id).join(Complaint.review).where(
                    *visible_complaint(actor), Complaint.review_id == review_id,
                    Complaint.id == request.complaint_id,
                )
                if team:
                    ticket = ticket.join(AnalysisIssue, linked_issue(actor)).where(
                        AnalysisIssue.id == request.analysis_issue_id,
                    )
                if not await session.scalar(ticket.with_for_update(of=Complaint)):
                    raise NotFound()
            await validate_route(session, actor.hotel_id, request.corrected_department_id, None)
            await recheck_actor(session, actor)
            feedback = AIFeedback(
                **request.model_dump(exclude={"analysis_step_id"}), analysis_step_id=step.id,
                review_id=review_id, reviewed_by=actor.membership_id,
                created_at=await session.scalar(select(func.clock_timestamp())),
            )
            session.add(feedback)
            await session.flush()
            return feedback.id

        return await run_write(operation, identity=self.identity)
