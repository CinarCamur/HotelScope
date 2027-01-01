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
from tests.migration_recovery import ADMINISTRATION, CHANGE, CODES, SESSIONS, records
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
