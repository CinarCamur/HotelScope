"""Session services on the guarded disposable server, with independent committed evidence."""

import asyncio
import base64
import hashlib
import os
import unittest
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from argon2 import PasswordHasher, low_level
from sqlalchemy.ext.asyncio import AsyncSession

from app.authentication import credentials as c
from app.authentication import passwords as p
from app.authentication import sessions as s
from app.business.actors import principal_id
from app.database import database_url
from app.models import User
from tests.isolated import RUN_ID, check_server, check_url, verified_engine


PASSWORD = "Synthetic lantern ferry 44B"


class SessionFixtures:
    @classmethod
    def setUpClass(cls):
        role = "hotelscope_migrator"
        cls.owner = verified_engine(database_url.set(
            username=role, password=os.environ["MIGRATION_PASSWORD"],
        ), role)
        cls.addClassCleanup(cls.owner.dispose)
        cls.current = p._HASHER.hash(PASSWORD)
        cls.old = PasswordHasher(memory_cost=19456, time_cost=2, parallelism=1).hash(PASSWORD)
        cls.changed = p._HASHER.hash(PASSWORD + "!")

    async def asyncSetUp(self):
        self.service = await self.enterAsyncContext(s.session_service())
        self.engine = self.service._sessions.kw["bind"]
        check_url(self.engine.url, "hotelscope_auth")
        async with self.engine.connect() as conn:
            await conn.run_sync(check_server, "hotelscope_auth")
            self.assertEqual(await conn.get_isolation_level(), "READ COMMITTED")
        self.subject, self.email = self.account()

    async def asyncTearDown(self):
        self.assertEqual(self.engine.pool.checkedout(), 0)

    def account(self, active=True, activated=True, deleted=False):
        subject = uuid4()
        email = f"Desk+{subject}@example.invalid"
        with self.owner.begin() as conn:
            conn.exec_driver_sql("""
                INSERT INTO users(id,first_name,last_name,email,password_hash,created_at,updated_at,
                                  is_active,activated_at,deleted_at,deleted_by)
                VALUES (%s,'Synthetic','Session',%s,%s,now(),now(),%s,CASE WHEN %s THEN now() END,
                        CASE WHEN %s THEN now() END,%s)
            """, (subject, email, self.current, active, activated, deleted, subject if deleted else None))
        return subject, email

    def update(self, **changes):
        with self.owner.begin() as conn:
            conn.execute(sa.update(User).where(User.id == self.subject).values(**changes))

    def state(self):
        with self.owner.connect() as conn:
            return conn.exec_driver_sql("""
                SELECT password_hash,last_login_at,updated_at FROM users WHERE id=%s
            """, (self.subject,)).one()

    def rows(self):
        with self.owner.connect() as conn:
            return conn.exec_driver_sql("""
                SELECT * FROM auth_sessions WHERE user_id=%s ORDER BY created_at,id
            """, (self.subject,)).all()

    def events(self):
        with self.owner.connect() as conn:
            return conn.exec_driver_sql("""
                SELECT event_type,request_id,reason_code FROM auth_events
                WHERE subject_user_id=%s AND outcome='SUCCESS' ORDER BY occurred_at,event_type
            """, (self.subject,)).all()

    def login(self, previous=None):
        return self.service.login(email=f"  {self.email.upper()} ", password=PASSWORD,
                                  previous_secret=previous)

    async def issue(self, previous=None):
        return (await self.login(previous)).take_secret_for_transport()

    def logout_all(self, secret):
        return self.service.logout_all(secret, current_password=PASSWORD)

    @contextmanager
    def listen(self, name, callback):
        engine = self.engine.sync_engine
        sa.event.listen(engine, name, callback)
        try:
            yield
        finally:
            sa.event.remove(engine, name, callback)


