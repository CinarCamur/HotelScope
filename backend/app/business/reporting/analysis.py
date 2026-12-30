"""Hotel-only projections. Group each fact at its own grain before combining."""

from collections import Counter

from sqlalchemy import and_, any_, func, or_, select

from app.models import (
    AIFeedback as Feedback, AnalysisIssue as Issue, AnalysisRun as Run, AnalysisStep as Step,
    Complaint, Review, ReviewSource,
)
from app.models.enums import AnalysisStatus, FeedbackType, IssueDisposition

from .calendar import local_day
from .contracts import Analysis, Rate, Reviews, Version


def review_scope(request, observed, related):
    where = [Review.hotel_id == request.hotel_id, Review.deleted_at.is_(None),
             Review.created_at <= observed]
    if request.source_id:
        where.append(Review.source_id == request.source_id)
    if related is not None:
        # A review can match any number of eligible complaints, even across pages.
        where.append(Review.id == any_(list(related)))
    return where


async def review_status(session, scope):
    counts = Counter(dict.fromkeys(AnalysisStatus, 0))
    rows = await session.execute(select(Review.analysis_status, func.count()).where(*scope)
                                 .group_by(Review.analysis_status))
    counts.update(dict(rows.all()))
    return counts


async def reviews(session, scope, window, zone, observed):
    live = select(Complaint.id).where(
        Complaint.hotel_id == Review.hotel_id, Complaint.review_id == Review.id,
        Complaint.deleted_at.is_(None), Complaint.created_at <= observed,
    )
    empty = and_(Review.analysis_status == "COMPLETED",
                 ~live.where(Complaint.status != "CANCELLED").exists())
    latest = select(Run.id).where(
        Run.review_id == Review.id, Run.hotel_id == Review.hotel_id, Run.started_at <= observed,
    ).order_by(Run.attempt_number.desc()).limit(1).correlate(Review).scalar_subquery()
    outcome = select(Step.structured_result["outcome"].astext).where(
        Step.analysis_run_id == Run.id, Step.status == "COMPLETED", Step.completed_at <= observed,
    ).order_by(Step.step_number.desc()).limit(1).correlate(Run).scalar_subquery()
    confirmed = select(Run.id).where(
        Run.id == latest, or_(
            and_(Run.manual_decision == "NO_COMPLAINT", Run.reviewed_at <= observed),
            and_(Run.manual_decision.is_(None), Run.status == "COMPLETED", outcome == "NO_COMPLAINT"),
        ),
    ).exists()
    # Stream scoped facts in bounded batches. PostgreSQL can interpret a zone
    # name such as CET as a fixed abbreviation instead of the ZoneInfo rules.
    rows = await session.stream(
        select(ReviewSource.code, Review.created_at, Review.analysis_status, empty, confirmed, live.exists())
        .select_from(Review).join(Review.source)
        .where(*scope, Review.created_at >= window.start, Review.created_at < window.stop)
        .execution_options(yield_per=100)
    )
    source, daily = Counter(), Counter()
    status = Counter(dict.fromkeys(AnalysisStatus, 0))
    without = no_complaint = cancelled = 0
    async for code, created, state, missing, genuine, has_tickets in rows:
        source[code] += 1
        daily[local_day(created, zone, window)] += 1
        status[state] += 1
        if missing:
            without += 1
            no_complaint += genuine
            cancelled += has_tickets
    return Reviews(submitted=status.total(), by_source=source, by_day=dict(sorted(daily.items())),
                   analysis_status=status,
                   completed_without_valid_complaints=without, confirmed_no_complaint=no_complaint,
                   cancelled_only=cancelled)


