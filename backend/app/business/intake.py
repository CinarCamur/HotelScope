"""Human intake. Every attempt owns one transaction on the restricted application role."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Complaint, ComplaintHistory, Review, ReviewSource
from app.models.enums import ComplaintEventType, ComplaintStatus, SeverityLevel

from .access import _receipt
from .actors import IdentityProvider, recheck_actor, resolve_actor
from .classification import policy_snapshot, validate_route
from .errors import AccessDenied, BusinessError, Conflict, InvalidInput, NotFound
from .events import append_history, notify_managers
from .intake_requests import AddComplaint, ManualComplaint, SubmitReview, fingerprint
from .policies import Actor, RoleCode
from .schemas import ComplaintSummary, IntakeReceipt, ReviewLookup, ReviewStatus
from .sessions import write_transaction

_RESERVATIONS = {
    "uq_reviews_hotel_id_idempotency_key",
    "uq_reviews_hotel_id_source_id_external_review_id",
    "uq_complaints_hotel_id_manual_request_key",
}


class IntakeService:
    def __init__(self, identity: IdentityProvider):
        self._identity = identity

    async def submit_review(self, data: dict) -> ReviewStatus | IntakeReceipt:
        return await self._execute(SubmitReview.parse(data))

    async def add_complaint(self, data: dict) -> ComplaintSummary:
        return await self._execute(AddComplaint.parse(data))

    async def _execute(self, request: SubmitReview | AddComplaint):
        lookup_only = False
        transient_retries = 2
        while True:
            try:
                async with write_transaction(self._identity) as session:
                    actor = await resolve_actor(session, self._identity, request.hotel_id)
                    if isinstance(request, SubmitReview):
                        result = await _submit(session, actor, request, lookup_only)
                    else:
                        result = await _add(session, actor, request, lookup_only)
                return result
            except DBAPIError as error:
                # The context has rolled back. Never expose driver details or
                # let an external-ID or child collision turn into another insert.
                state = getattr(error.orig, "sqlstate", None)
                if (state == "23505" and not lookup_only
                        and error.orig.diag.constraint_name in _RESERVATIONS):
                    lookup_only = True
                elif state in ("40P01", "40001") and transient_retries:
                    transient_retries -= 1
                else:
                    break
        raise BusinessError("Intake persistence failed")


async def _owns_reservation(session: AsyncSession, actor: Actor, request: SubmitReview) -> bool:
    """Distinguish an authorized conflict without disclosing other submissions."""
    if request.external_review_id is not None and await session.scalar(select(Review.id).where(
        Review.hotel_id == actor.hotel_id, Review.created_by == actor.membership_id,
        Review.source_id == request.source_id,
        Review.external_review_id == request.external_review_id,
    )):
        return True
    keys = [item.manual_request_key for item in request.complaints]
    return bool(keys and await session.scalar(
        select(Complaint.id).join(Complaint.review).where(
            Complaint.hotel_id == actor.hotel_id, Complaint.is_intake,
            Complaint.created_by == actor.membership_id, Review.created_by == actor.membership_id,
            Complaint.manual_request_key.in_(keys),
        ).limit(1)
    ))


async def _submit(
    session: AsyncSession, actor: Actor, request: SubmitReview, lookup_only: bool,
) -> ReviewStatus | IntakeReceipt:
    if not actor.can_submit_review(with_complaints=bool(request.complaints)):
        raise AccessDenied()
    if actor.role == RoleCode.RECEPTIONIST and any(
        item.model_fields_set & {"category_id", "severity", "complaint_type"}
        or item.category_id is not None or item.severity is not None or item.complaint_type is not None
        for item in request.complaints
    ):
        raise AccessDenied()

    query = select(Review).where(
        Review.hotel_id == actor.hotel_id, Review.idempotency_key == request.idempotency_key,
    )
    if actor.role != RoleCode.HOTEL_MANAGER:
        query = query.where(Review.created_by == actor.membership_id)
    review = await session.scalar(query.with_for_update())
    original = dict(
        hotel_id=actor.hotel_id, source_id=request.source_id, idempotency_key=request.idempotency_key,
        external_review_id=request.external_review_id, original_text=request.original_text,
        rating=request.rating, rating_scale=request.rating_scale, language_code=request.language_code,
        reviewed_at=request.reviewed_at, stay_status=request.stay_status,
    )
    if review is not None:
        if review.created_by != actor.membership_id or any(
            getattr(review, key) != value for key, value in original.items()
        ):
            raise Conflict()
        items = {item.manual_request_key: item for item in request.complaints}
        tickets = (await session.scalars(
            select(Complaint).where(
                Complaint.hotel_id == actor.hotel_id, Complaint.review_id == review.id,
                Complaint.is_intake,
            ).order_by(Complaint.id).with_for_update()
        )).all()
        await recheck_actor(session, actor)
        if items.keys() != {ticket.manual_request_key for ticket in tickets}:
            raise Conflict()
        for ticket in tickets:
            _verify_replay(ticket, items[ticket.manual_request_key], actor, is_intake=True)
        if review.deleted_at is not None or any(row.deleted_at is not None for row in tickets):
            raise Conflict()
    elif lookup_only:
        if actor.role != RoleCode.HOTEL_MANAGER and not await _owns_reservation(
            session, actor, request,
        ):
            raise NotFound()
        raise Conflict()
    else:
        if not await session.scalar(select(ReviewSource.id).where(
            ReviewSource.id == request.source_id, ReviewSource.is_active,
        )):
            raise InvalidInput()
        # Validate the full batch before any reservation can affect the outcome.
        # The shared hotel lock keeps these selections stable through insertion.
        for item in request.complaints:
            await validate_route(session, actor.hotel_id, item.department_id, item.category_id)
        await recheck_actor(session, actor)
        instant = await session.scalar(select(func.clock_timestamp()))
        review = Review(**original, created_by=actor.membership_id, created_at=instant)
        session.add(review)
        await session.flush()
        # Consistent reservation order even for overlapping batches.
        for item in sorted(request.complaints, key=lambda value: value.manual_request_key):
            await _create(session, actor, review.id, item, instant, is_intake=True)

    return await _receipt(session, actor, ReviewLookup(hotel_id=actor.hotel_id, review_id=review.id))


async def _add(
    session: AsyncSession, actor: Actor, request: AddComplaint, lookup_only: bool,
) -> ComplaintSummary:
    if not actor.can_add_complaint():
        raise AccessDenied()
    review = await session.scalar(select(Review.id).where(
        Review.hotel_id == actor.hotel_id, Review.id == request.review_id,
        Review.deleted_at.is_(None),
    ).with_for_update())
    if review is None:
        raise NotFound()

    item = request.complaint
    # The review lock serializes list changes. Never lock a complaint under
    # another review, even when its hotel-wide key would conflict.
    ticket = await session.scalar(select(Complaint).where(
        Complaint.hotel_id == actor.hotel_id, Complaint.review_id == review,
        Complaint.manual_request_key == item.manual_request_key,
    ).with_for_update())
    await recheck_actor(session, actor)
    if ticket is not None:
        _verify_replay(ticket, item, actor, is_intake=False)
        if ticket.deleted_at is not None:
            raise Conflict()
    else:
        current = (await session.scalars(select(Complaint.id).where(
            Complaint.hotel_id == actor.hotel_id, Complaint.review_id == review,
            Complaint.deleted_at.is_(None),
        ).order_by(Complaint.id))).all()
        if lookup_only or sorted(request.expected_complaint_ids) != list(current):
            raise Conflict()
        await validate_route(session, actor.hotel_id, item.department_id, item.category_id)
        instant = await session.scalar(select(func.clock_timestamp()))
        ticket = await _create(session, actor, review, item, instant, is_intake=False)
    return ComplaintSummary(complaint_id=ticket.id, status=ticket.status)


def _verify_replay(
    ticket: Complaint, item: ManualComplaint, actor: Actor, *, is_intake: bool,
) -> None:
    if (ticket.created_by != actor.membership_id or ticket.is_intake != is_intake
            or ticket.manual_request_hash != fingerprint(
                item, actor, ticket.review_id, is_intake=is_intake,
                version=ticket.manual_request_version,
            )):
        raise Conflict()


async def _create(
    session: AsyncSession, actor: Actor, review_id: UUID, item: ManualComplaint,
    instant: datetime, *, is_intake: bool,
    origin: UUID | None = None,
) -> Complaint:
    ticket = Complaint(
        **await policy_snapshot(session, actor.hotel_id, instant, item.severity, item.complaint_type),
        hotel_id=actor.hotel_id, review_id=review_id, manual_request_key=item.manual_request_key,
        title=item.title, description=item.description, location=item.location,
        department_id=item.department_id, category_id=item.category_id,
        severity=item.severity, complaint_type=item.complaint_type,
        created_by=actor.membership_id, created_at=instant, is_intake=is_intake,
        manual_request_version=2,
        manual_request_hash=fingerprint(item, actor, review_id, is_intake=is_intake,
                                        version=2, origin=origin),
    )
    return await _open_ticket(session, ticket, instant)


async def _open_ticket(session: AsyncSession, ticket: Complaint, instant: datetime) -> Complaint:
    """Persist a new ticket and all required initial evidence in the caller's transaction."""
    session.add(ticket)
    await session.flush()
    opened = ComplaintHistory(event_type=ComplaintEventType.STATUS, new_status=ComplaintStatus.OPEN)
    await append_history(session, ticket, opened, actor_id=ticket.created_by,
                         instant=instant, expected_last=0)
    if ticket.severity == SeverityLevel.CRITICAL:
        await notify_managers(session, ticket, opened)
    if ticket.department_id is not None:
        route = ComplaintHistory(event_type=ComplaintEventType.ASSIGNMENT,
                                 reason="Initial department selected at creation")
        await append_history(session, ticket, route, actor_id=ticket.created_by,
                             instant=instant, expected_last=1, previous_assignment=(None, None))
        await notify_managers(session, ticket, route)
    return ticket
