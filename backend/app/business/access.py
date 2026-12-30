"""Scoped reads only. Eligibility is a snapshot, never authority for a later write."""

from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Complaint, Review

from .actors import IdentityProvider, resolve_actor
from .errors import AccessDenied, NotFound
from .policies import Actor, ComplaintScope, RoleCode
from .schemas import (
    ComplaintAccess, ComplaintLookup, ComplaintSummary, IntakeReceipt,
    OriginalReview, ReviewLookup, ReviewStatus,
)
from .sessions import sessions


class AccessService:
    def __init__(self, identity: IdentityProvider):
        self._identity = identity

    async def original_review(self, data: dict) -> OriginalReview:
        request = ReviewLookup.parse(data)
        async with sessions.begin() as session:
            actor = await resolve_actor(session, self._identity, request.hotel_id)
            if not actor.can_read_original():
                raise AccessDenied()
            row = (await session.execute(
                select(Review.analysis_status, Review.original_text)
                .where(*_live_review(actor, request))
            )).one_or_none()
            if row is None:
                raise NotFound()
            result = OriginalReview(
                review_id=request.review_id, analysis_status=row.analysis_status,
                original_text=row.original_text,
            )
        return result

    async def receipt(self, data: dict) -> ReviewStatus | IntakeReceipt:
        request = ReviewLookup.parse(data)
        async with sessions.begin() as session:
            actor = await resolve_actor(session, self._identity, request.hotel_id)
            result = await _receipt(session, actor, request)
        return result

    async def review_complaint_ids(self, data: dict) -> tuple[UUID, ...]:
        """Visible list to confirm before adding a new manual complaint."""
        request = ReviewLookup.parse(data)
        async with sessions.begin() as session:
            actor = await resolve_actor(session, self._identity, request.hotel_id)
            if not actor.can_add_complaint():
                raise AccessDenied()
            rows = (await session.scalars(
                select(Complaint.id).select_from(Review)
                .outerjoin(Complaint, and_(
                    Complaint.hotel_id == Review.hotel_id, Complaint.review_id == Review.id,
                    Complaint.deleted_at.is_(None),
                ))
                .where(*_live_review(actor, request)).order_by(Complaint.id)
            )).all()
            if not rows:
                raise NotFound()
            result = tuple(key for key in rows if key is not None)
        return result

    async def complaint_access(self, data: dict) -> ComplaintAccess:
        request = ComplaintLookup.parse(data)
        async with sessions.begin() as session:
            actor = await resolve_actor(session, self._identity, request.hotel_id)
            scope = await _complaint_scope(session, actor, request)
            result = ComplaintAccess(
                complaint_id=request.complaint_id, status=scope.status,
                is_owner=scope.owns(actor), can_claim=scope.can_claim(actor),
                can_supervise=scope.can_supervise(actor),
            )
        return result


def _live_review(actor: Actor, request: ReviewLookup):
    return (
        Review.hotel_id == actor.hotel_id, Review.id == request.review_id,
        Review.deleted_at.is_(None),
    )


async def _receipt(
    session: AsyncSession, actor: Actor, request: ReviewLookup,
) -> ReviewStatus | IntakeReceipt:
    # A single statement keeps parent visibility and child statuses consistent.
    review = select(Review.analysis_status).where(*_live_review(actor, request))
    intake = and_(
        Complaint.hotel_id == Review.hotel_id, Complaint.review_id == Review.id,
        Complaint.is_intake,
    )
    if actor.role == RoleCode.DEPARTMENT_MANAGER:
        # Even hidden intake items mean this was not a review-only submission.
        status = await session.scalar(review.where(
            Review.created_by == actor.membership_id,
            ~select(Complaint.id).where(intake).exists(),
        ))
        if status is None:
            raise NotFound()
        return ReviewStatus(review_id=request.review_id, analysis_status=status)

    if actor.role == RoleCode.RECEPTIONIST:
        review = review.where(Review.created_by == actor.membership_id)
    elif actor.role != RoleCode.HOTEL_MANAGER:
        raise AccessDenied()

    rows = (await session.execute(
        review.add_columns(Complaint.id, Complaint.status)
        .select_from(Review)
        .outerjoin(Complaint, and_(
            intake, Complaint.created_by == Review.created_by, Complaint.deleted_at.is_(None),
        ))
        .order_by(Complaint.id)
    )).all()
    if not rows:
        raise NotFound()
    return IntakeReceipt(
        review_id=request.review_id, analysis_status=rows[0].analysis_status,
        complaints=tuple(
            ComplaintSummary(complaint_id=row.id, status=row.status)
            for row in rows if row.id is not None
        ),
    )


def visible_complaint(actor: Actor):
    """Use with Complaint joined to its scoped Review, before filtering or locking."""
    conditions = [
        Complaint.hotel_id == actor.hotel_id, Review.hotel_id == actor.hotel_id,
        Complaint.deleted_at.is_(None), Review.deleted_at.is_(None),
    ]
    if actor.role in (RoleCode.STAFF, RoleCode.DEPARTMENT_MANAGER):
        conditions.append(Complaint.department_id == actor.department_id)
    elif actor.role != RoleCode.HOTEL_MANAGER:
        raise AccessDenied()
    return conditions


async def _complaint_scope(
    session: AsyncSession, actor: Actor, request: ComplaintLookup,
) -> ComplaintScope:
    query = (
        select(Complaint.department_id, Complaint.assigned_to, Complaint.status)
        .join(Complaint.review)
        .where(*visible_complaint(actor), Complaint.id == request.complaint_id)
    )
    row = (await session.execute(query)).one_or_none()
    if row is None:
        raise NotFound()
    return ComplaintScope(actor.hotel_id, row.department_id, row.assigned_to, row.status)
