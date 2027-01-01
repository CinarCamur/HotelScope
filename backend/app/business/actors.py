"""Resolve authority inside the operation's transaction, never from its payload."""

from typing import Protocol
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authentication.credentials import InvalidCredentials
from app.authentication.passwords import CredentialsUnavailable
from app.authentication.sessions import _SessionIdentity
from app.models import Department, Hotel, HotelMembership, Role, User

from .errors import AccessDenied
from .policies import Actor, RoleCode

# Scoped to one AsyncSession per attempt. Never put the binding on an Actor.
WRITER = "hotelscope.writer"


class IdentityProvider(Protocol):
    """Only the subject is public. Protected services require the concrete session adapter."""

    def current_user_id(self) -> UUID: ...


def principal_id(identity: IdentityProvider) -> UUID:
    user_id = identity.current_user_id()
    if not isinstance(user_id, UUID) or user_id.version != 4:
        raise AccessDenied()
    return user_id


def session_binding(session: AsyncSession, identity: IdentityProvider) -> tuple[UUID, UUID]:
    """Only the adapter from login or passive restoration carries a server binding."""
    if type(identity) is not _SessionIdentity or session.info.get(WRITER, identity) is not identity:
        raise InvalidCredentials()
    subject = identity.current_user_id()
    binding = identity._session_id
    if any(not isinstance(value, UUID) or value.version != 4 for value in (subject, binding)):
        raise InvalidCredentials()

    return subject, binding


async def authenticated_user_id(session: AsyncSession, identity: IdentityProvider) -> UUID:
    subject, binding = session_binding(session, identity)
    try:
        valid = await session.scalar(
            text("SELECT public.auth_session_valid(:binding, :subject)"),
            {"binding": binding, "subject": subject},
        )
    except Exception as error:
        # Let only a retrying command handle a known PostgreSQL abort. Never
        # attach driver diagnostics or the server binding to a public failure.
        if (WRITER in session.info and isinstance(error, DBAPIError)
                and getattr(error.orig, "sqlstate", None) in ("40P01", "40001")):
            raise
    else:
        if valid is not True:
            raise InvalidCredentials()
        return subject
    raise CredentialsUnavailable()


async def recheck_actor(session: AsyncSession, actor: Actor) -> None:
    """After resource locks, require the same authority used to scope those locks."""
    current = await _resolve(session, session.info[WRITER], actor.hotel_id, lock=None)
    if current != actor:
        raise AccessDenied()


async def resolve_actor(
    session: AsyncSession, identity: IdentityProvider, hotel_id: UUID, *, exclusive: bool = False,
) -> Actor:
    """Eligibility changes must request an exclusive hotel lock from the outset."""
    return await _resolve(session, identity, hotel_id, lock="exclusive" if exclusive else "shared")


async def resolve_snapshot_actor(session: AsyncSession, identity: IdentityProvider, hotel_id: UUID) -> Actor:
    """For read-only repeatable-read transactions with a pinned observation instant."""
    return await _resolve(session, identity, hotel_id, lock=None)


async def _resolve(session, identity, hotel_id, *, lock):
    user_id = await authenticated_user_id(session, identity)

    # Only granted user columns participate. No ORM identity or lazy graph escapes.
    membership_query = (
        select(HotelMembership.id, HotelMembership.department_id, Role.code, Department.is_active)
        .select_from(HotelMembership)
        .join(HotelMembership.user)
        .join(HotelMembership.role)
        .outerjoin(HotelMembership.department)
        .where(
            HotelMembership.hotel_id == hotel_id,
            HotelMembership.user_id == user_id,
            HotelMembership.is_active,
            User.is_active,
            User.deleted_at.is_(None),
            Department.deleted_at.is_(None),
        )
    )

    # Avoid locking foreign hotels. Serialize with suspension and eligibility
    # changes, then re-read fresh facts after any wait at READ COMMITTED.
    live = (Hotel.id == hotel_id, Hotel.is_active, Hotel.deleted_at.is_(None))
    if lock:
        eligible = select(Hotel.id).where(*live, membership_query.exists())
        hotel = await session.scalar(eligible.with_for_update(read=lock == "shared"))
        await authenticated_user_id(session, identity)
        if hotel is None:
            raise AccessDenied()
    else:
        # Reports and post-lock checks need only one scoped projection.
        membership_query = membership_query.join(HotelMembership.hotel).where(*live)
    membership = (await session.execute(membership_query)).one_or_none()
    if membership is None:
        raise AccessDenied()

    membership_id, department_id, code, department_active = membership
    try:
        role = RoleCode(code)
    except ValueError:
        raise AccessDenied() from None
    if role == RoleCode.HOTEL_MANAGER:
        if department_id is not None:
            raise AccessDenied()
    elif not department_active:
        raise AccessDenied()
    return Actor(user_id, membership_id, hotel_id, department_id, role)
