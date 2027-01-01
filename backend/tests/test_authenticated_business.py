"""Authenticated service calls on the released, disposable PostgreSQL 17 project."""

import asyncio
import secrets
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch
from uuid import UUID, uuid4

import psycopg
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app import models as m
from app.authentication import passwords, sessions
from app.authentication.credentials import InvalidCredentials, VerifiedCredential
from app.authentication.passwords import CredentialsUnavailable
from app.business import reporting, sla_evaluator, work
from app.business.access import AccessService
from app.business.deactivation import DeactivationService
from app.business.demo import configure_synthetic_hotel
from app.business.discussion import DiscussionService
from app.business.errors import AccessDenied, BusinessError, Conflict, InvalidInput, NotFound
from app.business.feedback import FeedbackService
from app.business.inbox import InboxService
from app.business.intake import IntakeService
from app.business.lifecycle import LifecycleService
from app.business.queues import QueueService
from app.business.reconciliation import ReconciliationService
from app.business.reporting import ReportService
from app.business.sessions import business_engine
from app.business.sla_policies import PolicyService
from app.business.work import WorkService
from tests.isolated import check_server, check_url, user
from tests.test_analysis import worker
from tests.test_business_access import HotelFixture, SyntheticIdentity
from tests.test_intake import issue


@contextmanager
def statements():
    """Record only statement shapes, transaction objects and PostgreSQL backend IDs."""
    observed = []

    def record(conn, cursor, sql, *args):
        observed.append((conn.connection.driver_connection.info.backend_pid,
                         conn.get_transaction(), sql.strip()))

    engine = business_engine.sync_engine
    sa.event.listen(engine, "before_cursor_execute", record)
    try:
        yield observed
    finally:
        sa.event.remove(engine, "before_cursor_execute", record)


class AuthenticatedFixture(HotelFixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.password = secrets.token_urlsafe()
        cls.verifier = passwords._HASHER.hash(cls.password)

    async def asyncSetUp(self):
        await self.prepare_hotels()
        self.auth = await self.enterAsyncContext(sessions.session_service())
        self.auth_engine = self.auth._sessions.kw["bind"]
        check_url(self.auth_engine.url, "hotelscope_auth")
        async with self.auth_engine.connect() as conn:
            await conn.run_sync(check_server, "hotelscope_auth")
        self.team = self.department("LINEN")
        self.other = self.department("REPAIRS")
        self.manager = self.member("HOTEL_MANAGER")
        self.lead = self.member("DEPARTMENT_MANAGER", self.team)
        self.staff = self.member("STAFF", self.team)
        self.reception = self.member("RECEPTIONIST", self.team)
        self.db.commit()
        self.identity, self.secret = await self.login(self.manager)
        self.site = dict(hotel_id=self.local.id)
        self.data = self.site | dict(idempotency_key=uuid4(), source_id=self.source,
                                     original_text="Synthetic", complaints=[issue(department_id=self.team.id)])
        receipt = await IntakeService(self.identity).submit_review(self.data)
        self.review = self.site | dict(review_id=receipt.review_id)
        self.ticket = self.site | dict(complaint_id=receipt.complaints[0].complaint_id)
        self.change = self.ticket | dict(expected_event_number=2, reason="Checked")
        self.assign = self.change | dict(assigned_to=self.staff.id)

    async def asyncTearDown(self):
        self.assertEqual(business_engine.pool.checkedout(), 0)
        self.assertEqual(self.auth_engine.pool.checkedout(), 0)

    def assert_clean_business_error(self, error, message):
        self.assertIs(type(error), BusinessError)
        self.assertEqual(error.args, (message,))
        self.assertEqual(str(error), message)
        self.assertEqual(repr(error), repr(BusinessError(message)))
        self.assertFalse(vars(error))
        self.assertIsNone(error.__cause__)
        self.assertTrue(error.__context__ is None, "Terminal error retained driver context")

    async def login(self, member, previous=None):
        subject = member.user_id
        if subject in self.users:
            # Retain accounts referenced by immutable login evidence until project teardown.
            self.users.remove(subject)
            self.db.execute(sa.update(m.User).where(m.User.id == subject).values(
                activated_at=sa.func.clock_timestamp(), password_hash=self.verifier,
            ))
            self.db.commit()
        with self.owner.connect() as conn:
            address = conn.scalar(sa.select(m.User.email).where(m.User.id == subject))
        issued = await self.auth.login(email=address, password=self.password, previous_secret=previous)
        secret = issued.take_secret_for_transport()
        restored = await self.auth.lookup(secret)
        self.assertEqual(restored, issued.identity)
        return restored, secret

    def evidence(self, *extra):
        with self.owner.connect() as conn:
            return [conn.execute(sa.select(model.__table__).where(
                model.hotel_id == self.local.id,
            ).order_by(model.id)).all() for model in (
                m.Review, m.Complaint, m.ComplaintHistory, m.ComplaintAssignmentHistory,
                m.Notification, m.ComplaintComment, m.ComplaintMention, *extra,
            )]

    def activity(self, identity=None):
        with self.owner.connect() as conn:
            return conn.exec_driver_sql(
                "SELECT last_seen_at, idle_expires_at FROM auth_sessions WHERE id=%s",
                ((identity or self.identity)._session_id,),
            ).one()

    @asynccontextmanager
    async def blocked(self, operation, *, row=None):
        model, key = row or (m.Review, self.review["review_id"])
        blocker = self.db.scalar(sa.select(sa.func.pg_backend_pid()).select_from(model)
                                 .where(model.id == key).with_for_update())
        async with self.wait_for_blocker(operation, blocker) as waiting:
            yield waiting

    @asynccontextmanager
    async def wait_for_blocker(self, operation, blocker):
        task = asyncio.create_task(operation)
        try:
            async with asyncio.timeout(10):
                while not (pid := self.db.scalar(sa.text(
                    "SELECT pid FROM pg_locks WHERE NOT granted AND :blocker = ANY(pg_blocking_pids(pid))"
                ), {"blocker": blocker})):
                    if task.done():
                        await task
                        self.fail("Operation finished without waiting")
                    await asyncio.sleep(0.01)
                yield task, pid
                self.db.commit()
        finally:
            self.db.rollback()
            await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 10)


