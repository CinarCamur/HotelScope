"""Opt-in migration tests. Never run as part of ordinary unittest discovery.

Use a NEW compose.integrity.yaml project with a fresh INTEGRITY_ID as in
docs/INTEGRITY_TESTS.md. Build test and run provision only. Replace the normal
test invocation with (Compose arguments omitted):

    run --rm --no-deps -T -e MIGRATION_TEST_ID=<same ID> -e INTEGRITY_ADMIN_PASSWORD test python -m unittest -v tests.migration_safeguards

Use the documented project cleanup afterwards. This suite owns an empty database.
"""

import os
import subprocess
import unittest

import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

from app.database import database_url
from tests.isolated import RUN_ID, check_server, check_url, verified_engine


PARENT = "a137d82f0c49"
TARGET = "b83c29e41f06"
OWNER = "hotelscope_migrator"


def snapshot(conn):
    """Compare actual rows, revision and catalogs independently of the guard."""
    def rows(sql):
        return conn.exec_driver_sql(sql).all()

    state = {
        "database": rows("SELECT datacl FROM pg_database WHERE datname = current_database()"),
        "memberships": rows("SELECT * FROM pg_auth_members ORDER BY oid"),
        "triggers": rows("""
            SELECT t.oid, t.tgconstraint, t.tgenabled FROM pg_trigger t
            JOIN pg_class c ON c.oid = t.tgrelid
            WHERE c.relnamespace = 'public'::regnamespace ORDER BY t.oid
        """),
        "schema": rows("SELECT nspowner, nspacl FROM pg_namespace WHERE nspname = 'public'"),
        "defaults": rows("SELECT * FROM pg_default_acl ORDER BY oid"),
        "relations": rows("""
            SELECT oid, relname, relowner, relacl, relkind FROM pg_class
            WHERE relnamespace = 'public'::regnamespace ORDER BY oid
        """),
        "columns": rows("""
            SELECT a.attrelid, a.attnum, a.attname, a.atttypid, a.atttypmod, a.attnotnull,
                   a.attgenerated, a.attacl, pg_get_expr(d.adbin, d.adrelid)
            FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
            LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE c.relnamespace = 'public'::regnamespace AND a.attnum > 0 AND NOT a.attisdropped
            ORDER BY 1, 2
        """),
        "constraints": rows("""
            SELECT oid, conrelid, conname, convalidated, pg_get_constraintdef(oid)
            FROM pg_constraint WHERE connamespace = 'public'::regnamespace ORDER BY oid
        """),
        "indexes": rows("""
            SELECT indexrelid, pg_get_indexdef(indexrelid) FROM pg_index
            JOIN pg_class ON oid = indrelid WHERE relnamespace = 'public'::regnamespace
            ORDER BY indexrelid
        """),
        "enums": rows("""
            SELECT t.oid, t.typname, t.typowner, t.typacl, e.enumlabel
            FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid
            WHERE t.typnamespace = 'public'::regnamespace ORDER BY t.oid, e.enumsortorder
        """),
    }
    for _, table, _, _, kind in state["relations"]:
        if kind == "r":
            name = conn.dialect.identifier_preparer.quote(table)
            state[table] = rows(f"SELECT row_to_json(t)::text FROM public.{name} t ORDER BY 1")
    return state


