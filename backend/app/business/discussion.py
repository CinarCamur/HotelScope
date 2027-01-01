"""One internal note stream per complaint, scoped by historical authorship."""

from uuid import UUID

from sqlalchemy import and_, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Complaint, ComplaintComment, ComplaintMention, Department, HotelMembership, Review, Role,
)
from app.models.enums import ComplaintStatus

from .access import visible_complaint
from .actors import IdentityProvider, recheck_actor, resolve_actor
from .discussion_schemas import (
    AddNote, DiscussionLookup, DiscussionPage, EditNote, Note, NoteCursor, NoteLookup,
)
from .errors import AccessDenied, Conflict, InvalidInput, NotFound
from .events import active_members, notify_mentions
from .policies import ACTIONABLE, Actor, RoleCode
from .sessions import run_write, sessions


def visible_note(actor: Actor):
    """Combine with visible_complaint. Never require continued author employment."""
    note = ComplaintComment
    conditions = [note.hotel_id == actor.hotel_id, note.deleted_at.is_(None)]
    if actor.role != RoleCode.HOTEL_MANAGER:
        conditions.append(
            select(HotelMembership.id).join(HotelMembership.role)
            .where(HotelMembership.hotel_id == actor.hotel_id, HotelMembership.id == note.author_id,
                   HotelMembership.department_id == actor.department_id,
                   Role.code.in_((RoleCode.STAFF, RoleCode.DEPARTMENT_MANAGER)))
            .correlate(note).exists()
        )
    return and_(*conditions)


def _active_links(actor: Actor, complaint_id: UUID, comment_id):
    return (
        ComplaintMention.hotel_id == actor.hotel_id,
        ComplaintMention.complaint_id == complaint_id,
        ComplaintMention.comment_id == comment_id,
        ComplaintMention.removed_at.is_(None),
    )


async def _read(session, actor, request: DiscussionLookup | NoteLookup) -> DiscussionPage:
    note = ComplaintComment
    target = [note.complaint_id == Complaint.id, visible_note(actor)]
    limit = 1
    if isinstance(request, NoteLookup):
        target.append(note.id == request.comment_id)
    else:
        limit = request.limit
        if request.after:
            target.append(tuple_(note.created_at, note.id) > (
                request.after.created_at, request.after.comment_id,
            ))

    member = ComplaintMention.mentioned_membership_id
    mentions = (
        select(func.array_agg(aggregate_order_by(member, member)))
        .where(*_active_links(actor, request.complaint_id, note.id))
        .correlate(note).scalar_subquery()
    )
    # An outer join distinguishes an empty visible page from an inaccessible
    # parent in one statement, including when a transfer races this read.
    rows = (await session.execute(
        select(note.id.label("comment_id"), note.author_id, note.content, note.created_at,
               note.updated_at, note.edited_at, mentions.label("mentions"))
        .select_from(Complaint).join(Complaint.review).outerjoin(note, and_(*target))
        .where(*visible_complaint(actor), Complaint.id == request.complaint_id)
        .order_by(note.created_at, note.id).limit(limit + 1)
    )).mappings().all()
    if not rows or (isinstance(request, NoteLookup) and rows[0]["comment_id"] is None):
        raise NotFound()
    items = tuple(Note(**(dict(row) | {"mentions": row["mentions"] or ()}))
                  for row in rows[:limit] if row["comment_id"] is not None)
    cursor = None
    if len(rows) > limit:
        cursor = NoteCursor(created_at=items[-1].created_at, comment_id=items[-1].comment_id)
    return DiscussionPage(items=items, next_cursor=cursor)


class DiscussionService:
    def __init__(self, identity: IdentityProvider):
        self._identity = identity

    async def discussion(self, data: dict) -> DiscussionPage:
        request = DiscussionLookup.parse(data)
        async with sessions.begin() as session:
            actor = await resolve_actor(session, self._identity, request.hotel_id)
            result = await _read(session, actor, request)
        return result

    async def detail(self, data: dict) -> Note:
        request = NoteLookup.parse(data)
        async with sessions.begin() as session:
            actor = await resolve_actor(session, self._identity, request.hotel_id)
            result = await _read(session, actor, request)
        return result.items[0]

    async def add(self, data: dict) -> Note:
        return await self._write(AddNote.parse(data))

    async def edit(self, data: dict) -> Note:
        return await self._write(EditNote.parse(data))

    async def hide(self, data: dict) -> None:
        await self._write(NoteLookup.parse(data))

    async def restore(self, data: dict) -> None:
        await self._write(NoteLookup.parse(data), restore=True)

    async def _write(self, request: AddNote | EditNote | NoteLookup, *, restore=False):
        async def operation(session: AsyncSession):
            actor = await resolve_actor(session, self._identity, request.hotel_id)
            if restore and actor.role != RoleCode.HOTEL_MANAGER:
                raise AccessDenied()
            status = await _lock_parent(session, actor, request.complaint_id)
            note = None
            if isinstance(request, NoteLookup):
                note = await _lock_note(session, actor, request, restore)
            if isinstance(request, (AddNote, EditNote)):
                if status not in (*ACTIONABLE, ComplaintStatus.PENDING_APPROVAL):
                    raise Conflict()
                return await _save(session, actor, request, note)
            if status not in ACTIONABLE:
                raise Conflict()
            await recheck_actor(session, actor)
            instant = await _next_version(session, note)
            await _update(session, note, instant, deleted_at=None if restore else instant,
                          deleted_by=None if restore else actor.membership_id)

        return await run_write(operation, identity=self._identity)


