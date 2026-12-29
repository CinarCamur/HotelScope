"""Transactional complaint transitions and independent approval."""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models import Complaint, ComplaintHistory, Department, HotelMembership, Review, Role
from app.models.enums import ComplaintEventType as Event, ComplaintStatus as Status

from .access import visible_complaint
from .actors import IdentityProvider, resolve_actor
from .classification import validate_route
from .errors import AccessDenied, BusinessError, Conflict, InvalidInput, NotFound
from .events import (
    append_history, eligible_owners, notify_decision, notify_pending, notify_return, update_snapshot,
)
from .lifecycle_rules import Evidence, inspect_history, transition
from .lifecycle_schemas import (
    ActionPlan, Cancellation, Deadline, Decision, Reasoned, ReturnDecision, Solution, Transition,
)
from .policies import ACTIONABLE, Actor, ComplaintScope, RoleCode
from .queues import confirmed, critical_improvement, receptionist_created
from .sessions import sessions
from .sla_alerts import evaluate_locked
from .work_schemas import ChangeReceipt


class LifecycleService:
    def __init__(self, identity: IdentityProvider):
        self._identity = identity

    async def start(self, data: dict) -> ChangeReceipt:
        return await self._execute("start", Transition.parse(data))

    async def resolve(self, data: dict) -> ChangeReceipt:
        return await self._execute("resolve", Solution.parse(data))

    async def submit(self, data: dict) -> ChangeReceipt:
        return await self._execute("submit", Solution.parse(data))

    async def approve(self, data: dict) -> ChangeReceipt:
        return await self._execute("approve", Decision.parse(data))

    async def reject(self, data: dict) -> ChangeReceipt:
        return await self._execute("reject", ReturnDecision.parse(data))

    async def withdraw(self, data: dict) -> ChangeReceipt:
        return await self._execute("withdraw", ReturnDecision.parse(data))

    async def cancel(self, data: dict) -> ChangeReceipt:
        return await self._execute("cancel", Cancellation.parse(data))

    async def reactivate(self, data: dict) -> ChangeReceipt:
        return await self._execute("reactivate", Reasoned.parse(data))

    async def reopen(self, data: dict) -> ChangeReceipt:
        return await self._execute("reopen", Reasoned.parse(data))

    async def establish_deadline(self, data: dict) -> ChangeReceipt:
        return await self._execute("deadline", Deadline.parse(data))

    async def revise_deadline(self, data: dict) -> ChangeReceipt:
        return await self._execute("revise", Deadline.parse(data))

    async def record_action(self, data: dict) -> ChangeReceipt:
        return await self._execute("action", ActionPlan.parse(data))

    async def _execute(self, command: str, request: Transition) -> ChangeReceipt:
        for attempt in range(3):
            try:
                async with sessions.begin() as session:
                    actor = await resolve_actor(session, self._identity, request.hotel_id)
                    ticket = await _lock(session, actor, request)
                    evidence, last = await read_evidence(session, ticket)
                    if last != request.expected_event_number:
                        raise Conflict()
                    instant = await session.scalar(select(func.clock_timestamp()))
                    if command in ("resolve", "submit", "cancel", "approve", "revise"):
                        # Score the outgoing interval or expiring target while it still applies.
                        # A submission exactly at 24 hours still earns provisional credit.
                        await evaluate_locked(session, ticket, instant, completing=command == "resolve",
                                              outgoing_staff_only=command == "submit")
                    event = await _apply(session, actor, ticket, command, request, evidence, instant)
                    await evaluate_locked(session, ticket, instant)
                    result = ChangeReceipt(complaint_id=ticket.id, event_number=event.event_number)
                return result
            except DBAPIError as error:
                if getattr(error.orig, "sqlstate", None) not in ("40P01", "40001") or attempt == 2:
                    raise BusinessError("Lifecycle update failed") from None