async def analysis(session, scope, window, observed, hotel_id):
    runs = select(Run.id).join(Run.review).where(
        *scope, Run.started_at >= window.start, Run.started_at < window.stop,
    )
    states = Counter(dict.fromkeys(AnalysisStatus, 0))
    duration = None
    rows = await session.execute(
        select(Run.status, func.count(), func.avg(func.extract("epoch", Run.completed_at - Run.started_at)))
        .where(Run.id.in_(runs)).group_by(Run.status)
    )
    for state, count, mean in rows:
        states[state] = count
        if state == "COMPLETED":
            duration = mean

    steps = select(Step.id).where(Step.analysis_run_id.in_(runs), Step.created_at <= observed)
    policy = Step.structured_result["policy_version"].astext
    grouping = Step.layer, Step.model_name, Step.prompt_version, policy
    completed = Step.status == "COMPLETED"
    rows = await session.execute(
        select(*grouping, func.count(), func.count().filter(completed),
               func.count().filter(Step.status == "FAILED"), func.avg(Step.duration_ms).filter(completed),
               func.count().filter(completed, Step.structured_result["outcome"].astext == "ESCALATE"))
        .where(Step.id.in_(steps)).group_by(*grouping).order_by(*grouping)
    )
    versions = []
    first = second = eligible = escalated = 0
    for layer, model, prompt, version, count, done, failed, latency, routed in rows:
        if layer == "DECISIONS_API":
            first += count
            eligible += done
            escalated += routed
        else:
            second += count
        mock = model in ("MOCK_DECISIONS", "MOCK_REASONING")
        versions.append(Version(
            layer=layer, model=model, prompt=prompt, policy=version or "UNKNOWN",
            provider_profile="synthetic_mock" if mock else "unknown",
            executions=count, completed=done, failed=failed, mean_latency_ms=latency,
        ))

    links = select(Complaint.id).where(Complaint.hotel_id == hotel_id,
                                       Complaint.deleted_at.is_(None), Complaint.created_at <= observed)
    issues = select(Issue.id).where(
        Issue.analysis_step_id.in_(steps), Issue.created_at <= observed,
        or_(Issue.complaint_id.is_(None), Issue.complaint_id.in_(links)),
    )
    human = Issue.decided_by.is_not(None)
    dispositions = Counter(dict.fromkeys(IssueDisposition, 0))
    accepted = rejected = auto = 0
    for state, manual, count in await session.execute(
        select(Issue.disposition, human, func.count()).where(Issue.id.in_(issues))
        .group_by(Issue.disposition, human)
    ):
        dispositions[state] += count
        if manual and state in ("MATCHED", "CREATED"):
            accepted += count
        elif manual and state == "REJECTED":
            rejected += count
        elif not manual and state == "CREATED":
            auto += count

    target = Feedback.analysis_issue_id
    kind = Feedback.feedback_type
    visible = [Feedback.analysis_step_id.in_(steps), Feedback.created_at <= observed,
               or_(Feedback.complaint_id.is_(None), Feedback.complaint_id.in_(links)),
               or_(target.is_(None), target.in_(issues))]
    records = Counter(dict.fromkeys(FeedbackType, 0))
    records.update(dict((await session.execute(
        select(kind, func.count()).where(*visible).group_by(kind)
    )).all()))
    distinct = func.count(target.distinct())
    department, severity = kind == "WRONG_DEPARTMENT", kind == "WRONG_SEVERITY"
    evaluated, corrected, routes, levels = (await session.execute(
        select(distinct, distinct.filter(or_(department, severity)),
               distinct.filter(department), distinct.filter(severity)).where(*visible)
    )).one()
    total = dispositions.total()
    decided = accepted + rejected
    return Analysis(
        attempts=states.total(), outcomes=states, successful=states["COMPLETED"], failed=states["FAILED"],
        mean_completed_seconds=duration, layer_one=first, layer_two=second, versions=tuple(versions),
        escalation=Rate.of(escalated, eligible, first), predictions=total, dispositions=dispositions,
        automatic_created=auto, human_acceptance=Rate.of(accepted, decided, total),
        human_rejection=Rate.of(rejected, decided, total), feedback_records=records,
        correction=Rate.of(corrected, evaluated, total),
        department_correction=Rate.of(routes, evaluated, total),
        severity_correction=Rate.of(levels, evaluated, total),
    )
