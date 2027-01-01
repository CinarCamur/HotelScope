"""Hotel-scoped employment changes. The operator never supplies business authority."""

from typing import Self
from uuid import UUID

from pydantic import Field, UUID4, model_validator
from sqlalchemy import select, text

from app.authentication.sessions import _digest
from app.models import Department, Role

from .actors import IdentityProvider, resolve_actor, resolve_snapshot_actor, session_binding
from .deactivation import DeactivationService, _deactivate, _lock_users
from .errors import AccessDenied, Conflict, InvalidInput
from .policies import RoleCode
from .schemas import Lookup, Text
from .sessions import run_write


class Position(Lookup):
    role: RoleCode
    department_id: UUID4 | None = None

    @model_validator(mode="after")
    def shape(self) -> Self:
        if (self.role == RoleCode.HOTEL_MANAGER) != (self.department_id is None):
            raise ValueError("Invalid department for role")
        return self


class Enrollment(Position):
    referral: str | None = Field(default=None, max_length=128, repr=False)
    email: str | None = Field(default=None, max_length=254, repr=False)

    @model_validator(mode="after")
    def one_source(self) -> Self:
        if (self.referral is None) == (self.email is None):
            raise ValueError("Provide one referral or unresolved contact")
        return self


class Replacement(Position):
    membership_id: UUID4
    reason: Text = Field(repr=False)


class Closure(Lookup):
    membership_id: UUID4
    reason: Text = Field(repr=False)


async def _validate_department(session, request):
    if request.department_id is not None and not await session.scalar(select(Department.id).where(
        Department.id == request.department_id, Department.hotel_id == request.hotel_id,
        Department.is_active, Department.deleted_at.is_(None),
    )):
        raise InvalidInput()


class MembershipService:
    def __init__(self, identity: IdentityProvider):
        self._identity = identity

    async def enroll(self, data: dict) -> UUID | None:
        """None always means private operator referral. Never look up or persist an address."""
        request = Enrollment.parse(data)
        digest = _digest(request.referral)

        async def apply(session):
            actor = await resolve_snapshot_actor(session, self._identity, request.hotel_id)
            if actor.role != RoleCode.HOTEL_MANAGER:
                raise AccessDenied()
            member = None
            if digest is not None:
                # The restricted function resolves the subject privately, locks
                # both users before the hotel and consumes the referral atomically.
                _, binding = session_binding(session, self._identity)
                member = await session.scalar(text("""
                    SELECT public.auth_enroll(:binding,:manager,:site,:digest,:role,:team)
                """), dict(binding=binding, manager=actor.membership_id,
                           site=actor.hotel_id, digest=digest, role=request.role.value,
                           team=request.department_id))
            if await resolve_actor(session, self._identity, request.hotel_id, exclusive=True) != actor:
                raise AccessDenied()
            await _validate_department(session, request)
            return member

        return await run_write(apply, identity=self._identity)

    async def close(self, data: dict) -> None:
        request = Closure.parse(data)
        await DeactivationService(self._identity).deactivate_membership(request.model_dump())

    async def replace(self, data: dict) -> UUID:
        request = Replacement.parse(data)

        async def apply(session):
            actor, subject = await _lock_users(session, self._identity, request)
            await _validate_department(session, request)
            role_id = await session.scalar(select(Role.id).where(Role.code == request.role))
            if role_id is None:
                raise Conflict()
            return await _deactivate(session, actor, request, subject, replacement_role=role_id)

        return await run_write(apply, identity=self._identity)
