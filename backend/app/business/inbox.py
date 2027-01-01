"""Recipient-owned, currently navigable notices. Opening a preview is read-only."""

from sqlalchemy import and_, func, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Complaint, ComplaintComment, ComplaintMention, Notification, Review

from .access import visible_complaint
from .actors import IdentityProvider, recheck_actor, resolve_actor
from .discussion import visible_note
from .discussion_schemas import BatchRead, InboxCursor, InboxLookup, InboxPage, Notice, NoticeLookup
from .errors import Conflict, NotFound
from .policies import Actor
from .schemas import Lookup
from .sessions import run_write, sessions


def _visible(actor: Actor):
    n, link, note = Notification, ComplaintMention, ComplaintComment
    return (
        select(n.id.label("notification_id"), n.kind, n.complaint_id,
               note.id.label("comment_id"), n.clock, n.threshold, n.created_at, n.read_at)
        .select_from(n).join(n.complaint).join(Complaint.review)
        .outerjoin(n.mention).outerjoin(link.comment)
        .where(
            n.hotel_id == actor.hotel_id, n.recipient_membership_id == actor.membership_id,
            *visible_complaint(actor),
            or_(n.kind != "MENTION", and_(
                link.id.is_not(None), link.removed_at.is_(None),
                note.id.is_not(None), visible_note(actor),
            )),
        )
    )


class InboxService:
    def __init__(self, identity: IdentityProvider):
        self._identity = identity

    async def inbox(self, data: dict) -> InboxPage:
        request = InboxLookup.parse(data)
        async with sessions.begin() as session:
            actor = await resolve_actor(session, self._identity, request.hotel_id)
            query = _visible(actor)
            if request.state == "read":
                query = query.where(Notification.read_at.is_not(None))
            elif request.state == "unread":
                query = query.where(Notification.read_at.is_(None))
            if request.after:
                query = query.where(tuple_(Notification.created_at, Notification.id) < (
                    request.after.created_at, request.after.notification_id,
                ))
            rows = (await session.execute(
                query.order_by(Notification.created_at.desc(), Notification.id.desc())
                .limit(request.limit + 1)
            )).mappings().all()
            items = tuple(Notice(**row) for row in rows[:request.limit])
            cursor = None
            if len(rows) > request.limit:
                cursor = InboxCursor(created_at=items[-1].created_at,
                                     notification_id=items[-1].notification_id)
            result = InboxPage(items=items, next_cursor=cursor)
        return result

    async def detail(self, data: dict) -> Notice:
        request = NoticeLookup.parse(data)
        async with sessions.begin() as session:
            actor = await resolve_actor(session, self._identity, request.hotel_id)
            row = (await session.execute(
                _visible(actor).where(Notification.id == request.notification_id)
            )).mappings().one_or_none()
            if row is None:
                raise NotFound()
            result = Notice(**row)
        return result

    async def unread_count(self, data: dict) -> int:
        request = Lookup.parse(data)
        async with sessions.begin() as session:
            actor = await resolve_actor(session, self._identity, request.hotel_id)
            result = await session.scalar(
                _visible(actor).where(Notification.read_at.is_(None)).with_only_columns(func.count())
            )
        return result

    async def mark_read(self, data: dict) -> None:
        request = NoticeLookup.parse(data)
        await self._mark(request.hotel_id, (request.notification_id,))

    async def mark_many_read(self, data: dict) -> None:
        request = BatchRead.parse(data)
        await self._mark(request.hotel_id, request.notification_ids)

    async def _mark(self, hotel_id, ids):
        async def operation(session: AsyncSession):
            actor = await resolve_actor(session, self._identity, hotel_id)
            selected = _visible(actor).where(Notification.id.in_(ids))
            # Every transfer, visibility change and note edit takes its review
            # FOR UPDATE first. Share just these parents, then recheck scope in
            # a new statement after any wait. Concurrent readers may coexist.
            parents = await session.scalars(
                selected.with_only_columns(Review.id).order_by(Review.id)
                .with_for_update(of=Review, read=True)
            )
            if len(parents.all()) != len(ids):
                raise NotFound()
            rows = (await session.execute(
                selected.order_by(Notification.id).with_for_update(of=Notification)
            )).all()
            await recheck_actor(session, actor)
            if len(rows) != len(ids):
                raise NotFound()

            unread = [row for row in rows if row.read_at is None]
            if unread:
                instant = await session.scalar(select(func.clock_timestamp()))
                if any(row.created_at > instant for row in unread):
                    raise Conflict()
                await session.execute(
                    update(Notification)
                    .where(Notification.hotel_id == actor.hotel_id,
                           Notification.recipient_membership_id == actor.membership_id,
                           Notification.id.in_([row.notification_id for row in unread]),
                           Notification.read_at.is_(None))
                    .values(read_at=instant).execution_options(synchronize_session=False)
                )

        await run_write(operation, identity=self._identity)
