"""Hotel-local eligibility changes affecting live and frozen work."""

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import DBAPIError

from app.models import Complaint, Department, HotelMembership, Review, Role, User
from app.models.enums import ComplaintStatus as Status

from .actors import IdentityProvider, principal_id, resolve_actor
from .errors import AccessDenied, BusinessError, Conflict, NotFound
from .events import active_members, notify_pending
from .lifecycle import read_evidence, repair_links
from .lifecycle_schemas import Deactivation, Retirement
from .policies import ACTIONABLE, RoleCode
from .sessions import sessions
from .sla_alerts import evaluate_locked


class DeactivationService:
    def __init__(self, identity: IdentityProvider):
        self._identity = identity

    async def deactivate_membership(self, data: dict) -> None:
        await self._execute(Deactivation.parse(data))

    async def retire_department(self, data: dict) -> None:
        await self._execute(Retirement.parse(data))

    async def _execute(self, request: Deactivation | Retirement) -> None:
        for attempt in range(3):
            try:
                async with sessions.begin() as session:
                    if isinstance(request, Deactivation):
                        locked_user = await _lock_user(session, self._identity, request)
                    actor = await resolve_actor(session, self._identity, request.hotel_id, exclusive=True)
                    if actor.role != RoleCode.HOTEL_MANAGER:
                        raise AccessDenied()
                    if isinstance(request, Deactivation):
                        if locked_user is None:
                            raise NotFound()
                        await _deactivate(session, actor, request, locked_user)
                    else:
                        await _retire(session, request)
                return
            except DBAPIError as error:
                if getattr(error.orig, "sqlstate", None) not in ("40P01", "40001") or attempt == 2:
                    raise BusinessError("Eligibility update failed") from None


async def _lock_user(session, identity, request):
    # Pre-scope the user lock. Recheck authority under the exclusive hotel lock.
    allowed = active_members(request.hotel_id).where(
        HotelMembership.user_id == principal_id(identity),
        Role.code == RoleCode.HOTEL_MANAGER, HotelMembership.department_id.is_(None),
    ).correlate(None).exists()
    return await session.scalar(
        select(User.id).join(User.memberships)
        .where(HotelMembership.id == request.membership_id,
               HotelMembership.hotel_id == request.hotel_id, allowed)
        .with_for_update(of=User)
    )


def _live(hotel_id):
    return (
        Complaint.hotel_id == hotel_id, Complaint.deleted_at.is_(None),
        Review.hotel_id == hotel_id, Review.deleted_at.is_(None),
        Complaint.status.in_((*ACTIONABLE, Status.PENDING_APPROVAL)),
    )


async def _deactivate(session, actor, request, locked_user):
    row = (await session.execute(select(HotelMembership, Role.code).join(HotelMembership.role).where(
        HotelMembership.hotel_id == actor.hotel_id, HotelMembership.id == request.membership_id,
        HotelMembership.user_id == locked_user,
    ).with_for_update(of=HotelMembership))).one_or_none()
    if row is None:
        raise NotFound()
    member, role = row
    if not member.is_active:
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
    instant = await session.scalar(select(func.clock_timestamp()))
    pending = []
    for ticket in tickets:
        disabled_owner = ticket.assigned_to == member.id
        if ticket.status == Status.PENDING_APPROVAL and disabled_owner and not request.emergency:
            raise Conflict()
        if ticket.status == Status.PENDING_APPROVAL:
            evidence, _ = await read_evidence(session, ticket)
            pending.append((ticket, evidence))
        elif disabled_owner:
            _, number = await read_evidence(session, ticket)
            await repair_links(session, actor, ticket, instant, number, request.reason, clear_owner=True)

    await session.execute(
        update(HotelMembership).where(HotelMembership.hotel_id == actor.hotel_id,
                                      HotelMembership.id == member.id)
        .values(is_active=False, deactivated_at=instant,
                updated_at=func.greatest(HotelMembership.updated_at, instant))
    )
    for ticket, evidence in pending:
        await notify_pending(session, ticket, evidence.submission, evidence.submitter_user,
                             instant=instant)
    for ticket in tickets:
        await evaluate_locked(session, ticket, instant, strict=False)


async def _retire(session, request):
    department = await session.scalar(select(Department).where(
        Department.hotel_id == request.hotel_id, Department.id == request.department_id,
        Department.deleted_at.is_(None),
    ).with_for_update())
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
