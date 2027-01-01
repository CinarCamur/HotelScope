"""Session contract under the actual restricted logins on disposable PostgreSQL 17."""

import hashlib
import os
import secrets
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

import sqlalchemy as sa
from argon2 import PasswordHasher

from app.database import database_url
from tests.isolated import RUN_ID, verified_engine


def digest():
    return hashlib.sha256(secrets.token_bytes(32)).digest()


ISSUE = "SELECT auth_session_issue(%s,%s,%s,%s,%s,%s)"
TOUCH = "SELECT auth_session_touch(%s)"
LOGOUT = "SELECT auth_session_logout(%s,%s)"
ALL = "SELECT auth_session_logout_all(%s,%s,%s,%s)"
VALID = "SELECT auth_session_valid(%s,%s)"


@unittest.skipUnless(RUN_ID, "Requires compose.integrity.yaml")
class SessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for attr, role, password in (
            ("owner", "hotelscope_migrator", os.environ["MIGRATION_PASSWORD"]),
            ("auth", "hotelscope_auth", os.environ["AUTH_PASSWORD"]),
            ("app", "hotelscope_app", database_url.password),
        ):
            engine = verified_engine(database_url.set(username=role, password=password), role)
            setattr(cls, attr, engine)
            cls.addClassCleanup(engine.dispose)
        hasher = PasswordHasher(parallelism=1)
        password = secrets.token_urlsafe()
        cls.verifier = hasher.hash(password)
        cls.rehashed = hasher.hash(password)
        cls.other = hasher.hash(secrets.token_urlsafe())

    def setUp(self):
        self.subject, self.address = self.account()
        self.key = digest()

    def account(self, *, activated=True):
        user = uuid4()
        address = f"{user}@example.invalid"
        with self.owner.begin() as conn:
            conn.exec_driver_sql("""
                INSERT INTO users(id,first_name,last_name,email,password_hash,created_at,updated_at,activated_at)
                VALUES (%s,'Session','Fixture',%s,%s,now(),now(),CASE WHEN %s THEN now() END)
            """, (user, address, self.verifier, activated))
        return user, address

    def call(self, sql, *args, engine=None):
        with (engine or self.auth).begin() as conn:
            conn.exec_driver_sql("SET LOCAL statement_timeout = '8s'")
            return conn.exec_driver_sql(sql, args).scalar_one()

    def proof(self, key=None, previous=None, request=None):
        return (self.subject, self.address.upper(), self.verifier,
                key or self.key, previous, request or uuid4())

    def issue(self, *args):
        ref = self.call(ISSUE, *self.proof(*args))
        self.assertIsNotNone(ref)
        self.assertEqual(ref.version, 4)
        return ref

    def lookup(self, key):
        with self.auth.connect() as conn:
            return conn.exec_driver_sql("SELECT * FROM auth_session_lookup(%s)", (key,)).one_or_none()

    def row(self, ref):
        with self.owner.connect() as conn:
            return conn.exec_driver_sql("SELECT * FROM auth_sessions WHERE id=%s", (ref,)).one()

    def events(self, request):
        with self.owner.connect() as conn:
            return conn.exec_driver_sql("""
                SELECT event_type,reason_code,subject_user_id,actor_user_id FROM auth_events
                WHERE request_id=%s AND outcome='SUCCESS' ORDER BY event_type
            """, (request,)).all()

    def fixture(self, *, age=60, seen=60, idle=600, user=None, key=None, conn=None):
        # Only the migrator can arrange artificial lifetimes.
        if conn is None:
            with self.owner.begin() as c:
                return self.fixture(age=age, seen=seen, idle=idle, user=user, key=key, conn=c)
        return conn.exec_driver_sql("""
            INSERT INTO auth_sessions(id,user_id,token_digest,created_at,last_seen_at,
                                      idle_expires_at,absolute_expires_at)
            SELECT gen_random_uuid(),%s,%s,t,now() - %s * interval '1 second',
                   now() + %s * interval '1 second',t + interval '8 hours'
            FROM (SELECT now() - %s * interval '1 second' t) base RETURNING id
        """, (user or self.subject, key or self.key, seen, idle, age)).scalar_one()

    def invalid(self, ref, key):
        self.assertIsNone(self.lookup(key))
        self.assertFalse(self.call(TOUCH, key))
        self.assertFalse(self.call(VALID, ref, self.subject, engine=self.app))
        self.assertFalse(self.call(ALL, key, self.subject, self.verifier, uuid4()))
        self.assertFalse(self.call(LOGOUT, key, uuid4()))

    def test_issue_without_membership_and_passive_lookup(self):
        request = uuid4()
        ref = self.issue(None, None, request)
        row = self.row(ref)
        self.assertEqual(row.token_digest, self.key)
        self.assertEqual(row.created_at, row.last_seen_at)
        self.assertEqual(row.idle_expires_at - row.created_at, timedelta(minutes=30))
        self.assertEqual(row.absolute_expires_at - row.created_at, timedelta(hours=8))
        self.assertEqual(self.events(request), [("LOGIN", None, self.subject, None)])
        with self.owner.connect() as conn:
            self.assertEqual(conn.exec_driver_sql(
                "SELECT last_login_at,updated_at FROM users WHERE id=%s", (self.subject,)
            ).one(), (row.created_at, row.created_at))
        self.assertEqual(self.lookup(self.key), (ref, self.subject))
        for forged in (digest(), ref.bytes, self.subject.bytes, None):
            self.assertIsNone(self.lookup(forged))
        self.assertTrue(self.call(VALID, ref, self.subject, engine=self.app))
        self.assertFalse(self.call(VALID, ref, uuid4(), engine=self.app))
        self.assertEqual(self.row(ref), row)

    def test_invalid_proof_digest_collision_and_stale_email(self):
        ref = self.issue()
        before = self.row(ref)
        for index, value in ((0, uuid4()), (1, "wrong@example.invalid"), (2, self.other),
                             (2, None), (3, None), (3, bytes(31)), (3, self.key),
                             (4, bytes(33)), (5, None)):
            proof = list(self.proof(digest(), self.key))
            proof[index] = value
            self.assertIsNone(self.call(ISSUE, *proof))
            self.assertFalse(self.events(proof[-1]))
        self.assertEqual(self.row(ref), before)
        with self.owner.begin() as conn:
            conn.exec_driver_sql("UPDATE users SET email='renamed-'||email WHERE id=%s", (self.subject,))
        self.assertIsNone(self.call(ISSUE, *self.proof(digest())))

    def test_account_eligibility_for_login_and_continuation(self):
        for change in ("is_active=false", "is_active=false,deleted_at=now(),deleted_by=id", None):
            self.subject, self.address = self.account(activated=change is not None)
            self.key = digest()
            ref = self.fixture()
            if change:
                with self.owner.begin() as conn:
                    conn.exec_driver_sql("UPDATE users SET " + change + " WHERE id=%s", (self.subject,))
            self.assertIsNone(self.call(ISSUE, *self.proof(digest())))
            self.invalid(ref, self.key)

    def test_replacement_before_eviction_and_cross_identity(self):
        ref = self.issue()
        others = [self.issue(digest()) for _ in range(4)]
        request, new = uuid4(), digest()
        second = self.issue(new, self.key, request)
        self.assertEqual(self.row(ref).revocation_reason, "REPLACEMENT")
        self.assertTrue(all(self.row(s).revoked_at is None for s in others))
        self.assertEqual(self.events(request)[1], ("SESSION_REVOKE", "REPLACEMENT", self.subject, self.subject))
        previous = self.subject
        self.subject, self.address = self.account()
        request = uuid4()
        self.issue(digest(), new, request)
        self.assertEqual(self.row(second).revocation_reason, "REPLACEMENT")
        self.assertEqual(self.events(request), [
            ("LOGIN", None, self.subject, None), ("SESSION_REVOKE", "REPLACEMENT", previous, previous),
        ])

    def test_exact_deadlines_and_clock_regression(self):
        with self.owner.connect() as conn:
            for idle, absolute in ((1800, 28800), (28800, 28800), (28801, 28800)):
                for offset, valid in ((-1, True), (0, False), (1, False)):
                    self.assertEqual(conn.exec_driver_sql("""
                        SELECT auth_window_open(now(),now()+%s*interval '1s',now()+%s*interval '1s',
                                                now()+%s*interval '1s'+%s*interval '1 microsecond')
                    """, (idle, absolute, min(idle, absolute), offset)).scalar_one(), valid)
        ref = self.fixture(age=-60, seen=-60)
        self.invalid(ref, self.key)
        self.assertIsNone(self.call(ISSUE, *self.proof(digest())))

    def test_expired_rows_do_not_consume_capacity_or_revive(self):
        for age, seen in ((1801, 1801), (28801, 30)):
            key = digest()
            ref = self.fixture(age=age, seen=seen, idle=-1, key=key)
            self.invalid(ref, key)
        old = self.issue()
        self.assertTrue(self.call(LOGOUT, self.key, uuid4()))
        refs = [self.issue(digest()) for _ in range(5)]
        self.assertTrue(all(self.row(s).revoked_at is None for s in refs))
        self.invalid(old, self.key)

    def test_meaningful_activity_and_absolute_cap(self):
        for age in (60, 28500):
            key = digest()
            ref = self.fixture(age=age, idle=120, key=key)
            before = self.row(ref)
            self.assertTrue(self.call(TOUCH, key))
            row = self.row(ref)
            self.assertGreater(row.last_seen_at, before.last_seen_at)
            self.assertGreater(row.idle_expires_at, before.idle_expires_at)
            self.assertEqual(row.absolute_expires_at, before.absolute_expires_at)
            self.assertEqual(row.idle_expires_at, min(row.last_seen_at + timedelta(minutes=30),
                                                      before.absolute_expires_at))

    def test_logout_one_then_everywhere_requires_bound_proof(self):
        first, other = self.issue(), digest()
        second, third = self.issue(other), self.issue(digest())
        request = uuid4()
        self.assertTrue(self.call(LOGOUT, self.key, request))
        self.invalid(first, self.key)
        self.assertEqual(self.events(request), [("LOGOUT", None, self.subject, self.subject)])
        with self.auth.connect() as conn:
            sql = "SELECT * FROM auth_session_credential(%s)"
            self.assertIsNone(conn.exec_driver_sql(sql, (self.key,)).one_or_none())
            self.assertTrue(conn.exec_driver_sql(sql, (other,)).one() == (self.subject, self.verifier))
        self.assertFalse(self.call(ALL, other, self.subject, self.other, uuid4()))
        self.assertFalse(self.call(ALL, other, uuid4(), self.verifier, uuid4()))
        self.assertIsNone(self.row(third).revoked_at)
        request = uuid4()
        self.assertTrue(self.call(ALL, other, self.subject, self.verifier, request))
        self.assertEqual(self.events(request), [("LOGOUT_ALL", None, self.subject, self.subject)])
        self.assertEqual([self.row(s).revocation_reason for s in (first, second, third)],
                         ["LOGOUT", "LOGOUT_ALL", "LOGOUT_ALL"])

    def contend(self, blocker, sql, *args, engine=None, wait_for=None):
        """Commit blocker only after observing this exact independent backend waiting."""
        with ThreadPoolExecutor(max_workers=1) as worker, (engine or self.auth).begin() as conn:
            conn.exec_driver_sql("SET LOCAL statement_timeout='8s'")
            pid = conn.connection.driver_connection.info.backend_pid
            pending = worker.submit(conn.exec_driver_sql, sql, args)
            timeout = time.monotonic() + 5
            while not blocker.exec_driver_sql(
                "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", (pid,)
            ).scalar_one():
                if pending.done():
                    pending.result()
                    self.fail("Contender never blocked")
                self.assertLess(time.monotonic(), timeout)
                time.sleep(0.01)
            if wait_for is not None:
                blocker.exec_driver_sql("""
                    SELECT pg_sleep(greatest(0,extract(epoch FROM idle_expires_at-clock_timestamp())))
                    FROM auth_sessions WHERE id=%s
                """, (wait_for,))
            blocker.commit()
            return pending.result().scalar_one()

    def test_two_sixth_logins_and_uuid_tie_break(self):
        with self.owner.begin() as conn:
            refs = sorted(self.fixture(key=digest(), conn=conn) for _ in range(5))
        a, b = uuid4(), uuid4()
        with self.auth.begin() as conn:
            first = conn.exec_driver_sql(ISSUE, self.proof(self.key, None, a)).scalar_one()
            second = self.contend(conn, ISSUE, *self.proof(digest(), None, b))
        self.assertEqual([self.row(s).revocation_reason for s in refs + [first, second]],
                         ["CAPACITY"] * 2 + [None] * 5)
        for request in (a, b):
            self.assertEqual(self.events(request), [
                ("LOGIN", None, self.subject, None),
                ("SESSION_REVOKE", "CAPACITY", self.subject, self.subject),
            ])

    def test_touch_and_logout_in_both_orders(self):
        for logout_first in (False, True):
            key = digest()
            ref = self.issue(key)
            before = self.row(ref)
            with self.auth.begin() as conn:
                if logout_first:
                    self.assertTrue(conn.exec_driver_sql(LOGOUT, (key, uuid4())).scalar_one())
                    self.assertFalse(self.contend(conn, TOUCH, key))
                else:
                    self.assertTrue(conn.exec_driver_sql(TOUCH, (key,)).scalar_one())
                    self.assertTrue(self.contend(conn, LOGOUT, key, uuid4()))
            after = self.row(ref)
            self.assertEqual(after.last_seen_at == before.last_seen_at, logout_first)
            self.assertGreaterEqual(after.revoked_at, after.last_seen_at)
            self.invalid(ref, key)

    def test_expiry_while_waiting_for_session_lock(self):
        ref = self.fixture(idle=1)
        with self.owner.begin() as conn:
            conn.exec_driver_sql("SELECT FROM auth_sessions WHERE id=%s FOR UPDATE", (ref,))
            self.assertTrue(self.lookup(self.key))
            self.assertFalse(self.contend(conn, TOUCH, self.key, wait_for=ref))
        self.invalid(ref, self.key)

    def test_change_rechecks_expiry_after_session_wait(self):
        ref = self.fixture(idle=1)
        request = uuid4()
        with self.owner.begin() as conn:
            conn.exec_driver_sql("SELECT FROM auth_sessions WHERE id=%s FOR UPDATE", (ref,))
            self.assertTrue(self.lookup(self.key))
            self.assertIs(self.contend(
                conn, "SELECT auth_password_change(%s,%s,%s,%s,%s)",
                self.key, self.subject, self.verifier, self.other, request, wait_for=ref,
            ), False)
        self.assertFalse(self.events(request))
        self.assertIsNone(self.row(ref).revoked_at)
        self.issue(digest())  # Original verifier still accepted.

    def test_issuance_waits_for_suspension_or_replacement(self):
        for change in ("is_active=false", "password_hash='replaced'", "email='new-'||email",
                       "is_active=false,deleted_at=now(),deleted_by=id"):
            self.subject, self.address = self.account()
            with self.owner.begin() as conn:
                conn.exec_driver_sql("UPDATE users SET " + change + " WHERE id=%s", (self.subject,))
                self.assertIsNone(self.contend(conn, ISSUE, *self.proof()))
        self.assertIsNone(self.lookup(self.key))

    def test_credential_replacement_waits_for_issuance_and_invalidates_all(self):
        # Model only the transaction boundary of the future trusted lifecycle function.
        original = self.issue()
        with self.auth.begin() as conn:
            issued = conn.exec_driver_sql(ISSUE, self.proof(digest())).scalar_one()
            self.contend(conn, """
                WITH changed AS (
                    UPDATE users SET password_hash=%s WHERE id=%s RETURNING id
                )
                INSERT INTO auth_events(id,occurred_at,request_id,event_type,outcome,
                                        subject_user_id,actor_user_id)
                SELECT gen_random_uuid(),auth_end_sessions(id,'PASSWORD_CHANGE'),%s,
                       'PASSWORD_CHANGE','SUCCESS',id,id FROM changed RETURNING id
            """, self.other, self.subject, uuid4(), engine=self.owner)
        for ref in (original, issued):
            self.assertEqual(self.row(ref).revocation_reason, "PASSWORD_CHANGE")
        self.assertIsNone(self.call(ISSUE, *self.proof(digest())))

    def test_rehash_invalidates_stale_proof_but_preserves_session(self):
        ref = self.issue()
        request = uuid4()
        key = digest()
        with self.auth.begin() as conn:
            fresh = conn.exec_driver_sql(ISSUE, self.proof(key, None, request)).scalar_one()
            self.assertTrue(conn.exec_driver_sql("SELECT auth_rehash(%s,%s,%s,%s)",
                            (self.subject, self.verifier, self.rehashed, request)).scalar_one())
            self.assertIsNone(self.contend(conn, ISSUE, *self.proof(digest())))
        self.assertEqual(self.events(request), [
            ("LOGIN", None, self.subject, None), ("REHASH", None, self.subject, self.subject),
        ])
        self.assertEqual(self.lookup(key), (fresh, self.subject))
        self.assertEqual(self.lookup(self.key), (ref, self.subject))
        self.assertFalse(self.call(ALL, self.key, self.subject, self.verifier, uuid4()))

    def test_logout_all_and_login_in_both_orders(self):
        self.issue()
        with self.auth.begin() as conn:
            ref = conn.exec_driver_sql(ISSUE, self.proof(digest())).scalar_one()
            self.assertTrue(self.contend(conn, ALL, self.key, self.subject, self.verifier, uuid4()))
        self.assertEqual(self.row(ref).revocation_reason, "LOGOUT_ALL")
        key = digest()
        self.issue(key)
        with self.auth.begin() as conn:
            self.assertTrue(conn.exec_driver_sql(ALL, (key, self.subject, self.verifier, uuid4())).scalar_one())
            fresh = self.contend(conn, ISSUE, *self.proof(digest()))
        self.assertIsNone(self.row(fresh).revoked_at)

    def test_rollback_and_retry_preserve_old_session(self):
        original = self.issue()
        proof = self.proof(digest(), self.key)
        with self.auth.connect() as conn:
            self.assertIsNotNone(conn.exec_driver_sql(ISSUE, proof).scalar_one())
            self.assertTrue(conn.exec_driver_sql("SELECT auth_rehash(%s,%s,%s,%s)",
                            (self.subject, self.verifier, self.rehashed, proof[-1])).scalar_one())
            self.assertIsNone(self.lookup(proof[3]))
            self.assertEqual(self.lookup(self.key), (original, self.subject))
        self.assertFalse(self.events(proof[-1]))
        self.assertIsNone(self.row(original).revoked_at)
        self.assertIsNotNone(self.call(ISSUE, *proof))
        self.assertEqual(len(self.events(proof[-1])), 2)

    def test_business_snapshot_and_fresh_transaction(self):
        ref = self.issue()
        with self.app.begin() as conn:
            conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            self.assertTrue(conn.exec_driver_sql(VALID, (ref, self.subject)).scalar_one())
            self.assertTrue(self.call(LOGOUT, self.key, uuid4()))
            self.assertTrue(conn.exec_driver_sql(VALID, (ref, self.subject)).scalar_one())
        self.assertFalse(self.call(VALID, ref, self.subject, engine=self.app))

    def test_reject_stale_mutation_snapshot(self):
        with self.assertRaises(sa.exc.DBAPIError) as error, self.auth.begin() as conn:
            conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            conn.exec_driver_sql(ISSUE, self.proof())
        self.assertEqual(error.exception.orig.sqlstate, "P0001")
