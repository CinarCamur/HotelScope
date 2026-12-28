"""Routing eligibility and typed SLA snapshots under the shared hotel lock."""

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ComplaintCategory, Department, SLAPolicy
from app.models.enums import ComplaintType, SeverityLevel

from .errors import InvalidInput

logger = logging.getLogger(__name__)


async def validate_route(
    session: AsyncSession, hotel_id: UUID, department_id: UUID | None, category_id: UUID | None,
) -> None:
    if department_id is not None and not await session.scalar(select(Department.id).where(
        Department.hotel_id == hotel_id, Department.id == department_id,
        Department.is_active, Department.deleted_at.is_(None),
    )):
        raise InvalidInput()
    if category_id is not None and not await session.scalar(select(ComplaintCategory.id).where(
        ComplaintCategory.hotel_id == hotel_id, ComplaintCategory.department_id == department_id,
        ComplaintCategory.id == category_id, ComplaintCategory.is_active,
    )):
        raise InvalidInput()


async def policy_snapshot(
    session: AsyncSession, hotel_id: UUID, created_at: datetime,
    severity: SeverityLevel | None, complaint_type: ComplaintType | None,
) -> dict:
    policy = None
    if severity is not None and complaint_type is not None:
        policy = await session.scalar(select(SLAPolicy).where(
            SLAPolicy.hotel_id == hotel_id, SLAPolicy.is_active,
            SLAPolicy.severity == severity, SLAPolicy.complaint_type == complaint_type,
        ))
    if policy is None:
        if severity == SeverityLevel.CRITICAL and complaint_type == ComplaintType.IMPROVEMENT:
            logger.warning("Missing Critical Improvement policy")
        return dict(sla_policy_id=None, response_due_at=None, due_at=None)

    base = created_at.astimezone(UTC)
    return dict(
        sla_policy_id=policy.id,
        response_due_at=base + timedelta(minutes=policy.response_time_minutes),
        due_at=base + timedelta(minutes=policy.resolution_time_minutes),
    )


def evidence(values: dict) -> dict:
    """Flat correction JSON. Preserve explicit nulls and exact UTC instants."""
    return {
        key: value.astimezone(UTC).isoformat() if isinstance(value, datetime)
        else str(value) if value is not None else None
        for key, value in values.items()
    }
