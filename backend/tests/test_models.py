"""Offline ORM checks. Only compile PostgreSQL statements, never execute DDL."""

import subprocess
import sys
import unittest
from collections import Counter
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

from sqlalchemy import JSON, UniqueConstraint, inspect, update
from sqlalchemy.dialects.postgresql import ENUM, JSONB, TIMESTAMP, UUID, CreateEnumType, dialect
from sqlalchemy.orm import make_transient_to_detached
from sqlalchemy.schema import CreateIndex, CreateTable

from app import models
from app.database import Base
from app.models.common import insert_timestamps


PG = dialect()
TABLES = Base.metadata.tables


class ModelTests(unittest.TestCase):
    def test_mapper_configuration_without_warnings(self):
        # Other tests may already have triggered automatic mapper configuration.
        script = """
import warnings
from sqlalchemy.orm import configure_mappers

warnings.simplefilter("error")
from app import models
configure_mappers()
"""
        result = subprocess.run(
            [sys.executable, "-B", "-c", script], capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_schema_inventory(self):
        expected = {
            "hotels": 12, "users": 12, "roles": 5, "hotel_memberships": 10,
            "auth_sessions": 9, "auth_tokens": 8, "auth_events": 11,
            "departments": 10, "review_sources": 6, "reviews": 17,
            "complaint_categories": 9, "complaints": 30, "complaint_history": 24,
            "complaint_assignment_history": 6, "complaint_comments": 10,
            "analysis_runs": 17, "analysis_steps": 17, "analysis_issues": 17,
            "ai_feedback": 12, "sla_policies": 10, "complaint_mentions": 7, "notifications": 11,
        }
        self.assertEqual({name: len(t.c) for name, t in TABLES.items()}, expected)
        self.assertEqual({m.local_table for m in Base.registry.mappers}, set(TABLES.values()))
        self.assertEqual(sum(len(t.c) for t in TABLES.values()), 270)
        self.assertEqual(sum(c.nullable for t in TABLES.values() for c in t.c), 111)
        self.assertEqual(sum(c.computed is not None for t in TABLES.values() for c in t.c), 2)
        self.assertEqual({getattr(models, name) for name in models.__all__},
                         {m.class_ for m in Base.registry.mappers})
        for table in TABLES.values():
            self.assertEqual(table.primary_key.columns.keys(), ["id"])
            self.assertIsInstance(table.c.id.type, UUID)
            if table.name == "complaint_assignment_history":
                self.assertIsNone(table.c.id.default)
            else:
                self.assertEqual(table.c.id.default.arg(None).version, 4)

    def test_postgresql_ddl_and_shared_types(self):
        types = {}
        names = set()
        constraints = Counter()
        indexes = Counter()
        for table in TABLES.values():
            ddl = str(CreateTable(table).compile(dialect=PG))
            for constraint in table.constraints:
                name = constraint.name
                self.assertTrue(name)
                self.assertLessEqual(len(name), 63)
                self.assertNotIn(name, names)
                names.add(name)
                self.assertIn(f"CONSTRAINT {name} ", ddl)
                constraints[type(constraint).__name__] += 1
            for index in table.indexes:
                self.assertNotIn(index.name, names)
                self.assertLessEqual(len(index.name), 63)
                names.add(index.name)
                sql = str(CreateIndex(index).compile(dialect=PG))
                self.assertIn(f"INDEX {index.name} ON {table.name}", sql)
                indexes[bool(index.unique)] += 1
            for c in table.c:
                if isinstance(c.type, ENUM):
                    self.assertIs(types.setdefault(c.type.name, c.type), c.type)
                if isinstance(c.type, TIMESTAMP):
                    self.assertTrue(c.type.timezone)
        self.assertEqual(constraints, {
            "PrimaryKeyConstraint": 22, "ForeignKeyConstraint": 76,
            "UniqueConstraint": 29, "CheckConstraint": 123,
        })
        self.assertEqual(indexes, {True: 12, False: 17})
        self.assertEqual(len(types), 13)
        for name, enum in types.items():
            self.assertIs(enum.metadata, Base.metadata)
            self.assertEqual(enum.enums, [member.value for member in enum.enum_class])
            ddl = str(CreateEnumType(enum).compile(dialect=PG))
            self.assertIn(f"CREATE TYPE {name} AS ENUM", ddl)

    def test_reference_targets_and_order(self):
        seen = set()
        for table in Base.metadata.sorted_tables:
            seen.add(table)  # Allow user and submission self-references.
            for fk in table.foreign_key_constraints:
                parent = fk.referred_table
                self.assertIn(parent, seen)
                self.assertEqual((fk.ondelete, fk.onupdate), ("RESTRICT", "NO ACTION"))
                self.assertIn(fk.match, (None, "SIMPLE"))
                targets = [parent.primary_key.columns.keys()]
                targets.extend(
                    c.columns.keys() for c in parent.constraints if isinstance(c, UniqueConstraint)
                )
                self.assertIn([e.column.name for e in fk.elements], targets)
                if "hotel_id" in parent.c:
                    self.assertEqual(fk.column_keys[0], "hotel_id")
                if "review_id" in table.c and "review_id" in parent.c:
                    self.assertIn("review_id", fk.column_keys)

    def test_scoped_relationships_and_shared_key(self):
        for mapper in Base.registry.mappers:
            table = mapper.local_table
            joins = {
                frozenset((e.parent, e.column) for e in fk.elements)
                for fk in table.foreign_key_constraints
            }
            mapped = set()
            for rel in mapper.relationships:
                self.assertFalse(rel.cascade.delete or rel.cascade.delete_orphan)
                if not rel.uselist and rel.key != "assignment":
                    mapped.add(frozenset(rel.local_remote_pairs))
                else:
                    reverse = [
                        {(e.column, e.parent) for e in fk.elements}
                        for fk in rel.mapper.local_table.foreign_key_constraints
                    ]
                    self.assertIn(set(rel.local_remote_pairs), reverse, str(rel))
                if not rel.viewonly:
                    self.assertIn(rel.key, {"event", "assignment"})
                    self.assertFalse(rel.uselist)
                    pair = (TABLES["complaint_history"].c.id,
                            TABLES["complaint_assignment_history"].c.id)
                    self.assertEqual(rel.synchronize_pairs, [pair])
            self.assertEqual(mapped, joins, table.name)

        event = models.ComplaintHistory(hotel_id=uuid4())
        detail = models.ComplaintAssignmentHistory(hotel_id=event.hotel_id, event=event)
        self.assertIs(event.assignment, detail)
        self.assertIs(detail.event, event)

    def test_orm_rejects_rewriting_scope_or_creation_identity(self):
        mapper = inspect(models.Complaint)
        for key in ("hotel_id", "review_id", "created_by", "manual_request_key",
                    "manual_request_hash", "manual_request_version", "location", "policy_scope",
                    "is_intake", "created_at"):
            with self.subTest(column=key):
                ticket = models.Complaint(id=uuid4(), hotel_id=uuid4(), review_id=uuid4())
                make_transient_to_detached(ticket)
                setattr(ticket, key, None)
                with self.assertRaisesRegex(ValueError, f"complaints.{key} is immutable"):
                    mapper.dispatch.before_update(mapper, Mock(), inspect(ticket))

    def test_json_nulls(self):
        columns = [c for t in TABLES.values() for c in t.c if isinstance(c.type, JSONB)]
        self.assertEqual(len(columns), 3)
        for c in columns:
            bind = c.type.bind_processor(PG)
            self.assertIsNone(bind(None))
            self.assertEqual(bind(JSON.NULL), "null")

    def test_paired_instants_and_update_expressions(self):
        instant = datetime(2026, 1, 1, tzinfo=UTC)
        paired = [t for t in TABLES.values() if "updated_at" in t.c]
        self.assertEqual(len(paired), 10)
        for table in paired:
            self.assertIsNone(table.c.created_at.server_default)
            self.assertIsNone(table.c.updated_at.server_default)
            sql = str(update(table).values({}).compile(dialect=PG))
            self.assertIn("updated_at=greatest(created_at, updated_at, clock_timestamp())", sql)

        mapper = inspect(models.Complaint)
        connection = Mock()
        connection.scalar.return_value = instant
        ticket = models.Complaint()
        mapper.dispatch.before_insert(mapper, connection, inspect(ticket))
        connection.scalar.assert_called_once()
        self.assertEqual((ticket.created_at, ticket.updated_at), (instant, instant))

        supplied = models.Complaint(**insert_timestamps(instant))
        mapper.dispatch.before_insert(mapper, connection, inspect(supplied))
        connection.scalar.assert_called_once()
        supplied.updated_at += timedelta(seconds=1)
        with self.assertRaises(ValueError):
            mapper.dispatch.before_insert(mapper, connection, inspect(supplied))
        with self.assertRaises(ValueError):
            insert_timestamps(instant.replace(tzinfo=None))
