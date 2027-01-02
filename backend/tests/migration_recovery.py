"""Real PG17 custom archives. See docs/INTEGRITY_TESTS.md for the two-stage runner."""

import os
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext

import provision
from app.database import Base, database_url
from tests.isolated import RUN_ID, check_server, check_url
from tests.migration_safeguards import OWNER, TARGET, semantic_catalog
from tests.migration_v14 import ADMIN, APP, AUTH, HEAD, OPERATOR, HistoricalFixture, historical_metadata
from tests.schema_contract import assert_privileges


SESSIONS = "d8b74f213ea6"
CHANGE = "e2a19d3b745c"
CODES = "f46a7c31b902"
ADMINISTRATION = "ab62d509fc81"
LIFECYCLE = "b71c49e60ad2"


def seed(state):
    """Create a populated archive source only on the verified empty project."""
    case = HistoricalFixture
    case.setUpClass()
    try:
        case.populate_parent()
        with case.engine.begin() as conn:
            check_server(conn, OWNER)
            conn.exec_driver_sql("""
                UPDATE users SET password_hash='fixture-'||id::text, last_login_at=created_at;
                INSERT INTO users(id,first_name,last_name,email,password_hash,is_active,
                                  created_at,updated_at,deleted_at,deleted_by)
                SELECT gen_random_uuid(),'Legacy','Test',label||'@example.invalid','fixture-'||label,
                       false,now(),now(),CASE WHEN deleted THEN now() END,CASE WHEN deleted THEN u.id END
                FROM (SELECT id FROM users LIMIT 1) u
                CROSS JOIN (VALUES ('inactive',false),('deleted',true)) v(label,deleted)
            """)
        if state == "v13":
            return
        case.phase("prepare")
        case.migrate(HEAD)
        if state in ("sessions", "staged", "change", "codes", "administration", "lifecycle"):
            with patch("sqlalchemy.create_engine", return_value=case.engine):
                revisions = {"change": CHANGE, "codes": CODES, "administration": ADMINISTRATION, "lifecycle": LIFECYCLE}
                command.upgrade(Config("alembic.ini"), revisions.get(state, SESSIONS))
        if state != "staged":
            case.phase("release")
        with case.engine.begin() as conn:
            check_server(conn, OWNER)
            conn.exec_driver_sql("""
                UPDATE users SET activated_at=created_at;
                INSERT INTO auth_sessions
                SELECT gen_random_uuid(),u.id,sha256(convert_to(label,'UTF8')),t,t,
                       t+interval '30 min',t+interval '8 hours',
                       CASE WHEN label='revoked' THEN t END,CASE WHEN label='revoked' THEN 'LOGOUT' END
                FROM users u CROSS JOIN (VALUES ('live',now()),('revoked',now()),
                     ('expired',now()-interval '31 minutes')) v(label,t)
                WHERE email='STAFF@example.invalid';
                INSERT INTO auth_sessions
                SELECT gen_random_uuid(),id,sha256('inactive'),now(),now(),
                       now()+interval '30 min',now()+interval '8 hours',NULL,NULL
                FROM users WHERE email='inactive@example.invalid';
                INSERT INTO auth_tokens
                SELECT gen_random_uuid(),id,'PASSWORD_RESET',sha256(convert_to(label,'UTF8')),
                       now(),now()+interval '15 min',CASE WHEN label='used' THEN now() END,
                       CASE WHEN label='revoked' THEN now() END
                FROM users CROSS JOIN (VALUES ('live'),('used'),('revoked')) v(label)
                WHERE email='STAFF@example.invalid';
                INSERT INTO auth_events(id,occurred_at,request_id,event_type,outcome,subject_user_id)
                SELECT gen_random_uuid(),now(),gen_random_uuid(),'LOGIN','SUCCESS',id
                FROM users WHERE email='STAFF@example.invalid'
            """)
            if state == "administration":
                conn.exec_driver_sql("""
                    INSERT INTO auth_events(id,occurred_at,request_id,event_type,outcome,
                                            subject_user_id,operator_ref,hotel_id)
                    SELECT gen_random_uuid(),now(),gen_random_uuid(),'ENROLLMENT','SUCCESS',id,gen_random_uuid(),
                           CASE WHEN scoped THEN (SELECT id FROM hotels ORDER BY id LIMIT 1) END
                    FROM users CROSS JOIN (VALUES (true),(false)) v(scoped) WHERE email='STAFF@example.invalid'
                """)
            if state in ("codes", "administration", "lifecycle"):
                conn.exec_driver_sql("""
                    INSERT INTO auth_tokens
                    SELECT gen_random_uuid(),id,kind,sha256(uuid_send(gen_random_uuid())),
                           now()-interval '1 day',
                           CASE WHEN label='expired' THEN now() ELSE now()+interval '1 hour' END,
                           CASE WHEN label='used' THEN now() END,CASE WHEN label='revoked' THEN now() END
                    FROM users CROSS JOIN (VALUES ('ACTIVATION','live'),('ACTIVATION','used'),
                         ('ACTIVATION','revoked'),('ACTIVATION','expired'),('PASSWORD_RESET','expired')) v(kind,label)
                    WHERE email=CASE WHEN label='expired' THEN 'inactive@example.invalid' ELSE 'STAFF@example.invalid' END
                """)
            if state == "lifecycle":
                subject, candidate = conn.exec_driver_sql("""
                    INSERT INTO users(id,first_name,last_name,email,password_hash,is_active,activated_at,created_at,updated_at)
                    SELECT gen_random_uuid(),'Archive','Test',label||'@example.invalid',%s,true,now(),now(),now()
                    FROM (VALUES ('compromise'),('referral')) v(label) RETURNING id
                """, ("$argon2id$v=19$m=65536,t=3,p=1$" + "A" * 22 + "$" + "A" * 43,)).scalars().all()
                request, operator = uuid4(), uuid4()
                if not conn.exec_driver_sql("""
                    SELECT auth_refer(%s,(SELECT id FROM hotels WHERE is_active AND deleted_at IS NULL LIMIT 1),
                                      sha256('referral'),%s,gen_random_uuid())
                """, (candidate, operator)).scalar_one():
                    raise AssertionError("Missing referral")
                if not conn.exec_driver_sql("SELECT auth_compromise(%s,%s,%s)",
                                            (subject, operator, request)).scalar_one():
                    raise AssertionError("Missing compromise declaration")
                if not conn.exec_driver_sql("SELECT auth_replacement_issue(%s,%s,sha256('fixture'),%s,%s)",
                                            (subject, request, operator, uuid4())).scalar_one():
                    raise AssertionError("Missing replacement grant")
    finally:
        case.doClassCleanups()


