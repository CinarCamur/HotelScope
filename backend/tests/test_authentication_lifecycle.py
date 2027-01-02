"""HS46-R01/R02/R10/R11 on the released, isolated PostgreSQL project."""

import asyncio
import re
import unittest
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch
from uuid import UUID, uuid4

import sqlalchemy as sa

from app.authentication import sessions
from app.authentication.credentials import InvalidCredentials
from app.authentication.passwords import CredentialsUnavailable, PasswordRejected
from tests import test_account_codes as codes
from tests.isolated import RUN_ID, hotel
from tests.test_administration import AdminFixture, REFER, REINSTATE, SUSPEND


COMPROMISE = "SELECT public.auth_compromise(%s,%s,%s)"
REPLACE = "SELECT public.auth_replacement_issue(%s,%s,%s,%s,%s)"


@unittest.skipUnless(RUN_ID, "Requires compose.integrity.yaml")
class ReplacementBrowser(codes.CodeFixtures, unittest.TestCase):
    """Exercise the actual operator terminal and the unchanged public envelope."""

    setUp = codes.BrowserCodes.setUp
    post = codes.BrowserCodes.post
    sign_in = codes.BrowserCodes.sign_in
    cli = codes.Operator.cli

    def test_compromise_to_fresh_login(self):
        self.pending()
        old = codes.PASSWORD + "\u00e9"
        self.post("activate", self.grant(codes.ACTIVATE), 204, old)
        activated = self.account_status().activated_at
        self.assertEqual(self.sign_in(self.email, old).status_code, 200)
        previous = self.grant()
        subject = self.subject
        self.cli("compromise", self.actor, subject, f"compromise {subject}")
        ref = self.events()[-1].request_id
        self.assertEqual(self.events()[-1].reason_code, "COMPROMISE")
        self.assertIsNotNone(self.rows()[0].revoked_at)
        self.assertEqual(self.client.get("/auth/me").status_code, 401)
        self.assertEqual(self.sign_in(self.email, old).status_code, 401)
        self.grant(codes.RESET, False)
        self.grant(codes.ACTIVATE, False)
        self.grant("SUSPENDED_RESET", False)
        self.post("password/reset", previous)
        self.post("password/reset", sessions._generate()[0].get_secret_value())
        self.cli("reinstate", self.actor, subject, ref, "none",
                 f"reinstate {subject} {ref} reviewed none", success=False)
        self.cli("replacement", self.actor, subject, ref, "no", success=False)
        command = ("replacement", self.actor, subject, ref, f"replacement {subject} {ref}")
        obsolete, current = [re.search(r"Private code: ([\w-]{43})", self.cli(*command))[1] for _ in range(2)]
        token, = [t for t in self.codes() if not t.used_at and not t.revoked_at]
        self.assertEqual(token.purpose, "SUSPENDED_RESET")
        self.assertTrue(token.token_digest == sessions._digest(current))
        self.assertEqual(token.expires_at - token.created_at, timedelta(minutes=15))
        event = self.events()[-1]
        self.assertEqual((event.event_type, event.reason_code), ("RESET_ISSUE", "COMPROMISE"))
        self.assertIn("Recorded: RESET_ISSUE", self.cli("receipt", self.actor, subject, event.request_id))
        self.cli("receipt", uuid4(), subject, event.request_id, success=False)
        before = self.security_state()
        self.post("password/reset", obsolete)
        self.post("activate", current)
        for bad in ("short", "correct horse battery staple", old, codes.PASSWORD + "e\u0301"):
            self.post("password/reset", current, password=bad)
        self.assertTrue(before == self.security_state())
        self.post("password/reset", current, 204)
        self.post("password/reset", current)
        self.assertEqual(self.account_status(), (False, activated, self.email, 0))
        self.assertEqual(len(self.rows()), 1)
        self.assertTrue(all(t.used_at or t.revoked_at for t in self.codes()))
        self.assertEqual((self.events()[-1].event_type, self.events()[-1].reason_code),
                         ("PASSWORD_RESET", "COMPROMISE"))
        self.assertEqual(self.sign_in(self.email, codes.NEW).status_code, 401)
        self.cli("replacement", *command[1:], success=False)
        self.cli("reinstate", self.actor, subject, ref, "none", f"reinstate {subject} {ref} reviewed none")
        self.assertEqual(self.client.get("/auth/me").status_code, 401)
        self.post("password/reset", previous)
        self.post("password/reset", current)
        self.assertEqual(self.sign_in(self.email, old).status_code, 401)
        self.assertEqual(self.sign_in(self.email, codes.NEW).status_code, 200)


