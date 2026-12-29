"""Committed PostgreSQL scenarios for notes, links and recipient visibility."""

from uuid import uuid4

import sqlalchemy as sa

from app import models as m
from app.business.discussion import DiscussionService
from app.business.discussion_schemas import AddNote
from app.business.errors import AccessDenied, Conflict, InvalidInput, NotFound
from app.business.inbox import InboxService
from tests.test_lifecycle import LifecycleFixture, service


def notes(member):
    return service(member, DiscussionService)


def inbox(member):
    return service(member, InboxService)


class DiscussionFixture(LifecycleFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.staff_notes = notes(self.staff)
        self.private = notes(self.manager)
        self.box = inbox(self.staff)
        self.text = "  Çarşaf 🛏️\n待確認 @display  "
        self.add = self.lookup | dict(content=self.text)
        self.ping = self.add | dict(mentions=[self.staff.id])

    def target(self, note):
        return self.lookup | dict(comment_id=note.comment_id)

    def edit(self, note, **fields):
        return self.target(note) | dict(expected_updated_at=note.updated_at,
                                        expected_content=note.content, content=note.content,
                                        mentions=note.mentions) | fields

    def notice(self, item):
        return self.site | dict(notification_id=item.notification_id)

    async def ping_staff(self):
        return await notes(self.lead).add(self.ping)

    async def transfer(self, department):
        await self.work.route(self.request(reason="Move", department_id=department.id))

    def count(self, model):
        return self.db.scalar(sa.select(sa.func.count()).select_from(model).where(
            model.hotel_id == self.local.id, model.complaint_id == self.key))


class DiscussionTests(DiscussionFixture):
    async def test_team_non_owner_verbatim_and_no_implicit_mentions(self):
        result = await self.staff_notes.add(self.add)
        self.assertEqual(result.content, self.text)
        self.assertEqual(result.author_id, self.staff.id)
        self.assertEqual(result.created_at, result.updated_at)
        self.assertIsNone(result.edited_at)
        self.assertFalse(result.mentions)
        self.assertFalse(self.notices("MENTION"))
        self.assertIsNone(self.current().first_response_at)
        self.assertEqual(len(self.current().history), 2)
        for reader in (self.manager, self.lead, self.staff):
            page = await notes(reader).discussion(self.lookup)
            self.assertEqual(page.items, (result,))
            self.assertEqual(await notes(reader).detail(self.target(result)), result)
            self.assertNotIn("Synthetic", page.model_dump_json())
        for member, error in ((self.reception, AccessDenied), (self.other_lead, NotFound),
                              (self.visitor, AccessDenied)):
            reader = notes(member)
            for call, data in ((reader.discussion, self.lookup), (reader.add, self.add),
                               (reader.detail, self.target(result)), (reader.edit, self.edit(result)),
                               (reader.hide, self.target(result))):
                with self.assertRaises(error):
                    await call(data)
        with self.assertRaises(NotFound):
            await self.private.detail(self.target(result) | self.ticket_lookup)
        with self.assertRaises(NotFound):
            await notes(self.visitor).add(self.add | dict(hotel_id=self.foreign.id))
        with self.assertRaises(InvalidInput):
            await self.staff_notes.add(AddNote(**self.add).model_copy(update=dict(content="\ud800")))

    async def test_manager_only_notes_and_scoped_pagination(self):
        colleague = self.member("HOTEL_MANAGER")
        self.db.commit()
        restricted = await self.private.add(self.add | dict(mentions=[colleague.id]))
        public = await self.staff_notes.add(self.add)
        await self.private.add(self.add)
        for member in (self.staff, self.lead):
            page = await notes(member).discussion(self.lookup | dict(limit=1))
            self.assertEqual(page.items, (public,))
            self.assertIsNone(page.next_cursor)
            for call in (notes(member).detail, notes(member).hide):
                with self.assertRaises(NotFound):
                    await call(self.target(restricted))
        self.assertEqual(await notes(colleague).detail(self.target(restricted)), restricted)
        self.assertEqual(await inbox(colleague).unread_count(self.site), 1)
        self.assertEqual(await self.box.unread_count(self.site), 0)
        page = await self.private.discussion(self.lookup | dict(limit=1))
        self.assertEqual(page.items, (restricted,))
        await self.private.hide(self.target(public))
        rest = await self.private.discussion(self.lookup | dict(after=page.next_cursor))
        self.assertEqual(len(rest.items), 1)
        self.assertNotEqual(rest.items[0].comment_id, restricted.comment_id)

    async def test_only_author_edits_and_optimistic_version(self):
        note = await self.staff_notes.add(self.add)
        for member in (self.manager, self.lead):
            with self.assertRaises(AccessDenied):
                await notes(member).edit(self.edit(note, content="Overwritten"))
        with self.assertRaises(AccessDenied):
            await notes(self.lead).hide(self.target(note))
        with self.assertRaises(Conflict):
            await self.staff_notes.edit(self.edit(note, expected_content="Wrong"))
        changed = await self.staff_notes.edit(self.edit(note, content="  完了  "))
        self.assertEqual(changed.content, "  完了  ")
        self.assertEqual(changed.created_at, note.created_at)
        self.assertEqual(changed.updated_at, changed.edited_at)
        self.assertGreater(changed.updated_at, note.updated_at)
        with self.assertRaises(Conflict):
            await self.staff_notes.edit(self.edit(note, content="Stale"))
        self.assertEqual(await self.staff_notes.detail(self.target(note)), changed)

    async def test_soft_hide_restore_attribution_and_link_reappearance(self):
        note = await self.ping_staff()
        key = self.target(note)
        alert, = (await self.box.inbox(self.site)).items
        await notes(self.lead).hide(key)
        row = self.db.get(m.ComplaintComment, note.comment_id)
        self.assertEqual(row.deleted_by, self.lead.id)
        self.assertEqual(row.deleted_at, row.updated_at)
        self.assertIsNone(row.edited_at)
        self.assertIsNone(row.mentions[0].removed_at)
        self.assertEqual(await self.box.unread_count(self.site), 0)
        for call, data in ((self.private.detail, key), (self.box.detail, self.notice(alert)),
                           (self.box.mark_read, self.notice(alert)), (notes(self.lead).edit, self.edit(note))):
            with self.assertRaises(NotFound):
                await call(data)
        with self.assertRaises(AccessDenied):
            await notes(self.lead).restore(key)
        await self.private.restore(key)
        self.db.refresh(row)
        self.assertIsNone(row.deleted_by)
        self.assertIsNone(row.deleted_at)
        self.assertIsNone(row.edited_at)
        self.assertEqual((await self.box.inbox(self.site)).items, (alert,))
        with self.assertRaises(Conflict):
            await notes(self.lead).edit(self.edit(note))
        await self.private.hide(key)
        self.db.refresh(row)
        self.assertEqual(row.deleted_by, self.manager.id)

    async def test_hidden_note_restore_after_transfers_and_membership_replacements(self):
        note = await self.ping_staff()
        key = self.target(note)
        await self.private.hide(key)
        await self.transfer(self.other)
        self.close_membership(self.staff)
        self.close_membership(self.lead)
        author = self.member("DEPARTMENT_MANAGER", self.team, user_id=self.lead.user_id)
        recipient = self.member("STAFF", self.team, user_id=self.staff.user_id)
        self.db.commit()
        await self.transfer(self.team)
        await self.transfer(self.other)
        await self.private.restore(key)
        with self.assertRaises(NotFound):
            await notes(self.other_lead).detail(key)
        await self.transfer(self.team)
        self.assertEqual((await notes(recipient).detail(key)).content, note.content)
        with self.assertRaises(AccessDenied):
            await notes(author).edit(self.edit(note, content="Attempt"))
        self.assertEqual(await inbox(recipient).unread_count(self.site), 0)
        self.assertEqual(self.count(m.ComplaintMention), 1)

    async def test_ineligible_targets_are_indistinguishable_and_atomic(self):
        inactive = self.member("STAFF", self.team)
        self.close_membership(inactive)
        deleted = self.member("STAFF", self.team)
        user = self.db.get(m.User, deleted.user_id)
        user.is_active = False
        user.deleted_at, user.deleted_by = self.now, self.manager.user_id
        disabled = self.member("STAFF", self.team)
        self.db.get(m.User, disabled.user_id).is_active = False
        malformed = self.member("HOTEL_MANAGER", self.team)
        self.db.commit()
        for key in (self.staff.id, self.reception.id, self.visitor.id, self.other_lead.id, uuid4(),
                    self.lead.id, inactive.id, deleted.id, disabled.id, malformed.id):
            with self.assertRaises(InvalidInput) as exc:
                await self.staff_notes.add(self.add | dict(mentions=[self.lead.id, key]))
            self.assertFalse(exc.exception.args)
        with self.assertRaises(InvalidInput):
            await self.private.add(self.ping)
        self.assertEqual(self.count(m.ComplaintComment), 0)
        self.assertEqual(self.count(m.ComplaintMention), 0)
        self.assertFalse(self.notices("MENTION"))

    async def test_reconciliation_removal_and_readdition(self):
        author = notes(self.lead)
        note = await author.add(self.add | dict(mentions=[self.staff.id, self.manager.id]))
        first, = (await self.box.inbox(self.site)).items
        changed = await author.edit(self.edit(note, content="Checked"))
        self.assertEqual((await self.box.inbox(self.site)).items, (first,))
        self.assertEqual(self.count(m.ComplaintMention), 2)
        removed = await author.edit(self.edit(changed, mentions=[self.manager.id]))
        self.assertEqual(removed.edited_at, changed.edited_at)
        self.assertGreater(removed.updated_at, changed.updated_at)
        self.assertEqual(await self.box.unread_count(self.site), 0)
        with self.assertRaises(NotFound):
            await self.box.mark_read(self.notice(first))
        with self.assertRaises(Conflict):
            await author.edit(self.edit(changed))
        await author.edit(self.edit(removed, mentions=note.mentions))
        second, = (await self.box.inbox(self.site)).items
        self.assertNotEqual(first.notification_id, second.notification_id)
        self.assertEqual(await inbox(self.manager).unread_count(self.site), 1)
        self.assertEqual(self.count(m.ComplaintMention), 3)
        original = self.db.get(m.Notification, first.notification_id)
        self.assertEqual(original.mention.removed_at, removed.updated_at)
        self.assertIsNone(original.read_at)

    async def test_replacements_cannot_inherit_mentions_or_authorship(self):
        note = await self.ping_staff()
        alert, = (await self.box.inbox(self.site)).items
        await self.admin.deactivate_membership(self.disable)
        with self.assertRaises(AccessDenied):
            await self.box.inbox(self.site)
        fresh = self.member("STAFF", self.team, user_id=self.staff.user_id)
        self.db.commit()
        changed = await notes(self.lead).edit(self.edit(note, content="Retain history"))
        self.assertEqual(changed.mentions, (self.staff.id,))
        self.assertEqual(await inbox(fresh).unread_count(self.site), 0)
        with self.assertRaises(NotFound):
            await inbox(fresh).detail(self.notice(alert))
        removed = await notes(self.lead).edit(self.edit(changed, mentions=[]))
        with self.assertRaises(InvalidInput):
            await notes(self.lead).edit(self.edit(removed, mentions=[self.staff.id]))
        self.close_membership(self.lead)
        replacement = self.member("DEPARTMENT_MANAGER", self.team, user_id=self.lead.user_id)
        self.db.commit()
        self.assertEqual(await notes(fresh).detail(self.target(note)), removed)
        for call, data in ((notes(replacement).hide, self.target(note)),
                           (notes(replacement).edit, self.edit(removed))):
            with self.assertRaises(AccessDenied):
                await call(data)

    async def test_transfer_hides_old_team_history_and_return_recovers_authorized_rows(self):
        note = await self.ping_staff()
        first = await self.box.inbox(self.site)
        await self.transfer(self.other)
        with self.assertRaises(NotFound):
            await self.staff_notes.discussion(self.lookup)
        with self.assertRaises(NotFound):
            await notes(self.lead).edit(self.edit(note))
        self.assertFalse((await notes(self.other_lead).discussion(self.lookup)).items)
        with self.assertRaises(NotFound):
            await notes(self.other_lead).detail(self.target(note))
        self.assertEqual(await self.private.detail(self.target(note)), note)
        self.assertEqual(await self.box.unread_count(self.site), 0)
        self.assertFalse((await inbox(self.lead).inbox(self.site)).items)
        with self.assertRaises(NotFound):
            await self.box.mark_read(self.notice(first.items[0]))
        await notes(self.other_lead).add(self.add)
        await self.transfer(self.team)
        self.assertEqual(await self.box.inbox(self.site), first)
        self.assertEqual((await self.staff_notes.discussion(self.lookup)).items, (note,))

    async def test_hidden_parents_and_department_retirement(self):
        note = await self.ping_staff()
        await self.private.hide(self.target(note))
        ticket = self.current()
        for parent in (ticket, ticket.review):
            parent.deleted_at, parent.deleted_by = self.now, self.manager.id
            self.db.commit()
            for call, data in ((self.private.restore, self.target(note)),
                               (self.private.discussion, self.lookup), (self.staff_notes.add, self.add)):
                with self.assertRaises(NotFound):
                    await call(data)
            self.assertEqual(await inbox(self.lead).unread_count(self.site), 0)
            parent.deleted_at = parent.deleted_by = None
            self.db.commit()
        await self.private.restore(self.target(note))
        self.team.is_active = False
        self.db.commit()
        for call, data in ((self.staff_notes.discussion, self.lookup), (self.box.unread_count, self.site)):
            with self.assertRaises(AccessDenied):
                await call(data)
        self.assertEqual((await self.private.detail(self.target(note))).author_id, self.lead.id)

    async def test_pending_freeze_resolution_and_reopening(self):
        hidden = await self.staff_notes.add(self.add)
        await self.staff_notes.hide(self.target(hidden))
        decision = await self.pending()
        note = await self.ping_staff()
        changed = await notes(self.lead).edit(self.edit(note, content="Discuss"))
        self.assertEqual(self.decision(), decision)
        self.assertEqual(self.current().history[-1].new_status, "PENDING_APPROVAL")
        for call, data in ((self.private.hide, self.target(note)),
                           (self.private.restore, self.target(hidden))):
            with self.assertRaises(Conflict):
                await call(data)
        await self.manage.approve(decision)
        await self.assert_closed(changed)
        await self.manage.reopen(self.request(reason="Check"))
        await self.private.restore(self.target(hidden))
        await self.staff_notes.add(self.add)

    async def assert_closed(self, note):
        self.assertEqual(await self.staff_notes.detail(self.target(note)), note)
        for call, data in ((self.private.add, self.add), (notes(self.lead).edit, self.edit(note)),
                           (self.private.hide, self.target(note))):
            with self.assertRaises(Conflict):
                await call(data)

    async def test_cancelled_is_read_only_until_reactivation(self):
        note = await self.ping_staff()
        await self.manage.cancel(self.request(reason="Incorrect", cancellation_code="INVALID"))
        await self.assert_closed(note)
        await self.manage.reactivate(self.request(reason="Valid"))
        await notes(self.lead).edit(self.edit(note, content="Resumed"))