def records(conn):
    return {name: dict(conn.exec_driver_sql(f'SELECT id,to_jsonb(t) FROM "{name}" t').all())
            for name in sa.inspect(conn).get_table_names(schema="public") if name != "alembic_version"}


def definitions(conn):
    catalog = semantic_catalog(conn)
    # Database grants belong to the new target. Check them separately.
    del catalog["database"]
    catalog["relations"] = conn.exec_driver_sql("""
        SELECT relname,relkind,relowner::regrole::text,
            CASE WHEN relkind='r' THEN coalesce(relacl,acldefault('r',relowner)) ELSE relacl END
        FROM pg_class WHERE relnamespace='public'::regnamespace ORDER BY 1
    """).all()
    catalog["functions"] = conn.exec_driver_sql("""
        SELECT pg_get_functiondef(oid),proowner::regrole::text,proacl::text
        FROM pg_proc WHERE pronamespace='public'::regnamespace ORDER BY proname
    """).all()
    catalog["triggers"] = conn.exec_driver_sql("""
        SELECT pg_get_triggerdef(oid),tgenabled FROM pg_trigger WHERE NOT tgisinternal ORDER BY tgname
    """).all()
    return catalog


def reparse_pristine(conn):
    """R03: independently reproduce PG's deparse/reparse round trip on the source, then roll back."""
    for table, name, check in conn.exec_driver_sql("""
        SELECT conrelid::regclass::text,conname,pg_get_constraintdef(oid) FROM pg_constraint
        WHERE connamespace='public'::regnamespace AND contype='c'
    """).all():
        conn.exec_driver_sql(f"ALTER TABLE {table} DROP CONSTRAINT {name}, ADD CONSTRAINT {name} {check}")
    index = conn.exec_driver_sql("SELECT pg_get_indexdef('uq_notice_event'::regclass)").scalar_one()
    conn.exec_driver_sql("DROP INDEX uq_notice_event")
    conn.exec_driver_sql(index)
    trigger = conn.exec_driver_sql("""
        SELECT pg_get_triggerdef(oid) FROM pg_trigger
        WHERE tgname='order_lifecycle' AND tgrelid=to_regclass('public.auth_events')
    """).scalar_one_or_none()
    if trigger:
        conn.exec_driver_sql("DROP TRIGGER order_lifecycle ON public.auth_events")
        conn.exec_driver_sql(trigger)