class LifecycleFixture(AdminFixture):
    def suspend(self, subject, *, compromise=False):
        request = uuid4()
        args = (COMPROMISE, subject) if compromise else (SUSPEND, subject, True)
        self.assertTrue(self.call(*args, request=request))
        return request

    def issue(self, subject, suspension, allowed=True):
        secret, digest = sessions._generate()
        self.assertIs(self.call(REPLACE, subject, suspension, digest), allowed)
        return secret.get_secret_value()

    def redeem(self, code, password=codes.NEW):
        return self.auth.redeem(purpose=codes.RESET, code=code, new_password=password)

    @contextmanager
    def event_time(self, subject, instant):
        # Model a clock discontinuity only on newly inserted fixture evidence.
        # No UPDATE, trigger suppression, server clock or production time override.
        name = "fixture_" + subject.hex
        with self.owner.begin() as conn:
            conn.exec_driver_sql(f"""
                CREATE FUNCTION public.{name}() RETURNS trigger LANGUAGE plpgsql AS $fixture$
                BEGIN
                    NEW.occurred_at := '{instant.isoformat()}'::timestamptz;
                    RETURN NEW;
                END
                $fixture$;
                CREATE TRIGGER {name} BEFORE INSERT ON auth_events
                FOR EACH ROW WHEN (NEW.subject_user_id = '{subject}')
                EXECUTE FUNCTION public.{name}()
            """)
        try:
            yield
        finally:
            with self.owner.begin() as conn:
                conn.exec_driver_sql(f"DROP TRIGGER {name} ON auth_events; DROP FUNCTION public.{name}()")


