"""Milestone 3.9D. One clean hotel per workflow, real service transactions throughout."""

import asyncio
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa

from app import models as m
from app.business import (
    analysis, deactivation, discussion, feedback, inbox, intake, lifecycle, queues,
    reconciliation, reporting, sla_evaluator, work,
)
from app.business.access import AccessService
from app.business.demo import configure_synthetic_hotel
from app.business.discussion import DiscussionService
from app.business.errors import AccessDenied, Conflict, NotFound
from app.business.inbox import InboxService
from app.business.lifecycle import LifecycleService
from app.business.mock_analysis import AC, decisions, reasoning
from app.business.queues import QueueService
from app.business.reconciliation import ReconciliationService
from app.business.reporting import ReportService
from app.business.work import WorkService
from tests.test_analysis import identity, worker
from tests.test_business_access import BusinessFixture
from tests.test_intake import issue, writer
from tests.test_lifecycle import LifecycleFixture
from tests.test_sla_services import Clock, MIN, service


class Acceptance(BusinessFixture):
    async def asyncSetUp(self):
        await self.prepare_hotels()
        self.db.commit()
        self.site = dict(hotel_id=self.local.id)
        self.assertEqual(await configure_synthetic_hotel(self.local.id, synthetic=True), ())
        teams = {d.code: d for d in self.rows(m.Department)}
        self.categories = {c.code: c.id for c in self.rows(m.ComplaintCategory)}
        self.assertEqual((len(teams), len(self.categories), len(self.rows(m.SLAPolicy))), (9, 54, 8))
        self.hk, self.ac = teams["HOUSEKEEPING"], teams["MAINTENANCE"]
        self.manager = self.member("HOTEL_MANAGER")
        self.reception = self.member("RECEPTIONIST", teams["FRONT_OFFICE"])
        self.lead = self.member("DEPARTMENT_MANAGER", self.hk)
        self.engineer = self.member("DEPARTMENT_MANAGER", self.ac)
        self.cleaner = self.member("STAFF", self.hk)
        self.tech = self.member("STAFF", self.ac)
        self.db.commit()
        self.compare = service(ReconciliationService, self.manager)
        self.manage = service(LifecycleService, self.manager)
        self.clock = Clock()
        self.base = (self.now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        self.at(0)
        for module in (intake, analysis, reconciliation, work, queues, lifecycle, discussion,
                       inbox, feedback, reporting, deactivation, sla_evaluator):
            self.enterContext(patch.object(module, "func", self.clock))

    def at(self, minutes):
        self.clock.instant = self.base + minutes * MIN

    def rows(self, model, **filters):
        # Independent migrator connection. Refresh even objects loaded before a service commit.
        query = sa.select(model).filter_by(**(self.site | filters)).execution_options(populate_existing=True)
        return self.db.scalars(query).all()

    def one(self, model, **filters):
        row, = self.rows(model, **filters)
        return row

    def history(self, key):
        return sorted(self.rows(m.ComplaintHistory, complaint_id=key), key=lambda e: e.event_number)

    def evidence(self):
        """Copy column values so refreshing an ORM object cannot change the expected result."""
        return {model: {r.id: tuple(getattr(r, c.key) for c in model.__table__.columns)
                        for r in self.rows(model)}
                for model in (m.Complaint, m.ComplaintHistory, m.ComplaintAssignmentHistory,
                              m.ComplaintComment, m.ComplaintMention, m.Notification)}

    def lookup(self, key):
        return self.site | dict(complaint_id=key)

    async def detail(self, key, actor=None):
        return await service(QueueService, actor or self.manager).detail(self.lookup(key))

    async def change(self, key, **values):
        current = await self.detail(key)
        return self.lookup(key) | dict(expected_event_number=current.event_number, **values)

    async def claim(self, key, actor):
        await service(WorkService, actor).claim(await self.change(key, reason="On duty"))

    async def start(self, key, actor):
        await service(LifecycleService, actor).start(await self.change(key))

    async def report(self, actor=None, **options):
        return await service(ReportService, actor or self.manager).report(self.site | options)

    def request(self, text, *items):
        return self.site | dict(source_id=self.source, idempotency_key=uuid4(),
                                original_text=text, complaints=items)

    async def review_only(self, text):
        receipt = await writer(self.reception).submit_review(self.request(text))
        return self.site | dict(review_id=receipt.review_id)

    async def ticket(self, severity="LOW", kind="OPERATIONAL"):
        item = issue(department_id=self.ac.id, severity=severity, complaint_type=kind,
                     title="Cooling", description="AC offline")
        receipt = await writer(self.manager).submit_review(self.request("AC offline", item))
        return receipt.complaints[0].complaint_id

    async def analyze(self, scope, scenario, expected, *, repeat=False):
        machine = worker(scenario)
        if repeat:
            job = await machine.manual(identity(self.manager), scope | dict(expected_attempt=1))
        else:
            job = await machine.claim(scope)
        self.assertEqual(await machine.dispatch(job), expected)
        self.assertEqual(self.one(m.Review, id=scope["review_id"]).analysis_status, expected)

    async def match(self, scope, targets, attempt):
        view = await self.compare.compare(scope)
        self.assertEqual(view.status, "NEEDS_REVIEW")
        self.assertEqual(set(view.versions), set(targets.values()))
        run = self.one(m.AnalysisRun, attempt_number=attempt)
        first = self.one(m.AnalysisStep, analysis_run_id=run.id, step_number=1)
        second = self.one(m.AnalysisStep, analysis_run_id=run.id, step_number=2)
        self.assertEqual((first.layer, first.structured_result["outcome"], second.layer),
                         ("DECISIONS_API", "ESCALATE", "REASONING_MODEL"))
        self.assertEqual((run.status, first.status, second.status), ("COMPLETED",) * 3)
        pending = [p for p in view.predictions if p["disposition"] == "PENDING"]
        self.assertEqual(len(pending), 2)
        self.assertEqual({p["analysis_step_id"] for p in pending}, {second.id})
        links = {p["predicted_department_id"]: p["id"] for p in pending}
        self.assertEqual(links.keys(), targets.keys())
        decisions = [dict(issue_id=links[team], disposition="MATCHED", complaint_id=key,
                          reason="Already recorded at reception") for team, key in targets.items()]
        await self.compare.reconcile(scope | dict(
            expected_attempt=attempt, expected_complaints=view.versions, decisions=decisions,
            manual_decision="COMPLAINTS_CONFIRMED", reason="Checked both reported problems"))
        for team, key in targets.items():
            prediction = self.one(m.AnalysisIssue, id=links[team])
            self.assertEqual((prediction.disposition, prediction.complaint_id, prediction.decided_by),
                             ("MATCHED", key, self.manager.id))
        return links

    async def check_receipt(self, scope, status, expected):
        receipt = await service(AccessService, self.reception).receipt(scope)
        self.assertEqual(set(receipt.model_dump()), {"review_id", "analysis_status", "complaints"})
        self.assertEqual((receipt.review_id, receipt.analysis_status), (scope["review_id"], status))
        self.assertCountEqual([c.model_dump() for c in receipt.complaints],
                              [dict(complaint_id=k, status=v) for k, v in expected.items()])

    async def test_dirty_sheets_and_broken_ac(self):
        text = "  The sheets were dirty and the AC was broken.\n"
        data = self.request(text, issue(department_id=self.hk.id, location="Bed"),
                            issue(title="AC", description="Not cooling", department_id=self.ac.id,
                                  location="Room A"))
        desk = writer(self.reception)
        receipt = await desk.submit_review(data)
        scope = self.site | dict(review_id=receipt.review_id)
        original = self.one(m.Review)
        self.assertEqual((original.id, original.original_text, original.source_id, original.created_by),
                         (receipt.review_id, text, self.source, self.reception.id))
        targets = {t.department_id: t.id for t in self.rows(m.Complaint)}
        linen, repair = targets[self.hk.id], targets[self.ac.id]
        self.assertEqual(len(self.rows(m.Complaint)), 2)
        await self.check_receipt(scope, "PENDING", {linen: "OPEN", repair: "OPEN"})
        for key, lead, owner in ((linen, self.lead, self.cleaner), (repair, self.engineer, self.tech)):
            opened, route = self.history(key)
            self.assertEqual((opened.new_status, opened.created_at, route.event_type),
                             ("OPEN", self.base, "ASSIGNMENT"))
            self.assertEqual((route.assignment.new_department_id, route.assignment.new_assignee_id),
                             (lead.department_id, None))
            notice = self.one(m.Notification, complaint_id=key)
            self.assertEqual((notice.kind, notice.recipient_membership_id, notice.history_event_id),
                             ("ROUTED", lead.id, route.id))
            item, = (await service(QueueService, owner).queue(self.site)).items
            self.assertEqual(item.complaint_id, key)
            self.assertTrue(item.needs_confirmation)
        initial = self.evidence()
        self.assertEqual(await desk.submit_review(data), receipt)
        self.assertEqual(self.one(m.Review).id, original.id)
        self.assertFalse(self.rows(m.AnalysisRun))
        self.assertEqual(self.evidence(), initial)

        self.at(1)
        await self.analyze(scope, "multiple", "NEEDS_REVIEW")
        self.assertEqual(self.evidence(), initial)
        links = await self.match(scope, targets, 1)
        self.assertEqual(self.evidence(), initial)
        self.at(2)
        for team, lead, category, severity, response, budget in (
            (self.hk, self.lead, "LINEN_TOWELS", "LOW", 60, 1440),
            (self.ac, self.engineer, "AIR_CONDITIONING", "HIGH", 10, 60),
        ):
            key = targets[team.id]
            await service(WorkService, lead).classify(await self.change(
                key, category_id=self.categories[category], severity=severity, complaint_type="OPERATIONAL",
                confirm=True, classification_issue_id=links[team.id], reason="Same-day service required"))
            ticket = self.one(m.Complaint, id=key)
            policy = self.one(m.SLAPolicy, severity=severity, complaint_type="OPERATIONAL")
            self.assertEqual((ticket.sla_policy_id, ticket.response_due_at, ticket.due_at),
                             (policy.id, self.base + response * MIN, self.base + budget * MIN))
            self.assertEqual((ticket.category_id, ticket.severity, ticket.complaint_type),
                             (self.categories[category], severity, "OPERATIONAL"))
            confirmed = self.history(key)[-1]
            self.assertEqual((confirmed.event_type, confirmed.changed_by, confirmed.classification_issue_id),
                             ("CLASSIFIED", lead.id, links[team.id]))
        self.at(3)
        await self.claim(linen, self.cleaner)
        await self.claim(repair, self.tech)
        self.at(4)
        await self.start(linen, self.cleaner)
        self.at(6)
        await self.start(repair, self.tech)
        await self.check_discussion(repair)
        self.at(12)
        await service(LifecycleService, self.cleaner).resolve(await self.change(linen, solution="Linen replaced"))
        await self.check_receipt(scope, "COMPLETED", {linen: "RESOLVED", repair: "IN_PROGRESS"})
        technician = service(LifecycleService, self.tech)
        self.at(20)
        await technician.submit(await self.change(repair, solution="Reset unit"))
        first = (await self.detail(repair)).submission_event_id
        self.at(25)
        await service(LifecycleService, self.engineer).reject(await self.change(
            repair, submission_event_id=first, reason="Still warm"))
        self.assertEqual((await self.detail(repair, self.tech)).status, "IN_PROGRESS")
        self.at(35)
        await technician.submit(await self.change(repair, solution="Replaced sensor"))
        second = (await self.detail(repair)).submission_event_id
        self.at(45)
        await self.manage.approve(await self.change(repair, submission_event_id=second))
        self.check_ledgers(linen, repair, first, second)
        await self.check_results(scope, linen, repair)
        before = self.evidence()
        self.at(50)
        await self.analyze(scope, "reordered", "NEEDS_REVIEW", repeat=True)
        self.assertEqual(self.evidence(), before)
        await self.match(scope, targets, 2)
        self.assertEqual(self.evidence(), before)
        self.assertEqual(self.one(m.Review).original_text, text)
        self.assertEqual((len(self.rows(m.AnalysisRun)), len(self.rows(m.AnalysisStep)),
                          len(self.rows(m.AnalysisIssue))), (2, 4, 4))
        for team, severity, kind in ((self.hk, "MEDIUM", "OPERATIONAL"), (self.ac, "HIGH", "IMPROVEMENT")):
            p = self.one(m.AnalysisIssue, id=links[team.id])
            self.assertEqual((p.predicted_severity, p.predicted_type, p.complaint_id, p.disposition),
                             (severity, kind, targets[team.id], "MATCHED"))
        await self.check_results(scope, linen, repair, attempts=2)

    async def check_discussion(self, key):
        lookup = self.lookup(key)
        note = await service(DiscussionService, self.tech).add(lookup | dict(
            content="Check room temperature", mentions=[self.engineer.id]))
        self.assertEqual((await service(DiscussionService, self.engineer).discussion(lookup)).items, (note,))
        with self.assertRaises(NotFound):
            await service(DiscussionService, self.cleaner).discussion(lookup)
        link = self.one(m.ComplaintMention)
        self.assertEqual((link.comment_id, link.mentioned_membership_id), (note.comment_id, self.engineer.id))
        box = service(InboxService, self.engineer)
        self.assertEqual(await box.unread_count(self.site), 2)
        notice, = [n for n in (await box.inbox(self.site)).items if n.kind == "MENTION"]
        self.assertEqual(notice.comment_id, note.comment_id)
        self.assertNotIn("content", notice.model_dump())
        request = self.site | dict(notification_id=notice.notification_id)
        await box.mark_read(request)
        self.at(7)
        await box.mark_read(request)
        self.assertEqual(await box.unread_count(self.site), 1)
        stored = self.one(m.Notification, mention_id=link.id)
        self.assertEqual((stored.id, stored.read_at), (notice.notification_id, self.base + 6 * MIN))
        self.assertEqual((await box.detail(request)).read_at, stored.read_at)

    def check_ledgers(self, linen, repair, first, second):
        for key, owner, times in ((linen, self.cleaner, [0, 0, 2, 2, 3, 4, 12]),
                                  (repair, self.tech, [0, 0, 2, 2, 3, 6, 20, 25, 35, 45])):
            row = self.one(m.Complaint, id=key)
            self.assertEqual((row.status, row.assigned_to, row.department_id, row.resolved_at),
                             ("RESOLVED", owner.id, owner.department_id, self.base + times[-1] * MIN))
            events = self.history(key)
            self.assertEqual([(e.event_number, e.created_at) for e in events],
                             [(i, self.base + t * MIN) for i, t in enumerate(times, 1)])
            self.assertEqual([e.event_type for e in events],
                             ["STATUS", "ASSIGNMENT", "CORRECTION", "CLASSIFIED", "ASSIGNMENT"]
                             + ["STATUS"] * (len(times) - 5))
            claim = events[4].assignment
            self.assertEqual((claim.previous_assignee_id, claim.new_assignee_id), (None, owner.id))
            self.assertEqual(events[-1].resolution_note, row.resolution_note)
        proposal, reject, revision, approve = self.history(repair)[-4:]
        self.assertEqual((proposal.id, proposal.submitted_solution, revision.id, revision.submitted_solution),
                         (first, "Reset unit", second, "Replaced sensor"))
        self.assertEqual((reject.decision, reject.submission_event_id, reject.reason, reject.changed_by),
                         ("REJECT", first, "Still warm", self.engineer.id))
        self.assertEqual((approve.decision, approve.submission_event_id, approve.resolution_note,
                          approve.changed_by), ("APPROVE", second, "Replaced sensor", self.manager.id))
        deliveries = self.rows(m.Notification)
        self.assertCountEqual([(n.kind, n.complaint_id, n.recipient_membership_id) for n in deliveries], [
            ("ROUTED", linen, self.lead.id), ("ROUTED", repair, self.engineer.id),
            ("ASSIGNED", linen, self.cleaner.id), ("ASSIGNED", repair, self.tech.id),
            ("MENTION", repair, self.engineer.id), ("REJECTED", repair, self.tech.id),
            ("APPROVED", repair, self.tech.id),
        ] + [("SUBMITTED", repair, who.id) for who in (self.manager, self.engineer)] * 2)
        self.assertCountEqual([(n.history_event_id, n.recipient_membership_id)
                               for n in deliveries if n.kind == "SUBMITTED"],
                              [(event, who.id) for event in (first, second)
                               for who in (self.manager, self.engineer)])

    async def check_results(self, scope, linen, repair, attempts=1):
        await self.check_receipt(scope, "COMPLETED", {linen: "RESOLVED", repair: "RESOLVED"})
        for cls, method, data in (
            (AccessService, "original_review", scope), (QueueService, "detail", self.lookup(linen)),
            (DiscussionService, "discussion", self.lookup(repair)), (ReportService, "report", self.site),
            (ReconciliationService, "compare", scope), (InboxService, "inbox", self.site),
        ):
            with self.assertRaises(AccessDenied):
                await getattr(service(cls, self.reception), method)(data)
        for lead, key, response, staff, approval in (
            (self.lead, linen, 4, 12, 0), (self.engineer, repair, 6, 30, 15),
        ):
            self.assertFalse((await service(QueueService, lead).queue(self.site)).items)
            detail = await self.detail(key, lead)
            self.assertNotIn("review_id", detail.model_dump())
            self.assertEqual((detail.sla.first_response, detail.sla.staff, detail.sla.approval,
                              detail.sla.closure_durations),
                             (response * MIN, staff * MIN, approval * MIN, ((staff + approval) * MIN,)))
            team = (await self.report(lead)).selected
            self.assertTrue({"reviews", "analysis", "assignees"}.isdisjoint(team.model_dump()))
            self.assertEqual((team.intake.complaints, team.performance.resolutions,
                              team.performance.staff_resolution.seconds), (1, 1, staff * 60))
        report = await self.report()
        self.assertEqual((report.workload.actionable, report.workload.unavailable_ledgers), (0, 0))
        period = report.selected
        self.assertEqual((period.reviews.submitted, period.intake.complaints), (1, 2))
        self.assertEqual(period.intake.current_status["RESOLVED"], 2)
        self.assertEqual(period.intake.current_type["OPERATIONAL"], 2)
        perf = period.performance
        self.assertEqual(perf.resolutions, 2)
        for metric, seconds, count in ((perf.first_response, 300, 2), (perf.staff_resolution, 1260, 2),
                                       (perf.approval_wait, 900, 1), (perf.total_closure, 1710, 2)):
            self.assertEqual((metric.seconds, metric.count), (seconds, count))
        for rate in (perf.response_sla.compliance, perf.staff_sla.compliance):
            self.assertEqual((rate.numerator, rate.denominator, rate.excluded), (2, 2, 0))
        ai = period.analysis
        self.assertEqual((ai.attempts, ai.layer_one, ai.layer_two, ai.automatic_created),
                         (attempts, attempts, attempts, 0))
        self.assertEqual((ai.escalation.numerator, ai.escalation.denominator), (attempts, attempts))
        self.assertEqual((ai.human_acceptance.numerator, ai.human_acceptance.denominator),
                         (2 * attempts, 2 * attempts))
        self.assertEqual(ai.dispositions, dict(CREATED=0, PENDING=0, MATCHED=2 * attempts, REJECTED=0))

    async def test_praise(self):
        scope = await self.review_only("Everyone was helpful.")
        await self.analyze(scope, "positive", "COMPLETED")
        self.assertEqual(self.one(m.AnalysisStep).structured_result["outcome"], "NO_COMPLAINT")
        for model in (m.AnalysisIssue, m.Complaint, m.ComplaintHistory, m.Notification):
            self.assertFalse(self.rows(model))
        await self.check_receipt(scope, "COMPLETED", {})
        p = (await self.report()).selected
        self.assertEqual((p.reviews.submitted, p.reviews.confirmed_no_complaint,
                          p.analysis.successful, p.intake.complaints), (1, 1, 1, 0))
        self.assertIsNone(p.performance.staff_sla.compliance.percent)

    async def test_automatic_ac(self):
        # Layer 1 has no category/type fields. Exercise a clear AC result from each layer.
        for step_count in (1, 2):
            scope = await self.review_only("The AC stopped working.")
            if step_count == 1:
                await self.analyze(scope, "single", "COMPLETED")
                suggestion = (None, None)
            else:
                machine = worker()
                job = await machine.claim(scope)
                second = await machine.deliver(job, decisions("OTHER"))
                self.assertEqual(await machine.deliver(second, reasoning(AC)), "COMPLETED")
                suggestion = (self.categories["AIR_CONDITIONING"], "IMPROVEMENT")
            rid = scope["review_id"]
            self.assertEqual(len(self.rows(m.AnalysisStep, review_id=rid)), step_count)
            row = self.one(m.Complaint, review_id=rid)
            key = row.id
            self.assertEqual((row.created_by, row.department_id, row.severity), (None, self.ac.id, "HIGH"))
            self.assertEqual((row.category_id, row.complaint_type, row.sla_policy_id), (None,) * 3)
            candidate, = (await self.detail(key, self.engineer)).suggestions
            self.assertEqual((candidate.category_id, candidate.complaint_type), suggestion)
            await service(WorkService, self.engineer).classify(await self.change(
                key, category_id=self.categories["AIR_CONDITIONING"], complaint_type="OPERATIONAL",
                confirm=True, classification_issue_id=candidate.issue_id, reason="Repair now"))
            await self.claim(key, self.tech)
            await self.start(key, self.tech)
            await service(LifecycleService, self.tech).submit(await self.change(key, solution="New fan"))
            await self.manage.approve(await self.change(
                key, submission_event_id=(await self.detail(key)).submission_event_id))
            stored = self.one(m.AnalysisIssue, review_id=rid)
            self.assertEqual((stored.predicted_category_id, stored.predicted_type), suggestion)
            self.assertEqual((stored.decided_by, stored.complaint_id, stored.disposition), (None, key, "CREATED"))
            closed = self.one(m.Complaint, id=key)
            self.assertEqual((closed.status, closed.complaint_type, closed.due_at),
                             ("RESOLVED", "OPERATIONAL", self.base + 60 * MIN))
        p = (await self.report()).selected
        self.assertEqual((p.analysis.automatic_created, p.performance.resolutions), (2, 2))
        self.assertEqual(p.analysis.human_acceptance.denominator, 0)

    async def test_uncertain_translation(self):
        scope = await self.review_only("The sheets were dirty. The AC was fine.")
        await self.analyze(scope, "translation", "NEEDS_REVIEW")
        self.assertFalse(self.rows(m.Complaint))
        view = await self.compare.compare(scope)
        predictions = {p["predicted_department_id"]: p["id"] for p in view.predictions}
        linen, ac = predictions[self.hk.id], predictions[self.ac.id]
        command = scope | dict(
            expected_attempt=1, expected_complaints=view.versions, manual_decision="COMPLAINTS_CONFIRMED",
            reason="Checked original language", decisions=[
                dict(issue_id=ac, disposition="REJECTED", reason="AC was working"),
                dict(issue_id=linen, disposition="CREATED", reason="Routine linen change",
                     complaint=issue(department_id=self.hk.id, severity="LOW", complaint_type="OPERATIONAL")),
            ])
        with self.assertRaises(AccessDenied):
            await service(ReconciliationService, self.lead).reconcile(command)
        await self.compare.reconcile(command)
        record = service(feedback.FeedbackService, self.manager).record
        await record(self.site | dict(analysis_issue_id=ac, feedback_type="FALSE_POSITIVE"))
        await record(self.site | dict(analysis_issue_id=linen, feedback_type="WRONG_SEVERITY",
                                      corrected_severity="LOW"))
        ticket = self.one(m.Complaint)
        self.assertEqual((ticket.severity, ticket.department_id, ticket.created_by),
                         ("LOW", self.hk.id, self.manager.id))
        rejected = self.one(m.AnalysisIssue, id=ac)
        self.assertEqual((rejected.disposition, rejected.complaint_id), ("REJECTED", None))
        self.assertEqual(self.one(m.AnalysisIssue, id=linen).predicted_severity, "MEDIUM")
        self.assertEqual(self.one(m.AnalysisRun).status, "NEEDS_REVIEW")
        self.assertEqual(self.one(m.Review).analysis_status, "COMPLETED")
        ai = (await self.report()).selected.analysis
        self.assertEqual((ai.automatic_created, ai.feedback_records["FALSE_POSITIVE"]), (0, 1))
        for rate in (ai.human_acceptance, ai.human_rejection, ai.severity_correction):
            self.assertEqual((rate.numerator, rate.denominator), (1, 2))

    async def test_outage_and_retry(self):
        scope = await self.review_only("The AC stopped working.")
        await self.analyze(scope, "failure", "FAILED")
        self.assertEqual(self.one(m.Review).original_text, "The AC stopped working.")
        self.assertEqual(self.one(m.AnalysisStep).error_code, "UNAVAILABLE")
        self.assertFalse(self.rows(m.Complaint) or self.rows(m.Notification))
        retry = worker()
        attempt = scope | dict(expected_attempt=1)
        self.at(1)
        self.assertEqual(await retry.dispatch(await retry.retry(attempt)), "COMPLETED")
        with self.assertRaises(Conflict):
            await retry.retry(attempt)
        self.assertEqual(self.one(m.AnalysisRun, attempt_number=1).error_code, "UNAVAILABLE")
        self.assertEqual(self.one(m.AnalysisRun, attempt_number=2).trigger_type, "RETRY")
        self.assertEqual(self.one(m.Notification).complaint_id, self.one(m.Complaint).id)
        ai = (await self.report()).selected.analysis
        self.assertEqual((ai.attempts, ai.failed, ai.successful, ai.automatic_created), (2, 1, 1, 1))

    async def test_critical_improvement(self):
        key = await self.ticket("CRITICAL", "IMPROVEMENT")
        self.assertCountEqual([n.recipient_membership_id for n in self.rows(m.Notification, kind="CRITICAL")],
                              [self.manager.id, self.engineer.id])
        await self.claim(key, self.tech)
        self.at(5)
        await self.start(key, self.tech)
        ticket = self.one(m.Complaint)
        self.assertEqual((ticket.response_due_at, ticket.first_response_at, ticket.due_at),
                         (self.base + 5 * MIN, self.base + 5 * MIN, self.base + 1440 * MIN))
        self.at(1441)
        self.assertEqual(await sla_evaluator.sweep(), 0)
        original, revised = self.base + 1500 * MIN, self.base + 1600 * MIN
        await self.manage.record_action(await self.change(
            key, reason="Hot rooms", interim_measure="Portable fans", action_plan="Replace control system",
            final_due_at=original))
        self.at(1501)
        await self.manage.revise_deadline(await self.change(
            key, reason="Delayed parts", final_due_at=revised))
        self.at(1540)
        await service(LifecycleService, self.tech).submit(await self.change(key, solution="Controls replaced"))
        self.at(1600)
        await service(LifecycleService, self.engineer).approve(await self.change(
            key, submission_event_id=(await self.detail(key)).submission_event_id))
        self.assertEqual(await sla_evaluator.sweep(), 0)
        for kind in ("ACTION_MISSED", "DEADLINE_REQUIRED", "FINAL_MISSED"):
            self.assertEqual(self.one(m.Notification, kind=kind).recipient_membership_id, self.manager.id)
        events = self.history(key)
        self.assertEqual([(e.interim_measure, e.action_plan) for e in events if e.action_plan],
                         [("Portable fans", "Replace control system")])
        self.assertEqual([(e.final_due_at, e.reason) for e in events if e.final_due_at],
                         [(original, "Hot rooms"), (revised, "Delayed parts")])
        timing = (await self.detail(key)).sla.critical
        self.assertEqual((timing.action_due_at, timing.original_due_at, timing.final_due_at),
                         (self.base + 1440 * MIN, original, revised))
        self.assertTrue(timing.action_missed and timing.final_ever_breached and timing.establishment_late)
        report = await self.report(period="last_7")
        critical = report.selected.critical
        self.assertEqual((critical.revisions, critical.late_establishments,
                          report.workload.historical_final_breaches), (1, 1, 1))
        for rate in (critical.response.compliance, critical.action.breach,
                     critical.original_final.breach, critical.final.compliance):
            self.assertEqual((rate.numerator, rate.denominator), (1, 1))

    async def test_transfer_during_work(self):
        key = await self.ticket()
        lookup = self.lookup(key)
        await self.claim(key, self.tech)
        self.at(2)
        await self.start(key, self.tech)
        old = service(DiscussionService, self.tech)
        note = await old.add(lookup | dict(content="Only the filter needs cleaning", mentions=[self.engineer.id]))
        box = service(InboxService, self.engineer)
        self.assertEqual(await box.unread_count(self.site), 2)
        self.at(4)
        await service(WorkService, self.manager).route(await self.change(
            key, department_id=self.hk.id, reason="Cleaning required"))
        assignment = self.history(key)[-1].assignment
        self.assertEqual((assignment.previous_assignee_id, assignment.new_department_id,
                          assignment.new_assignee_id), (self.tech.id, self.hk.id, None))
        self.assertIsNone(self.one(m.Complaint).assigned_to)
        self.assertEqual(await box.unread_count(self.site), 0)
        with self.assertRaises(NotFound):
            await old.discussion(lookup)
        with self.assertRaises(NotFound):
            await self.detail(key, self.tech)
        receiving = service(DiscussionService, self.cleaner)
        self.assertFalse((await receiving.discussion(lookup)).items)
        await self.claim(key, self.cleaner)
        added = await receiving.add(lookup | dict(content="Filter washed", mentions=[self.lead.id]))
        self.assertEqual(await service(InboxService, self.lead).unread_count(self.site), 2)
        self.assertCountEqual((await service(DiscussionService, self.manager).discussion(lookup)).items,
                              [note, added])
        self.at(15)
        await service(LifecycleService, self.cleaner).resolve(await self.change(key, solution="Cleaned"))
        p = (await self.report()).selected
        self.assertEqual(p.assignees[str(self.tech.id)].first_response.seconds, 120)
        self.assertEqual(p.assignees[str(self.cleaner.id)].staff_resolution.seconds, 900)
        self.assertEqual(p.departments[str(self.hk.id)].transfers, 1)
        self.assertEqual((await self.report(self.engineer)).selected.intake.complaints, 0)

    async def test_cancel_reactivate_and_reopen(self):
        key = await self.ticket()
        await self.claim(key, self.tech)
        self.at(3)
        await self.manage.cancel(await self.change(key, cancellation_code="INVALID", reason="Wrong room"))
        self.at(33)
        await self.manage.reactivate(await self.change(key, reason="Room confirmed"))
        self.assertIsNone(self.one(m.Complaint).assigned_to)
        await self.claim(key, self.tech)
        tech = service(LifecycleService, self.tech)
        self.at(35)
        await self.start(key, self.tech)
        self.at(45)
        await tech.resolve(await self.change(key, solution="Reset"))
        self.at(65)
        await self.manage.reopen(await self.change(key, reason="Fault returned"))
        self.at(67)
        await self.start(key, self.tech)
        self.at(75)
        await tech.resolve(await self.change(key, solution="Rewired"))
        events = self.history(key)
        self.assertEqual([e.resolution_note for e in events if e.new_status == "RESOLVED"], ["Reset", "Rewired"])
        self.assertEqual([e.reason for e in events if e.new_status == "CANCELLED"], ["Wrong room"])
        self.assertEqual(self.one(m.Complaint).first_response_at, self.base + 35 * MIN)
        timing = (await self.detail(key)).sla
        self.assertEqual((timing.first_response, timing.cancelled, timing.closed, timing.staff,
                          timing.closure_durations), (5 * MIN, 30 * MIN, 20 * MIN, 25 * MIN, (45 * MIN, 75 * MIN)))
        p = (await self.report()).selected.performance
        self.assertEqual((p.cancellations, p.reactivations, p.resolutions, p.reopenings), (1, 1, 2, 1))
        self.assertEqual((p.reopened_tickets.numerator, p.reopened_tickets.denominator), (1, 1))
        self.assertEqual((p.first_response.seconds, p.staff_resolution.seconds, p.total_closure.seconds),
                         (300, 1500, 4500))

    async def test_emergency_replacement(self):
        key = await self.ticket("HIGH")
        running = await self.ticket()
        for ticket in (key, running):
            await self.claim(ticket, self.tech)
            await self.start(ticket, self.tech)
        self.at(4)
        tech = service(LifecycleService, self.tech)
        await tech.submit(await self.change(key, solution="Check controls"))
        submission = (await self.detail(key)).submission_event_id
        self.at(5)
        await service(deactivation.DeactivationService, self.manager).deactivate_membership(
            self.site | dict(membership_id=self.tech.id, emergency=True, reason="Access revoked"))
        for cls, method in ((QueueService, "queue"), (InboxService, "inbox")):
            with self.assertRaises(AccessDenied):
                await getattr(service(cls, self.tech), method)(self.site)
        self.assertIsNone(self.one(m.Complaint, id=running).assigned_to)
        page = await service(QueueService, self.manager).queue(self.site)
        self.assertEqual([i.complaint_id for i in page.items if i.frozen], [key])
        alert = self.one(m.Notification, kind="FROZEN")
        self.assertEqual((alert.history_event_id, alert.recipient_membership_id), (submission, self.manager.id))
        self.assertEqual(self.one(m.Complaint, id=key).assigned_to, self.tech.id)
        self.at(6)
        self.now = self.clock.instant
        replacement = self.member("STAFF", self.ac, user_id=self.tech.user_id)
        self.db.commit()
        box = service(InboxService, replacement)
        self.assertFalse((await box.inbox(self.site)).items)
        with self.assertRaises(AccessDenied):
            await tech.withdraw(await self.change(key, submission_event_id=submission, reason="Take over"))
        await self.manage.reject(await self.change(key, submission_event_id=submission, reason="Retest required"))
        self.assertIsNone(self.one(m.Complaint, id=key).assigned_to)
        self.assertFalse(self.rows(m.Notification, kind="REJECTED"))
        await self.claim(key, replacement)
        notice, = (await box.inbox(self.site)).items
        self.assertEqual((notice.kind, notice.complaint_id), ("ASSIGNED", key))
        self.assertEqual(self.one(m.Complaint, id=key).assigned_to, replacement.id)
        self.assertEqual((await self.report()).workload.unassigned, 1)

    async def test_two_hotels(self):
        foreign = dict(hotel_id=self.foreign.id)
        await configure_synthetic_hotel(self.foreign.id, synthetic=True)
        team = self.one(m.Department, **foreign, code="MAINTENANCE")
        visitor = self.member("HOTEL_MANAGER", site=self.foreign)
        shared = self.member("STAFF", team, user_id=self.manager.user_id, site=self.foreign)
        self.db.commit()
        local_key = await self.ticket()
        await self.ticket()
        request = self.request("Other hotel AC", issue(department_id=team.id)) | foreign
        receipt = await writer(visitor).submit_review(request)
        remote = foreign | dict(complaint_id=receipt.complaints[0].complaint_id)
        await service(WorkService, shared).claim(remote | dict(expected_event_number=2, reason="On duty"))
        await service(DiscussionService, shared).add(remote | dict(content="Other hotel only"))
        local = self.lookup(local_key)
        await service(DiscussionService, self.tech).add(local | dict(
            content="Local only", mentions=[self.manager.id]))
        box = service(InboxService, self.manager)
        ours, = (await box.inbox(self.site)).items
        theirs, = (await box.inbox(foreign)).items
        self.assertEqual((ours.complaint_id, theirs.complaint_id), (local_key, remote["complaint_id"]))
        with self.assertRaises(NotFound):
            await box.detail(self.site | dict(notification_id=theirs.notification_id))
        with self.assertRaises(AccessDenied):
            await service(ReportService, self.manager).report(foreign)
        with self.assertRaises(AccessDenied):
            await service(ReportService, visitor).report(self.site)
        remote_review = self.site | dict(review_id=receipt.review_id)
        wrong = remote | self.site
        for cls, method, payload in (
            (AccessService, "original_review", remote_review), (ReconciliationService, "compare", remote_review),
            (QueueService, "detail", wrong), (DiscussionService, "discussion", wrong),
            (WorkService, "claim", wrong | dict(expected_event_number=3, reason="Foreign")),
            (LifecycleService, "start", wrong | dict(expected_event_number=3)),
        ):
            with self.subTest(method=method), self.assertRaises(NotFound):
                await getattr(service(cls, self.manager), method)(payload)
        with self.assertRaises(NotFound):
            await worker().claim(remote_review)
        own = await self.report()
        other = await service(ReportService, visitor).report(foreign)
        for report, count, excluded in ((own, 2, team), (other, 1, self.ac)):
            self.assertEqual((report.selected.reviews.submitted, report.selected.intake.complaints,
                              report.workload.actionable), (count, count, count))
            self.assertNotIn(str(excluded.id), report.model_dump_json())
        self.assertEqual(self.one(m.Complaint, **foreign).status, "OPEN")

    async def test_manual_creation_blocks_stale_reconciliation(self):
        scope = await self.review_only("The AC was broken.")
        await self.analyze(scope, "duplicate", "NEEDS_REVIEW")
        view = await self.compare.compare(scope)
        a, b = view.predictions
        repair = dict(title="AC", description="Not cooling", department_id=self.ac.id)
        reject = dict(issue_id=b["id"], disposition="REJECTED", reason="Duplicate")
        command = scope | dict(
            expected_attempt=1, expected_complaints=view.versions, manual_decision="COMPLAINTS_CONFIRMED",
            reason="One fault", decisions=[reject, dict(issue_id=a["id"], disposition="CREATED",
                                                       complaint=issue(**repair), reason="New work")])
        add = intake._add

        async def stale_comparison():
            with self.assertRaises(Conflict):
                await self.compare.reconcile(command)

        async def after_flush(session, *args):
            result = await add(session, *args)
            pid = await session.scalar(sa.select(sa.func.pg_backend_pid()))
            group.create_task(stale_comparison())
            await LifecycleFixture.wait_for_blocked(self, pid)
            self.assertFalse(self.rows(m.Complaint) or self.rows(m.Notification))
            return result

        async with asyncio.timeout(15), asyncio.TaskGroup() as group:
            with patch.object(intake, "_add", after_flush):
                created = await writer(self.manager).add_complaint(scope | dict(
                    expected_complaint_ids=[], complaint=issue(**repair)))
        self.assertEqual([p.disposition for p in self.rows(m.AnalysisIssue)], ["PENDING"] * 2)
        self.assertIsNone(self.one(m.AnalysisRun).manual_decision)
        view = await self.compare.compare(scope)
        await self.compare.reconcile(command | dict(
            expected_complaints=view.versions, decisions=[reject, dict(
                issue_id=a["id"], disposition="MATCHED", complaint_id=created.complaint_id,
                reason="Recorded between comparison and decision")]))
        self.assertEqual(self.one(m.Complaint).id, created.complaint_id)
        self.assertEqual(self.one(m.Notification).complaint_id, created.complaint_id)
        self.assertEqual(len(self.rows(m.ComplaintHistory)), 2)
        self.assertEqual(self.one(m.AnalysisIssue, disposition="MATCHED").complaint_id, created.complaint_id)
        self.assertEqual(self.one(m.AnalysisIssue, disposition="REJECTED").id, b["id"])
