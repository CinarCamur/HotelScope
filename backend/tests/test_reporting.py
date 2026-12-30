"""V13-17. Committed, synthetic PostgreSQL fixtures only."""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa

from app import models as m
from app.business import reporting
from app.business.errors import AccessDenied, Conflict
from app.business.reporting import ReportService
from app.business.sessions import business_engine
from tests.test_intake import issue, writer
from tests.test_sla_services import MIN, SlaFixture, service


class ReportingTests(SlaFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.enterContext(patch.object(reporting, "func", self.clock))
        self.base = (self.now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        self.at(0)

    async def report(self, member=None, **options):
        return await service(ReportService, member or self.manager).report(self.site | options)

    async def test_m01_staff_cancellation_cannot_shorten_response(self):
        await self.create()
        row = self.current()
        number = row.history[-1].event_number
        self.save(m.ComplaintHistory(
            **self.lookup, event_number=number + 1, event_type="STATUS", previous_status="OPEN",
            new_status="CANCELLED", reason="Check", cancellation_code="OTHER",
            changed_by=self.staff.id, created_at=self.base + 5 * MIN))
        row.status = "CANCELLED"
        self.db.commit()
        self.at(35)
        with self.assertRaises(Conflict):
            await self.manage.reactivate(self.request(reason="Return"))
        self.assertEqual(self.current().status, "CANCELLED")
        self.assertIsNone((await self.detail()).sla)

        # Even a complete historical suffix cannot turn this into a six-minute success.
        transitions = ((35, "CANCELLED", "OPEN"), (36, "OPEN", "IN_PROGRESS"))
        for sequence, (minute, previous, target) in enumerate(transitions, start=number + 2):
            self.at(minute)
            self.save(m.ComplaintHistory(
                **self.lookup, event_number=sequence, event_type="STATUS",
                previous_status=previous, new_status=target, reason="Return",
                changed_by=self.manager.id, created_at=self.clock.instant))
        row.status, row.first_response_at = "IN_PROGRESS", self.clock.instant
        self.db.commit()
        report = await self.report(status="IN_PROGRESS")
        self.assertEqual(report.workload.unavailable_ledgers, 1)
        p = report.selected.performance
        self.assertEqual(p.response_sla.compliance.denominator, 0)
        self.assertEqual(p.response_sla.compliance.excluded, 1)
        self.assertIsNone(p.first_response.seconds)
        with self.assertRaises(Conflict):
            await self.manage.resolve(self.request(solution="Unsafe"))

    async def test_m02_retained_response_overdue_then_breached(self):
        await self.create("CRITICAL", "IMPROVEMENT")
        self.at(1)
        await self.change.classify(self.request(reason="Correction", severity="LOW",
                                                complaint_type="OPERATIONAL"))
        self.at(5)
        self.assertEqual((await self.report(sla_state="overdue")).workload.actionable, 0)
        self.at(7)
        for options in ({}, dict(sla_state="overdue"), dict(sla_state="breached")):
            r = await self.report(**options)
            self.assertEqual(r.workload.critical_response_overdue, 1)
            self.assertEqual(r.workload.response_overdue, 0)
            self.assertEqual(r.selected.critical.response.breach.percent, 100)
            self.assertIsNone(r.selected.performance.response_sla.compliance.percent)
        await self.manage.start(self.request())
        self.assertEqual((await self.report(sla_state="overdue")).workload.actionable, 0)
        r = (await self.report(sla_state="breached")).selected
        self.assertEqual(r.critical.response.breach.percent, 100)
        self.assertEqual(r.performance.response_sla.compliance.percent, 100)

    async def test_m02_retained_action_before_and_after_late_mitigation(self):
        await self.critical()
        await self.change.classify(self.request(reason="Correction", severity="MEDIUM"))
        await self.deadline(1800)
        self.at(1441)
        r = await self.report(sla_state="overdue")
        self.assertEqual(r.workload.missed_actions, 1)
        self.assertEqual(r.workload.staff_overdue, 0)
        self.assertEqual((await self.report(sla_state="measured")).workload.missed_actions, 1)
        await self.manage.record_action(self.request(reason="Safety", interim_measure="Cover",
                                                     action_plan="Repair"))
        self.assertEqual((await self.report(sla_state="overdue")).workload.actionable, 0)
        self.assertEqual((await self.report(sla_state="breached")).selected.critical.action.breach.percent, 100)

    async def test_m02_missing_then_late_deadline(self):
        await self.critical()
        await self.change.classify(self.request(reason="Correction", severity="MEDIUM"))
        await self.employee.submit(self.request(solution="Repair"))
        self.at(1440)
        self.assertEqual((await self.report(sla_state="overdue")).workload.backlog, 0)
        self.at(1441)
        r = await self.report(sla_state="overdue")
        self.assertEqual(r.workload.missing_deadlines, 1)
        self.assertIsNone(r.selected.critical.final.compliance.percent)
        await self.deadline(1800)
        self.assertEqual((await self.report(sla_state="overdue")).workload.backlog, 0)
        self.assertEqual((await self.report(sla_state="breached")).workload.late_establishments, 1)

    async def test_m02_retained_final_after_revision_and_cancellation(self):
        await self.critical()
        await self.change.classify(self.request(reason="Correction", severity="MEDIUM"))
        await self.deadline(30)
        self.at(31)
        self.assertEqual((await self.report(sla_state="overdue")).workload.outstanding_final_breaches, 1)
        await self.deadline(90, revision=True)
        self.assertEqual((await self.report(sla_state="overdue")).workload.actionable, 0)
        self.assertEqual((await self.report(sla_state="breached")).workload.historical_final_breaches, 1)
        await self.manage.cancel(self.request(reason="Check", cancellation_code="OTHER"))
        self.at(1441)
        cancelled = await self.report(period="last_7", sla_state="overdue")
        self.assertEqual(cancelled.workload.by_status["CANCELLED"], 0)
        self.assertEqual(cancelled.selected.intake.complaints, 0)
        await self.manage.reactivate(self.request(reason="Return"))
        self.assertEqual((await self.report(sla_state="overdue")).workload.outstanding_final_breaches, 1)

    async def test_m03_cet_daily_keys_in_both_periods(self):
        self.local.timezone = "CET"
        self.db.commit()
        self.base = datetime(2027, 7, 4, 22, 30, tzinfo=UTC)
        for minute in (-1440, 0):
            self.at(minute)
            await self.create()
        r = await self.report(compare=True, severity="LOW")
        for period, day in ((r.selected, date(2027, 7, 5)), (r.previous, date(2027, 7, 4))):
            self.assertEqual(period.window.first_day, day)
            self.assertEqual(period.window.last_day, day)
            self.assertEqual(period.intake.by_day, {day: 1})
            self.assertEqual(period.reviews.by_day, {day: 1})

    async def test_empty_and_comparison(self):
        r = await self.report(compare=True, status="RESOLVED")
        self.assertEqual(r.selected.reviews.submitted, 0)
        self.assertEqual(r.selected.intake.complaints, 0)
        self.assertIsNone(r.selected.analysis.human_acceptance.percent)
        self.assertIsNone(r.selected.performance.staff_resolution.seconds)
        self.assertIsNone(r.changes.percent_change["reviews"])
        self.assertIsNone(r.changes.percentage_points["response_compliance"])

    async def test_v13_17_one_review_two_owners(self):
        receipt = await writer(self.reception).submit_review(self.site | dict(
            source_id=self.source, original_text="Çarşaf kirli. Klima bozuk.", idempotency_key=uuid4(),
            complaints=[issue(department_id=self.team.id), issue(department_id=self.team.id)]))
        for item, owner in zip(receipt.complaints, (self.lead, self.staff)):
            self.key = item.complaint_id
            self.lookup = self.site | dict(complaint_id=self.key)
            await self.assign(owner)
        r = await self.report(source_id=self.source)
        self.assertEqual(r.observed_at, self.base)
        self.assertEqual(r.selected.reviews.by_source, {"IN_PERSON": 1})
        self.assertEqual(r.selected.reviews.by_day, {self.base.date(): 1})
        self.assertEqual(r.selected.complaints_by_source, {"IN_PERSON": 2})
        self.assertEqual(r.selected.intake.by_day, {self.base.date(): 2})
        self.assertEqual(r.selected.intake.current_type["UNCLASSIFIED"], 2)
        self.assertEqual(r.selected.intake.current_severity["UNCLASSIFIED"], 2)
        self.assertEqual(r.selected.intake.current_department[str(self.team.id)], 2)
        self.assertEqual(r.selected.reviews.analysis_status["PENDING"], 1)
        self.assertEqual(r.workload.actionable, 3)
        self.assertEqual(r.workload.unassigned, 1)
        self.assertEqual(r.workload.department[str(self.team.id)], 3)
        for owner in (self.staff, self.lead):
            self.assertEqual(r.workload.assignment[str(owner.id)], 1)
        self.assertEqual((await self.report(status="OPEN")).selected.reviews.submitted, 1)

    async def test_access_replacement_and_ancestor_visibility(self):
        for member in (self.staff, self.visitor, self.reception):
            with self.assertRaises(AccessDenied):
                await self.report(member)
        for fields in (dict(compare=True), dict(source_id=self.source),
                       dict(department_id=self.other.id), dict(category_id=uuid4())):
            with self.assertRaises(AccessDenied):
                await self.report(self.lead, **fields)
        r = await self.report(self.lead)
        self.assertEqual(r.workload.actionable, 1)
        self.assertEqual(set(r.model_dump()), {"observed_at", "timezone", "selected", "workload", "department_id"})
        for field in ("reviews", "analysis", "source", "assignees", "previous", "Private"):
            self.assertNotIn(field, r.model_dump_json())
        self.close_membership(self.lead)
        self.db.commit()
        with self.assertRaises(AccessDenied):
            await self.report(self.lead)
        self.member("DEPARTMENT_MANAGER", self.other, user_id=self.lead.user_id)
        self.db.commit()
        self.assertEqual((await self.report(self.lead)).workload.actionable, 0)
        self.review.deleted_at, self.review.deleted_by = self.now + MIN, self.manager.id
        self.db.commit()
        self.assertEqual((await self.report()).workload.actionable, 0)

    async def test_cohorts_and_rate_points_at_midnight(self):
        await self.create()
        self.at(11)
        await self.manage.start(self.request())
        self.at(1440)
        await self.manage.resolve(self.request(solution="Fixed"))
        await self.create()
        self.at(1450)
        await self.manage.start(self.request())
        r = await self.report(compare=True)
        self.assertEqual(r.previous.intake.complaints, 1)
        self.assertEqual(r.selected.intake.complaints, 1)
        self.assertEqual(r.previous.performance.first_response.seconds, 660)
        self.assertEqual(r.selected.performance.first_response.seconds, 600)
        self.assertEqual(r.selected.performance.resolutions, 1)
        self.assertEqual(r.selected.performance.staff_sla.breach.percent, 100)
        self.assertEqual(r.selected.performance.approval_wait.excluded, 1)
        self.assertEqual(r.changes.percentage_points["response_compliance"], 100)
        self.assertEqual(r.changes.count_difference["resolutions"], 1)
        self.assertIsNone(r.changes.percent_change["resolutions"])
        self.assertEqual(r.changes.percent_change["complaints"], 0)
        self.assertEqual(r.workload.by_status["IN_PROGRESS"], 1)

    async def test_transfer_and_reassignment_follow_event_order(self):
        other = self.member("DEPARTMENT_MANAGER", self.other)
        self.db.commit()
        await self.create()
        await self.assign(self.staff)
        self.at(10)
        await self.employee.start(self.request())
        await self.change.route(self.request(department_id=self.other.id, reason="Move"))
        await self.assign(other)
        self.at(100)
        await self.manage.resolve(self.request(solution="Repair"))
        r = (await self.report()).selected
        self.assertEqual(r.assignees[str(self.staff.id)].first_response.seconds, 600)
        self.assertEqual(r.assignees[str(other.id)].staff_resolution.seconds, 6000)
        self.assertEqual(r.departments[str(self.team.id)].response_sla.compliance.percent, 100)
        self.assertEqual(r.departments[str(self.other.id)].staff_sla.compliance.percent, 100)
        self.assertEqual(r.departments[str(self.other.id)].transfers, 1)
        old = (await self.report(department_id=self.team.id)).selected
        self.assertEqual(old.performance.first_response.count, 1)
        self.assertEqual(old.performance.resolutions, 0)
        self.assertEqual(old.intake.complaints, 0)
        self.assertEqual((await self.report(self.lead)).selected.performance.first_response.count, 0)
        team = await self.report(other)
        self.assertEqual(team.selected.performance.first_response.count, 0)
        self.assertEqual(team.selected.performance.resolutions, 1)
        self.assertNotIn(str(self.staff.id), team.model_dump_json())
        self.assertNotIn(str(self.team.id), team.model_dump_json())

    async def test_repeated_reopening_and_cancelled_intake(self):
        await self.create()
        for i in range(3):
            self.at(20 * i)
            if i:
                await self.manage.reopen(self.request(reason="Recurring"))
            await self.manage.start(self.request())
            self.at(20 * i + 10)
            await self.manage.resolve(self.request(solution="Fixed"))
        await self.create()
        await self.manage.start(self.request())
        await self.manage.cancel(self.request(reason="Check", cancellation_code="OTHER"))
        r = (await self.report()).selected
        self.assertEqual(r.intake.complaints, 2)
        self.assertEqual(r.intake.current_status["CANCELLED"], 1)
        p = r.performance
        self.assertEqual((p.resolutions, p.reopenings, p.cancellations), (3, 2, 1))
        self.assertEqual(p.reopened_tickets.model_dump(),
                         dict(numerator=1, denominator=1, excluded=0, percent=100))
        self.assertEqual(p.staff_resolution.seconds, 1800)
        self.assertEqual(p.total_closure.seconds, 3000)
        self.assertEqual(p.response_sla.compliance.excluded, 1)
        self.assertEqual(p.response_sla.counts["CANCELLED"], 1)
        await self.manage.reactivate(self.request(reason="Valid"))
        p = (await self.report()).selected.performance
        self.assertEqual((p.reactivations, p.reopenings), (1, 2))
        self.assertEqual(p.response_sla.compliance.denominator, 2)

    async def test_approval_intervals_and_rejected_submissions(self):
        await self.create("HIGH")
        await self.manage.start(self.request())
        self.at(5)
        await self.manage.submit(self.request(solution="First"))
        self.at(12)
        await self.leader.reject(self.request(reason="Redo",
                                              submission_event_id=(await self.detail()).submission_event_id))
        self.at(15)
        await self.manage.submit(self.request(solution="Second"))
        self.at(18)
        r = await self.report()
        self.assertEqual(r.workload.outstanding_approval_seconds, {self.key: 180})
        self.assertEqual(r.workload.backlog - r.workload.actionable, 1)
        self.assertIsNone(r.selected.performance.approval_wait.seconds)
        await self.leader.approve(self.request(submission_event_id=(await self.detail()).submission_event_id))
        p = (await self.report()).selected.performance
        self.assertEqual(p.approval_wait.seconds, 600)
        self.assertEqual(p.staff_resolution.seconds, 480)
        self.assertEqual(p.total_closure.seconds, 1080)
        self.assertEqual(p.staff_sla.counts["UNMEASURED"], 1)
        self.assertIsNone(p.staff_sla.breach.percent)
        self.assertEqual(p.response_sla.compliance.excluded, 1)

    async def test_reassessment_preserves_breach_and_overdue_is_separate(self):
        await self.create()
        self.at(101)
        r = await self.report(sla_state="overdue")
        self.assertEqual((r.workload.response_overdue, r.workload.staff_overdue), (1, 1))
        self.assertIsNone(r.selected.performance.staff_sla.compliance.percent)
        await self.manage.start(self.request())
        await self.policy.replace(self.terms | dict(expected_policy_id=self.original,
                                                     resolution_time_minutes=220))
        await self.change.classify(self.request(reason="Reassess", reassess=True))
        await self.manage.resolve(self.request(solution="Resolved"))
        r = await self.report(sla_state="breached")
        p = r.selected.performance
        self.assertEqual((r.workload.staff_overdue, r.workload.staff_ever_breached), (0, 1))
        self.assertEqual(p.staff_sla.ever_breached, 1)
        self.assertEqual(p.staff_sla.compliance.percent, 100)
        self.assertEqual(p.response_sla.breach.percent, 100)

    async def test_critical_provisional_missing_late_and_revised(self):
        await self.critical()
        self.at(1430)
        await self.employee.submit(self.request(solution="Repair"))
        self.at(1441)
        r = await self.report(period="last_7")
        self.assertEqual(r.workload.provisional_actions, 1)
        self.assertEqual(r.workload.missing_deadlines, 1)
        c = r.selected.critical
        self.assertEqual(c.response.compliance.percent, 100)
        self.assertEqual(c.action.counts["PROVISIONAL"], 1)
        self.assertIsNone(c.action.compliance.percent)
        self.assertEqual(c.final.counts["MISSING"], 1)
        self.assertIsNone(c.final.compliance.percent)
        await self.deadline(1500)
        await self.leader.reject(self.request(reason="Redo",
                                              submission_event_id=(await self.detail()).submission_event_id))
        self.at(1501)
        r = await self.report()
        self.assertEqual(r.workload.missed_actions, 1)
        self.assertEqual(r.workload.outstanding_final_breaches, 1)
        self.assertEqual(r.selected.critical.action.breach.percent, 100)
        self.assertEqual(r.selected.critical.final.breach.percent, 100)
        await self.deadline(1600, revision=True)
        await self.employee.submit(self.request(solution="Permanent"))
        self.at(1600)
        await self.leader.approve(self.request(submission_event_id=(await self.detail()).submission_event_id))
        r = await self.report()
        c = r.selected.critical
        self.assertEqual((c.late_establishments, c.revisions), (1, 1))
        self.assertEqual((r.workload.revised_deadlines, r.workload.late_establishments), (1, 1))
        self.assertEqual((r.workload.outstanding_final_breaches, r.workload.historical_final_breaches), (0, 1))
        self.assertEqual(c.final.compliance.percent, 100)
        self.assertEqual(c.original_final.breach.percent, 100)
        self.assertEqual(c.action.compliance.percent, 0)
        self.assertEqual(c.final.ever_breached, 1)
        self.assertEqual(r.selected.performance.staff_sla.counts["NOT_APPLICABLE"], 1)

    async def test_legacy_unavailable_and_retired_category(self):
        self.assertEqual((await self.report(sla_state="unavailable")).workload.unavailable_ledgers, 1)
        legacy = self.save(m.SLAPolicy(hotel_id=self.local.id, severity="LOW",
                                       response_time_minutes=10, resolution_time_minutes=100))
        row = self.ticket
        row.severity, row.sla_policy_id = "LOW", legacy.id
        row.response_due_at, row.due_at = row.created_at + 10 * MIN, row.created_at + 100 * MIN
        self.save(m.ComplaintHistory(hotel_id=self.local.id, complaint_id=row.id, event_number=1,
                                     event_type="STATUS", new_status="OPEN", evidence_version=1,
                                     created_at=row.created_at, changed_by=self.reception.id))
        category = self.save(m.ComplaintCategory(**self.site, department_id=self.team.id,
                                                 name="Test", code="TEST"))
        self.db.commit()
        await self.create(category_id=category.id)
        category.is_active = False
        self.db.commit()
        r = await self.report(self.lead, category_id=category.id)
        self.assertEqual(r.selected.intake.current_category[str(category.id)], 1)
        self.assertEqual(r.selected.intake.current_severity["LOW"], 1)
        self.assertEqual(r.workload.unavailable_ledgers, 0)
        self.at(1441)
        legacy = await self.report(period="last_7", sla_state="measured")
        self.assertEqual(legacy.selected.intake.current_type["UNCLASSIFIED"], 1)
        self.assertGreaterEqual(legacy.workload.response_overdue, 1)
        with self.assertRaises(AccessDenied):
            await self.report(category_id=category.id, department_id=self.other.id)

    async def test_concurrent_assignment_classification_and_start(self):
        await self.create()
        original = reporting.ledgers

        async def change_after_page(session, *args):
            self.assertEqual(await session.scalar(sa.text("SHOW transaction_read_only")), "on")
            self.assertEqual(await session.scalar(sa.text("SHOW transaction_isolation")), "repeatable read")
            await self.assign(self.staff)
            await self.change.classify(self.request(reason="Reassess", severity="MEDIUM"))
            await self.employee.start(self.request())
            return await original(session, *args)

        with patch.object(reporting, "ledgers", change_after_page):
            first = await self.report(status="OPEN")
        self.assertEqual(first.selected.intake.current_severity["LOW"], 1)
        self.assertEqual(first.workload.assignment[str(self.staff.id)], 0)
        self.assertEqual(first.selected.performance.first_response.count, 0)
        second = await self.report(status="IN_PROGRESS")
        self.assertEqual(second.selected.intake.current_severity["MEDIUM"], 1)
        self.assertEqual(second.workload.assignment[str(self.staff.id)], 1)
        self.assertEqual(second.selected.performance.first_response.count, 1)
        self.assertEqual(second.selected.performance.severity_changes, 1)

    async def test_version_bounded_batches_and_no_delivery(self):
        keys = [uuid4() for _ in range(105)]
        self.db.execute(sa.insert(m.Review), [dict(
            **self.site, created_by=self.manager.id, source_id=self.source, original_text="Synthetic",
            idempotency_key=uuid4(), created_at=self.base, updated_at=self.base,
        ) for _ in keys])
        self.db.execute(sa.insert(m.Complaint), [dict(
            **self.site, id=key, review_id=self.review.id, title="Synthetic", description="Test",
            created_by=self.manager.id, manual_request_version=2, manual_request_key=uuid4(),
            manual_request_hash=bytes(32), is_intake=False, severity="LOW", complaint_type="OPERATIONAL",
            created_at=self.base, updated_at=self.base, sla_policy_id=self.original,
            response_due_at=self.base + 10 * MIN, due_at=self.base + 100 * MIN,
        ) for key in keys])
        self.db.execute(sa.insert(m.ComplaintHistory).execution_options(render_nulls=True), [
            dict(**self.site, complaint_id=key, event_number=n, event_type="STATUS",
                 previous_status=None if n == 1 else ("OPEN" if n % 2 == 0 else "CANCELLED"),
                 new_status="CANCELLED" if n % 2 == 0 else "OPEN", reason="Test",
                 cancellation_code="OTHER" if n % 2 == 0 else None,
                 changed_by=self.manager.id, created_at=self.base + (n - 1) * MIN)
            for key in keys for n in range(1, 22)
        ])
        self.db.commit()
        self.at(120)

        def inventory():
            return [self.db.scalar(sa.select(sa.func.count()).select_from(model).where(
                model.hotel_id == self.local.id)) for model in (m.Notification, m.ComplaintHistory, m.Complaint)]

        before = inventory()
        queries = []

        def capture(conn, cursor, statement, *args):
            queries.append(statement)

        engine = business_engine.sync_engine
        sa.event.listen(engine, "before_cursor_execute", capture)
        try:
            r = await self.report()
        finally:
            sa.event.remove(engine, "before_cursor_execute", capture)
        self.assertEqual(before, inventory())
        self.assertEqual(r.selected.reviews.by_day, {self.base.date(): 105})
        self.assertEqual(r.selected.intake.by_day, {self.base.date(): 105})
        self.assertEqual(r.selected.performance.reactivations, 1050)
        self.assertEqual(r.selected.performance.cancellations, 1050)
        self.assertEqual(r.workload.staff_overdue, 105)
        self.assertEqual(sum("FROM sla_policies" in q for q in queries), 2)
        self.assertEqual(sum("event_number <= CASE" in q for q in queries), 2)
        self.assertLess(len(queries), 25)
        self.assertFalse(any(q.startswith(("INSERT", "UPDATE", "DELETE")) for q in queries))

    async def test_critical_unanswered_then_action_and_reclassification(self):
        await self.create("CRITICAL", "IMPROVEMENT")
        self.at(6)
        r = await self.report()
        self.assertEqual(r.workload.critical_response_overdue, 1)
        self.assertEqual(r.selected.critical.response.breach.percent, 100)
        self.assertIsNone(r.selected.performance.response_sla.compliance.percent)
        await self.manage.start(self.request())
        await self.manage.record_action(self.request(reason="Safety", interim_measure="Cover",
                                                    action_plan="Repair", final_due_at=self.base + 1500 * MIN))
        await self.change.classify(self.request(reason="Correction", severity="LOW",
                                                complaint_type="OPERATIONAL"))
        await self.manage.cancel(self.request(reason="Check", cancellation_code="OTHER"))
        self.at(1501)
        self.assertIsNone((await self.report()).selected.critical.action.compliance.percent)
        await self.manage.reactivate(self.request(reason="Valid"))
        r = await self.report(period="last_7")
        self.assertEqual(r.selected.critical.action.compliance.percent, 100)
        self.assertEqual(r.selected.critical.final.breach.percent, 100)
        self.assertEqual(r.workload.outstanding_final_breaches, 1)
        self.assertEqual(r.selected.critical.response.breach.percent, 100)

    async def test_contradictory_resolved_ledger_is_excluded(self):
        await self.create()
        await self.manage.start(self.request())
        await self.manage.resolve(self.request(solution="Fixed"))
        current = self.current()
        current.due_at += MIN
        self.db.commit()
        r = await self.report(status="RESOLVED")
        p = r.selected.performance
        self.assertEqual(r.workload.unavailable_ledgers, 1)
        self.assertEqual(p.resolutions, 0)
        self.assertEqual(p.staff_sla.counts["UNAVAILABLE"], 1)
        self.assertEqual(p.response_sla.compliance.excluded, 1)
        self.assertIsNone(p.staff_sla.compliance.percent)
        self.assertIsNone(p.total_closure.seconds)

    async def test_first_resolution_cohort_includes_later_reopening(self):
        await self.create()
        await self.manage.start(self.request())
        await self.manage.resolve(self.request(solution="Fixed"))
        self.at(1441)
        await self.manage.reopen(self.request(reason="Again"))
        r = await self.report(compare=True)
        self.assertEqual(r.previous.performance.reopened_tickets.percent, 100)
        self.assertEqual(r.previous.performance.reopenings, 0)
        self.assertIsNone(r.previous.performance.total_closure.seconds)
        self.assertEqual(r.selected.performance.reopenings, 1)
        self.assertIsNone(r.selected.performance.reopened_tickets.percent)

    async def test_foreign_and_hidden_records_absent_from_comparison(self):
        self.new_review(self.visitor)
        foreign = self.save(m.Department(hotel_id=self.foreign.id, name="Test", code="TEST"))
        category = self.save(m.ComplaintCategory(hotel_id=self.foreign.id, department_id=foreign.id,
                                                 name="Test", code="TEST"))
        self.db.commit()
        for key, value in (("department_id", foreign.id), ("category_id", category.id),
                           ("source_id", uuid4())):
            with self.assertRaises(AccessDenied) as denied:
                await self.report(**{key: value})
            self.assertEqual(str(denied.exception), "")
        await self.create()
        await self.manage.start(self.request())
        self.at(1440)
        r = await self.report(compare=True)
        self.assertEqual(r.previous.reviews.submitted, 1)
        self.assertEqual(r.previous.performance.first_response.count, 1)
        row = self.current()
        row.deleted_at, row.deleted_by = self.clock.instant, self.manager.id
        self.db.commit()
        r = await self.report(compare=True)
        self.assertEqual(r.previous.intake.complaints, 0)
        self.assertEqual(r.previous.performance.first_response.count, 0)
        self.assertEqual(r.previous.reviews.submitted, 1)
        self.assertNotIn(str(foreign.id), r.model_dump_json())

    async def test_local_midnight_inclusive_custom_dates(self):
        self.local.timezone = "Europe/Istanbul"
        self.db.commit()
        self.at(1259)
        await self.create()
        self.at(1260)
        await self.create()
        self.at(2700)
        day = self.base.date() + timedelta(days=1)
        r = await self.report(period="custom", start=day, end=day, compare=True, severity="LOW",
                              complaint_type="OPERATIONAL")
        self.assertEqual(r.selected.intake.by_day, {day: 1})
        self.assertEqual(r.selected.reviews.by_day, {day: 1})
        self.assertEqual(r.previous.intake.by_day, {self.base.date(): 1})
        self.assertEqual(r.workload.actionable, 2)
