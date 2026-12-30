"""Authorized paging, mutation and safe navigation on real service deliveries."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa

from app import models as m
from app.business import discussion, sla_evaluator
from app.business.errors import AccessDenied, NotFound
from tests.test_discussion import DiscussionFixture, inbox
from tests.test_sla_services import Clock


class InboxTests(DiscussionFixture):
    async def test_stored_link_cannot_grant_private_note_access(self):
        # Simulate a structurally valid but unauthorized delivery from another writer.
        private = await self.private.add(self.add)
        link = self.save(m.ComplaintMention(
            **self.target(private), mentioned_membership_id=self.staff.id, created_at=private.created_at,
        ))
        delivery = self.save(m.Notification(
            **self.lookup, recipient_membership_id=self.staff.id, kind="MENTION",
            mention_id=link.id, created_at=private.created_at,
        ))
        self.db.commit()
        await self.ping_staff()
        page = await self.box.inbox(self.site | dict(limit=1))
        self.assertEqual(len(page.items), 1)
        self.assertIsNone(page.next_cursor)
        self.assertEqual(await self.box.unread_count(self.site), 1)
        for method in (self.box.detail, self.box.mark_read):
            with self.assertRaises(NotFound):
                await method(self.site | dict(notification_id=delivery.id))
        with self.assertRaises(NotFound):
            await self.staff_notes.detail(self.target(private))

    async def test_frozen_owner_disabled_during_approval(self):
        decision = await self.pending()
        await self.ping_staff()
        await self.admin.deactivate_membership(self.disable | dict(emergency=True))
        with self.assertRaises(AccessDenied):
            await self.box.unread_count(self.site)
        with self.assertRaises(AccessDenied):
            await self.staff_notes.add(self.add)
        await self.private.add(self.add)
        alerts = (await inbox(self.manager).inbox(self.site)).items
        self.assertEqual([row.kind for row in alerts], ["FROZEN", "SUBMITTED"])
        await self.manage.reject(decision | dict(reason="Inspect"))
        self.assertIsNone(self.current().assigned_to)
        self.assertFalse(self.notices("REJECTED"))

    async def test_safe_navigation_and_no_implicit_read(self):
        note = await self.ping_staff()
        page = await self.box.inbox(self.site)
        item, = page.items
        self.assertEqual(set(item.model_dump()), {
            "notification_id", "kind", "complaint_id", "comment_id", "clock", "threshold",
            "created_at", "read_at",
        })
        self.assertEqual((item.kind, item.complaint_id, item.comment_id, item.created_at),
                         ("MENTION", self.key, note.comment_id, note.created_at))
        self.assertNotIn("Çarşaf", page.model_dump_json())
        self.assertNotIn(str(self.staff.id), page.model_dump_json())
        self.assertEqual(await self.box.detail(self.notice(item)), item)
        self.assertEqual(await self.box.unread_count(self.site), 1)
        other = self.site | dict(notification_id=uuid4())
        for who in (self.manager, self.lead, self.other_lead):
            for key in (self.notice(item), other):
                with self.assertRaises(NotFound):
                    await inbox(who).detail(key)
                with self.assertRaises(NotFound):
                    await inbox(who).mark_read(key)
        with self.assertRaises(NotFound):
            await inbox(self.visitor).detail(self.notice(item) | dict(hotel_id=self.foreign.id))
        reception = inbox(self.reception)
        for method, data in ((reception.inbox, self.site), (reception.unread_count, self.site),
                             (reception.detail, self.notice(item)), (reception.mark_read, self.notice(item))):
            with self.assertRaises(AccessDenied):
                await method(data)

    async def test_filters_idempotent_individual_and_bulk_first_read(self):
        for _ in range(3):
            await self.ping_staff()
        items = (await self.box.inbox(self.site)).items
        ids = [i.notification_id for i in items]
        selected = self.site | dict(notification_ids=ids)
        await self.box.mark_read(self.notice(items[1]))
        first = await self.box.detail(self.notice(items[1]))
        self.assertIsNotNone(first.read_at)
        self.assertEqual(await self.box.unread_count(self.site), 2)
        unread = await self.box.inbox(self.site | dict(state="unread"))
        self.assertEqual(unread.items, (items[0], items[2]))
        self.assertEqual((await self.box.inbox(self.site | dict(state="read"))).items, (first,))
        await self.box.mark_many_read(selected)
        after = await self.box.inbox(self.site)
        self.assertEqual(after.items[1], first)
        self.assertEqual(after.items[0].read_at, after.items[2].read_at)
        self.assertGreater(after.items[0].read_at, first.read_at)
        await self.box.mark_many_read(selected)
        await self.box.mark_read(self.notice(first))
        self.assertEqual(await self.box.inbox(self.site), after)
        self.assertEqual(await self.box.unread_count(self.site), 0)
        self.assertEqual(await inbox(self.lead).unread_count(self.site), 1)

    async def test_hidden_missing_or_foreign_batch_rejected_as_a_unit(self):
        await self.ping_staff()
        hidden = await self.ping_staff()
        second, first = (await self.box.inbox(self.site)).items
        foreign, = (await inbox(self.lead).inbox(self.site)).items
        await self.private.hide(self.target(hidden))
        for invalid in (foreign.notification_id, second.notification_id, uuid4()):
            with self.assertRaises(NotFound):
                await self.box.mark_many_read(self.site | dict(
                    notification_ids=[first.notification_id, invalid]))
        self.assertEqual(await self.box.unread_count(self.site), 1)
        self.assertEqual(await self.box.detail(self.notice(first)), first)
        await self.private.restore(self.target(hidden))
        self.assertEqual(await self.box.unread_count(self.site), 2)

    async def test_tied_time_keysets_and_visibility_between_pages(self):
        clock = Clock()
        clock.instant = self.db.scalar(sa.select(sa.func.clock_timestamp()))
        with patch.object(discussion, "func", clock):
            created = [await self.ping_staff() for _ in range(5)]
        expected = sorted(created, key=lambda note: note.comment_id)
        page = await self.staff_notes.discussion(self.lookup | dict(limit=2))
        self.assertEqual(page.items, tuple(expected[:2]))
        rest = await self.staff_notes.discussion(self.lookup | dict(after=page.next_cursor))
        self.assertEqual(rest.items, tuple(expected[2:]))
        all_rows = (await self.box.inbox(self.site)).items
        self.assertEqual(len(all_rows), 5)
        self.assertEqual(list(all_rows), sorted(all_rows, key=lambda r: r.notification_id, reverse=True))
        query = self.site | dict(limit=2, state="unread")
        first = await self.box.inbox(query)
        self.assertEqual(first.items, all_rows[:2])
        await self.private.hide(self.lookup | dict(comment_id=all_rows[2].comment_id))
        await self.box.mark_read(self.notice(all_rows[1]))
        await self.ping_staff()
        second = await self.box.inbox(query | dict(after=first.next_cursor))
        self.assertEqual(second.items, all_rows[3:])
        self.assertIsNone(second.next_cursor)
        self.assertEqual(await self.box.unread_count(self.site), 4)
        await self.transfer(self.other)
        self.assertFalse((await self.box.inbox(query | dict(after=first.next_cursor))).items)

    async def test_assignment_submission_withdrawal_decision_and_return(self):
        await self.pending()
        await self.employee.withdraw(self.decision(reason="Revise"))
        await self.employee.submit(self.request(solution="Repaired"))
        await self.manage.approve(self.decision())
        await self.manage.reopen(self.request(reason="Verify"))
        for member, kinds in (
            (self.lead, ["SUBMITTED", "WITHDRAWN", "SUBMITTED", "ROUTED"]),
            (self.manager, ["SUBMITTED", "WITHDRAWN", "SUBMITTED"]),
            (self.staff, ["REOPENED", "APPROVED", "ASSIGNED"]),
        ):
            page = await inbox(member).inbox(self.site)
            self.assertEqual([row.kind for row in page.items], kinds)
            self.assertTrue(all(row.comment_id is None and row.complaint_id == self.key
                                for row in page.items))
            self.assertNotIn("Repaired", page.model_dump_json())

    async def test_sla_and_critical_projections_keep_delivery_identity(self):
        await self.classify(severity="LOW")
        await self.work.assign(self.request(reason="Dispatch", assigned_to=self.staff.id))
        critical = await self.create()
        await self.work.classify(self.request(critical, reason="Urgent", severity="CRITICAL",
                                              complaint_type="IMPROVEMENT", confirm=True))
        clock = Clock()
        clock.instant = self.now + timedelta(hours=37)
        with patch.object(sla_evaluator, "func", clock):
            for _ in range(2):
                self.assertEqual((await sla_evaluator.run_batch()).failed, 0)
        row, owner = (await self.box.inbox(self.site)).items
        self.assertEqual((row.kind, row.clock, row.threshold), ("THRESHOLD", "STAFF_RESOLUTION", 75))
        self.assertEqual(owner.kind, "ASSIGNED")
        alerts = (await inbox(self.manager).inbox(self.site)).items
        self.assertCountEqual([a.kind for a in alerts],
                              ["CRITICAL", "ACTION_MISSED", "DEADLINE_REQUIRED", "THRESHOLD"])
        self.assertTrue(all(a.complaint_id == critical for a in alerts if a.kind != "THRESHOLD"))

    async def test_losing_a_parent_between_pages_removes_preview_and_count(self):
        await self.ping_staff()
        await self.ping_staff()
        first = await self.box.inbox(self.site | dict(limit=1))
        ticket = self.current()
        for parent in (ticket, ticket.review):
            parent.deleted_at, parent.deleted_by = self.now, self.manager.id
            self.db.commit()
            self.assertEqual(await self.box.unread_count(self.site), 0)
            self.assertFalse((await self.box.inbox(self.site | dict(after=first.next_cursor))).items)
            with self.assertRaises(NotFound):
                await self.box.mark_read(self.notice(first.items[0]))
            parent.deleted_at = parent.deleted_by = None
            self.db.commit()
            self.assertEqual(await self.box.unread_count(self.site), 2)