async def _lock(session: AsyncSession, actor: Actor, request: Transition) -> Complaint:
    ids = {request.complaint_id}
    if isinstance(request, Cancellation) and request.duplicate_of_id:
        ids.add(request.duplicate_of_id)
    visible = (*visible_complaint(actor), Complaint.id.in_(ids))
    parents = dict((await session.execute(
        select(Complaint.id, Complaint.review_id).join(Complaint.review).where(*visible)
    )).all())
    if parents.keys() != ids:
        raise NotFound()
    reviews = set(parents.values())
    locked = set(await session.scalars(
        select(Review.id).where(Review.hotel_id == actor.hotel_id, Review.id.in_(reviews),
                                Review.deleted_at.is_(None)).order_by(Review.id).with_for_update()
    ))
    if reviews != locked:
        raise NotFound()
    tickets = {row.id: row for row in await session.scalars(
        select(Complaint).join(Complaint.review).where(*visible, Complaint.review_id.in_(reviews))
        .order_by(Complaint.id).with_for_update(of=Complaint)
    )}
    if {key: row.review_id for key, row in tickets.items()} != parents:
        raise NotFound()
    ticket = tickets[request.complaint_id]
    if len(ids) == 2:
        original = tickets[request.duplicate_of_id]
        scope = ComplaintScope(ticket.hotel_id, ticket.department_id, ticket.assigned_to, ticket.status)
        if not scope.can_supervise(actor):
            raise AccessDenied()
        if original.status == Status.CANCELLED or await _has_duplicates(session, ticket):
            raise Conflict()
    return ticket


async def _has_duplicates(session: AsyncSession, ticket: Complaint) -> bool:
    # A reactivated duplicate may later be cancelled again for an unrelated reason.
    later = aliased(ComplaintHistory)
    return bool(await session.scalar(
        select(ComplaintHistory.id).join(ComplaintHistory.complaint)
        .where(ComplaintHistory.hotel_id == ticket.hotel_id,
               ComplaintHistory.duplicate_of_id == ticket.id, Complaint.status == Status.CANCELLED,
               ~select(later.id).where(
                   later.hotel_id == ticket.hotel_id, later.complaint_id == ComplaintHistory.complaint_id,
                   later.event_type == Event.STATUS, later.event_number > ComplaintHistory.event_number,
               ).exists()).limit(1)
    ))


async def read_evidence(session: AsyncSession, ticket: Complaint) -> tuple[Evidence, int]:
    # Membership roles and user IDs are immutable. Include closed memberships.
    rows = (await session.execute(
        select(ComplaintHistory, HotelMembership.user_id, Role.code)
        .select_from(ComplaintHistory).outerjoin(ComplaintHistory.actor).outerjoin(HotelMembership.role)
        .where(ComplaintHistory.hotel_id == ticket.hotel_id, ComplaintHistory.complaint_id == ticket.id)
        .order_by(ComplaintHistory.event_number)
    )).all()
    return inspect_history(ticket, rows), len(rows)


async def repair_links(
    session: AsyncSession, actor: Actor, ticket: Complaint, instant: datetime,
    number: int, reason: str, *, clear_owner: bool,
) -> int:
    """Repair on return to running work. Closed work retains attribution."""
    department = ticket.department_id
    if department is not None and not await session.scalar(select(Department.id).where(
        Department.hotel_id == ticket.hotel_id, Department.id == department,
        Department.is_active, Department.deleted_at.is_(None),
    )):
        department = None
    if department == ticket.department_id:
        if not ticket.assigned_to or (not clear_owner and await session.scalar(
            eligible_owners(ticket.hotel_id, department).where(HotelMembership.id == ticket.assigned_to)
        )):
            return number

    previous = ticket.department_id, ticket.assigned_to
    category = ticket.category_id if department is None else None
    values = dict(department_id=department, assigned_to=None, assigned_by=None, assigned_at=None)
    if category:
        values["category_id"] = None
    await update_snapshot(session, ticket, instant, values)
    assignment = ComplaintHistory(event_type=Event.ASSIGNMENT, reason=reason)
    await append_history(session, ticket, assignment, actor_id=actor.membership_id, instant=instant,
                         expected_last=number, previous_assignment=previous)
    number += 1
    if category:
        correction = ComplaintHistory(
            event_type=Event.CORRECTION, reason=reason,
            previous_values={"category_id": str(category)}, new_values={"category_id": None},
        )
        await append_history(session, ticket, correction, actor_id=actor.membership_id,
                             instant=instant, expected_last=number)
        number += 1
    return number