class TransactionTests(AuthenticatedFixture):
    async def test_revoked_during_review_wait_rechecked_before_any_dml(self):
        """HS44C-R09. Observe the same waiting application backend and transaction."""
        before = self.evidence()
        with statements() as trace:
            async with self.blocked(WorkService(self.identity).assign(self.assign)) as (task, pid):
                self.assertIn("FOR UPDATE OF reviews", trace[-1][2])
                self.assertTrue(any("auth_session_valid" in sql for _, _, sql in trace))
                self.assertTrue(any("FROM hotel_memberships" in sql for _, _, sql in trace))
                await self.auth.logout(self.secret)
                self.assertIsNone(await self.auth.lookup(self.secret))
                split = len(trace)
            with self.assertRaises(InvalidCredentials):
                await task
        self.assertEqual({p for p, _, _ in trace}, {pid})
        self.assertEqual(len({tx for _, tx, _ in trace}), 1)
        self.assertTrue(any("auth_session_valid" in sql for _, _, sql in trace[split:]))
        self.assertFalse(any(sql.startswith(("INSERT", "DELETE", "UPDATE")) for _, _, sql in trace))
        self.assertEqual(before, self.evidence())

    async def test_aborted_attempt_rechecks_session_and_replacement_role(self):
        """HS44C-R09. A separate SQL statement raises 40001 after flush, before COMMIT."""
        before = self.evidence()
        resolve = work.resolve_actor
        attempts = []

        def abort(session):
            if len(attempts) == 1 and session is attempts[0].sync_session:
                session.execute(sa.text("DO $$ BEGIN RAISE SQLSTATE '40001'; END $$"))

        async def change_role(session, *args):
            attempts.append(session)
            if len(attempts) == 2:
                self.close_membership(self.manager)
                self.member("STAFF", self.team, user_id=self.manager.user_id)
                self.db.commit()
            return await resolve(session, *args)

        sa.event.listen(Session, "before_commit", abort)
        try:
            with statements() as trace, patch.object(work, "resolve_actor", change_role):
                with self.assertRaises(AccessDenied):
                    await WorkService(self.identity).assign(self.assign)
        finally:
            sa.event.remove(Session, "before_commit", abort)
        self.assertEqual(len(set(attempts)), 2)
        transactions = {tx for _, tx, _ in trace}
        self.assertEqual(len(transactions), 2)
        for tx in transactions:
            sql = [s for _, t, s in trace if t is tx]
            self.assertIn("auth_session_valid", sql[0])
            self.assertTrue(any("FROM hotel_memberships" in s and "roles.code" in s for s in sql))
        self.assertTrue(any("INSERT INTO notifications" in s for _, _, s in trace))
        self.assertEqual(before, self.evidence())

    async def test_revocation_between_retry_attempts(self):
        before = self.evidence()
        original = work.resolve_actor
        calls = 0

        async def abort(session, *args):
            nonlocal calls
            calls += 1
            if calls == 2:
                await self.auth.logout(self.secret)
            actor = await original(session, *args)
            if calls == 1:
                await session.execute(sa.text("DO $$ BEGIN RAISE SQLSTATE '40P01'; END $$"))
            return actor

        with patch.object(work, "resolve_actor", abort), self.assertRaises(InvalidCredentials):
            await WorkService(self.identity).assign(self.assign)
        self.assertEqual(calls, 2)
        self.assertEqual(before, self.evidence())

    async def test_exhausted_session_validation_retries_discard_driver_details(self):
        identity = self.identity
        commands = (
            (DiscussionService(identity).add, self.ticket | dict(content="Rollback"), "Update failed"),
            (WorkService(identity).assign, self.assign, "Complaint update failed"),
            (LifecycleService(identity).start, self.ticket | dict(expected_event_number=2),
             "Lifecycle update failed"),
            (DeactivationService(identity).deactivate_membership,
             self.site | dict(membership_id=self.staff.id, reason="Departure"), "Eligibility update failed"),
            (PolicyService(identity).replace, self.site | dict(
                severity="LOW", complaint_type="OPERATIONAL", expected_policy_id=None,
                response_time_minutes=10, resolution_time_minutes=60,
            ), "Policy update failed"),
            (IntakeService(identity).submit_review, self.data | dict(
                idempotency_key=uuid4(), complaints=[issue(department_id=self.team.id)],
            ), "Intake persistence failed"),
        )
        for driver_error in (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected):
            for method, data, message in commands:
                with self.subTest(method=method.__qualname__, sqlstate=driver_error.sqlstate):
                    await self._exhaust_validation(method, data, message, driver_error)

    async def _exhaust_validation(self, method, data, message, driver_error):
        """Inject a psycopg abort at the real post-flush query, preserving SQLAlchemy's wrapping."""
        before = self.evidence(m.HotelMembership, m.SLAPolicy)
        written = set()
        failures = []

        def abort(conn, cursor, sql, params, *args):
            tx = conn.get_transaction()
            if sql.startswith(("INSERT", "UPDATE", "DELETE")):
                written.add(tx)
            if tx in written and "auth_session_valid" in sql:
                raise driver_error("Synthetic validation abort")

        def observe(context):
            # Check the input to the retry handler without retaining the exception or parameters.
            error = context.sqlalchemy_exception
            failures.append((error.orig.sqlstate, self.identity._session_id in error.params.values(),
                             self.identity.current_user_id() in error.params.values()))

        engine = business_engine.sync_engine
        sa.event.listen(engine, "after_cursor_execute", abort)
        sa.event.listen(engine, "handle_error", observe)
        try:
            with statements() as trace, self.assertRaises(BusinessError) as failure:
                await method(data)
        finally:
            sa.event.remove(engine, "handle_error", observe)
            sa.event.remove(engine, "after_cursor_execute", abort)

        self.assertEqual(failures, [(driver_error.sqlstate, True, True)] * 3)
        self.assertEqual(len(written), 3)
        self.assertEqual({tx for _, tx, _ in trace}, written)
        for tx in written:
            sql = [s for _, t, s in trace if t is tx]
            self.assertIn("auth_session_valid", sql[0])
            self.assertTrue(any("FROM hotel_memberships" in s and "roles.code" in s for s in sql))
            self.assertIn("auth_session_valid", sql[-1])
            self.assertFalse(tx.is_active)
        self.assertEqual(business_engine.pool.checkedout(), 0)
        self.assertEqual(before, self.evidence(m.HotelMembership, m.SLAPolicy))
        self.assert_clean_business_error(failure.exception, message)

    async def test_idle_expiry_while_blocked(self):
        secret, digest = sessions._generate()
        with self.owner.begin() as conn:
            deadline = conn.exec_driver_sql("""
                INSERT INTO auth_sessions(id,user_id,token_digest,created_at,last_seen_at,
                                          idle_expires_at,absolute_expires_at)
                VALUES (gen_random_uuid(),%s,%s,now(),now(),now()+interval '2 seconds',
                        now()+interval '8 hours') RETURNING idle_expires_at
            """, (self.manager.user_id, digest)).scalar_one()
        identity = await self.auth.lookup(secret.get_secret_value())
        before = self.evidence()
        async with self.blocked(WorkService(identity).assign(self.assign)) as (task, _):
            while self.db.scalar(sa.select(sa.func.clock_timestamp())) < deadline:
                await asyncio.sleep(0.02)
        with self.assertRaises(InvalidCredentials):
            await task
        self.assertEqual(before, self.evidence())

    async def test_replacement_during_pending_inbox_update(self):
        lead, secret = await self.login(self.lead)
        inbox = InboxService(lead)
        notice, = (await inbox.inbox(self.site)).items
        data = self.site | dict(notification_id=notice.notification_id)
        async with self.blocked(inbox.mark_read(data)) as (task, _):
            replacement, _ = await self.login(self.lead, secret)
            self.assertIsNone(await self.auth.lookup(secret))
            self.assertFalse(task.done())
        with self.assertRaises(InvalidCredentials):
            await task
        self.assertIsNone((await InboxService(replacement).detail(data)).read_at)

    async def test_logout_all_while_another_device_waits(self):
        other, _ = await self.login(self.manager)
        before = self.evidence()
        async with self.blocked(DiscussionService(other).add(
            self.ticket | dict(content="No retained note"),
        )) as (task, _):
            await self.auth.logout_all(self.secret, current_password=self.password)
        with self.assertRaises(InvalidCredentials):
            await task
        self.assertEqual(before, self.evidence())
        with self.assertRaises(InvalidCredentials):
            await AccessService(self.identity).receipt(self.review)

    async def test_hotel_wait_observes_membership_closure_on_read(self):
        async with self.blocked(AccessService(self.identity).original_review(self.review),
                                row=(m.Hotel, self.local.id)) as (task, _):
            self.close_membership(self.manager)
        with self.assertRaises(AccessDenied):
            await task

    async def test_hotel_wait_rechecks_session_before_read(self):
        async with self.blocked(QueueService(self.identity).queue(self.site),
                                row=(m.Hotel, self.local.id)) as (task, _):
            await self.auth.logout(self.secret)
        with self.assertRaises(InvalidCredentials):
            await task

    async def _revoke_while_blocked(self, operation, row):
        with statements() as trace:
            async with self.blocked(operation, row=row) as (task, pid):
                self.assertIn(f"FROM {row[0].__tablename__}", trace[-1][2])
                self.assertIn("FOR UPDATE", trace[-1][2])
                self.assertIn("auth_session_valid", trace[0][2])
                await self.auth.logout(self.secret)
                self.assertIsNone(await self.auth.lookup(self.secret))
                self.assertFalse(task.done())
                split = len(trace)
            with self.assertRaises(InvalidCredentials):
                await task
        self.assertEqual({p for p, _, _ in trace}, {pid})
        self.assertEqual(len({tx for _, tx, _ in trace}), 1)
        self.assertIn("auth_session_valid", trace[split][2])
        self.assertFalse(any(sql.startswith(("INSERT", "DELETE", "UPDATE")) for _, _, sql in trace))
        self.assertEqual(business_engine.pool.checkedout(), 0)

    async def test_deactivation_rechecks_after_target_user_wait(self):
        # Ensure the target sorts first in the ordered pair, so the manager
        # can still log out while administration waits on the target.
        if self.staff.user_id > self.manager.user_id:
            person = user(f"{uuid4()}@example.invalid")
            person.id = UUID(int=self.manager.user_id.int - 1, version=4)
            self.users.append(self.save(person).id)
            self.staff = self.member("STAFF", self.team, user_id=person.id)
            self.assign["assigned_to"] = self.staff.id
            self.db.commit()
        await WorkService(self.identity).assign(self.assign)
        before = self.evidence(m.HotelMembership)
        request = self.site | dict(membership_id=self.staff.id, reason="Departure")
        await self._revoke_while_blocked(
            DeactivationService(self.identity).deactivate_membership(request), (m.User, self.staff.user_id),
        )
        self.assertEqual(before, self.evidence(m.HotelMembership))

    async def test_manual_restart_rechecks_after_analysis_run_wait(self):
        await configure_synthetic_hotel(self.local.id, synthetic=True)
        service = worker("refusal")
        job = await service.claim(self.review)
        self.assertEqual(await service.dispatch(job), "FAILED")
        # A refusal permits a manager restart, with no automatic retry.
        self.assertEqual(self.db.get(m.AnalysisRun, job.run_id).error_code, "REFUSED")
        before = self.evidence(m.AnalysisRun, m.AnalysisStep, m.AnalysisIssue)
        with patch.object(type(service.provider), "analyze", autospec=True) as analyze:
            await self._revoke_while_blocked(
                service.manual(self.identity, self.review | dict(expected_attempt=1)),
                (m.AnalysisRun, job.run_id),
            )
            analyze.assert_not_called()
        self.assertEqual(before, self.evidence(m.AnalysisRun, m.AnalysisStep, m.AnalysisIssue))

    async def test_intake_replay_cannot_return_receipt_after_waiting_logout(self):
        before = self.evidence()
        async with self.blocked(IntakeService(self.identity).submit_review(self.data)) as (task, _):
            await self.auth.logout(self.secret)
        with self.assertRaises(InvalidCredentials):
            await task
        self.assertEqual(before, self.evidence())

    async def test_changed_scope_after_actor_resolution_cannot_write(self):
        before = self.evidence()
        async with self.blocked(WorkService(self.identity).assign(self.assign)) as (task, _):
            # Simulate even a privileged correction outside normal hotel lock discipline.
            self.close_membership(self.manager)
            self.member("STAFF", self.team, user_id=self.manager.user_id)
        with self.assertRaises(AccessDenied):
            await task
        self.assertEqual(before, self.evidence())

    async def test_cancellation_releases_waiter_and_pool(self):
        before = self.evidence()
        async with self.blocked(WorkService(self.identity).assign(self.assign)) as (task, _):
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(business_engine.pool.checkedout(), 0)
        self.assertEqual(before, self.evidence())
        await WorkService(self.identity).assign(self.assign)

    async def test_revocation_after_delivery_flush_rolls_back_entire_claim(self):
        staff, secret = await self.login(self.staff)
        original = work.notify_owner
        before = self.evidence()

        async def revoke(session, *args):
            await original(session, *args)
            await session.flush()
            self.assertTrue(await session.scalar(sa.select(m.Notification.id).where(
                m.Notification.recipient_membership_id == self.staff.id,
            )))
            await self.auth.logout(secret)

        with patch.object(work, "notify_owner", revoke), self.assertRaises(InvalidCredentials):
            await WorkService(staff).claim(self.change)
        self.assertEqual(before, self.evidence())

    async def test_lost_commit_acknowledgement_does_not_replay(self):
        dialect = business_engine.sync_engine.dialect
        commit = dialect.do_commit

        def lose_ack(connection):
            commit(connection)
            raise psycopg.OperationalError("Synthetic lost acknowledgement")

        with (patch.object(dialect, "do_commit", side_effect=lose_ack) as calls,
              self.assertRaises(BusinessError) as failure):
            await DiscussionService(self.identity).add(self.ticket | dict(content="Once"))
        self.assertEqual(calls.call_count, 1)
        self.assertNotIn("acknowledgement", str(failure.exception))
        notes = await DiscussionService(self.identity).discussion(self.ticket)
        self.assertEqual([item.content for item in notes.items], ["Once"])

    async def test_session_storage_error_after_writes_is_sanitized_and_atomic(self):
        before = self.evidence()
        delivered = False

        def fail_final_check(conn, cursor, sql, params, *args):
            nonlocal delivered
            if "INSERT INTO notifications" in sql:
                delivered = True
            if delivered and "auth_session_valid" in sql:
                return "SELECT 1 / 0", {}
            return sql, params

        engine = business_engine.sync_engine
        sa.event.listen(engine, "before_cursor_execute", fail_final_check, retval=True)
        try:
            with self.assertRaises(CredentialsUnavailable) as failure:
                await WorkService(self.identity).assign(self.assign)
        finally:
            sa.event.remove(engine, "before_cursor_execute", fail_final_check)
        self.assertTrue(delivered)
        self.assertIsNone(failure.exception.__context__)
        self.assertEqual(before, self.evidence())


