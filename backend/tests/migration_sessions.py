"""Opt-in successor checks. Each class gets a fresh disposable PG17 project."""

import io
import os
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext

import provision
from tests.isolated import check_server
from tests.migration_recovery import ADMINISTRATION, CHANGE, CODES, LIFECYCLE, SESSIONS, records
from tests.migration_safeguards import OWNER, TARGET
from tests.migration_v14 import (
    ADMIN, APP, AUTH, ENCODING, HEAD, OPERATOR, ROUTINES, Environment, HistoricalFixture,
)
from tests.schema_contract import assert_privileges
from tests.test_session_functions import ISSUE, digest


class Transition(Environment):
    def test_staged_offline_round_trip_and_guarded_downgrade(self):
        self.install(TARGET)
        self.phase("prepare")
        self.migrate(HEAD)

        def offline(action, start, end):
            output = io.StringIO()
            action(Config("alembic.ini", output_buffer=output), f"{start}:{end}", sql=True)
            with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                check_server(conn, OWNER)
                conn.exec_driver_sql(output.getvalue())
                self.assertEqual(MigrationContext.configure(conn).get_current_revision(), end)

        before = self.state()
        offline(command.upgrade, HEAD, SESSIONS)
        staged = self.state()
        offline(command.upgrade, SESSIONS, CHANGE)
        change = self.state()
        offline(command.upgrade, CHANGE, CODES)
        with self.engine.connect() as conn:
            self.assertFalse(conn.exec_driver_sql("""
                SELECT bool_or(has_function_privilege(role,oid,'EXECUTE'))
                FROM pg_proc CROSS JOIN unnest(ARRAY['hotelscope_app','hotelscope_auth',
                                                      'hotelscope_operator']) role
                WHERE pronamespace='public'::regnamespace
            """).scalar_one())
        self.phase("release")
        self.phase("verify")
        with patch("sqlalchemy.create_engine", return_value=self.engine), self.assertRaises(sa.exc.DBAPIError):
            command.downgrade(Config("alembic.ini"), CHANGE)
        self.phase("detach")
        offline(command.downgrade, CODES, CHANGE)
        self.assertEqual(change, self.state())
        self.phase("release")
        self.phase("verify")
        with patch("sqlalchemy.create_engine", return_value=self.engine), self.assertRaises(sa.exc.DBAPIError):
            command.downgrade(Config("alembic.ini"), SESSIONS)
        self.phase("detach")
        offline(command.downgrade, CHANGE, SESSIONS)
        self.assertEqual(staged, self.state())
        with self.engine.connect() as conn:
            self.assertFalse(conn.exec_driver_sql("""
                SELECT bool_or(has_function_privilege('hotelscope_auth',oid,'EXECUTE'))
                FROM pg_proc WHERE pronamespace='public'::regnamespace
            """).scalar_one())
        self.phase("release")
        self.phase("verify")
        with patch("sqlalchemy.create_engine", return_value=self.engine), self.assertRaises(sa.exc.DBAPIError):
            command.downgrade(Config("alembic.ini"), HEAD)
        self.phase("detach")
        self.phase("detach")
        offline(command.downgrade, SESSIONS, HEAD)
        self.assertEqual(before, self.state())

        # Keep the exact historical round trip above. Only the newly
        # reconstructed scope CHECK changes physical OID in this round trip.
        offline(command.upgrade, HEAD, CODES)
        codes = self.state()
        offline(command.upgrade, CODES, ADMINISTRATION)
        with self.engine.connect() as conn:
            self.assertFalse(conn.exec_driver_sql("""
                SELECT bool_or(has_function_privilege(role,oid,'EXECUTE'))
                FROM pg_proc CROSS JOIN unnest(ARRAY['hotelscope_app','hotelscope_auth',
                                                      'hotelscope_operator']) role
                WHERE pronamespace='public'::regnamespace
            """).scalar_one())
        self.phase("release")
        self.phase("verify")
        with patch("sqlalchemy.create_engine", return_value=self.engine), self.assertRaises(sa.exc.DBAPIError):
            command.downgrade(Config("alembic.ini"), CODES)
        self.phase("detach")
        offline(command.downgrade, ADMINISTRATION, CODES)
        restored = self.state()
        for state in (codes, restored):
            scope, = [row for row in state["constraints"] if row.conname == "ck_auth_events_scope"]
            state["constraints"].remove(scope)
            state["scope"] = scope[1:]
        self.assertEqual(codes, restored)
        offline(command.upgrade, CODES, ADMINISTRATION)
        administration = self.state()
        offline(command.upgrade, ADMINISTRATION, LIFECYCLE)
        with self.engine.connect() as conn:
            self.assertFalse(conn.exec_driver_sql("""
                SELECT bool_or(has_function_privilege(role,oid,'EXECUTE'))
                FROM pg_proc CROSS JOIN unnest(ARRAY['hotelscope_app','hotelscope_auth',
                                                      'hotelscope_operator']) role
                WHERE pronamespace='public'::regnamespace
            """).scalar_one())
        self.phase("release")
        self.phase("verify")
        with patch("sqlalchemy.create_engine", return_value=self.engine), self.assertRaises(sa.exc.DBAPIError):
            command.downgrade(Config("alembic.ini"), ADMINISTRATION)
        self.phase("detach")
        offline(command.downgrade, LIFECYCLE, ADMINISTRATION)
        restored = self.state()
        for state in (administration, restored):
            purpose, = [row for row in state["constraints"] if row.conname == "ck_auth_tokens_purpose"]
            state["constraints"].remove(purpose)
            state["purpose"] = purpose[1:]
        self.assertEqual(administration, restored)
        offline(command.downgrade, ADMINISTRATION, CODES)
        offline(command.downgrade, CODES, HEAD)
        self.migrate(TARGET)


