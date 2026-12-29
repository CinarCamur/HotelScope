"""Committed intake under the restricted login on guarded disposable PostgreSQL."""

import asyncio
import hashlib
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app import models as m
from app.business import intake
from app.business.errors import AccessDenied, BusinessError, Conflict, InvalidInput, NotFound
from app.business.events import append_history, notify_managers
from app.business.intake import IntakeService
from app.business.intake_requests import ManualComplaint
from app.business.sessions import business_engine, sessions
from app.business.work import WorkService
from app.models.enums import ComplaintStatus, ComplaintType, SeverityLevel
from tests.test_business_access import BusinessFixture, SyntheticIdentity, service


def writer(member):
    return IntakeService(SyntheticIdentity(member.user_id))


def issue(**values):
    return dict(manual_request_key=uuid4(), title="Sheets", description="Stained") | values


class IntakeTests(BusinessFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.repair_lead = self.member("DEPARTMENT_MANAGER", self.other)
        self.db.commit()
        self.receptionist = writer(self.reception)
        self.hotel_manager = writer(self.manager)
        self.linen = issue(department_id=self.team.id, location="  Room A ")
        self.ac = issue(title="AC", description="Not cooling", department_id=self.other.id)
        self.data = dict(hotel_id=self.local.id, idempotency_key=uuid4(), source_id=self.source,
                         original_text="  Çarşaf kirli.\nKlima çalışmıyor.  ", stay_status="CURRENT",
                         complaints=[self.linen, self.ac])
        self.later = self.review_lookup | dict(expected_complaint_ids=[self.ticket.id],
                                               complaint=issue())

    def rows(self, model):
        return self.db.scalars(sa.select(model).where(model.hotel_id == self.local.id)).all()

    def assert_no_batch(self):
        self.assertEqual([r.id for r in self.rows(m.Review)], [self.review.id])
        self.assertEqual([r.id for r in self.rows(m.Complaint)], [self.ticket.id])
        for model in (m.ComplaintHistory, m.ComplaintAssignmentHistory, m.Notification):
            self.assertEqual(self.rows(model), [])

    async def test_visit_atomic_evidence_receipt_and_no_analysis(self):
        result = await self.receptionist.submit_review(self.data)
        review = self.db.get(m.Review, result.review_id)
        self.assertEqual((review.original_text, review.stay_status, review.created_by),
                         (self.data["original_text"], "CURRENT", self.reception.id))
        self.assertEqual(review.analysis_runs, [])
        self.assertEqual(len(review.complaints), 2)
        self.assertEqual(result.model_dump(), {
            "review_id": review.id, "analysis_status": "PENDING",
            "complaints": tuple(dict(complaint_id=key, status="OPEN")
                                for key in sorted(t.id for t in review.complaints)),
        })
        self.assertEqual(result, await service(self.reception).receipt(
            self.review_lookup | dict(review_id=review.id)))
        for ticket in review.complaints:
            self.assertEqual((ticket.created_by, ticket.is_intake, ticket.manual_request_version),
                             (self.reception.id, True, 2))
            self.assertEqual(len(ticket.manual_request_hash), 32)
            self.assertEqual(ticket.location, "Room A" if ticket.title == "Sheets" else None)
            self.assertEqual((ticket.created_at, ticket.updated_at), (review.created_at,) * 2)
            self.assertEqual((ticket.assigned_to, ticket.assigned_at, ticket.assigned_by,
                              ticket.severity, ticket.category_id, ticket.complaint_type,
                              ticket.sla_policy_id, ticket.first_response_at), (None,) * 8)
            opened, route = ticket.history
            self.assertEqual((opened.event_number, opened.event_type, opened.previous_status,
                              opened.new_status), (1, "STATUS", None, "OPEN"))
            self.assertEqual((route.event_number, route.event_type), (2, "ASSIGNMENT"))
            self.assertTrue(route.reason.strip())
            for event in ticket.history:
                self.assertEqual((event.changed_by, event.created_at, event.evidence_version),
                                 (self.reception.id, review.created_at, 2))
            detail = route.assignment
            self.assertEqual((detail.previous_department_id, detail.previous_assignee_id,
                              detail.new_department_id, detail.new_assignee_id),
                             (None, None, ticket.department_id, None))
            lead = self.lead if ticket.title == "Sheets" else self.repair_lead
            notice, = ticket.notifications
            self.assertEqual((notice.recipient_membership_id, notice.history_event_id,
                              notice.kind, notice.created_at, notice.read_at),
                             (lead.id, route.id, "ROUTED", ticket.created_at, None))

    async def test_review_only_metadata_and_exact_immutable_inputs(self):
        source = self.db.scalar(sa.select(m.ReviewSource.id).where(m.ReviewSource.code == "GOOGLE"))
        data = self.data | dict(complaints=[], source_id=source, external_review_id="123",
                                rating="4.00", rating_scale=5, language_code="tr",
                                reviewed_at="2026-01-01T03:00:00+03:00")
        del data["stay_status"]
        lead = writer(self.lead)
        result = await lead.submit_review(data)
        self.assertEqual(result.model_dump(), dict(review_id=result.review_id, analysis_status="PENDING"))
        same = data | dict(stay_status="UNKNOWN", rating=4, reviewed_at="2026-01-01T00:00:00Z")
        self.assertEqual(result, await lead.submit_review(same))
        for change in (dict(original_text=data["original_text"].strip()), dict(stay_status="PAST"),
                       dict(language_code=None), dict(rating=8, rating_scale=10),
                       dict(external_review_id="124"), dict(source_id=self.source),
                       dict(reviewed_at="2026-01-01T00:00:01Z")):
            with self.subTest(change=change), self.assertRaises(Conflict):
                await lead.submit_review(data | change)
        with self.assertRaises(Conflict):
            await self.hotel_manager.submit_review(data)
        self.assertEqual(len(self.rows(m.Review)), 2)
        self.assertEqual(len(self.rows(m.Complaint)), 1)

    async def test_permissions_and_replacement_membership(self):
        for member in (self.lead, self.staff, self.reception):
            with self.assertRaises(AccessDenied):
                await writer(member).add_complaint(self.later)
            with self.assertRaises(AccessDenied):
                await service(member).review_complaint_ids(self.review_lookup)
        for member in (self.lead, self.staff, self.visitor):
            with self.assertRaises(AccessDenied):
                await writer(member).submit_review(self.data)
        with self.assertRaises(AccessDenied):
            await writer(self.staff).submit_review(self.data | dict(complaints=[]))
        for field in ("severity", "complaint_type", "category_id"):
            with self.assertRaises(AccessDenied):
                await self.receptionist.submit_review(self.data | dict(
                    complaints=[self.linen | {field: None}]))
        self.assert_no_batch()
        receipt = await self.receptionist.submit_review(self.data)
        self.close_membership(self.reception)
        self.db.commit()
        with self.assertRaises(AccessDenied):
            await self.receptionist.submit_review(self.data)
        self.member("RECEPTIONIST", self.team, user_id=self.reception.user_id)
        self.db.commit()
        with self.assertRaises(NotFound):
            await self.receptionist.submit_review(self.data)
        with self.assertRaises(NotFound):
            await service(self.reception).receipt(self.review_lookup | dict(review_id=receipt.review_id))

    async def test_reception_cannot_supply_implicit_classification_or_workflow_state(self):
        class CriticalTicket(ManualComplaint):
            severity: SeverityLevel = SeverityLevel.CRITICAL

        class PendingTicket(ManualComplaint):
            status: ComplaintStatus = ComplaintStatus.PENDING_APPROVAL

        for item in (CriticalTicket(**self.linen),
                     ManualComplaint.model_construct(**self.linen, _fields_set=set(self.linen),
                                                     complaint_type=ComplaintType.IMPROVEMENT)):
            with self.assertRaises(AccessDenied):
                await self.receptionist.submit_review(self.data | dict(complaints=[item]))
        with self.assertRaises(InvalidInput):
            await self.receptionist.submit_review(self.data | dict(complaints=[PendingTicket(**self.ac)]))
        self.assert_no_batch()
        receipt = await self.receptionist.submit_review(self.data | dict(
            complaints=[ManualComplaint(**self.linen), ManualComplaint(**self.ac)]))
        self.assertEqual(receipt, await self.receptionist.submit_review(self.data))
        self.assertTrue(all(row.status == "OPEN" for row in receipt.complaints))

    async def test_invalid_route_precedes_external_and_child_reservations(self):
        stranger = self.member("RECEPTIONIST", self.team)
        self.db.commit()
        early, late = sorted([uuid4(), uuid4()])
        reserved = self.ac | dict(manual_request_key=early)
        await self.receptionist.submit_review(self.data | dict(
            external_review_id="reserved", complaints=[self.linen, reserved]))
        submit = writer(stranger).submit_review
        # The reserved item sorts before the invalid item in insertion order.
        invalid = issue(department_id=uuid4(), manual_request_key=late)
        for external, first in (("unused", issue()), ("reserved", issue()), ("unused", reserved)):
            request = self.data | dict(idempotency_key=uuid4(), external_review_id=external,
                                       complaints=[first, invalid])
            with self.subTest(external=external), self.assertRaises(InvalidInput):
                await submit(request)
        self.assertEqual(len(self.rows(m.Review)), 2)
        self.assertEqual(len(self.rows(m.Complaint)), 3)
        self.assertEqual(len(self.rows(m.Notification)), 2)
        with self.assertRaises(InvalidInput):
            await self.hotel_manager.add_complaint(self.later | dict(complaint=invalid))

    async def test_isolation_and_selection(self):
        foreign = self.save(m.Department(hotel_id=self.foreign.id, code="LINEN", name="Linen"))
        retired = self.department("RETIRED")
        retired.is_active = False
        category = self.save(m.ComplaintCategory(hotel_id=self.local.id, department_id=self.team.id,
                                                code="LINEN", name="Linen"))
        self.db.commit()
        for invalid in (issue(department_id=foreign.id), issue(department_id=retired.id),
                        self.ac | dict(category_id=category.id)):
            with self.assertRaises(InvalidInput):
                await self.hotel_manager.submit_review(self.data | dict(complaints=[self.linen, invalid]))
        category.is_active = False
        self.db.commit()
        with self.assertRaises(InvalidInput):
            await self.hotel_manager.submit_review(self.data | dict(
                complaints=[self.linen | dict(category_id=category.id)]))
        with self.assertRaises(InvalidInput):
            await self.hotel_manager.submit_review(self.data | dict(source_id=uuid4()))
        self.assert_no_batch()
        visitor = writer(self.visitor)
        with self.assertRaises(NotFound):
            await visitor.add_complaint(self.later | dict(hotel_id=self.foreign.id))
        first = await self.hotel_manager.submit_review(self.data | dict(complaints=[issue()]))
        other = await visitor.submit_review(self.data | dict(hotel_id=self.foreign.id, complaints=[]))
        self.assertNotEqual(first.review_id, other.review_id)

    async def test_matching_replay_after_edits_retirement_and_later_ticket(self):
        first = await self.receptionist.submit_review(self.data)
        lookup = dict(hotel_id=self.local.id, review_id=first.review_id)
        ids = await service(self.manager).review_complaint_ids(lookup)
        self.assertEqual(ids, tuple(c.complaint_id for c in first.complaints))
        later = await self.hotel_manager.add_complaint(lookup | dict(
            expected_complaint_ids=ids, complaint=issue()))
        review = self.db.get(m.Review, first.review_id)
        review.analysis_status = "FAILED"
        for row in review.complaints:
            if row.is_intake:
                row.title = "Edited"
                row.department_id = self.team.id
                row.status = "IN_PROGRESS"
        self.other.is_active = False
        self.db.commit()
        replay = await self.receptionist.submit_review(self.data | dict(complaints=[self.ac, self.linen]))
        self.assertEqual(replay.analysis_status, "FAILED")
        self.assertEqual(tuple(c.complaint_id for c in replay.complaints), ids)
        self.assertTrue(all(c.status == "IN_PROGRESS" for c in replay.complaints))
        self.assertNotIn(later.complaint_id, ids)
        self.assertEqual(len(self.rows(m.ComplaintHistory)), 5)
        self.assertEqual(len(self.rows(m.Notification)), 2)
        for items in ([self.ac], [self.linen, self.ac, issue()],
                      [self.linen | dict(location="B"), self.ac],
                      [self.linen | dict(description="Edited"), self.ac]):
            with self.assertRaises(Conflict):
                await self.receptionist.submit_review(self.data | dict(complaints=items))

    async def test_hidden_targets_reserved_and_filtered(self):
        first = await self.receptionist.submit_review(self.data)
        lookup = dict(hotel_id=self.local.id, review_id=first.review_id)
        ticket = self.db.get(m.Complaint, first.complaints[0].complaint_id)
        ticket.deleted_at, ticket.deleted_by = ticket.created_at, self.manager.id
        self.db.commit()
        self.assertEqual((await service(self.reception).receipt(lookup)).complaints,
                         first.complaints[1:])
        with self.assertRaises(Conflict):
            await self.receptionist.submit_review(self.data)
        review = self.db.get(m.Review, first.review_id)
        review.deleted_at, review.deleted_by = review.created_at, self.manager.id
        self.db.commit()
        with self.assertRaises(Conflict):
            await self.receptionist.submit_review(self.data)
        with self.assertRaises(NotFound):
            await self.hotel_manager.add_complaint(self.later | lookup)
        with self.assertRaises(NotFound):
            await service(self.reception).receipt(lookup)

    async def test_standalone_confirmation_and_reserved_keys(self):
        add = self.hotel_manager.add_complaint
        result = await add(self.later)
        ticket = self.db.get(m.Complaint, result.complaint_id)
        self.assertFalse(ticket.is_intake)
        self.assertEqual(len(ticket.history), 1)
        self.assertEqual(ticket.notifications, [])
        self.assertEqual(result, await add(self.later))
        self.assertEqual(set(result.model_dump()), {"complaint_id", "status"})
        second = self.member("HOTEL_MANAGER")
        self.db.commit()
        with self.assertRaises(Conflict):
            await writer(second).add_complaint(self.later)
        for item in (issue(), self.later["complaint"] | dict(complaint_type="OPERATIONAL"),
                     issue(manual_request_key=self.ticket.manual_request_key)):
            with self.assertRaises(Conflict):
                await add(self.later | dict(complaint=item))
        refreshed = await service(self.manager).review_complaint_ids(self.review_lookup)
        await add(self.later | dict(complaint=issue(), expected_complaint_ids=refreshed))
        ticket.deleted_at, ticket.deleted_by = ticket.created_at, self.manager.id
        self.db.commit()
        with self.assertRaises(Conflict):
            await add(self.later)
        self.assertEqual(len(self.rows(m.ComplaintHistory)), 2)

    async def test_v1_after_edits_and_no_version_fallback(self):
        review = self.new_review(self.manager)
        item = issue()
        payload = (f'[1,"{self.local.id}","{review.id}","{self.manager.id}",'
                   'true,"Sheets","Stained",null,null,null,null]')
        self.save(m.Complaint(hotel_id=self.local.id, review_id=review.id,
                              created_by=self.manager.id, is_intake=True,
                              manual_request_key=item["manual_request_key"], manual_request_version=1,
                              manual_request_hash=hashlib.sha256(payload.encode()).digest(),
                              title="Renamed", description="Corrected", complaint_type="OPERATIONAL"))
        self.db.commit()
        data = dict(hotel_id=self.local.id, source_id=review.source_id,
                    idempotency_key=review.idempotency_key, original_text=review.original_text,
                    complaints=[item])
        submit = self.hotel_manager.submit_review
        self.assertEqual((await submit(data)).review_id, review.id)
        for change in (dict(stay_status="CURRENT"), dict(complaints=[item | dict(location="A")]),
                       dict(complaints=[item | dict(complaint_type="OPERATIONAL")])):
            with self.assertRaises(Conflict):
                await submit(data | change)
        self.db.execute(sa.update(m.Complaint).where(m.Complaint.review_id == review.id)
                        .values(manual_request_version=2))
        self.db.commit()
        with self.assertRaises(Conflict):
            await submit(data)

    async def test_standalone_v1_replay_after_transfer_and_reclassification(self):
        category = self.save(m.ComplaintCategory(
            hotel_id=self.local.id, department_id=self.team.id, code="BED", name="Bed"))
        item = issue(department_id=self.team.id, category_id=category.id, severity="HIGH")
        payload = (f'[1,"{self.local.id}","{self.review.id}","{self.manager.id}",'
                   f'false,"Sheets","Stained","{self.team.id}","{category.id}","HIGH",null]')
        digest = hashlib.sha256(payload.encode()).digest()
        ticket = self.save(m.Complaint(
            **item, hotel_id=self.local.id, review_id=self.review.id, created_by=self.manager.id,
            is_intake=False, manual_request_version=1, manual_request_hash=digest))
        event = dict(hotel_id=self.local.id, complaint_id=ticket.id, changed_by=self.manager.id,
                     created_at=ticket.created_at, evidence_version=1)
        self.save(m.ComplaintHistory(**event, event_number=1, event_type="STATUS", new_status="OPEN"))
        route = self.save(m.ComplaintHistory(
            **event, event_number=2, event_type="ASSIGNMENT", reason="Original team"))
        self.save(m.ComplaintAssignmentHistory(
            id=route.id, hotel_id=self.local.id, new_department_id=self.team.id))
        self.db.commit()
        await WorkService(SyntheticIdentity(self.manager.user_id)).classify(dict(
            hotel_id=self.local.id, complaint_id=ticket.id, expected_event_number=2,
            department_id=self.other.id, severity="LOW", complaint_type="OPERATIONAL",
            reason="Repaired by the other team", confirm=True))
        category.is_active = False
        self.db.commit()
        # The old list is stale. Matching the original request must take precedence.
        add = self.hotel_manager.add_complaint
        result = await add(self.later | dict(complaint=item))
        self.assertEqual(result.complaint_id, ticket.id)
        for change in (dict(severity="LOW"), dict(location="Room A"), dict(complaint_type="OPERATIONAL")):
            with self.assertRaises(Conflict):
                await add(self.later | dict(complaint=item | change))
        self.db.refresh(ticket)
        self.assertEqual((ticket.department_id, ticket.category_id, ticket.severity),
                         (self.other.id, None, "LOW"))
        self.assertEqual((ticket.manual_request_version, ticket.manual_request_hash), (1, digest))
        self.assertEqual((len(ticket.history), len(ticket.notifications)), (5, 1))

    async def test_typed_snapshot_and_alert_recipient_scope(self):
        other_manager = self.member("HOTEL_MANAGER")
        other_lead = self.member("DEPARTMENT_MANAGER", self.team)
        disabled = self.member("DEPARTMENT_MANAGER", self.team)
        self.db.get(m.User, disabled.user_id).is_active = False
        self.close_membership(self.member("DEPARTMENT_MANAGER", self.team))
        for kind, minutes in ((None, 60), ("OPERATIONAL", 15), ("IMPROVEMENT", 1440)):
            policy = self.save(m.SLAPolicy(
                hotel_id=self.local.id, severity="CRITICAL", complaint_type=kind,
                response_time_minutes=5, resolution_time_minutes=minutes,
            ))
        category = self.save(m.ComplaintCategory(
            hotel_id=self.local.id, department_id=self.team.id, code="BED", name="Bed"))
        self.db.commit()
        item = self.linen | dict(category_id=category.id, severity="CRITICAL",
                                 complaint_type="IMPROVEMENT")
        data = self.data | dict(complaints=[item])
        receipt = await self.hotel_manager.submit_review(data)
        ticket = self.db.get(m.Complaint, receipt.complaints[0].complaint_id)
        self.assertEqual((ticket.sla_policy_id, ticket.response_due_at, ticket.due_at),
                         (policy.id, ticket.created_at + timedelta(minutes=5),
                          ticket.created_at + timedelta(days=1)))
        opened, route = ticket.history
        expected = {("CRITICAL", member.id, opened.id)
                    for member in (self.manager, other_manager, self.lead, other_lead)}
        expected.update(("ROUTED", member.id, route.id) for member in (self.lead, other_lead))
        self.assertEqual({(n.kind, n.recipient_membership_id, n.history_event_id)
                          for n in ticket.notifications}, expected)
        policy.is_active = False
        category.is_active = False
        self.db.commit()
        self.assertEqual(receipt, await self.hotel_manager.submit_review(data))
        self.db.refresh(ticket)
        self.assertEqual(ticket.sla_policy_id, policy.id)
        self.assertEqual(len(self.rows(m.Notification)), 6)
        with self.assertRaises(Conflict):
            await self.hotel_manager.submit_review(data | dict(
                complaints=[item | dict(complaint_type="OPERATIONAL")]))

    async def test_unrouted_critical_and_empty_recipient_set(self):
        self.close_membership(self.repair_lead)
        self.db.commit()
        with self.assertLogs("app.business", "WARNING") as logs:
            receipt = await self.hotel_manager.submit_review(self.data | dict(complaints=[
                self.ac, issue(severity="CRITICAL", complaint_type="IMPROVEMENT"),
            ]))
        self.assertEqual(len(receipt.complaints), 2)
        self.assertEqual(len(logs.output), 2)
        self.assertNotIn(self.ac["description"], str(logs.output))
        notice, = self.rows(m.Notification)
        self.assertEqual((notice.kind, notice.recipient_membership_id), ("CRITICAL", self.manager.id))
        ticket = self.db.get(m.Complaint, notice.complaint_id)
        self.assertEqual((ticket.department_id, ticket.sla_policy_id, ticket.response_due_at,
                          ticket.due_at), (None,) * 4)
        self.assertEqual(len(ticket.history), 1)

    async def test_writers_reject_stale_sequence_and_deduplicate_delivery(self):
        receipt = await self.receptionist.submit_review(self.data)
        async with sessions.begin() as session:
            actor = await intake.resolve_actor(session, SyntheticIdentity(self.manager.user_id),
                                               self.local.id)
            await session.get(m.Review, receipt.review_id, with_for_update=True)
            ticket = await session.get(m.Complaint, receipt.complaints[0].complaint_id,
                                       with_for_update=True)
            route = await session.scalar(sa.select(m.ComplaintHistory).where(
                m.ComplaintHistory.complaint_id == ticket.id, m.ComplaintHistory.event_number == 2))
            await notify_managers(session, ticket, route)
            with self.assertRaises(Conflict):
                await append_history(session, ticket, m.ComplaintHistory(), actor_id=actor.membership_id,
                                     instant=ticket.created_at, expected_last=1)
        self.assertEqual(len(self.rows(m.Notification)), 2)
        self.assertEqual(len(self.rows(m.ComplaintHistory)), 4)

    async def test_second_history_or_notice_failure_rolls_back_and_is_invisible(self):
        for target, at in (("complaint_history", 3), ("notifications", 2)):
            count = 0

            def fail(connection, cursor, statement, parameters, context, many):
                nonlocal count
                if statement.startswith(f"INSERT INTO {target} "):
                    count += 1
                    if count == at:
                        # Independent committed reader while first issue is fully flushed.
                        self.assert_no_batch()
                        return "SELECT 1 / 0", ()
                return statement, parameters

            engine = business_engine.sync_engine
            sa.event.listen(engine, "before_cursor_execute", fail, retval=True)
            try:
                with self.assertRaises(BusinessError) as error:
                    await self.receptionist.submit_review(self.data)
                self.assertEqual(str(error.exception), "Intake persistence failed")
                self.assertEqual(count, at)
            finally:
                sa.event.remove(engine, "before_cursor_execute", fail)
            self.assert_no_batch()
        self.assertEqual(len((await self.receptionist.submit_review(self.data)).complaints), 2)

    async def test_commit_failure_cannot_release_receipt(self):
        def fail(session):
            session.execute(sa.text("SELECT 1 / 0"))

        sa.event.listen(Session, "before_commit", fail)
        try:
            with self.assertRaises(BusinessError):
                await self.receptionist.submit_review(self.data)
        finally:
            sa.event.remove(Session, "before_commit", fail)
        self.assert_no_batch()

    async def race_reviews(self, left, right):
        # Both transactions have seen a missing key before either inserts.
        barrier = asyncio.Barrier(2)
        original = AsyncSession.flush

        async def synchronize(session, *args, **kwargs):
            if any(isinstance(row, m.Review) for row in session.new):
                await barrier.wait()
            return await original(session, *args, **kwargs)

        submit = self.hotel_manager.submit_review
        with patch.object(AsyncSession, "flush", synchronize), patch.object(
            intake, "resolve_actor", wraps=intake.resolve_actor,
        ) as resolve:
            async with asyncio.timeout(10):
                results = await asyncio.gather(submit(left), submit(right), return_exceptions=True)
            self.assertEqual(resolve.await_count, 3)
            self.assertEqual(len({call.args[0] for call in resolve.await_args_list}), 3)
        return results

    async def test_concurrent_duplicate_order_and_one_set_of_evidence(self):
        left, right = await self.race_reviews(self.data, self.data | dict(complaints=[self.ac, self.linen]))
        self.assertEqual(left, right)
        self.assertEqual(len(left.complaints), 2)
        self.assertEqual(len(self.rows(m.Review)), 2)
        self.assertEqual(len(self.rows(m.ComplaintHistory)), 4)
        self.assertEqual(len(self.rows(m.ComplaintAssignmentHistory)), 2)
        self.assertEqual(len(self.rows(m.Notification)), 2)

    async def test_concurrent_conflicting_payload(self):
        results = await self.race_reviews(self.data, self.data | dict(original_text="Different"))
        self.assertEqual(sum(isinstance(value, Conflict) for value in results), 1)
        self.assertEqual(sum(isinstance(value, intake.IntakeReceipt) for value in results), 1)
        self.assertEqual(len(self.rows(m.Review)), 2)
        self.assertEqual(len(self.rows(m.ComplaintHistory)), 4)

    async def test_concurrent_external_reservation_and_child_collision(self):
        data = self.data | dict(external_review_id="same")
        other = data | dict(idempotency_key=uuid4(), complaints=[issue()])
        results = await self.race_reviews(data, other)
        self.assertEqual(sum(isinstance(value, Conflict) for value in results), 1)
        shared = issue()
        results = await self.race_reviews(
            self.data | dict(idempotency_key=uuid4(), complaints=[shared]),
            self.data | dict(idempotency_key=uuid4(), complaints=[issue(), shared]),
        )
        self.assertEqual(sum(isinstance(value, Conflict) for value in results), 1)
        self.assertEqual(len(self.rows(m.Review)), 3)

    async def test_concurrent_standalone_and_stale_list(self):
        barrier = asyncio.Barrier(2)
        original = intake._add

        async def synchronize(*args):
            await barrier.wait()
            return await original(*args)

        add = self.hotel_manager.add_complaint
        with patch.object(intake, "_add", synchronize):
            async with asyncio.timeout(10):
                left, right = await asyncio.gather(add(self.later), add(self.later))
                self.assertEqual(left, right)
                ids = [self.ticket.id, left.complaint_id]
                results = await asyncio.gather(*(
                    add(self.later | dict(complaint=issue(), expected_complaint_ids=ids))
                    for _ in range(2)
                ), return_exceptions=True)
        self.assertEqual(sum(isinstance(value, Conflict) for value in results), 1)
        self.assertEqual(len(self.rows(m.ComplaintHistory)), 2)

    async def test_distinct_keys_identical_reports_and_hotel_scoped_identity(self):
        first, second = issue(), issue()
        submit = self.hotel_manager.submit_review
        data = self.data | dict(complaints=[first, second])
        result = await submit(data)
        self.assertEqual(len(result.complaints), 2)
        with self.assertRaises(Conflict):
            await submit(data | dict(idempotency_key=uuid4()))
        repeat = await submit(data | dict(complaints=[issue(), issue()], idempotency_key=uuid4()))
        self.assertNotEqual(repeat.review_id, result.review_id)
        foreign = await writer(self.visitor).submit_review(data | dict(hotel_id=self.foreign.id))
        self.assertNotEqual(foreign.review_id, result.review_id)
        self.assertEqual(len(self.rows(m.Review)), 3)

    async def test_external_and_child_reservations_do_not_identify_another_creator(self):
        stranger = self.member("RECEPTIONIST", self.team)
        self.db.commit()
        data = self.data | dict(external_review_id="reserved")
        await self.receptionist.submit_review(data)
        for retry in (data | dict(idempotency_key=uuid4(), complaints=[]),
                      self.data | dict(idempotency_key=uuid4())):
            with self.assertRaises(Conflict):
                await self.receptionist.submit_review(retry)
            with self.assertRaises(NotFound) as denied:
                await writer(stranger).submit_review(retry)
            self.assertFalse(denied.exception.args)
        self.assertEqual(len(self.rows(m.Review)), 2)

    async def test_lost_race_rechecks_disabled_actor_before_replay(self):
        original = intake.resolve_actor
        calls = 0

        async def disable_on_retry(*args):
            nonlocal calls
            calls += 1
            if calls == 3:
                self.close_membership(self.manager)
                self.db.commit()
            return await original(*args)

        with patch.object(intake, "resolve_actor", disable_on_retry):
            results = await self.race_reviews(self.data, self.data)
        self.assertEqual(sum(isinstance(value, AccessDenied) for value in results), 1)
        self.assertEqual(sum(isinstance(value, intake.IntakeReceipt) for value in results), 1)
        self.assertEqual(len(self.rows(m.ComplaintHistory)), 4)

    async def test_bounded_transient_retries_after_flushed_writes(self):
        original = intake._receipt

        async def fail(session, *args):
            await session.execute(sa.text(
                "DO $$ BEGIN RAISE EXCEPTION 'test' USING ERRCODE = '40001'; END $$"
            ))

        with patch.object(intake, "_receipt", side_effect=fail) as receipt:
            with self.assertRaises(BusinessError):
                await self.receptionist.submit_review(self.data)
            self.assertEqual(receipt.await_count, 3)
        self.assert_no_batch()

        async def fail_once(session, *args):
            if receipt.await_count == 1:
                await session.execute(sa.text(
                    "DO $$ BEGIN RAISE EXCEPTION 'test' USING ERRCODE = '40P01'; END $$"
                ))
            return await original(session, *args)

        with patch.object(intake, "_receipt", side_effect=fail_once) as receipt:
            await self.receptionist.submit_review(self.data)
            self.assertEqual(receipt.await_count, 2)
        self.assertEqual(len(self.rows(m.ComplaintHistory)), 4)
