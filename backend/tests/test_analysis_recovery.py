"""Guarded retries, human decisions and longitudinal evidence."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa

from app import models as m
from app.business import analysis
from app.business.analysis import AnalysisService
from app.business.analysis_contracts import Policy
from app.business.errors import AccessDenied, Conflict, InvalidInput, NotFound
from app.business.feedback import FeedbackService
from app.business.mock_analysis import AC, LEAK, LINEN, MockProvider, decisions, reasoning
from app.business.reconciliation import ReconciliationService
from app.business.work import WorkService
from tests.test_analysis import AnalysisFixture, identity, worker
from tests.test_intake import issue


class Clock:
    def __init__(self, instant):
        self.instant = instant

    def clock_timestamp(self):
        return sa.literal(self.instant)

    def __getattr__(self, key):
        return getattr(sa.func, key)


class RecoveryTests(AnalysisFixture):
    async def test_unsupported_language_and_prior_step_feedback_require_comparison(self):
        await self.analyze("positive")
        view = await self.view()
        await self.feedback.record(dict(
            hotel_id=self.hotel, analysis_step_id=view.steps[0]["id"],
            feedback_type="MISSED_COMPLAINT", comment="Manager flagged issue",
        ))
        service = worker()
        job = await service.manual(self.manager_id, self.scope | dict(expected_attempt=1))
        self.assertEqual(await service.dispatch(job), "NEEDS_REVIEW")
        self.assertFalse((await self.view()).complaints)
        self.local.working_language = "tr"
        self.db.commit()
        scope = await self.submit("Klima bozuk")
        self.assertEqual(await self.analyze("single", scope), "NEEDS_REVIEW")
        view = await self.view(scope)
        self.assertIn("LANGUAGE_REVIEW", view.steps[0]["structured_result"]["reason_codes"])
        self.assertFalse(view.complaints)

    async def test_history_only_change_invalidates_pending_comparison(self):
        scope = await self.submit(complaints=[issue(department_id=self.maintenance.id)])
        await self.analyze("positive", scope)
        before = await self.view(scope)
        ticket, = before.complaints
        await WorkService(identity(self.supervisor)).request_transfer(dict(
            hotel_id=self.hotel, complaint_id=ticket["id"], department_id=self.team.id,
            reason="Check ownership", expected_event_number=2,
        ))
        with self.assertRaises(Conflict):
            await self.service.reconcile(self.command(before, scope=scope))

    async def test_final_update_expiry_rolls_back_all_machine_writes(self):
        service = worker()
        job = await service.claim(self.scope)
        original = analysis._open_ticket
        clock = Clock(job.expires_at - timedelta(seconds=1))

        async def delayed(*args):
            ticket = await original(*args)
            clock.instant = job.expires_at
            return ticket

        with patch.object(analysis, "func", clock), patch.object(analysis, "_open_ticket", delayed):
            with self.assertRaises(Conflict):
                await service.deliver(job, decisions())
        view = await self.view()
        self.assertEqual(view.status, "PROCESSING")
        self.assertFalse(view.predictions or view.complaints)

    async def test_interruption_before_dispatch_and_retry_budget(self):
        service = worker("timeout", retry_delay=3, retry_limit=1)
        clock = Clock(self.db.scalar(sa.select(sa.func.clock_timestamp())))
        attempt = self.scope | dict(expected_attempt=1)
        with patch.object(analysis, "func", clock):
            job = await service.claim(self.scope)
            clock.instant = job.expires_at - timedelta(microseconds=1)
            with self.assertRaises(Conflict):
                await service.recover(attempt)
            clock.instant = job.expires_at
            with self.assertRaises(Conflict):
                await service.deliver(job, decisions())
            await service.recover(attempt)
            with self.assertRaises(Conflict):
                await service.manual(self.manager_id, attempt)
            with self.assertRaises(Conflict):
                await service.retry(attempt)
            clock.instant += timedelta(seconds=3)
            retry = await service.retry(attempt)
            self.assertEqual(await service.dispatch(retry), "FAILED")
            second = self.scope | dict(expected_attempt=2)
            clock.instant += timedelta(minutes=1)
            with self.assertRaises(Conflict):
                await service.retry(second)
            with self.assertRaises(Conflict):
                await service.manual(self.manager_id, attempt)
            restart = await service.manual(self.manager_id, second)
            self.assertEqual(await service.dispatch(restart), "FAILED")
            clock.instant += timedelta(seconds=3)
            final = await service.retry(self.scope | dict(expected_attempt=3))
            self.assertEqual(await service.deliver(final, decisions("NO_COMPLAINT")), "COMPLETED")
        view = await self.view()
        self.assertEqual([a["trigger_type"] for a in view.attempts],
                         ["AUTOMATIC", "RETRY", "MANUAL", "RETRY"])
        self.assertEqual(view.attempts[2]["triggered_by"], self.manager.id)
        self.assertEqual([a["error_code"] for a in view.attempts],
                         ["EXPIRED", "TIMEOUT", "TIMEOUT", None])
        self.assertFalse(view.complaints)

    async def test_timeout_second_step_and_no_sensitive_failure_details(self):
        class Fault(MockProvider):
            async def analyze(self, request):
                if request.questions:
                    return decisions("OTHER")
                raise RuntimeError("private@example.invalid")

        for provider, code in ((Fault("multiple"), "UNAVAILABLE"),
                               (MockProvider("malformed", fault_step=2), "INVALID_RESULT"),
                               (MockProvider("delayed", delay_seconds=2), "TIMEOUT")):
            scope = await self.submit()
            service = AnalysisService(provider, Policy(call_seconds=1))
            self.assertEqual(await service.dispatch(await service.claim(scope)), "FAILED")
            view = await self.view(scope)
            self.assertEqual(view.steps[-1]["error_code"], code)
            self.assertNotIn("private@", str(view.steps + view.attempts))
            self.assertFalse(view.predictions or view.complaints)
            if code != "TIMEOUT":
                self.assertEqual(view.steps[0]["status"], "COMPLETED")

    async def test_no_complaint_and_failed_analysis_with_existing_intake(self):
        for scenario, status in (("positive", "NEEDS_REVIEW"), ("failure", "FAILED")):
            scope = await self.submit(complaints=[issue()])
            self.assertEqual(await self.analyze(scenario, scope), status)
            view = await self.view(scope)
            with self.assertRaises(InvalidInput):
                await self.service.reconcile(self.command(view, scope=scope, outcome="NO_COMPLAINT"))
            await self.service.reconcile(self.command(view, scope=scope))
            after = await self.view(scope)
            self.assertEqual(after.status, "COMPLETED")
            self.assertEqual(view.steps, after.steps)
            self.assertEqual(view.complaints, after.complaints)
            with self.assertRaises(Conflict):
                await worker(retry_delay=0).retry(scope | dict(expected_attempt=1))

    async def test_previously_rejected_and_unticketed_feedback(self):
        await self.analyze("duplicate")
        view = await self.view()
        for prediction in view.predictions:
            await self.feedback.record(dict(
                hotel_id=self.hotel, analysis_issue_id=prediction["id"], feedback_type="FALSE_POSITIVE",
            ))
        await self.service.reconcile(self.command(view, *(
            dict(issue_id=p["id"], disposition="REJECTED", reason="False positive")
            for p in view.predictions
        ), outcome="NO_COMPLAINT"))
        service = worker()
        job = await service.manual(self.manager_id, self.scope | dict(expected_attempt=1))
        self.assertEqual(await service.dispatch(job), "NEEDS_REVIEW")
        after = await self.view()
        self.assertFalse(after.complaints)
        self.assertEqual(len(after.feedback), 2)
        self.assertCountEqual([p["disposition"] for p in after.predictions],
                              ["REJECTED", "REJECTED", "PENDING"])

    async def test_resolved_cancelled_and_hidden_each_block_automatic_creation(self):
        for status in ("RESOLVED", "CANCELLED", "HIDDEN"):
            scope = await self.submit(complaints=[issue()])
            ticket = self.db.scalar(sa.select(m.Complaint).where(m.Complaint.review_id == scope["review_id"]))
            now = self.db.scalar(sa.select(sa.func.clock_timestamp()))
            if status == "HIDDEN":
                ticket.deleted_at, ticket.deleted_by = now, self.manager.id
            else:
                ticket.status = status
                if status == "RESOLVED":
                    ticket.resolved_at = now
            self.db.commit()
            before = await self.view(scope)
            self.assertEqual(await self.analyze("single", scope), "NEEDS_REVIEW")
            view = await self.view(scope)
            self.assertEqual(view.complaints, before.complaints)
            decision = dict(issue_id=view.predictions[0]["id"], reason="Compared")
            if status == "RESOLVED":
                decision.update(disposition="MATCHED", complaint_id=ticket.id)
                outcome = "COMPLAINTS_CONFIRMED"
            else:
                decision.update(disposition="REJECTED")
                outcome = "NO_COMPLAINT"
            await self.service.reconcile(self.command(view, decision, scope=scope, outcome=outcome))
            self.assertEqual((await self.view(scope)).complaints, before.complaints)

    async def test_reordered_and_duplicate_matches_preserve_correction_and_sla(self):
        await self.analyze("multiple")
        original = await self.view()
        by_department = {p["predicted_department_id"]: p for p in original.predictions}
        ac = by_department[self.maintenance.id]
        linen, = [p for p in original.predictions if p != ac]
        await WorkService(self.manager_id).classify(dict(
            hotel_id=self.hotel, complaint_id=ac["complaint_id"], expected_event_number=2,
            severity="LOW", category_id=ac["predicted_category_id"], complaint_type="OPERATIONAL",
            reason="Manager inspected", classification_issue_id=ac["id"], confirm=True,
        ))
        before = await self.view()
        row = self.db.get(m.Complaint, ac["complaint_id"])
        self.assertEqual(row.due_at, row.created_at + timedelta(days=1))
        service = worker()
        first = await service.manual(self.manager_id, self.scope | dict(expected_attempt=1))
        second = await service.deliver(first, decisions("OTHER"))
        result = await service.deliver(second, reasoning(AC, LINEN, AC, LEAK))
        self.assertEqual(result, "NEEDS_REVIEW")
        view = await self.view()
        current = {p["issue_key"]: p for p in view.predictions if p["disposition"] == "PENDING"}
        keys = view.steps[-1]["structured_result"]["issue_keys"]
        choices = [dict(issue_id=current[key]["id"], disposition="MATCHED", reason="Manager checked",
                        complaint_id=target["complaint_id"])
                   for key, target in zip(keys, (ac, linen, ac))]
        choices.append(dict(issue_id=current[keys[-1]]["id"], disposition="CREATED", reason="New",
                            complaint=issue(title="Shower leak", department_id=self.maintenance.id)))
        with self.assertRaises(Conflict):
            await self.service.reconcile(self.command(view, *choices[:-1]))
        await self.service.reconcile(self.command(view, *choices))
        after = await self.view()
        self.assertEqual(len(after.complaints), 3)
        for old in before.complaints:
            self.assertIn(old, after.complaints)
        for prediction in original.predictions:
            self.assertIn(prediction, after.predictions)
        self.assertEqual(sum(p["disposition"] == "MATCHED" for p in after.predictions), 3)
        self.db.refresh(row)
        self.assertEqual(row.due_at, row.created_at + timedelta(days=1))

    async def test_authorization_and_evidence_relationships(self):
        await self.analyze("multiple")
        view = await self.view()
        a, b = view.predictions
        request = dict(hotel_id=self.hotel, analysis_issue_id=a["id"], feedback_type="CORRECT")
        for member in (self.reception, self.staff, self.lead, self.visitor):
            actor = identity(member)
            with self.assertRaises(AccessDenied):
                await ReconciliationService(actor).compare(self.scope)
            with self.assertRaises(AccessDenied):
                await worker().manual(actor, self.scope | dict(expected_attempt=1))
            with self.assertRaises(AccessDenied):
                await FeedbackService(actor).record(request)
        with self.assertRaises(NotFound):
            await self.feedback.record(request | dict(complaint_id=b["complaint_id"]))
        with self.assertRaises(NotFound):
            await self.feedback.record(request | dict(analysis_step_id=view.steps[0]["id"]))
        with self.assertRaises(NotFound):
            await FeedbackService(identity(self.visitor)).record(request | dict(hotel_id=self.foreign.id))
        with self.assertRaises(InvalidInput):
            await self.feedback.record(request | dict(feedback_type="WRONG_DEPARTMENT",
                                                      corrected_department_id=uuid4()))
        await self.feedback.record(request | dict(feedback_type="WRONG_DEPARTMENT",
                                                  corrected_department_id=self.team.id))
        self.assertEqual((await self.view()).complaints, view.complaints)