class Replacement(LifecycleFixture):
    async def test_repeated_suspension_latest_review_and_new_compromise(self):
        subject = self.manager.user_id
        membership = [self.manager.id]
        before = self.members(subject)
        first = self.suspend(subject, compromise=True)
        stale = self.issue(subject, first)
        second = self.suspend(subject)
        self.issue(subject, first, False)
        self.assertFalse(self.call(REINSTATE, subject, second, membership))
        with self.assertRaises(InvalidCredentials):
            await self.redeem(stale)
        code = self.issue(subject, second)
        with self.assertRaises(InvalidCredentials):
            await self.auth.change_password(self.secret, current_password=self.password, new_password=codes.NEW)
        await self.redeem(code)
        self.assertEqual(self.members(subject), before)
        self.assertFalse(self.account(subject).is_active)
        self.assertFalse(self.call(REINSTATE, subject, first, membership))
        self.assertFalse(self.call(REINSTATE, subject, second, []))
        third = self.suspend(subject)
        self.assertTrue(self.call(REINSTATE, subject, third, membership))
        self.assertIsNone(await self.auth.lookup(self.secret))
        fourth = self.suspend(subject, compromise=True)
        self.assertFalse(self.call(REINSTATE, subject, fourth, membership))
        fresh = self.issue(subject, fourth)
        with self.assertRaises(PasswordRejected):
            await self.redeem(fresh)
        await self.redeem(fresh, codes.NEW + "!")
        self.assertTrue(self.call(REINSTATE, subject, fourth, membership))
        events = sorted((e for e in self.audit(subject) if e.reason_code == "COMPROMISE"),
                        key=lambda e: e.lifecycle_order)
        self.assertEqual([e.event_type for e in events], [
            "SUSPENSION", "RESET_ISSUE", "RESET_ISSUE", "PASSWORD_RESET",
            "SUSPENSION", "RESET_ISSUE", "PASSWORD_RESET",
        ])
        for event in events:
            self.assertEqual(event.operator_ref, None if event.event_type == "PASSWORD_RESET" else self.operator)

    async def test_special_authority_excludes_pending_deleted_and_ordinary(self):
        subject = self.person()
        self.issue(subject, uuid4(), False)
        ref = self.suspend(subject)
        self.issue(subject, ref, False)
        self.assertTrue(self.call(REINSTATE, subject, ref, []))
        await self.auth.login(email=self.account(subject).email, password=self.password)
        pending = self.person(active=False, activated=False)
        ref = self.suspend(pending, compromise=True)
        self.issue(pending, ref, False)
        self.assertFalse(self.call(REINSTATE, pending, ref, []))
        self.assertIsNone(self.account(pending).activated_at)
        self.issue(self.person(active=False, deleted=True), ref, False)
        self.assertFalse(self.call(COMPROMISE, subject, request=UUID(int=0)))

    async def test_expired_replacement_and_reset_issuance_budget(self):
        subject = self.person()
        self.assertTrue(self.call(codes.ISSUE, subject, codes.RESET, sessions._generate()[1]))
        ref = self.suspend(subject, compromise=True)
        expired, digest = sessions._generate()
        with self.owner.begin() as conn:
            conn.exec_driver_sql("""
                WITH code AS (
                    INSERT INTO auth_tokens(id,user_id,purpose,token_digest,created_at,expires_at)
                    VALUES (gen_random_uuid(),%s,'SUSPENDED_RESET',%s,now()-interval '15 minutes',now())
                    RETURNING id,user_id,created_at
                )
                INSERT INTO auth_events(id,occurred_at,request_id,event_type,outcome,subject_user_id,operator_ref,reason_code)
                SELECT id,created_at,gen_random_uuid(),'RESET_ISSUE','SUCCESS',user_id,%s,'COMPROMISE' FROM code
            """, (subject, digest, self.operator))
        with self.assertRaises(InvalidCredentials):
            await self.redeem(expired.get_secret_value())
        self.assertFalse(self.call(REINSTATE, subject, ref, []))
        for _ in range(4):
            code = self.issue(subject, ref)
        self.issue(subject, ref, False)
        await self.redeem(code)
        self.assertTrue(self.call(REINSTATE, subject, ref, []))
        self.assertFalse(self.call(codes.ISSUE, subject, codes.RESET, sessions._generate()[1]))

    async def test_required_audit_rollback_and_retry(self):
        subject = self.person()
        ref = self.suspend(subject, compromise=True)
        code = self.issue(subject, ref)
        before = self.account(subject)
        with self.fail_event("PASSWORD_RESET"), self.assertRaises(CredentialsUnavailable):
            await self.redeem(code)
        self.assertTrue(before == self.account(subject))
        self.assertFalse(self.call(REINSTATE, subject, ref, []))
        await self.redeem(code)
        self.assertTrue(self.call(REINSTATE, subject, ref, []))

    async def test_suspension_blocks_prepared_redemption(self):
        subject = self.person()
        code = self.issue(subject, self.suspend(subject, compromise=True))
        ref = uuid4()
        with self.tool.begin() as gate:
            pid = gate.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
            self.assertTrue(gate.exec_driver_sql(SUSPEND, (subject, True, self.operator, ref)).scalar_one())
            async with self.wait_for_blocker(self.redeem(code), pid) as (task, _):
                gate.commit()
        with self.assertRaises(InvalidCredentials):
            await task
        self.assertFalse(self.call(REINSTATE, subject, ref, []))

    async def test_concurrent_redemptions_and_waiting_review(self):
        for competing_review in (False, True):
            subject = self.person()
            ref = self.suspend(subject, compromise=True)
            code = self.issue(subject, ref)
            self.db.execute(sa.text("LOCK TABLE auth_events IN SHARE MODE"))
            blocker = self.db.scalar(sa.select(sa.func.pg_backend_pid()))
            async with self.wait_for_blocker(self.redeem(code), blocker) as (leader, pid):
                rival = (asyncio.to_thread(self.call, REINSTATE, subject, ref, [])
                         if competing_review else self.redeem(code))
                async with self.wait_for_blocker(rival, pid) as (second, _):
                    self.assertFalse(leader.done() or second.done())
            await leader
            if competing_review:
                self.assertTrue(await second)
            else:
                with self.assertRaises(InvalidCredentials):
                    await second
            self.assertEqual(self.account(subject).is_active, competing_review)
            self.assertEqual(sum(e.event_type == "PASSWORD_RESET" for e in self.audit(subject)), 1)