class PopulatedSessions(HistoricalFixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.populate_parent()
        cls.phase("prepare")
        cls.migrate(HEAD)
        cls.phase("release")
        with cls.engine.begin() as conn:
            cls.user = conn.exec_driver_sql("""
                UPDATE users SET activated_at=clock_timestamp(), password_hash=%s
                WHERE email='STAFF@example.invalid' RETURNING id
            """, (ENCODING,)).scalar_one()
            cls.previous = digest()
            conn.exec_driver_sql("""
                INSERT INTO auth_sessions VALUES (gen_random_uuid(),%s,%s,now(),now(),
                    now()+interval '30 min', now()+interval '8 hours',NULL,NULL);
            """, (cls.user, cls.previous))
            conn.exec_driver_sql("""
                INSERT INTO auth_events(id,occurred_at,request_id,event_type,outcome,subject_user_id)
                VALUES (gen_random_uuid(),now(),gen_random_uuid(),'LOGIN','SUCCESS',%s)
            """, (cls.user,))
            conn.exec_driver_sql("""
                INSERT INTO auth_tokens(id,user_id,purpose,token_digest,created_at,expires_at)
                VALUES (gen_random_uuid(),%s,'PASSWORD_RESET',%s,now(),now()+interval '1h')
            """, (cls.user, digest()))
            cls.before = records(conn)

        cls.upgrade_with_failure(SESSIONS)

    @classmethod
    def upgrade_with_failure(cls, revision):
        def interrupt(conn, cursor, statement, parameters, context, many):
            if "UPDATE alembic_version" in statement:
                conn.exec_driver_sql("SELECT 1/0")

        with patch("sqlalchemy.create_engine", return_value=cls.engine):
            case = cls()
            original = case.state()
            sa.event.listen(cls.engine, "after_cursor_execute", interrupt)
            try:
                command.upgrade(Config("alembic.ini"), revision)
            except sa.exc.DBAPIError as exc:
                if exc.orig.sqlstate != "22012":
                    raise
            else:
                raise AssertionError("Missing injected migration failure")
            finally:
                sa.event.remove(cls.engine, "after_cursor_execute", interrupt)
            if case.state() != original:
                raise AssertionError("Failed migration changed the released parent")
            command.upgrade(Config("alembic.ini"), revision)
        cls.phase("verify")
        cls.phase("baseline")


class Released(PopulatedSessions):
    def test_populated_preservation_and_detach_refusal(self):
        with self.engine.connect() as conn:
            self.assertTrue(all(self.before.values()))
            self.assertTrue(records(conn) == self.before, "Changed historical records")
        with self.assertRaises(provision.psycopg.errors.RaiseException):
            self.phase("detach")
        self.phase("verify")

    def test_exact_privileges_and_drift(self):
        allowed = ROUTINES | dict.fromkeys((
            "auth_session_issue", "auth_session_lookup", "auth_session_credential",
            "auth_session_touch", "auth_session_logout", "auth_session_logout_all",
        ), AUTH) | dict.fromkeys(("auth_window_open", "auth_lock_session", "auth_end_sessions"))
        for role in (APP, AUTH, OPERATOR):
            with self.login(role).connect() as conn:
                assert_privileges(self, conn, revision=SESSIONS, role=role)
                rows = conn.exec_driver_sql("""
                    SELECT proname,proowner::regrole::text,prosecdef,proconfig,
                           has_function_privilege(oid,'EXECUTE'),
                           has_function_privilege(oid,'EXECUTE WITH GRANT OPTION')
                    FROM pg_proc WHERE pronamespace='public'::regnamespace
                """).all()
                self.assertCountEqual([r[0] for r in rows], allowed.keys())
                for name, *fields in rows:
                    self.assertEqual(fields, [OWNER, allowed[name] is not None,
                                              ["search_path=pg_catalog, pg_temp"], allowed[name] == role, False])
                self.rejected(conn, "SELECT auth_end_sessions(gen_random_uuid(),'SUSPENSION')", "42501")
                if role != AUTH:
                    self.rejected(conn, "SELECT auth_session_touch(sha256('test'))", "42501")
        self.enterContext(patch.dict(os.environ, AUTH_PASSWORD=self.passwords[AUTH],
                                     OPERATOR_PASSWORD=self.passwords[OPERATOR]))
        for sql in (
            "GRANT EXECUTE ON FUNCTION auth_session_touch(bytea) TO PUBLIC",
            "GRANT EXECUTE ON FUNCTION auth_end_sessions(uuid,text) TO hotelscope_auth",
            "REVOKE EXECUTE ON FUNCTION auth_session_lookup(bytea) FROM hotelscope_auth",
            "ALTER FUNCTION auth_session_logout(bytea,uuid) SET search_path=public",
            "ALTER FUNCTION auth_session_touch(bytea) OWNER TO integrity_admin",
        ):
            with self.subTest(sql=sql), self.admin.connect() as conn:
                raw = conn.connection.driver_connection
                raw.execute(sql)
                with self.assertRaises(provision.psycopg.errors.RaiseException), raw.transaction():
                    provision.authentication(raw, "verify", (
                        self.passwords[ADMIN], self.passwords[APP], os.environ["MIGRATION_PASSWORD"],
                    ))

    def test_failed_login_event_undoes_replacement_and_timestamps(self):
        with self.admin.connect() as conn:
            conn.exec_driver_sql("""
                ALTER TABLE auth_events ADD CONSTRAINT reject_login CHECK (event_type <> 'LOGIN') NOT VALID
            """)
            conn.exec_driver_sql("SET LOCAL ROLE hotelscope_auth")
            self.rejected(conn, ISSUE, args=(self.user, "staff@example.invalid", ENCODING,
                                            digest(), self.previous, uuid4()))
            conn.exec_driver_sql("RESET ROLE")
            self.assertTrue(records(conn) == self.before, "Partial mutation after failed audit")


class Codes(PopulatedSessions):
    def test_released_lifecycle_upgrade(self):
        self.upgrade_with_failure(CHANGE)
        with self.engine.connect() as conn:
            before = records(conn)
            self.assertTrue(all(before.values()))
        self.upgrade_with_failure(CODES)
        with self.engine.connect() as conn:
            self.assertTrue(before == records(conn))
        with self.assertRaises(provision.psycopg.errors.RaiseException):
            self.phase("detach")
        for role in (APP, AUTH, OPERATOR):
            with self.login(role).connect() as conn:
                assert_privileges(self, conn, revision=CODES, role=role)
                self.rejected(conn, "SELECT password_hash FROM users", "42501")
                self.rejected(conn, "SELECT token_digest FROM auth_tokens", "42501")
                self.rejected(conn, "SELECT auth_code_eligible(gen_random_uuid(),'ACTIVATION')", "42501")
                if role != OPERATOR:
                    self.rejected(conn, """
                        SELECT auth_code_issue(gen_random_uuid(),'ACTIVATION',sha256('x'),
                                               gen_random_uuid(),gen_random_uuid())
                    """, "42501")
                if role != AUTH:
                    self.rejected(conn, "SELECT auth_code_proof(sha256('x'),'ACTIVATION')", "42501")
                    self.rejected(conn, """
                        SELECT auth_code_redeem(sha256('x'),'ACTIVATION',sha256('y'),'z',gen_random_uuid())
                    """, "42501")


class Administration(PopulatedSessions):
    def test_populated_administration_retry_and_boundaries(self):
        self.upgrade_with_failure(CHANGE)
        self.upgrade_with_failure(CODES)
        with self.engine.connect() as conn:
            before = records(conn)
            self.assertTrue(all(before.values()))
        self.upgrade_with_failure(ADMINISTRATION)
        with self.engine.connect() as conn:
            self.assertTrue(before == records(conn))
        with self.assertRaises(provision.psycopg.errors.RaiseException):
            self.phase("detach")
        for role in (APP, AUTH, OPERATOR):
            with self.login(role).connect() as conn:
                assert_privileges(self, conn, revision=ADMINISTRATION, role=role)
                self.rejected(conn, "SELECT * FROM auth_events", "42501")
                self.rejected(conn, "SELECT activated_at FROM users", "42501")
                self.rejected(conn, "SELECT auth_manager_count(gen_random_uuid(),gen_random_uuid())", "42501")
                self.rejected(conn, "SELECT auth_usable(gen_random_uuid())", "42501")
                if role != OPERATOR:
                    self.rejected(conn, "SELECT auth_suspend(gen_random_uuid(),true,gen_random_uuid(),"
                                  "gen_random_uuid())", "42501")
                if role != APP:
                    self.rejected(conn, "SELECT auth_membership_event(gen_random_uuid(),gen_random_uuid(),"
                                  "gen_random_uuid(),false,gen_random_uuid())", "42501")
                if role != AUTH:
                    self.rejected(conn, "SELECT * FROM auth_lookup_versioned('x')", "42501")
        with self.admin.begin() as conn:
            conn.exec_driver_sql("GRANT EXECUTE ON FUNCTION auth_usable(uuid) TO hotelscope_app")
        with self.assertRaises(provision.psycopg.errors.RaiseException):
            self.phase("verify")


class Lifecycle(PopulatedSessions):
    def test_released_upgrade_of_populated_histories(self):
        """HS46-R02. No invented chronology, authority or lost evidence on retry."""
        self.upgrade_with_failure(CHANGE)
        self.upgrade_with_failure(CODES)
        self.upgrade_with_failure(ADMINISTRATION)
        actor = uuid4()
        single, resolved, ambiguous, candidate = (uuid4() for _ in range(4))
        binding, manager = uuid4(), uuid4()
        disputed, stale_session, stale_digest = uuid4(), uuid4(), digest()
        enroll = "SELECT auth_enroll(%s,%s,%s,sha256(%s::bytea),'HOTEL_MANAGER',NULL)"
        refs = {}
        with self.engine.begin() as conn:
            for subject in (single, resolved, ambiguous, candidate, disputed):
                conn.exec_driver_sql("""
                    INSERT INTO users(id,first_name,last_name,email,password_hash,is_active,activated_at,created_at,updated_at)
                    VALUES (%s,'History','Test',%s,%s,true,now(),now(),now())
                """, (subject, f"{subject}@example.invalid", ENCODING[:-43] + "A" * 43))
            site = conn.exec_driver_sql("SELECT id FROM hotels WHERE is_active AND deleted_at IS NULL LIMIT 1").scalar_one()
            for subject in (single, resolved, ambiguous, disputed):
                refs[subject] = uuid4()
                self.assertTrue(conn.exec_driver_sql("SELECT auth_suspend(%s,true,%s,%s)",
                                                     (subject, actor, refs[subject])).scalar_one())
            self.assertTrue(conn.exec_driver_sql("SELECT auth_reinstate(%s,%s,'{}',%s,%s)",
                                                 (resolved, refs[resolved], actor, uuid4())).scalar_one())
            conn.exec_driver_sql("""
                INSERT INTO hotel_memberships(id,user_id,hotel_id,role_id,joined_at,created_at,updated_at)
                SELECT %s,%s,%s,id,now(),now(),now() FROM roles WHERE code='HOTEL_MANAGER'
            """, (manager, resolved, site))
            conn.exec_driver_sql("""
                INSERT INTO auth_sessions VALUES (%s,%s,%s,now(),now(),now()+interval '30 min',
                                                  now()+interval '8 hours',NULL,NULL)
            """, (binding, resolved, digest()))
            duplicate = uuid4()
            conn.exec_driver_sql("""
                INSERT INTO auth_events(id,occurred_at,request_id,event_type,outcome,subject_user_id,operator_ref,reason_code)
                SELECT gen_random_uuid(),occurred_at-interval '1 day',%s,'SUSPENSION','SUCCESS',%s,%s,'EMERGENCY'
                FROM auth_events WHERE subject_user_id=%s
            """, (duplicate, ambiguous, actor, ambiguous))
            # On a second identity, retain the actual parent restoration
            # against a superseded reference and a subsequent live session.
            conn.exec_driver_sql("""
                INSERT INTO auth_events(id,occurred_at,request_id,event_type,outcome,subject_user_id,operator_ref,reason_code)
                SELECT gen_random_uuid(),occurred_at-interval '1 hour',gen_random_uuid(),'SUSPENSION',
                       'SUCCESS',%s,%s,'EMERGENCY' FROM auth_events WHERE subject_user_id=%s
            """, (disputed, actor, disputed))
            self.assertTrue(conn.exec_driver_sql("SELECT auth_reinstate(%s,%s,'{}',%s,%s)",
                                                 (disputed, refs[disputed], actor, uuid4())).scalar_one())
            conn.exec_driver_sql("""
                INSERT INTO auth_sessions VALUES (%s,%s,%s,now(),now(),now()+interval '30 min',
                                                  now()+interval '8 hours',NULL,NULL)
            """, (stale_session, disputed, stale_digest))
            self.assertTrue(conn.exec_driver_sql("SELECT auth_session_valid(%s,%s)",
                                                 (stale_session, disputed)).scalar_one())
            self.assertTrue(conn.exec_driver_sql("SELECT auth_refer(%s,%s,sha256('old'),%s,%s)",
                                                 (candidate, site, actor, uuid4())).scalar_one())
            self.assertTrue(conn.exec_driver_sql("SELECT auth_code_issue(%s,'PASSWORD_RESET',sha256('code'),%s,%s)",
                                                 (resolved, actor, uuid4())).scalar_one())
            before = records(conn)
        # Reproduce the two parent defects without committing a restoration
        # or changing server time. Preserve both histories for the upgrade.
        with self.login(OPERATOR).connect() as conn:
            for kind in ("ACTIVATION", "PASSWORD_RESET"):
                self.assertFalse(conn.exec_driver_sql(
                    "SELECT auth_code_issue(%s,%s,%s,%s,%s)", (single, kind, digest(), actor, uuid4()),
                ).scalar_one())
            old_review = "SELECT auth_reinstate(%s,%s,'{}',%s,%s)"
            self.assertFalse(conn.exec_driver_sql(old_review, (ambiguous, duplicate, actor, uuid4())).scalar_one())
            self.assertTrue(conn.exec_driver_sql(old_review, (ambiguous, refs[ambiguous], actor, uuid4())).scalar_one())
            conn.rollback()
        with self.login(APP).connect() as conn:
            # Confirm concrete parent authority and roll back the grant.
            self.assertIsNotNone(conn.exec_driver_sql(enroll, (binding, manager, site, b"old")).scalar_one())
            conn.rollback()
        self.upgrade_with_failure(LIFECYCLE)
        with self.engine.connect() as conn:
            after = records(conn)
            for row in after["auth_events"].values():
                self.assertIsNone(row.pop("lifecycle_order"))
            self.assertTrue(before == after, "Historical data changed")
            self.assertTrue(conn.exec_driver_sql("SELECT auth_usable(%s)", (resolved,)).scalar_one())
            self.assertTrue(conn.exec_driver_sql("""
                SELECT auth_code_proof(sha256('code'),'PASSWORD_RESET') IS NOT NULL
            """).scalar_one())
        with self.login(APP).connect() as conn:
            self.assertIsNone(conn.exec_driver_sql(enroll, (binding, manager, site, b"old")).scalar_one())
            self.assertFalse(conn.exec_driver_sql("SELECT auth_session_valid(%s,%s)",
                                                  (stale_session, disputed)).scalar_one())
        with self.login(AUTH).connect() as conn:
            self.assertFalse(conn.exec_driver_sql("SELECT * FROM auth_session_lookup(%s)", (stale_digest,)).all())
            self.assertFalse(conn.exec_driver_sql("SELECT auth_session_touch(%s)", (stale_digest,)).scalar_one())
            self.assertFalse(conn.exec_driver_sql("SELECT * FROM auth_lookup_versioned(%s)",
                                                  (f"{disputed}@example.invalid",)).all())
        with self.login(OPERATOR).begin() as conn:
            def review(subject, ref):
                return conn.exec_driver_sql("SELECT auth_reinstate(%s,%s,'{}',%s,%s)",
                                            (subject, ref, actor, uuid4())).scalar_one()

            self.assertTrue(review(single, refs[single]))
            self.assertFalse(review(resolved, refs[resolved]))
            self.assertFalse(review(ambiguous, refs[ambiguous]))
            self.assertFalse(review(ambiguous, duplicate))
            current = uuid4()
            self.assertTrue(conn.exec_driver_sql("SELECT auth_suspend(%s,true,%s,%s)",
                                                 (ambiguous, actor, current)).scalar_one())
            self.assertTrue(review(ambiguous, current))
            self.assertFalse(conn.exec_driver_sql("SELECT auth_refer(%s,%s,sha256('disputed'),%s,%s)",
                                                  (disputed, site, actor, uuid4())).scalar_one())
            current = uuid4()
            self.assertTrue(conn.exec_driver_sql("SELECT auth_suspend(%s,true,%s,%s)",
                                                 (disputed, actor, current)).scalar_one())
            self.assertTrue(review(disputed, current))
            self.assertTrue(conn.exec_driver_sql("SELECT auth_refer(%s,%s,sha256('fresh'),%s,%s)",
                                                 (candidate, site, actor, uuid4())).scalar_one())
        with self.login(APP).begin() as conn:
            self.assertIsNotNone(conn.exec_driver_sql(enroll, (binding, manager, site, b"fresh")).scalar_one())
            self.assertFalse(conn.exec_driver_sql("SELECT auth_session_valid(%s,%s)",
                                                  (stale_session, disputed)).scalar_one())
        with self.assertRaises(provision.psycopg.errors.RaiseException):
            self.phase("detach")
        for role in (APP, AUTH, OPERATOR):
            with self.login(role).connect() as conn:
                assert_privileges(self, conn, revision=LIFECYCLE, role=role)
                self.rejected(conn, "SELECT lifecycle_order FROM auth_events", "42501")
                self.rejected(conn, "SELECT auth_replacement_required(gen_random_uuid())", "42501")
                if role != AUTH:
                    self.rejected(conn, "SELECT * FROM auth_replacement_credential(sha256('test'))", "42501")
                if role != OPERATOR:
                    self.rejected(conn, "SELECT auth_compromise(gen_random_uuid(),gen_random_uuid(),gen_random_uuid())",
                                  "42501")
        with self.admin.begin() as conn:
            conn.exec_driver_sql("ALTER TABLE auth_events DISABLE TRIGGER order_lifecycle")
        with self.assertRaises(provision.psycopg.errors.RaiseException):
            self.phase("verify")


class Change(PopulatedSessions):
    def test_released_upgrade_preserves_data_and_limits_execution(self):
        with self.engine.connect() as conn:
            before = records(conn)
            self.assertTrue(all(before.values()))
        self.upgrade_with_failure(CHANGE)
        with self.engine.connect() as conn:
            self.assertTrue(records(conn) == before)
        with self.assertRaises(provision.psycopg.errors.RaiseException):
            self.phase("detach")
        signature = "auth_password_change(bytea,uuid,text,text,uuid)"
        for role in (APP, AUTH, OPERATOR):
            with self.login(role).connect() as conn:
                assert_privileges(self, conn, revision=CHANGE, role=role)
                self.assertEqual(conn.exec_driver_sql("""
                    SELECT proowner::regrole::text,prosecdef,proconfig,
                           has_function_privilege(oid,'EXECUTE'),
                           has_function_privilege(oid,'EXECUTE WITH GRANT OPTION')
                    FROM pg_proc WHERE oid=%s::regprocedure
                """, (signature,)).one(), (OWNER, True, ["search_path=pg_catalog, pg_temp"], role == AUTH, False))
                self.rejected(conn, "SELECT password_hash FROM users", "42501")
                self.rejected(conn, "UPDATE users SET password_hash='x' WHERE false", "42501")
                self.rejected(conn, "SELECT auth_end_sessions(gen_random_uuid(),'PASSWORD_CHANGE')", "42501")
                if role != AUTH:
                    # A constant NULL can fold a STRICT call away before execution.
                    self.rejected(conn, """
                        SELECT auth_password_change(sha256('test'),gen_random_uuid(),'a','b',gen_random_uuid())
                    """, "42501")
                    self.rejected(conn, "SELECT auth_rehash(gen_random_uuid(),'a','b',gen_random_uuid())", "42501")
        self.enterContext(patch.dict(os.environ, AUTH_PASSWORD=self.passwords[AUTH],
                                     OPERATOR_PASSWORD=self.passwords[OPERATOR]))
        for sql in (
            f"GRANT EXECUTE ON FUNCTION {signature} TO PUBLIC",
            f"ALTER FUNCTION {signature} SET search_path=public",
            f"REVOKE EXECUTE ON FUNCTION {signature} FROM hotelscope_auth",
        ):
            with self.subTest(sql=sql), self.admin.connect() as conn:
                raw = conn.connection.driver_connection
                raw.execute(sql)
                with self.assertRaises(provision.psycopg.errors.RaiseException), raw.transaction():
                    provision.authentication(raw, "verify", (
                        self.passwords[ADMIN], self.passwords[APP], os.environ["MIGRATION_PASSWORD"],
                    ))
