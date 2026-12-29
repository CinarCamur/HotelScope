"""Current-scope queues and details with immutable evidence pinned to each visible version."""

from datetime import UTC, timedelta

from sqlalchemy import and_, case, func, or_, select, tuple_
from sqlalchemy.orm import aliased

from app.models import (
    AnalysisIssue, Complaint, ComplaintAssignmentHistory, ComplaintCategory, ComplaintHistory,
    Department, HotelMembership, Role,
)
from app.models.enums import ComplaintEventType, ComplaintStatus, IssueDisposition

from .access import visible_complaint
from .actors import IdentityProvider, resolve_actor
from .errors import AccessDenied, NotFound
from .events import eligible_owners, managers
from .policies import ACTIONABLE, Actor, RoleCode
from .schemas import ComplaintLookup
from .sessions import sessions
from .sla import calculate
from .sla_alerts import ledgers
from .work_schemas import (
    ComplaintDetail, HotelDetail, ManagerDetail, QueueCursor, QueueItem, QueueLookup,
    QueuePage, Suggestion,
)


def event_number():
    return (
        select(func.coalesce(func.max(ComplaintHistory.event_number), 0))
        .where(ComplaintHistory.hotel_id == Complaint.hotel_id,
               ComplaintHistory.complaint_id == Complaint.id)
        .correlate(Complaint).scalar_subquery()
    )


def confirmed():
    # Only an actual change to the route or classification invalidates confirmation.
    history, detail = ComplaintHistory, ComplaintAssignmentHistory
    latest = (
        select(history.event_type)
        .outerjoin(detail, and_(detail.hotel_id == history.hotel_id, detail.id == history.id))
        .where(
            history.hotel_id == Complaint.hotel_id, history.complaint_id == Complaint.id,
            or_(
                history.event_type == ComplaintEventType.CLASSIFIED,
                detail.previous_department_id.is_distinct_from(detail.new_department_id),
                and_(history.event_type == ComplaintEventType.CORRECTION, or_(*(
                    history.previous_values[field].astext.is_distinct_from(
                        history.new_values[field].astext
                    ) for field in ("category_id", "severity", "complaint_type")
                ))),
            ),
        )
        .order_by(history.event_number.desc()).limit(1)
        .correlate(Complaint).scalar_subquery()
    )
    return func.coalesce(latest == ComplaintEventType.CLASSIFIED, False)


def linked_issue(actor: Actor):
    conditions = [
        AnalysisIssue.hotel_id == Complaint.hotel_id,
        AnalysisIssue.review_id == Complaint.review_id,
        AnalysisIssue.complaint_id == Complaint.id,
        AnalysisIssue.disposition.in_((IssueDisposition.CREATED, IssueDisposition.MATCHED)),
    ]
    if actor.role == RoleCode.DEPARTMENT_MANAGER:
        conditions.append(or_(AnalysisIssue.predicted_department_id.is_(None),
                              AnalysisIssue.predicted_department_id == actor.department_id))
    elif actor.role != RoleCode.HOTEL_MANAGER:
        raise AccessDenied()
    return and_(*conditions)


def critical_improvement():
    # The current snapshot covers initial classification. After a change the
    # immutable prior pair preserves the obligation, even without a policy.
    prior = (
        select(ComplaintHistory.id)
        .where(
            ComplaintHistory.hotel_id == Complaint.hotel_id,
            ComplaintHistory.complaint_id == Complaint.id,
            ComplaintHistory.event_type == ComplaintEventType.CORRECTION,
            ComplaintHistory.previous_values.contains(
                {"severity": "CRITICAL", "complaint_type": "IMPROVEMENT"}
            ),
        ).correlate(Complaint).exists()
    )
    return or_(and_(Complaint.severity == "CRITICAL", Complaint.complaint_type == "IMPROVEMENT"),
               prior)


def receptionist_created():
    return (
        select(HotelMembership.id).join(HotelMembership.role)
        .where(HotelMembership.hotel_id == Complaint.hotel_id,
               HotelMembership.id == Complaint.created_by, Role.code == RoleCode.RECEPTIONIST)
        .correlate(Complaint).exists()
    )


def latest_history(column, condition):
    return (
        select(column)
        .where(ComplaintHistory.hotel_id == Complaint.hotel_id,
               ComplaintHistory.complaint_id == Complaint.id, condition)
        .order_by(ComplaintHistory.event_number.desc()).limit(1)
        .correlate(Complaint).scalar_subquery()
    )


def _projection(actor: Actor):
    pending = Complaint.status == ComplaintStatus.PENDING_APPROVAL
    proposal = ComplaintHistory.new_status == ComplaintStatus.PENDING_APPROVAL
    author = aliased(HotelMembership)
    submitter = (
        select(author.user_id)
        .where(author.hotel_id == Complaint.hotel_id,
               author.id == latest_history(ComplaintHistory.changed_by, proposal))
        .correlate(Complaint).scalar_subquery()
    )
    reviewer = managers(Complaint.hotel_id, Complaint.department_id).where(
        HotelMembership.user_id != submitter
    ).correlate(Complaint).exists()
    owner = eligible_owners(Complaint.hotel_id, Complaint.department_id).where(
        HotelMembership.id == Complaint.assigned_to
    ).correlate(Complaint).exists()
    frozen = and_(pending, or_(~reviewer, and_(Complaint.assigned_to.is_not(None), ~owner)))
    return (
        select(
            Complaint.id.label("complaint_id"), Complaint.status, Complaint.created_at,
            Complaint.sla_policy_id, Complaint.resolved_at, func.statement_timestamp().label("as_of"),
            Complaint.department_id, Department.code.label("department_code"),
            Complaint.category_id, ComplaintCategory.code.label("category_code"),
            Complaint.severity, Complaint.complaint_type, Complaint.assigned_to,
            Complaint.response_due_at, Complaint.due_at, event_number().label("event_number"),
            confirmed().label("confirmed"), receptionist_created().label("reception"),
            critical_improvement().label("critical_improvement"), Complaint.first_response_at,
            case((pending, latest_history(ComplaintHistory.id, proposal))).label("submission_event_id"),
            latest_history(ComplaintHistory.final_due_at,
                           ComplaintHistory.event_type == ComplaintEventType.FINAL_DEADLINE
                           ).label("final_due_at"),
            frozen.label("frozen"),
        )
        .select_from(Complaint).join(Complaint.review)
        .outerjoin(Complaint.department).outerjoin(Complaint.category)
        .where(*visible_complaint(actor))
    )


