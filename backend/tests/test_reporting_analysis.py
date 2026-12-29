"""Machine outcomes, reconciliation and append-only feedback have different denominators."""

from unittest.mock import patch

from app.business import reporting
from app.business.lifecycle import LifecycleService
from app.business.reporting import ReportService
from tests.test_analysis import AnalysisFixture, worker
from tests.test_intake import issue


class AnalysisReports(AnalysisFixture):
    async def report(self):
        return await ReportService(self.manager_id).report(dict(hotel_id=self.hotel, period="last_7"))

    async def test_attempts_decisions_and_distinct_feedback(self):
        await self.analyze()
        initial = await self.view()
        original, = initial.predictions
        feedback = dict(hotel_id=self.hotel, analysis_issue_id=original["id"],
                        feedback_type="WRONG_SEVERITY", corrected_severity="LOW")
        for _ in range(2):
            await self.feedback.record(feedback)
        await self.feedback.record(dict(hotel_id=self.hotel, analysis_issue_id=original["id"],
                                        feedback_type="WRONG_DEPARTMENT", corrected_department_id=self.team.id))
        restart = worker()
        job = await restart.manual(self.manager_id, self.scope | dict(expected_attempt=1))
        await restart.dispatch(job)
        view = await self.view()
        pending, = [p for p in view.predictions if p["disposition"] == "PENDING"]
        await self.service.reconcile(self.command(view, dict(
            issue_id=pending["id"], disposition="MATCHED", reason="Existing", complaint_id=original["complaint_id"],
        )))
        scope = await self.submit("Çarşaf kirli. Klima bozuk.")
        await self.analyze("duplicate", scope)
        view = await self.view(scope)
        a, b = view.predictions
        await self.service.reconcile(self.command(view, dict(
            issue_id=a["id"], disposition="CREATED", reason="New work",
            complaint=issue(department_id=self.maintenance.id, severity="HIGH", complaint_type="OPERATIONAL"),
        ), dict(issue_id=b["id"], disposition="REJECTED", reason="Duplicate"), scope=scope))
        await self.analyze("failure", await self.submit())
        await self.analyze("ambiguous", await self.submit())
        r = await self.report()
        ai = r.selected.analysis
        self.assertEqual(r.review_status["FAILED"], 1)
        self.assertEqual(r.review_status["NEEDS_REVIEW"], 1)
        # Reconciliation completes the review without rewriting the machine run.
        self.assertEqual((ai.attempts, ai.successful, ai.failed), (5, 2, 1))
        self.assertEqual(ai.outcomes["NEEDS_REVIEW"], 2)
        self.assertEqual((ai.layer_one, ai.layer_two), (5, 2))
        self.assertEqual(ai.escalation.model_dump(), dict(numerator=2, denominator=4, excluded=1, percent=50))
        self.assertEqual(ai.predictions, 4)
        self.assertEqual(ai.dispositions, dict(CREATED=2, MATCHED=1, REJECTED=1, PENDING=0))
        self.assertEqual(ai.automatic_created, 1)
        self.assertAlmostEqual(ai.human_acceptance.percent, 200 / 3)
        self.assertAlmostEqual(ai.human_rejection.percent, 100 / 3)
        self.assertEqual(ai.human_acceptance.excluded, 1)
        self.assertEqual(ai.feedback_records["WRONG_SEVERITY"], 2)
        for rate in (ai.correction, ai.department_correction, ai.severity_correction):
            self.assertEqual(rate.model_dump(), dict(numerator=1, denominator=1, excluded=3, percent=100))
        self.assertEqual(sum(v.executions for v in ai.versions), 7)
        self.assertTrue(all(v.provider_profile == "synthetic_mock" for v in ai.versions))
        self.assertEqual({v.policy for v in ai.versions}, {"MOCK_V1", "UNKNOWN"})
        self.assertIsNotNone(ai.mean_completed_seconds)
        self.assertNotIn("Çarşaf", r.model_dump_json())

    async def test_no_complaint_versus_subsequent_cancellation(self):
        await self.analyze()
        ticket, = (await self.view()).complaints
        await LifecycleService(self.manager_id).cancel(dict(
            hotel_id=self.hotel, complaint_id=ticket["id"], expected_event_number=2,
            cancellation_code="INVALID", reason="Test",
        ))
        await self.analyze("positive", await self.submit())
        await self.analyze("multilingual", await self.submit("Klima bozuk. Çarşaf kirli."))
        p = (await self.report()).selected
        self.assertEqual((p.reviews.submitted, p.intake.complaints), (4, 4))
        self.assertEqual(p.reviews.completed_without_valid_complaints, 2)
        self.assertEqual(p.reviews.confirmed_no_complaint, 1)
        self.assertEqual(p.reviews.cancelled_only, 1)
        self.assertIsNone(p.analysis.human_acceptance.percent)
        self.assertEqual(p.analysis.automatic_created, 3)

    async def test_concurrent_feedback_uses_same_snapshot(self):
        await self.analyze()
        prediction, = (await self.view()).predictions
        original = reporting.analysis

        async def insert_feedback(*args):
            await self.feedback.record(dict(hotel_id=self.hotel, analysis_issue_id=prediction["id"],
                                            feedback_type="CORRECT"))
            return await original(*args)

        with patch.object(reporting, "analysis", insert_feedback):
            self.assertIsNone((await self.report()).selected.analysis.correction.percent)
        self.assertEqual((await self.report()).selected.analysis.correction.percent, 0)
