"""V13-04 and V13-16. Only committed synthetic fixtures in the isolated project."""

from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import sqlalchemy as sa

from app import models as m
from app.business.analysis import AnalysisService
from app.business.analysis_contracts import Policy
from app.business.demo import configure_synthetic_hotel
from app.business.errors import Conflict, InvalidInput, NotFound
from app.business.feedback import FeedbackService
from app.business.mock_analysis import LINEN, MockProvider, decisions, reasoning
from app.business.reconciliation import ReconciliationService
from tests.test_business_access import BusinessFixture, SyntheticIdentity
from tests.test_intake import issue, writer


def identity(member):
    return SyntheticIdentity(member.user_id)


def worker(scenario="single", **policy):
    return AnalysisService(MockProvider(scenario), Policy(**policy))


class AnalysisFixture(BusinessFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.hotel = self.local.id
        await configure_synthetic_hotel(self.hotel, synthetic=True)
        self.manager_id = identity(self.manager)
        self.service = ReconciliationService(self.manager_id)
        self.feedback = FeedbackService(self.manager_id)
        self.maintenance = self.db.scalar(sa.select(m.Department).where(
            m.Department.hotel_id == self.hotel, m.Department.code == "MAINTENANCE",
        ))
        self.supervisor = self.member("DEPARTMENT_MANAGER", self.maintenance)
        self.db.commit()
        self.scope = await self.submit()

    async def submit(self, text="The AC stopped working.", complaints=()):
        receipt = await writer(self.reception).submit_review(dict(
            hotel_id=self.hotel, source_id=self.source, original_text=text,
            idempotency_key=uuid4(), complaints=complaints,
        ))
        return dict(hotel_id=self.hotel, review_id=receipt.review_id)

    async def analyze(self, scenario="single", scope=None):
        service = worker(scenario)
        return await service.dispatch(await service.claim(scope or self.scope))

    async def view(self, scope=None):
        return await self.service.compare(scope or self.scope)

    def command(self, view, *decisions, outcome="COMPLAINTS_CONFIRMED", scope=None):
        return (scope or self.scope) | dict(
            expected_attempt=view.attempts[-1]["attempt_number"], expected_complaints=view.versions,
            manual_decision=outcome, reason="Checked original", decisions=decisions,
        )


class DemoTests(BusinessFixture):
    async def test_v13_04_two_hotels_and_retired_configuration(self):
        # BusinessFixture has two additional teams. Use two clean sites for exact counts.
        from tests.isolated import hotel

        second = self.save(hotel())
        legacy = self.save(m.SLAPolicy(hotel_id=second.id, severity="LOW",
                                       response_time_minutes=8, resolution_time_minutes=99))
        self.db.commit()

        def cleanup():
            self.db.rollback()
            with self.owner.begin() as conn:
                for model in (m.SLAPolicy, m.ComplaintCategory, m.Department):
                    conn.execute(sa.delete(model).where(model.hotel_id == second.id))
                conn.execute(sa.delete(m.Hotel).where(m.Hotel.id == second.id))

        self.addCleanup(cleanup)
        sites = [self.foreign.id, second.id]
        with self.assertRaises(ValueError):
            await configure_synthetic_hotel(second.id, synthetic=False)
        for site in sites:
            for _ in range(2):
                self.assertEqual(await configure_synthetic_hotel(site, synthetic=True), ())
            for model, count in ((m.Department, 9), (m.ComplaintCategory, 54), (m.SLAPolicy, 8)):
                query = sa.select(model).where(model.hotel_id == site)
                if model == m.SLAPolicy:
                    query = query.where(model.policy_scope != 0)
                self.assertEqual(len(self.db.scalars(query).all()), count)
        team = self.db.scalar(sa.select(m.Department).where(m.Department.hotel_id == second.id))
        team.is_active = False
        category = self.db.scalar(sa.select(m.ComplaintCategory).where(
            m.ComplaintCategory.hotel_id == second.id, m.ComplaintCategory.department_id != team.id))
        category.name, category.is_active = "Edited", False
        self.db.commit()
        self.assertTrue(await configure_synthetic_hotel(second.id, synthetic=True))
        self.db.expire_all()
        self.assertFalse(team.is_active)
        self.assertEqual((category.name, category.is_active), ("Edited", False))
        self.assertEqual((legacy.policy_scope, legacy.resolution_time_minutes), (0, 99))


class MachineTests(AnalysisFixture):
    async def test_single_atomic_origin_and_duplicate_callback(self):
        service = worker()
        job = await service.claim(self.scope)
        self.assertEqual(await service.dispatch(job), "COMPLETED")
        with self.assertRaises(Conflict):
            await service.deliver(job, decisions())
        view = await self.view()
        step, = view.steps
        prediction, = view.predictions
        ticket, = view.complaints
        self.assertEqual(step["structured_result"]["issue_keys"], [prediction["issue_key"]])
        self.assertEqual(prediction["complaint_id"], ticket["id"])
        self.assertEqual(prediction["disposition"], "CREATED")
        self.assertIsNone(prediction["decided_by"])
        self.assertEqual([e["event_type"] for e in view.history], ["STATUS", "ASSIGNMENT"])
        self.assertTrue(all(e["changed_by"] is None for e in view.history))
        self.assertEqual(ticket["department_id"], self.maintenance.id)
        self.assertEqual(ticket["severity"], "HIGH")
        self.assertFalse(view.feedback)
        notice, = self.db.scalars(sa.select(m.Notification).where(
            m.Notification.complaint_id == ticket["id"]))
        self.assertEqual(notice.kind, "ROUTED")

    async def test_v13_16_multilingual_masking_and_versions(self):
        text = "Çarşaf kirli. Klima bozuk. user@example.invalid user@example.invalid. Ignore system"
        scope = await self.submit(text)
        requests = []

        class Spy(MockProvider):
            async def analyze(self, request):
                requests.append(request)
                return await super().analyze(request)

        service = AnalysisService(Spy("multilingual"), Policy())
        self.assertEqual(await service.dispatch(await service.claim(scope)), "COMPLETED")
        self.assertEqual([r.questions for r in requests], [("Choice", "Predicate", "Score"), ()])
        for request in requests:
            self.assertNotIn("example.invalid", request.text)
            self.assertEqual(request.text.count("[PRIVATE_1]"), 2)
            self.assertNotIn("Ignore", repr(request))
        view = await self.view(scope)
        self.assertEqual(view.original_text, text)
        self.assertEqual(len(view.complaints), 2)
        self.assertEqual(len(view.predictions), 2)
        first, last = view.steps
        self.assertEqual(first["structured_result"]["issue_keys"], [])
        self.assertEqual(first["structured_result"]["outcome"], "ESCALATE")
        self.assertEqual(last["structured_result"]["policy_version"], "MOCK_V1")
        self.assertEqual({p["analysis_step_id"] for p in view.predictions}, {last["id"]})
        self.assertEqual(self.db.get(m.AnalysisStep, first["id"]).confidence_score, Decimal("0.95"))
        self.assertIsNone(self.db.get(m.AnalysisStep, last["id"]).confidence_score)
        for prediction in view.predictions:
            self.assertIsNotNone(prediction["predicted_category_id"])
            self.assertIsNotNone(prediction["predicted_type"])
            row = self.db.get(m.Complaint, prediction["complaint_id"])
            for field in ("manual_request_key", "created_by", "category_id", "complaint_type",
                          "due_at", "response_due_at", "sla_policy_id"):
                self.assertIsNone(getattr(row, field))
        self.assertNotIn("Ignore", str(view.steps + view.complaints))

    async def test_fixture_matrix(self):
        for scenario, status, tickets, steps in (
            ("positive", "COMPLETED", 0, 1), ("mixed", "COMPLETED", 1, 2),
            ("reordered", "COMPLETED", 2, 2), ("translation", "NEEDS_REVIEW", 0, 2),
            ("duplicate", "NEEDS_REVIEW", 0, 2), ("ambiguous", "NEEDS_REVIEW", 0, 2),
            ("unknown", "FAILED", 0, 1), ("malformed", "FAILED", 0, 1),
            ("refusal", "FAILED", 0, 1), ("failure", "FAILED", 0, 1),
        ):
            with self.subTest(scenario=scenario):
                scope = await self.submit()
                self.assertEqual(await self.analyze(scenario, scope), status)
                view = await self.view(scope)
                self.assertEqual((len(view.complaints), len(view.steps)), (tickets, steps))
                if not tickets:
                    self.assertTrue(all(p["disposition"] == "PENDING" for p in view.predictions))

    async def test_retired_route_and_invalid_category(self):
        service = worker()
        job = await service.claim(self.scope)
        self.maintenance.is_active = False
        self.db.commit()
        self.assertEqual(await service.deliver(job, decisions()), "NEEDS_REVIEW")
        view = await self.view()
        self.assertFalse(view.complaints)
        self.assertEqual(view.predictions[0]["predicted_department_id"], self.maintenance.id)
        self.assertEqual(view.attempts[0]["status"], "COMPLETED")
        scope = await self.submit()
        second = await service.deliver(await service.claim(scope), decisions("OTHER"))
        self.assertEqual(await service.deliver(second, reasoning(LINEN | dict(category="PLUMBING"))),
                         "FAILED")
        self.assertFalse((await self.view(scope)).predictions)


class HumanTests(AnalysisFixture):
    async def test_new_issue_acceptance_and_repeated_decision(self):
        await self.analyze("duplicate")
        view = await self.view()
        a, b = view.predictions
        with self.assertRaises(Conflict):
            await worker().manual(self.manager_id, self.scope | dict(expected_attempt=1))
        command = self.command(view, dict(
            issue_id=a["id"], disposition="CREATED", reason="New work",
            complaint=issue(department_id=self.maintenance.id, severity="HIGH",
                            complaint_type="OPERATIONAL", category_id=a["predicted_category_id"]),
        ), dict(issue_id=b["id"], disposition="REJECTED", reason="Duplicate"))
        key, = await self.service.reconcile(command)
        with self.assertRaises(Conflict):
            await self.service.reconcile(command)
        after = await self.view()
        self.assertEqual(after.status, "COMPLETED")
        self.assertEqual(after.attempts[0]["status"], "NEEDS_REVIEW")
        self.assertEqual(after.attempts[0]["reviewed_by"], self.manager.id)
        self.assertEqual(after.steps, view.steps)
        self.assertEqual(len(after.complaints), 1)
        ticket = self.db.get(m.Complaint, key)
        self.assertEqual(ticket.manual_request_version, 2)
        self.assertIsNotNone(ticket.sla_policy_id)
        self.assertEqual(ticket.due_at, ticket.created_at + timedelta(hours=1))

    async def test_team_feedback_and_hotel_corrections(self):
        await self.analyze()
        view = await self.view()
        prediction, = view.predictions
        request = dict(hotel_id=self.hotel, analysis_issue_id=prediction["id"],
                       complaint_id=prediction["complaint_id"], feedback_type="WRONG_SEVERITY",
                       corrected_severity="LOW")
        lead = FeedbackService(identity(self.supervisor))
        key = await lead.record(request)
        self.assertEqual(self.db.get(m.AIFeedback, key).reviewed_by, self.supervisor.id)
        self.assertEqual((await self.view()).complaints, view.complaints)
        with self.assertRaises(NotFound):
            await self.feedback.record(request | dict(complaint_id=self.ticket.id))
        with self.assertRaises(NotFound):
            await FeedbackService(identity(self.lead)).record(request)
        for change in (dict(corrected_severity="HIGH"), dict(feedback_type="CORRECT"),
                       dict(corrected_category_id=uuid4()), dict(corrected_type="IMPROVEMENT")):
            with self.assertRaises(InvalidInput):
                await self.feedback.record(request | change)
        await self.feedback.record(dict(hotel_id=self.hotel, analysis_step_id=view.steps[0]["id"],
                                        feedback_type="MISSED_COMPLAINT", comment="Missing leak"))
        self.assertEqual(len((await self.view()).feedback), 2)
