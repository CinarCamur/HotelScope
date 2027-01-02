"""Opt-in v1.4 checks. Run each concrete class in a fresh integrity project."""

import io
import os
from copy import deepcopy
from itertools import combinations
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext

import provision
from app.database import Base, database_url
from tests.isolated import RUN_ID, check_server, verified_engine
from tests.migration_history import populate
from tests.migration_safeguards import (
    OWNER, PARENT, TARGET, DisposableMigrationCase, semantic_catalog, snapshot,
)
from tests.test_migration_v13 import render
from tests.schema_contract import assert_catalog, assert_privileges


HEAD = "c47f1a9e62bd"
AUTH = "hotelscope_auth"
OPERATOR = "hotelscope_operator"
APP = "hotelscope_app"
ADMIN = "integrity_admin"
ROUTINES = {
    "auth_lookup": AUTH,
    "auth_rehash": AUTH,
    "auth_session_valid": APP,
    "auth_create_pending": OPERATOR,
    "auth_guard_transition": None,
}
# Structural PHC test strings only. No usable password is assigned.
ENCODING = "$argon2id$v=19$m=65536,t=3,p=1$" + "A" * 22 + "$" + "B" * 43


def historical_metadata():
    """Exact pre-4.6C.1 layout on an independent copy, including the old purpose check."""
    metadata = deepcopy(Base.metadata)
    events = metadata.tables["auth_events"]
    index, = [i for i in events.indexes if i.name == "uq_auth_events_lifecycle"]
    events.indexes.remove(index)
    sa.Table("auth_events", metadata, extend_existing=True,
             include_columns=[key for key in events.c.keys() if key != "lifecycle_order"])
    tokens = metadata.tables["auth_tokens"]
    check, = [c for c in tokens.constraints if c.name == "ck_auth_tokens_purpose"]
    check.sqltext = sa.text("purpose IN ('ACTIVATION','PASSWORD_RESET')")
    return metadata


