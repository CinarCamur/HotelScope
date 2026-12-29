"""Two real transactions contend for the same review. No timing assumptions for lock ordering."""

import asyncio
from unittest.mock import patch

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app import models as m
from app.business import analysis, intake, reconciliation
from app.business.analysis import AnalysisService, Dispatch
from app.business.analysis_contracts import Policy
from app.business.errors import AccessDenied, BusinessError, Conflict, NotFound
from app.business.mock_analysis import AC, LINEN, MockProvider, decisions, reasoning
from app.business.reconciliation import ReconciliationService
from tests.test_analysis import AnalysisFixture, identity, worker
from tests.test_analysis_recovery import Clock
from tests.test_intake import issue, writer
from tests.test_lifecycle import LifecycleFixture


class RaceTests(AnalysisFixture):
    async def race(self, module, *operations):
        barrier = asyncio.Barrier(len(operations))
        pids = set()
        original = module.lock_review

        async def synchronized(session, scope):
            pids.add(await session.scalar(sa.select(sa.func.pg_backend_pid())))
            await barrier.wait()
            return await original(session, scope)

        with patch.object(module, "lock_review", synchronized):
            async with asyncio.timeout(15):
                results = await asyncio.gather(*operations, return_exceptions=True)
        self.assertEqual(len(pids), len(operations))
        self.assertEqual(sum(isinstance(r, Conflict) for r in results), 1, results)
        return next(r for r in results if not isinstance(r, Conflict))

    async def test_concurrent_claim_and_delivery(self):
        service = worker()
        job = await self.race(analysis, service.claim(self.scope), service.claim(self.scope))
        self.assertIsInstance(job, Dispatch)
        status = await self.race(analysis, service.deliver(job, decisions()),
                                 service.deliver(job, decisions()))
        self.assertEqual(status, "COMPLETED")
        self.assertEqual(len((await self.view()).complaints), 1)

    async def test_competing_managers_cannot_both_split(self):
        other = self.member("HOTEL_MANAGER")
        self.db.commit()
        await self.analyze("ambiguous")
        view = await self.view()
        command = self.command(view)
        result = await self.race(
            reconciliation,
            self.service.reconcile(command | dict(additions=[issue(), issue()])),
            ReconciliationService(identity(other)).reconcile(command | dict(additions=[issue(), issue()])),
        )
        self.assertEqual(len(result), 2)
        self.assertEqual(len((await self.view()).complaints), 2)

    async def test_expiry_while_waiting_for_review_lock_and_recovery(self):
        service = worker(attempt_seconds=2, retry_delay=0)
        job = await service.claim(self.scope)
        self.db.execute(sa.select(m.Review).where(m.Review.id == job.scope.review_id).with_for_update())
        pid = self.db.scalar(sa.select(sa.func.pg_backend_pid()))
        task = asyncio.create_task(service.deliver(job, decisions()))
        try:
            async with asyncio.timeout(15):
                await LifecycleFixture.wait_for_blocked(self, pid)
                while self.db.scalar(sa.select(sa.func.clock_timestamp())) < job.expires_at:
                    await asyncio.sleep(0.02)
            self.db.commit()
            with self.assertRaises(Conflict):
                await task
        finally:
            self.db.rollback()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual((await self.view()).status, "PROCESSING")
        attempt = self.scope | dict(expected_attempt=1)
        self.assertEqual(await service.recover(attempt), "FAILED")
        new = await service.retry(attempt)
        with self.assertRaises(Conflict):
            await service.deliver(job, decisions())
        self.assertEqual(await service.dispatch(new), "COMPLETED")
        view = await self.view()
        self.assertEqual(view.steps[0]["error_code"], "EXPIRED")
        self.assertEqual(len(view.complaints), 1)

    async def test_scan_after_interruption_before_second_dispatch(self):
        service = worker(attempt_seconds=2, retry_delay=0)
        job = await service.claim(self.scope)
        second = await service.deliver(job, decisions("OTHER"))
        with self.assertRaises(Conflict):
            await service.deliver(job, decisions())
        site = dict(hotel_id=self.hotel)
        with patch.object(analysis, "func", Clock(job.expires_at)):
            self.assertEqual((await service.scan(site))[job.scope.review_id], "FAILED")
            view = await self.view()
            self.assertEqual([s["status"] for s in view.steps], ["COMPLETED", "FAILED"])
            self.assertEqual((await service.scan(site))[job.scope.review_id], "COMPLETED")
        with self.assertRaises(Conflict):
            await service.deliver(second, reasoning(AC))
        self.assertEqual(len((await self.view()).complaints), 1)

    async def test_provider_wait_allows_manual_writer_and_replay(self):
        entered, resume = asyncio.Event(), asyncio.Event()

        class Delayed(MockProvider):
            async def analyze(self, request):
                entered.set()
                await resume.wait()
                return decisions()

        service = AnalysisService(Delayed("single"), Policy())
        command = self.scope | dict(expected_complaint_ids=[], complaint=issue())
        async with asyncio.timeout(15), asyncio.TaskGroup() as group:
            task = group.create_task(service.dispatch(await service.claim(self.scope)))
            await entered.wait()
            first = await writer(self.manager).add_complaint(command)
            resume.set()
        self.assertEqual(task.result(), "NEEDS_REVIEW")
        self.assertEqual(first, await writer(self.manager).add_complaint(command))
        view = await self.view()
        self.assertEqual(len(view.complaints), 1)
        self.assertEqual(view.predictions[0]["disposition"], "PENDING")
        stale = self.command(view, dict(issue_id=view.predictions[0]["id"], disposition="MATCHED",
                                        complaint_id=first.complaint_id, reason="Same issue"))
        await writer(self.manager).add_complaint(self.scope | dict(
            expected_complaint_ids=[first.complaint_id], complaint=issue()))
        with self.assertRaises(Conflict):
            await self.service.reconcile(stale)

    async def test_membership_revoked_while_waiting(self):
        await self.analyze("ambiguous")
        command = self.command(await self.view(), outcome="NO_COMPLAINT")
        self.db.execute(sa.select(m.Hotel).where(m.Hotel.id == self.hotel).with_for_update())
        pid = self.db.scalar(sa.select(sa.func.pg_backend_pid()))
        task = asyncio.create_task(self.service.reconcile(command))
        try:
            async with asyncio.timeout(15):
                await LifecycleFixture.wait_for_blocked(self, pid)
            self.close_membership(self.manager)
            self.db.commit()
            with self.assertRaises(AccessDenied):
                await task
        finally:
            self.db.rollback()
            await asyncio.gather(task, return_exceptions=True)

    async def test_failure_after_writes_and_at_commit(self):
        service = worker()
        second = await service.deliver(await service.claim(self.scope), decisions("OTHER"))

        def fail_commit(session):
            session.execute(sa.text("SELECT 1 / 0"))

        for name in ("append_history", "notify_managers", "commit"):
            calls = []
            if name == "commit":
                sa.event.listen(Session, "before_commit", fail_commit)
                try:
                    with self.assertRaises(BusinessError):
                        await service.deliver(second, reasoning(AC, LINEN))
                finally:
                    sa.event.remove(Session, "before_commit", fail_commit)
            else:
                original = getattr(intake, name)

                async def fail_second(session, ticket, *args, **kwargs):
                    await original(session, ticket, *args, **kwargs)
                    calls.append(ticket.id)
                    if len(set(calls)) == 2:
                        await session.execute(sa.text("SELECT 1 / 0"))

                with patch.object(intake, name, fail_second), self.assertRaises(BusinessError):
                    await service.deliver(second, reasoning(AC, LINEN))
                self.assertEqual(len(set(calls)), 2)
            view = await self.view()
            self.assertEqual(view.status, "PROCESSING")
            self.assertFalse(view.complaints or view.predictions or view.history)
            self.assertEqual(view.steps[-1]["status"], "PROCESSING")
            self.assertIsNone(self.db.scalar(sa.select(m.Notification).where(
                m.Notification.hotel_id == self.hotel)))
        self.assertEqual(await service.deliver(second, reasoning(AC, LINEN)), "COMPLETED")

    async def test_nonlive_review_rejects_callback(self):
        service = worker()
        job = await service.claim(self.scope)
        review = self.db.get(m.Review, job.scope.review_id)
        review.deleted_at, review.deleted_by = self.db.scalar(sa.select(sa.func.clock_timestamp())), self.manager.id
        self.db.commit()
        with self.assertRaises(NotFound):
            await service.deliver(job, decisions())