def semantic_catalog(conn):
    """Compare visible definitions and grants across recreated objects, without OIDs."""
    def rows(sql):
        return conn.exec_driver_sql(sql).all()

    return {
        "relations": rows("""
            SELECT relname, relkind, pg_get_userbyid(relowner),
                   ARRAY(SELECT x::text FROM unnest(relacl) x ORDER BY 1)
            FROM pg_class WHERE relnamespace = 'public'::regnamespace ORDER BY relname
        """),
        "columns": rows("""
            SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
                   a.attgenerated, a.attidentity, a.attcollation::regcollation::text,
                   pg_get_expr(d.adbin, d.adrelid),
                   ARRAY(SELECT x::text FROM unnest(a.attacl) x ORDER BY 1)
            FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
            LEFT JOIN pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
            WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'
              AND a.attnum > 0 AND NOT a.attisdropped
            ORDER BY c.relname, a.attnum
        """),
        "constraints": rows("""
            SELECT conrelid::regclass::text, conname, convalidated, pg_get_constraintdef(oid)
            FROM pg_constraint WHERE connamespace = 'public'::regnamespace ORDER BY 1, 2
        """),
        "indexes": rows("""
            SELECT pg_get_indexdef(indexrelid), indisvalid, indisready FROM pg_index
            JOIN pg_class ON oid = indrelid WHERE relnamespace = 'public'::regnamespace ORDER BY 1
        """),
        "enums": rows("""
            SELECT t.typname, pg_get_userbyid(t.typowner), e.enumlabel,
                   ARRAY(SELECT x::text FROM unnest(t.typacl) x ORDER BY 1)
            FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid
            WHERE t.typnamespace = 'public'::regnamespace ORDER BY t.typname, e.enumsortorder
        """),
        "schema": rows("SELECT nspowner::regrole::text, nspacl FROM pg_namespace WHERE nspname = 'public'"),
        "database": rows("SELECT datacl FROM pg_database WHERE datname = current_database()"),
        "defaults": rows("""
            SELECT defaclrole::regrole::text, defaclnamespace::regnamespace::text,
                   defaclobjtype, defaclacl FROM pg_default_acl ORDER BY 1, 2, 3
        """),
        "roles": rows("SELECT * FROM public.roles ORDER BY id"),
        "sources": rows("SELECT * FROM public.review_sources ORDER BY id"),
    }


class DisposableMigrationCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not RUN_ID or os.getenv("MIGRATION_TEST_ID") != RUN_ID:
            raise RuntimeError("Dedicated migration test project required")
        check_url(database_url, "hotelscope_app")
        url = database_url.set(username=OWNER, password=os.environ["MIGRATION_PASSWORD"])
        cls.engine = verified_engine(url, OWNER)
        cls.addClassCleanup(cls.engine.dispose)
        with cls.engine.connect() as conn:
            check_server(conn, OWNER)
            if sa.inspect(conn).get_table_names(schema="public"):
                raise RuntimeError("Migration tests require an empty disposable database")
        scripts = ScriptDirectory.from_config(Config("alembic.ini"))
        cls.revision = scripts.get_revision(TARGET).module

    @classmethod
    def install(cls, version):
        with cls.engine.connect() as conn:
            check_server(conn, OWNER)
            current = MigrationContext.configure(conn).get_current_revision()
        if current not in (None, PARENT, TARGET) or version not in (PARENT, TARGET):
            raise RuntimeError("Unexpected migration test revision")
        if current == version:
            return
        direction = "downgrade" if current == TARGET else "upgrade"
        env = os.environ.copy()
        env.pop("INTEGRITY_ADMIN_PASSWORD", None)
        env.update(POSTGRES_USER=OWNER, POSTGRES_PASSWORD=cls.engine.url.password)
        subprocess.run(
            ["alembic", direction, version], check=True, env=env,
        )

    def rejected(self, version, sql, message, *, admin=None):
        # Put drift outside the migration savepoint. Closing the connection
        # then rolls back only this case's setup, even if an assertion fails.
        with (admin or self.engine).connect() as conn:
            check_server(conn, "integrity_admin" if admin else OWNER)
            context = MigrationContext.configure(conn)
            self.assertEqual(context.get_current_revision(), version)
            conn.exec_driver_sql(sql)
            if admin:
                conn.exec_driver_sql("SET LOCAL ROLE hotelscope_migrator")
                check_server(conn, OWNER)
            before = snapshot(conn)
            commands = []

            @sa.event.listens_for(conn, "before_cursor_execute")
            def record(connection, cursor, statement, parameters, context, many):
                commands.append(statement.split()[0].upper())

            migrate = self.revision.upgrade if version == PARENT else self.revision.downgrade
            with self.assertRaises(sa.exc.DBAPIError) as error:
                with conn.begin_nested(), Operations.context(context):
                    migrate()
            self.assertEqual(error.exception.orig.sqlstate, "P0001")
            self.assertIn(message, error.exception.orig.diag.message_primary)
            self.assertLessEqual(set(commands), {"SAVEPOINT", "DO", "SET", "LOCK", "ROLLBACK"})
            self.assertEqual(snapshot(conn), before)