class Archive(unittest.TestCase):
    revision = HEAD

    def setUp(self):
        if not RUN_ID or os.getenv("MIGRATION_TEST_ID") != RUN_ID:
            self.fail("Dedicated migration test project required")
        check_url(database_url, APP)
        self.destination = "hs_restore_" + self.state
        self.passwords = {
            ADMIN: os.environ["INTEGRITY_ADMIN_PASSWORD"], OWNER: os.environ["MIGRATION_PASSWORD"],
            APP: database_url.password, AUTH: os.environ["INTEGRITY_AUTH_PASSWORD"],
            OPERATOR: os.environ["INTEGRITY_OPERATOR_PASSWORD"],
        }
        self.enterContext(patch.dict(
            os.environ, POSTGRES_USER=ADMIN, POSTGRES_PASSWORD=self.passwords[ADMIN],
            APP_PASSWORD=self.passwords[APP], AUTH_PASSWORD=self.passwords[AUTH],
            OPERATOR_PASSWORD=self.passwords[OPERATOR],
        ))
        self.operator = uuid4()
        self.source = self.login(OWNER, original=True)
        self.admin = self.login(ADMIN)

    def login(self, role, original=False):
        database = database_url.database if original else self.destination
        url = database_url.set(database=database, username=role, password=self.passwords[role])
        engine = sa.create_engine(url, hide_parameters=True, poolclass=sa.pool.NullPool)
        self.addCleanup(engine.dispose)
        with engine.connect() as conn:
            if original:
                check_server(conn, role)
            else:
                self.assertEqual(conn.exec_driver_sql("""
                    SELECT current_database(),current_user,pg_get_userbyid(datdba),
                           current_setting('server_version_num')::int/10000,
                           current_setting('hotelscope.integrity_id',true)
                    FROM pg_database WHERE datname=current_database()
                """).one(), (database, role, ADMIN, 17, RUN_ID))
        return engine

    def compare_archive(self):
        with self.source.connect() as source, self.admin.connect() as restored:
            revision = TARGET if self.state == "v13" else self.revision
            for conn in (source, restored):
                self.assertEqual(conn.exec_driver_sql("SELECT * FROM alembic_version").scalar_one(), revision)
            before = records(source)
            self.assertTrue(all(before.values()))
            self.assertTrue(before == records(restored), "Archive rows differ")
            self.assertTrue(restored.exec_driver_sql("""
                SELECT NOT EXISTS (SELECT FROM aclexplode(datacl) WHERE grantee<>datdba)
                FROM pg_database WHERE datname=current_database()
            """).scalar_one())
            reparse_pristine(source)
            self.assertEqual(definitions(source), definitions(restored))
        return before

    def verify(self):
        provision.provision("verify")
        engine = self.login(OWNER)
        with engine.connect() as conn:
            context = MigrationContext.configure(conn)
            self.assertEqual(context.get_current_revision(), self.revision)
            metadata = Base.metadata if self.revision == LIFECYCLE else historical_metadata()
            self.assertEqual(compare_metadata(context, metadata), [])
        if self.revision == LIFECYCLE:
            with patch("sqlalchemy.create_engine", return_value=engine):
                command.check(Config("alembic.ini"))
        for role in (APP, AUTH, OPERATOR):
            with self.login(role).connect() as conn:
                assert_privileges(self, conn, revision=self.revision, role=role)
                self.assertFalse(conn.exec_driver_sql("""
                    SELECT has_database_privilege(current_database(),'TEMP')
                        OR has_database_privilege(current_database(),'CREATE')
                        OR has_database_privilege(current_database(),'CONNECT WITH GRANT OPTION')
                """).scalar_one())


    def upgrade_change(self):
        with patch("sqlalchemy.create_engine", return_value=self.login(OWNER)):
            command.upgrade(Config("alembic.ini"), CHANGE)
        self.revision = CHANGE
        self.verify()
        self.upgrade_codes()

    def upgrade_codes(self):
        with patch("sqlalchemy.create_engine", return_value=self.login(OWNER)):
            command.upgrade(Config("alembic.ini"), CODES)
        self.revision = CODES
        self.verify()
        self.upgrade_administration()

    def upgrade_administration(self):
        with patch("sqlalchemy.create_engine", return_value=self.login(OWNER)):
            command.upgrade(Config("alembic.ini"), ADMINISTRATION)
        self.revision = ADMINISTRATION
        self.verify()
        self.upgrade_lifecycle()

    def upgrade_lifecycle(self):
        with patch("sqlalchemy.create_engine", return_value=self.login(OWNER)):
            command.upgrade(Config("alembic.ini"), LIFECYCLE)
        self.revision = LIFECYCLE
        self.verify()


