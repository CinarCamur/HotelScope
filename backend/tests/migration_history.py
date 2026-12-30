"""Opt-in populated migration regression. Requires its own empty integrity project."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext

from app.database import database_url
from tests.check_v13 import check_parent
from tests.isolated import check_server, verified_engine
from tests.migration_safeguards import OWNER, PARENT, TARGET, DisposableMigrationCase, snapshot
from tests.schema_contract import assert_privileges


def populate(conn, tables):
    """Use reflected v1.2 columns only, independent of the current ORM."""
    start = datetime(2025, 2, 10, 9, 0, 0, 123456, tzinfo=UTC)
    minute = timedelta(minutes=1)

    def add(table_name, **values):
        table = tables[table_name]
        values.setdefault("id", uuid4())
        if "created_at" in table.c:
            values.setdefault("created_at", start)
        if "updated_at" in table.c:
            values.setdefault("updated_at", values["created_at"])
        conn.execute(table.insert().values(**values))
        return values["id"]

    hotel = add("hotels", name="Example Inn", country_code="TR", city="Test", timezone="UTC")
    dept = add("departments", hotel_id=hotel, code="MAINTENANCE", name="Maintenance")
    category = add("complaint_categories", hotel_id=hotel, department_id=dept,
                   code="LIGHTING", name="Lighting")
    roles = dict(conn.exec_driver_sql("SELECT code, id FROM roles").all())
    source = conn.exec_driver_sql("SELECT id FROM review_sources WHERE code = 'IN_PERSON'").scalar_one()

    def member(role, department=None):
        user = add("users", first_name="Synthetic", last_name="Operator",
                   email=f"{role}@example.invalid", password_hash="synthetic-non-login")
        return add("hotel_memberships", hotel_id=hotel, user_id=user, department_id=department,
                   role_id=roles[role], joined_at=start)

    manager = member("HOTEL_MANAGER")
    staff = member("STAFF", dept)
    old_policy = add("sla_policies", hotel_id=hotel, severity="HIGH", is_active=False,
                     response_time_minutes=5, resolution_time_minutes=60)
    add("sla_policies", hotel_id=hotel, severity="HIGH",
        response_time_minutes=10, resolution_time_minutes=90)

    def review(at, status):
        return add("reviews", hotel_id=hotel, source_id=source, created_by=manager,
                   original_text="  Işık çalışmıyor.\n", language_code="tr", rating=3.25,
                   rating_scale=5, idempotency_key=uuid4(), external_review_id=str(uuid4()),
                   analysis_status=status, created_at=at, reviewed_at=at - minute)

    paths = [
        ("IN_PROGRESS",), ("IN_PROGRESS", "RESOLVED"),
        ("IN_PROGRESS", "RESOLVED", "REOPENED"), ("CANCELLED",),
    ]
    for i, path in enumerate(paths):
        at = start + (i + 1) * timedelta(days=1)
        review_id = review(at, "COMPLETED")
        scope = dict(hotel_id=hotel, review_id=review_id)
        run = add("analysis_runs", **scope, attempt_number=1, trigger_type="AUTOMATIC",
                  started_at=at, expires_at=at + minute, completed_at=at, status="COMPLETED",
                  created_at=at)
        step = add("analysis_steps", **scope, analysis_run_id=run, step_number=1,
                   layer="DECISIONS_API", model_name="synthetic", prompt_version="v1",
                   structured_result={"issue_keys": ["lamp"]}, status="COMPLETED",
                   created_at=at, completed_at=at)

        def routed(ticket, actor):
            event = dict(hotel_id=hotel, complaint_id=ticket, changed_by=actor, created_at=at)
            add("complaint_history", **event, event_number=1, event_type="STATUS", new_status="OPEN")
            route = add("complaint_history", **event, event_number=2,
                        event_type="ASSIGNMENT", reason="Initial route")
            add("complaint_assignment_history", id=route, hotel_id=hotel, new_department_id=dept)

        automatic = add("complaints", **scope, title="Lamp", description="Light failed",
                        department_id=dept, severity="LOW", created_at=at)
        routed(automatic, None)
        issue = add("analysis_issues", **scope, analysis_step_id=step, issue_key="lamp",
                    title="Lamp", description="Light failed", predicted_department_id=dept,
                    predicted_severity="LOW", disposition="CREATED", complaint_id=automatic,
                    created_at=at, decided_at=at)
        add("ai_feedback", **scope, analysis_step_id=step, analysis_issue_id=issue,
            complaint_id=automatic, reviewed_by=manager, feedback_type="CORRECT", created_at=at)

        intake = i == 0
        parent = review(at, "PENDING") if intake else review_id
        payload = [1, str(hotel), str(parent), str(manager), intake, "Outlet", "Faulty plug",
                   str(dept), str(category), "HIGH", None]
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(encoded).digest()
        closed = path[-1] == "RESOLVED"
        hidden = path[-1] == "CANCELLED"
        ticket = add("complaints", hotel_id=hotel, review_id=parent, created_by=manager,
                     title="Socket" if intake else "Outlet", description="Faulty plug",
                     is_intake=intake, manual_request_key=uuid4(), manual_request_hash=digest,
                     department_id=dept, category_id=category, severity="HIGH", status=path[-1],
                     sla_policy_id=old_policy, response_due_at=at + 5 * minute, due_at=at + 60 * minute,
                     first_response_at=None if hidden else at + minute,
                     resolved_at=at + 2 * minute if closed else None,
                     deleted_at=at + 4 * minute if hidden else None, deleted_by=manager if hidden else None,
                     created_at=at, updated_at=at + 4 * minute)
        routed(ticket, manager)
        history = dict(hotel_id=hotel, complaint_id=ticket, changed_by=manager)
        previous = "OPEN"
        for number, status in enumerate(path, 3):
            add("complaint_history", **history, event_number=number, event_type="STATUS",
                previous_status=previous, new_status=status, created_at=at + (number - 2) * minute,
                reason="Invalid" if status == "CANCELLED" else None)
            previous = status
        if intake:
            add("complaint_history", **history, event_number=4, event_type="CORRECTION",
                previous_values={"title": "Outlet"}, new_values={"title": "Socket"},
                reason="Clarification", created_at=at + 4 * minute)
        if hidden:
            add("complaint_history", **history, event_number=4, event_type="DELETED",
                reason="Hidden", created_at=at + 4 * minute)
        add("complaint_comments", hotel_id=hotel, complaint_id=ticket, author_id=staff,
            content="Inspection", created_at=at)


class PopulatedMigration(DisposableMigrationCase):
    def state(self, version):
        with self.engine.connect() as conn:
            check_server(conn, OWNER)
            self.assertEqual(MigrationContext.configure(conn).get_current_revision(), version)
            return snapshot(conn)

    def test_populated_failure_retry_and_downgrade_refusal(self):
        self.install(PARENT)
        with self.engine.begin() as conn:
            check_server(conn, OWNER)
            metadata = sa.MetaData()
            metadata.reflect(conn)
            tables = {k: t for k, t in metadata.tables.items() if k != "alembic_version"}
            self.assertEqual(len(tables), 17)
            populate(conn, tables)

            def original_fields(connection):
                return {name: connection.execute(sa.select(t).order_by(t.c.id)).all()
                        for name, t in tables.items()}

            original = original_fields(conn)
            self.assertTrue(all(original.values()))
            self.assertEqual(sum(map(len, original.values())), 86)

        before = self.state(PARENT)

        def fail_after_conversion(conn, cursor, statement, parameters, context, many):
            if "USING new_status::text::complaint_status" in statement:
                conn.exec_driver_sql("SELECT 1 / 0")

        # Exercise env.py's actual transaction. Inject a server error only in
        # this test, after both tables have successfully converted their enums.
        config = Config("alembic.ini")
        sa.event.listen(self.engine, "after_cursor_execute", fail_after_conversion)
        try:
            with patch("sqlalchemy.create_engine", return_value=self.engine), \
                    self.assertRaises(sa.exc.DBAPIError) as error:
                command.upgrade(config, TARGET)
            self.assertEqual(error.exception.orig.sqlstate, "22012")
        finally:
            sa.event.remove(self.engine, "after_cursor_execute", fail_after_conversion)
        self.assertEqual(self.state(PARENT), before)

        self.install(TARGET)
        migrated = self.state(TARGET)
        app = verified_engine(database_url, "hotelscope_app")
        self.addCleanup(app.dispose)
        with app.connect() as conn:
            assert_privileges(self, conn, revision=TARGET)
        with self.engine.connect() as conn:
            check_server(conn, OWNER)
            check_parent(self, conn)
            self.assertEqual(original_fields(conn), original)
            for table, condition in {
                "hotels": "working_language IS NULL",
                "reviews": "stay_status = 'UNKNOWN'",
                "sla_policies": "complaint_type IS NULL AND policy_scope = 0",
                "complaints": """complaint_type IS NULL AND location IS NULL AND policy_scope = 0
                    AND manual_request_version IS NOT DISTINCT FROM
                        CASE WHEN created_by IS NOT NULL THEN 1 END""",
                "analysis_issues": "predicted_type IS NULL AND predicted_category_id IS NULL",
                "complaint_comments": "edited_at IS NULL",
                "complaint_history": """evidence_version = 1 AND num_nonnulls(submitted_solution,
                    submission_event_id, decision, cancellation_code, duplicate_of_id, interim_measure,
                    action_plan, final_due_at, requested_department_id, classification_issue_id) = 0""",
            }.items():
                invalid = conn.exec_driver_sql(
                    f"SELECT count(*) FROM {table} WHERE ({condition}) IS NOT TRUE"
                ).scalar_one()
                self.assertEqual(invalid, 0, table)
        for table in ("complaint_mentions", "notifications"):
            self.assertEqual(migrated[table], [])

        with patch("sqlalchemy.create_engine", return_value=self.engine):
            with self.assertRaises(sa.exc.DBAPIError) as error:
                command.downgrade(config, PARENT)
        self.assertEqual(error.exception.orig.sqlstate, "P0001")
        self.assertIn("Refusing populated downgrade", error.exception.orig.diag.message_primary)
        self.assertEqual(self.state(TARGET), migrated)
