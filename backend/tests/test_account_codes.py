"""Global employee lifecycle on the guarded PG17 project only."""

import asyncio
import base64
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import unittest
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func

from app.authentication import operator, passwords, sessions
from app.authentication.credentials import InvalidCredentials
from app.database import database_url
from app.main import app
from tests.isolated import RUN_ID, verified_engine
from tests.test_authentication_http import COOKIE, HEADERS, ORIGIN
from tests.test_session_service import PASSWORD, SessionFixtures


ACTIVATE = "ACTIVATION"
RESET = "PASSWORD_RESET"
ISSUE = "SELECT public.auth_code_issue(%s,%s,%s,%s,%s)"
NEW = PASSWORD + "!"


class CodeFixtures(SessionFixtures):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        role = "hotelscope_operator"
        cls.operator = verified_engine(database_url.set(
            username=role, password=os.environ["INTEGRITY_OPERATOR_PASSWORD"],
        ), role)
        cls.addClassCleanup(cls.operator.dispose)
        cls.actor = uuid4()

    def pending(self):
        self.subject, self.email = uuid4(), f"{uuid4()}@example.invalid"
        with self.operator.begin() as conn:
            self.assertEqual(conn.exec_driver_sql("""
                SELECT auth_create_pending(%s,'New','Employee',%s,%s,%s,%s)
            """, (self.subject, self.email, self.current, self.actor, uuid4())).scalar_one(), self.subject)

    def grant(self, kind=RESET, allowed=True, actor=None):
        secret, digest = sessions._generate()
        with self.operator.begin() as conn:
            result = conn.exec_driver_sql(
                ISSUE, (self.subject, kind, digest, actor or self.actor, uuid4()),
            ).scalar_one()
            self.assertIs(result, allowed)
        return secret.get_secret_value()

    def account_status(self):
        with self.owner.connect() as conn:
            return conn.exec_driver_sql("""
                SELECT is_active,activated_at,email,
                    (SELECT count(*) FROM hotel_memberships WHERE user_id=users.id) AS memberships
                FROM users WHERE id=%s
            """, (self.subject,)).one()

    def event(self, name, conn):
        conn.exec_driver_sql("""
            INSERT INTO auth_events(id,occurred_at,request_id,event_type,outcome,subject_user_id,operator_ref)
            VALUES (gen_random_uuid(),clock_timestamp(),gen_random_uuid(),%s,'SUCCESS',%s,%s)
        """, (name, self.subject, self.actor))

    def enroll(self):
        with self.owner.begin() as conn:
            conn.exec_driver_sql("""
                WITH hotel AS (
                    INSERT INTO hotels(id,name,country_code,city,timezone,created_at,updated_at)
                    VALUES (gen_random_uuid(),'Codes','TR','Synthetic','UTC',now(),now()) RETURNING id
                )
                INSERT INTO hotel_memberships(id,hotel_id,user_id,role_id,joined_at,created_at,updated_at)
                SELECT gen_random_uuid(),hotel.id,%s,roles.id,now(),now(),now()
                FROM hotel,roles WHERE code='HOTEL_MANAGER'
            """, (self.subject,))

    def expired_fixture(self, seconds=0):
        # A valid issue pair with an exact, controlled database deadline.
        secret, digest = sessions._generate()
        with self.owner.begin() as conn:
            return secret.get_secret_value(), conn.exec_driver_sql("""
                WITH token AS (
                    INSERT INTO auth_tokens(id,user_id,purpose,token_digest,created_at,expires_at)
                    VALUES (gen_random_uuid(),%s,'PASSWORD_RESET',%s,
                        now()+make_interval(secs => %s)-interval '15 minutes',now()+make_interval(secs => %s))
                    RETURNING id,user_id,created_at,expires_at
                ), evidence AS (
                    INSERT INTO auth_events(id,occurred_at,request_id,event_type,outcome,subject_user_id,operator_ref)
                    SELECT id,created_at,gen_random_uuid(),'RESET_ISSUE','SUCCESS',user_id,%s
                    FROM token
                )
                SELECT expires_at FROM token
            """, (self.subject, digest, seconds, seconds, self.actor)).scalar_one()


