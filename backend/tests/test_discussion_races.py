"""Independent connections synchronized by barriers and observed PostgreSQL waits."""

import asyncio
from unittest.mock import patch

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app import models as m
from app.business import discussion, work
from app.business.errors import AccessDenied, BusinessError, Conflict, InvalidInput, NotFound
from tests.test_discussion import DiscussionFixture, notes


class DiscussionRaceTests(DiscussionFixture):
    async def race_notes(self, *operations):
        barrier = asyncio.Barrier(len(operations))
        pids = set()
        lock = discussion._lock_parent

        async def synchronized(session, *args):
            pids.add(await session.scalar(sa.select(sa.func.pg_backend_pid())))
            await barrier.wait()
            return await lock(session, *args)

        with patch.object(discussion, "_lock_parent", synchronized):
            async with asyncio.timeout(15):
                results = await asyncio.gather(*operations, return_exceptions=True)
        self.assertEqual(len(pids), len(operations))
        return results

    async def test_two_concurrent_identical_adds_are_distinct_operations(self):
        first, second = await self.race_notes(self.ping_staff(), self.ping_staff())
        self.assertNotEqual(first.comment_id, second.comment_id)
        self.assertEqual(self.count(m.ComplaintComment), 2)
        self.assertEqual(self.count(m.ComplaintMention), 2)
        self.assertEqual(await self.box.unread_count(self.site), 2)

    async def test_one_winner_for_competing_mention_only_edits(self):
        author = notes(self.lead)
        note = await author.add(self.add)
        change = self.edit(note, mentions=[self.staff.id])
        results = await self.race_notes(author.edit(change), author.edit(change))
        self.assertEqual(sum(isinstance(r, Conflict) for r in results), 1, results)
        self.assertEqual(self.count(m.ComplaintMention), 1)
        self.assertEqual(await self.box.unread_count(self.site), 1)

    async def test_waiting_add_and_mark_recheck_after_transfer(self):
        await self.ping_staff()
        item, = (await self.box.inbox(self.site)).items
        original = work.notify_managers

        async def hold_transfer(session, *args):
            await original(session, *args)
            group.create_task(loses(operation))
            await self.wait_for_blocked(await session.scalar(sa.select(sa.func.pg_backend_pid())))

        async def loses(call):
            with self.assertRaises(NotFound):
                await call()

        async def mark():
            await self.box.mark_read(self.notice(item))

        for operation in (self.ping_staff, mark):
            async with asyncio.timeout(15), asyncio.TaskGroup() as group:
                with patch.object(work, "notify_managers", hold_transfer):
                    await self.transfer(self.other)
            await self.transfer(self.team)
        self.assertEqual((await self.box.inbox(self.site)).items, (item,))
        self.assertEqual(self.count(m.ComplaintComment), 1)

    async def test_cross_review_bulk_read_rechecks_all_after_one_transfer(self):
        await self.ping_staff()
        other = await self.create()
        await notes(self.lead).add(self.ping | dict(complaint_id=other))
        items = (await self.box.inbox(self.site)).items
        self.assertEqual({item.complaint_id for item in items}, {self.key, other})
        batch = self.site | dict(notification_ids=[item.notification_id for item in items])
        original = work.notify_managers

        async def loses():
            with self.assertRaises(NotFound):
                await self.box.mark_many_read(batch)

        async def hold_transfer(session, *args):
            await original(session, *args)
            group.create_task(loses())
            await self.wait_for_blocked(await session.scalar(sa.select(sa.func.pg_backend_pid())))

        async with asyncio.timeout(15), asyncio.TaskGroup() as group:
            with patch.object(work, "notify_managers", hold_transfer):
                await self.transfer(self.other)
        self.assertEqual(await self.box.unread_count(self.site), 1)
        await self.transfer(self.team)
        self.assertEqual(await self.box.unread_count(self.site), 2)

    async def test_actor_and_target_revalidated_after_hotel_lock(self):
        for member, error in ((self.staff, InvalidInput), (self.lead, AccessDenied)):
            self.db.scalar(sa.select(m.Hotel.id).where(m.Hotel.id == self.local.id).with_for_update())
            task = asyncio.create_task(self.ping_staff())
            try:
                async with asyncio.timeout(15):
                    await self.wait_for_blocked(self.db.scalar(sa.select(sa.func.pg_backend_pid())))
                self.close_membership(member)
                self.db.commit()
                with self.assertRaises(error):
                    await task
            finally:
                self.db.rollback()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.count(m.ComplaintComment), 0)

    async def test_read_waits_for_link_removal(self):
        note = await self.ping_staff()
        item, = (await self.box.inbox(self.site)).items

        async def losing_read():
            with self.assertRaises(NotFound):
                await self.box.mark_read(self.notice(item))

        async def after_removal(session, links):
            self.assertFalse(links)
            group.create_task(losing_read())
            await self.wait_for_blocked(await session.scalar(sa.select(sa.func.pg_backend_pid())))

        async with asyncio.timeout(15), asyncio.TaskGroup() as group:
            with patch.object(discussion, "notify_mentions", after_removal):
                await notes(self.lead).edit(self.edit(note, mentions=[]))
        self.assertIsNone(self.db.get(m.Notification, item.notification_id).read_at)

    async def test_bulk_read_races_delivery_and_overlapping_read(self):
        original = AsyncSession.execute
        timestamps = []

        async def hold_read(session, statement, *args, **kwargs):
            result = await original(session, statement, *args, **kwargs)
            if isinstance(statement, sa.Update) and statement.table.name == "notifications":
                timestamps.append(await session.scalar(sa.select(m.Notification.read_at).where(
                    m.Notification.id == ids[0])))
                if len(timestamps) == 1:
                    group.create_task(competing())
                    await self.wait_for_blocked(await session.scalar(sa.select(sa.func.pg_backend_pid())))
            return result

        async def reverse_order():
            await self.box.mark_many_read(self.site | dict(notification_ids=ids[::-1]))

        for competing in (reverse_order, self.ping_staff):
            await self.ping_staff()
            await self.ping_staff()
            items = (await self.box.inbox(self.site | dict(state="unread"))).items
            ids = [item.notification_id for item in items]
            timestamps.clear()
            async with asyncio.timeout(15), asyncio.TaskGroup() as group:
                with patch.object(AsyncSession, "execute", hold_read):
                    await self.box.mark_many_read(self.site | dict(notification_ids=ids))
            self.assertEqual(len(timestamps), 1)
            for item in items:
                self.assertEqual((await self.box.detail(self.notice(item))).read_at, timestamps[0])
        self.assertEqual(await self.box.unread_count(self.site), 1)

    async def test_required_delivery_failure_reverts_partial_writes(self):
        original = discussion.notify_mentions
        note = await self.ping_staff()

        async def fail(session, links):
            await original(session, links)
            await session.execute(sa.text("SELECT 1 / 0"))

        with patch.object(discussion, "notify_mentions", fail):
            with self.assertRaises(BusinessError):
                await self.ping_staff()
            with self.assertRaises(BusinessError):
                await notes(self.lead).edit(self.edit(note, content="New", mentions=[self.manager.id]))
        self.assertEqual((await self.staff_notes.discussion(self.lookup)).items, (note,))
        self.assertEqual(self.count(m.ComplaintMention), 1)
        self.assertEqual(await self.box.unread_count(self.site), 1)

    async def test_targeted_delivery_conflict_and_commit_retry_limits(self):
        original = discussion.notify_mentions

        async def replay(session, links):
            await original(session, links)
            await original(session, links)

        for code, failures, expected in (("22012", 1, 1), ("40001", 3, 3), ("40P01", 1, 2)):
            attempts = []

            def fail_commit(session):
                attempts.append(session)
                if len(attempts) <= failures:
                    session.execute(sa.text(
                        "DO $$ BEGIN RAISE EXCEPTION 'test' USING ERRCODE = '" + code + "'; END $$"
                    ))

            sa.event.listen(Session, "before_commit", fail_commit)
            try:
                with patch.object(discussion, "notify_mentions", replay):
                    if failures == expected:
                        with self.assertRaises(BusinessError):
                            await self.ping_staff()
                    else:
                        await self.ping_staff()
            finally:
                sa.event.remove(Session, "before_commit", fail_commit)
            self.assertEqual(len(set(attempts)), expected)
            self.assertEqual(self.count(m.ComplaintComment), int(failures < expected))
            self.assertEqual(await self.box.unread_count(self.site), int(failures < expected))

    async def test_bulk_commit_failure_does_not_mark_anything(self):
        await self.ping_staff()
        await self.ping_staff()
        before = await self.box.inbox(self.site)

        def fail_commit(session):
            session.execute(sa.text("SELECT 1 / 0"))

        sa.event.listen(Session, "before_commit", fail_commit)
        try:
            with self.assertRaises(BusinessError):
                await self.box.mark_many_read(self.site | dict(
                    notification_ids=[row.notification_id for row in before.items]))
        finally:
            sa.event.remove(Session, "before_commit", fail_commit)
        self.assertEqual(await self.box.inbox(self.site), before)
