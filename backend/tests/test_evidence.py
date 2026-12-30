"""Database-valid contradictions inserted only by the disposable fixture writer."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from app import models as m
from app.business import queues
from app.business.classification import evidence
from app.business.errors import AccessDenied, Conflict
from app.business.queues import QueueService
from app.business.sla_evaluator import _candidate
from tests.test_lifecycle import LifecycleFixture, service
from tests.test_sla_services import Clock


class EvidenceTests(LifecycleFixture):
    def append(self, kind, actor, **fields):
        number = len(self.current().history) + 1
        event = self.save(m.ComplaintHistory(
            **self.lookup, event_number=number, event_type=kind, changed_by=actor.id,
            reason="Synthetic inconsistency", **fields,
        ))
        self.db.commit()
        return event

    async def detail(self):
        return await service(self.manager, QueueService).detail(self.lookup)

    async def unavailable(self):
        self.assertIsNone((await self.detail()).sla)
        if self.current().status != "RESOLVED":
            self.assertEqual(await _candidate(self.local.id, self.current().review_id, self.key),
                             "unavailable")

    async def test_m01_wrong_team_reopen_blocks_work_but_allows_emergency(self):
        await self.running("LOW")
        await self.employee.resolve(self.request(solution="Fixed"))
        self.append("STATUS", self.other_lead, previous_status="RESOLVED", new_status="REOPENED")
        ticket = self.current()
        ticket.status, ticket.resolved_at, ticket.resolution_note = "REOPENED", None, None
        self.db.commit()
        await self.unavailable()
        with self.assertRaises(Conflict):
            await self.employee.start(self.request())
        before = [e.id for e in self.current().history]
        await self.admin.deactivate_membership(self.disable | dict(emergency=True))
        with self.assertRaises(AccessDenied):
            await service(self.staff, QueueService).detail(self.lookup)
        self.assertTrue((await self.detail()).cleanup_required)
        self.assertEqual(self.current().assigned_to, self.staff.id)
        self.assertEqual([e.id for e in self.current().history], before)

    async def test_m01_team_manager_cannot_reactivate(self):
        await self.supervise.cancel(self.request(reason="Check", cancellation_code="OTHER"))
        self.append("STATUS", self.lead, previous_status="CANCELLED", new_status="OPEN")
        self.current().status = "OPEN"
        self.db.commit()
        await self.unavailable()
        with self.assertRaises(Conflict):
            await self.manage.start(self.request())

    async def test_m01_closed_membership_cannot_cancel_after_departure(self):
        self.close_membership(self.lead)
        self.append("STATUS", self.lead, previous_status="OPEN", new_status="CANCELLED",
                    cancellation_code="OTHER")
        self.current().status = "CANCELLED"
        self.db.commit()
        self.assertIsNone((await self.detail()).sla)
        with self.assertRaises(Conflict):
            await self.manage.reactivate(self.request(reason="Return"))

    async def test_m01_legacy_cancellation_does_not_exempt_new_events(self):
        self.key, self.lookup = self.ticket.id, self.ticket_lookup
        self.append("STATUS", self.reception, new_status="OPEN", evidence_version=1,
                    created_at=self.ticket.created_at)
        self.append("STATUS", self.staff, previous_status="OPEN", new_status="CANCELLED",
                    evidence_version=1)
        self.current().status = "CANCELLED"
        self.db.commit()
        await self.manage.reactivate(self.request(reason="Return"))
        self.assertIsNotNone((await self.detail()).sla)
        self.append("STATUS", self.staff, previous_status="OPEN", new_status="CANCELLED",
                    cancellation_code="OTHER")
        self.current().status = "CANCELLED"
        self.db.commit()
        self.assertIsNone((await self.detail()).sla)

    async def test_m01_original_managers_survive_replacement(self):
        manager = self.member("HOTEL_MANAGER")
        self.db.commit()
        await self.supervise.cancel(self.request(reason="Check", cancellation_code="OTHER"))
        await service(manager).reactivate(self.request(reason="Valid"))
        await self.running("LOW")
        await self.employee.resolve(self.request(solution="Fixed"))
        await self.supervise.reopen(self.request(reason="Again"))
        for member in (self.lead, manager):
            await self.admin.deactivate_membership(self.disable | dict(membership_id=member.id))
            self.db.refresh(member)
            self.now = member.deactivated_at
            self.member("STAFF", self.other, user_id=member.user_id)
            self.db.commit()
        self.assertIsNotNone((await self.detail()).sla)
        await self.employee.start(self.request())
        await self.work.route(self.request(department_id=self.other.id, reason="Transfer"))
        self.assertIsNotNone((await self.detail()).sla)

    async def test_r01_emergency_defers_only_inconsistent_running_owner(self):
        await self.running()
        other = await self.create()
        await self.work.assign(self.request(other, assigned_to=self.staff.id, reason="Dispatch"))
        ticket = self.current()
        history = [e.id for e in ticket.history]
        ticket.first_response_at = ticket.created_at
        self.db.commit()
        with self.assertRaises(Conflict):
            await self.admin.deactivate_membership(self.disable)
        self.assertEqual(self.current(other).assigned_to, self.staff.id)
        with self.assertLogs("app.business.deactivation", level="WARNING"):
            await self.admin.deactivate_membership(self.disable | dict(emergency=True))
        with self.assertRaises(AccessDenied):
            await service(self.staff, QueueService).detail(self.lookup)
        self.assertIsNone(self.current(other).assigned_to)
        self.assertEqual(self.current().assigned_to, self.staff.id)
        self.assertEqual([e.id for e in self.current().history], history)
        self.assertTrue((await self.detail()).cleanup_required)
        page = await service(self.lead, QueueService).queue(self.site)
        flags = {row.complaint_id: row.cleanup_required for row in page.items}
        self.assertTrue(flags[self.key])
        self.assertFalse(flags[other])
        with self.assertRaises(Conflict):
            await self.work.assign(self.request(assigned_to=None, reason="Unsafe repair"))

    async def test_r02_emergency_reviewer_with_unrelated_pending_gap(self):
        await self.pending()
        ticket = self.current()
        self.save(m.ComplaintHistory(**self.lookup, event_number=len(ticket.history) + 2,
                                     event_type="CLASSIFIED", changed_by=self.manager.id,
                                     reason="Gap"))
        self.db.commit()
        request = self.disable | dict(membership_id=self.lead.id)
        with self.assertRaises(Conflict):
            await self.admin.deactivate_membership(request)
        await self.admin.deactivate_membership(request | dict(emergency=True))
        with self.assertRaises(AccessDenied):
            await service(self.lead, QueueService).queue(self.site)
        detail = await self.detail()
        self.assertTrue(detail.cleanup_required and detail.frozen)
        self.assertIsNone(detail.submission_event_id)
        self.assertEqual(detail.assigned_to, self.staff.id)
        self.assertFalse(self.notices("FROZEN"))

    async def test_r03_staff_confirmation_cannot_authorize_resolution(self):
        await self.work.classify(self.request(reason="Triage", severity="LOW",
                                              complaint_type="OPERATIONAL"))
        await self.work.assign(self.request(assigned_to=self.staff.id, reason="Dispatch"))
        await self.employee.start(self.request())
        self.append("CLASSIFIED", self.staff)
        detail = await self.detail()
        self.assertFalse(detail.confirmed)
        self.assertTrue(detail.needs_confirmation)
        with self.assertRaises(Conflict):
            await self.employee.resolve(self.request(solution="Attempt"))
        self.assertEqual(self.current().status, "IN_PROGRESS")

    async def test_confirmation_by_wrong_department_is_unavailable(self):
        await self.running()
        self.append("CLASSIFIED", self.other_lead)
        await self.unavailable()
        with self.assertRaises(Conflict):
            await self.employee.submit(self.request(solution="Attempt"))

    async def test_unauthorized_historical_classification_change(self):
        before = dict.fromkeys(("severity", "complaint_type", "sla_policy_id", "response_due_at", "due_at"))
        ticket = self.current()
        ticket.severity, ticket.complaint_type = "HIGH", "OPERATIONAL"
        self.db.commit()
        self.append("CORRECTION", self.staff, previous_values=before,
                    new_values=before | dict(severity="HIGH", complaint_type="OPERATIONAL"))
        await self.unavailable()
        with self.assertRaises(Conflict):
            await self.work.classify(self.request(reason="Verify", confirm=True))

    async def test_r04_action_during_freeze_even_with_deadline(self):
        await self.running("CRITICAL", "IMPROVEMENT")
        await self.manage.establish_deadline(self.request(reason="Plan", final_due_at=self.now + timedelta(days=3)))
        await self.employee.submit(self.request(solution="Ready"))
        proposal = self.decision()
        self.append("ACTION_PLAN", self.manager, interim_measure="Cover", action_plan="Replace")
        await self.unavailable()
        with self.assertRaises(Conflict):
            await self.manage.reject(self.request(submission_event_id=proposal["submission_event_id"],
                                                  reason="Review"))
        self.assertEqual(self.current().status, "PENDING_APPROVAL")

    async def test_r05_action_before_deadline_not_repaired_retroactively(self):
        await self.running("CRITICAL", "IMPROVEMENT")
        self.append("ACTION_PLAN", self.staff, interim_measure="Cover", action_plan="Replace")
        self.append("FINAL_DEADLINE", self.manager, final_due_at=self.now + timedelta(days=2))
        await self.unavailable()
        with self.assertRaises(Conflict):
            await self.employee.submit(self.request(solution="Attempt"))

    async def test_action_by_non_owner_is_unavailable(self):
        await self.running("CRITICAL", "IMPROVEMENT")
        other = self.member("STAFF", self.team)
        self.db.commit()
        await self.manage.establish_deadline(self.request(reason="Plan", final_due_at=self.now + timedelta(days=3)))
        self.append("ACTION_PLAN", other, interim_measure="Cover", action_plan="Replace")
        await self.unavailable()

    async def test_historical_approval_beyond_boundary_needs_deadline(self):
        await self.running("CRITICAL", "IMPROVEMENT")
        await self.employee.submit(self.request(solution="Repair"))
        boundary = self.current().created_at + timedelta(days=1)
        self.append("STATUS", self.lead, previous_status="PENDING_APPROVAL", new_status="RESOLVED",
                    decision="APPROVE", submission_event_id=self.decision()["submission_event_id"],
                    resolution_note="Repair", created_at=boundary)
        ticket = self.current()
        ticket.status, ticket.resolved_at, ticket.resolution_note = "RESOLVED", boundary, "Repair"
        self.db.commit()
        clock = Clock()
        clock.instant = boundary + timedelta(minutes=1)
        with patch.object(queues, "func", clock):
            self.assertIsNone((await self.detail()).sla)

    async def test_false_historical_withdrawal_cannot_release_pending_work(self):
        proposal = await self.pending()
        self.append("STATUS", self.lead, previous_status="PENDING_APPROVAL", new_status="IN_PROGRESS",
                    decision="WITHDRAW", submission_event_id=proposal["submission_event_id"])
        self.current().status = "IN_PROGRESS"
        self.db.commit()
        await self.unavailable()
        with self.assertRaises(Conflict):
            await self.employee.submit(self.request(solution="Replacement"))

    async def test_snapshot_consistency_stays_pinned_across_concurrent_reopen(self):
        await self.running("LOW")
        await self.employee.resolve(self.request(solution="Fixed"))
        original = queues.ledgers

        async def reopen_before_read(*args):
            await self.manage.reopen(self.request(reason="Return"))
            return await original(*args)

        with patch.object(queues, "ledgers", reopen_before_read):
            earlier = await self.detail()
        self.assertEqual(earlier.status, "RESOLVED")
        self.assertIsNotNone(earlier.sla)
        self.assertEqual((await self.detail()).status, "REOPENED")

    async def test_r06_reopen_preserves_contradictory_resolution_snapshot(self):
        await self.running("LOW")
        await self.employee.resolve(self.request(solution="Fixed"))
        ticket = self.current()
        resolved = ticket.resolved_at
        for stamp, note in ((resolved + timedelta(microseconds=1), "Fixed"), (resolved, "Changed"),
                            (resolved, None)):
            with self.subTest(note=note):
                ticket.resolved_at, ticket.resolution_note = stamp, note
                self.db.commit()
                await self.unavailable()
                before = self.request(reason="Check")
                with self.assertRaises(Conflict):
                    await self.manage.reopen(before)
                self.assertEqual(self.request(reason="Check"), before)
                self.assertEqual((ticket.status, ticket.resolved_at, ticket.resolution_note),
                                 ("RESOLVED", stamp, note))
                self.assertFalse(self.notices("REOPENED"))

    async def invalid_approval(self, reviewer, solution="Repair"):
        await self.running()
        await self.supervise.submit(self.request(solution="Repair"))
        event = self.append("STATUS", reviewer, previous_status="PENDING_APPROVAL",
                            new_status="RESOLVED", decision="APPROVE", resolution_note=solution,
                            submission_event_id=self.decision()["submission_event_id"])
        stamp = event.created_at
        ticket = self.current()
        ticket.status, ticket.resolved_at, ticket.resolution_note = "RESOLVED", stamp, solution
        self.db.commit()
        self.assertIsNone((await self.detail()).sla)
        with self.assertRaises(Conflict):
            await self.manage.reopen(self.request(reason="Check"))

    async def test_historical_self_approval(self):
        await self.invalid_approval(self.lead)

    async def test_historical_approval_by_another_department(self):
        await self.invalid_approval(self.other_lead)

    async def test_historical_approval_must_copy_proposal(self):
        await self.invalid_approval(self.manager, "Different remedy")

    async def test_r07_previous_budget_and_missing_policy_id(self):
        for missing in (False, True):
            self.key = await self.create(self.manager, severity="LOW", complaint_type="OPERATIONAL")
            self.lookup = self.site | dict(complaint_id=self.key)
            ticket = self.current()
            after = {field: getattr(ticket, field) for field in
                     ("severity", "complaint_type", "sla_policy_id", "response_due_at", "due_at")}
            before = after | (dict(sla_policy_id=uuid4()) if missing else
                              dict(due_at=ticket.due_at + timedelta(microseconds=1)))
            self.append("CORRECTION", self.manager, previous_values=evidence(before),
                        new_values=evidence(after))
            await self.unavailable()
            with self.assertRaises(Conflict):
                await self.manage.start(self.request())