@unittest.skipUnless(RUN_ID, "Requires compose.integrity.yaml")
class SessionServiceTests(SessionFixtures, unittest.IsolatedAsyncioTestCase):
    async def test_restricted_login_digest_only_and_passive_identity(self):
        calls = []

        def record(conn, cursor, sql, params, *args):
            calls.append((sql, list(params.values())))

        with self.assertNoLogs("sqlalchemy.engine", level="DEBUG"), self.listen("before_cursor_execute", record):
            issued = await self.login()
            secret = issued.take_secret_for_transport()
            identity = await self.service.lookup(secret)
        self.assertEqual(identity, issued.identity)
        self.assertEqual(principal_id(identity), self.subject)
        self.assertFalse(hasattr(identity, "role"))
        self.assertTrue(self.engine.sync_engine.hide_parameters)
        raw = base64.urlsafe_b64decode(secret + "=")
        self.assertTrue(all(value not in (secret, raw, PASSWORD) for _, args in calls for value in args))
        self.assertEqual(len(calls), 3)
        for (sql, _), name in zip(calls, ("auth_lookup", "auth_session_issue", "auth_session_lookup")):
            self.assertIn("public." + name, sql)
        row, = self.rows()
        self.assertEqual(row.id, identity._session_id)
        self.assertTrue(row.token_digest == hashlib.sha256(raw).digest())
        self.assertEqual(row.created_at, self.state().last_login_at)
        self.assertEqual(row.created_at, row.last_seen_at)
        self.assertEqual(row.idle_expires_at - row.created_at, timedelta(minutes=30))
        self.assertEqual(row.absolute_expires_at - row.created_at, timedelta(hours=8))
        event, = self.events()
        self.assertEqual(event.event_type, "LOGIN")
        self.assertEqual(event.request_id.version, 4)
        self.assertNotIn(event.request_id, (row.id, self.subject))
        for forged in (row.id, str(row.id), row.token_digest, row.token_digest.hex(),
                       base64.urlsafe_b64encode(row.token_digest).decode()[:-1]):
            self.assertIsNone(await self.service.lookup(forged))
        self.assertTrue(self.rows() == [row])

    async def test_engine_recreation_and_explicit_renewal(self):
        async with s.session_service() as first:
            issued = await first.login(email=self.email, password=PASSWORD)
            secret = issued.take_secret_for_transport()
        row, = self.rows()
        async with s.session_service() as second:
            self.assertEqual(await second.lookup(secret), issued.identity)
            self.assertTrue(self.rows() == [row])
            self.assertTrue(await second.touch(secret))
        after, = self.rows()
        self.assertGreater(after.last_seen_at, row.last_seen_at)
        self.assertGreater(after.idle_expires_at, row.idle_expires_at)
        self.assertEqual(after.absolute_expires_at, row.absolute_expires_at)

    async def test_denials_without_login_side_effects_or_uuid_fallback(self):
        before = self.state()
        with patch.object(self.service._credentials, "verify", return_value=c.VerifiedCredential(
            self.subject,
        )) as verify:
            for email, password in (
                (self.email, PASSWORD + "!"), ("missing@example.invalid", PASSWORD),
                (self.account(active=False)[1], PASSWORD), (self.account(activated=False)[1], PASSWORD),
                (self.account(active=False, deleted=True)[1], PASSWORD),
            ):
                with self.assertRaises(c.InvalidCredentials) as failure:
                    await self.service.login(email=email, password=password)
                self.assertEqual(str(failure.exception), "Invalid credentials")
                self.assertIsNone(failure.exception.__context__)
            verify.assert_not_called()
        self.assertTrue(before == self.state())
        self.assertFalse(self.rows() or self.events())

    async def invalid(self, secret):
        self.assertIsNone(await self.service.lookup(secret))
        self.assertFalse(await self.service.touch(secret))
        self.assertIsNone(await self.service.logout(secret))
        with self.assertRaises(c.InvalidCredentials):
            await self.logout_all(secret)

    async def test_suspension_invalidates_live_global_identity(self):
        secret = await self.issue()
        self.update(is_active=False)
        before = self.rows(), self.events()
        await self.invalid(secret)
        self.assertTrue(before == (self.rows(), self.events()))

    async def test_database_deadlines_and_absolute_cap(self):
        for age, seen, remaining in ((1800, 1800, 0), (28800, 60, 0), (28740, 60, 30)):
            secret, digest = s._generate()
            with self.owner.begin() as conn:
                conn.exec_driver_sql("""
                    INSERT INTO auth_sessions(id,user_id,token_digest,created_at,last_seen_at,
                                              idle_expires_at,absolute_expires_at)
                    SELECT gen_random_uuid(),%s,%s,t,now() - %s * interval '1 second',
                           now() + %s * interval '1 second',t + interval '8 hours'
                    FROM (SELECT now() - %s * interval '1 second' t) base
                """, (self.subject, digest, seen, remaining, age))
            before = self.rows()
            if not remaining:
                await self.invalid(secret.get_secret_value())
                self.assertTrue(self.rows() == before)
            else:
                self.assertTrue(await self.service.touch(secret.get_secret_value()))
                row = next(r for r in self.rows() if r.token_digest == digest)
                self.assertEqual(row.idle_expires_at, row.absolute_expires_at)
        self.assertFalse(self.events())

    async def test_replacement_across_accounts_and_idempotent_logout(self):
        first = await self.issue()
        second = await self.issue(first)
        self.assertTrue(first != second)
        await self.invalid(first)
        other, address = self.account()
        third = await self.service.login(email=address, password=PASSWORD, previous_secret=second)
        self.assertEqual(principal_id(third.identity), other)
        await self.invalid(second)
        self.assertEqual([row.revocation_reason for row in self.rows()], ["REPLACEMENT"] * 2)
        self.assertEqual([event.reason_code for event in self.events() if event.reason_code],
                         ["REPLACEMENT"] * 2)
        fourth = await self.issue()
        await self.service.logout(fourth)
        await self.invalid(fourth)
        self.assertEqual(self.rows()[-1].revocation_reason, "LOGOUT")
        self.assertEqual(sum(e.event_type == "LOGOUT" for e in self.events()), 1)
        self.assertEqual(await self.service.lookup(third.take_secret_for_transport()), third.identity)

    async def test_logout_all_requires_live_subject_and_password(self):
        first, second = await self.issue(), await self.issue()
        before = self.rows(), self.events()
        with self.assertRaises(c.InvalidCredentials):
            await self.service.logout_all(first, current_password=PASSWORD + "!")
        self.assertTrue(before == (self.rows(), self.events()))
        async def verify(*args, **kwargs):
            self.assertEqual(self.engine.pool.checkedout(), 0)
            return await p._verify_password(*args, **kwargs)

        with patch.object(s, "_verify_password", verify):
            await self.logout_all(first)
        await self.invalid(first)
        await self.invalid(second)
        self.assertEqual([r.revocation_reason for r in self.rows()], ["LOGOUT_ALL"] * 2)
        self.assertEqual([e.event_type for e in self.events()], ["LOGIN", "LOGIN", "LOGOUT_ALL"])

    async def test_native_verification_failure_classification(self):
        """HS44C-R01. Exercise the binding's own exception mapping without exhausting memory."""
        secret = await self.issue()
        verify = self.service._credentials.verify
        missing = f"{uuid4()}@example.invalid"

        async def rejected(operation, expected):
            before = self.state(), self.rows(), self.events()
            with self.assertRaises((c.InvalidCredentials, p.CredentialsUnavailable)) as failure:
                await operation
            self.assertIsNone(failure.exception.__cause__)
            self.assertIsNone(failure.exception.__context__)
            self.assertTrue(before == (self.state(), self.rows(), self.events()))
            self.assertEqual(self.engine.pool.checkedout(), 0)
            self.assertIs(type(failure.exception), expected)
            self.assertEqual(str(failure.exception), str(expected()))

        for address in (self.email, missing):
            for operation in (verify, self.service.login):
                await rejected(operation(email=address, password=PASSWORD + "!"), c.InvalidCredentials)
        await rejected(self.service.logout_all(secret, current_password=PASSWORD + "!"), c.InvalidCredentials)

        native = low_level.lib
        for encoding, stored in (("unsupported", "legacy"), ("supported", self.old)):
            self.update(password_hash=stored)
            paths = [
                ("verify", lambda: verify(email=self.email, password=PASSWORD)),
                ("login", self.login),
                ("logout_all", lambda: self.logout_all(secret)),
            ]
            if encoding == "supported":
                paths.extend([
                    ("unknown verify", lambda: verify(email=missing, password=PASSWORD)),
                    ("unknown login", lambda: self.service.login(email=missing, password=PASSWORD)),
                ])
            for name, operation in paths:
                if encoding == "unsupported":
                    await rejected(operation(), c.InvalidCredentials)
                for status, expected in (
                    (native.ARGON2_VERIFY_MISMATCH, c.InvalidCredentials),
                    (native.ARGON2_MEMORY_ALLOCATION_ERROR, p.CredentialsUnavailable),
                ):
                    with self.subTest(encoding=encoding, path=name, status=status):
                        with patch.object(low_level, "lib", wraps=native) as binding:
                            binding.ARGON2_OK = native.ARGON2_OK
                            binding.ARGON2_VERIFY_MISMATCH = native.ARGON2_VERIFY_MISMATCH
                            binding.argon2_verify.return_value = status
                            await rejected(operation(), expected)
                            self.assertEqual(binding.argon2_verify.call_count, 1)

        # Every admission slot must be available again after the failed jobs.
        acquired = 0
        try:
            for _ in range(10):
                self.assertTrue(p._CAPACITY.acquire(blocking=False))
                acquired += 1
        finally:
            for _ in range(acquired):
                p._CAPACITY.release()
        self.assertEqual((await verify(email=self.email, password=PASSWORD)).user_id, self.subject)
        fresh = await self.issue()
        await self.logout_all(secret)
        self.assertIsNone(await self.service.lookup(fresh))

    async def test_issue_then_rehash_same_evidence_and_request(self):
        self.update(password_hash=self.old)
        calls = []

        async def verify(*args):
            self.assertEqual(self.engine.pool.checkedout(), 0)
            match = await p._verify_password(*args)
            self.assertEqual(self.engine.pool.checkedout(), 0)
            return match

        def record(conn, cursor, sql, params, *args):
            calls.append((sql, params))

        with patch.object(c, "_verify_password", verify), self.listen("before_cursor_execute", record):
            secret = await self.issue()
        lookup, issue, rehash = calls
        self.assertIn("auth_lookup", lookup[0])
        self.assertIn("auth_session_issue", issue[0])
        self.assertIn("auth_rehash", rehash[0])
        self.assertTrue(issue[1]["expected"] == rehash[1]["expected"] == self.old)
        self.assertEqual(issue[1]["request"], rehash[1]["request"])
        self.assertTrue(self.state().password_hash == rehash[1]["replacement"] != self.old)
        self.assertTrue(p._HASHER.verify(self.state().password_hash, PASSWORD))
        self.assertEqual({(e.event_type, e.request_id) for e in self.events()},
                         {(kind, issue[1]["request"]) for kind in ("LOGIN", "REHASH")})
        self.assertEqual(principal_id(await self.service.lookup(secret)), self.subject)

    async def test_false_rehash_rolls_back_replacement_login_and_events(self):
        original = await self.issue()
        self.update(password_hash=self.old)
        before = self.rows(), self.events(), self.state()

        def stale(conn, cursor, sql, params, *args):
            if "auth_rehash" in sql:
                params["expected"] = self.changed

        with self.listen("before_cursor_execute", stale), self.assertRaises(c.InvalidCredentials):
            await self.login(original)
        self.assertTrue(before == (self.rows(), self.events(), self.state()))
        self.assertIsNotNone(await self.service.lookup(original))

    @contextmanager
    def contenders(self):
        """Track exact restricted backends attempting a mutation, without collecting binds."""
        pids = set()

        def record(conn, cursor, sql, params, *args):
            mutations = ("issue", "touch", "logout", "logout_all")
            if any("public.auth_session_" + name + "(" in sql for name in mutations):
                pids.add(conn.connection.driver_connection.info.backend_pid)

        with self.listen("before_cursor_execute", record):
            yield pids

    async def wait_blocked(self, blocker, pids, count=1):
        async with asyncio.timeout(5):
            with self.owner.connect() as observer:
                while True:
                    if len(pids) >= count:
                        waiting = observer.exec_driver_sql("""
                            SELECT pid, pg_blocking_pids(pid) FROM unnest(%s::int[]) AS pid
                        """, (list(pids),)).all()
                        # A second tuple waiter may queue behind the first.
                        if (any(blocker in locks for _, locks in waiting)
                                and all(set(locks) & (pids | {blocker}) for _, locks in waiting)):
                            return
                    await asyncio.sleep(0.01)

    async def test_opposite_account_replacements(self):
        """HS44C-R05. Both contenders must wait on the smaller UUID first."""
        other, address = self.account()
        unrelated = await self.issue()
        first = await self.issue()
        second = (await self.service.login(email=address, password=PASSWORD)).take_secret_for_transport()
        with self.contenders() as pids:
            with self.owner.begin() as conn:
                pid = conn.exec_driver_sql("SELECT pg_backend_pid() FROM users WHERE id=%s FOR UPDATE",
                                           (min(self.subject, other),)).scalar_one()
                jobs = asyncio.gather(self.login(second), self.service.login(
                    email=address, password=PASSWORD, previous_secret=first,
                ))
                await self.wait_blocked(pid, pids, count=2)
                # Neither waiter should have acquired the larger user row.
                conn.exec_driver_sql("SELECT id FROM users WHERE id=%s FOR UPDATE NOWAIT",
                                     (max(self.subject, other),))
            new = await jobs
        for issued in new:
            self.assertEqual(await self.service.lookup(issued.take_secret_for_transport()), issued.identity)
        self.assertIsNone(await self.service.lookup(first))
        self.assertIsNone(await self.service.lookup(second))
        self.assertEqual(principal_id(await self.service.lookup(unrelated)), self.subject)
        with self.owner.connect() as conn:
            pairs = conn.exec_driver_sql("""
                SELECT r.subject_user_id,l.subject_user_id FROM auth_events r
                JOIN auth_events l USING (request_id)
                WHERE r.reason_code='REPLACEMENT' AND l.event_type='LOGIN'
                  AND r.subject_user_id IN (%s,%s)
            """, (self.subject, other)).all()
        self.assertCountEqual(pairs, [(self.subject, other), (other, self.subject)])

    async def test_lost_logout_all_acknowledgement(self):
        """HS44C-R08. No replay even though all revocations committed."""
        first, second = await self.issue(), await self.issue()
        dialect = self.engine.sync_engine.dialect
        commit = dialect.do_commit
        calls = 0

        def lost(connection):
            nonlocal calls
            commit(connection)
            calls += 1
            if calls == 2:
                raise RuntimeError(PASSWORD)

        with patch.object(dialect, "do_commit", lost), self.assertRaises(p.CredentialsUnavailable) as exc:
            await self.logout_all(first)
        self.assertEqual(calls, 2)
        self.assertIsNone(exc.exception.__context__)
        self.assertEqual(self.engine.pool.checkedout(), 0)
        self.assertEqual([e.event_type for e in self.events()], ["LOGIN", "LOGIN", "LOGOUT_ALL"])
        self.assertEqual([row.revocation_reason for row in self.rows()], ["LOGOUT_ALL"] * 2)
        for secret in (first, second):
            self.assertIsNone(await self.service.lookup(secret))
        with self.assertRaises(c.InvalidCredentials):
            await self.service.login(email=self.email, password=PASSWORD + "!")
        await self.login()

    async def test_six_competing_logins_evict_oldest(self):
        barrier = asyncio.Barrier(6)
        prove = self.service._credentials._prove

        async def synchronize(*args):
            proof = await prove(*args)
            await asyncio.wait_for(barrier.wait(), 8)
            return proof

        with patch.object(self.service._credentials, "_prove", synchronize), self.contenders() as pids:
            with self.owner.begin() as conn:
                pid = conn.exec_driver_sql("SELECT pg_backend_pid() FROM users WHERE id=%s FOR UPDATE",
                                           (self.subject,)).scalar_one()
                jobs = asyncio.gather(*(self.issue() for _ in range(6)))
                await self.wait_blocked(pid, pids, count=2)
            secrets = await jobs
        rows = self.rows()
        self.assertEqual([row.revocation_reason for row in rows], ["CAPACITY"] + [None] * 5)
        self.assertEqual(len({e.request_id for e in self.events() if e.event_type == "LOGIN"}), 6)
        self.assertEqual([e.reason_code for e in self.events() if e.reason_code], ["CAPACITY"])
        self.assertEqual(len(set(secrets)), 6)
        for secret in secrets:
            live = await self.service.lookup(secret)
            self.assertEqual(live is None, s._digest(secret) == rows[0].token_digest)

    async def test_login_rechecks_password_email_and_eligibility_after_wait(self):
        for changes in (dict(password_hash=self.changed), dict(email="new-" + self.email),
                        dict(is_active=False)):
            self.update(password_hash=self.current, email=self.email, is_active=True)
            with self.owner.begin() as conn, self.contenders() as pids:
                conn.execute(sa.update(User).where(User.id == self.subject).values(**changes))
                task = asyncio.create_task(self.login())
                await self.wait_blocked(conn.connection.driver_connection.info.backend_pid, pids)
            with self.assertRaises(c.InvalidCredentials):
                await task
            self.assertIsNone(self.state().last_login_at)
            self.assertFalse(self.rows() or self.events())

    async def test_logout_all_rechecks_exact_verifier_after_wait(self):
        secret = await self.issue()
        with self.owner.begin() as conn, self.contenders() as pids:
            conn.execute(sa.update(User).where(User.id == self.subject).values(password_hash=self.changed))
            task = asyncio.create_task(self.logout_all(secret))
            await self.wait_blocked(conn.connection.driver_connection.info.backend_pid, pids)
        with self.assertRaises(c.InvalidCredentials):
            await task
        self.assertIsNone(self.rows()[0].revoked_at)
        self.assertEqual([e.event_type for e in self.events()], ["LOGIN"])

    async def race(self, first, second):
        """Hold the first successful SQL call before commit until the second actually waits."""
        ready, release = asyncio.Event(), asyncio.Event()
        scalar = AsyncSession.scalar
        leader_pid = None

        async def hold(session, *args, **kwargs):
            nonlocal leader_pid
            result = await scalar(session, *args, **kwargs)
            if not ready.is_set():
                conn = await session.connection()
                leader_pid = conn.sync_connection.connection.driver_connection.info.backend_pid
                ready.set()
                await release.wait()
            return result

        with patch.object(AsyncSession, "scalar", hold):
            leader = asyncio.create_task(first)
            try:
                await asyncio.wait_for(ready.wait(), 5)
                with self.contenders() as pids:
                    follower = asyncio.create_task(second)
                    await self.wait_blocked(leader_pid, pids)
            finally:
                release.set()
            return await leader, await follower

    async def test_touch_logout_both_orders(self):
        first = await self.issue()
        before = self.rows()[0]
        _, renewed = await self.race(self.service.logout(first), self.service.touch(first))
        self.assertFalse(renewed)
        self.assertEqual(self.rows()[0].last_seen_at, before.last_seen_at)
        second = await self.issue()
        before = self.rows()[-1]
        renewed, _ = await self.race(self.service.touch(second), self.service.logout(second))
        self.assertTrue(renewed)
        self.assertGreater(self.rows()[-1].last_seen_at, before.last_seen_at)
        self.assertEqual([r.revocation_reason for r in self.rows()], ["LOGOUT"] * 2)

    async def test_issuance_logout_all_both_orders(self):
        first = await self.issue()
        second, _ = await self.race(self.issue(), self.logout_all(first))
        await self.invalid(second)
        third = await self.issue()
        _, fourth = await self.race(self.logout_all(third), self.issue())
        self.assertIsNotNone(await self.service.lookup(fourth))
        self.assertEqual([r.revocation_reason for r in self.rows()], ["LOGOUT_ALL"] * 3 + [None])

    async def test_replacement_invalidates_waiting_logout_all(self):
        first = await self.issue()
        with self.assertRaises(c.InvalidCredentials):
            await self.race(self.issue(first), self.logout_all(first))
        self.assertEqual([r.revocation_reason for r in self.rows()], ["REPLACEMENT", None])
        self.assertNotIn("LOGOUT_ALL", [e.event_type for e in self.events()])

    async def test_event_lock_timeout_rolls_back_session_and_timestamps(self):
        before = self.state()
        with self.owner.begin() as conn, self.contenders() as pids:
            conn.exec_driver_sql("LOCK TABLE auth_events IN SHARE MODE")
            task = asyncio.create_task(self.login())
            await self.wait_blocked(conn.connection.driver_connection.info.backend_pid, pids)
            with self.assertRaises(p.CredentialsUnavailable) as failure:
                await task
        self.assertIsNone(failure.exception.__context__)
        self.assertTrue(before == self.state())
        self.assertFalse(self.rows() or self.events())

    async def test_cancel_blocked_issuance_and_reuse_pool(self):
        with self.owner.begin() as conn, self.contenders() as pids:
            pid = conn.exec_driver_sql("SELECT pg_backend_pid() FROM users WHERE id=%s FOR UPDATE",
                                       (self.subject,)).scalar_one()
            task = asyncio.create_task(self.login())
            await self.wait_blocked(pid, pids)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(self.engine.pool.checkedout(), 0)
        self.assertFalse(self.rows() or self.events())
        self.assertIsNone(self.state().last_login_at)
        await self.login()
        self.assertEqual(len(self.rows()), 1)

    async def test_collision_cannot_reissue_or_replace_presented_secret(self):
        generated = s._generate()
        with patch.object(s, "_generate", return_value=generated):
            original = await self.issue()
            before = self.rows(), self.events(), self.state()
            with self.assertRaises(c.InvalidCredentials):
                await self.login(original)
        self.assertTrue(before == (self.rows(), self.events(), self.state()))
        self.assertIsNotNone(await self.service.lookup(original))

    async def test_cancel_after_issue_rolls_back_before_rehash(self):
        self.update(password_hash=self.old)
        before = self.state()
        issued = asyncio.Event()

        async def pause(*args):
            issued.set()
            await asyncio.Event().wait()

        with patch.object(c._LoginProof, "rehash", pause):
            task = asyncio.create_task(self.login())
            await asyncio.wait_for(issued.wait(), 5)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(self.state() == before)
        self.assertFalse(self.rows() or self.events())

    async def test_failed_commit_rolls_back_rehash_and_redacts_error(self):
        self.update(password_hash=self.old)
        before = self.state()
        generated = s._generate()
        count = 0

        def interrupt(connection):
            nonlocal count
            count += 1
            if count == 2:
                raise RuntimeError(self.email, self.old, PASSWORD, generated[0].get_secret_value())

        with (patch.object(s, "_generate", return_value=generated), self.listen("commit", interrupt),
              self.assertRaises(p.CredentialsUnavailable) as failure):
            await self.login()
        self.assertEqual(count, 2)
        self.assertTrue(failure.exception.__context__ is None)
        self.assertTrue(failure.exception.__cause__ is None)
        self.assertEqual(str(failure.exception), "Credential service unavailable")
        self.assertTrue(before == self.state())
        self.assertFalse(self.rows() or self.events())

    async def test_lost_commit_acknowledgement_never_retries_or_releases_secret(self):
        dialect = self.engine.sync_engine.dialect
        commit = dialect.do_commit
        count = 0

        def lost(connection):
            nonlocal count
            commit(connection)
            count += 1
            if count == 2:
                raise RuntimeError("Synthetic lost acknowledgement")

        with patch.object(dialect, "do_commit", lost), patch.object(s, "_IssuedSession") as result:
            with self.assertRaises(p.CredentialsUnavailable) as failure:
                await self.login()
            result.assert_not_called()
        self.assertIsNone(failure.exception.__context__)
        self.assertEqual(count, 2)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual([e.event_type for e in self.events()], ["LOGIN"])
        with self.assertRaises(c.InvalidCredentials):
            await self.service.login(email=self.email, password=PASSWORD + "!")
        self.assertEqual(len(self.rows()), 1)
