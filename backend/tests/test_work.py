"""Milestone 3.5 workflows against committed synthetic PostgreSQL fixtures."""

import asyncio
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app import models as m
from app.business import work
from app.business.errors import AccessDenied, BusinessError, Conflict, InvalidInput, NotFound
from app.business.intake import IntakeService
from app.business.queues import QueueService
from app.business.sessions import business_engine
from app.business.work import WorkService
from app.business.work_schemas import ChangeReceipt
from tests.test_business_access import BusinessFixture, SyntheticIdentity


def commands(member):
    return WorkService(SyntheticIdentity(member.user_id))


def reads(member):
    return QueueService(SyntheticIdentity(member.user_id))


class WorkTests(BusinessFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.receiving = self.member("DEPARTMENT_MANAGER", self.other)
        self.category = self.save(m.ComplaintCategory(
            hotel_id=self.local.id, department_id=self.team.id, code="BED", name="Linen"))
        self.db.commit()
        self.site = dict(hotel_id=self.local.id)
        self.intake = IntakeService(SyntheticIdentity(self.reception.user_id))
        self.item = dict(manual_request_key=uuid4(), title="Private title",
                         description="Guest contact private", department_id=self.team.id,
                         location="Room 102A")
        self.data = self.site | dict(idempotency_key=uuid4(), original_text="Private original",
                                     source_id=self.source, complaints=[self.item])
        self.receipt = await self.intake.submit_review(self.data)
        self.key = self.receipt.complaints[0].complaint_id
        self.lookup = self.site | dict(complaint_id=self.key)
        self.change = self.lookup | dict(expected_event_number=2, reason="Checked on site")
        self.manager_work = commands(self.manager)
        self.lead_work = commands(self.lead)
        self.classification = dict(category_id=self.category.id, severity="HIGH",
                                   complaint_type="OPERATIONAL", confirm=True)

    def current(self):
        self.db.expire_all()
        return self.db.get(m.Complaint, self.key)

    def terms(self, minutes, severity="HIGH", kind="OPERATIONAL"):
        return self.save(m.SLAPolicy(
            hotel_id=self.local.id, severity=severity, complaint_type=kind,
            response_time_minutes=5, resolution_time_minutes=minutes,
        ))

    async def test_manual_confirmation_and_replay_after_real_transfer(self):
        policy = self.terms(60)
        self.db.commit()
        initial = await reads(self.lead).detail(self.lookup)
        self.assertTrue(initial.needs_confirmation)
        self.assertEqual(initial.unmeasured_reason, "INCOMPLETE")
        result = await self.lead_work.classify(self.change | self.classification)
        self.assertEqual(result.event_number, 4)
        ticket = self.current()
        self.assertEqual(ticket.sla_policy_id, policy.id)
        self.assertEqual(ticket.response_due_at, ticket.created_at + timedelta(minutes=5))
        self.assertEqual(ticket.due_at, ticket.created_at + timedelta(minutes=60))
        corrected, confirmed = ticket.history[-2:]
        self.assertEqual((corrected.event_type, confirmed.event_type), ("CORRECTION", "CLASSIFIED"))
        self.assertEqual(corrected.previous_values, dict.fromkeys(
            ("severity", "complaint_type", "category_id", "sla_policy_id", "response_due_at", "due_at")))
        self.assertEqual(corrected.new_values["category_id"], str(self.category.id))
        self.assertEqual(corrected.new_values["due_at"], ticket.due_at.isoformat())
        self.assertEqual(corrected.created_at, ticket.updated_at)
        self.assertEqual(confirmed.created_at, ticket.updated_at)
        self.assertEqual(confirmed.changed_by, self.lead.id)
        self.assertIsNone(confirmed.classification_issue_id)
        await commands(self.staff).claim(self.change | dict(expected_event_number=4))
        detail = await reads(self.staff).detail(self.lookup)
        self.assertTrue(detail.confirmed)
        self.assertFalse(detail.needs_confirmation)
        await self.lead_work.route(self.change | dict(expected_event_number=5, department_id=self.other.id))
        ticket = self.current()
        self.assertEqual((ticket.department_id, ticket.assigned_to, ticket.assigned_by,
                          ticket.assigned_at, ticket.category_id), (self.other.id, None, None, None, None))
        self.assertEqual(ticket.due_at, detail.due_at)
        route, correction = ticket.history[-2:]
        self.assertEqual((route.event_number, correction.event_number), (6, 7))
        self.assertEqual((route.assignment.previous_assignee_id, route.assignment.new_assignee_id),
                         (self.staff.id, None))
        self.assertEqual(correction.new_values, {"category_id": None})
        self.assertIn(("ROUTED", self.receiving.id, route.id), {
            (n.kind, n.recipient_membership_id, n.history_event_id) for n in ticket.notifications})
        with self.assertRaises(NotFound):
            await reads(self.staff).detail(self.lookup)
        self.assertTrue((await reads(self.receiving).detail(self.lookup)).needs_confirmation)
        await commands(self.receiving).classify(self.change | dict(expected_event_number=7, confirm=True))
        self.assertTrue((await reads(self.receiving).detail(self.lookup)).confirmed)
        self.assertEqual(await self.intake.submit_review(self.data), self.receipt)
        self.assertEqual(len(self.current().history), 8)

    async def test_ownership_history_assignment_triple_and_no_duplicate(self):
        assign = self.lead_work.assign
        for seq, previous, owner in ((2, None, self.staff.id), (3, self.staff.id, self.lead.id),
                                     (4, self.lead.id, None)):
            request = self.change | dict(expected_event_number=seq, assigned_to=owner)
            await assign(request)
            ticket = self.current()
            event = ticket.history[-1]
            self.assertEqual((ticket.assigned_to, ticket.assigned_by, ticket.assigned_at),
                             (owner, self.lead.id if owner else None, event.created_at if owner else None))
            self.assertEqual((event.assignment.previous_assignee_id, event.assignment.new_assignee_id),
                             (previous, owner))
            self.assertEqual(event.reason, request["reason"])
            self.assertEqual(ticket.status, "OPEN")
            self.assertIsNone(ticket.first_response_at)
            for expected in (seq, seq + 1):
                with self.assertRaises(Conflict):
                    await assign(request | dict(expected_event_number=expected))
        ticket = self.current()
        self.assertEqual([e.event_number for e in ticket.history], list(range(1, 6)))
        self.assertEqual({n.recipient_membership_id for n in ticket.notifications if n.kind == "ASSIGNED"},
                         {self.staff.id, self.lead.id})
        self.assertEqual(len(ticket.notifications), 3)

    async def test_detail_redaction_and_queue_filters(self):
        detail = await reads(self.manager).detail(self.lookup)
        self.assertEqual(detail.review_id, self.receipt.review_id)
        self.assertEqual(detail.description, self.item["description"])
        for member in (self.staff, self.lead):
            team = await reads(member).detail(self.lookup)
            self.assertEqual(team.location, "Room 102A")
            self.assertEqual(team.department_code, self.team.code)
            self.assertFalse({"title", "description", "review_id", "original_text", "reason",
                              "history", "created_by", "manual_request_hash"} & team.model_dump().keys())
            self.assertNotIn("Private", team.model_dump_json())
        await self.lead_work.claim(self.change)
        mine = await reads(self.lead).queue(self.site | dict(assignment="mine"))
        self.assertEqual([item.complaint_id for item in mine.items], [self.key])
        self.assertEqual(mine.items[0].event_number, 3)
        self.assertFalse((await reads(self.staff).queue(self.site | dict(assignment="mine"))).items)
        available = await reads(self.manager).queue(self.site | dict(assignment="unassigned"))
        self.assertEqual([item.complaint_id for item in available.items], [self.ticket.id])
        self.assertFalse((await reads(self.receiving).queue(self.site)).items)
        with self.assertRaises(AccessDenied):
            await reads(self.staff).queue(self.site | dict(department_id=self.other.id))

    async def race(self, *operations):
        original = work._lock
        barrier = asyncio.Barrier(len(operations))
        connections = set()

        async def synchronized(session, actor, request):
            connections.add(await session.scalar(sa.select(sa.func.pg_backend_pid())))
            await barrier.wait()
            return await original(session, actor, request)

        with patch.object(work, "_lock", synchronized):
            async with asyncio.timeout(10):
                results = await asyncio.gather(*operations, return_exceptions=True)
        self.assertEqual(len(connections), len(operations))
        self.assertEqual(sum(isinstance(r, ChangeReceipt) for r in results), 1, results)
        self.assertEqual(sum(isinstance(r, Conflict) for r in results), 1, results)

    async def test_concurrent_employee_manager_claim(self):
        await self.race(commands(self.staff).claim(self.change), self.lead_work.claim(self.change))
        ticket = self.current()
        self.assertIn(ticket.assigned_to, (self.staff.id, self.lead.id))
        self.assertEqual(ticket.assigned_by, ticket.assigned_to)
        self.assertEqual(len(ticket.history), 3)
        self.assertEqual(ticket.history[2].assignment.new_assignee_id, ticket.assigned_to)
        self.assertEqual([(n.recipient_membership_id, n.history_event_id)
                          for n in ticket.notifications if n.kind == "ASSIGNED"],
                         [(ticket.assigned_to, ticket.history[2].id)])
        for member in (self.staff, self.lead):
            mine = await reads(member).queue(self.site | dict(assignment="mine"))
            self.assertEqual(len(mine.items), int(member.id == ticket.assigned_to))
            with self.assertRaises(Conflict):
                await commands(member).claim(self.change | dict(expected_event_number=3))

    async def test_race_assignment_against_transfer(self):
        await self.race(
            self.manager_work.assign(self.change | dict(assigned_to=self.staff.id)),
            self.manager_work.route(self.change | dict(department_id=self.other.id)),
        )
        ticket = self.current()
        self.assertIn((ticket.department_id, ticket.assigned_to),
                      ((self.team.id, self.staff.id), (self.other.id, None)))
        self.assertEqual(len(ticket.history), 3)
        self.assertEqual(len(ticket.notifications), 2)
        self.assertEqual(ticket.history[-1].assignment.new_department_id, ticket.department_id)
        self.assertEqual(ticket.history[-1].assignment.new_assignee_id, ticket.assigned_to)

    async def wait_for_blocked_writer(self, blocker):
        # Wait for PostgreSQL to confirm contention on the intended transaction.
        while not self.db.scalar(sa.text("""
            SELECT EXISTS (
                SELECT 1 FROM pg_locks
                WHERE NOT granted AND :blocker = ANY(pg_blocking_pids(pid))
            )
        """), {"blocker": blocker}):
            await asyncio.sleep(0.01)

    async def test_waiting_claim_loses_visibility_after_transfer(self):
        deliver = work.notify_managers

        async def losing_claim():
            with self.assertRaises(NotFound):
                await commands(self.staff).claim(self.change)

        async def hold_transfer(session, ticket, event):
            await deliver(session, ticket, event)
            blocker = await session.scalar(sa.select(sa.func.pg_backend_pid()))
            group.create_task(losing_claim())
            await self.wait_for_blocked_writer(blocker)

        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            with patch.object(work, "notify_managers", hold_transfer):
                await self.manager_work.route(self.change | dict(department_id=self.other.id))
        ticket = self.current()
        self.assertEqual((ticket.department_id, ticket.assigned_to), (self.other.id, None))
        self.assertEqual(len(ticket.history), 3)
        self.assertIsNone(ticket.history[-1].assignment.new_assignee_id)
        self.assertCountEqual([(n.kind, n.recipient_membership_id) for n in ticket.notifications],
                              [("ROUTED", self.lead.id), ("ROUTED", self.receiving.id)])

    async def waiting_write(self, operation, member, failure):
        self.db.scalar(sa.select(m.Hotel.id).where(m.Hotel.id == self.local.id).with_for_update())
        task = asyncio.create_task(operation)
        try:
            async with asyncio.timeout(10):
                await self.wait_for_blocked_writer(self.db.scalar(sa.select(sa.func.pg_backend_pid())))
            self.close_membership(member)
            self.db.commit()
            with self.assertRaises(failure):
                await task
        finally:
            self.db.rollback()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(len(self.current().history), 2)

    async def test_waiting_assignment_rechecks_recipient_deactivation(self):
        await self.waiting_write(
            self.manager_work.assign(self.change | dict(assigned_to=self.staff.id)),
            self.staff, InvalidInput,
        )

    async def test_waiting_claim_rechecks_actor_and_blocks_later_reads(self):
        await self.waiting_write(commands(self.staff).claim(self.change), self.staff, AccessDenied)
        with self.assertRaises(AccessDenied):
            await reads(self.staff).queue(self.site)

    async def test_invalid_targets_and_permission_matrix(self):
        disabled = self.member("STAFF", self.team)
        self.db.get(m.User, disabled.user_id).is_active = False
        retired = self.department("OLD")
        retired.is_active = False
        foreign = self.save(m.Department(hotel_id=self.foreign.id, code="BED", name="Bedroom"))
        self.db.commit()
        for member in (self.manager, self.reception, self.receiving, self.visitor, disabled):
            with self.assertRaises(InvalidInput):
                await self.manager_work.assign(self.change | dict(assigned_to=member.id))
        for department in (retired, foreign):
            with self.assertRaises(InvalidInput):
                await self.lead_work.route(self.change | dict(department_id=department.id))
        for member in (self.reception, self.staff):
            client = commands(member)
            with self.assertRaises(AccessDenied):
                await client.classify(self.change | self.classification)
            with self.assertRaises(AccessDenied):
                await client.route(self.change | dict(department_id=self.other.id))
            with self.assertRaises(AccessDenied):
                await client.assign(self.change | dict(assigned_to=self.staff.id))
        with self.assertRaises(AccessDenied):
            await self.manager_work.claim(self.change)
        with self.assertRaises(AccessDenied):
            await self.lead_work.classify(self.change | dict(department_id=self.other.id))
        with self.assertRaises(NotFound):
            await commands(self.receiving).claim(self.change)
        with self.assertRaises(NotFound):
            await commands(self.visitor).classify(self.change | dict(hotel_id=self.foreign.id))
        self.assertEqual(len(self.current().history), 2)

    async def test_request_does_not_transfer_or_grant_access(self):
        request = self.change | dict(department_id=self.other.id)
        await commands(self.staff).request_transfer(request)
        with self.assertRaises(Conflict):
            await commands(self.staff).request_transfer(request)
        with self.assertRaises(NotFound):
            await reads(self.receiving).detail(self.lookup)
        ticket = self.current()
        self.assertEqual(ticket.department_id, self.team.id)
        event = ticket.history[-1]
        self.assertEqual((event.event_type, event.requested_department_id, event.changed_by),
                         ("TRANSFER_REQUEST", self.other.id, self.staff.id))
        self.assertIsNone(event.assignment)
        self.assertEqual([(n.kind, n.recipient_membership_id) for n in ticket.notifications
                          if n.history_event_id == event.id], [("TRANSFER_REQUESTED", self.lead.id)])

    async def test_frozen_and_inactive_work_rejects_all_changes(self):
        ticket = self.current()
        for status in ("PENDING_APPROVAL", "RESOLVED", "CANCELLED"):
            ticket.status = status
            ticket.resolved_at = ticket.created_at if status == "RESOLVED" else None
            self.db.commit()
            for call, extra in (
                (self.lead_work.claim, {}), (self.lead_work.assign, dict(assigned_to=self.staff.id)),
                (self.lead_work.route, dict(department_id=self.other.id)),
                (self.lead_work.request_transfer, dict(department_id=self.other.id)),
                (self.lead_work.classify, self.classification),
            ):
                with self.subTest(status=status, command=call.__name__), self.assertRaises(Conflict):
                    await call(self.change | extra)
            items = (await reads(self.staff).queue(self.site)).items
            self.assertEqual(self.key in [item.complaint_id for item in items], status == "PENDING_APPROVAL")
        self.assertEqual(len(self.current().history), 2)

    async def test_queue_keyset_ties_hidden_parents_and_isolation(self):
        items = [self.item | dict(manual_request_key=uuid4(), location="Guest contact 555 1234")
                 for _ in range(5)]
        data = self.data | dict(idempotency_key=uuid4(), complaints=items)
        batch = await self.intake.submit_review(data)
        ids = [r.complaint_id for r in batch.complaints]
        self.assertIsNone((await reads(self.staff).detail(dict(
            **self.site, complaint_id=ids[0]))).location)
        hidden = self.db.get(m.Complaint, ids[1])
        hidden.deleted_at, hidden.deleted_by = hidden.created_at, self.manager.id
        parent = self.db.get(m.Review, self.receipt.review_id)
        parent.deleted_at, parent.deleted_by = parent.created_at, self.manager.id
        sibling = self.complaint(self.other)
        self.db.commit()
        staff = reads(self.staff)
        after, seen = None, []
        for _ in range(3):
            page = await staff.queue(self.site | dict(after=after, limit=2))
            seen.extend(row.complaint_id for row in page.items)
            after = page.next_cursor
        self.assertIsNone(after)
        self.assertEqual(seen, [self.ticket.id, ids[0], *ids[2:]])
        for key in (sibling.id, hidden.id, self.key):
            with self.assertRaises(NotFound):
                await staff.detail(self.lookup | dict(complaint_id=key))
        with self.assertRaises(NotFound):
            await self.lead_work.claim(self.change)
        with self.assertRaises(AccessDenied):
            await reads(self.reception).queue(self.site)
        with self.assertRaises(AccessDenied):
            await reads(self.reception).detail(self.lookup)
        with self.assertRaises(AccessDenied):
            await reads(self.visitor).queue(self.site)
        with self.assertRaises(NotFound):
            await reads(self.visitor).detail(self.lookup | dict(hotel_id=self.foreign.id))
        self.assertFalse((await reads(self.visitor).queue(dict(hotel_id=self.foreign.id))).items)
        other = await reads(self.manager).queue(self.site | dict(department_id=self.other.id))
        self.assertEqual([row.complaint_id for row in other.items], [sibling.id])

    async def test_queue_rechecks_visibility_and_ownership_between_pages(self):
        batch = await self.intake.submit_review(self.data | dict(
            idempotency_key=uuid4(),
            complaints=[self.item | dict(manual_request_key=uuid4()) for _ in range(6)]))
        ids = [row.complaint_id for row in batch.complaints]
        staff = reads(self.staff)
        query = self.site | dict(assignment="unassigned", limit=3)
        first = await staff.queue(query)
        self.assertEqual([row.complaint_id for row in first.items], [self.ticket.id, self.key, ids[0]])
        self.assertIsNotNone(first.next_cursor)
        await self.manager_work.route(self.change | dict(
            complaint_id=ids[1], department_id=self.other.id))
        await self.lead_work.assign(self.change | dict(complaint_id=ids[2], assigned_to=self.staff.id))
        hidden = self.db.get(m.Complaint, ids[3])
        hidden.deleted_at, hidden.deleted_by = self.db.scalar(sa.select(sa.func.clock_timestamp())), self.manager.id
        self.db.commit()
        second = await staff.queue(query | dict(after=first.next_cursor))
        self.assertEqual([row.complaint_id for row in second.items], ids[4:])
        self.assertIsNone(second.next_cursor)
        mine = await staff.queue(self.site | dict(assignment="mine"))
        self.assertEqual([row.complaint_id for row in mine.items], [ids[2]])

    async def test_classification_incomplete_wrong_category_and_optional_category(self):
        wrong = self.save(m.ComplaintCategory(
            hotel_id=self.local.id, department_id=self.other.id, code="AC", name="Cooling"))
        inactive = self.save(m.ComplaintCategory(
            hotel_id=self.local.id, department_id=self.team.id, code="OLD", name="Old", is_active=False))
        self.db.commit()
        for fields in (dict(confirm=True), dict(confirm=True, severity="LOW"),
                       dict(confirm=True, complaint_type="OPERATIONAL"),
                       dict(category_id=wrong.id), dict(category_id=inactive.id),
                       dict(category_id=uuid4())):
            with self.assertRaises(InvalidInput):
                await self.lead_work.classify(self.change | fields)
        await self.lead_work.classify(self.change | dict(severity="LOW", complaint_type="IMPROVEMENT"))
        detail = await reads(self.lead).detail(self.lookup)
        self.assertTrue(detail.needs_confirmation)
        self.assertEqual(detail.unmeasured_reason, "NO_POLICY")
        await self.lead_work.classify(self.change | dict(expected_event_number=3, confirm=True))
        with self.assertRaises(Conflict):
            await self.lead_work.classify(self.change | dict(expected_event_number=4, confirm=True))
        await self.lead_work.classify(self.change | dict(expected_event_number=4,
                                                         category_id=self.category.id))
        self.assertTrue((await reads(self.lead).detail(self.lookup)).needs_confirmation)
        await self.lead_work.classify(self.change | dict(expected_event_number=5,
                                                         category_id=None, confirm=True))
        self.assertTrue((await reads(self.lead).detail(self.lookup)).confirmed)
        self.assertEqual(self.current().history[-2].new_values, {"category_id": None})

    async def test_hotel_manager_routes_and_confirms_unrouted_work(self):
        result = await self.intake.submit_review(self.data | dict(
            idempotency_key=uuid4(), complaints=[self.item | dict(
                department_id=None, manual_request_key=uuid4())]))
        request = self.change | dict(expected_event_number=1,
                                     complaint_id=result.complaints[0].complaint_id)
        with self.assertRaises(NotFound):
            await self.lead_work.claim(request)
        with self.assertRaises(InvalidInput):
            await self.manager_work.classify(request | dict(confirm=True, severity="LOW",
                                                              complaint_type="OPERATIONAL"))
        with self.assertRaises(Conflict):
            await self.manager_work.assign(request | dict(assigned_to=self.staff.id))
        change = await self.manager_work.classify(request | self.classification | dict(
            department_id=self.team.id))
        ticket = self.db.get(m.Complaint, change.complaint_id)
        self.assertEqual([e.event_type for e in ticket.history],
                         ["STATUS", "ASSIGNMENT", "CORRECTION", "CLASSIFIED"])
        self.assertEqual(len({e.created_at for e in ticket.history[1:]}), 1)
        self.assertEqual(ticket.notifications[0].recipient_membership_id, self.lead.id)
        self.assertIsNone(ticket.assigned_to)

    async def test_policy_replacement_explicit_reassessment_and_missing_terms(self):
        old = self.terms(60)
        self.terms(80, kind=None)
        self.db.commit()
        await self.lead_work.classify(self.change | self.classification)
        ticket = self.current()
        original = ticket.due_at
        old.is_active = False
        self.db.flush()
        replacement = self.terms(30)
        self.db.commit()
        await self.lead_work.classify(self.change | dict(expected_event_number=4, category_id=None))
        ticket = self.current()
        self.assertEqual((ticket.sla_policy_id, ticket.due_at), (old.id, original))
        await self.lead_work.classify(self.change | dict(expected_event_number=5, reassess=True))
        ticket = self.current()
        self.assertEqual(ticket.due_at, ticket.created_at + timedelta(minutes=30))
        correction = ticket.history[-1]
        self.assertEqual(correction.previous_values["due_at"], original.isoformat())
        self.assertEqual(correction.previous_values["sla_policy_id"], str(old.id))
        self.assertEqual(correction.new_values["sla_policy_id"], str(replacement.id))
        self.assertEqual(correction.previous_values["severity"], "HIGH")
        self.assertEqual(correction.new_values["complaint_type"], "OPERATIONAL")
        with self.assertRaises(Conflict):
            await self.lead_work.classify(self.change | dict(expected_event_number=6, reassess=True))
        await self.lead_work.classify(self.change | dict(expected_event_number=6,
                                                         complaint_type="IMPROVEMENT"))
        ticket = self.current()
        self.assertEqual((ticket.sla_policy_id, ticket.response_due_at, ticket.due_at), (None,) * 3)
        self.assertEqual(ticket.history[-1].previous_values, correction.new_values)

    async def test_reassessment_waits_for_concurrent_policy_replacement(self):
        old = self.terms(60)
        self.db.commit()
        await self.lead_work.classify(self.change | self.classification)
        self.db.scalar(sa.select(m.Hotel.id).where(m.Hotel.id == self.local.id).with_for_update())
        old.is_active = False
        self.db.flush()
        replacement = self.terms(20)
        request = self.change | dict(expected_event_number=4, reassess=True)
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            group.create_task(self.lead_work.classify(request))
            await self.wait_for_blocked_writer(self.db.scalar(sa.select(sa.func.pg_backend_pid())))
            self.db.commit()
        ticket = self.current()
        self.assertEqual(ticket.sla_policy_id, replacement.id)
        self.assertEqual(ticket.due_at, ticket.created_at + timedelta(minutes=20))
        correction = ticket.history[-1]
        self.assertEqual((correction.event_number, correction.event_type), (5, "CORRECTION"))
        self.assertEqual(correction.previous_values["sla_policy_id"], str(old.id))
        self.assertEqual(correction.new_values["sla_policy_id"], str(replacement.id))
        self.assertTrue((await reads(self.lead).detail(self.lookup)).confirmed)

    async def test_retired_category_survives_corrections_confirmation_and_reassessment(self):
        self.terms(60)
        self.db.commit()
        classify = self.manager_work.classify
        await classify(self.change | self.classification)
        self.category.is_active = False
        self.db.commit()
        await classify(self.change | dict(expected_event_number=4, severity="CRITICAL"))
        ticket = self.current()
        self.assertEqual(ticket.category_id, self.category.id)
        self.assertIsNone(ticket.due_at)
        self.assertEqual(ticket.history[-1].previous_values["severity"], "HIGH")
        self.assertNotIn("category_id", ticket.history[-1].new_values)
        self.assertCountEqual([n.kind for n in ticket.notifications], ["ROUTED", "CRITICAL", "CRITICAL"])
        await classify(self.change | dict(expected_event_number=5, confirm=True))
        policy = self.terms(30, severity="CRITICAL")
        self.db.commit()
        await classify(self.change | dict(expected_event_number=6, reassess=True))
        ticket = self.current()
        self.assertEqual((ticket.category_id, ticket.sla_policy_id), (self.category.id, policy.id))
        self.assertEqual(ticket.due_at, ticket.created_at + timedelta(minutes=30))
        self.assertTrue((await reads(self.manager).detail(self.lookup)).confirmed)
        transfer = self.change | dict(expected_event_number=7, department_id=self.other.id)
        with self.assertRaises(InvalidInput):
            await classify(transfer | dict(category_id=self.category.id))
        await self.manager_work.route(transfer)
        self.assertIsNone(self.current().category_id)
        with self.assertRaises(InvalidInput):
            await classify(self.change | dict(expected_event_number=9, department_id=self.team.id,
                                               category_id=self.category.id))

    async def test_elapsed_legacy_snapshot_and_response_preserved(self):
        legacy = self.terms(60, kind=None)
        typed = self.terms(10)
        created = self.now - timedelta(hours=3)
        ticket = self.save(m.Complaint(
            hotel_id=self.local.id, review_id=self.review.id, department_id=self.team.id,
            title="Lamp", description="Light failed", created_at=created, severity="HIGH",
            sla_policy_id=legacy.id, response_due_at=created + timedelta(minutes=5),
            due_at=created + timedelta(minutes=60), first_response_at=created + timedelta(minutes=7),
            status="IN_PROGRESS"))
        for number, previous, status, instant in (
            (1, None, "OPEN", created), (2, "OPEN", "IN_PROGRESS", ticket.first_response_at),
        ):
            self.save(m.ComplaintHistory(
                hotel_id=self.local.id, complaint_id=ticket.id, event_number=number,
                event_type="STATUS", previous_status=previous, new_status=status,
                changed_by=self.manager.id, created_at=instant))
        self.db.commit()
        await self.manager_work.classify(self.change | dict(complaint_id=ticket.id,
                                                           complaint_type="OPERATIONAL", confirm=True))
        self.db.refresh(ticket)
        self.assertEqual(ticket.sla_policy_id, typed.id)
        self.assertEqual(ticket.due_at, created + timedelta(minutes=10))
        self.assertLess(ticket.due_at, ticket.updated_at)
        self.assertEqual(ticket.first_response_at, created + timedelta(minutes=7))
        old = ticket.history[2].previous_values
        self.assertEqual(old["sla_policy_id"], str(legacy.id))
        self.assertEqual(old["due_at"], (created + timedelta(minutes=60)).isoformat())
        self.assertIsNone(old["complaint_type"])

    async def test_critical_improvement_and_eligible_recipients(self):
        second = self.member("DEPARTMENT_MANAGER", self.team)
        inactive = self.member("HOTEL_MANAGER")
        self.close_membership(inactive)
        disabled = self.member("DEPARTMENT_MANAGER", self.team)
        self.db.get(m.User, disabled.user_id).is_active = False
        policy = self.terms(1440, "CRITICAL", "IMPROVEMENT")
        self.db.commit()
        await self.manager_work.classify(self.change | dict(severity="CRITICAL"))
        await self.lead_work.classify(self.change | dict(expected_event_number=3,
                                                         complaint_type="IMPROVEMENT", confirm=True))
        await self.lead_work.classify(self.change | dict(expected_event_number=5, severity="LOW"))
        ticket = self.current()
        expected = {(kind, member.id, ticket.history[index].id)
                    for kind, index in (("CRITICAL", 2), ("IMPROVEMENT", 3))
                    for member in (self.manager, self.lead, second)}
        alerts = [(n.kind, n.recipient_membership_id, n.history_event_id)
                  for n in ticket.notifications if n.kind != "ROUTED"]
        self.assertEqual(set(alerts), expected)
        self.assertEqual(len(alerts), 6)
        self.assertEqual(ticket.history[-1].previous_values["sla_policy_id"], str(policy.id))
        self.assertEqual(ticket.history[-1].previous_values["due_at"],
                         (ticket.created_at + timedelta(days=1)).isoformat())
        self.assertIsNone(ticket.due_at)
        detail = await reads(self.lead).detail(self.lookup)
        self.assertEqual(detail.critical_improvement_action_due_at, ticket.created_at + timedelta(days=1))
        self.assertEqual(detail.critical_improvement_response_base,
                         ticket.created_at + timedelta(minutes=5))

    async def test_critical_improvement_reentry_keeps_targets_and_distinct_event_notices(self):
        improvement = self.terms(1440, "CRITICAL", "IMPROVEMENT")
        operational = self.terms(60, "CRITICAL", "OPERATIONAL")
        self.db.commit()
        classify = self.lead_work.classify
        await classify(self.change | dict(severity="CRITICAL", complaint_type="IMPROVEMENT"))
        original = self.current()
        first_event = original.history[-1].id
        first_alerts = {n.id for n in original.notifications if n.kind == "CRITICAL"}
        self.assertEqual(len(first_alerts), 2)
        for seq, policy in ((3, operational), (4, improvement)):
            await classify(self.change | dict(expected_event_number=seq,
                                              complaint_type=policy.complaint_type))
            ticket = self.current()
            self.assertEqual(ticket.sla_policy_id, policy.id)
            detail = await reads(self.lead).detail(self.lookup)
            self.assertEqual(detail.critical_improvement_response_base,
                             ticket.created_at + timedelta(minutes=5))
            self.assertEqual(detail.critical_improvement_action_due_at,
                             ticket.created_at + timedelta(days=1))
            self.assertEqual(detail.due_at, ticket.created_at + timedelta(
                minutes=policy.resolution_time_minutes))
        exit_event, reentry = ticket.history[-2:]
        self.assertEqual(exit_event.previous_values["complaint_type"], "IMPROVEMENT")
        self.assertEqual(exit_event.new_values, reentry.previous_values)
        self.assertEqual(reentry.new_values, exit_event.previous_values)
        alerts = [n for n in ticket.notifications if n.kind != "ROUTED"]
        self.assertEqual({n.id for n in alerts if n.kind == "CRITICAL"}, first_alerts)
        self.assertCountEqual(
            [(n.kind, n.history_event_id, n.recipient_membership_id) for n in alerts],
            [(kind, event_id, member.id) for member in (self.manager, self.lead)
             for kind, event_id in (("CRITICAL", first_event), ("IMPROVEMENT", reentry.id))],
        )

    async def test_missing_critical_policy_keeps_fixed_targets_and_single_alert_kind(self):
        with self.assertLogs("app.business", "WARNING"):
            await self.lead_work.classify(self.change | dict(
                severity="CRITICAL", complaint_type="IMPROVEMENT", confirm=True))
        ticket = self.current()
        detail = await reads(self.lead).detail(self.lookup)
        self.assertEqual((ticket.sla_policy_id, detail.response_due_at, detail.due_at), (None,) * 3)
        self.assertEqual(detail.unmeasured_reason, "NO_POLICY")
        self.assertEqual(detail.critical_improvement_action_due_at,
                         ticket.created_at + timedelta(days=1))
        self.assertEqual(detail.critical_improvement_response_base,
                         ticket.created_at + timedelta(minutes=5))
        self.assertCountEqual([n.kind for n in ticket.notifications], ["ROUTED", "CRITICAL", "CRITICAL"])

    async def test_decided_suggestion_is_scoped_and_preserved_on_human_correction(self):
        scope = dict(hotel_id=self.local.id, review_id=self.receipt.review_id)
        run = self.save(m.AnalysisRun(
            **scope, attempt_number=1, trigger_type="AUTOMATIC", status="COMPLETED",
            started_at=self.now, expires_at=self.now + timedelta(minutes=1), completed_at=self.now))
        step = self.save(m.AnalysisStep(
            **scope, analysis_run_id=run.id, step_number=1, layer="DECISIONS_API",
            model_name="synthetic", prompt_version="v1", status="COMPLETED",
            structured_result={"issue_keys": ["linen"]}, created_at=self.now, completed_at=self.now))
        issue = self.save(m.AnalysisIssue(
            **scope, analysis_step_id=step.id, issue_key="linen", title="Private model title",
            description="Private model description", predicted_severity="LOW",
            predicted_department_id=self.team.id, disposition="MATCHED", complaint_id=self.key,
            decided_by=self.manager.id, reason="Existing ticket", created_at=self.now, decided_at=self.now))
        self.db.commit()
        detail = await reads(self.lead).detail(self.lookup)
        self.assertEqual(detail.suggestions[0].issue_id, issue.id)
        self.assertNotIn("Private", detail.model_dump_json())
        self.assertNotIn("suggestions", (await reads(self.staff).detail(self.lookup)).model_dump())
        request = self.change | self.classification
        with self.assertRaises(NotFound):
            await self.lead_work.classify(request | dict(classification_issue_id=uuid4()))
        await self.lead_work.classify(request | dict(classification_issue_id=issue.id))
        ticket = self.current()
        self.assertEqual(ticket.history[-1].classification_issue_id, issue.id)
        self.assertEqual(issue.predicted_severity, "LOW")
        self.assertEqual(ticket.severity, "HIGH")
        await self.manager_work.route(self.change | dict(expected_event_number=4, department_id=self.other.id))
        self.assertFalse((await reads(self.receiving).detail(self.lookup)).suggestions)
        with self.assertRaises(NotFound):
            await commands(self.receiving).classify(self.change | dict(
                expected_event_number=6, confirm=True, classification_issue_id=issue.id))

    async def test_combined_transfer_correction_confirmation_rolls_back_flushed_writes(self):
        await commands(self.staff).claim(self.change)
        before = self.current()
        history = [event.id for event in before.history]
        notices = {notice.id for notice in before.notifications}
        owner = before.assigned_to, before.assigned_by, before.assigned_at
        request = self.change | dict(expected_event_number=3, department_id=self.other.id,
                                     severity="CRITICAL", complaint_type="OPERATIONAL", confirm=True)
        append = work.append_history
        flushed = []

        async def fail_after_confirmation(session, ticket, event, **kwargs):
            await append(session, ticket, event, **kwargs)
            flushed.append(event.event_type)
            if event.event_type == "CLASSIFIED":
                await session.execute(sa.text("SELECT 1 / 0"))

        with patch.object(work, "append_history", fail_after_confirmation), self.assertRaises(BusinessError):
            await self.manager_work.classify(request)
        self.assertEqual(flushed, ["ASSIGNMENT", "CORRECTION", "CLASSIFIED"])
        ticket = self.current()
        self.assertEqual(ticket.department_id, self.team.id)
        self.assertEqual((ticket.assigned_to, ticket.assigned_by, ticket.assigned_at), owner)
        self.assertEqual((ticket.severity, ticket.complaint_type), (None, None))
        self.assertEqual([event.id for event in ticket.history], history)
        self.assertEqual({notice.id for notice in ticket.notifications}, notices)
        result = await self.manager_work.classify(request)
        self.assertEqual(result.event_number, 6)
        self.assertTrue((await reads(self.receiving).detail(self.lookup)).confirmed)

    async def test_history_notification_and_commit_failures_are_atomic(self):
        engine = business_engine.sync_engine
        for table in ("complaint_assignment_history", "notifications"):
            def fail(conn, cursor, statement, parameters, context, many):
                if statement.startswith(f"INSERT INTO {table} "):
                    return "SELECT 1 / 0", ()
                return statement, parameters

            sa.event.listen(engine, "before_cursor_execute", fail, retval=True)
            try:
                with self.assertRaises(BusinessError) as caught:
                    await self.lead_work.claim(self.change)
                self.assertEqual(str(caught.exception), "Complaint update failed")
            finally:
                sa.event.remove(engine, "before_cursor_execute", fail)
            ticket = self.current()
            self.assertIsNone(ticket.assigned_to)
            self.assertEqual((len(ticket.history), len(ticket.notifications)), (2, 1))

        def fail_commit(session):
            session.execute(sa.text("SELECT 1 / 0"))

        sa.event.listen(Session, "before_commit", fail_commit)
        try:
            with self.assertRaises(BusinessError):
                await self.manager_work.classify(self.change | self.classification | dict(severity="CRITICAL"))
        finally:
            sa.event.remove(Session, "before_commit", fail_commit)
        ticket = self.current()
        self.assertIsNone(ticket.severity)
        self.assertEqual((len(ticket.history), len(ticket.notifications)), (2, 1))
        await self.lead_work.claim(self.change)