class Parent(Archive):
    state = "v13"

    def test_restored_parent(self):
        """HS42C-R01/R03/R11. Compare every historical field of active, inactive and deleted accounts."""
        before = self.compare_archive()
        self.assertEqual(sum(map(len, before.values())), 90)
        provision.provision("recover", self.destination, self.state)
        with patch.dict(os.environ, POSTGRES_DB=self.destination):
            provision.provision("prepare")
            with patch("sqlalchemy.create_engine", return_value=self.login(OWNER)):
                command.upgrade(Config("alembic.ini"), HEAD)
            provision.provision("release")
            self.verify()
            with patch("sqlalchemy.create_engine", return_value=self.login(OWNER)):
                command.upgrade(Config("alembic.ini"), SESSIONS)
            self.revision = SESSIONS
            self.verify()
            self.upgrade_change()
        with self.admin.connect() as conn:
            after = records(conn)
            for name in ("auth_sessions", "auth_tokens", "auth_events"):
                self.assertFalse(after.pop(name))
            for user in after["users"].values():
                self.assertIsNone(user.pop("activated_at"))
            self.assertTrue(after == before, "Changed legacy fields")
            self.assertFalse(conn.exec_driver_sql("""
                SELECT EXISTS (SELECT FROM users u CROSS JOIN LATERAL auth_lookup(u.email))
            """).scalar_one())