class Ordering(LifecycleFixture):
    async def test_equal_and_backward_suspensions_require_latest_commit(self):
        subject = self.person()
        original = self.suspend(subject)
        instant = self.audit(subject)[0].occurred_at
        with self.event_time(subject, instant):
            tied = self.suspend(subject)
        self.assertFalse(self.call(REINSTATE, subject, original, []))
        with self.event_time(subject, instant - timedelta(days=2)):
            latest = self.suspend(subject, compromise=True)
        history = sorted(self.audit(subject), key=lambda e: e.lifecycle_order)
        self.assertEqual([e.request_id for e in history], [original, tied, latest])
        self.assertEqual(history[0].occurred_at, history[1].occurred_at)
        self.assertLess(history[2].occurred_at, instant)
        self.issue(subject, tied, False)
        await self.redeem(self.issue(subject, latest))
        for stale in (original, tied):
            self.assertFalse(self.call(REINSTATE, subject, stale, []))
        with self.event_time(subject, instant - timedelta(days=3)):
            self.assertTrue(self.call(REINSTATE, subject, latest, []))
        await self.auth.login(email=self.account(subject).email, password=codes.NEW)
        self.assertTrue(self.call(codes.ISSUE, subject, codes.RESET, sessions._generate()[1]))
        with self.owner.connect() as conn:
            for event in history:
                self.assertEqual(conn.exec_driver_sql("""
                    SELECT occurred_at,lifecycle_order FROM auth_events WHERE id=%s
                """, (event.id,)).one(), (event.occurred_at, event.lifecycle_order))

    async def test_referral_cannot_revive_when_clock_catches_up(self):
        for delta in (timedelta(), timedelta(days=1)):
            subject = self.person()
            key = self.refer(subject)
            issued = self.audit(subject)[0]
            with self.event_time(subject, issued.occurred_at - delta):
                ref = self.suspend(subject)
                self.assertTrue(self.call(REINSTATE, subject, ref, []))
            # Back in the original, unexpired window. The old event is
            # contemporaneous with or later than BOTH intervening events.
            self.assertIsNone(await self.admin.enroll(self.position | dict(referral=key)))
            self.assertFalse(self.members(subject))
            fresh = self.refer(subject)
            self.assertIsInstance(await self.admin.enroll(self.position | dict(referral=fresh)), UUID)

    async def test_backdated_reissue_supersedes_only_the_same_site(self):
        subject = self.person()
        first = self.refer(subject)
        with self.event_time(subject, self.now - timedelta(minutes=1)):
            current = self.refer(subject)
        self.refer(subject, self.foreign.id)
        self.assertIsNone(await self.admin.enroll(self.position | dict(referral=first)))
        self.assertIsInstance(await self.admin.enroll(self.position | dict(referral=current)), UUID)

    async def test_future_history_does_not_block_emergency_or_replacement(self):
        subject = self.person()
        with self.event_time(subject, self.now + timedelta(days=1)):
            ref = self.suspend(subject, compromise=True)
        latest = self.suspend(subject)
        self.issue(subject, ref, False)
        await self.redeem(self.issue(subject, latest))
        self.assertTrue(self.call(REINSTATE, subject, latest, []))
        self.refer(subject)


class CheckedAuthentication(LifecycleFixture):
    async def test_login_uses_checked_interface_and_confirmation_is_not_a_session(self):
        subject = self.person()
        params = dict(email=self.account(subject).email, password=self.password)
        statements = []

        def observe(conn, cursor, statement, *args):
            statements.append(statement)

        engine = self.auth_engine.sync_engine
        sa.event.listen(engine, "before_cursor_execute", observe)
        self.addCleanup(sa.event.remove, engine, "before_cursor_execute", observe)
        confirmation = await self.auth._credentials.verify(**params)
        self.assertEqual(confirmation.user_id, subject)
        self.assertFalse(hasattr(confirmation, "current_user_id"))
        self.assertFalse(any("auth_session_issue" in sql for sql in statements))
        self.assertFalse(self.audit(subject))
        self.assertEqual(sum("auth_lookup_versioned(" in sql for sql in statements), 2)
        statements.clear()
        issued = await self.auth.login(**params)
        self.assertEqual(issued.identity.current_user_id(), subject)
        self.assertEqual(sum("auth_session_issue_checked(" in sql for sql in statements), 1)
        self.assertFalse(any("auth_session_issue(" in sql for sql in statements))
        self.assertEqual(sum("auth_lookup_versioned(" in sql for sql in statements), 1)

    async def test_confirmation_and_issuance_reject_stale_generations_and_verifiers(self):
        subject = self.person()
        params = dict(email=self.account(subject).email, password=self.password)
        service = self.auth._credentials
        proof = await service._prove(**params)
        ref = self.suspend(subject)
        with self.assertRaises(InvalidCredentials):
            await service.verify(**params)
        self.assertTrue(self.call(REINSTATE, subject, ref, []))

        async def stale(saved):
            with patch.object(service, "_prove", return_value=saved):
                for operation in (service.verify, self.auth.login):
                    with self.assertRaises(InvalidCredentials):
                        await operation(**params)
            with self.owner.connect() as conn:
                self.assertFalse(conn.exec_driver_sql("""
                    SELECT EXISTS(SELECT FROM auth_sessions WHERE user_id=%s)
                """, (subject,)).scalar_one())

        await stale(proof)
        proof = await service._prove(**params)
        self.assertEqual((await service.verify(**params)).user_id, subject)
        secret, digest = sessions._generate()
        self.assertTrue(self.call(codes.ISSUE, subject, codes.RESET, digest))
        await self.redeem(secret.get_secret_value())
        await stale(proof)
        with self.assertRaises(InvalidCredentials):
            await service.verify(**params)
        params["password"] = codes.NEW
        self.assertEqual((await service.verify(**params)).user_id, subject)
        self.assertEqual((await self.auth.login(**params)).identity.current_user_id(), subject)