class SnapshotTests(AuthenticatedFixture):
    async def test_report_actor_query_failure_discards_driver_details(self):
        before = self.activity()

        def abort(conn, cursor, sql, params, *args):
            if "FROM hotel_memberships" in sql:
                self.assertTrue(self.identity.current_user_id() in params.values())
                raise psycopg.errors.SerializationFailure("Synthetic actor query abort")

        engine = business_engine.sync_engine
        sa.event.listen(engine, "after_cursor_execute", abort)
        try:
            with statements() as trace, self.assertRaises(BusinessError) as failure:
                await ReportService(self.identity).report(self.site)
        finally:
            sa.event.remove(engine, "after_cursor_execute", abort)
        self.assertEqual(len({tx for _, tx, _ in trace}), 1)
        self.assertEqual(sum("auth_session_valid" in sql for _, _, sql in trace), 1)
        self.assertIn("FROM hotel_memberships", trace[-1][2])
        self.assertEqual(before, self.activity())
        self.assert_clean_business_error(failure.exception, "Report unavailable")

    async def test_authenticated_batched_report_query_budget(self):
        await configure_synthetic_hotel(self.local.id, synthetic=True)
        items = [issue(department_id=self.team.id, severity="LOW", complaint_type="OPERATIONAL")
                 for _ in range(4)]
        await IntakeService(self.identity).submit_review(self.data | dict(
            idempotency_key=uuid4(), complaints=items,
        ))
        before = self.evidence()
        with statements() as trace, patch.object(reporting, "BATCH", 3):
            result = await ReportService(self.identity).report(self.site)
        self.assertEqual(result.workload.actionable, 5)
        self.assertEqual(before, self.evidence())
        self.assertLess(len(trace), 25)
        self.assertEqual(sum("auth_session_valid" in s for _, _, s in trace), 1)
        self.assertEqual(sum("event_number <= CASE" in s for _, _, s in trace), 2)
        self.assertEqual(sum("FROM sla_policies" in s for _, _, s in trace), 2)

    async def test_revocation_after_reporting_authorization(self):
        """HS44C-R10. One pinned observation for validity, scope and later batches."""
        before = self.activity()
        original = reporting._authorize
        service = ReportService(self.identity)
        request = self.site | dict(period="last_7")  # Include setup even across UTC midnight.

        async def revoke(session, actor, request):
            allowed = await original(session, actor, request)
            self.assertEqual(await session.scalar(sa.text("SHOW transaction_read_only")), "on")
            self.assertEqual(await session.scalar(sa.text("SHOW transaction_isolation")), "repeatable read")
            snapshot = await session.scalar(sa.text("SELECT pg_current_snapshot()::text"))
            await self.auth.logout(self.secret)
            self.assertIsNone(await self.auth.lookup(self.secret))
            self.db.execute(sa.update(m.Review).where(m.Review.id == self.review["review_id"]).values(
                deleted_at=sa.func.clock_timestamp(), deleted_by=self.manager.id,
            ))
            self.db.commit()
            self.assertEqual(snapshot, await session.scalar(sa.text("SELECT pg_current_snapshot()::text")))
            return allowed

        with statements() as trace, patch.object(reporting, "_authorize", revoke):
            result = await service.report(request)
        self.assertEqual(result.workload.actionable, 1)
        self.assertEqual(result.selected.intake.complaints, 1)
        self.assertEqual(result.selected.reviews.submitted, 1)
        self.assertEqual(len({tx for _, tx, _ in trace}), 1)
        sql = [s for _, _, s in trace]
        self.assertIn("REPEATABLE READ, READ ONLY", sql[0])
        self.assertIn("statement_timestamp()", sql[1])
        self.assertIn("auth_session_valid", sql[2])
        self.assertEqual(sum("auth_session_valid" in s for s in sql), 1)
        self.assertFalse(any(s.startswith(("INSERT", "DELETE", "UPDATE")) for s in sql))
        self.assertNotRegex(" ".join(sql).lower(), r"auth_(sessions|tokens|events|session_touch)")
        with self.assertRaises(InvalidCredentials):
            await service.report(request)
        self.assertEqual(before, self.activity())
        fresh, _ = await self.login(self.manager)
        self.assertEqual((await ReportService(fresh).report(request)).workload.actionable, 0)

    async def test_department_report_scope_and_no_renewal(self):
        lead, _ = await self.login(self.lead)
        report = ReportService(lead)
        data = await report.report(self.site)
        self.assertEqual(data.department_id, self.team.id)
        self.assertEqual(data.workload.actionable, 1)
        self.assertFalse(hasattr(data.selected, "reviews"))
        with self.assertRaises(AccessDenied):
            await report.report(self.site | dict(department_id=self.other.id))
        before = self.activity()
        await ReportService(self.identity).report(self.site | dict(compare=True))
        await AccessService(self.identity).original_review(self.review)
        self.assertEqual(before, self.activity())


