"""Committed synthetic global accounts, only on the guarded disposable cluster."""

import asyncio
import os
import unittest
from dataclasses import asdict
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from argon2 import PasswordHasher
from sqlalchemy.orm import Session

from app.authentication import credentials as c
from app.authentication import passwords as p
from app.database import database_url
from app.models import AuthEvent, AuthSession, User
from tests.isolated import RUN_ID, check_server, check_url, user, verified_engine


PASSWORD = "Sunlit ferry to İzmir 🛳"
OLD = PasswordHasher(memory_cost=19456, time_cost=2, parallelism=1)


@unittest.skipUnless(RUN_ID, "Requires compose.integrity.yaml")
class CredentialTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.service = await self.enterAsyncContext(c.credential_service())
        self.engine = self.service._sessions.kw["bind"]
        check_url(self.engine.url, "hotelscope_auth")
        async with self.engine.connect() as connection:
            await connection.run_sync(check_server, "hotelscope_auth")
        role = "hotelscope_migrator"
        self.owner = verified_engine(database_url.set(
            username=role, password=os.environ["MIGRATION_PASSWORD"],
        ), role)
        self.addCleanup(self.owner.dispose)
        self.email = f"Desk+{uuid4()}@example.invalid"
        self.current = (await p.hash_password(PASSWORD)).get_secret_value()
        self.old = await asyncio.to_thread(OLD.hash, PASSWORD)
        self.subject = self.insert(self.email, self.current)

    def insert(self, email, verifier, *, active=True, deleted=False, legacy=False):
        with Session(self.owner) as session, session.begin():
            row = user(email)
            row.password_hash = verifier
            row.is_active = active
            if deleted:
                row.deleted_at = session.scalar(sa.select(sa.func.clock_timestamp()))
                row.deleted_by = self.subject
            session.add(row)
            session.flush()
            if not legacy:
                row.activated_at = row.created_at
            return row.id

    def update(self, **changes):
        with self.owner.begin() as connection:
            connection.execute(sa.update(User).where(User.id == self.subject).values(**changes))

    def state(self, subject=None):
        with self.owner.connect() as connection:
            return connection.execute(sa.select(
                User.password_hash, User.email, User.is_active, User.activated_at,
                User.updated_at, User.last_login_at, User.deleted_at,
            ).where(User.id == (subject or self.subject))).one()

    def events(self):
        with self.owner.connect() as connection:
            return connection.execute(sa.select(
                AuthEvent.event_type, AuthEvent.outcome, AuthEvent.actor_user_id, AuthEvent.request_id,
            ).where(AuthEvent.subject_user_id == self.subject)).all()

    async def verify(self, email=None, password=PASSWORD):
        return await self.service.verify(email=email or self.email, password=password)

    async def denied(self, **inputs):
        with self.assertRaises(c.InvalidCredentials) as failure:
            await self.verify(**inputs)
        self.assertEqual(str(failure.exception), "Invalid credentials")
        self.assertIsNone(failure.exception.__context__)

    async def test_membership_free_proof_only(self):
        before = self.state()
        result = await self.verify(email=f"  {self.email.upper()}\t")
        self.assertEqual(asdict(result), {"user_id": self.subject})
        self.assertFalse(hasattr(result, "current_user_id"))
        self.assertTrue(self.state() == before)
        self.assertEqual(self.events(), [])
        with self.owner.connect() as conn:
            self.assertIsNone(conn.scalar(sa.select(AuthSession.id).where(AuthSession.user_id == self.subject)))
        await self.denied(email=self.email.replace("+", "."))

    async def test_uniform_denial_and_dummy_work(self):
        with patch.object(p, "_verify", wraps=p._verify) as work:
            await self.denied(password=PASSWORD + "!")
            await self.denied(email=f"{uuid4()}@example.invalid")
            for attributes in (
                {"active": False}, {"active": False, "deleted": True},
                {"legacy": True}, {"active": False, "legacy": True},
            ):
                email = f"{uuid4()}@example.invalid"
                subject = self.insert(email, self.old, **attributes)
                before = self.state(subject)
                await self.denied(email=email)
                self.assertTrue(self.state(subject) == before)
            self.assertEqual(work.call_count, 6)
            self.assertTrue(all(call.args[1] == "" for call in work.call_args_list[1:]))
        self.assertEqual(self.events(), [])

    async def test_invalid_stored_credentials(self):
        for invalid in ("not-an-encoding", "x" * 4096, self.old.replace("19456", "90000")):
            self.update(password_hash=invalid)
            await self.denied()
            self.assertTrue(self.state().password_hash == invalid)
        self.assertEqual(self.events(), [])

    async def test_auth_role_denials_and_business_separation(self):
        self.assertTrue(self.engine.sync_engine.hide_parameters)
        for statement in (
            "SELECT password_hash FROM public.users",
            "UPDATE public.users SET password_hash = 'unused' WHERE false",
            "SELECT * FROM public.auth_events", "SELECT * FROM public.hotel_memberships",
            # STRICT can short-circuit NULL arguments without executing the function.
            "SELECT public.auth_create_pending(gen_random_uuid(), 'Test', 'Only', "
            "'denied@example.invalid', 'invalid', gen_random_uuid(), gen_random_uuid())",
        ):
            with self.assertRaises(sa.exc.DBAPIError, msg=statement) as failure:
                async with self.engine.begin() as conn:
                    await conn.execute(sa.text(statement))
            self.assertEqual(failure.exception.orig.sqlstate, "42501")
        self.assertEqual(self.engine.pool.checkedout(), 0)

    async def test_rehash_once_with_redacted_logging(self):
        self.update(password_hash=self.old)
        await self.denied(password=PASSWORD + "!")
        self.assertTrue(self.state().password_hash == self.old)
        with self.assertNoLogs("sqlalchemy.engine", level="DEBUG"):
            self.assertEqual((await self.verify()).user_id, self.subject)
            self.assertEqual((await self.verify()).user_id, self.subject)
        state = self.state()
        self.assertIsNone(state.last_login_at)
        self.assertFalse(p._HASHER.check_needs_rehash(state.password_hash))
        event, = self.events()
        self.assertEqual(tuple(event[:3]), ("REHASH", "SUCCESS", self.subject))
        self.assertEqual(event.request_id.version, 4)

    async def test_change_while_checking_current_hash(self):
        async def replace(*args):
            self.assertEqual(self.engine.pool.checkedout(), 0)
            self.update(password_hash=self.old)
            return await p._verify_password(*args)

        with patch.object(c, "_verify_password", replace):
            await self.denied()
        self.assertTrue(self.state().password_hash == self.old)
        self.assertEqual(self.events(), [])

    async def test_rehash_waits_for_reset_and_cannot_overwrite_it(self):
        self.update(password_hash=self.old)
        newer = (await p.hash_password(PASSWORD + " new")).get_secret_value()
        with self.owner.begin() as conn:
            pid = conn.scalar(sa.text("SELECT pg_backend_pid()"))
            conn.execute(sa.update(User).where(User.id == self.subject).values(password_hash=newer))
            task = asyncio.create_task(self.denied())
            async with asyncio.timeout(1.4):
                while not conn.scalar(sa.text("""
                    SELECT EXISTS (SELECT FROM pg_stat_activity
                                   WHERE :pid = ANY(pg_blocking_pids(pid)))
                """), {"pid": pid}):
                    await asyncio.sleep(0.01)
        await task
        self.assertTrue(self.state().password_hash == newer)
        self.assertEqual(self.events(), [])

    async def test_rename_rolls_back_rehash_and_suspension_denies(self):
        self.update(password_hash=self.old)

        async def change(*args):
            self.update(**changes)
            return await p._verify_password(*args)

        for changes in ({"email": f"{uuid4()}@example.invalid"}, {"is_active": False}):
            self.update(email=self.email)
            with patch.object(c, "_verify_password", change):
                await self.denied()
            self.assertTrue(self.state().password_hash == self.old)
            self.assertEqual(self.events(), [])

    async def test_concurrent_rehash_has_one_winner(self):
        self.update(password_hash=self.old)
        barrier = asyncio.Barrier(2)

        async def synchronize(*args):
            result = await p._verify_password(*args)
            await asyncio.wait_for(barrier.wait(), 5)
            return result

        with patch.object(c, "_verify_password", synchronize):
            results = await asyncio.gather(self.verify(), self.verify(), return_exceptions=True)
        self.assertCountEqual([type(r) for r in results], [c.VerifiedCredential, c.InvalidCredentials])
        self.assertEqual(len(self.events()), 1)
        self.assertEqual((await self.verify()).user_id, self.subject)

    async def test_commit_failure_sanitized_and_resources_reusable(self):
        self.update(password_hash=self.old)
        before = self.state()
        commits = 0

        def interrupt(connection):
            nonlocal commits
            commits += 1
            if commits == 2:
                raise RuntimeError(self.old)

        sa.event.listen(self.engine.sync_engine, "commit", interrupt)
        try:
            with self.assertRaises(p.CredentialsUnavailable) as failure:
                await self.verify()
        finally:
            sa.event.remove(self.engine.sync_engine, "commit", interrupt)
        self.assertIsNone(failure.exception.__context__)
        self.assertNotIn("$argon2", repr(failure.exception))
        self.assertTrue(self.state() == before)
        self.assertEqual(self.events(), [])
        self.assertEqual(self.engine.pool.checkedout(), 0)
        self.assertEqual((await self.verify()).user_id, self.subject)

    async def test_outage_and_disposal(self):
        async with c.credential_service() as service:
            engine = service._sessions.kw["bind"]
            pool = engine.pool
            with patch.object(c, "_lookup", side_effect=sa.exc.OperationalError(
                "synthetic", {"email": self.email}, RuntimeError(self.old),
            )):
                with self.assertRaises(p.CredentialsUnavailable) as failure:
                    await service.verify(email=self.email, password=PASSWORD)
            self.assertIsNone(failure.exception.__context__)
            self.assertEqual(str(failure.exception), "Credential service unavailable")
            self.assertEqual((await service.verify(email=self.email, password=PASSWORD)).user_id, self.subject)
        self.assertIsNot(engine.pool, pool)
        self.assertEqual(pool.checkedout(), 0)