async def _lock_parent(session, actor, complaint_id):
    visible = (*visible_complaint(actor), Complaint.id == complaint_id)
    review = await session.scalar(
        select(Review.id).select_from(Complaint).join(Complaint.review)
        .where(*visible).with_for_update(of=Review)
    )
    if review is None:
        raise NotFound()
    status = await session.scalar(
        select(Complaint.status).join(Complaint.review)
        .where(*visible, Complaint.review_id == review).with_for_update(of=Complaint)
    )
    if status is None:
        raise NotFound()
    return status


async def _lock_note(session, actor, request, restore):
    note = await session.scalar(
        select(ComplaintComment).where(
            ComplaintComment.hotel_id == actor.hotel_id,
            ComplaintComment.complaint_id == request.complaint_id,
            ComplaintComment.id == request.comment_id,
            ComplaintComment.deleted_at.is_not(None) if restore else visible_note(actor),
        ).with_for_update()
    )
    if note is None:
        raise NotFound()
    if note.author_id != actor.membership_id and (
        isinstance(request, EditNote) or actor.role != RoleCode.HOTEL_MANAGER
    ):
        raise AccessDenied()
    if isinstance(request, EditNote) and (
        note.updated_at != request.expected_updated_at or note.content != request.expected_content
    ):
        raise Conflict()
    return note


async def _next_version(session, note):
    instant = await session.scalar(select(func.clock_timestamp()))
    if note is not None and instant <= note.updated_at:
        raise Conflict()
    return instant


async def _update(session, note, instant, **values):
    await session.execute(
        update(ComplaintComment)
        .where(ComplaintComment.hotel_id == note.hotel_id, ComplaintComment.id == note.id)
        .values(updated_at=instant, **values).execution_options(synchronize_session=False)
    )


async def _validate_targets(session, actor, targets):
    if not targets:
        return
    # Only the current author may add links. Their validated department is
    # necessarily the note's historical department and the current route.
    allowed = and_(Role.code == RoleCode.HOTEL_MANAGER, HotelMembership.department_id.is_(None))
    if actor.role != RoleCode.HOTEL_MANAGER:
        allowed = or_(allowed, and_(
            Role.code.in_((RoleCode.DEPARTMENT_MANAGER, RoleCode.STAFF)),
            HotelMembership.department_id == actor.department_id,
            Department.is_active, Department.deleted_at.is_(None),
        ))
    eligible = active_members(actor.hotel_id).where(
        HotelMembership.id.in_(targets), HotelMembership.id != actor.membership_id, allowed,
    )
    if set(await session.scalars(eligible)) != targets:
        raise InvalidInput()


async def _save(session, actor, request, note):
    existing = {}
    if note is not None:
        links = await session.scalars(
            select(ComplaintMention).where(*_active_links(actor, note.complaint_id, note.id))
            .order_by(ComplaintMention.id).with_for_update()
        )
        existing = {link.mentioned_membership_id: link for link in links}
    desired = set(request.mentions)
    additions = desired - existing.keys()
    await _validate_targets(session, actor, additions)
    await recheck_actor(session, actor)
    instant = await _next_version(session, note)
    if note is None:
        note = ComplaintComment(hotel_id=actor.hotel_id, complaint_id=request.complaint_id,
                                author_id=actor.membership_id, content=request.content, created_at=instant)
        session.add(note)
        await session.flush()
    elif note.content != request.content:
        await _update(session, note, instant, content=request.content, edited_at=instant)
    elif desired != existing.keys():
        await _update(session, note, instant)

    for member in existing.keys() - desired:
        existing[member].removed_at = instant
    new_links = [
        ComplaintMention(hotel_id=actor.hotel_id, complaint_id=note.complaint_id,
                         comment_id=note.id, mentioned_membership_id=member, created_at=instant)
        for member in sorted(additions)
    ]
    session.add_all(new_links)
    await session.flush()
    await notify_mentions(session, new_links)
    lookup = NoteLookup(hotel_id=actor.hotel_id, complaint_id=note.complaint_id, comment_id=note.id)
    return (await _read(session, actor, lookup)).items[0]
