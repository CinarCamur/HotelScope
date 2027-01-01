"""Hotel-local eligibility changes affecting live and frozen work."""

import logging
from uuid import uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import DBAPIError

from app.models import Complaint, Department, HotelMembership, Review, Role, User
from app.models.enums import ComplaintStatus as Status

from .actors import IdentityProvider, recheck_actor, resolve_actor, resolve_snapshot_actor
from .errors import AccessDenied, BusinessError, Conflict, NotFound
from .events import notify_pending
from .lifecycle import repair_links
from .lifecycle_schemas import Deactivation, Retirement
from .policies import ACTIONABLE, RoleCode
from .sessions import write_transaction
from .sla_alerts import evaluate_locked, ledgers

logger = logging.getLogger(__name__)


class DeactivationService:
    def __init__(self, identity: IdentityProvider):
        self._identity = identity

    async def deactivate_membership(self, data: dict) -> None:
        await self._execute(Deactivation.parse(data))

    async def retire_department(self, data: dict) -> None:
        await self._execute(Retirement.parse(data))

    async def _execute(self, request: Deactivation | Retirement) -> None:
        for _ in range(3):
            try:
                async with write_transaction(self._identity) as session:
                    if isinstance(request, Deactivation):
                        actor, subject = await _lock_users(session, self._identity, request)
                        await _deactivate(session, actor, request, subject)
                    else:
                        actor = await resolve_actor(session, self._identity, request.hotel_id, exclusive=True)
                        if actor.role != RoleCode.HOTEL_MANAGER:
                            raise AccessDenied()
                        await _retire(session, actor, request)
                return
            except DBAPIError as error:
                if getattr(error.orig, "sqlstate", None) not in ("40P01", "40001"):
                    break
        raise BusinessError("Eligibility update failed")


async def _lock_users(session, identity, request):
    # Pre-scope immutable identifiers only. Both users are referenced by
    # mandatory evidence, so acquire both before locking the hotel.
    actor = await resolve_snapshot_actor(session, identity, request.hotel_id)
    if actor.role != RoleCode.HOTEL_MANAGER:
        raise AccessDenied()
    subject = await session.scalar(select(HotelMembership.user_id).where(
        HotelMembership.id == request.membership_id, HotelMembership.hotel_id == request.hotel_id,
    ))
    if subject is None:
        raise NotFound()
    await session.execute(select(User.id).where(User.id.in_((actor.user_id, subject)))
                          .order_by(User.id).with_for_update())
    if await resolve_actor(session, identity, request.hotel_id, exclusive=True) != actor:
        raise AccessDenied()
    return actor, subject


def _live(hotel_id):
    return (
        Complaint.hotel_id == hotel_id, Complaint.deleted_at.is_(None),
        Review.hotel_id == hotel_id, Review.deleted_at.is_(None),
        Complaint.status.in_((*ACTIONABLE, Status.PENDING_APPROVAL)),
    )


async def _deactivate(session, actor, request, locked_user, *, replacement_role=None):
    emergency = isinstance(request, Deactivation) and request.emergency
    row = (await session.execute(select(HotelMembership, Role.code).join(HotelMembership.role).where(
        HotelMembership.hotel_id == actor.hotel_id, HotelMembership.id == request.membership_id,
        HotelMembership.user_id == locked_user,
    ).with_for_update(of=HotelMembership))).one_or_none()
    if row is None:
        raise NotFound()
    member, role = row
    if not member.is_active or (
        replacement_role is not None and member.role_id == replacement_role
        and member.department_id == request.department_id
    ):
        raise Conflict()

    # Losing a reviewer can freeze a proposal even when its owner is eligible.
    affected = [Complaint.assigned_to == member.id]
    if role == RoleCode.HOTEL_MANAGER:
        affected.append(Complaint.status.in_((*ACTIONABLE, Status.PENDING_APPROVAL)))
    elif role == RoleCode.DEPARTMENT_MANAGER:
        affected.append(Complaint.department_id == member.department_id)
    relevant = (*_live(actor.hotel_id), or_(*affected))
    await session.execute(
        select(Review.id).select_from(Complaint).join(Complaint.review)
        .where(*relevant).order_by(Review.id).with_for_update(of=Review)
    )
    tickets = (await session.scalars(
        select(Complaint).join(Complaint.review).where(*relevant)
        .order_by(Complaint.id).with_for_update(of=Complaint)
    )).all()
    await recheck_actor(session, actor)
    instant = await session.scalar(select(func.clock_timestamp()))
    pending = []
    history = await ledgers(session, actor.hotel_id, {ticket.id: ticket for ticket in tickets})
    deferred = set()
    for ticket in tickets:
        disabled_owner = ticket.assigned_to == member.id
        if not disabled_owner and ticket.status != Status.PENDING_APPROVAL:
            continue
        if ticket.status == Status.PENDING_APPROVAL and disabled_owner and not emergency:
            raise Conflict()
        # Decide before writing anything to this ticket. Only an evidence failure
        # can defer cleanup. Database and required delivery failures still abort.
        result = history[ticket.id].evaluate(ticket, instant)
        if result.timing is None:
            if not emergency:
                raise Conflict()
            deferred.add(ticket.id)
            logger.warning("Emergency cleanup requires manager review for complaint %s", ticket.id)
            continue
        evidence = result.evidence
        if ticket.status == Status.PENDING_APPROVAL:
            pending.append((ticket, evidence))
        else:
            await repair_links(session, actor, ticket, instant, evidence.event_number,
                               request.reason, clear_owner=True)
            del history[ticket.id]  # Re-read the appended repair for escalation.

    await session.execute(
        update(HotelMembership).where(HotelMembership.hotel_id == actor.hotel_id,
                                      HotelMembership.id == member.id)
        .values(is_active=False, deactivated_at=instant,
                updated_at=func.greatest(HotelMembership.updated_at, instant))
    )
    replacement = None
    if replacement_role is not None:
        await session.flush()
        replacement = uuid4()
        session.add(HotelMembership(
            id=replacement, hotel_id=actor.hotel_id, user_id=locked_user, role_id=replacement_role,
            department_id=request.department_id, joined_at=instant, created_at=instant, updated_at=instant,
        ))
        await session.flush()

    # Check the resulting manager set after the old row has left the unique
    # index, before delivering notices to the resulting roster.
    if await session.scalar(select(func.public.auth_membership_event(
        actor.membership_id, member.id, replacement, emergency, uuid4(),
    ))) is not True:
        raise Conflict()
    for ticket, evidence in pending:
        await notify_pending(session, ticket, evidence.submission, evidence.submitter_user,
                             instant=instant)
    for ticket in tickets:
        if ticket.id not in deferred:
            await evaluate_locked(session, ticket, instant, strict=False, ledger=history.get(ticket.id))
    return replacement


async def _retire(session, actor, request):
    department = await session.scalar(select(Department).where(
        Department.hotel_id == request.hotel_id, Department.id == request.department_id,
        Department.deleted_at.is_(None),
    ).with_for_update())
    await recheck_actor(session, actor)
    if department is None:
        raise NotFound()
    if (not department.is_active or await session.scalar(select(HotelMembership.id).where(
        HotelMembership.hotel_id == request.hotel_id, HotelMembership.is_active,
        HotelMembership.department_id == department.id,
    ).limit(1)) or await session.scalar(
        select(Complaint.id).join(Complaint.review)
        .where(*_live(request.hotel_id), Complaint.department_id == department.id).limit(1)
    )):
        raise Conflict()
    department.is_active = False
