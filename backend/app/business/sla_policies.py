"""Prospective typed policy configuration. Existing assessments are never rewritten."""

from typing import Self
from uuid import UUID

from pydantic import Field, UUID4, model_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError

from app.models import SLAPolicy
from app.models.enums import ComplaintType, SeverityLevel

from .actors import IdentityProvider, recheck_actor, resolve_actor
from .errors import AccessDenied, BusinessError, Conflict
from .policies import RoleCode
from .schemas import Lookup
from .sessions import write_transaction


class PolicyChange(Lookup):
    severity: SeverityLevel
    complaint_type: ComplaintType
    expected_policy_id: UUID4 | None
    response_time_minutes: int = Field(strict=True, ge=1, le=2147483647)
    resolution_time_minutes: int = Field(strict=True, ge=1, le=2147483647)

    @model_validator(mode="after")
    def validate_terms(self) -> Self:
        if self.response_time_minutes > self.resolution_time_minutes:
            raise ValueError("Resolution must allow at least the response budget")
        if (self.severity == SeverityLevel.CRITICAL and self.complaint_type == ComplaintType.IMPROVEMENT
                and (self.response_time_minutes, self.resolution_time_minutes) != (5, 1440)):
            raise ValueError("Critical Improvement limits are fixed")
        return self


class PolicyService:
    def __init__(self, identity: IdentityProvider):
        self._identity = identity

    async def replace(self, data: dict) -> UUID:
        request = PolicyChange.parse(data)
        for _ in range(3):
            try:
                async with write_transaction(self._identity) as session:
                    actor = await resolve_actor(session, self._identity, request.hotel_id, exclusive=True)
                    if actor.role != RoleCode.HOTEL_MANAGER:
                        raise AccessDenied()
                    old = await session.scalar(select(SLAPolicy).where(
                        SLAPolicy.hotel_id == actor.hotel_id, SLAPolicy.is_active,
                        SLAPolicy.severity == request.severity,
                        SLAPolicy.complaint_type == request.complaint_type,
                    ).with_for_update())
                    await recheck_actor(session, actor)
                    if (old.id if old else None) != request.expected_policy_id:
                        raise Conflict()
                    instant = await session.scalar(select(func.clock_timestamp()))
                    if old:
                        if (old.response_time_minutes == request.response_time_minutes
                                and old.resolution_time_minutes == request.resolution_time_minutes):
                            raise Conflict()
                        await session.execute(update(SLAPolicy).where(
                            SLAPolicy.hotel_id == actor.hotel_id, SLAPolicy.id == old.id,
                        ).values(is_active=False, updated_at=func.greatest(SLAPolicy.updated_at, instant)))
                    policy = SLAPolicy(**request.model_dump(exclude={"expected_policy_id"}),
                                       created_at=instant)
                    session.add(policy)
                    await session.flush()
                    result = policy.id
                return result
            except DBAPIError as error:
                if getattr(error.orig, "sqlstate", None) not in ("40P01", "40001"):
                    break
        raise BusinessError("Policy update failed")
