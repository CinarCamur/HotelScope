"""Authorized internal reporting under a single PostgreSQL observation snapshot."""

from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.models import (
    Complaint, ComplaintCategory, ComplaintHistory, Department, Hotel, HotelMembership,
    Review, ReviewSource, Role,
)

from ..access import visible_complaint
from ..actors import IdentityProvider, resolve_snapshot_actor
from ..errors import AccessDenied, BusinessError
from ..events import active_members
from ..policies import RoleCode
from ..queues import event_number, latest_history
from ..sessions import sessions
from ..sla import utc
from ..sla_alerts import ledgers
from .analysis import analysis, review_scope, review_status, reviews
from .calendar import compare, windows
from .contracts import HotelPeriod, HotelReport, Period, ReportRequest, TeamReport
from .operations import Operations, Volume, matches
from .performance import History

BATCH = 100


async def _authorize(session, actor, request):
    hotel = actor.role == RoleCode.HOTEL_MANAGER
    if not hotel and (actor.role != RoleCode.DEPARTMENT_MANAGER or request.compare
                      or request.source_id or request.department_id not in (None, actor.department_id)):
        raise AccessDenied()
    department = request.department_id or actor.department_id
    if request.department_id and not await session.scalar(select(Department.id).where(
        Department.hotel_id == actor.hotel_id, Department.id == department,
    )):
        raise AccessDenied()
    if request.category_id:
        query = select(ComplaintCategory.id).where(
            ComplaintCategory.hotel_id == actor.hotel_id, ComplaintCategory.id == request.category_id,
        )
        if department:
            query = query.where(ComplaintCategory.department_id == department)
        if not await session.scalar(query):
            raise AccessDenied()
    if request.source_id and not await session.scalar(
        select(ReviewSource.id).where(ReviewSource.id == request.source_id)
    ):
        raise AccessDenied()
    return hotel, department


async def _roster(session, actor, department):
    query = (
        active_members(actor.hotel_id)
        .where(Department.is_active, Department.deleted_at.is_(None),
               Role.code.in_((RoleCode.STAFF, RoleCode.DEPARTMENT_MANAGER)))
        .order_by(HotelMembership.id)
    )
    if department:
        query = query.where(HotelMembership.department_id == department)
    return (await session.scalars(query)).all()


def _tickets(actor, request, observed, hotel):
    note = latest_history(ComplaintHistory.resolution_note, ComplaintHistory.new_status == "RESOLVED")
    query = (
        select(Complaint.id.label("complaint_id"), Complaint.status, Complaint.created_at,
               Complaint.resolved_at, Complaint.first_response_at, Complaint.created_by,
               Complaint.department_id, Complaint.assigned_to, Complaint.category_id,
               Complaint.complaint_type, Complaint.severity, Complaint.sla_policy_id,
               Complaint.response_due_at, Complaint.due_at, event_number().label("event_number"),
               Complaint.resolution_note.is_not_distinct_from(note).label("matches_resolution"))
        .select_from(Complaint).join(Complaint.review)
        .where(*visible_complaint(actor), Complaint.created_at <= observed, Review.created_at <= observed)
        .order_by(Complaint.id).limit(BATCH)
    )
    if hotel:
        query = query.join(Review.source).add_columns(Complaint.review_id, ReviewSource.code.label("source"))
        if request.source_id:
            query = query.where(Review.source_id == request.source_id)
    for name in ("category_id", "severity", "complaint_type", "status"):
        value = getattr(request, name)
        if value is not None:
            query = query.where(getattr(Complaint, name) == value)
    # A hotel manager's department filter applies to each historical event's
    # own route. Restrict current workload and intake separately below.
    return query


async def _report(session, identity, request):
    await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    observed = utc(await session.scalar(select(func.statement_timestamp())))
    actor = await resolve_snapshot_actor(session, identity, request.hotel_id)
    hotel, department = await _authorize(session, actor, request)
    timezone = await session.scalar(select(Hotel.timezone).where(Hotel.id == actor.hotel_id))
    zone, periods = windows(request, timezone, observed)
    history = [History(window, department, hotel) for window in periods]
    volumes = [Volume() for _ in periods]
    operations = Operations(await _roster(session, actor, department))
    filtered = any((department, request.status, request.severity, request.category_id,
                    request.complaint_type, request.sla_state))
    related = set() if hotel and filtered else None
    query = page = _tickets(actor, request, observed, hotel)
    while rows := (await session.execute(page)).all():
        batch = await ledgers(session, actor.hotel_id, {r.complaint_id: r for r in rows})
        for row in rows:
            ledger = batch[row.complaint_id]
            result = ledger.evaluate(row, observed)
            if not matches(request.sla_state, result.timing, row.status):
                continue
            for activity in history:
                activity.add(row, ledger.events, result.timing)
            if department and row.department_id != department:
                continue
            operations.add(row, result, ledger.events)
            if related is not None:
                related.add(row.review_id)
            for window, volume in zip(periods, volumes):
                if window.contains(row.created_at):
                    volume.add(row, zone, window)
        if len(rows) < BATCH:
            break
        page = query.where(Complaint.id > rows[-1].complaint_id)

    snapshot = dict(observed_at=observed, timezone=timezone, workload=operations.result())
    if hotel:
        scope = review_scope(request, observed, related)
    reports = []
    for window, volume, activity in zip(periods, volumes, history):
        metrics = dict(window=window, intake=volume.result(), performance=activity.total.result(),
                       critical=activity.critical_result())
        if not hotel:
            return TeamReport(**snapshot, department_id=department, selected=Period(**metrics))
        reports.append(HotelPeriod(
            **metrics, complaints_by_source=volume.source,
            reviews=await reviews(session, scope, window, zone, observed),
            analysis=await analysis(session, scope, window, observed, actor.hotel_id),
            departments={k: v.result() for k, v in sorted(activity.departments.items())},
            assignees={k: v.result() for k, v in sorted(activity.assignees.items())},
        ))
    previous = reports[1] if request.compare else None
    return HotelReport(**snapshot, review_status=await review_status(session, scope),
                       selected=reports[0], previous=previous,
                       changes=compare(reports[0], previous) if previous else None)


class ReportService:
    def __init__(self, identity: IdentityProvider):
        self.identity = identity

    async def report(self, data: dict) -> HotelReport | TeamReport:
        request = ReportRequest.parse(data)
        try:
            async with sessions.begin() as session:
                result = await _report(session, self.identity, request)
            return result
        except DBAPIError:
            # Discard the driver context and its bound subject before raising.
            pass
        raise BusinessError("Report unavailable")