class MigrationSafeguards(DisposableMigrationCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Capture a pristine parent before any test can round-trip the schema.
        cls.install(PARENT)
        with cls.engine.connect() as conn:
            check_server(conn, OWNER)
            cls.pristine = semantic_catalog(conn)

    def admin_engine(self):
        url = database_url.set(username="integrity_admin", password=os.environ["INTEGRITY_ADMIN_PASSWORD"])
        engine = verified_engine(url, "integrity_admin")
        self.addCleanup(engine.dispose)
        return engine

    def test_database_and_membership_drift(self):
        admin = self.admin_engine()
        db = database_url.database  # Already validated against the generated test ID.
        for version in (PARENT, TARGET):
            self.install(version)
            for grant in ("CREATE TO hotelscope_app", "CREATE TO hotelscope_migrator",
                          "TEMPORARY TO hotelscope_app", "TEMPORARY TO PUBLIC", "CREATE TO PUBLIC"):
                privilege, grantee = grant.split(" TO ")
                with self.subTest(version=version, grant=grant):
                    self.rejected(version, f"GRANT {privilege} ON DATABASE {db} TO {grantee}",
                                  "database privileges", admin=admin)
            for role in ("hotelscope_app", OWNER):
                for sql in (
                    f"GRANT {role} TO unexpected",
                    f"GRANT CREATE ON DATABASE {db} TO unexpected; GRANT unexpected TO {role}",
                ):
                    with self.subTest(version=version, sql=sql):
                        self.rejected(version, "CREATE ROLE unexpected; " + sql,
                                      "role attributes", admin=admin)

    def test_ineffective_fk_triggers(self):
        admin = self.admin_engine()
        for version in (PARENT, TARGET):
            self.install(version)
            with admin.connect() as conn:
                check_server(conn, "integrity_admin")
                trigger = conn.exec_driver_sql("""
                    SELECT quote_ident(t.tgname) FROM pg_trigger t
                    JOIN pg_constraint k ON k.oid = t.tgconstraint
                    WHERE k.conname = 'fk_reviews_source_id' AND t.tgisinternal
                      AND t.tgrelid = 'public.reviews'::regclass
                    ORDER BY t.tgname LIMIT 1
                """).scalar_one()
            for mode in ("DISABLE", "ENABLE REPLICA"):
                with self.subTest(version=version, mode=mode):
                    self.rejected(version, f"ALTER TABLE reviews {mode} TRIGGER {trigger}",
                                  "foreign key triggers", admin=admin)

    def test_acl_drift(self):
        for version in (PARENT, TARGET):
            self.install(version)
            for sql, message in (
                ("GRANT SELECT ON reviews TO PUBLIC", "table ACL"),
                ("GRANT SELECT ON reviews TO pg_monitor", "table ACL"),
                ("GRANT SELECT ON reviews TO hotelscope_app WITH GRANT OPTION", "table ACL"),
                ("GRANT SELECT (id) ON reviews TO PUBLIC", "column ACL"),
                ("GRANT UPDATE (updated_at) ON reviews TO pg_monitor", "column ACL"),
                ("GRANT UPDATE (updated_at) ON reviews TO hotelscope_app WITH GRANT OPTION",
                 "column ACL"),
                ("GRANT USAGE ON TYPE complaint_status TO pg_monitor", "enum ACL"),
                ("ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO PUBLIC", "default privileges"),
                ("ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO pg_monitor", "default privileges"),
                ("ALTER DEFAULT PRIVILEGES REVOKE ALL ON TYPES FROM hotelscope_migrator",
                 "default privileges"),
                ("ALTER DEFAULT PRIVILEGES REVOKE ALL ON TABLES FROM hotelscope_migrator",
                 "default privileges"),
                ("REVOKE UPDATE (updated_at) ON reviews FROM hotelscope_app", "column privileges"),
            ):
                with self.subTest(version=version, sql=sql):
                    self.rejected(version, sql, message)

    def test_definition_drift(self):
        for version in (PARENT, TARGET):
            self.install(version)
            for sql in (
                "ALTER TABLE reviews DROP CONSTRAINT ck_reviews_original_text_nonblank, "
                "ADD CONSTRAINT ck_reviews_original_text_nonblank CHECK (true)",
                "ALTER TABLE reviews DROP CONSTRAINT fk_reviews_source_id, "
                "ADD CONSTRAINT fk_reviews_source_id FOREIGN KEY (source_id) "
                "REFERENCES review_sources(id) ON DELETE CASCADE",
                "ALTER TABLE reviews DROP CONSTRAINT uq_reviews_hotel_id_idempotency_key, "
                "ADD CONSTRAINT uq_reviews_hotel_id_idempotency_key UNIQUE (idempotency_key)",
                "DROP INDEX uq_membership_active; CREATE UNIQUE INDEX uq_membership_active "
                "ON hotel_memberships (user_id, hotel_id) WHERE NOT is_active",
                "DROP INDEX ix_reviews_recent; CREATE INDEX ix_reviews_recent "
                "ON reviews (hotel_id, created_at ASC)",
                "ALTER TABLE reviews DROP CONSTRAINT fk_reviews_source_id, "
                "ADD CONSTRAINT fk_reviews_source_id FOREIGN KEY (source_id) "
                "REFERENCES roles(id) ON DELETE RESTRICT",
            ):
                with self.subTest(version=version, sql=sql):
                    self.rejected(version, sql, "Unexpected PostgreSQL definitions")

    def test_v13_drift(self):
        self.install(TARGET)
        self.rejected(TARGET, "GRANT SELECT ON notifications TO PUBLIC", "table ACL")
        for sql in (
            "ALTER TABLE complaints DROP CONSTRAINT ck_complaints_location_nonblank, "
            "ADD CONSTRAINT ck_complaints_location_nonblank CHECK "
            "(location IS NULL OR length(location) > 5)",
            "ALTER TABLE complaints ALTER COLUMN policy_scope SET EXPRESSION AS (1::smallint)",
        ):
            with self.subTest(sql=sql):
                self.rejected(TARGET, sql, "Unexpected PostgreSQL definitions: complaints")

    def test_valid_round_trip(self):
        def capture(version):
            self.install(version)
            with self.engine.connect() as conn:
                check_server(conn, OWNER)
                self.assertEqual(MigrationContext.configure(conn).get_current_revision(), version)
                return semantic_catalog(conn)

        parent = capture(PARENT)
        self.assertEqual(parent, self.pristine)
        target = capture(TARGET)
        for key in ("roles", "sources"):
            self.assertEqual(parent[key], target[key])
        self.assertEqual(capture(PARENT), parent)
        self.assertEqual(capture(TARGET), target)

    def test_seed_drift(self):
        self.install(TARGET)
        for sql in (
            "UPDATE roles SET created_at = created_at + interval '1 day'",
            "UPDATE review_sources SET name = 'Modified' WHERE code = 'GOOGLE'",
            "UPDATE review_sources SET created_at = created_at - interval '1 day', "
            "updated_at = updated_at - interval '1 day'",
        ):
            with self.subTest(sql=sql):
                self.rejected(TARGET, sql, "modified lookup seeds")