@unittest.skipUnless(RUN_ID, "Requires compose.integrity.yaml")
class Operator(CodeFixtures, unittest.TestCase):
    def cli(self, action, *lines, success=True):
        import pty

        env = {key: os.environ[key] for key in ("POSTGRES_HOST", "POSTGRES_DB", "PATH")}
        env["OPERATOR_PASSWORD"] = os.environ["INTEGRITY_OPERATOR_PASSWORD"]
        master, slave = pty.openpty()
        try:
            with subprocess.Popen(
                [sys.executable, "-m", "app.authentication.operator", action],
                stdin=slave, stdout=slave, stderr=subprocess.PIPE, env=env,
            ) as child:
                os.write(master, ("\n".join(map(str, lines)) + "\n").encode())
                try:
                    _, errors = child.communicate(timeout=12)
                except subprocess.TimeoutExpired:
                    child.kill()
                    raise
                output = os.read(master, 4096).decode()
                self.assertEqual(child.returncode, 0 if success else 1)
                self.assertTrue(not errors if success else errors.startswith(b"Operation unconfirmed."))
                self.assertTrue(all(value not in output + errors.decode() for value in (
                    env["OPERATOR_PASSWORD"], "Traceback", "$argon2", "psycopg",
                )))
                self.assertEqual(output.count("Private code:"),
                                 int(success and action in ("activation", "recovery", "replacement")))
                return output
        finally:
            os.close(master)
            os.close(slave)

    def test_private_creation_and_email_reservation(self):
        email = f"Pending+{uuid4()}@example.invalid"
        args = (self.actor, f"  {email} ", "New", "Employee", f"create {email}")
        output = self.cli("create", *args)
        self.subject = UUID(re.search(r"employee ([\w-]+) /", output)[1])
        self.assertEqual(self.account_status(), (False, None, email, 0))
        self.assertTrue(passwords._supported(self.state().password_hash))
        self.assertFalse(self.codes() or self.rows())
        event, = self.events()
        self.assertEqual(event.event_type, "ACCOUNT_CREATE")
        self.assertIn("Recorded: ACCOUNT_CREATE", self.cli("receipt", self.actor, self.subject, event.request_id))
        self.cli("create", self.actor, email.lower(), "New", "Employee", f"create {email.lower()}", success=False)
        self.update(deleted_at=func.now(), deleted_by=self.subject)
        self.cli("create", *args, success=False)
        self.grant(ACTIVATE, False)
        self.assertEqual([event], self.events())

    def test_cli_delivery_replacement_and_scoped_receipts(self):
        for action in ("activation", "recovery"):
            if action == "activation":
                self.pending()
            else:
                self.subject, _ = self.account()
            for _ in range(2):
                output = self.cli(action, self.actor, self.subject, f"{action} {self.subject}")
                code, = re.findall(r"Private code: ([\w-]{43})", output)
                self.assertEqual(output.count(code), 1)
                current, = [t for t in self.codes() if not t.revoked_at]
                self.assertTrue(hashlib.sha256(base64.urlsafe_b64decode(code + "=")).digest() == current.token_digest)
                ref = self.events()[-1].request_id
                self.assertTrue(code not in self.cli("receipt", self.actor, self.subject, ref))
                self.cli("receipt", uuid4(), self.subject, ref, success=False)
            self.assertEqual(len(self.codes()), 2)

    def test_attribution_and_confirmation_fail_closed(self):
        self.pending()
        self.cli("activation", "", success=False)
        self.cli("activation", self.actor, self.subject, "no", success=False)
        self.cli("recovery", self.actor, self.subject, f"recovery {self.subject}", success=False)
        self.grant(ACTIVATE, False, UUID(int=0))
        self.assertFalse(self.codes())
        result = subprocess.run([sys.executable, "-m", "app.authentication.operator", "activation", "unexpected"],
                                capture_output=True, stdin=subprocess.DEVNULL)
        self.assertTrue(result.returncode and not result.stdout and b"unexpected" not in result.stderr)

    def test_cli_rejected_and_lost_issuance_acknowledgement(self):
        self.pending()
        original = operator.connect
        for committed in (False, True):
            @contextmanager
            def interrupted(*args):
                with original(*args) as conn:
                    yield conn
                    if not committed:
                        raise RuntimeError("sensitive failure")
                raise RuntimeError("lost acknowledgement")

            with (patch.dict(os.environ, OPERATOR_PASSWORD=os.environ["INTEGRITY_OPERATOR_PASSWORD"]),
                  patch.object(operator, "connect", interrupted),
                  patch.object(operator, "_prompt", side_effect=[
                      str(self.actor), str(self.subject), f"activation {self.subject}",
                  ]), patch("builtins.print") as output, self.assertRaises(RuntimeError)):
                asyncio.run(operator._run("activation"))
            self.assertEqual(output.call_count, 1)
            self.assertTrue(output.call_args.args[0].startswith("Database "))
            self.assertEqual(len(self.codes()), int(committed))
            self.assertEqual(len(self.events()), 1 + int(committed))

    def test_lifetimes_replacement_history_and_issue_budget(self):
        self.subject, _ = self.account()
        self.expired_fixture()
        for kind, lifetime in ((RESET, timedelta(minutes=15)), (ACTIVATE, timedelta(hours=24))):
            if kind == ACTIVATE:
                self.pending()
            for _ in range(5):
                code = self.grant(kind)
                token, = [t for t in self.codes() if not t.revoked_at]
                self.assertEqual(token.expires_at - token.created_at, lifetime)
                self.assertTrue(token.token_digest == sessions._digest(code))
            before = self.security_state()
            self.grant(kind, False)
            self.assertTrue(before == self.security_state())
            self.assertEqual(sum(t.revoked_at is not None for t in self.codes()), 4 + (kind == RESET))

    def test_legacy_and_inconsistent_evidence(self):
        for active, activated, deleted in ((True, False, False), (False, False, False),
                                           (False, True, False), (False, True, True)):
            self.subject, _ = self.account(active, activated, deleted)
            for purpose in (ACTIVATE, RESET, "LOGIN"):
                self.grant(purpose, False)
            self.assertFalse(self.codes())
        for event in ("ACCOUNT_CREATE", "ENROLLMENT", "SUSPENSION"):
            self.pending()
            with self.owner.begin() as conn:
                self.event(event, conn)
            self.grant(ACTIVATE, False)


