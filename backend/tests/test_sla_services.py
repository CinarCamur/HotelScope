"""SLA delivery and service races on isolated PostgreSQL 17 only."""

import asyncio
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app import models as m
from app.business import deactivation, intake, lifecycle, queues, sla_alerts, sla_evaluator as job, work
from app.business.errors import AccessDenied, BusinessError, Conflict, InvalidInput, NotFound
from app.business.sla_policies import PolicyService
from tests.test_business_access import BusinessFixture, SyntheticIdentity

MIN = timedelta(minutes=1)
TICK = timedelta(microseconds=1)


class Clock:
    def __getattr__(self, key):
        return getattr(sa.func, key)

    def clock_timestamp(self):
        return sa.literal(self.instant)

    statement_timestamp = clock_timestamp


def service(cls, member):
    return cls(SyntheticIdentity(member.user_id))


class SlaFixture(BusinessFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.clock = Clock()
        self.base = self.now
        self.at(0)
        for module in (intake, lifecycle, work, queues, deactivation, job):
            self.enterContext(patch.object(module, "func", self.clock))
        self.site = dict(hotel_id=self.local.id)
        self.policy = service(PolicyService, self.manager)
        self.terms = self.site | dict(severity="LOW", complaint_type="OPERATIONAL",
                                      response_time_minutes=10, resolution_time_minutes=100,
                                      expected_policy_id=None)
        self.original = await self.policy.replace(self.terms)
        self.manage = service(lifecycle.LifecycleService, self.manager)
        self.leader = service(lifecycle.LifecycleService, self.lead)
        self.employee = service(lifecycle.LifecycleService, self.staff)
        self.change = service(work.WorkService, self.manager)
        self.admin = service(deactivation.DeactivationService, self.manager)
        self.read = service(queues.QueueService, self.staff)

    def at(self, minute, offset=timedelta()):
        self.clock.instant = self.base + minute * MIN + offset

    async def create(self, severity="LOW", kind="OPERATIONAL", **options):
        item = dict(title="Synthetic", description="Sensitive", manual_request_key=uuid4(),
                    severity=severity, complaint_type=kind, department_id=self.team.id) | options
        receipt = await service(intake.IntakeService, self.manager).submit_review(
            self.site | dict(original_text="Synthetic", idempotency_key=uuid4(),
                             source_id=self.source, complaints=[item]))
        self.key = receipt.complaints[0].complaint_id
        self.review_id = receipt.review_id
        self.lookup = self.site | dict(complaint_id=self.key)
        self.candidate = self.local.id, receipt.review_id, self.key
        return self.key

    def current(self):
        self.db.expire_all()
        return self.db.get(m.Complaint, self.key)

    def request(self, **kwargs):
        return self.lookup | dict(expected_event_number=self.current().history[-1].event_number, **kwargs)

    async def detail(self):
        return await self.read.detail(self.lookup)

    def alerts(self, kind="THRESHOLD"):
        return [(n.recipient_membership_id, n.threshold, n.history_event_id)
                for n in self.current().notifications if n.kind == kind]

    async def assign(self, member):
        await self.change.assign(self.request(reason="Rota", assigned_to=member.id if member else None))

    async def critical(self):
        await self.create("CRITICAL", "IMPROVEMENT")
        await self.assign(self.staff)
        self.at(4)
        await self.employee.start(self.request())

    async def deadline(self, minute, revision=False):
        method = self.manage.revise_deadline if revision else self.manage.establish_deadline
        return await method(self.request(reason="Supplier schedule", final_due_at=self.base + minute * MIN))


class SlaServices(SlaFixture):
    async def test_r07_contradictory_current_policy_limits_suppress_warnings(self):
        for field, offset in (("due_at", 100 * MIN), ("due_at", -10 * MIN), ("response_due_at", TICK)):
            self.at(0)
            await self.create()
            row = self.current()
            setattr(row, field, getattr(row, field) + offset)
            self.db.commit()
            self.at(120)
            self.assertIsNone((await self.detail()).sla)
            with self.assertLogs(sla_alerts.logger, level="WARNING"):
                self.assertEqual(await job._candidate(*self.candidate), "unavailable")
            with self.assertRaises(Conflict):
                await self.manage.start(self.request())
            self.assertFalse(self.alerts())

    async def test_r08_future_event_unavailable_in_live_reads_and_job(self):
        await self.create()
        self.at(120)
        await self.manage.start(self.request())
        before = self.alerts()
        self.at(80)
        page = await self.read.queue(self.site)
        self.assertIsNone(next(item for item in page.items if item.complaint_id == self.key).sla)
        self.assertIsNone((await self.detail()).sla)
        self.assertEqual(await job._candidate(*self.candidate), "unavailable")
        with self.assertRaises(Conflict):
            await self.manage.resolve(self.request(solution="Premature"))
        self.assertCountEqual(self.alerts(), before)
        self.at(120)
        self.assertEqual((await self.detail()).sla.first_response, 120 * MIN)

    async def test_r09_scan_then_submission_at_boundary(self):
        await self.critical()
        self.at(1440)
        await job._candidate(*self.candidate)
        self.assertFalse(self.alerts("ACTION_MISSED"))
        self.assertEqual(len(self.alerts("DEADLINE_REQUIRED")), 1)
        await self.employee.submit(self.request(solution="Repair"))
        self.at(1440, TICK)
        await job._candidate(*self.candidate)
        self.assertEqual((await self.detail()).sla.critical.action_outcome, "PROVISIONAL")
        self.assertFalse(self.alerts("ACTION_MISSED"))
        await self.leader.reject(self.request(submission_event_id=(await self.detail()).submission_event_id,
                                              reason="Redo"))
        await job._candidate(*self.candidate)
        self.assertEqual(len(self.alerts("ACTION_MISSED")), 1)

    async def test_r10_scan_then_interim_at_boundary(self):
        await self.critical()
        self.at(1440)
        await job._candidate(*self.candidate)
        await self.manage.record_action(self.request(reason="Safety", interim_measure="Cover",
                                                      action_plan="Repair", final_due_at=self.base + 1500 * MIN))
        self.at(1440, TICK)
        await job._candidate(*self.candidate)
        view = (await self.detail()).sla.critical
        self.assertEqual(view.action_outcome, "CONFIRMED")
        self.assertFalse(view.establishment_late or view.action_missed or view.deadline_missing)
        self.assertFalse(self.alerts("ACTION_MISSED"))
        self.assertEqual(len(self.alerts("DEADLINE_REQUIRED")), 1)

    async def test_r11_late_first_target_suppresses_obsolete_task_only(self):
        for submitted in (True, False):
            self.at(0)
            await self.critical()
            if submitted:
                await self.employee.submit(self.request(solution="Permanent"))
            self.at(1440, TICK)
            await self.deadline(1500)
            await job._candidate(*self.candidate)
            if submitted:
                await self.manage.approve(self.request(submission_event_id=(await self.detail()).submission_event_id))
            outcome = (await self.detail()).sla.critical
            self.assertTrue(outcome.establishment_late)
            self.assertEqual(outcome.established_at - outcome.required_at, TICK)
            self.assertFalse(self.alerts("DEADLINE_REQUIRED"))
            self.assertEqual(len(self.alerts("ACTION_MISSED")), int(not submitted))

    async def test_r15_repeated_critical_cycles_retain_original_action_and_breaches(self):
        await self.critical()
        await self.deadline(100)
        for i, minute in enumerate((20, 150, 1600)):
            self.at(minute)
            if i:
                await self.manage.reopen(self.request(reason="Recurrence"))
                await self.deadline(minute + 50, revision=True)
                await self.employee.start(self.request())
            await self.employee.submit(self.request(solution="Repair"))
            await self.manage.approve(self.request(submission_event_id=(await self.detail()).submission_event_id))
        timing = (await self.detail()).sla
        outcome = timing.critical
        self.assertEqual(len(timing.closure_durations), 3)
        self.assertEqual(outcome.action_at, self.base + 20 * MIN)
        self.assertEqual(outcome.original_due_at, self.base + 100 * MIN)
        self.assertEqual(outcome.final_due_at, self.base + 1650 * MIN)
        self.assertTrue(outcome.final_ever_breached)
        self.assertEqual((outcome.original_outcome, outcome.final_outcome), ("LATE", "ON_TIME"))
        self.assertEqual(len(self.alerts("FINAL_MISSED")), 2)
        self.assertFalse(self.alerts("ACTION_MISSED"))

    async def test_r18_return_to_policy_has_new_assessment_and_delivery(self):
        await self.create()
        self.at(90)
        await job._candidate(*self.candidate)
        expected = [self.current().history[0].id]
        for _ in range(2):
            for severity in ("MEDIUM", "LOW"):
                await self.change.classify(self.request(reason="Correct", severity=severity))
            self.assertEqual(self.current().sla_policy_id, self.original)
            expected.append(self.current().history[-1].id)
            await job._candidate(*self.candidate)
        self.assertEqual(len(set(expected)), 3)
        self.assertCountEqual(self.alerts(), [(self.lead.id, 90, source) for source in expected])

    async def test_invalid_revision_does_not_advance_version(self):
        await self.critical()
        await self.deadline(1500)
        prior = self.request(reason="Revise")
        for value in (1893456000, "1893456000", "2035-01-01T00:00:00.1234567Z"):
            with self.assertRaises(InvalidInput):
                await self.manage.revise_deadline(prior | dict(final_due_at=value))
        self.assertEqual(self.request(reason="Revise"), prior)

    async def test_prospective_policy_change_and_explicit_reassessment(self):
        await self.create()
        self.at(11)
        await self.manage.start(self.request())
        new = self.terms | dict(expected_policy_id=self.original, response_time_minutes=30,
                                resolution_time_minutes=220)
        with self.assertRaises(AccessDenied):
            await service(PolicyService, self.lead).replace(new)
        with self.assertRaises(InvalidInput):
            await self.policy.replace(new | dict(severity="CRITICAL", complaint_type="IMPROVEMENT"))
        replacement = await self.policy.replace(new)
        with self.assertRaises(Conflict):
            await self.policy.replace(new)
        self.at(101)
        self.assertEqual(self.current().sla_policy_id, self.original)
        self.assertFalse(self.db.get(m.SLAPolicy, self.original).is_active)
        await self.change.classify(self.request(reason="Reassess", reassess=True))
        view = (await self.detail()).sla
        self.assertEqual(self.current().sla_policy_id, replacement)
        self.assertEqual(view.response.remaining, -MIN)
        self.assertEqual(view.resolution.remaining, MIN * 119)
        self.assertTrue(view.resolution.ever_breached)
        self.assertFalse(self.alerts())
        self.at(165)
        await job.run_batch()
        self.assertEqual(self.alerts(), [(self.lead.id, 75, self.current().history[-1].id)])

    async def test_missing_policy_and_retroactive_scoring_then_transfer(self):
        await self.create("HIGH")
        self.at(12)
        await self.manage.start(self.request())
        self.assertEqual((await self.detail()).sla.response.outcome, "UNMEASURED")
        self.at(160)
        await self.change.classify(self.request(reason="Correct", severity="LOW"))
        self.assertEqual((await self.detail()).sla.response.remaining, -2 * MIN)
        self.assertEqual({n[1] for n in self.alerts()}, {90, 150})
        other = self.member("DEPARTMENT_MANAGER", self.other)
        self.db.commit()
        await self.change.route(self.request(reason="Transfer", department_id=self.other.id))
        with self.assertRaises(NotFound):
            await self.detail()
        detail = await service(queues.QueueService, other).detail(self.lookup)
        self.assertEqual(detail.sla.staff, 160 * MIN)
        self.assertIn((other.id, 90), [(r, p) for r, p, _ in self.alerts()])
        self.assertNotIn("Sensitive", detail.model_dump_json())
        with self.assertRaises(AccessDenied):
            await service(queues.QueueService, self.reception).detail(self.lookup)
        with self.assertRaises(AccessDenied):
            await service(queues.QueueService, self.visitor).detail(self.lookup)

    async def test_unavailable_history_and_measured_legacy_snapshot(self):
        self.assertIsNone((await self.read.detail(self.ticket_lookup)).sla)
        legacy = self.save(m.SLAPolicy(hotel_id=self.local.id, severity="LOW",
                                       response_time_minutes=10, resolution_time_minutes=100))
        row = self.ticket
        row.severity, row.sla_policy_id = "LOW", legacy.id
        row.response_due_at, row.due_at = row.created_at + 10 * MIN, row.created_at + 100 * MIN
        self.save(m.ComplaintHistory(hotel_id=self.local.id, complaint_id=row.id, event_number=1,
                                     event_type="STATUS", new_status="OPEN", evidence_version=1,
                                     created_at=row.created_at, changed_by=self.reception.id))
        self.db.commit()
        self.clock.instant = row.created_at + 80 * MIN
        view = await self.read.detail(self.ticket_lookup)
        self.assertIsNone(view.complaint_type)
        self.assertEqual(view.sla.resolution.remaining, 20 * MIN)
        self.assertEqual(view.sla.response.outcome, "OVERDUE")
        self.assertEqual((await job.run_batch()).unavailable, 0)

    async def test_owner_catchup_fallback_and_never_backfill(self):
        await self.create()
        source = self.current().history[0].id
        self.at(50)
        await job.run_batch()
        self.assertEqual((await self.detail()).sla.staff_threshold, 50)
        self.assertFalse(self.alerts())
        self.at(75, -TICK)
        await job.run_batch()
        self.assertFalse(self.alerts())
        self.at(75)
        await self.assign(self.staff)
        self.assertEqual(self.alerts(), [(self.staff.id, 75, source)])
        self.at(90)
        await self.assign(self.lead)
        self.assertCountEqual(self.alerts(), [(self.staff.id, 75, source), (self.lead.id, 90, source)])
        self.at(150)
        await self.assign(None)
        await job.run_batch()
        self.assertCountEqual(self.alerts(), [(self.staff.id, 75, source), (self.lead.id, 90, source),
                                              (self.manager.id, 150, source)])
        items = {row.complaint_id: row for row in (await self.read.queue(self.site)).items}
        self.assertEqual(items[self.key].sla.staff_threshold, 150)
        self.assertIsNone(items[self.ticket.id].sla)

    async def test_exact_completion_suppresses_exhaustion_but_retains_other_warnings(self):
        await self.create()
        await self.assign(self.staff)
        await self.employee.start(self.request())
        self.at(100)
        await self.employee.resolve(self.request(solution="Complete"))
        self.assertEqual({level for _, level, _ in self.alerts()}, {75, 90})
        self.at(300)
        await job.run_batch()
        self.assertEqual((await self.detail()).sla.resolution.outcome, "ON_TIME")
        await self.manage.reopen(self.request(reason="New check"))
        self.assertEqual({level for _, level, _ in self.alerts()}, {75, 90, 100})
        self.assertEqual((await self.detail()).sla.closed, MIN * 200)

    async def test_pause_withdraw_and_cancel_preserve_budget(self):
        await self.policy.replace(self.terms | dict(severity="HIGH"))
        await self.create("HIGH")
        await self.assign(self.staff)
        await self.employee.start(self.request())
        self.at(75)
        await self.employee.submit(self.request(solution="Proposal"))
        self.assertEqual([level for _, level, _ in self.alerts()], [75])
        self.at(175)
        await job.run_batch()
        self.assertEqual(len(self.alerts()), 1)
        await self.employee.withdraw(self.request(reason="Change",
                                                  submission_event_id=(await self.detail()).submission_event_id))
        self.at(190)
        await self.manage.cancel(self.request(reason="Check", cancellation_code="OTHER"))
        self.at(290)
        await self.manage.reactivate(self.request(reason="Valid"))
        view = (await self.detail()).sla
        self.assertEqual((view.staff, view.approval, view.cancelled), (90 * MIN, 100 * MIN, 100 * MIN))
        self.assertEqual(view.resolution.effective_due_at, self.base + 300 * MIN)
        self.assertEqual({level for _, level, _ in self.alerts()}, {75, 90})

    async def test_critical_plan_requires_authorized_deadline_and_nonblank_evidence(self):
        await self.critical()
        request = self.request(reason="Mitigate", interim_measure="Temporary cover", action_plan="Replace")
        with self.assertRaises(Conflict):
            await self.employee.record_action(request)
        with self.assertRaises(InvalidInput):
            await self.employee.record_action(request | dict(action_plan=" "))
        with self.assertRaises(InvalidInput):
            await self.manage.record_action(request | dict(interim_measure=""))
        paired = request | dict(final_due_at=self.base + 1600 * MIN)
        with self.assertRaises(AccessDenied):
            await self.leader.record_action(paired)
        before = len(self.current().history)
        await self.manage.record_action(paired)
        deadline, plan = self.current().history[-2:]
        self.assertEqual((deadline.event_type, plan.event_type), ("FINAL_DEADLINE", "ACTION_PLAN"))
        self.assertEqual(len(self.current().history), before + 2)
        self.assertEqual(plan.created_at, deadline.created_at)
        self.assertEqual(plan.action_plan, "Replace")
        self.assertNotIn("Replace", (await self.detail()).model_dump_json())
        self.at(1439)
        await self.employee.submit(self.request(solution="Permanent"))
        with self.assertRaises(Conflict):
            await self.employee.record_action(request | dict(expected_event_number=before + 3))
        self.at(1441)
        await self.leader.reject(self.request(reason="Redo",
                                              submission_event_id=(await self.detail()).submission_event_id))
        self.assertFalse(self.alerts("ACTION_MISSED"))
        self.assertEqual((await self.detail()).sla.critical.action_outcome, "CONFIRMED")

    async def test_critical_pending_loss_of_credit_and_deadline_revision(self):
        await self.critical()
        source = self.current().history[0].id
        self.at(1430)
        await self.employee.submit(self.request(solution="Proposal"))
        submission = (await self.detail()).submission_event_id
        self.at(1440)
        await job.run_batch()
        self.assertEqual(self.alerts("DEADLINE_REQUIRED"), [(self.manager.id, None, source)])
        self.assertFalse(self.alerts("ACTION_MISSED"))
        with self.assertRaises(Conflict):
            await self.manage.approve(self.request(submission_event_id=submission))
        self.at(1450)
        await self.deadline(1500)
        deadline = self.current().history[-1].id
        self.at(1460)
        await self.employee.withdraw(self.request(reason="Change", submission_event_id=submission))
        self.assertEqual(self.alerts("ACTION_MISSED"), [(self.manager.id, None, source)])
        await self.manage.submit(self.request(solution="Final repair"))
        submission = (await self.detail()).submission_event_id
        self.at(1500, TICK)
        with self.assertRaises(AccessDenied):
            await self.leader.revise_deadline(self.request(reason="Delay", final_due_at=self.base + 1700 * MIN))
        await self.deadline(1700, revision=True)
        self.assertEqual(self.alerts("FINAL_MISSED"), [(self.manager.id, None, deadline)])
        self.at(1600)
        await self.leader.approve(self.request(submission_event_id=submission))
        critical = (await self.detail()).sla.critical
        self.assertTrue(critical.establishment_late)
        self.assertTrue(critical.final_ever_breached)
        self.assertEqual((critical.original_outcome, critical.final_outcome), ("LATE", "ON_TIME"))
        self.assertTrue(critical.action_missed)
        self.assertFalse(self.alerts())

    async def test_critical_reentry_keeps_original_alert_identity_after_reactivation(self):
        await self.critical()
        source = self.current().history[0].id
        await self.manage.cancel(self.request(reason="Check", cancellation_code="OTHER"))
        self.at(1500)
        await job.run_batch()
        self.assertFalse(self.alerts("ACTION_MISSED"))
        await self.manage.reactivate(self.request(reason="Confirmed"))
        for severity in ("LOW", "CRITICAL"):
            await self.change.classify(self.request(reason="Reassess", severity=severity))
            await job.run_batch()
            self.assertEqual(self.alerts("ACTION_MISSED"), [(self.manager.id, None, source)])
            self.assertEqual(self.alerts("DEADLINE_REQUIRED"), [(self.manager.id, None, source)])
        await self.deadline(1800)
        self.assertFalse((await self.detail()).sla.critical.deadline_missing)
        self.assertTrue((await self.detail()).sla.critical.establishment_late)

    async def test_submission_at_boundary_and_late_approval_without_intervening_scan(self):
        await self.critical()
        self.at(1440)
        await self.employee.submit(self.request(solution="Ready"))
        view = await self.detail()
        self.assertEqual(view.sla.critical.action_outcome, "PROVISIONAL")
        self.assertFalse(self.alerts("ACTION_MISSED"))
        self.assertEqual(len(self.alerts("DEADLINE_REQUIRED")), 1)
        await self.deadline(1500)
        self.at(1500, TICK)
        await self.manage.approve(self.request(submission_event_id=view.submission_event_id))
        critical = (await self.detail()).sla.critical
        self.assertEqual(critical.action_outcome, "CONFIRMED")
        self.assertEqual(critical.final_outcome, "LATE")
        self.assertEqual(len(self.alerts("FINAL_MISSED")), 1)
        self.assertFalse(self.alerts("ACTION_MISSED"))

    async def test_failed_plan_rolls_back_paired_deadline(self):
        await self.critical()
        request = self.request(reason="Immediate", interim_measure="Barrier", action_plan="Repair",
                               final_due_at=self.base + 1600 * MIN)
        original = lifecycle.append_history

        async def fail(session, ticket, event, **kwargs):
            await original(session, ticket, event, **kwargs)
            if event.event_type == "ACTION_PLAN":
                await session.execute(sa.text("SELECT 1 / 0"))

        with patch.object(lifecycle, "append_history", fail), self.assertRaises(BusinessError):
            await self.manage.record_action(request)
        self.assertIsNone((await self.detail()).final_due_at)
        self.assertEqual(len(self.current().history), request["expected_event_number"])
        await self.manage.record_action(request)

    async def test_no_managers_and_unrouted_fallback(self):
        await self.create(department_id=None)
        self.at(95)
        await job.run_batch()
        self.assertEqual([level for _, level, _ in self.alerts()], [90])
        self.close_membership(self.manager)
        self.db.commit()
        self.at(150)
        with self.assertLogs("app.business.sla_alerts", level="WARNING"):
            await job.run_batch()
        self.assertEqual(len(self.alerts()), 1)

    async def test_full_queue_and_manager_deactivation_batch_long_ledgers(self):
        other = self.member("HOTEL_MANAGER")
        ids = [uuid4() for _ in range(100)]
        self.db.execute(sa.insert(m.Complaint), [dict(
            **self.site, id=key, review_id=self.review.id, title="Synthetic", description="Test",
            created_by=self.manager.id, manual_request_version=2, manual_request_key=uuid4(),
            manual_request_hash=bytes(32), is_intake=False, severity="LOW", complaint_type="OPERATIONAL",
            created_at=self.base, updated_at=self.base, sla_policy_id=self.original,
            response_due_at=self.base + 10 * MIN,
            due_at=self.base + 100 * MIN,
        ) for key in ids])
        events = []
        for key in ids:
            for number in range(1, 42):
                cancelled = number % 2 == 0
                events.append(dict(
                    **self.site, complaint_id=key, event_number=number, event_type="STATUS",
                    previous_status=None if number == 1 else ("OPEN" if cancelled else "CANCELLED"),
                    new_status="CANCELLED" if cancelled else "OPEN", reason="Verify",
                    cancellation_code="OTHER" if cancelled else None, changed_by=self.manager.id,
                    created_at=self.base + number * TICK - TICK,
                ))
        self.db.execute(sa.insert(m.ComplaintHistory).execution_options(render_nulls=True), events)
        self.db.commit()
        self.at(1)
        counts = []

        def count_reads(conn, cursor, statement, *args):
            counts.append(("FROM complaint_history" in statement, "FROM sla_policies" in statement))

        engine = job.business_engine.sync_engine
        sa.event.listen(engine, "before_cursor_execute", count_reads)
        try:
            page = await service(queues.QueueService, self.manager).queue(self.site | dict(limit=100))
            self.assertEqual({item.complaint_id for item in page.items}, set(ids))
            self.assertTrue(all(item.sla.cancelled == 20 * TICK for item in page.items))
            self.assertEqual(sum(policy for _, policy in counts), 1)
            counts.clear()
            await self.admin.deactivate_membership(self.site | dict(membership_id=other.id, reason="Leave"))
            self.assertEqual(sum(history for history, _ in counts), 1)
            self.assertEqual(sum(policy for _, policy in counts), 1)
            self.assertLess(len(counts), 20)
        finally:
            sa.event.remove(engine, "before_cursor_execute", count_reads)

    async def test_repeatedly_skipped_candidate_recovers_on_next_sweep(self):
        await self.create()
        self.at(90)
        self.db.scalar(sa.select(m.Complaint).where(m.Complaint.id == self.key).with_for_update())
        for _ in range(3):
            batch = await job.run_batch()
            self.assertEqual((batch.skipped, batch.failed), (1, 0))
            self.assertFalse(self.alerts())
        self.db.commit()
        self.assertEqual(await job.sweep(), 0)
        self.assertEqual(len(self.alerts()), 1)

    async def test_candidate_statement_timeout_rolls_back_and_page_continues(self):
        first, second = sorted([await self.create(), await self.create()])
        self.at(90)
        original = job.evaluate_locked

        async def timeout(session, ticket, *args, **kwargs):
            result = await original(session, ticket, *args, **kwargs)
            if ticket.id == first:
                await session.execute(sa.text("SET LOCAL statement_timeout = '50ms'"))
                await session.execute(sa.text("SELECT pg_sleep(2)"))
            return result

        with patch.object(job, "evaluate_locked", timeout), self.assertLogs(job.logger, level="ERROR"):
            batch = await job.run_batch()
        self.assertEqual((batch.failed, batch.evaluated), (1, 1))
        self.key = first
        self.assertFalse(self.alerts())
        self.key = second
        self.assertEqual(len(self.alerts()), 1)

    async def test_cancel_sweep_after_insert_rolls_back_and_releases_locks(self):
        await self.create()
        self.at(90)
        entered = asyncio.Event()
        original = job.evaluate_locked

        async def hold(session, ticket, *args, **kwargs):
            result = await original(session, ticket, *args, **kwargs)
            if ticket.id == self.key:
                entered.set()
                await asyncio.Event().wait()
            return result

        async with asyncio.timeout(15), asyncio.TaskGroup() as group:
            with patch.object(job, "evaluate_locked", hold):
                task = group.create_task(job.sweep())
                await entered.wait()
                task.cancel()
        self.assertTrue(task.cancelled())
        self.assertFalse(self.alerts())
        self.assertEqual(await job._candidate(*self.candidate), "evaluated")
        self.assertEqual(len(self.alerts()), 1)

    async def test_loop_recovers_after_page_query_failure(self):
        await self.create()
        self.at(90)
        original = job.run_batch
        calls = []

        async def fail_first(**kwargs):
            calls.append(kwargs["after"])
            if len(calls) == 1:
                raise RuntimeError("Synthetic page failure")
            return await original(**kwargs)

        async def pause(_):
            if len(calls) >= 2:
                raise asyncio.CancelledError

        with (patch.object(job, "run_batch", fail_first), patch.object(job, "asyncio", wraps=asyncio, sleep=pause),
              self.assertLogs(job.logger, level="ERROR"), self.assertRaises(asyncio.CancelledError)):
            await job._main(True, 100)
        self.assertEqual(calls, [None, None])
        self.assertEqual(len(self.alerts()), 1)

    async def test_emergency_last_hotel_manager_has_no_fallback_authority(self):
        await self.critical()
        await self.admin.deactivate_membership(self.site | dict(
            membership_id=self.manager.id, emergency=True, reason="Revoke"))
        self.at(1441)
        with self.assertLogs("app.business.events", level="WARNING"):
            self.assertEqual(await job._candidate(*self.candidate), "evaluated")
        self.assertTrue((await self.detail()).sla.critical.deadline_missing)
        self.assertFalse(self.alerts("DEADLINE_REQUIRED"))
        with self.assertRaises(AccessDenied):
            await self.deadline(1800)
        with self.assertRaises(AccessDenied):
            await self.leader.establish_deadline(self.request(reason="Attempt", final_due_at=self.base + 1800 * MIN))

    async def test_concurrent_evaluators_skip_held_lock(self):
        await self.create()
        self.at(160)
        entered, release = asyncio.Event(), asyncio.Event()
        original = job.evaluate_locked

        async def hold(*args, **kwargs):
            result = await original(*args, **kwargs)
            entered.set()
            await release.wait()
            return result

        async with asyncio.timeout(15), asyncio.TaskGroup() as group:
            with patch.object(job, "evaluate_locked", hold):
                winner = group.create_task(job._candidate(*self.candidate))
                await entered.wait()
                self.assertEqual(await job._candidate(*self.candidate), "skipped")
                self.assertFalse(self.alerts())
                release.set()
        self.assertEqual(winner.result(), "evaluated")
        await job.run_batch()
        self.assertEqual(sorted(n[1] for n in self.alerts()), [90, 150])

    async def test_busy_lifecycle_then_closed_state_is_rechecked(self):
        await self.create()
        await self.manage.start(self.request())
        self.at(40)
        original = lifecycle.evaluate_locked

        async def while_resolving(session, ticket, instant, **kwargs):
            if ticket.status == "RESOLVED":
                self.assertEqual(await job._candidate(*self.candidate), "skipped")
            return await original(session, ticket, instant, **kwargs)

        async with asyncio.timeout(15):
            with patch.object(lifecycle, "evaluate_locked", while_resolving):
                await self.manage.resolve(self.request(solution="Fixed"))
        self.at(150)
        self.assertEqual(await job._candidate(*self.candidate), "skipped")
        self.assertFalse(self.alerts())

    async def test_eligibility_change_during_scan_and_hotel_isolation(self):
        await self.create()
        self.at(90)
        self.db.scalar(sa.select(m.Hotel.id).where(m.Hotel.id == self.local.id).with_for_update())
        async with asyncio.timeout(15):
            self.assertEqual(await job._candidate(*self.candidate), "skipped")
        self.close_membership(self.lead)
        self.db.commit()
        self.assertEqual(await job._candidate(self.foreign.id, self.review_id, self.key), "skipped")
        await job.run_batch()
        self.assertEqual([(r, p) for r, p, _ in self.alerts()], [(self.manager.id, 90)])
        self.local.is_active = False
        self.db.commit()
        self.at(150)
        self.assertEqual(await job._candidate(*self.candidate), "skipped")
        self.assertEqual(len(self.alerts()), 1)

    async def test_batch_cursor_failure_isolation_and_recovery(self):
        first = await self.create()
        await self.create()
        self.at(90)
        original = job.evaluate_locked

        async def fail_one(session, ticket, *args, **kwargs):
            result = await original(session, ticket, *args, **kwargs)
            if ticket.id == first:
                await session.execute(sa.text("SELECT 1 / 0"))
            return result

        after = None
        failed = unavailable = evaluated = 0
        with patch.object(job, "evaluate_locked", fail_one), self.assertLogs(job.logger, level="ERROR"):
            while True:
                batch = await job.run_batch(limit=1, after=after)
                failed += batch.failed
                unavailable += batch.unavailable
                evaluated += batch.evaluated
                after = batch.after
                if not after:
                    break
        self.assertEqual((failed, unavailable, evaluated), (1, 1, 1))
        self.assertEqual(len(self.alerts()), 1)
        self.key = first
        self.assertFalse(self.alerts())
        self.assertEqual(await job.sweep(limit=1), 0)
        self.assertEqual(len(self.alerts()), 1)
        for size in (0, 501, True):
            with self.assertRaises(ValueError):
                await job.run_batch(limit=size)

    async def test_evaluator_retries_fresh_transactions_after_serialization_failure(self):
        await self.create()
        self.at(160)
        attempts = []

        def fail_once(session):
            attempts.append(session)
            if len(attempts) == 1:
                session.execute(sa.text("DO $$ BEGIN RAISE EXCEPTION 'retry' USING ERRCODE = '40001'; END $$"))

        sa.event.listen(Session, "before_commit", fail_once)
        try:
            self.assertEqual(await job._candidate(*self.candidate), "evaluated")
        finally:
            sa.event.remove(Session, "before_commit", fail_once)
        self.assertEqual(len(set(attempts)), 2)
        self.assertEqual(sorted(n[1] for n in self.alerts()), [90, 150])

    async def test_threshold_failure_rolls_back_assignment_and_earlier_notification(self):
        await self.create()
        self.at(80)
        request = self.request(reason="Take", assigned_to=self.staff.id)
        original = sla_alerts._thresholds

        async def fail(session, *args):
            await original(session, *args)
            await session.execute(sa.text("SELECT 1 / 0"))

        with patch.object(sla_alerts, "_thresholds", fail), self.assertRaises(BusinessError):
            await self.change.assign(request)
        self.assertIsNone(self.current().assigned_to)
        self.assertFalse(self.alerts("ASSIGNED"))
        self.assertFalse(self.alerts())
        await self.change.assign(request)
        self.assertEqual(len(self.alerts()), 1)

    async def test_authorized_interim_with_existing_target_and_invalid_revisions(self):
        await self.critical()
        with self.assertRaises(Conflict):
            await self.deadline(1600, revision=True)
        await self.deadline(1600)
        with self.assertRaises(Conflict):
            await self.deadline(1600, revision=True)
        with self.assertRaises(InvalidInput):
            await self.deadline(2, revision=True)
        plan = dict(reason="Cover", interim_measure="Cover", action_plan="Replace")
        other = self.member("STAFF", self.team)
        self.db.commit()
        with self.assertRaises(AccessDenied):
            await service(lifecycle.LifecycleService, other).record_action(self.request(**plan))
        await self.employee.record_action(self.request(**plan))
        self.at(1500)
        await job.run_batch()
        self.assertFalse(self.alerts("ACTION_MISSED"))
        self.assertFalse(self.alerts("DEADLINE_REQUIRED"))
        self.assertEqual((await self.detail()).sla.critical.action_outcome, "CONFIRMED")