def _item(row, events) -> QueueItem:
    values = {key: row._mapping[key] for key in QueueItem.model_fields if key in row._mapping}
    values["needs_confirmation"] = row.reception and not row.confirmed
    base = row.created_at.astimezone(UTC)
    values["critical_improvement_response_base"] = (
        base + timedelta(minutes=5) if row.critical_improvement else None
    )
    values["critical_improvement_action_due_at"] = (
        base + timedelta(hours=24) if row.critical_improvement else None
    )
    reason = None
    if row.due_at is None:
        reason = "INCOMPLETE" if not row.severity or not row.complaint_type else "NO_POLICY"
    return QueueItem(**values, unmeasured_reason=reason, sla=calculate(row, events, row.as_of).timing)


class QueueService:
    def __init__(self, identity: IdentityProvider):
        self._identity = identity

    async def queue(self, data: dict) -> QueuePage:
        request = QueueLookup.parse(data)
        async with sessions.begin() as session:
            actor = await resolve_actor(session, self._identity, request.hotel_id)
            query = _projection(actor).where(
                Complaint.status.in_((*ACTIONABLE, ComplaintStatus.PENDING_APPROVAL)),
            )
            if request.department_id is not None:
                if actor.role != RoleCode.HOTEL_MANAGER and request.department_id != actor.department_id:
                    raise AccessDenied()
                query = query.where(Complaint.department_id == request.department_id)
            if request.assignment == "mine":
                query = query.where(Complaint.assigned_to == actor.membership_id)
            elif request.assignment == "unassigned":
                query = query.where(Complaint.assigned_to.is_(None))
            if request.after:
                query = query.where(tuple_(Complaint.created_at, Complaint.id) > (
                    request.after.created_at, request.after.complaint_id,
                ))
            rows = (await session.execute(
                query.order_by(Complaint.created_at, Complaint.id).limit(request.limit + 1)
            )).all()
            page = rows[:request.limit]
            versions = {row.complaint_id: row.event_number for row in page}
            history = await ledgers(session, actor.hotel_id, versions) if versions else {}
            items = tuple(_item(row, history[row.complaint_id]) for row in page)
            cursor = None
            if len(rows) > request.limit:
                cursor = QueueCursor(created_at=items[-1].created_at, complaint_id=items[-1].complaint_id)
            result = QueuePage(items=items, next_cursor=cursor)
        return result

    async def detail(self, data: dict) -> ComplaintDetail:
        request = ComplaintLookup.parse(data)
        async with sessions.begin() as session:
            actor = await resolve_actor(session, self._identity, request.hotel_id)
            query = _projection(actor).where(Complaint.id == request.complaint_id)
            if actor.role == RoleCode.HOTEL_MANAGER:
                query = query.add_columns(Complaint.location, Complaint.review_id,
                                          Complaint.title, Complaint.description)
            else:
                # Free-form guest text is never selected for a departmental reader.
                safe = Complaint.location.op("~")(r"^(Room ([0-9]{1,4}[A-Z]?|[A-Z])|Floor [0-9]{1,2})$")
                query = query.add_columns(case((safe, Complaint.location)).label("location"))
            if actor.role in (RoleCode.HOTEL_MANAGER, RoleCode.DEPARTMENT_MANAGER):
                query = query.outerjoin(AnalysisIssue, linked_issue(actor)).add_columns(
                    AnalysisIssue.id.label("issue_id"), AnalysisIssue.predicted_department_id,
                    AnalysisIssue.predicted_category_id, AnalysisIssue.predicted_severity,
                    AnalysisIssue.predicted_type,
                ).order_by(AnalysisIssue.id)
            rows = (await session.execute(query)).all()
            if not rows:
                raise NotFound()
            row = rows[0]
            history = await ledgers(session, actor.hotel_id, {row.complaint_id: row.event_number})
            values = _item(row, history[row.complaint_id]).model_dump() | dict(location=row.location)
            if actor.role == RoleCode.STAFF:
                result = ComplaintDetail(**values)
            else:
                values["suggestions"] = tuple(Suggestion(
                    issue_id=r.issue_id, department_id=r.predicted_department_id,
                    category_id=r.predicted_category_id, severity=r.predicted_severity,
                    complaint_type=r.predicted_type,
                ) for r in rows if r.issue_id is not None)
                if actor.role == RoleCode.HOTEL_MANAGER:
                    result = HotelDetail(**values, review_id=row.review_id,
                                         title=row.title, description=row.description)
                else:
                    result = ManagerDetail(**values)
        return result
