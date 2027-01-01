"""Internal analysis worker. Only the caller receiving a committed Dispatch may send it."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import monotonic
from uuid import UUID, uuid4

from pydantic import Field
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AIFeedback, AnalysisIssue, AnalysisRun, AnalysisStep, Complaint, ComplaintCategory, Department,
    Hotel, Review,
)
from app.models.enums import AnalysisLayer, AnalysisStatus, StepStatus, TriggerType

from .actors import IdentityProvider, recheck_actor, resolve_actor
from .analysis_contracts import (
    TOPICS, DecisionsEvidence, Failure, Policy, Provider, ReasoningEvidence, Refusal, Request,
    Result, mask, route,
)
from .errors import AccessDenied, Conflict, NotFound
from .intake import _open_ticket
from .policies import RoleCode
from .schemas import Lookup, ReviewLookup
from .sessions import run_write


class Attempt(ReviewLookup):
    expected_attempt: int = Field(strict=True, ge=1)


class Scan(Lookup):
    limit: int = Field(default=25, strict=True, ge=1, le=100)


@dataclass(frozen=True)
class Dispatch:
    scope: ReviewLookup
    run_id: UUID
    step_id: UUID
    request: Request
    policy: Policy
    expires_at: datetime


async def lock_review(session, scope):
    review = await session.scalar(select(Review).where(
        Review.hotel_id == scope.hotel_id, Review.id == scope.review_id, Review.deleted_at.is_(None),
    ).with_for_update())
    if review is None:
        raise NotFound()
    return review


async def lock_rows(session, scope, model, *conditions):
    return (await session.scalars(select(model).where(
        model.hotel_id == scope.hotel_id, model.review_id == scope.review_id, *conditions,
    ).order_by(model.id).with_for_update())).all()


async def _hotel(session, scope):
    hotel = await session.scalar(select(Hotel).where(
        Hotel.id == scope.hotel_id, Hotel.is_active, Hotel.deleted_at.is_(None),
    ).with_for_update(read=True))
    if hotel is None:
        raise NotFound()
    return hotel


async def _catalog(session, hotel_id):
    departments = {d.code: d for d in await session.scalars(
        select(Department).where(Department.hotel_id == hotel_id)
    )}
    categories = {(c.department_id, c.code): c for c in await session.scalars(
        select(ComplaintCategory).where(ComplaintCategory.hotel_id == hotel_id)
    )}
    return departments, categories


async def _prepare(session, scope, hotel, review, run, layer, policy, now):
    departments, categories = await _catalog(session, hotel.id)
    active = {d.id: d.code for d in departments.values() if d.is_active and d.deleted_at is None}
    first = layer == AnalysisLayer.DECISIONS_API
    request = Request(
        layer, policy.decisions_model if first else policy.reasoning_model,
        policy.prompt, hotel.working_language, mask(review.original_text),
        tuple(sorted(active.values())),
        tuple(sorted((active[key], code) for (key, code), c in categories.items()
                     if key in active and c.is_active)),
    )
    step = AnalysisStep(
        hotel_id=hotel.id, review_id=review.id, analysis_run_id=run.id, created_at=now,
        step_number=1 if first else 2, layer=layer, model_name=request.model,
        prompt_version=request.prompt,
    )
    session.add(step)
    await session.flush()
    return Dispatch(scope, run.id, step.id, request, policy, run.expires_at)


def _retry_available(runs, policy):
    count = 0
    for run in reversed(runs):
        if run.trigger_type != TriggerType.RETRY:
            break
        count += 1
    return runs[-1].error_code in policy.retryable and count < policy.retry_limit


class AnalysisService:
    def __init__(self, provider: Provider, policy: Policy):
        self.provider = provider
        self.policy = Policy.model_validate(policy)

    async def claim(self, data: dict) -> Dispatch:
        return await self._claim(ReviewLookup.parse(data), TriggerType.AUTOMATIC)

    async def manual(self, identity: IdentityProvider, data: dict) -> Dispatch:
        return await self._claim(Attempt.parse(data), TriggerType.MANUAL, identity)

    async def retry(self, data: dict) -> Dispatch:
        return await self._claim(Attempt.parse(data), TriggerType.RETRY)

    async def scan(self, data: dict) -> dict[UUID, AnalysisStatus]:
        """One bounded worker pass. Discovery is advisory. Every action rechecks eligibility."""
        scope = Scan.parse(data)

        async def discover(session):
            await _hotel(session, scope)
            latest = select(func.max(AnalysisRun.attempt_number)).where(
                AnalysisRun.review_id == Review.id,
            ).correlate(Review).scalar_subquery()
            start = select(func.max(AnalysisRun.attempt_number)).where(
                AnalysisRun.review_id == Review.id, AnalysisRun.trigger_type != TriggerType.RETRY,
            ).correlate(Review).scalar_subquery()
            due = func.clock_timestamp() - timedelta(seconds=self.policy.retry_delay)
            return (await session.execute(select(
                Review.id, Review.analysis_status, AnalysisRun.attempt_number,
            ).outerjoin(AnalysisRun, and_(
                AnalysisRun.review_id == Review.id, AnalysisRun.attempt_number == latest,
            )).where(
                Review.hotel_id == scope.hotel_id, Review.deleted_at.is_(None),
                or_(
                    and_(Review.analysis_status == AnalysisStatus.PENDING, latest.is_(None)),
                    and_(Review.analysis_status == AnalysisStatus.PROCESSING,
                         AnalysisRun.expires_at <= func.clock_timestamp()),
                    and_(Review.analysis_status == AnalysisStatus.FAILED,
                         AnalysisRun.manual_decision.is_(None), AnalysisRun.completed_at <= due,
                         AnalysisRun.error_code.in_(self.policy.retryable),
                         latest - start < self.policy.retry_limit),
                ),
            ).order_by(Review.updated_at, Review.id).limit(scope.limit))).all()

        outcomes = {}
        for key, status, attempt in await run_write(discover):
            lookup = dict(hotel_id=scope.hotel_id, review_id=key)
            try:
                if status == AnalysisStatus.PROCESSING:
                    outcomes[key] = await self.recover(lookup | dict(expected_attempt=attempt))
                    continue
                if status == AnalysisStatus.FAILED:
                    job = await self.retry(lookup | dict(expected_attempt=attempt))
                else:
                    job = await self.claim(lookup)
                outcomes[key] = await self.dispatch(job)
            except (Conflict, NotFound):
                # A competing worker or visibility change won. Expiry is handled on a later pass.
                continue
        return outcomes

    async def _claim(self, scope, trigger, identity=None):
        async def operation(session):
            actor_id = None
            if trigger == TriggerType.MANUAL:
                actor = await resolve_actor(session, identity, scope.hotel_id)
                if actor.role != RoleCode.HOTEL_MANAGER:
                    raise AccessDenied()
                actor_id = actor.membership_id
            hotel = await _hotel(session, scope)
            review = await lock_review(session, scope)
            runs = sorted(await lock_rows(session, scope, AnalysisRun), key=lambda r: r.attempt_number)
            if trigger == TriggerType.MANUAL:
                await recheck_actor(session, actor)
            now = await session.scalar(select(func.clock_timestamp()))
            if trigger == TriggerType.AUTOMATIC:
                if runs or review.analysis_status != AnalysisStatus.PENDING:
                    raise Conflict()
            else:
                if not runs or runs[-1].attempt_number != scope.expected_attempt:
                    raise Conflict()
                last = runs[-1]
                failed = (review.analysis_status == last.status == AnalysisStatus.FAILED
                          and last.manual_decision is None)
                if trigger == TriggerType.RETRY:
                    if (not failed or not _retry_available(runs, self.policy)
                            or now < last.completed_at + timedelta(seconds=self.policy.retry_delay)):
                        raise Conflict()
                elif not (review.analysis_status == AnalysisStatus.COMPLETED
                          or (failed and not _retry_available(runs, self.policy))):
                    raise Conflict()
            run = AnalysisRun(
                review_id=review.id, hotel_id=hotel.id, trigger_type=trigger, triggered_by=actor_id,
                attempt_number=runs[-1].attempt_number + 1 if runs else 1, started_at=now,
                created_at=now, expires_at=now + timedelta(seconds=self.policy.attempt_seconds),
            )
            review.analysis_status = AnalysisStatus.PROCESSING
            session.add(run)
            await session.flush()
            return await _prepare(session, scope, hotel, review, run, AnalysisLayer.DECISIONS_API,
                                  self.policy, now)

        return await run_write(operation, identity=identity)

    async def dispatch(self, job: Dispatch) -> AnalysisStatus:
        """No transaction spans a provider call, including the call after escalation."""
        while True:
            async def remaining(session):
                _, _, run, _, now = await _owned(session, job.scope, job)
                return (run.expires_at - now).total_seconds()

            start = monotonic()
            budget = await run_write(remaining) - (monotonic() - start)
            if budget <= 0:
                raise Conflict()
            start = monotonic()
            failure = payload = None
            try:
                async with asyncio.timeout(min(budget, job.policy.call_seconds)):
                    payload = await self.provider.analyze(job.request)
            except Refusal:
                failure = "REFUSED"
            except TimeoutError:
                failure = "TIMEOUT"
            except Exception:
                failure = "UNAVAILABLE"
            result = await self._apply(job, payload, failure, int((monotonic() - start) * 1000))
            if not isinstance(result, Dispatch):
                return result
            job = result

    async def deliver(self, job: Dispatch, payload: dict) -> Dispatch | AnalysisStatus:
        """Trusted worker callback. Never accept ownership or policy from provider output."""
        return await self._apply(job, payload, None, None)

    async def _apply(self, job: Dispatch, payload: dict | None, failure: Failure | None,
                     duration: int | None) -> Dispatch | AnalysisStatus:
        async def operation(session):
            hotel, review, run, step, now = await _owned(session, job.scope, job)
            if failure:
                return await _fail(session, review, run, step, now, failure, duration)
            catalog = await _catalog(session, hotel.id)
            try:
                result = route(job.request, payload, job.policy)
                issues, evidence = _validate(job, hotel, result, catalog, now)
            except ValueError:
                return await _fail(session, review, run, step, now, "INVALID_RESULT", duration)

            if result.outcome != "ESCALATE":
                tickets = await lock_rows(session, job.scope, Complaint)
                protected = await session.scalar(select(or_(
                    select(AnalysisRun.id).where(
                        AnalysisRun.hotel_id == hotel.id, AnalysisRun.review_id == review.id,
                        AnalysisRun.manual_decision.is_not(None),
                    ).exists(),
                    select(AIFeedback.id).where(
                        AIFeedback.hotel_id == hotel.id, AIFeedback.review_id == review.id,
                    ).exists(),
                )))
                unresolved = result.outcome == "UNCERTAIN" or bool(result.reasons)
                compare = unresolved or tickets or protected or evidence.reason_codes
                session.add_all(issues)
                await session.flush()
                if not compare:
                    for issue in issues:
                        ticket = await _open_ticket(session, Complaint(
                            hotel_id=hotel.id, review_id=review.id, created_at=now,
                            department_id=issue.predicted_department_id,
                            severity=issue.predicted_severity, title=issue.title,
                            description=issue.description,
                        ), now)
                        issue.disposition = "CREATED"
                        issue.complaint_id = ticket.id
                        issue.decided_at = now
                run.status = AnalysisStatus.NEEDS_REVIEW if unresolved else AnalysisStatus.COMPLETED
                run.completed_at = now
                review.analysis_status = (AnalysisStatus.NEEDS_REVIEW if compare
                                          else AnalysisStatus.COMPLETED)

            await session.flush()
            await _finish_step(session, run, step, now, duration, structured_result=evidence.model_dump(
                mode="json"), confidence_score=getattr(evidence, "choice_confidence", None))
            if result.outcome == "ESCALATE":
                return await _prepare(session, job.scope, hotel, review, run,
                                      AnalysisLayer.REASONING_MODEL, job.policy,
                                      await session.scalar(select(func.clock_timestamp())))
            return review.analysis_status

        return await run_write(operation)

    async def recover(self, data: dict) -> AnalysisStatus:
        scope = Attempt.parse(data)

        async def operation(session):
            _, review, run, step, now = await _owned(session, scope, None)
            if run.attempt_number != scope.expected_attempt or now < run.expires_at:
                raise Conflict()
            return await _fail(session, review, run, step, now, "EXPIRED", None)

        return await run_write(operation)


async def _owned(session, scope, job):
    hotel = await _hotel(session, scope)
    review = await lock_review(session, scope)
    runs = await lock_rows(session, scope, AnalysisRun)
    if not runs or review.analysis_status != AnalysisStatus.PROCESSING:
        raise Conflict()
    run = max(runs, key=lambda r: r.attempt_number)
    steps = await lock_rows(session, scope, AnalysisStep, AnalysisStep.analysis_run_id == run.id)
    active = [s for s in steps if s.status == StepStatus.PROCESSING]
    if run.status != AnalysisStatus.PROCESSING or len(active) != 1:
        raise Conflict()
    step = active[0]
    now = await session.scalar(select(func.clock_timestamp()))
    if job and (job.run_id != run.id or job.step_id != step.id or now >= run.expires_at
                or job.request.layer != step.layer or job.request.model != step.model_name
                or job.request.prompt != step.prompt_version):
        raise Conflict()
    return hotel, review, run, step, now


async def _finish_step(session: AsyncSession, run, step, now, duration, **values):
    failed = "error_code" in values
    guard = update(AnalysisStep).where(
        AnalysisStep.id == step.id, AnalysisStep.analysis_run_id == run.id,
        AnalysisStep.status == StepStatus.PROCESSING,
    )
    if values.get("error_code") != "EXPIRED":
        guard = guard.where(func.clock_timestamp() < run.expires_at)
    changed = await session.scalar(guard.values(
        status=StepStatus.FAILED if failed else StepStatus.COMPLETED,
        completed_at=now, duration_ms=duration, **values,
    ).returning(AnalysisStep.id).execution_options(synchronize_session=False))
    if changed is None:
        raise Conflict()


async def _fail(session, review, run, step, now, code, duration):
    await _finish_step(session, run, step, now, duration, error_code=code)
    review.analysis_status = run.status = AnalysisStatus.FAILED
    run.completed_at = now
    run.error_code = code
    return AnalysisStatus.FAILED


def _validate(job, hotel, result: Result, catalog, now):
    departments, categories = catalog
    reasons = list(result.reasons)
    issues = []
    request = job.request
    if request.language != "en" or hotel.working_language != request.language:
        reasons.append("LANGUAGE_REVIEW")
    for item in result.predictions:
        dept = departments.get(item.department)
        category = None
        if item.department:
            if not dept or item.department not in request.departments:
                raise ValueError("Unknown route")
            if not dept.is_active or dept.deleted_at is not None:
                reasons.append("RETIRED_ROUTE")
            if item.category:
                category = categories.get((dept.id, item.category))
                if not category or (item.department, item.category) not in request.categories:
                    raise ValueError("Unknown category")
                if not category.is_active:
                    reasons.append("RETIRED_CATEGORY")
        title = (TOPICS[item.topic][1] if item.topic in TOPICS else
                 f"{item.department.replace('_', ' ').title()} service issue" if dept else
                 "Unclassified service issue")
        issues.append(AnalysisIssue(
            hotel_id=hotel.id, review_id=job.scope.review_id, analysis_step_id=job.step_id,
            issue_key=str(uuid4()), created_at=now, title=title,
            description=f"{title}. Confirm details with the hotel manager.",
            predicted_department_id=dept.id if dept else None,
            predicted_category_id=category.id if category else None,
            predicted_severity=item.severity, predicted_type=item.complaint_type,
        ))
    schema = DecisionsEvidence if request.layer == AnalysisLayer.DECISIONS_API else ReasoningEvidence
    return issues, schema(
        policy_version=job.policy.version, layer=request.layer, outcome=result.outcome,
        issue_keys=tuple(i.issue_key for i in issues), reason_codes=tuple(dict.fromkeys(reasons)),
        **result.details,
    )