class ReferralQuota(LifecycleFixture):
    def attempt(self, subject, site=None):
        return self.call(REFER, subject, site or self.local.id, sessions._generate()[1])

    async def test_five_reconciliations_do_not_spend_capacity(self):
        subject = self.person()
        jobs = [self.member("HOTEL_MANAGER", site=self.save(hotel()), user_id=subject).id for _ in range(5)]
        self.db.commit()
        ref = self.suspend(subject)
        self.assertTrue(self.call(REINSTATE, subject, ref, jobs))
        self.assertCountEqual([e.membership_id for e in self.audit(subject) if e.event_type == "ENROLLMENT"], jobs)
        for _ in range(5):
            self.refer(subject)
        self.assertFalse(self.attempt(subject))

    async def test_mixed_restore_and_issuance_across_lifecycle(self):
        subject = self.person()
        for _ in range(4):
            self.refer(subject)
        with self.owner.begin() as conn:
            conn.exec_driver_sql("""
                INSERT INTO auth_events(id,occurred_at,request_id,event_type,outcome,reason_code,subject_user_id,operator_ref)
                SELECT gen_random_uuid(),clock_timestamp(),request_id,'ENROLLMENT','SUCCESS','RESTORE',
                       subject_user_id,%s FROM auth_events WHERE subject_user_id=%s AND event_type='ENROLLMENT'
            """, (self.operator, subject))
        ref = self.suspend(subject)
        self.assertTrue(self.call(REINSTATE, subject, ref, []))
        self.refer(subject, self.foreign.id)
        self.assertFalse(self.attempt(subject))
        self.assertTrue(self.call(codes.ISSUE, subject, codes.RESET, sessions._generate()[1]))

    async def test_rolling_window_and_future_issuance(self):
        subject = self.person()
        with self.event_time(subject, self.now - timedelta(minutes=15)):
            for _ in range(5):
                self.refer(subject)
        with self.event_time(subject, self.now + timedelta(minutes=1)):
            self.refer(subject)
        for _ in range(4):
            self.refer(subject)
        self.assertFalse(self.attempt(subject))
        self.assertEqual(len(self.audit(subject)), 10)

    async def test_rejection_failed_audit_and_rollback_are_free(self):
        subject = self.person()
        self.assertFalse(self.attempt(subject, uuid4()))
        with self.fail_event("ENROLLMENT"), self.assertRaises(sa.exc.IntegrityError):
            self.refer(subject)
        with self.tool.connect() as conn:
            self.assertTrue(conn.exec_driver_sql(REFER, (
                subject, self.local.id, sessions._generate()[1], self.operator, uuid4(),
            )).scalar_one())
            conn.rollback()
        self.assertFalse(self.audit(subject))
        for _ in range(5):
            self.refer(subject)
        self.assertFalse(self.attempt(subject))
        self.assertEqual(len(self.audit(subject)), 5)

    async def test_concurrent_fifth_slot_after_commit_and_rollback(self):
        for commit in (True, False):
            subject = self.person()
            for _ in range(4):
                self.refer(subject)
            with self.tool.begin() as gate:
                pid = gate.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
                self.assertTrue(gate.exec_driver_sql(REFER, (
                    subject, self.local.id, sessions._generate()[1], self.operator, uuid4(),
                )).scalar_one())
                rival = asyncio.to_thread(self.attempt, subject, self.foreign.id)
                async with self.wait_for_blocker(rival, pid) as (task, _):
                    if commit:
                        gate.commit()
                    else:
                        gate.rollback()
            self.assertIs(await task, not commit)
            self.assertFalse(self.attempt(subject))
            self.assertEqual(len(self.audit(subject)), 5)