@unittest.skipUnless(RUN_ID, "Requires compose.integrity.yaml")
class BrowserCodes(CodeFixtures, unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, AUTH_PROFILE="loopback", AUTH_ORIGIN=ORIGIN))
        self.client = self.enterContext(TestClient(app, base_url=ORIGIN))

    def post(self, path, code, status=422, password=NEW):
        result = self.client.post("/auth/" + path, headers=HEADERS, json={"code": code, "new_password": password})
        self.assertEqual(result.status_code, status)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertNotIn("set-cookie", result.headers)
        if status == 204:
            self.assertFalse(result.content)
        elif status == 422:
            self.assertEqual(result.json(), {"detail": "Invalid input"})
        return result

    def sign_in(self, email, password):
        return self.client.post("/auth/login", headers=HEADERS, json={"email": email, "password": password})

    def test_first_activation_password_policy_and_login(self):
        self.pending()
        code = self.grant(ACTIVATE)
        self.assertEqual(self.sign_in(self.email, PASSWORD).status_code, 401)
        self.post("password/reset", code)
        for bad in ("x" * 14, "correct horse battery staple", "x" * 129):
            self.post("activate", code, password=bad)
        self.post("activate", code, 204, NEW + "e\u0301")
        self.post("activate", code)
        self.assertFalse(self.rows())
        self.assertEqual(self.account_status(), (True, self.codes()[0].used_at, self.email, 0))
        self.assertEqual([e.event_type for e in self.events()], ["ACCOUNT_CREATE", "ACTIVATION_ISSUE", ACTIVATE])
        self.assertEqual(self.sign_in(self.email, NEW + "\u00e9").json()["hotels"], [])

    def test_unrelated_cookie_unchanged_and_reset_cookie_stale(self):
        other, email = self.account()
        self.assertEqual(self.sign_in(email, PASSWORD).status_code, 200)
        cookie = self.client.cookies[COOKIE]
        self.pending()
        self.post("activate", self.grant(ACTIVATE), 204)
        self.post("password/reset", self.grant(), 204)
        self.assertEqual(self.client.get("/auth/me").json()["user_id"], str(other))
        self.subject = other
        self.post("password/reset", self.grant(), 204)
        self.assertTrue(cookie == self.client.cookies[COOKIE])
        self.assertEqual(self.client.get("/auth/me").status_code, 401)

    def test_expired_revoked_deleted_suspended_and_retained_access(self):
        self.subject, _ = self.account()
        self.post("password/reset", self.expired_fixture()[0])
        old = self.grant()
        fresh = self.grant()
        self.post("password/reset", old)
        self.update(is_active=False)
        self.post("password/reset", fresh)
        for state in ("membership", "suspension", "deletion"):
            self.pending()
            code = self.grant(ACTIVATE)
            if state == "membership":
                self.enroll()
            elif state == "suspension":
                with self.owner.begin() as conn:
                    self.event("SUSPENSION", conn)
            else:
                self.update(deleted_at=func.now(), deleted_by=self.subject)
            before = self.security_state(), self.account_status()
            self.post("activate", code)
            self.grant(ACTIVATE, False)
            self.assertTrue(before == (self.security_state(), self.account_status()))

    def test_browser_envelope_and_redaction(self):
        data = {"code": "A" * 43, "new_password": NEW}
        for path in ("/auth/activate", "/auth/password/reset"):
            for headers in ({}, {"Origin": ORIGIN}, {"X-HotelScope-Request": "1"},
                            HEADERS | {"Origin": "https://invalid.test"}, HEADERS | {"Host": "invalid.test"}):
                self.assertEqual(self.client.post(path, headers=headers, json=data).status_code, 403)
            for raw, media in (("{", "application/json"), (json.dumps(data), "text/plain"),
                               ('{"code":"\\ud800","new_password":"x"}', "application/json"),
                               ("x" * 16385, "application/json"), ('{"code":"a","code":"b"}', "application/json"),
                               (json.dumps(data | {"id": "secret"}), "application/json"), ("{}", "application/json")):
                result = self.client.post(path, content=raw, headers=HEADERS | {"Content-Type": media})
                self.assertEqual(result.status_code, 422)
                self.assertEqual(result.json(), {"detail": "Invalid input"})
                self.assertEqual(result.headers["cache-control"], "no-store")
            for code in ("", "A" * 42 + "B", "A" * 44, "+" * 43):
                self.post(path[6:], code)
            redirect = self.client.post(path + "/", headers=HEADERS, json=data, follow_redirects=False)
            self.assertEqual(redirect.status_code, 404)
            self.assertEqual(redirect.headers["cache-control"], "no-store")

    def test_code_cooldown_and_peer_charges(self):
        code = sessions._generate()[0].get_secret_value()
        for _ in range(5):
            self.post("activate", code)
        self.assertIn("retry-after", self.post("activate", code, 429).headers)
        throttle = app.state.authentication.throttle
        self.assertTrue(code not in repr(throttle._accounts))
        for _ in range(24):
            self.post("password/reset", "malformed")
        self.post("password/reset", code, 429)

    def test_worker_outage_releases_reservation(self):
        self.pending()
        code = self.grant(ACTIVATE)
        with patch.object(sessions, "hash_password", side_effect=RuntimeError(code + NEW)):
            result = self.post("activate", code, 503)
        self.assertEqual(result.json(), {"detail": "Authentication unavailable"})
        self.assertFalse(app.state.authentication.throttle._accounts)
        self.post("activate", code, 204)

    def test_actual_vite_activation_and_reset(self):
        self.pending()
        conn = http.client.HTTPConnection("frontend", 5173, timeout=8)
        self.addCleanup(conn.close)
        headers = HEADERS | {"Host": "localhost:5173", "Content-Type": "application/json"}
        for path, kind in (("activate", ACTIVATE), ("password/reset", RESET)):
            conn.request("POST", "/api/auth/" + path, json.dumps({"code": self.grant(kind), "new_password": NEW}),
                         headers)
            result = conn.getresponse()
            self.assertEqual((result.status, result.read()), (204, b""))
            self.assertEqual(result.headers["cache-control"], "no-store")
            self.assertNotIn("set-cookie", result.headers)
        self.assertFalse(self.rows())
        self.assertEqual(self.sign_in(self.email, NEW).status_code, 200)