class Environment(DisposableMigrationCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.passwords = {
            APP: database_url.password,
            ADMIN: os.environ["INTEGRITY_ADMIN_PASSWORD"],
            AUTH: os.environ["INTEGRITY_AUTH_PASSWORD"],
            OPERATOR: os.environ["INTEGRITY_OPERATOR_PASSWORD"],
        }
        cls.admin = cls.login(ADMIN)

    @classmethod
    def login(cls, role):
        url = database_url.set(username=role, password=cls.passwords[role])
        engine = verified_engine(url, role)
        cls.addClassCleanup(engine.dispose)
        return engine

    @classmethod
    def phase(cls, name, *args, settings=None):
        with patch.dict(os.environ, POSTGRES_USER=ADMIN, POSTGRES_PASSWORD=cls.passwords[ADMIN],
                        APP_PASSWORD=cls.passwords[APP], AUTH_PASSWORD=cls.passwords[AUTH],
                        OPERATOR_PASSWORD=cls.passwords[OPERATOR]):
            for key, value in (settings or {}).items():
                if value is None:
                    del os.environ[key]
                else:
                    os.environ[key] = value
            provision.provision(name, *args)

    @classmethod
    def migrate(cls, target):
        with patch("sqlalchemy.create_engine", return_value=cls.engine):
            action = command.upgrade if target == HEAD else command.downgrade
            action(Config("alembic.ini"), target)

    def state(self):
        with self.engine.connect() as conn:
            check_server(conn, OWNER)
            return snapshot(conn) | {"routines": conn.exec_driver_sql("""
                SELECT oid, proacl, pg_get_functiondef(oid) FROM pg_proc
                WHERE pronamespace='public'::regnamespace ORDER BY oid
            """).all()}

    def rejected(self, conn, sql, code="23514", args=()):
        with self.assertRaises(sa.exc.DBAPIError) as error, conn.begin_nested():
            conn.exec_driver_sql(sql, args)
        self.assertEqual(error.exception.orig.sqlstate, code)


class Credentials(Environment):
    def test_credentials_and_safe_retries(self):
        """HS42C-R05/R06. Every failure must leave both grants and role identities intact."""
        self.install(TARGET)
        keys = ("POSTGRES_PASSWORD", "APP_PASSWORD", "MIGRATION_PASSWORD",
                "AUTH_PASSWORD", "OPERATOR_PASSWORD")

        def state():
            with self.admin.connect() as conn:
                return self.state(), conn.exec_driver_sql("""
                    SELECT oid, rolname FROM pg_roles WHERE rolname LIKE 'hotelscope_%%' ORDER BY oid
                """).all()

        def reject(phase, settings, error):
            with self.subTest(phase=phase, fields=tuple(settings)):
                before = state()
                with self.assertRaises(error) as failure:
                    self.phase(phase, settings=settings)
                if error is provision.psycopg.OperationalError:
                    self.assertIn("password authentication failed", str(failure.exception))
                self.assertEqual(state(), before)

        for key in keys:
            for missing in (None, ""):
                reject("prepare", {key: missing}, SystemExit)
        values = (self.passwords[ADMIN], self.passwords[APP], os.environ["MIGRATION_PASSWORD"],
                  self.passwords[AUTH], self.passwords[OPERATOR])
        for first, second in combinations(keys, 2):
            reject("prepare", {second: values[keys.index(first)]}, SystemExit)

        original = provision.ensure_login

        def interrupt(conn, name, *args, **kwargs):
            original(conn, name, *args, **kwargs)
            if name == AUTH:
                conn.execute("SELECT 1/0")

        with patch.object(provision, "ensure_login", interrupt):
            reject("prepare", {}, provision.psycopg.errors.DivisionByZero)
        for key in keys[:3]:
            reject("prepare", {key: uuid4().hex}, provision.psycopg.OperationalError)
        self.phase("prepare")
        for phase in ("prepare", "release", "verify", "detach"):
            for key in keys:
                reject(phase, {key: uuid4().hex}, provision.psycopg.OperationalError)
            self.phase(phase)
            if phase == "prepare":
                self.migrate(HEAD)
        self.phase("release")
        self.phase("verify")


class Fresh(Environment):
    def test_install_release_drift_and_evidence_refusal(self):
        self.install(TARGET)
        with self.assertRaises(sa.exc.DBAPIError):
            self.migrate(HEAD)  # Missing new roles.
        with self.admin.begin() as conn:
            conn.exec_driver_sql("REVOKE USAGE ON SCHEMA public FROM PUBLIC")
        self.phase("prepare")
        self.phase("prepare")
        self.migrate(HEAD)
        staged = self.state()
        with self.assertRaises(SystemExit):
            self.phase("baseline")
        with self.engine.connect() as conn:
            self.assertFalse(conn.exec_driver_sql("""
                SELECT has_function_privilege('hotelscope_auth','public.auth_lookup(text)','EXECUTE')
            """).scalar_one())
        self.assertEqual(self.state(), staged)

        # Abort release after object grants but before its final catalog check.
        original = provision.runpy.run_path

        def interrupt(path):
            version = original(path)
            guard = version["guard"]
            version["guard"] = lambda target, live: "SELECT 1/0" if live else guard(target, live)
            return version

        with patch("provision.runpy.run_path", interrupt), self.assertRaises(provision.psycopg.errors.DivisionByZero):
            self.phase("release")
        self.assertEqual(self.state(), staged)
        self.phase("release")
        released = self.state()
        self.phase("release")
        self.phase("baseline")
        self.assertEqual(released, self.state())

        with self.assertRaises(sa.exc.DBAPIError):
            self.migrate(TARGET)  # Must detach first.
        self.assertEqual(released, self.state())
        with patch.dict(os.environ, AUTH_PASSWORD=self.passwords[AUTH], OPERATOR_PASSWORD=self.passwords[OPERATOR]):
            self.drift()
        self.phase("detach")
        self.phase("detach")
        with self.engine.begin() as conn:
            conn.exec_driver_sql("""
                INSERT INTO auth_events(id, occurred_at, request_id, event_type, outcome)
                VALUES (gen_random_uuid(),now(),gen_random_uuid(),'LOGIN','DENIAL')
            """)
        evidence = self.state()
        with self.assertRaises(sa.exc.DBAPIError):
            self.migrate(TARGET)
        self.assertEqual(evidence, self.state())
        # Retain that evidence. A seed-only round trip uses a separate test project.

    def drift(self):
        for sql in (
            "GRANT SELECT(password_hash) ON users TO hotelscope_app",
            "GRANT SELECT ON auth_sessions TO hotelscope_auth",
            "GRANT EXECUTE ON FUNCTION auth_lookup(text) TO PUBLIC",
            "GRANT EXECUTE ON FUNCTION auth_lookup(text) TO hotelscope_auth WITH GRANT OPTION",
            "ALTER FUNCTION auth_lookup(text) SET search_path=public",
            "ALTER FUNCTION auth_lookup(text) OWNER TO integrity_admin",
            "ALTER DEFAULT PRIVILEGES FOR ROLE hotelscope_migrator GRANT EXECUTE ON FUNCTIONS TO hotelscope_app",
            "GRANT hotelscope_auth TO hotelscope_operator",
            "GRANT TEMP ON DATABASE hs_integrity_" + RUN_ID + " TO hotelscope_operator",
            "REVOKE CONNECT ON DATABASE hs_integrity_" + RUN_ID + " FROM hotelscope_auth",
            "CREATE VIEW extra AS SELECT * FROM auth_tokens",
            "ALTER TABLE auth_tokens DISABLE TRIGGER guard_token",
        ):
            with self.subTest(sql=sql), self.admin.connect() as conn:
                check_server(conn, ADMIN)
                raw = conn.connection.driver_connection
                raw.execute(sql)
                before = snapshot(conn)
                rejection = SystemExit if sql.startswith("GRANT hotelscope_auth") else provision.psycopg.errors.RaiseException
                with self.assertRaises(rejection), raw.transaction():
                    provision.authentication(raw, "verify", (
                        self.passwords[ADMIN], self.passwords[APP], os.environ["MIGRATION_PASSWORD"],
                    ))
                self.assertEqual(snapshot(conn), before)


class RoundTrip(Environment):
    def test_seed_only_round_trip_and_offline_sql(self):
        # HS42C-R09. Other suites keep pg_database_owner.
        with self.admin.begin() as conn:
            conn.exec_driver_sql("ALTER SCHEMA public OWNER TO integrity_admin")
        self.install(TARGET)
        self.phase("prepare")
        with self.engine.connect() as conn:
            parent = semantic_catalog(conn)
        self.migrate(HEAD)
        self.phase("release")
        with self.engine.connect() as conn:
            first = semantic_catalog(conn)
        self.phase("detach")
        self.migrate(TARGET)
        with self.engine.connect() as conn:
            self.assertEqual(semantic_catalog(conn), parent)
        self.install(PARENT)
        self.install(TARGET)
        self.phase("prepare")
        self.migrate(HEAD)
        self.phase("release")
        with self.engine.connect() as conn:
            self.assertEqual(semantic_catalog(conn), first)
        for action, span in ((command.upgrade, f"{TARGET}:{HEAD}"),
                             (command.downgrade, f"{HEAD}:{TARGET}")):
            sql = render(action, span)
            self.assertTrue(sql.startswith("BEGIN; ") and sql.endswith(" COMMIT;"))
            self.assertNotIn("CASCADE", sql)
            self.assertNotIn("%(", sql)
            self.assertIn("ACCESS EXCLUSIVE MODE", sql)
            self.assertIn("Unexpected function ACL", sql)
            self.assertIn(f"UPDATE alembic_version SET version_num='{span.split(':')[1]}'", sql)

        # Execute the unmodified generated SQL in both directions, including the
        # transaction and Alembic version update. Use only the verified project.
        self.phase("detach")
        for action, span in ((command.downgrade, f"{HEAD}:{TARGET}"),
                             (command.upgrade, f"{TARGET}:{HEAD}")):
            output = io.StringIO()
            action(Config("alembic.ini", output_buffer=output), span, sql=True)
            with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                check_server(conn, OWNER)
                conn.exec_driver_sql(output.getvalue())
                self.assertEqual(MigrationContext.configure(conn).get_current_revision(), span.split(":")[1])
        self.phase("release")


class HistoricalFixture(Environment):
    @classmethod
    def populate_parent(cls):
        cls.install(PARENT)
        with cls.engine.begin() as conn:
            check_server(conn, OWNER)
            metadata = sa.MetaData()
            metadata.reflect(conn)
            populate(conn, metadata.tables)
        cls.install(TARGET)
        with cls.engine.begin() as conn:
            check_server(conn, OWNER)
            conn.exec_driver_sql("""
                INSERT INTO complaint_mentions
                SELECT gen_random_uuid(), hotel_id, complaint_id, id, author_id, created_at, NULL
                FROM complaint_comments LIMIT 1
            """)
            conn.exec_driver_sql("""
                INSERT INTO notifications(id,hotel_id,recipient_membership_id,complaint_id,
                                          kind,mention_id,created_at)
                SELECT gen_random_uuid(),hotel_id,mentioned_membership_id,complaint_id,'MENTION',id,created_at
                FROM complaint_mentions
            """)


class Populated(HistoricalFixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.populate_parent()
        cls.phase("prepare")
        with cls.engine.connect() as conn:
            cls.before = snapshot(conn)

        def inject(conn, cursor, statement, parameters, context, many):
            if point in statement:
                conn.exec_driver_sql("SELECT 1/0")

        # HS42C-R08 includes the version update itself, before transaction commit.
        for point in ("CREATE TRIGGER guard_session", "UPDATE alembic_version"):
            sa.event.listen(cls.engine, "after_cursor_execute", inject)
            try:
                try:
                    cls.migrate(HEAD)
                except sa.exc.DBAPIError as exc:
                    if exc.orig.sqlstate != "22012":
                        raise
                else:
                    raise AssertionError("Expected injected migration failure")
            finally:
                sa.event.remove(cls.engine, "after_cursor_execute", inject)
            with cls.engine.connect() as conn:
                if snapshot(conn) != cls.before:
                    raise AssertionError("Failed upgrade changed the parent")
                if conn.exec_driver_sql("SELECT count(*) FROM pg_proc WHERE pronamespace='public'::regnamespace").scalar():
                    raise AssertionError("Routine survived rollback")
        cls.migrate(HEAD)
        cls.phase("release")
        cls.clients = {role: cls.login(role) for role in (APP, AUTH, OPERATOR)}

    def test_preservation_and_downgrade_refusal(self):
        state = self.state()
        tables = {name for _, name, _, _, kind in self.before["relations"]
                  if kind == "r" and name != "alembic_version"}
        self.assertEqual(len(tables), 19)
        self.assertEqual(sum(len(self.before[t]) for t in tables), 88)
        for table in tables - {"users"}:
            self.assertTrue(state[table])
            self.assertEqual(self.before[table], state[table])
        with self.engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("""
                SELECT row_to_json(u)::text FROM (SELECT id,first_name,last_name,email,password_hash,
                    is_active,last_login_at,created_at,updated_at,deleted_at,deleted_by FROM users) u ORDER BY 1
            """).all(), self.before["users"])
            self.assertFalse(conn.exec_driver_sql("SELECT bool_or(activated_at IS NOT NULL) FROM users").scalar())
        with self.assertRaises(provision.psycopg.errors.RaiseException) as error:
            self.phase("detach")
        self.assertIn("Refusing populated downgrade", str(error.exception))
        self.assertEqual(state, self.state())

    def historical_scope(self):
        # Preserve the exact 4.2A comparison even though head also supports
        # scoped operator referrals and membership reconciliation.
        metadata = historical_metadata()
        check, = [c for c in metadata.tables["auth_events"].constraints if c.name == "ck_auth_events_scope"]
        check.sqltext = sa.text("""
            (event_type IN ('MEMBERSHIP_CREATE','MEMBERSHIP_CLOSE','MEMBERSHIP_REPLACE',
                            'MEMBERSHIP_EMERGENCY','HOTEL_BOOTSTRAP','HOTEL_RECOVERY')
             AND hotel_id IS NOT NULL AND membership_id IS NOT NULL)
            OR (event_type NOT IN ('MEMBERSHIP_CREATE','MEMBERSHIP_CLOSE','MEMBERSHIP_REPLACE',
                                   'MEMBERSHIP_EMERGENCY','HOTEL_BOOTSTRAP','HOTEL_RECOVERY')
                AND hotel_id IS NULL AND membership_id IS NULL)
        """)
        return metadata

    def test_inventory_and_metadata_parity(self):
        metadata = self.historical_scope()
        with self.engine.connect() as conn:
            catalog = semantic_catalog(conn)
            self.assertEqual(len(catalog["columns"]), 271)  # Including Alembic
            self.assertEqual(len({c[0] for c in catalog["columns"]}), 23)
            self.assertEqual(sum(c[4] == "s" for c in catalog["columns"]), 2)
            self.assertEqual(len({x[0] for x in catalog["enums"]}), 13)
            self.assertEqual(dict(conn.exec_driver_sql("""
                SELECT contype, count(*) FROM pg_constraint WHERE connamespace='public'::regnamespace
                    AND conrelid <> 'public.alembic_version'::regclass GROUP BY contype
            """).all()), {"p": 22, "u": 29, "c": 123, "f": 76})
            indexes = conn.exec_driver_sql("""
                SELECT relname FROM pg_class i JOIN pg_index x ON x.indexrelid = i.oid
                WHERE relnamespace='public'::regnamespace AND NOT EXISTS (
                    SELECT FROM pg_constraint WHERE conindid=i.oid)
            """).scalars().all()
            self.assertEqual(len(indexes), 29)
            self.assertEqual({i for i in indexes if "auth_" in i}, {
                "ix_auth_sessions_user", "ix_auth_sessions_expiry", "ix_auth_tokens_expiry",
                "uq_auth_tokens_outstanding", "ix_auth_events_subject", "ix_auth_events_time",
            })
            self.assertEqual(compare_metadata(MigrationContext.configure(conn), metadata), [])
            assert_catalog(self, conn, metadata)

    def test_independent_orm_ddl(self):
        """HS42C-R07. Compare server-rendered DDL, rolling back the entire alternate schema."""
        metadata = self.historical_scope()
        with self.admin.connect() as conn:
            def definitions():
                catalog = semantic_catalog(conn)
                return {k: [tuple(row) for row in catalog[k] if "alembic_version" not in row[0]]
                        for k in ("columns", "constraints", "indexes", "enums")}

            installed = definitions()
            conn.exec_driver_sql("ALTER SCHEMA public RENAME TO installed")
            conn.exec_driver_sql("CREATE SCHEMA public AUTHORIZATION hotelscope_migrator")
            conn.exec_driver_sql("SET LOCAL ROLE hotelscope_migrator")
            conn.exec_driver_sql("SET LOCAL search_path=public")
            # Metadata event listeners are not copied by deepcopy. Install
            # the mapped native types before emitting the historical tables.
            types = {c.type.name: c.type for t in metadata.tables.values() for c in t.c
                     if isinstance(c.type, sa.Enum)}
            for datatype in types.values():
                datatype.create(conn, checkfirst=False)
            metadata.create_all(conn, checkfirst=False)
            generated = definitions()
            # Grants are installed by migrations, not MetaData.create_all.
            for catalog in (installed, generated):
                for key in ("columns", "enums"):
                    catalog[key] = [row[:-1] for row in catalog[key]]
            self.assertEqual(installed, generated)

    def test_transition_triggers(self):
        with self.engine.connect() as conn:
            triggers = conn.exec_driver_sql("""
                SELECT tgname, relname, tgenabled, tgfoid::regprocedure::text,
                       pg_get_triggerdef(t.oid)
                FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                WHERE relnamespace = 'public'::regnamespace AND NOT tgisinternal
            """).all()
            expected = {
                "guard_activation": ("users", "UPDATE OF activated_at", "ROW"),
                "guard_session": ("auth_sessions", "UPDATE", "ROW"),
                "guard_token": ("auth_tokens", "UPDATE", "ROW"),
                "guard_event": ("auth_events", "DELETE OR UPDATE OR TRUNCATE", "STATEMENT"),
            }
            self.assertCountEqual([t[0] for t in triggers], expected.keys())
            for name, table, enabled, function, definition in triggers:
                target, operations, level = expected[name]
                self.assertEqual((table, enabled, function), (target, "O", "auth_guard_transition()"))
                self.assertIn(f"BEFORE {operations} ON public.{target} FOR EACH {level}", definition)

    def test_acl_and_real_connections(self):
        for role, engine in self.clients.items():
            with self.subTest(role=role), engine.connect() as conn:
                check_server(conn, role)
                procedures = conn.exec_driver_sql("""
                    SELECT proname, proowner::regrole::text, prosecdef, proconfig,
                        has_function_privilege(oid,'EXECUTE'),
                        has_function_privilege(oid,'EXECUTE WITH GRANT OPTION')
                    FROM pg_proc WHERE pronamespace='public'::regnamespace
                """).all()
                self.assertCountEqual([r[0] for r in procedures], ROUTINES.keys())
                for name, owner, definer, settings, allowed, grantable in procedures:
                    self.assertEqual((owner, definer, settings, allowed, grantable), (
                        OWNER, name != "auth_guard_transition", ["search_path=pg_catalog, pg_temp"],
                        role == ROUTINES[name], False,
                    ))
                self.assertEqual(conn.exec_driver_sql("""
                    SELECT count(*) FROM pg_proc p, aclexplode(p.proacl) g
                    WHERE p.pronamespace='public'::regnamespace
                      AND (g.grantee=0 OR g.is_grantable OR g.grantor<>p.proowner)
                """).scalar(), 0)
                assert_privileges(self, conn, revision=HEAD, role=role)
                for sql in ("SELECT password_hash FROM users", "SELECT email FROM users",
                            "SELECT activated_at FROM users", "SELECT * FROM auth_events",
                            "SELECT * FROM auth_tokens", "SELECT * FROM auth_sessions",
                            "UPDATE auth_events SET outcome='DENIAL'", "DELETE FROM auth_events",
                            "TRUNCATE auth_events", "SELECT * FROM alembic_version",
                            "CREATE TABLE forbidden(id int)", "CREATE TEMP TABLE forbidden(id int)",
                            "SET ROLE hotelscope_migrator"):
                    self.rejected(conn, sql, "42501")
                if role != AUTH:
                    self.rejected(conn, "SELECT * FROM auth_lookup('unknown@example.invalid')", "42501")
                if role != APP:
                    self.rejected(conn, "SELECT * FROM complaints", "42501")

    def test_narrow_functions(self):
        with self.clients[OPERATOR].connect() as conn:
            user = uuid4()
            self.assertEqual(conn.exec_driver_sql("""
                SELECT auth_create_pending(%s,'Synthetic','Pending','new@example.invalid',%s,%s,%s)
            """, (user, ENCODING, uuid4(), uuid4())).scalar(), user)
        with self.clients[AUTH].connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM auth_lookup('STAFF@example.invalid')").all(), [])
        # Owner-only fixture writes roll back. Switch roles for calls on uncommitted fixtures.
        with self.admin.connect() as conn:
            user = conn.exec_driver_sql("""
                UPDATE users SET activated_at=clock_timestamp(), password_hash=%s
                WHERE email='STAFF@example.invalid' RETURNING id
            """, (ENCODING,)).scalar_one()
            conn.exec_driver_sql("SET LOCAL ROLE hotelscope_auth")
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM auth_lookup('staff@example.invalid')").one(),
                             (user, ENCODING))
            stmt = "SELECT auth_rehash(%s,%s,%s,%s)"
            for old, new, success in (("wrong", ENCODING, False), (ENCODING, "invalid", False),
                                      (ENCODING, ENCODING[:-1]+"C", True), (ENCODING, ENCODING, False)):
                self.assertEqual(conn.exec_driver_sql(stmt, (user, old, new, uuid4())).scalar(), success)
            conn.exec_driver_sql("RESET ROLE")
            self.assertEqual(conn.exec_driver_sql("SELECT event_type FROM auth_events").scalars().all(), ["REHASH"])
            self.rejected(conn, "UPDATE users SET activated_at=NULL WHERE activated_at IS NOT NULL")
            self.rejected(conn, "DELETE FROM auth_events")
            self.rejected(conn, "UPDATE auth_events SET reason_code=NULL")
            self.rejected(conn, "TRUNCATE auth_events")

    def test_constraints_and_terminal_transitions(self):
        with self.admin.connect() as conn:
            user = conn.exec_driver_sql("SELECT id FROM users LIMIT 1").scalar_one()
            session = uuid4()
            insert = """
                INSERT INTO auth_sessions VALUES (%s,%s,%s,now(),now(),
                    now()+interval '30 minutes',now()+interval '8 hours',NULL,NULL)
            """
            conn.exec_driver_sql(insert, (session, user, bytes(32)))
            self.rejected(conn, insert, "23505", (uuid4(), user, bytes(32)))
            self.rejected(conn, insert, args=(uuid4(), user, bytes(31)))
            self.rejected(conn, insert, "23503", (uuid4(), uuid4(), bytes([1])*32))
            for field in ("id=gen_random_uuid()", "user_id=gen_random_uuid()", "created_at=created_at-interval '1s'",
                          "revoked_at=now()", "revocation_reason='LOGOUT'", "token_digest=sha256(token_digest)",
                          "idle_expires_at=now()", "idle_expires_at=now()+interval '31 minutes'",
                          "last_seen_at=now()-interval '1 minute'"):
                self.rejected(conn, "UPDATE auth_sessions SET " + field)
            self.rejected(conn, insert.replace("8 hours", "7 hours"), args=(uuid4(), user, bytes([2])*32))
            validity = "SELECT auth_session_valid(%s,%s)"
            conn.exec_driver_sql("SET LOCAL ROLE hotelscope_app")
            self.assertFalse(conn.exec_driver_sql(validity, (session,user)).scalar())
            conn.exec_driver_sql("RESET ROLE")
            conn.exec_driver_sql("UPDATE users SET activated_at=now()")
            conn.exec_driver_sql("SET LOCAL ROLE hotelscope_app")
            self.assertTrue(conn.exec_driver_sql(validity, (session,user)).scalar())
            self.assertFalse(conn.exec_driver_sql(validity, (session,uuid4())).scalar())
            conn.exec_driver_sql("RESET ROLE")
            conn.exec_driver_sql("UPDATE auth_sessions SET last_seen_at=now()+interval '1 second'")
            self.rejected(conn, "UPDATE auth_sessions SET revoked_at=now(),revocation_reason='LOGOUT'")
            conn.exec_driver_sql("UPDATE auth_sessions SET revoked_at=last_seen_at,revocation_reason='LOGOUT'")
            self.rejected(conn, "UPDATE auth_sessions SET revocation_reason='RESTORE'")
            self.assertFalse(conn.exec_driver_sql(validity, (session,user)).scalar())
            self.rejected(conn, "UPDATE auth_sessions SET revoked_at=NULL, revocation_reason=NULL")
            token = """
                INSERT INTO auth_tokens VALUES (gen_random_uuid(),%s,%s,%s,now(),
                                                now()+interval '1 hour',NULL,NULL)
            """
            conn.exec_driver_sql(token, (user,"ACTIVATION",bytes(32)))
            self.rejected(conn, token, "23505", (user,"PASSWORD_RESET",bytes(32)))
            self.rejected(conn, token, "23505", (user,"ACTIVATION",bytes([1])*32))
            self.rejected(conn, token, args=(user,"UNKNOWN",bytes([1])*32))
            self.rejected(conn, token, args=(user,"PASSWORD_RESET",bytes(33)))
            for value in ("id=gen_random_uuid()", "user_id=gen_random_uuid()", "token_digest=sha256(token_digest)",
                          "expires_at=expires_at+interval '1s'", "created_at=created_at-interval '1s'",
                          "used_at=expires_at", "revoked_at=now(),used_at=now()", "purpose='PASSWORD_RESET'",
                          "used_at=now()-interval '1 second'"):
                self.rejected(conn, "UPDATE auth_tokens SET " + value)
            conn.exec_driver_sql("UPDATE auth_tokens SET used_at=expires_at-interval '1 microsecond'")
            self.rejected(conn, "UPDATE auth_tokens SET used_at=NULL")
            conn.exec_driver_sql(token, (user,"ACTIVATION",bytes([1])*32))
            expired = token.replace("now(),", "now()-interval '2 hours',").replace("+interval '1 hour'", "-interval '1 hour'")
            conn.exec_driver_sql(expired, (user,"PASSWORD_RESET",bytes([3])*32))
            self.rejected(conn, token, "23505", (user,"PASSWORD_RESET",bytes([2])*32))
            conn.exec_driver_sql("UPDATE auth_tokens SET revoked_at=now() WHERE purpose='PASSWORD_RESET'")
            conn.exec_driver_sql(token, (user,"PASSWORD_RESET",bytes([2])*32))
            conn.exec_driver_sql("UPDATE auth_tokens SET revoked_at=now() WHERE used_at IS NULL AND revoked_at IS NULL")
            self.rejected(conn, "UPDATE auth_tokens SET revoked_at=NULL WHERE revoked_at IS NOT NULL")
            event = """INSERT INTO auth_events(id,occurred_at,request_id,event_type,outcome)
                       VALUES (gen_random_uuid(),now(),gen_random_uuid(),%s,%s)"""
            for kind in ("LOGIN","THROTTLE","ACCOUNT_CREATE","HOTEL_RECOVERY","MEMBERSHIP_CLOSE","UNKNOWN"):
                self.rejected(conn, event, args=(kind, "SUCCESS"))

    def test_audit_scope_and_expiry(self):
        with self.engine.connect() as conn:
            member, subject, hotel = conn.exec_driver_sql(
                "SELECT id, user_id, hotel_id FROM hotel_memberships LIMIT 1"
            ).one()
            other = conn.exec_driver_sql("""
                INSERT INTO hotels(id,name,country_code,city,timezone,created_at,updated_at)
                VALUES(gen_random_uuid(),'Second','TR','Test','UTC',now(),now()) RETURNING id
            """).scalar_one()
            event = """
                INSERT INTO auth_events(id,occurred_at,request_id,event_type,outcome,
                                        subject_user_id,actor_user_id,hotel_id,membership_id)
                VALUES(gen_random_uuid(),now(),gen_random_uuid(),'MEMBERSHIP_CLOSE','SUCCESS',%s,%s,%s,%s)
            """
            conn.exec_driver_sql(event, (subject, subject, hotel, member))
            self.rejected(conn, event, "23503", (subject, subject, other, member))
            self.rejected(conn, event, args=(subject, subject, None, member))
            self.rejected(conn, event, args=(subject, None, hotel, member))
            self.rejected(conn, "UPDATE users SET activated_at=created_at-interval '1 second'")
            conn.exec_driver_sql("UPDATE users SET activated_at=created_at")
            session = conn.exec_driver_sql("""
                INSERT INTO auth_sessions(id,user_id,token_digest,created_at,last_seen_at,
                                          idle_expires_at,absolute_expires_at)
                VALUES(gen_random_uuid(),%s,%s,now()-interval '30 minutes',now()-interval '30 minutes',
                       now(),now()+interval '450 minutes') RETURNING id
            """, (subject, bytes(32))).scalar_one()
            self.assertFalse(conn.exec_driver_sql(
                "SELECT auth_session_valid(%s,%s)", (session, subject)
            ).scalar_one())
            self.rejected(conn, """UPDATE auth_sessions
                SET last_seen_at=now(),idle_expires_at=now()+interval '30 minutes'""")
