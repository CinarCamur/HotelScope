"""Lifecycle services on committed disposable fixtures with independent transactions."""

import asyncio
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app import models as m
from app.business import lifecycle, work
from app.business.deactivation import DeactivationService
from app.business.errors import AccessDenied, BusinessError, Conflict, InvalidInput, NotFound
from app.business.intake import IntakeService
from app.business.lifecycle import LifecycleService
from app.business.queues import QueueService
from app.business.sessions import business_engine
from app.business.work import WorkService
from app.business.work_schemas import ChangeReceipt
from tests.test_business_access import BusinessFixture, SyntheticIdentity


def service(member, cls=LifecycleService):
    return cls(SyntheticIdentity(member.user_id))


class LifecycleFixture(BusinessFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.other_lead = self.member("DEPARTMENT_MANAGER", self.other)
        self.category = self.save(m.ComplaintCategory(
            hotel_id=self.local.id, department_id=self.team.id, code="BED", name="Linen"))
        self.save(m.SLAPolicy(hotel_id=self.local.id, severity="LOW", complaint_type="OPERATIONAL",
                              response_time_minutes=60, resolution_time_minutes=1440))
        self.db.commit()
        self.site = dict(hotel_id=self.local.id)
        self.key = await self.create()
        self.lookup = self.site | dict(complaint_id=self.key)
        self.admin = service(self.manager, DeactivationService)
        self.manage = service(self.manager)
        self.supervise = service(self.lead)
        self.employee = service(self.staff)
        self.work = service(self.manager, WorkService)
        self.disable = self.site | dict(membership_id=self.staff.id, reason="Departure")

    async def create(self, creator=None, **fields):
        item = dict(manual_request_key=uuid4(), title="Linen", description="Synthetic",
                    department_id=self.team.id) | fields
        receipt = await service(creator or self.reception, IntakeService).submit_review(
            self.site | dict(idempotency_key=uuid4(), original_text="Synthetic", source_id=self.source,
                             complaints=[item])
        )
        return receipt.complaints[0].complaint_id

    def current(self, key=None):
        self.db.expire_all()
        return self.db.get(m.Complaint, key or self.key)

    def request(self, key=None, **fields):
        ticket = self.current(key)
        return self.site | dict(complaint_id=ticket.id,
                                expected_event_number=ticket.history[-1].event_number, **fields)

    def decision(self, **fields):
        return self.request(submission_event_id=self.current().history[-1].id, **fields)

    def notices(self, kind):
        return {(n.recipient_membership_id, n.history_event_id)
                for n in self.current().notifications if n.kind == kind}

    async def classify(self, severity="HIGH", kind="OPERATIONAL", **fields):
        await self.work.classify(self.request(reason="Verified", severity=severity,
                                              complaint_type=kind, confirm=True, **fields))

    async def running(self, severity="HIGH", kind="OPERATIONAL"):
        await service(self.staff, WorkService).claim(self.request(reason="Taking ownership"))
        await self.employee.start(self.request())
        await self.classify(severity, kind)

    async def pending(self):
        await self.running()
        await self.employee.submit(self.request(solution="Repair"))
        return self.decision()

    async def wait_for_blocked(self, blocker):
        # pg_stat_activity can cache the connection list across polling statements.
        while not self.db.scalar(sa.text(
            "SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted "
            "AND :pid = ANY(pg_blocking_pids(pid)))"
        ), dict(pid=blocker)):
            await asyncio.sleep(0.01)


class LifecycleTests(LifecycleFixture):
    async def test_unclassified_start_staff_ownership_confirmation_and_direct_cycles(self):
        with self.assertRaises(AccessDenied):
            await self.employee.start(self.request())
        await self.supervise.start(self.request())
        first = self.current().first_response_at
        self.assertEqual(first, self.current().history[-1].created_at)
        with self.assertRaises(Conflict):
            await self.manage.start(self.request())
        with self.assertRaises(Conflict):
            await self.supervise.resolve(self.request(solution="Too early"))
        await self.work.classify(self.request(reason="Initial", severity="LOW",
                                              complaint_type="OPERATIONAL"))
        with self.assertRaises(Conflict):
            await self.manage.resolve(self.request(solution="Unconfirmed"))
        await self.work.classify(self.request(reason="Verified", confirm=True))
        with self.assertRaises(AccessDenied):
            await self.employee.resolve(self.request(solution="Unowned"))
        await self.work.assign(self.request(reason="Handover", assigned_to=self.staff.id))
        with self.assertRaises(Conflict):
            await self.employee.submit(self.request(solution="Unnecessary"))
        await self.employee.resolve(self.request(solution="Replaced"))
        ticket = self.current()
        resolved = ticket.history[-1]
        self.assertEqual((ticket.resolution_note, ticket.resolved_at), ("Replaced", resolved.created_at))
        self.assertEqual(resolved.resolution_note, "Replaced")
        terms = ticket.sla_policy_id, ticket.response_due_at, ticket.due_at
        self.assertIsNotNone(terms[0])
        await self.supervise.reopen(self.request(reason="Still dirty"))
        ticket = self.current()
        self.assertEqual((ticket.status, ticket.resolution_note, ticket.resolved_at),
                         ("REOPENED", None, None))
        self.assertEqual(self.notices("REOPENED"), {(self.staff.id, ticket.history[-1].id)})
        await self.employee.start(self.request())
        await self.manage.cancel(self.request(reason="Incorrect report", cancellation_code="INVALID"))
        await self.manage.reactivate(self.request(reason="Verified report"))
        ticket = self.current()
        self.assertEqual((ticket.assigned_at, ticket.assigned_to, ticket.assigned_by), (None, None, None))
        self.assertEqual(ticket.history[-2].assignment.previous_assignee_id, self.staff.id)
        self.assertEqual(self.notices("REACTIVATED"), {(self.lead.id, ticket.history[-1].id)})
        self.assertEqual((ticket.sla_policy_id, ticket.response_due_at, ticket.due_at), terms)
        await self.manage.start(self.request())
        await self.supervise.resolve(self.request(solution="Second change"))
        self.assertEqual(self.current().first_response_at, first)
        self.assertEqual([e.resolution_note for e in self.current().history if e.resolution_note],
                         ["Replaced", "Second change"])

    async def test_manager_intake_medium_needs_no_category_or_extra_confirmation(self):
        key = await self.create(self.manager, severity="MEDIUM", complaint_type="OPERATIONAL")
        await self.manage.start(self.request(key))
        await self.supervise.resolve(self.request(key, solution="Done"))
        self.assertEqual(self.current(key).status, "RESOLVED")

    async def test_pending_freeze_scope_and_immutable_decisions(self):
        await self.running()
        with self.assertRaises(Conflict):
            await self.employee.resolve(self.request(solution="Shortcut"))
        await self.employee.submit(self.request(solution="First"))
        original = self.decision()
        proposal = original["submission_event_id"]
        ticket = self.current()
        self.assertIsNone(ticket.resolution_note)
        self.assertIsNone(ticket.resolved_at)
        self.assertEqual(self.notices("SUBMITTED"), {(self.manager.id, proposal), (self.lead.id, proposal)})
        for op, fields in (
            (self.manage.cancel, dict(reason="Bypass", cancellation_code="OTHER")),
            (self.employee.submit, dict(solution="Replacement")),
            (self.work.route, dict(reason="Move", department_id=self.other.id)),
            (self.work.request_transfer, dict(reason="Move", department_id=self.other.id)),
            (self.work.assign, dict(reason="Clear", assigned_to=None)),
            (self.work.classify, dict(reason="Reduce", severity="LOW")),
            (service(self.lead, WorkService).claim, dict(reason="Take")),
        ):
            with self.subTest(op=op), self.assertRaises(Conflict):
                await op(self.request(**fields))
        with self.assertRaises(AccessDenied):
            await self.manage.withdraw(original | dict(reason="Not mine"))
        with self.assertRaises(AccessDenied):
            await self.employee.approve(original)
        with self.assertRaises(NotFound):
            await service(self.other_lead).approve(original)
        for outsider in (self.visitor, self.reception):
            with self.assertRaises(AccessDenied):
                await service(outsider).approve(original)
        await self.supervise.reject(original | dict(reason="Incomplete"))
        rejection = self.current().history[-1]
        self.assertEqual(self.notices("REJECTED"), {(self.staff.id, rejection.id)})
        await self.employee.submit(self.request(solution="Second"))
        second = self.decision(reason="Revise")
        with self.assertRaises(Conflict):
            await self.manage.approve(original)
        with self.assertRaises(Conflict):
            await self.manage.approve(self.request(submission_event_id=proposal))
        await self.employee.withdraw(second)
        withdrawal = self.current().history[-1]
        self.assertEqual(self.notices("WITHDRAWN"),
                         {(self.manager.id, withdrawal.id), (self.lead.id, withdrawal.id)})
        await self.employee.submit(self.request(solution=" Third "))
        await self.manage.approve(self.decision())
        ticket = self.current()
        self.assertEqual(ticket.resolution_note, " Third ")
        self.assertEqual(ticket.resolved_at, ticket.history[-1].created_at)
        self.assertEqual(self.notices("APPROVED"), {(self.staff.id, ticket.history[-1].id)})
        self.assertEqual([e.event_number for e in ticket.history], list(range(1, len(ticket.history)+1)))
        self.assertEqual([(e.decision, e.submission_event.submitted_solution, e.reason)
                          for e in ticket.history if e.decision],
                         [("REJECT", "First", "Incomplete"), ("WITHDRAW", "Second", "Revise"),
                          ("APPROVE", " Third ", None)])

    async def test_replacement_membership_cannot_review_same_user(self):
        await self.running()
        await self.supervise.submit(self.request(solution="Proposal"))
        proposal = self.decision()
        self.assertEqual(self.notices("SUBMITTED"), {(self.manager.id, proposal["submission_event_id"])})
        # The membership must span the proposal, which was written after fixture setup.
        self.now = self.db.scalar(sa.select(sa.func.clock_timestamp()))
        self.close_membership(self.lead)
        replacement = self.member("HOTEL_MANAGER", user_id=self.lead.user_id)
        self.db.commit()
        for member in (self.lead, replacement):
            with self.assertRaises(AccessDenied):
                await service(member).approve(proposal)
            with self.assertRaises(AccessDenied):
                await service(member).reject(proposal | dict(reason="No"))
        await service(replacement).withdraw(proposal | dict(reason="Revise"))
        self.assertEqual(self.current().history[-1].changed_by, replacement.id)

    async def test_planned_and_emergency_disable_then_repair(self):
        decision = await self.pending()
        with self.assertRaises(Conflict):
            await self.admin.deactivate_membership(self.disable)
        await self.admin.deactivate_membership(self.disable | dict(emergency=True))
        with self.assertRaises(AccessDenied):
            await self.employee.withdraw(decision | dict(reason="Try"))
        detail = await service(self.manager, QueueService).detail(self.lookup)
        self.assertTrue(detail.frozen)
        self.assertEqual(detail.assigned_to, self.staff.id)
        self.assertEqual(detail.submission_event_id, decision["submission_event_id"])
        self.assertEqual(self.notices("FROZEN"), {(self.manager.id, detail.submission_event_id)})
        await self.supervise.reject(decision | dict(reason="New owner needed"))
        ticket = self.current()
        self.assertIsNone(ticket.assigned_to)
        repair, rejection = ticket.history[-2:]
        self.assertEqual(repair.assignment.previous_assignee_id, self.staff.id)
        self.assertEqual(repair.created_at, rejection.created_at)
        self.assertFalse(self.notices("REJECTED"))

    async def test_no_independent_approver_frozen_and_later_reviewer(self):
        await self.running()
        await self.admin.deactivate_membership(self.disable | dict(membership_id=self.lead.id))
        await self.manage.submit(self.request(solution="Proposal"))
        proposal = self.decision()
        self.assertFalse(self.notices("SUBMITTED"))
        self.assertEqual(self.notices("FROZEN"), {(self.manager.id, proposal["submission_event_id"])})
        with self.assertRaises(AccessDenied):
            await self.manage.approve(proposal)
        new = self.member("DEPARTMENT_MANAGER", self.team)
        self.db.commit()
        await service(new).approve(proposal)
        self.assertEqual(self.current().status, "RESOLVED")

    async def test_critical_reclassification_late_deadline_and_reopening(self):
        await self.running("CRITICAL", "IMPROVEMENT")
        await self.classify("LOW")
        with self.assertRaises(Conflict):
            await self.manage.resolve(self.request(solution="Attempted bypass"))
        await self.employee.submit(self.request(solution="Permanent remedy"))
        decision = self.decision()
        # Advance the service's database instant without sleeping or changing stored history.
        late = self.now + timedelta(days=2)
        with patch.object(lifecycle, "func", clock_timestamp=lambda: sa.literal(late)):
            with self.assertRaises(Conflict):
                await self.supervise.approve(decision)
            due = late + timedelta(days=1)
            deadline = self.request(reason="Allow verification", final_due_at=due)
            with self.assertRaises(AccessDenied):
                await self.supervise.establish_deadline(deadline)
            with self.assertRaises(InvalidInput):
                await self.manage.establish_deadline(deadline | dict(final_due_at=late))
            await self.manage.establish_deadline(deadline)
            detail = await service(self.lead, QueueService).detail(self.lookup)
            self.assertEqual(detail.final_due_at, due)
            self.assertEqual(detail.submission_event_id, decision["submission_event_id"])
            with self.assertRaises(Conflict):
                await self.manage.establish_deadline(deadline | dict(expected_event_number=detail.event_number))
            with self.assertRaises(Conflict):
                await self.supervise.approve(decision)
            await self.supervise.approve(decision | dict(expected_event_number=detail.event_number))
            await self.manage.reopen(self.request(reason="Recurrence"))
            await self.manage.cancel(self.request(reason="Invalid", cancellation_code="INVALID"))
            await self.manage.reactivate(self.request(reason="Confirmed again"))
            await self.manage.start(self.request())
            with self.assertRaises(Conflict):
                await self.manage.resolve(self.request(solution="Shortcut"))
            await self.manage.submit(self.request(solution="Verified repair"))
        with patch.object(lifecycle, "func", clock_timestamp=lambda: sa.literal(due + timedelta(days=1))):
            await self.supervise.approve(self.decision())
        ticket = self.current()
        self.assertGreater(ticket.resolved_at, due)
        self.assertEqual([(e.final_due_at, e.created_at, e.changed_by) for e in ticket.history
                          if e.final_due_at], [(due, late, self.manager.id)])

    async def test_cancel_codes_pre_response_cancellation_and_retired_route_repair(self):
        for code in ("OTHER", "INVALID", "AI_MISCLASSIFICATION", "GUEST_WITHDRAWN"):
            await self.supervise.cancel(self.request(reason="Verify", cancellation_code=code))
            with self.assertRaises(AccessDenied):
                await self.supervise.reactivate(self.request(reason="Return"))
            await self.manage.reactivate(self.request(reason="Corrected"))
            self.assertIsNone(self.current().first_response_at)
        await self.running("LOW")
        await self.work.classify(self.request(reason="Detail", category_id=self.category.id, confirm=True))
        await self.manage.cancel(self.request(reason="No fault", cancellation_code="OTHER"))
        self.assertEqual(self.current().assigned_to, self.staff.id)
        self.team.is_active = False
        self.db.commit()
        await self.manage.reactivate(self.request(reason="Return"))
        ticket = self.current()
        self.assertEqual((ticket.department_id, ticket.category_id, ticket.assigned_to), (None, None, None))
        self.assertEqual((ticket.severity, ticket.complaint_type), ("LOW", "OPERATIONAL"))
        assignment, correction, status = ticket.history[-3:]
        self.assertEqual(assignment.assignment.previous_department_id, self.team.id)
        self.assertEqual(correction.previous_values, {"category_id": str(self.category.id)})
        self.assertEqual(correction.new_values, {"category_id": None})
        self.assertEqual(status.new_status, "OPEN")
        self.assertIn((self.manager.id, status.id), self.notices("REACTIVATED"))

    def duplicate(self, key, original):
        return self.request(key, reason="Same issue", cancellation_code="DUPLICATE",
                            duplicate_of_id=original)

    async def test_duplicate_targets_history_scope_and_chains(self):
        original = await self.create(self.manager, department_id=self.other.id, severity="LOW",
                                     complaint_type="OPERATIONAL")
        hidden = await self.create()
        other = await self.create()
        hidden_ticket = self.current(hidden)
        hidden_ticket.deleted_at, hidden_ticket.deleted_by = self.now, self.manager.id
        self.db.commit()
        foreign = await service(self.visitor, IntakeService).submit_review(dict(
            hotel_id=self.foreign.id, source_id=self.source, original_text="Synthetic",
            idempotency_key=uuid4(), complaints=[dict(manual_request_key=uuid4(), title="Other",
                                                      description="Other")]))
        for target in (hidden, foreign.complaints[0].complaint_id):
            with self.assertRaises(NotFound):
                await self.manage.cancel(self.duplicate(self.key, target))
        with self.assertRaises(NotFound):
            await self.supervise.cancel(self.duplicate(self.key, original))
        await self.manage.start(self.request(original))
        await self.manage.resolve(self.request(original, solution="Repaired"))
        await self.manage.cancel(self.duplicate(self.key, original))
        self.assertEqual(self.current().history[-1].duplicate_of_id, original)
        with self.assertRaises(Conflict):
            await self.manage.cancel(self.duplicate(other, self.key))
        await self.manage.reopen(self.request(original, reason="Verify"))
        with self.assertRaises(Conflict):
            await self.manage.cancel(self.duplicate(original, other))
        await self.manage.reactivate(self.request(reason="Separate"))
        await self.manage.cancel(self.request(reason="Not valid", cancellation_code="INVALID"))
        await self.manage.cancel(self.duplicate(original, other))
        self.assertEqual(self.current(original).history[-1].duplicate_of_id, other)

    async def race(self, *operations):
        barrier, connections = asyncio.Barrier(len(operations)), set()
        original = lifecycle._lock

        async def synchronize(session, actor, request):
            connections.add(await session.scalar(sa.select(sa.func.pg_backend_pid())))
            await barrier.wait()
            return await original(session, actor, request)

        with patch.object(lifecycle, "_lock", synchronize):
            async with asyncio.timeout(15):
                results = await asyncio.gather(*operations, return_exceptions=True)
        self.assertEqual(len(connections), len(operations))
        self.assertCountEqual([type(result) for result in results],
                              [ChangeReceipt] + [Conflict] * (len(operations) - 1), results)

    async def test_r12_approval_races_deadline_revision(self):
        await self.running("CRITICAL", "IMPROVEMENT")
        await self.employee.submit(self.request(solution="Repair"))
        proposal = self.decision()["submission_event_id"]
        target = self.now + timedelta(days=2)
        await self.manage.establish_deadline(self.request(reason="Plan", final_due_at=target))
        version = self.request()
        await self.race(
            self.supervise.approve(version | dict(submission_event_id=proposal)),
            self.manage.revise_deadline(version | dict(reason="Parts", final_due_at=target + timedelta(days=1))),
        )
        ticket = self.current()
        self.assertEqual(len(ticket.history), version["expected_event_number"] + 1)
        if ticket.status == "RESOLVED":
            self.assertEqual(ticket.history[-1].submission_event_id, proposal)
            self.assertEqual(len(self.notices("APPROVED")), 1)
        else:
            self.assertEqual(ticket.status, "PENDING_APPROVAL")
            self.assertEqual(ticket.history[-1].final_due_at, target + timedelta(days=1))
            self.assertFalse(self.notices("APPROVED"))
            await self.supervise.approve(self.request(submission_event_id=proposal))

    async def test_r13_three_way_decision(self):
        proposal = await self.pending()
        reasoned = proposal | dict(reason="Revisit")
        await self.race(self.manage.approve(proposal), self.supervise.reject(reasoned),
                        self.employee.withdraw(reasoned))
        ticket = self.current()
        decision, = [e for e in ticket.history if e.decision]
        self.assertEqual(decision.submission_event_id, proposal["submission_event_id"])
        self.assertEqual(ticket.status, decision.new_status)
        self.assertEqual({n.history_event_id for n in ticket.notifications
                          if n.kind in ("APPROVED", "REJECTED", "WITHDRAWN")}, {decision.id})

    async def test_r14_replaced_manager_cannot_review_or_inherit_proposal(self):
        await self.running()
        await self.supervise.submit(self.request(solution="Proposal"))
        proposal = self.decision()
        await self.admin.deactivate_membership(self.disable | dict(membership_id=self.lead.id))
        with self.assertRaises(AccessDenied):
            await self.supervise.approve(proposal)
        self.now = self.db.scalar(sa.select(sa.func.clock_timestamp()))
        replacement = self.member("HOTEL_MANAGER", user_id=self.lead.user_id)
        self.db.commit()
        with self.assertRaises(AccessDenied):
            await service(replacement).approve(proposal)
        with self.assertRaises(AccessDenied):
            await service(replacement).reject(proposal | dict(reason="Attempt"))
        await self.manage.approve(proposal)
        self.assertFalse(self.notices("APPROVED"))
        self.assertIsNotNone((await service(replacement, QueueService).detail(self.lookup)).sla)

    async def test_reciprocal_duplicates_across_reviews(self):
        other = await self.create()
        await self.race(self.manage.cancel(self.duplicate(self.key, other)),
                        self.supervise.cancel(self.duplicate(other, self.key)))
        self.assertCountEqual([self.current().status, self.current(other).status], ["OPEN", "CANCELLED"])

    async def test_concurrent_approve_reject(self):
        decision = await self.pending()
        await self.race(self.manage.approve(decision), self.supervise.reject(decision | dict(reason="No")))
        ticket = self.current()
        self.assertEqual(sum(bool(e.decision) for e in ticket.history), 1)
        self.assertEqual(len(self.notices("APPROVED") | self.notices("REJECTED")), 1)

    async def test_concurrent_approve_withdraw(self):
        decision = await self.pending()
        await self.race(self.manage.approve(decision), self.employee.withdraw(decision | dict(reason="Fix")))
        ticket = self.current()
        self.assertEqual(sum(bool(e.decision) for e in ticket.history), 1)
        self.assertEqual(bool(self.notices("APPROVED")), ticket.status == "RESOLVED")
        self.assertEqual(bool(self.notices("WITHDRAWN")), ticket.status == "IN_PROGRESS")

    async def test_concurrent_direct_resolution_cancellation(self):
        await self.running("LOW")
        prior = len(self.current().history)
        await self.race(self.employee.resolve(self.request(solution="Done")),
                        self.manage.cancel(self.request(cancellation_code="OTHER", reason="Mistake")))
        ticket = self.current()
        self.assertEqual(len(ticket.history), prior + 1)
        self.assertEqual(ticket.status, ticket.history[-1].new_status)
        self.assertEqual(ticket.status == "RESOLVED", ticket.resolution_note == "Done")

    async def test_deactivation_clears_live_owner_but_preserves_closed_attribution(self):
        await self.running("LOW")
        await self.manage.resolve(self.request(solution="Fixed"))
        other = await self.create()
        await self.work.assign(self.request(other, assigned_to=self.staff.id, reason="Investigate"))
        with self.assertRaises(AccessDenied):
            await service(self.lead, DeactivationService).deactivate_membership(self.disable)
        await self.admin.deactivate_membership(self.disable)
        self.assertIsNone(self.current(other).assigned_to)
        self.assertEqual(self.current(other).history[-1].assignment.previous_assignee_id, self.staff.id)
        self.assertEqual(self.current().assigned_to, self.staff.id)
        await self.manage.reopen(self.request(reason="Revisit"))
        self.assertIsNone(self.current().assigned_to)
        self.assertEqual(self.notices("REOPENED"), {(self.lead.id, self.current().history[-1].id)})

    async def test_department_retirement_requires_settled_work_and_no_members(self):
        unit = self.department("SPA")
        self.db.commit()
        key = await self.create(self.manager, department_id=unit.id, severity="HIGH",
                                complaint_type="OPERATIONAL")
        await self.manage.start(self.request(key))
        await self.manage.submit(self.request(key, solution="Fix"))
        retirement = self.site | dict(department_id=unit.id)
        with self.assertRaises(Conflict):
            await self.admin.retire_department(retirement)
        await self.manage.withdraw(self.request(key, reason="Update",
                                                submission_event_id=self.current(key).history[-1].id))
        with self.assertRaises(Conflict):
            await self.admin.retire_department(retirement)
        await self.manage.cancel(self.request(key, reason="Error", cancellation_code="OTHER"))
        await self.admin.retire_department(retirement)
        await self.manage.reactivate(self.request(key, reason="Valid"))
        self.assertIsNone(self.current(key).department_id)
        with self.assertRaises(Conflict):
            await self.admin.retire_department(self.site | dict(department_id=self.other.id))

    async def test_waiting_approver_loses_membership(self):
        request = await self.pending()
        self.db.scalar(sa.select(m.Hotel.id).where(m.Hotel.id == self.local.id).with_for_update())
        task = asyncio.create_task(self.supervise.approve(request))
        try:
            async with asyncio.timeout(15):
                await self.wait_for_blocked(self.db.scalar(sa.select(sa.func.pg_backend_pid())))
            self.close_membership(self.lead)
            self.db.commit()
            with self.assertRaises(AccessDenied):
                await task
        finally:
            self.db.rollback()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.current().status, "PENDING_APPROVAL")

    async def test_reassignment_wins_before_staff_submission(self):
        await self.running()
        request = self.request(solution="Stale owner")
        original = work.notify_owner

        async def losing_submission():
            with self.assertRaises(Conflict):
                await self.employee.submit(request)

        async def hold_assignment(session, ticket, event):
            await original(session, ticket, event)
            group.create_task(losing_submission())
            await self.wait_for_blocked(await session.scalar(sa.select(sa.func.pg_backend_pid())))

        async with asyncio.timeout(15), asyncio.TaskGroup() as group:
            with patch.object(work, "notify_owner", hold_assignment):
                await self.work.assign(self.request(reason="Handover", assigned_to=self.lead.id))
        self.assertEqual(self.current().assigned_to, self.lead.id)
        with self.assertRaises(AccessDenied):
            await self.employee.submit(self.request(solution="No longer owner"))

    async def test_transfer_wins_before_start(self):
        request = self.request()
        original = work.notify_managers

        async def losing_start():
            with self.assertRaises(NotFound):
                await self.supervise.start(request)

        async def hold_transfer(session, ticket, event):
            await original(session, ticket, event)
            group.create_task(losing_start())
            await self.wait_for_blocked(await session.scalar(sa.select(sa.func.pg_backend_pid())))

        async with asyncio.timeout(15), asyncio.TaskGroup() as group:
            with patch.object(work, "notify_managers", hold_transfer):
                await self.work.route(self.request(reason="Move", department_id=self.other.id))
        self.assertEqual(self.current().status, "OPEN")

    async def test_flushed_repairs_decision_and_notification_failure_rollback(self):
        decision = await self.pending()
        await self.admin.deactivate_membership(self.disable | dict(emergency=True))
        original = lifecycle.notify_decision

        async def fail_after_flush(session, *args):
            await original(session, *args)
            await session.execute(sa.text("SELECT 1 / 0"))

        with patch.object(lifecycle, "notify_decision", fail_after_flush), self.assertRaises(BusinessError):
            await self.manage.reject(decision | dict(reason="Rejected"))
        ticket = self.current()
        self.assertEqual(ticket.status, "PENDING_APPROVAL")
        self.assertEqual(ticket.assigned_to, self.staff.id)
        self.assertEqual(len(ticket.history), decision["expected_event_number"])
        await self.manage.approve(decision)
        self.assertEqual(self.current().assigned_to, self.staff.id)
        self.assertFalse(self.notices("APPROVED"))

    async def test_commit_failure_and_bounded_retry(self):
        await self.running()
        request = self.request(solution="Solution")
        for code, failures, expected in (("22012", 1, 1), ("40001", 4, 3), ("40P01", 1, 2)):
            attempts = []

            def before_commit(session):
                attempts.append(session)
                if len(attempts) <= failures:
                    session.execute(sa.text(
                        "DO $$ BEGIN RAISE EXCEPTION 'synthetic' USING ERRCODE = '" + code + "'; END $$"
                    ))

            sa.event.listen(Session, "before_commit", before_commit)
            try:
                if failures >= expected:
                    with self.assertRaises(BusinessError):
                        await self.employee.submit(request)
                else:
                    await self.employee.submit(request)
            finally:
                sa.event.remove(Session, "before_commit", before_commit)
            self.assertEqual(len(set(attempts)), expected)
            committed = failures < expected
            self.assertEqual(len(self.notices("SUBMITTED")), 2 if committed else 0)
            self.assertEqual(len(self.current().history), request["expected_event_number"] + committed)

    async def test_withdrawal_only_notifies_still_eligible_original_approvers(self):
        decision = await self.pending()
        await self.admin.deactivate_membership(self.disable | dict(membership_id=self.lead.id))
        self.member("DEPARTMENT_MANAGER", self.team, user_id=self.lead.user_id)
        self.db.commit()
        await self.employee.withdraw(decision | dict(reason="More work required"))
        self.assertEqual(self.notices("WITHDRAWN"), {(self.manager.id, self.current().history[-1].id)})

    async def test_critical_operational_and_loss_of_last_reviewer(self):
        await self.running("CRITICAL")
        with self.assertRaises(Conflict):
            await self.manage.resolve(self.request(solution="Direct"))
        await self.manage.submit(self.request(solution="Proposal"))
        decision = self.decision()
        with self.assertRaises(AccessDenied):
            await self.manage.reject(decision | dict(reason="Self"))
        await self.admin.deactivate_membership(self.disable | dict(membership_id=self.lead.id))
        self.assertEqual(self.notices("FROZEN"), {(self.manager.id, decision["submission_event_id"])})
        self.assertTrue((await service(self.manager, QueueService).detail(self.lookup)).frozen)

    async def test_history_gap_and_mismatched_response_fail_closed(self):
        ticket = self.current()
        ticket.first_response_at = ticket.created_at
        self.db.commit()
        with self.assertRaises(Conflict):
            await self.manage.start(self.request())
        with self.assertRaises(Conflict):
            await self.manage.start(self.ticket_lookup | dict(expected_event_number=1))

    async def test_all_prohibited_commands_leave_snapshot_and_history_intact(self):
        calls = {
            "start": {}, "resolve": dict(solution="Repair"), "submit": dict(solution="Repair"),
            "approve": dict(submission_event_id=uuid4()),
            "reject": dict(submission_event_id=uuid4(), reason="Reject"),
            "withdraw": dict(submission_event_id=uuid4(), reason="Withdraw"),
            "cancel": dict(cancellation_code="OTHER", reason="Invalid"),
            "reactivate": dict(reason="Return"), "reopen": dict(reason="Revisit"),
        }

        async def check(status, *allowed):
            request = self.request()
            for name in calls.keys() - set(allowed):
                with self.subTest(status=status, name=name), self.assertRaises(Conflict):
                    await getattr(self.manage, name)(request | calls[name])
            self.assertEqual(self.current().status, status)
            self.assertEqual(self.request(), request)

        await check("OPEN", "start", "cancel")
        await self.running()
        await check("IN_PROGRESS", "resolve", "submit", "cancel")
        await self.employee.submit(self.request(solution="Repair"))
        await check("PENDING_APPROVAL", "approve", "reject", "withdraw")
        await self.manage.approve(self.decision())
        await check("RESOLVED", "reopen")
        await self.manage.reopen(self.request(reason="Check"))
        await check("REOPENED", "start", "cancel")
        await self.manage.cancel(self.request(**calls["cancel"]))
        await check("CANCELLED", "reactivate")

    async def test_supervisor_withdraws_after_disabled_owner_and_repairs(self):
        await self.running()
        await self.supervise.submit(self.request(solution="Supervisor proposal"))
        request = self.decision(reason="Needs revision")
        await self.admin.deactivate_membership(self.disable | dict(emergency=True))
        await self.supervise.withdraw(request)
        ticket = self.current()
        self.assertEqual((ticket.status, ticket.assigned_to), ("IN_PROGRESS", None))
        self.assertEqual(ticket.history[-2].assignment.previous_assignee_id, self.staff.id)
        self.assertEqual(ticket.history[-1].decision, "WITHDRAW")
        self.assertEqual(self.notices("WITHDRAWN"), {(self.manager.id, ticket.history[-1].id)})

    async def test_planned_deactivation_waits_for_submission_and_rechecks_pending_owner(self):
        await self.running()
        original = lifecycle.notify_pending

        async def losing_deactivation():
            with self.assertRaises(Conflict):
                await self.admin.deactivate_membership(self.disable)

        async def hold_submission(session, *args):
            await original(session, *args)
            group.create_task(losing_deactivation())
            await self.wait_for_blocked(await session.scalar(sa.select(sa.func.pg_backend_pid())))

        async with asyncio.timeout(15), asyncio.TaskGroup() as group:
            with patch.object(lifecycle, "notify_pending", hold_submission):
                await self.employee.submit(self.request(solution="Repair"))
        self.assertEqual(self.current().status, "PENDING_APPROVAL")
        self.assertTrue(self.staff.is_active)
        await self.employee.withdraw(self.decision(reason="Correction"))
        await self.admin.deactivate_membership(self.disable)
        self.assertIsNone(self.current().assigned_to)