class AuthorizationTests(AuthenticatedFixture):
    async def test_no_cached_uuid_injected_principal_or_mismatched_pair(self):
        """HS44C-R09. Even a real subject or another valid session cannot replace the adapter."""
        other, _ = await self.login(self.lead)
        uid = self.manager.user_id
        for identity in (None, uid, SyntheticIdentity(uid), VerifiedCredential(uid),
                         replace(self.identity, _session_id=other._session_id),
                         replace(self.identity, _user_id=other.current_user_id())):
            with self.subTest(kind=type(identity).__name__), self.assertRaises(InvalidCredentials):
                await AccessService(identity).original_review(self.review)
            with self.assertRaises(InvalidCredentials):
                await WorkService(identity).assign(self.assign)
            with self.assertRaises(InvalidCredentials):
                await ReportService(identity).report(self.site)
        with self.assertRaises(InvalidInput):
            await AccessService(self.identity).receipt(self.review | dict(session_id=self.identity._session_id))

    async def test_role_per_hotel_and_restricted_detail(self):
        staff, _ = await self.login(self.staff)
        self.member("HOTEL_MANAGER", site=self.foreign, user_id=self.staff.user_id)
        self.db.commit()
        foreign = dict(hotel_id=self.foreign.id)
        self.assertEqual((await ReportService(staff).report(foreign)).workload.actionable, 0)
        with self.assertRaises(AccessDenied):
            await ReportService(staff).report(self.site)
        with self.assertRaises(AccessDenied):
            await AccessService(staff).original_review(self.review)
        with self.assertRaises(NotFound):
            await AccessService(staff).original_review(self.review | foreign)
        with self.assertRaises(AccessDenied):
            await QueueService(self.identity).queue(foreign)
        item = await QueueService(staff).detail(self.ticket)
        self.assertFalse({"title", "description", "review_id", "suggestions"} & item.model_dump().keys())
        page = await QueueService(staff).queue(self.site)
        self.assertEqual([row.complaint_id for row in page.items], [item.complaint_id])
        self.assertTrue((await AccessService(staff).complaint_access(self.ticket)).can_claim)

    async def test_no_membership_and_inactive_scopes(self):
        self.close_membership(self.staff)
        staff, secret = await self.login(self.staff)
        self.assertIsNotNone(await self.auth.lookup(secret))
        with self.assertRaises(AccessDenied):
            await QueueService(staff).queue(self.site)
        lead, _ = await self.login(self.lead)
        self.team.is_active = False
        self.db.commit()
        with self.assertRaises(AccessDenied):
            await ReportService(lead).report(self.site)
        self.local.is_active = False
        self.db.commit()
        with self.assertRaises(AccessDenied):
            await AccessService(self.identity).receipt(self.review)

    async def test_suspended_and_deleted_users_fail_authentication(self):
        for deleted, member in ((False, self.manager), (True, self.lead)):
            identity, _ = await self.login(member)
            values = dict(is_active=False)
            if deleted:
                values.update(deleted_at=sa.func.clock_timestamp(), deleted_by=member.user_id)
            self.db.execute(sa.update(m.User).where(m.User.id == member.user_id).values(**values))
            self.db.commit()
            with self.assertRaises(InvalidCredentials):
                await QueueService(identity).detail(self.ticket)

    async def test_capacity_eviction_with_cached_identity(self):
        for _ in range(5):
            newest, _ = await self.login(self.manager)
        with self.assertRaises(InvalidCredentials):
            await WorkService(self.identity).assign(self.assign)
        await WorkService(newest).assign(self.assign)

    async def test_receipt_and_replay_require_current_creator(self):
        reception, secret = await self.login(self.reception)
        writer = IntakeService(reception)
        data = self.data | dict(idempotency_key=uuid4(), complaints=[issue()])
        receipt = await writer.submit_review(data)
        lookup = self.site | dict(review_id=receipt.review_id)
        self.assertEqual(await writer.submit_review(data), receipt)
        self.assertEqual(await AccessService(reception).receipt(lookup), receipt)
        before = self.evidence()
        self.close_membership(self.reception)
        self.member("RECEPTIONIST", self.team, user_id=self.reception.user_id)
        self.db.commit()
        with self.assertRaises(NotFound):
            await AccessService(reception).receipt(lookup)
        with self.assertRaises(NotFound):
            await writer.submit_review(data)
        await self.auth.logout(secret)
        with self.assertRaises(InvalidCredentials):
            await writer.submit_review(data)
        self.assertEqual(before, self.evidence())

    async def test_fail_closed_storage_and_clean_output(self):
        before = self.evidence()

        def unavailable(conn, cursor, statement, *args):
            if "auth_session_valid" in statement:
                raise TimeoutError(self.secret, self.verifier, self.identity._session_id)

        engine = business_engine.sync_engine
        sa.event.listen(engine, "before_cursor_execute", unavailable)
        try:
            for method, data in ((WorkService(self.identity).assign, self.assign),
                                 (QueueService(self.identity).queue, self.site),
                                 (ReportService(self.identity).report, self.site)):
                with self.assertRaises(CredentialsUnavailable) as failure:
                    await method(data)
                self.assertIsNone(failure.exception.__context__)
                self.assertIsNone(failure.exception.__cause__)
                self.assertEqual(str(failure.exception), "Credential service unavailable")
        finally:
            sa.event.remove(engine, "before_cursor_execute", unavailable)
        self.assertEqual(before, self.evidence())
        receipt = await WorkService(self.identity).assign(self.assign)
        detail = await QueueService(self.identity).detail(self.ticket)
        report = await ReportService(self.identity).report(self.site)
        digest = sessions._digest(self.secret)
        for output in (receipt, detail, report):
            serialized = output.model_dump_json()
            for value in (self.secret, str(self.identity._session_id), digest.hex(), self.verifier,
                          self.password, "session_id", "token_digest", "password_hash"):
                self.assertFalse(value in serialized)

    async def test_revoked_before_each_human_service_boundary(self):
        await self.auth.logout(self.secret)
        identity = self.identity
        before = self.evidence()
        attempt = self.review | dict(expected_attempt=1)
        for method, data in (
            (AccessService(identity).receipt, self.review),
            (IntakeService(identity).submit_review, self.data),
            (IntakeService(identity).add_complaint, self.review | dict(complaint=issue(), expected_complaint_ids=[])),
            (WorkService(identity).assign, self.assign),
            (QueueService(identity).detail, self.ticket),
            (LifecycleService(identity).start, self.ticket | dict(expected_event_number=2)),
            (DeactivationService(identity).deactivate_membership,
             self.site | dict(membership_id=self.staff.id, reason="Planned")),
            (DeactivationService(identity).retire_department, self.site | dict(department_id=self.other.id)),
            (PolicyService(identity).replace, self.site | dict(
                severity="LOW", complaint_type="OPERATIONAL", expected_policy_id=None,
                response_time_minutes=10, resolution_time_minutes=60,
            )),
            (DiscussionService(identity).discussion, self.ticket),
            (DiscussionService(identity).add, self.ticket | dict(content="No note")),
            (InboxService(identity).unread_count, self.site),
            (InboxService(identity).mark_many_read, self.site | dict(notification_ids=[uuid4()])),
            (ReconciliationService(identity).compare, self.review),
            (ReconciliationService(identity).reconcile, attempt | dict(
                expected_complaints={}, manual_decision="COMPLAINTS_CONFIRMED", reason="Checked", decisions=[],
            )),
            (FeedbackService(identity).record, self.site | dict(analysis_step_id=uuid4(), feedback_type="CORRECT")),
            (ReportService(identity).report, self.site),
        ):
            with (self.subTest(method=method.__qualname__), statements() as trace,
                  self.assertRaises(InvalidCredentials)):
                await method(data)
            self.assertFalse(any("FOR UPDATE" in sql or "FOR SHARE" in sql for _, _, sql in trace))
        with self.assertRaises(InvalidCredentials):
            await worker().manual(identity, attempt)
        self.assertEqual(before, self.evidence())