async def _apply(
    session: AsyncSession, actor: Actor, ticket: Complaint, command: str, request: Transition,
    evidence: Evidence, instant: datetime,
) -> ComplaintHistory:
    number = request.expected_event_number
    scope = ComplaintScope(ticket.hotel_id, ticket.department_id, ticket.assigned_to, ticket.status)
    if isinstance(request, (Deadline, ActionPlan)):
        plan = isinstance(request, ActionPlan)
        if plan and not (scope.can_supervise(actor) or scope.owns(actor)):
            raise AccessDenied()
        if request.final_due_at is not None and actor.role != RoleCode.HOTEL_MANAGER:
            raise AccessDenied()
        allowed = ACTIONABLE if plan else (*ACTIONABLE, Status.PENDING_APPROVAL)
        if (ticket.status not in allowed
                or not await session.scalar(select(critical_improvement()).select_from(Complaint)
                                            .where(Complaint.id == ticket.id,
                                                   Complaint.hotel_id == ticket.hotel_id))):
            raise Conflict()
        if request.final_due_at is not None:
            if request.final_due_at <= instant:
                raise InvalidInput()
            if ((command == "revise") != (evidence.final_due_at is not None)
                    or request.final_due_at == evidence.final_due_at):
                raise Conflict()
            event = ComplaintHistory(event_type=Event.FINAL_DEADLINE, reason=request.reason,
                                     final_due_at=request.final_due_at)
            await append_history(session, ticket, event, actor_id=actor.membership_id,
                                 instant=instant, expected_last=number)
            if not plan:
                return event
            number += 1
        elif evidence.final_due_at is None:
            raise Conflict()
        event = ComplaintHistory(event_type=Event.ACTION_PLAN, reason=request.reason,
                                 interim_measure=request.interim_measure, action_plan=request.action_plan)
        await append_history(session, ticket, event, actor_id=actor.membership_id,
                             instant=instant, expected_last=number)
        return event

    destination = transition(command, scope, actor)
    event = ComplaintHistory(event_type=Event.STATUS, previous_status=ticket.status,
                             new_status=destination, reason=getattr(request, "reason", None))
    if isinstance(request, Decision):
        evidence.check_decision(command, request.submission_event_id, actor)
        event.submission_event_id = request.submission_event_id
        event.decision = command.upper()

    if command in ("resolve", "submit", "approve"):
        reception, verified, critical = (await session.execute(
            select(receptionist_created(), confirmed(), critical_improvement()).select_from(Complaint)
            .where(Complaint.id == ticket.id, Complaint.hotel_id == ticket.hotel_id)
        )).one()
        evidence.check_solution(command, ticket, reception and not verified, critical, instant)
        await validate_route(session, actor.hotel_id, ticket.department_id, None)

    values = dict(status=destination)
    if command == "start" and ticket.first_response_at is None:
        values["first_response_at"] = instant
    elif destination == Status.RESOLVED:
        solution = request.solution if command == "resolve" else evidence.submission.submitted_solution
        event.resolution_note = solution
        values.update(resolved_at=instant, resolution_note=solution)
    elif command == "submit":
        event.submitted_solution = request.solution
    elif command == "cancel":
        event.cancellation_code = request.cancellation_code
        event.duplicate_of_id = request.duplicate_of_id
    elif command in ("reopen", "reactivate", "reject", "withdraw"):
        if command == "reopen":
            values.update(resolved_at=None, resolution_note=None)
        number = await repair_links(session, actor, ticket, instant, number, request.reason,
                                    clear_owner=command == "reactivate")

    await update_snapshot(session, ticket, instant, values)
    await append_history(session, ticket, event, actor_id=actor.membership_id,
                         instant=instant, expected_last=number)
    if command == "submit":
        await notify_pending(session, ticket, event, actor.user_id)
    elif isinstance(request, Decision):
        await notify_decision(session, ticket, event, evidence.submission)
    elif command in ("reactivate", "reopen"):
        await notify_return(session, ticket, event)
    return event