class AuthenticationArchive(Archive):

    def validity(self, original):
        """HS42C-R12. Use the actual business login in a pinned read-only snapshot."""
        with self.login(OWNER, original).connect() as conn:
            sessions = conn.exec_driver_sql("""
                SELECT s.id,s.user_id,u.is_active AND s.revoked_at IS NULL AND s.idle_expires_at>now()
                FROM auth_sessions s JOIN users u ON s.user_id=u.id
            """).all()
        self.assertEqual(len(sessions), 4)
        self.assertEqual(sum(row[2] for row in sessions), int(original))
        with self.login(APP, original).connect() as conn:
            conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            for session, user, expected in sessions:
                sql = "SELECT auth_session_valid(%s,%s)"
                self.assertEqual(conn.exec_driver_sql(sql, (session,user)).scalar_one(), expected)
                self.assertFalse(conn.exec_driver_sql(sql, (session,uuid4())).scalar_one())

    def restore(self):
        """HS42C-R02/R03. Preserve terminal states, quarantine on failure, cancel every outstanding proof."""
        before = self.compare_archive()
        if self.state != "staged":
            self.validity(True)
        phase = "staged" if self.state == "staged" else "released"
        operator = str(self.operator)
        with self.assertRaises(SystemExit):
            wrong = "released" if phase == "staged" else "staged"
            provision.provision("recover", self.destination, wrong, operator)
        # Fail after the session writes and audit insert, before token cancellation.
        execute = provision.psycopg.Connection.execute

        def interrupt(conn, query, *args, **kwargs):
            if isinstance(query, str) and "UPDATE public.auth_tokens SET revoked_at" in query:
                return execute(conn, "SELECT 1/0")
            return execute(conn, query, *args, **kwargs)

        with patch.object(provision.psycopg.Connection, "execute", interrupt):
            with self.assertRaises(provision.psycopg.errors.DivisionByZero):
                provision.provision("recover", self.destination, phase, operator)
        self.assertTrue(self.compare_archive() == before)
        provision.provision("recover", self.destination, phase, operator)
        with self.assertRaises(SystemExit):
            provision.provision("recover", self.destination, phase, operator)
        with patch.dict(os.environ, POSTGRES_DB=self.destination):
            if phase == "staged":
                with self.assertRaises(SystemExit):
                    self.verify()
                provision.provision("release")
            self.verify()
            self.drift()
        self.validity(False)
        with self.admin.connect() as conn:
            after = records(conn)
        expected_users = set()
        for name in ("auth_sessions", "auth_tokens"):
            for key, row in before[name].items():
                if row["revoked_at"] is None and row.get("used_at") is None:
                    self.assertIsNotNone(after[name][key]["revoked_at"])
                    after[name][key]["revoked_at"] = None
                    if name == "auth_sessions":
                        self.assertEqual(after[name][key]["revocation_reason"], "RESTORE")
                        after[name][key]["revocation_reason"] = None
                        expected_users.add(row["user_id"])
        evidence = after["auth_events"]
        new = [evidence.pop(key) for key in evidence.keys() - before["auth_events"].keys()]
        if self.state in ("administration", "lifecycle"):
            referral, = [row for row in new if row["event_type"] == "ENROLLMENT"]
            original, = [row for row in evidence.values() if row["event_type"] == "ENROLLMENT" and row["hotel_id"]]
            self.assertIsNone(referral["hotel_id"])
            self.assertEqual((referral["subject_user_id"], referral["request_id"], referral["operator_ref"],
                              referral["reason_code"], referral["outcome"]),
                             (original["subject_user_id"], original["request_id"], operator, "RESTORE", "SUCCESS"))
            new.remove(referral)
        self.assertEqual(len({row["request_id"] for row in new}), 1)
        self.assertCountEqual([row["subject_user_id"] for row in new], expected_users)
        for event in new:
            self.assertEqual((event["event_type"], event["reason_code"], event["outcome"], event["operator_ref"]),
                             ("SESSION_REVOKE", "RESTORE", "SUCCESS", operator))
        self.assertTrue(after == before, "Unexpected changes to restored data")

    def drift(self):
        """HS42C-R04. Every simulated discrepancy remains inside an uncommitted transaction."""
        for sql in (
            "ALTER TABLE reviews DROP CONSTRAINT ck_reviews_rating_range, ADD CONSTRAINT ck_reviews_rating_range CHECK (true)",
            "DROP INDEX uq_notice_event; CREATE UNIQUE INDEX uq_notice_event ON notifications(id) WHERE false",
            "GRANT SELECT ON auth_tokens TO hotelscope_app",
            "GRANT SELECT(password_hash) ON users TO hotelscope_auth",
            "GRANT EXECUTE ON FUNCTION auth_lookup(text) TO hotelscope_auth WITH GRANT OPTION",
            "ALTER FUNCTION auth_lookup(text) SET search_path=public",
            "ALTER TABLE auth_events DISABLE TRIGGER guard_event",
        ):
            with self.subTest(drift=sql), self.admin.connect() as conn:
                raw = conn.connection.driver_connection
                raw.execute(sql)
                with self.assertRaises(provision.psycopg.errors.RaiseException), raw.transaction():
                    provision.authentication(raw, "verify",
                                             (self.passwords[ADMIN], self.passwords[APP], self.passwords[OWNER]))