@unittest.skipUnless(RUN_ID, "Requires compose.integrity.yaml")
class RedemptionTransactions(CodeFixtures, unittest.IsolatedAsyncioTestCase):
    def redeem(self, code, kind=RESET):
        return self.service.redeem(purpose=kind, code=code, new_password=NEW)

    async def blocked(self, operation, blocker):
        """Return only after the restricted backend is observably waiting on this exact connection."""
        pids = set()

        def record(conn, cursor, sql, *args):
            if any(name in sql for name in ("auth_code_redeem", "auth_password_change", "auth_session_issue")):
                pids.add(conn.connection.driver_connection.info.backend_pid)

        with self.listen("before_cursor_execute", record), self.owner.connect() as observer:
            task = asyncio.create_task(operation)
            try:
                async with asyncio.timeout(5):
                    while not task.done():
                        for pid in pids:
                            if observer.exec_driver_sql("SELECT %s = ANY(pg_blocking_pids(%s))",
                                                        (blocker, pid)).scalar_one():
                                return task, pid
                        await asyncio.sleep(0.01)
                await task
                self.fail("Expected lock contention")
            except BaseException:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise

    async def wins(self, first, second):
        # The leader reached its mandatory event and holds the user lock.
        with self.owner.begin() as gate:
            gate.exec_driver_sql("LOCK TABLE auth_events IN SHARE MODE")
            leader, pid = await self.blocked(first, gate.connection.driver_connection.info.backend_pid)
            follower, _ = await self.blocked(second, pid)
        await leader
        with self.assertRaises(InvalidCredentials):
            await follower

    async def test_two_activation_redemptions(self):
        self.pending()
        code = self.grant(ACTIVATE)
        await self.wins(self.redeem(code, ACTIVATE), self.redeem(code, ACTIVATE))
        self.assertEqual(self.account_status().activated_at, self.codes()[0].used_at)
        self.assertEqual([e.event_type for e in self.events()].count(ACTIVATE), 1)
        self.assertFalse(self.rows())

    async def test_two_reset_redemptions(self):
        code = self.grant()
        await self.wins(self.redeem(code), self.redeem(code))
        self.assertEqual([e.event_type for e in self.events()].count(RESET), 1)
        self.assertIsNotNone(self.codes()[0].used_at)

    async def test_replacement_beats_redemption(self):
        code = self.grant()
        replacement, digest = sessions._generate()
        with self.operator.begin() as conn:
            self.assertTrue(conn.exec_driver_sql(ISSUE, (self.subject, RESET, digest, self.actor, uuid4())).scalar_one())
            task, _ = await self.blocked(self.redeem(code), conn.connection.driver_connection.info.backend_pid)
        with self.assertRaises(InvalidCredentials):
            await task
        self.assertEqual(sum(bool(t.revoked_at) for t in self.codes()), 1)
        self.assertFalse(any(t.used_at for t in self.codes()))
        await self.redeem(replacement.get_secret_value())

    async def test_suspension_beats_activation_and_reset(self):
        for kind in (RESET, ACTIVATE):
            if kind == ACTIVATE:
                self.pending()
            code = self.grant(kind)
            with self.owner.begin() as conn:
                conn.exec_driver_sql("UPDATE users SET is_active=false WHERE id=%s", (self.subject,))
                self.event("SUSPENSION", conn)
                task, _ = await self.blocked(self.redeem(code, kind), conn.connection.driver_connection.info.backend_pid)
            with self.assertRaises(InvalidCredentials):
                await task
            self.assertFalse(self.account_status().is_active or self.codes()[0].used_at)
            self.assertEqual(self.events()[-1].event_type, "SUSPENSION")

    async def test_expiry_after_observed_wait(self):
        code, deadline = self.expired_fixture(1)
        with self.owner.begin() as conn:
            pid = conn.exec_driver_sql("SELECT pg_backend_pid() FROM users WHERE id=%s FOR UPDATE",
                                       (self.subject,)).scalar_one()
            task, _ = await self.blocked(self.redeem(code), pid)
            self.assertTrue(conn.exec_driver_sql("SELECT clock_timestamp() < %s", (deadline,)).scalar_one())
            conn.exec_driver_sql("SELECT pg_sleep_until(%s)", (deadline,))
        with self.assertRaises(InvalidCredentials):
            await task
        self.assertIsNone(self.codes()[0].used_at)

    async def test_reset_beats_verified_login(self):
        await self.wins(self.redeem(self.grant()), self.login())
        self.assertFalse(self.rows())
        self.assertEqual([e.event_type for e in self.events()], ["RESET_ISSUE", RESET])

    async def test_reset_and_change_both_orders(self):
        for reset_first in (True, False):
            self.subject, self.email = self.account()
            secret = await self.issue()
            reset = self.redeem(self.grant())
            change = self.service.change_password(secret, current_password=PASSWORD, new_password=NEW + "x")
            await self.wins(*((reset, change) if reset_first else (change, reset)))
            reason = RESET if reset_first else "PASSWORD_CHANGE"
            self.assertEqual(self.rows()[0].revocation_reason, reason)
            self.assertEqual([e.event_type for e in self.events()], ["LOGIN", "RESET_ISSUE", reason])
            self.assertEqual(bool(self.codes()[0].used_at), reset_first)
            self.assertEqual(bool(self.codes()[0].revoked_at), not reset_first)

    async def test_full_reset_preserves_terminal_history(self):
        self.enroll()
        await self.issue()
        await self.issue()
        self.seed_codes()
        with self.owner.begin() as conn:
            conn.exec_driver_sql("""
                INSERT INTO auth_sessions VALUES (gen_random_uuid(),%s,sha256(uuid_send(gen_random_uuid())),
                    now()-interval '1h',now()-interval '1h',now()-interval '30 min',now()+interval '7h',NULL,NULL)
            """, (self.subject,))
        code = self.grant()
        before = self.account_status()
        historical = [row for row in self.codes() if row.used_at or row.revoked_at]
        await self.redeem(code)
        self.assertEqual(before, self.account_status())
        self.assertEqual([row.revocation_reason for row in self.rows()], [RESET] * 3)
        self.assertTrue(all(row in self.codes() for row in historical))
        self.assertTrue(all(row.used_at or row.revoked_at for row in self.codes()))
        with self.assertRaises(InvalidCredentials):
            await self.login()
        await self.service.login(email=self.email, password=NEW)

    async def test_missing_issue_evidence_and_invalid_encoding(self):
        secret, digest = sessions._generate()
        with self.owner.begin() as conn:
            conn.exec_driver_sql("""
                INSERT INTO auth_tokens(id,user_id,purpose,token_digest,created_at,expires_at)
                VALUES (gen_random_uuid(),%s,'PASSWORD_RESET',%s,now(),now()+interval '15 minutes')
            """, (self.subject, digest))
        with self.assertRaises(InvalidCredentials):
            await self.redeem(secret.get_secret_value())
        code = self.grant()
        before = self.security_state()
        for key, value in (("replacement", self.old), ("replacement", "plaintext"),
                           ("proof", bytes(32)), ("purpose", ACTIVATE)):
            def tamper(conn, cursor, sql, params, *args):
                if "auth_code_redeem" in sql:
                    params[key] = value

            with self.listen("before_cursor_execute", tamper), self.assertRaises(InvalidCredentials):
                await self.redeem(code)
            self.assertTrue(before == self.security_state())

    async def test_activation_audit_failure_and_retry(self):
        self.pending()
        code = self.grant(ACTIVATE)
        before = self.security_state(), self.account_status()
        with self.owner.begin() as conn:
            conn.exec_driver_sql("""
                ALTER TABLE auth_events ADD CONSTRAINT reject_activation CHECK (event_type <> 'ACTIVATION') NOT VALID
            """)
        try:
            with self.assertRaises(passwords.CredentialsUnavailable):
                await self.redeem(code, ACTIVATE)
            self.assertTrue(before == (self.security_state(), self.account_status()))
        finally:
            with self.owner.begin() as conn:
                conn.exec_driver_sql("ALTER TABLE auth_events DROP CONSTRAINT reject_activation")
        await self.redeem(code, ACTIVATE)

    async def test_credential_drift_while_hashing(self):
        code = self.grant()
        original = sessions.hash_password

        async def drift(value):
            self.assertEqual(self.engine.pool.checkedout(), 0)
            self.update(password_hash=self.changed)
            return await original(value)

        with patch.object(sessions, "hash_password", drift), self.assertRaises(InvalidCredentials):
            await self.redeem(code)
        self.assertTrue(self.state().password_hash == self.changed)
        self.assertIsNone(self.codes()[0].used_at)

    async def test_mandatory_write_failure_rolls_back(self):
        await self.issue()
        code = self.grant()
        before = self.security_state()
        for table, predicate in (("auth_tokens", "used_at IS NULL"), ("auth_sessions", "revoked_at IS NULL"),
                                 ("auth_events", "event_type <> 'PASSWORD_RESET'")):
            with self.owner.begin() as conn:
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD CONSTRAINT reject_reset CHECK ({predicate}) NOT VALID")
            try:
                with self.assertRaises(passwords.CredentialsUnavailable) as error:
                    await self.redeem(code)
                self.assertIsNone(error.exception.__context__)
                self.assertTrue(before == self.security_state())
            finally:
                with self.owner.begin() as conn:
                    conn.exec_driver_sql(f"ALTER TABLE {table} DROP CONSTRAINT reject_reset")

    async def test_cancel_at_audit_releases_connection(self):
        await self.issue()
        code = self.grant()
        before = self.security_state()
        with self.owner.begin() as gate:
            gate.exec_driver_sql("LOCK TABLE auth_events IN SHARE MODE")
            task, _ = await self.blocked(self.redeem(code), gate.connection.driver_connection.info.backend_pid)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(self.engine.pool.checkedout(), 0)
        self.assertTrue(before == self.security_state())
        await self.redeem(code)

    async def test_rejected_and_unacknowledged_commit(self):
        await self.issue()
        code = self.grant()
        before = self.security_state()
        dialect = self.engine.sync_engine.dialect
        commit = dialect.do_commit
        for committed in (False, True):
            calls = 0

            def interrupt(connection):
                nonlocal calls
                calls += 1
                if calls == 1 or committed:
                    commit(connection)
                if calls == 2:
                    raise RuntimeError(NEW)

            with patch.object(dialect, "do_commit", interrupt), self.assertRaises(passwords.CredentialsUnavailable) as exc:
                await self.redeem(code)
            self.assertEqual(calls, 2)
            self.assertIsNone(exc.exception.__context__)
            self.assertEqual(self.engine.pool.checkedout(), 0)
            self.assertEqual(before == self.security_state(), not committed)
        self.assertEqual([e.event_type for e in self.events()].count(RESET), 1)
        self.assertEqual(self.rows()[0].revocation_reason, RESET)
