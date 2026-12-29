"""Guarded complaint classification, routing and ownership commands."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AnalysisIssue, Complaint, ComplaintHistory, HotelMembership, Review
from app.models.enums import ComplaintEventType

from .access import visible_complaint
from .actors import IdentityProvider, resolve_actor
from .classification import evidence, policy_snapshot, validate_route
from .errors import AccessDenied, BusinessError, Conflict, InvalidInput, NotFound
from .events import append_history, eligible_owners, notify_managers, notify_owner
from .policies import ACTIONABLE, Actor, ComplaintScope, RoleCode
from .queues import confirmed, event_number, linked_issue
from .sessions import sessions
from .work_schemas import Assignment, Change, ChangeReceipt, Classification, Routing


class WorkService:
    def __init__(self, identity: IdentityProvider):
        self._identity = identity

    async def claim(self, data: dict) -> ChangeReceipt:
        return await self._execute(Change.parse(data))

    async def assign(self, data: dict) -> ChangeReceipt:
        """A required null assigned_to explicitly clears ownership."""
        return await self._execute(Assignment.parse(data))

    async def route(self, data: dict) -> ChangeReceipt:
        return await self._execute(Routing.parse(data))

    async def request_transfer(self, data: dict) -> ChangeReceipt:
        return await self._execute(Routing.parse(data), advisory=True)

    async def classify(self, data: dict) -> ChangeReceipt:
        return await self._execute(Classification.parse(data))

    async def _execute(self, request: Change, *, advisory: bool = False) -> ChangeReceipt:
        # Only retry known rolled-back transactions. The original expected
        # sequence is mandatory on every attempt, including a client retry.
        for attempt in range(3):
            try:
                async with sessions.begin() as session:
                    actor = await resolve_actor(session, self._identity, request.hotel_id)
                    ticket, is_confirmed = await _lock(session, actor, request)
                    scope = ComplaintScope(ticket.hotel_id, ticket.department_id,
                                           ticket.assigned_to, ticket.status)
                    instant = await session.scalar(select(func.clock_timestamp()))
                    if isinstance(request, Routing) and advisory:
                        await _request_transfer(session, actor, ticket, request, instant)
                        number = request.expected_event_number + 1
                    elif isinstance(request, (Routing, Classification)):
                        if not scope.can_supervise(actor):
                            raise AccessDenied()
                        number = await _classify(session, actor, ticket, request, instant, is_confirmed)
                    else:
                        if isinstance(request, Assignment):
                            if not scope.can_supervise(actor):
                                raise AccessDenied()
                            owner = request.assigned_to
                        else:
                            if actor.role not in (RoleCode.STAFF, RoleCode.DEPARTMENT_MANAGER):
                                raise AccessDenied()
                            if not scope.can_claim(actor):
                                raise Conflict()
                            owner = actor.membership_id
                        await _assign(session, actor, ticket, request, instant, owner)
                        number = request.expected_event_number + 1
                    result = ChangeReceipt(complaint_id=ticket.id, event_number=number)
                return result
            except DBAPIError as error:
                if getattr(error.orig, "sqlstate", None) not in ("40P01", "40001") or attempt == 2:
                    raise BusinessError("Complaint update failed") from None


async def _lock(session: AsyncSession, actor: Actor, request: Change) -> tuple[Complaint, bool]:
    visible = (*visible_complaint(actor), Complaint.id == request.complaint_id)
    parent = await session.scalar(
        select(Review.id).select_from(Complaint).join(Complaint.review)
        .where(*visible).with_for_update(of=Review)
    )
    if parent is None:
        raise NotFound()

    # A suggestion is optional provenance, never an instruction to apply values.
    if isinstance(request, Classification) and request.classification_issue_id is not None:
        issue = await session.scalar(
            select(AnalysisIssue.id).select_from(Complaint).join(Complaint.review)
            .join(AnalysisIssue, linked_issue(actor))
            .where(*visible, Complaint.review_id == parent,
                   AnalysisIssue.id == request.classification_issue_id)
            .with_for_update(of=AnalysisIssue)
        )
        if issue is None:
            raise NotFound()

    row = (await session.execute(
        select(Complaint, event_number(), confirmed()).join(Complaint.review)
        .where(*visible, Complaint.review_id == parent).with_for_update(of=Complaint)
    )).one_or_none()
    if row is None:
        raise NotFound()
    ticket, last, is_confirmed = row
    if ticket.status not in ACTIONABLE or last != request.expected_event_number:
        raise Conflict()
    return ticket, is_confirmed


async def _update(
    session: AsyncSession, ticket: Complaint, instant: datetime, values: dict,
) -> Complaint:
    # Use the single post-lock instant for both the snapshot and its evidence.
    return await session.scalar(
        update(Complaint)
        .where(Complaint.hotel_id == ticket.hotel_id, Complaint.id == ticket.id)
        .values(**values, updated_at=func.greatest(Complaint.created_at, Complaint.updated_at, instant))
        .returning(Complaint).execution_options(populate_existing=True, synchronize_session=False)
    )


async def _assign(
    session: AsyncSession, actor: Actor, ticket: Complaint, request: Change,
    instant: datetime, owner: UUID | None,
) -> None:
    if ticket.department_id is None or owner == ticket.assigned_to:
        raise Conflict()
    if owner is not None and not await session.scalar(
        eligible_owners(actor.hotel_id, ticket.department_id).where(HotelMembership.id == owner)
    ):
        raise InvalidInput()
    previous = ticket.department_id, ticket.assigned_to
    ticket = await _update(session, ticket, instant, dict(
        assigned_to=owner, assigned_by=actor.membership_id if owner else None,
        assigned_at=instant if owner else None,
    ))
    event = ComplaintHistory(event_type=ComplaintEventType.ASSIGNMENT, reason=request.reason)
    await append_history(session, ticket, event, actor_id=actor.membership_id, instant=instant,
                         expected_last=request.expected_event_number, previous_assignment=previous)
    if owner is not None:
        await notify_owner(session, ticket, event)


async def _request_transfer(
    session: AsyncSession, actor: Actor, ticket: Complaint, request: Routing, instant: datetime,
) -> None:
    if ticket.department_id is None or request.department_id == ticket.department_id:
        raise Conflict()
    await validate_route(session, actor.hotel_id, request.department_id, None)
    event = ComplaintHistory(event_type=ComplaintEventType.TRANSFER_REQUEST,
                             requested_department_id=request.department_id, reason=request.reason)
    await append_history(session, ticket, event, actor_id=actor.membership_id, instant=instant,
                         expected_last=request.expected_event_number)
    await notify_managers(session, ticket, event)


async def _classify(
    session: AsyncSession, actor: Actor, ticket: Complaint, request: Classification | Routing,
    instant: datetime, is_confirmed: bool,
) -> int:
    department = request.department_id or ticket.department_id
    moving = department != ticket.department_id
    category = None if moving else ticket.category_id
    severity, kind = ticket.severity, ticket.complaint_type
    confirm = reassess = False
    if isinstance(request, Routing):
        if not moving:
            raise Conflict()
    else:
        # A departing department manager can transfer but cannot classify for
        # the receiving department. A hotel manager may do both atomically.
        if moving and actor.role != RoleCode.HOTEL_MANAGER:
            raise AccessDenied()
        if "category_id" in request.model_fields_set:
            category = request.category_id
        if "severity" in request.model_fields_set:
            severity = request.severity
        if "complaint_type" in request.model_fields_set:
            kind = request.complaint_type
        confirm, reassess = request.confirm, request.reassess
        if confirm and None in (department, severity, kind):
            raise InvalidInput()
    # A retired category can stay on existing work, but cannot move with it.
    selected_category = category if moving or category != ticket.category_id else None
    await validate_route(session, actor.hotel_id, department, selected_category)

    correction = {}
    if category != ticket.category_id:
        correction["category_id"] = category
    changed = (severity, kind) != (ticket.severity, ticket.complaint_type)
    if changed or reassess:
        terms = await policy_snapshot(session, actor.hotel_id, ticket.created_at, severity, kind)
        if changed or any(getattr(ticket, field) != value for field, value in terms.items()):
            correction.update(severity=severity, complaint_type=kind, **terms)
    if not moving and not correction and (not confirm or is_confirmed):
        raise Conflict()

    previous = ticket.department_id, ticket.assigned_to
    before = {key: getattr(ticket, key) for key in correction}
    values = correction.copy()
    if moving:
        values.update(department_id=department, assigned_to=None, assigned_by=None, assigned_at=None)
    if values:
        ticket = await _update(session, ticket, instant, values)

    number = request.expected_event_number
    if moving:
        route = ComplaintHistory(event_type=ComplaintEventType.ASSIGNMENT, reason=request.reason)
        await append_history(session, ticket, route, actor_id=actor.membership_id, instant=instant,
                             expected_last=number, previous_assignment=previous)
        number += 1
        await notify_managers(session, ticket, route)
    if correction:
        event = ComplaintHistory(
            event_type=ComplaintEventType.CORRECTION, reason=request.reason,
            previous_values=evidence(before), new_values=evidence(correction),
        )
        await append_history(session, ticket, event, actor_id=actor.membership_id,
                             instant=instant, expected_last=number)
        number += 1
        await notify_managers(session, ticket, event)
    if confirm:
        event = ComplaintHistory(event_type=ComplaintEventType.CLASSIFIED, reason=request.reason,
                                 classification_issue_id=request.classification_issue_id)
        await append_history(session, ticket, event, actor_id=actor.membership_id,
                             instant=instant, expected_last=number)
        number += 1
    return number