class Released(AuthenticationArchive):
    state = "released"

    def test_restored_release(self):
        self.restore()
        with patch.dict(os.environ, POSTGRES_DB=self.destination):
            with patch("sqlalchemy.create_engine", return_value=self.login(OWNER)):
                command.upgrade(Config("alembic.ini"), SESSIONS)
            self.revision = SESSIONS
            self.verify()
            self.upgrade_change()
        self.validity(False)


class Sessions(AuthenticationArchive):
    state = "sessions"
    revision = SESSIONS

    def test_restored_sessions(self):
        self.restore()
        with patch.dict(os.environ, POSTGRES_DB=self.destination):
            self.upgrade_change()
        self.validity(False)


class Staged(AuthenticationArchive):
    state = "staged"
    revision = SESSIONS

    def test_restored_staged(self):
        self.restore()
        with patch.dict(os.environ, POSTGRES_DB=self.destination):
            self.upgrade_change()
        self.validity(False)


class Change(AuthenticationArchive):
    state = "change"
    revision = CHANGE

    def test_restored_change(self):
        self.restore()
        with patch.dict(os.environ, POSTGRES_DB=self.destination):
            self.upgrade_codes()
        self.validity(False)


class Codes(AuthenticationArchive):
    state = "codes"
    revision = CODES

    def test_restored_codes(self):
        self.restore()
        with patch.dict(os.environ, POSTGRES_DB=self.destination):
            self.upgrade_administration()
        self.validity(False)


class Administration(AuthenticationArchive):
    state = "administration"
    revision = ADMINISTRATION

    def test_restored_administration(self):
        self.restore()
        with patch.dict(os.environ, POSTGRES_DB=self.destination):
            self.upgrade_lifecycle()
        self.validity(False)


class Lifecycle(AuthenticationArchive):
    state = "lifecycle"
    revision = LIFECYCLE

    def test_restored_lifecycle(self):
        self.restore()
        with self.login(OWNER).connect() as conn:
            self.assertEqual(conn.exec_driver_sql("""
                SELECT auth_replacement_required(user_id), revoked_at IS NOT NULL,
                       auth_code_proof(token_digest,purpose) IS NULL
                FROM auth_tokens WHERE purpose='SUSPENDED_RESET'
            """).one(), (True, True, True))
            subject, site = conn.exec_driver_sql("""
                SELECT subject_user_id,hotel_id FROM auth_events WHERE event_type='ENROLLMENT'
                  AND hotel_id IS NOT NULL
            """).one()
        # Both restored evidence and the real pre-restore issue survive.
        # Only the latter uses a slot in the fifteen-minute budget.
        with self.login(OPERATOR).begin() as conn:
            for i in range(5):
                self.assertEqual(conn.exec_driver_sql("""
                    SELECT auth_refer(%s,%s,sha256(uuid_send(gen_random_uuid())),%s,gen_random_uuid())
                """, (subject, site, self.operator)).scalar_one(), i < 4)


if __name__ == "__main__":
    if sys.argv[1:] not in (["v13"], ["released"], ["sessions"], ["staged"], ["change"], ["codes"],
                            ["administration"], ["lifecycle"]):
        sys.exit("Specify v13, released, sessions, staged, change, codes, administration or lifecycle")
    seed(sys.argv[1])