class WorkflowTests(AuthenticatedFixture):
    async def test_critical_deadline_and_independent_manager_decision(self):
        manager = LifecycleService(self.identity)
        classified = await WorkService(self.identity).classify(self.change | dict(
            severity="CRITICAL", complaint_type="IMPROVEMENT", confirm=True,
        ))
        with self.assertRaises(Conflict):
            await WorkService(self.identity).assign(self.assign)
        started = await manager.start(self.ticket | dict(expected_event_number=classified.event_number))
        lead, secret = await self.login(self.lead)
        deadline = self.change | dict(expected_event_number=started.event_number,
                                      final_due_at=self.now + timedelta(days=2))
        with self.assertRaises(AccessDenied):
            await LifecycleService(lead).establish_deadline(deadline)
        established = await manager.establish_deadline(deadline)
        submitted = await manager.submit(self.ticket | dict(
            expected_event_number=established.event_number, solution="Permanent repair",
        ))
        pending = await QueueService(lead).detail(self.ticket)
        decision = self.ticket | dict(expected_event_number=submitted.event_number,
                                      submission_event_id=pending.submission_event_id)
        another, _ = await self.login(self.manager)
        with self.assertRaises(AccessDenied):
            await LifecycleService(another).approve(decision)
        with self.assertRaises(AccessDenied):
            await LifecycleService(another).reject(decision | dict(reason="Same person"))
        before = self.evidence()
        async with self.blocked(LifecycleService(lead).approve(decision)) as (task, _):
            await self.auth.logout(secret)
        with self.assertRaises(InvalidCredentials):
            await task
        self.assertEqual(before, self.evidence())
        independent, _ = await self.login(self.lead)
        await LifecycleService(independent).approve(decision)
        self.assertEqual((await QueueService(self.identity).detail(self.ticket)).status, "RESOLVED")

    async def test_mention_inbox_and_route_change(self):
        lead, _ = await self.login(self.lead)
        staff, _ = await self.login(self.staff)
        notes = DiscussionService(staff)
        note = await DiscussionService(lead).add(self.ticket | dict(content="Check", mentions=[self.staff.id]))
        lookup = self.ticket | dict(comment_id=note.comment_id)
        self.assertEqual(await notes.detail(lookup), note)
        inbox = InboxService(staff)
        item, = (await inbox.inbox(self.site)).items
        notice = self.site | dict(notification_id=item.notification_id)
        with self.assertRaises(NotFound):
            await InboxService(lead).mark_read(notice)
        await inbox.mark_read(notice)
        self.assertIsNotNone((await inbox.detail(notice)).read_at)
        await WorkService(self.identity).route(self.change | dict(department_id=self.other.id))
        self.assertFalse((await inbox.inbox(self.site)).items)
        for method, data in ((inbox.detail, notice), (inbox.mark_read, notice), (notes.detail, lookup)):
            with self.assertRaises(NotFound):
                await method(data)

    async def test_policy_retirement_and_membership_changes(self):
        lead, _ = await self.login(self.lead)
        terms = self.site | dict(severity="LOW", complaint_type="OPERATIONAL", expected_policy_id=None,
                                 response_time_minutes=10, resolution_time_minutes=60)
        with self.assertRaises(AccessDenied):
            await PolicyService(lead).replace(terms)
        policy = await PolicyService(self.identity).replace(terms)
        self.assertTrue(self.db.get(m.SLAPolicy, policy).is_active)
        admin = DeactivationService(self.identity)
        await admin.retire_department(self.site | dict(department_id=self.other.id))
        self.db.refresh(self.other)
        self.assertFalse(self.other.is_active)
        await admin.deactivate_membership(self.site | dict(membership_id=self.lead.id, reason="Departure"))
        with self.assertRaises(AccessDenied):
            await QueueService(lead).queue(self.site)

    async def test_manual_restart_reconciliation_feedback_and_worker_authority(self):
        await configure_synthetic_hotel(self.local.id, synthetic=True)
        service = worker("ambiguous")
        self.assertEqual(await service.dispatch(await service.claim(self.review)), "NEEDS_REVIEW")
        manager = ReconciliationService(self.identity)
        view = await manager.compare(self.review)
        attempt = self.review | dict(expected_attempt=1)
        await manager.reconcile(attempt | dict(
            expected_complaints=view.versions, manual_decision="COMPLAINTS_CONFIRMED",
            reason="Verified existing work", decisions=[],
        ))
        await FeedbackService(self.identity).record(self.site | dict(
            analysis_step_id=view.steps[-1]["id"], feedback_type="MISSED_COMPLAINT",
            complaint_id=self.ticket["complaint_id"],
        ))
        self.assertEqual(len((await manager.compare(self.review)).feedback), 1)
        staff, _ = await self.login(self.staff)
        with self.assertRaises(AccessDenied):
            await service.manual(staff, attempt)
        job = await service.manual(self.identity, attempt)
        await self.auth.logout(self.secret)
        with statements() as trace:
            self.assertEqual(await service.dispatch(job), "NEEDS_REVIEW")
            batch = await sla_evaluator.run_batch()
            self.assertGreaterEqual(batch.evaluated, 1)
            self.assertEqual(batch.failed, 0)
        self.assertFalse(any("auth_session_valid" in sql for _, _, sql in trace))

    async def test_expiry_recovery_and_retry_remain_worker_owned(self):
        await configure_synthetic_hotel(self.local.id, synthetic=True)
        service = worker("single", attempt_seconds=1, retry_delay=0)
        job = await service.claim(self.review)
        await self.auth.logout(self.secret)
        async with asyncio.timeout(10):
            while self.db.scalar(sa.select(sa.func.clock_timestamp())) < job.expires_at:
                await asyncio.sleep(0.02)
        attempt = self.review | dict(expected_attempt=1)
        self.assertEqual(await service.recover(attempt), "FAILED")
        retry = await service.retry(attempt)
        self.assertNotEqual(retry.run_id, job.run_id)
        self.assertEqual(await service.dispatch(retry), "NEEDS_REVIEW")
