"""Render Alembic scripts in memory only. No DBAPI connection or SQL execution."""

import io
import re
import unittest
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.dialects.postgresql import ENUM, CreateEnumType, dialect
from sqlalchemy.schema import CreateColumn, CreateIndex

from app import models  # Register tables before rendering the revisions.
from app.database import Base


PARENT = "a137d82f0c49"
CURRENT = "b83c29e41f06"
PG = dialect()


def render(action, target):
    output = io.StringIO()
    with patch("sqlalchemy.create_engine", side_effect=AssertionError("Offline only")):
        action(Config("alembic.ini", output_buffer=output), target, sql=True)
    return " ".join(output.getvalue().split())


def definitions(sql):
    """Extract explicit CREATE definitions from this project's offline scripts."""
    columns, constraints = {}, {}
    for name, body in re.findall(r"CREATE TABLE (\w+) \((.*?)\);", sql):
        if name == "alembic_version":
            continue
        fields, *keys = body.strip().split(", CONSTRAINT ")
        columns[name] = re.split(r", (?=[a-z_]+ )", fields)
        for key in keys:
            constraints[key.split()[0]] = (name, "CONSTRAINT " + key)
    for name, key in re.findall(r"ALTER TABLE (\w+) ADD CONSTRAINT (.*?);", sql):
        constraints[key.split()[0]] = (name, "CONSTRAINT " + key)
    indexes = {name: ddl for ddl, name in re.findall(r"(CREATE (?:UNIQUE )?INDEX (\w+) .*?);", sql)}
    enums = {name: ddl for ddl, name in re.findall(r"(CREATE TYPE (\w+) AS ENUM .*?);", sql)}
    return columns, constraints, indexes, enums


def revised_keys(initial, sql):
    keys = initial.copy()
    for name in re.findall(r"DROP CONSTRAINT (\w+)", sql):
        del keys[name]
    keys.update(definitions(sql)[1])
    temporary = "fk_complaints_policy_replacement"
    final = "fk_complaints_sla_policy_id"
    table, definition = keys.pop(temporary)
    keys[final] = (table, definition.replace(temporary, final))
    return keys


class MigrationSQLTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = render(command.upgrade, f"base:{PARENT}")
        cls.up = render(command.upgrade, f"{PARENT}:{CURRENT}")
        cls.full = render(command.upgrade, f"base:{CURRENT}")
        cls.down = render(command.downgrade, f"{CURRENT}:{PARENT}")

    def ordered(self, sql, *fragments):
        offset = 0
        for fragment in fragments:
            pos = sql.find(fragment, offset)
            self.assertGreaterEqual(pos, 0, fragment)
            offset = pos + len(fragment)

    def test_linear_chain_and_single_transactions(self):
        directory = ScriptDirectory.from_config(Config("alembic.ini"))
        self.assertEqual(directory.get_bases(), [PARENT])
        self.assertEqual(directory.get_revision(CURRENT).down_revision, PARENT)
        self.assertEqual(directory.get_heads(), [CURRENT])
        self.assertIn(self.up.removeprefix("BEGIN; "), self.full)
        for sql in (self.up, self.full, self.down):
            self.assertTrue(sql.startswith("BEGIN; ") and sql.endswith(" COMMIT;"))
            self.assertEqual(sql.count("BEGIN;"), 1)
            self.assertEqual(sql.count("COMMIT;"), 1)
            self.assertNotIn("ADD VALUE", sql)
            self.assertNotIn("CASCADE", sql)
            self.assertNotIn("%(", sql)
        for sql, start, end in ((self.up, PARENT, CURRENT), (self.down, CURRENT, PARENT)):
            self.ordered(sql, "current_user <> 'hotelscope_migrator'", "ACCESS EXCLUSIVE MODE",
                         f"ARRAY['{start}']", "Unexpected constraints or dependent objects",
                         f"UPDATE alembic_version SET version_num='{end}'")

    def test_columns_and_backfills(self):
        columns = definitions(self.base)[0] | definitions(self.up)[0]
        for name, added in re.findall(r"ALTER TABLE (\w+) ADD COLUMN (.*?);", self.up):
            columns[name].extend(added.split(", ADD COLUMN "))
        self.ordered(self.up, "evidence_version SMALLINT DEFAULT 1 NOT NULL",
                     "ALTER COLUMN evidence_version SET DEFAULT 2",
                     "UPDATE complaints SET manual_request_version = 1 WHERE created_by IS NOT NULL;",
                     "Incorrect v1.3 historical backfill", "Historical values changed in complaints")
        history = columns["complaint_history"]
        history[history.index("evidence_version SMALLINT DEFAULT 1 NOT NULL")] = (
            "evidence_version SMALLINT DEFAULT 2 NOT NULL"
        )
        self.assertEqual(set(columns), set(Base.metadata.tables))
        for name, table in Base.metadata.tables.items():
            with self.subTest(table=name):
                self.assertEqual(columns[name], [str(CreateColumn(c).compile(dialect=PG)) for c in table.c])
        self.assertEqual(self.up.count("UPDATE complaints SET"), 1)
        self.assertNotRegex(self.up, r"\b(DELETE FROM|TRUNCATE TABLE|INSERT INTO)\b")

    def test_all_constraint_index_and_enum_definitions(self):
        _, old_keys, old_indexes, old_types = definitions(self.base)
        _, _, indexes, types = definitions(self.up)
        actual = revised_keys(old_keys, self.up)
        expected = {}
        compiler = PG.ddl_compiler(PG, None)
        for table in Base.metadata.tables.values():
            for key in table.constraints:
                expected[key.name] = (table.name, " ".join(compiler.process(key).split()))
        self.assertEqual(len(actual), 226)
        self.assertEqual(set(actual), set(expected))
        for key, definition in expected.items():
            self.assertEqual(actual[key], definition, key)
        self.assertEqual(old_indexes | indexes, {
            i.name: str(CreateIndex(i).compile(dialect=PG))
            for table in Base.metadata.tables.values() for i in table.indexes
        })
        self.assertEqual(old_types | types, {
            c.type.name: str(CreateEnumType(c.type).compile(dialect=PG))
            for table in Base.metadata.tables.values() for c in table.c if isinstance(c.type, ENUM)
        })

    def test_type_and_reference_dependencies(self):
        for sql in (self.up, self.down):
            self.ordered(sql, "DROP INDEX ix_complaints_hotel_status",
                         "DROP CONSTRAINT ck_complaints_resolution", "ALTER COLUMN status DROP DEFAULT",
                         "DROP CONSTRAINT ck_complaint_history_transition",
                         "ALTER TYPE complaint_status RENAME TO complaint_status_prior",
                         "CREATE TYPE complaint_status AS ENUM",
                         "ALTER TYPE complaint_event_type RENAME TO complaint_event_type_prior",
                         "CREATE TYPE complaint_event_type AS ENUM",
                         "USING status::text::complaint_status",
                         "USING previous_status::text::complaint_status",
                         "USING new_status::text::complaint_status",
                         "USING event_type::text::complaint_event_type",
                         "ALTER COLUMN status SET DEFAULT 'OPEN'",
                         "CREATE INDEX ix_complaints_hotel_status",
                         "ADD CONSTRAINT ck_complaint_history_transition",
                         "DROP TYPE complaint_status_prior RESTRICT",
                         "DROP TYPE complaint_event_type_prior RESTRICT")
            self.ordered(sql, "ADD CONSTRAINT uq_sla_policies_", "ADD CONSTRAINT fk_complaints_policy_replacement",
                         "DROP CONSTRAINT fk_complaints_sla_policy_id",
                         "RENAME CONSTRAINT fk_complaints_policy_replacement TO fk_complaints_sla_policy_id",
                         "DROP CONSTRAINT uq_sla_policies_", "DROP INDEX uq_policy_active",
                         "CREATE UNIQUE INDEX uq_policy_active")
        self.ordered(self.up, "CREATE TYPE complaint_type", "ADD COLUMN policy_scope SMALLINT",
                     "ADD CONSTRAINT uq_sla_policies_", "ADD CONSTRAINT uq_analysis_issues_hotel_id_complaint_id_id",
                     "ADD CONSTRAINT uq_complaint_history_hotel_id_complaint_id_id",
                     "ADD CONSTRAINT fk_complaint_history_classification_issue_id",
                     "CREATE TABLE complaint_mentions", "CREATE TABLE notifications")

    def test_privilege_delta(self):
        allowed = set(models.ComplaintHistory.__table__.c.keys()) - {"evidence_version"}
        grants = re.findall(r"GRANT (?!OPTION)(.*?) TO hotelscope_app;", self.up)
        self.assertEqual(len(grants), 6)
        self.assertEqual(set(grants) - {grants[3]}, {
            "UPDATE (working_language) ON hotels", "UPDATE (complaint_type) ON complaints",
            "UPDATE (edited_at) ON complaint_comments",
            "SELECT, INSERT, UPDATE (removed_at) ON complaint_mentions",
            "SELECT, INSERT, UPDATE (read_at) ON notifications",
        })
        columns = re.fullmatch(r"INSERT \((.*?)\) ON complaint_history", grants[3]).group(1)
        self.assertEqual(set(columns.split(", ")), allowed)
        self.ordered(self.up, "REVOKE ALL ON TABLE complaint_mentions, notifications FROM PUBLIC, hotelscope_app",
                     "REVOKE INSERT ON complaint_history FROM hotelscope_app", f"GRANT {grants[3]}")
        self.ordered(self.down, f"REVOKE {grants[3]} FROM hotelscope_app",
                     "GRANT INSERT ON complaint_history TO hotelscope_app")
        for sql in (self.up, self.down):
            for name in definitions(sql)[3]:
                self.assertIn(f"REVOKE ALL ON TYPE {name} FROM PUBLIC, hotelscope_app", sql)

    def test_downgrade_guard_and_baseline_restoration(self):
        first_change = self.down.index("REVOKE INSERT")
        guard = self.down[:first_change]
        self.assertNotRegex(guard, r"\b(DROP|ALTER|DELETE FROM|UPDATE \w+ SET|TRUNCATE TABLE)\b")
        for table in set(Base.metadata.tables) - {"roles", "review_sources"}:
            self.assertIn(f"IF EXISTS (SELECT FROM {table})", guard)
        seeds = re.findall(r"'[0-9a-f-]{36}'", self.base)
        self.assertEqual(len(seeds), 11)
        for seed in seeds:
            self.assertIn(seed, guard)
        self.assertIn("Refusing downgrade with modified lookup seeds", guard)
        self.ordered(self.down, "DROP TABLE notifications", "DROP TABLE complaint_mentions",
                     "DROP CONSTRAINT fk_complaint_history_classification_issue_id",
                     "DROP CONSTRAINT uq_analysis_issues_hotel_id_complaint_id_id",
                     "DROP CONSTRAINT fk_complaints_sla_policy_id", "DROP COLUMN policy_scope",
                     "DROP COLUMN complaint_type", "DROP TYPE complaint_type RESTRICT")
        old_cols, old_keys, old_indexes, old_types = definitions(self.base)
        _, _, indexes, types = definitions(self.down)
        keys = revised_keys(revised_keys(old_keys, self.up), self.down)
        self.assertEqual({k: v for k, v in keys.items() if v[0] in old_cols}, old_keys)
        self.assertEqual(indexes, {k: old_indexes[k] for k in indexes})
        self.assertEqual(types, {k: old_types[k] for k in types})
        added_indexes = set(definitions(self.up)[2]) - set(old_indexes)
        self.assertEqual(added_indexes, {
            "uq_history_decision", "uq_mention_active", "uq_notice_event", "uq_notice_mention",
            "uq_notice_threshold", "ix_notice_inbox",
        })
        self.assertIn("DROP INDEX uq_history_decision;", self.down)
        self.assertEqual(set(re.findall(r"DROP TYPE (\w+) RESTRICT;", self.down)), {
            "stay_status", "complaint_type", "cancellation_code",
            "complaint_status_prior", "complaint_event_type_prior",
        })
        self.assertEqual(set(re.findall(r"ALTER TABLE (\w+) DROP COLUMN (\w+)", self.down)), {
            (name, column.name)
            for name, original in old_cols.items()
            for column in list(Base.metadata.tables[name].c)[len(original):]
        })
