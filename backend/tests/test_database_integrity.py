"""PostgreSQL 17 integration tests. See docs/INTEGRITY_TESTS.md for the isolated runner."""

import os
import unittest
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError, InvalidRequestError
from sqlalchemy.orm import Session

from app import models as m
from app.database import Base, database_url
from app.models.common import insert_timestamps
from tests.isolated import RUN_ID, hotel, user, verified_engine
from tests.schema_contract import UPDATE_COLUMNS, USER_READ, assert_catalog, assert_privileges


FK, UNIQUE, CHECK, NOT_NULL, DENIED = "23503", "23505", "23514", "23502", "42501"
MINUTE = timedelta(minutes=1)


@unittest.skipUnless(RUN_ID, "Requires compose.integrity.yaml")
class DatabaseIntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = verified_engine(database_url, "hotelscope_app")
        cls.addClassCleanup(cls.app.dispose)
        cls.owner = verified_engine(database_url.set(
            username="hotelscope_migrator", password=os.environ["MIGRATION_PASSWORD"]
        ), "hotelscope_migrator")
        cls.addClassCleanup(cls.owner.dispose)

        # Only global fixtures need committed rows from another login.
        with Session(cls.owner, expire_on_commit=False) as session:
            cls.account = user(f"staff-{uuid4()}@example.invalid")
            cls.local, cls.foreign = hotel(), hotel()
            session.add_all([cls.account, cls.local, cls.foreign])
            session.commit()
        cls.addClassCleanup(cls.remove_globals)

    @classmethod
    def remove_globals(cls):
        with cls.owner.begin() as conn:
            conn.execute(sa.delete(m.Hotel).where(m.Hotel.id.in_([cls.local.id, cls.foreign.id])))
            conn.execute(sa.delete(m.User).where(m.User.id == cls.account.id))

    def setUp(self):
        # Session.close rolls back each test, including successful savepoints.
        self.db = self.enterContext(Session(self.app))
        self.now = self.db.scalar(sa.select(sa.func.clock_timestamp()))
        self.role = self.db.scalar(sa.select(m.Role.id).where(m.Role.code == "STAFF"))
        self.source = self.db.scalar(
            sa.select(m.ReviewSource.id).where(m.ReviewSource.code == "IN_PERSON")
        )
        self.dept = self.department(self.local, "SERVICE")
        self.other = self.department(self.foreign, "SERVICE")
        self.actor = self.membership(self.dept)
        self.outsider = self.membership(self.other)

    def add(self, model, **fields):
        row = model(**fields)
        self.db.add(row)
        self.db.flush()
        return row

    @contextmanager
    def rejected(self, state, constraint=None, *, column=None, session=None):
        # A PostgreSQL error aborts its transaction. Isolate every negative case.
        db = session or self.db
        with self.assertRaises(DBAPIError) as exc, db.begin_nested():
            yield
            db.flush()
        error = exc.exception.orig
        self.assertEqual(error.sqlstate, state, str(error))
        if constraint:
            self.assertEqual(error.diag.constraint_name, constraint)
        if column:
            self.assertEqual(error.diag.column_name, column)

    def department(self, parent, code):
        return self.add(m.Department, hotel_id=parent.id, code=code, name="Synthetic team")

    def membership(self, dept):
        return self.add(m.HotelMembership, hotel_id=dept.hotel_id, user_id=self.account.id,
                        department_id=dept.id, role_id=self.role, joined_at=self.now)

    def policy(self, parent, **changes):
        fields = dict(hotel_id=parent.id, severity="HIGH", response_time_minutes=5,
                      resolution_time_minutes=30)
        return self.add(m.SLAPolicy, **(fields | changes))

    def review(self, **changes):
        fields = dict(hotel_id=self.local.id, source_id=self.source, created_by=self.actor.id,
                      idempotency_key=uuid4(), original_text="A leak and a broken lamp.")
        return self.add(m.Review, **(fields | changes))

    def ticket(self, review, **changes):
        fields = dict(hotel_id=review.hotel_id, review_id=review.id, title="Lamp",
                      description="The lamp is broken.", **insert_timestamps(self.now))
        return self.add(m.Complaint, **(fields | changes))

    def event(self, ticket, number, **changes):
        fields = dict(hotel_id=ticket.hotel_id, complaint_id=ticket.id, event_number=number,
                      changed_by=self.actor.id, event_type="STATUS", created_at=self.now)
        return self.add(m.ComplaintHistory, **(fields | changes))

    def run_for(self, review, **changes):
        fields = dict(hotel_id=review.hotel_id, review_id=review.id, attempt_number=1,
                      trigger_type="AUTOMATIC", started_at=self.now, expires_at=self.now + MINUTE)
        return self.add(m.AnalysisRun, **(fields | changes))

    def step(self, run, **changes):
        fields = dict(hotel_id=run.hotel_id, review_id=run.review_id, analysis_run_id=run.id,
                      step_number=1, layer="DECISIONS_API", model_name="synthetic",
                      prompt_version="test", created_at=self.now)
        return self.add(m.AnalysisStep, **(fields | changes))

    def completed_step(self, review):
        run = self.run_for(review, status="NEEDS_REVIEW", completed_at=self.now)
        return self.step(run, status="COMPLETED", structured_result={"issue_keys": ["a", "b"]},
                         completed_at=self.now)

    def issue(self, step, key, **changes):
        fields = dict(hotel_id=step.hotel_id, review_id=step.review_id, analysis_step_id=step.id,
                      issue_key=key, title="Lamp", description="Lamp failed", created_at=self.now)
        return self.add(m.AnalysisIssue, **(fields | changes))

    def feedback(self, step, **changes):
        fields = dict(hotel_id=step.hotel_id, review_id=step.review_id, analysis_step_id=step.id,
                      reviewed_by=self.actor.id, feedback_type="CORRECT")
        return self.add(m.AIFeedback, **(fields | changes))

    def test_installed_schema_inventory(self):
        # Complement Alembic check, which does not compare all CHECKs or enum labels.
        tables = Base.metadata.tables
        with self.owner.connect() as conn:
            inspector = sa.inspect(conn)
            self.assertEqual(set(inspector.get_table_names()), set(tables) | {"alembic_version"})
            enums = {c.type.name: c.type.enums for t in tables.values() for c in t.c
                     if isinstance(c.type, sa.Enum)}
            self.assertEqual({e["name"]: e["labels"] for e in inspector.get_enums()}, enums)
            for name, table in tables.items():
                with self.subTest(table=name):
                    columns = inspector.get_columns(name)
                    self.assertEqual([(c["name"], c["nullable"]) for c in columns],
                                     [(c.name, c.nullable) for c in table.c])
                    indexes = inspector.get_indexes(name)
                    self.assertEqual({i["name"] for i in indexes if not i.get("duplicates_constraint")},
                                     {i.name for i in table.indexes})
                    installed = conn.execute(sa.text("""
                        SELECT conname FROM pg_constraint
                        WHERE conrelid = to_regclass(:table) AND convalidated
                    """), {"table": name})
                    self.assertEqual(set(installed.scalars()), {k.name for k in table.constraints})

    def test_installed_schema_definitions(self):
        with self.owner.connect() as conn:
            assert_catalog(self, conn, Base.metadata)

    def test_effective_runtime_privileges(self):
        assert_privileges(self, self.db.connection(), revision="e2a19d3b745c")

    def test_runtime_user_loads_and_restricted_fields(self):
        account_id = self.account.id
        restricted = set(m.User.__table__.c.keys()) - USER_READ
        for path in ("select", "get", "membership"):
            # Share only the transaction so the uncommitted membership is visible.
            # Each load must start with a new identity map.
            with self.subTest(path=path), Session(self.db.connection()) as session:
                if path == "select":
                    account = session.scalars(sa.select(m.User).where(m.User.id == account_id)).one()
                elif path == "get":
                    account = session.get(m.User, account_id)
                else:
                    account = session.get(m.HotelMembership, self.actor.id).user
                self.assertEqual(
                    (account.id, account.first_name, account.last_name, account.is_active, account.deleted_at),
                    (account_id, "Test", "Operator", True, None),
                )
                self.assertTrue(restricted <= sa.inspect(account).unloaded)
                for key in sorted(restricted):
                    with self.subTest(column=key), self.assertRaisesRegex(InvalidRequestError, "raiseload"):
                        getattr(account, key)

        for key in sorted(restricted):
            with self.subTest(sql_column=key), self.rejected(DENIED):
                self.db.execute(sa.select(m.User.__table__.c[key]).limit(0))

    def test_review_required_fields_ratings_and_text(self):
        for field in ("idempotency_key", "created_by"):
            with self.subTest(field=field), self.rejected(NOT_NULL, column=field):
                self.review(**{field: None})
        for field in ("original_text", "external_review_id", "language_code"):
            with self.subTest(field=field), self.rejected(CHECK, f"ck_reviews_{field}_nonblank"):
                self.review(**{field: " \n\t"})
        for pair in [(None, 5), (4, None), (-1, 5), (6, 5), (0, 0), (2, 1000)]:
            with self.subTest(pair=pair), self.rejected(CHECK, "ck_reviews_rating_range"):
                self.review(rating=pair[0], rating_scale=pair[1])
        for score, scale in ((4, 5), (8, 10)):
            review = self.review(rating=score, rating_scale=scale, language_code="zh-Hant-TW")
            self.db.refresh(review)
            self.assertEqual((review.rating, review.rating_scale), (score, scale))

    def test_global_identity_and_country(self):
        with Session(self.owner) as db:
            with self.rejected(UNIQUE, "uq_users_email_ci", session=db):
                db.add(user(self.account.email.upper()))
            with self.rejected(CHECK, "ck_users_email_format", session=db):
                db.add(user(" padded@example.invalid "))
            with self.rejected(CHECK, "ck_hotels_country_code", session=db):
                bad = hotel()
                bad.country_code = "tr"
                db.add(bad)

    def test_membership_scope_and_replacement(self):
        with self.rejected(UNIQUE, "uq_membership_active"):
            self.membership(self.dept)
        with self.rejected(CHECK, "ck_hotel_memberships_active_state"):
            self.actor.is_active = False
        with self.rejected(CHECK, "ck_hotel_memberships_dates"):
            self.actor.is_active = False
            self.actor.deactivated_at = self.now - MINUTE
        self.actor.is_active = False
        self.actor.deactivated_at = self.now
        self.db.flush()
        with self.rejected(FK, "fk_hotel_memberships_department_id"):
            self.add(m.HotelMembership, hotel_id=self.local.id, user_id=self.account.id,
                     role_id=self.role, department_id=self.other.id, joined_at=self.now)
        replacement = self.membership(self.department(self.local, "NEW"))
        self.assertNotEqual(replacement.id, self.actor.id)
        self.assertEqual(self.actor.department, self.dept)

    def test_review_and_operational_actor_scope(self):
        with self.rejected(FK, "fk_reviews_created_by"):
            self.review(created_by=self.outsider.id)
        review = self.review()
        with self.rejected(FK, "fk_reviews_deleted_by"):
            review.deleted_by, review.deleted_at = self.outsider.id, self.now
        with self.rejected(FK, "fk_complaints_review_id"):
            self.ticket(review, hotel_id=self.foreign.id)
        with self.rejected(FK, "fk_complaints_department_id"):
            self.ticket(review, department_id=self.other.id)
        ticket = self.ticket(review)
        with self.rejected(FK, "fk_complaint_comments_author_id"):
            self.add(m.ComplaintComment, hotel_id=ticket.hotel_id, complaint_id=ticket.id,
                     author_id=self.outsider.id, content="Check wiring")
        with self.rejected(FK, "fk_complaint_history_changed_by"):
            self.event(ticket, 1, new_status="OPEN", changed_by=self.outsider.id)

    def test_manual_identity_and_hotel_scoped_reservations(self):
        review = self.review(external_review_id="external-1")
        manual = dict(created_by=self.actor.id, manual_request_key=uuid4(),
                      manual_request_hash=b"x" * 32, manual_request_version=2, is_intake=True)
        for changes in ({"created_by": None, "manual_request_version": None}, {"manual_request_key": None},
                        {"manual_request_hash": None}, {"manual_request_hash": b"x" * 31}):
            with self.subTest(changes=changes), self.rejected(CHECK, "ck_complaints_manual_request"):
                self.ticket(review, **(manual | changes))
        with self.rejected(CHECK, "ck_complaints_manual_request"):
            self.ticket(review, is_intake=True)
        for version in (None, 0, 3):
            with self.subTest(version=version), self.rejected(CHECK, "ck_complaints_request_version"):
                self.ticket(review, **(manual | {"manual_request_version": version}))
        with self.rejected(CHECK, "ck_complaints_request_version"):
            self.ticket(review, manual_request_version=2)
        first = self.ticket(review, **manual)
        second = self.ticket(review, **(manual | {"manual_request_key": uuid4()}))
        self.assertNotEqual(first.id, second.id)
        self.assertIsNone(self.ticket(review).manual_request_version)
        self.ticket(review)
        self.assertEqual(first.manual_request_version, 2)
        self.assertEqual(review.stay_status, "UNKNOWN")
        self.assertEqual(len(review.complaints), 4)

        first.deleted_at = review.deleted_at = self.now
        first.deleted_by = review.deleted_by = self.actor.id
        self.db.flush()
        with self.rejected(UNIQUE, "uq_reviews_hotel_id_idempotency_key"):
            self.review(idempotency_key=review.idempotency_key)
        with self.rejected(UNIQUE, "uq_reviews_hotel_id_source_id_external_review_id"):
            self.review(external_review_id=review.external_review_id)
        another = self.review()
        legacy = self.ticket(another, **(manual | {
            "manual_request_version": 1, "manual_request_key": uuid4(),
        }))
        self.db.refresh(legacy)
        self.assertEqual((legacy.manual_request_version, legacy.manual_request_hash), (1, b"x" * 32))
        with self.rejected(UNIQUE, "uq_complaints_hotel_id_manual_request_key"):
            self.ticket(another, **manual)
        remote = self.review(hotel_id=self.foreign.id, created_by=self.outsider.id,
                             idempotency_key=review.idempotency_key,
                             external_review_id=review.external_review_id)
        self.ticket(remote, **(manual | {"created_by": self.outsider.id}))

    def test_failed_second_history_rolls_back_batch_and_releases_keys(self):
        # Exercise transaction semantics only. The service will own replay decisions.
        review_key = uuid4()
        items = [(uuid4(), "Lamp"), (uuid4(), "Leak")]

        def insert_batch(second_status):
            review = self.review(idempotency_key=review_key)
            for index, (key, title) in enumerate(items):
                ticket = self.ticket(review, title=title, description=f"Broken fixture: {title}",
                                     created_by=self.actor.id, is_intake=True, manual_request_version=2,
                                     manual_request_key=key, manual_request_hash=bytes([index]) * 32)
                status = second_status if index else "OPEN"
                self.event(ticket, 1, new_status=status,
                           resolution_note="Invalid initial resolution" if status == "RESOLVED" else None)
            return review

        with self.rejected(CHECK, "ck_complaint_history_transition"):
            insert_batch("RESOLVED")
        for model in (m.Review, m.Complaint, m.ComplaintHistory):
            self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(model)), 0)

        saved = insert_batch("OPEN")
        self.db.expire_all()
        self.assertEqual(saved.source.code, "IN_PERSON")
        self.assertEqual({c.manual_request_key for c in saved.complaints}, {k for k, _ in items})
        for ticket in saved.complaints:
            self.assertTrue(ticket.is_intake)
            self.assertEqual([e.new_status for e in ticket.history], ["OPEN"])

    def test_assignment_and_category_scope(self):
        review = self.review()
        other_team = self.department(self.local, "SECOND")
        category = self.add(m.ComplaintCategory, hotel_id=self.local.id, department_id=self.dept.id,
                            name="Electrical", code="POWER")
        assignment = dict(assigned_to=self.actor.id, assigned_by=self.actor.id, assigned_at=self.now)
        for fields in (assignment, {"category_id": category.id}):
            with self.subTest(fields=fields), self.rejected(CHECK, "ck_complaints_department_required"):
                self.ticket(review, **fields)
        with self.rejected(CHECK, "ck_complaints_assignment"):
            self.ticket(review, department_id=self.dept.id, assigned_to=self.actor.id)
        with self.rejected(FK, "fk_complaints_category_id"):
            self.ticket(review, department_id=other_team.id, category_id=category.id)
        with self.rejected(FK, "fk_complaints_assigned_to"):
            self.ticket(review, department_id=other_team.id, **assignment)
        with self.rejected(FK, "fk_complaints_assigned_to"):
            self.ticket(review, department_id=self.dept.id,
                        **(assignment | {"assigned_to": self.outsider.id}))

        ticket = self.ticket(review, department_id=self.dept.id, category_id=category.id, **assignment)
        self.db.expire_all()
        self.assertIs(ticket.assignee, self.actor)
        self.assertIs(ticket.category, category)
        ticket.category = None
        ticket.assignee = self.outsider
        self.db.flush()
        self.db.refresh(ticket)
        self.assertEqual((ticket.hotel_id, ticket.department_id, ticket.category_id, ticket.assigned_to),
                         (self.local.id, self.dept.id, category.id, self.actor.id))
        ticket.category_id = ticket.assigned_to = ticket.assigned_by = ticket.assigned_at = None
        self.db.flush()
        self.db.refresh(ticket)
        self.assertEqual((ticket.department_id, ticket.category, ticket.assignee),
                         (self.dept.id, None, None))

    def test_sla_policy_scope_deadlines_and_retirement(self):
        review = self.review()
        with self.rejected(CHECK, "ck_sla_policies_limits"):
            self.policy(self.local, resolution_time_minutes=1)
        policy = self.policy(self.local)
        remote = self.policy(self.foreign)
        with self.rejected(UNIQUE, "uq_policy_active"):
            self.policy(self.local)
        terms = dict(severity="HIGH", sla_policy_id=policy.id, response_due_at=self.now + 5 * MINUTE,
                     due_at=self.now + 30 * MINUTE)
        for changes in ({"severity": None}, {"due_at": None}, {"sla_policy_id": None},
                        {"response_due_at": self.now}, {"due_at": self.now + MINUTE}):
            with self.subTest(changes=changes), self.rejected(CHECK, "ck_complaints_sla"):
                self.ticket(review, **(terms | changes))
        for changes in ({"severity": "LOW"}, {"sla_policy_id": remote.id}):
            with self.subTest(changes=changes), self.rejected(FK, "fk_complaints_sla_policy_id"):
                self.ticket(review, **(terms | changes))
        ticket = self.ticket(review, **terms)
        policy.is_active = False
        self.db.flush()
        self.policy(self.local)
        self.db.expire_all()
        self.assertIs(ticket.sla_policy, policy)
        self.assertEqual(ticket.response_due_at - ticket.created_at, 5 * MINUTE)

    def test_policy_scope_generated_for_legacy_and_typed_terms(self):
        review = self.review()
        policies = [self.policy(self.local, complaint_type=kind)
                    for kind in (None, "OPERATIONAL", "IMPROVEMENT")]
        for scope, policy in enumerate(policies):
            self.db.refresh(policy)
            self.assertEqual(policy.policy_scope, scope)
            terms = dict(severity="HIGH", complaint_type=policy.complaint_type,
                         response_due_at=self.now + 5 * MINUTE, due_at=self.now + 30 * MINUTE)
            ticket = self.ticket(review, sla_policy_id=policy.id, **terms)
            self.db.refresh(ticket)
            self.assertEqual(ticket.policy_scope, scope)
            self.assertIs(ticket.sla_policy, policy)
            for other in policies:
                if other is not policy:
                    with self.rejected(FK, "fk_complaints_sla_policy_id"):
                        self.ticket(review, sla_policy_id=other.id, **terms)
            with self.rejected(UNIQUE, "uq_policy_active"):
                self.policy(self.local, complaint_type=policy.complaint_type)
        for response, resolution in ((6, 1440), (5, 1439)):
            with self.rejected(CHECK, "ck_sla_policies_critical_improvement"):
                self.policy(self.local, severity="CRITICAL", complaint_type="IMPROVEMENT",
                            response_time_minutes=response, resolution_time_minutes=resolution)
        self.policy(self.local, severity="CRITICAL", complaint_type="IMPROVEMENT",
                    resolution_time_minutes=1440)

    def test_legacy_history_shapes_under_migrator(self):
        # The application cannot insert version 1. Roll back this separate graph.
        with Session(self.owner) as owner:
            account = user(f"legacy-{uuid4()}@example.invalid")
            owner.add(account)
            owner.flush()
            actor = m.HotelMembership(hotel_id=self.local.id, user_id=account.id,
                                      role_id=self.role, joined_at=self.now)
            owner.add(actor)
            owner.flush()
            review = m.Review(hotel_id=self.local.id, source_id=self.source, created_by=actor.id,
                              original_text="Legacy", idempotency_key=uuid4())
            owner.add(review)
            owner.flush()
            ticket = m.Complaint(hotel_id=self.local.id, review_id=review.id,
                                 title="Legacy", description="Legacy fixture")
            owner.add(ticket)
            owner.flush()
            fields = dict(hotel_id=self.local.id, complaint_id=ticket.id, changed_by=actor.id,
                          event_type="STATUS", evidence_version=1)
            for number, (previous, current) in enumerate((
                (None, "OPEN"), ("OPEN", "IN_PROGRESS"), ("IN_PROGRESS", "RESOLVED"),
                ("RESOLVED", "REOPENED"), ("REOPENED", "CANCELLED"),
            ), 1):
                owner.add(m.ComplaintHistory(**fields, event_number=number, previous_status=previous,
                                             new_status=current, reason="Old" if number == 5 else None))
            owner.flush()
            with self.rejected(CHECK, "ck_complaint_history_transition", session=owner):
                owner.add(m.ComplaintHistory(**fields, event_number=6, previous_status="CANCELLED",
                                             new_status="OPEN", reason="New edge"))
            with self.rejected(CHECK, "ck_complaint_history_version", session=owner):
                owner.add(m.ComplaintHistory(**(fields | {"event_type": "CLASSIFIED"}),
                                             event_number=6, reason="New event"))

    def test_submission_decisions_and_history_insert_privileges(self):
        review = self.review()
        ticket = self.ticket(review)
        for version in (1, 2):
            with self.rejected(DENIED):
                self.event(ticket, 1, new_status="OPEN", evidence_version=version)
        initial = self.event(ticket, 1, new_status="OPEN")
        self.db.refresh(initial)
        self.assertEqual(initial.evidence_version, 2)
        self.event(ticket, 2, previous_status="OPEN", new_status="IN_PROGRESS")
        with self.rejected(CHECK, "ck_complaint_history_resolution_note"):
            self.event(ticket, 3, previous_status="IN_PROGRESS", new_status="RESOLVED")
        submit = dict(previous_status="IN_PROGRESS", new_status="PENDING_APPROVAL")
        for solution in (None, "  "):
            with self.rejected(CHECK, "ck_complaint_history_submission"):
                self.event(ticket, 3, **submit, submitted_solution=solution)
        proposal = self.event(ticket, 3, **submit, submitted_solution="Repaired")
        other = self.ticket(review)
        decision = dict(previous_status="PENDING_APPROVAL", new_status="RESOLVED",
                        submission_event_id=proposal.id, resolution_note="Repaired", decision="APPROVE")
        with self.rejected(FK, "fk_complaint_history_submission_event_id"):
            self.event(other, 4, **decision)
        for changes in ({"decision": None}, {"decision": "REJECT"}, {"submission_event_id": None}):
            with self.rejected(CHECK, "ck_complaint_history_decision"):
                self.event(ticket, 4, **(decision | changes))
        approved = self.event(ticket, 4, **decision)
        self.assertIs(approved.submission_event, proposal)
        with self.rejected(UNIQUE, "uq_history_decision"):
            self.event(ticket, 5, **decision)

    def test_classification_scope_and_critical_evidence(self):
        review = self.review()
        ticket, other = self.ticket(review), self.ticket(review)
        step = self.completed_step(review)
        category = self.add(m.ComplaintCategory, hotel_id=self.local.id, department_id=self.dept.id,
                            name="Electrical", code="POWER")
        with self.rejected(CHECK, "ck_analysis_issues_category_department"):
            self.issue(step, "bad", predicted_category_id=category.id)
        sibling = self.department(self.local, "OTHER")
        with self.rejected(FK, "fk_analysis_issues_predicted_category_id"):
            self.issue(step, "bad", predicted_category_id=category.id, predicted_department_id=sibling.id)
        issue = self.issue(step, "a", predicted_department_id=self.dept.id,
                           predicted_category_id=category.id, predicted_type="IMPROVEMENT",
                           disposition="MATCHED", decided_by=self.actor.id, decided_at=self.now,
                           reason="Matched", complaint_id=ticket.id)
        classified = dict(event_type="CLASSIFIED", reason="Confirmed", classification_issue_id=issue.id)
        with self.rejected(FK, "fk_complaint_history_classification_issue_id"):
            self.event(other, 2, **classified)
        self.event(ticket, 2, **classified)
        action = dict(event_type="ACTION_PLAN", reason="Temporary repair", interim_measure="Isolated")
        with self.rejected(CHECK, "ck_complaint_history_action"):
            self.event(ticket, 3, **action)
        self.event(ticket, 3, **action, action_plan="Replace part")
        deadline = dict(event_type="FINAL_DEADLINE", reason="Parts delivery")
        with self.rejected(CHECK, "ck_complaint_history_deadline"):
            self.event(ticket, 4, **deadline, final_due_at=self.now)
        self.event(ticket, 4, **deadline, final_due_at=self.now + timedelta(days=2))

    def test_mention_scope_retirement_and_recipient(self):
        review = self.review()
        ticket, other = self.ticket(review), self.ticket(review)
        note = self.add(m.ComplaintComment, hotel_id=self.local.id, complaint_id=ticket.id,
                        author_id=self.actor.id, content="Internal")
        fields = dict(hotel_id=self.local.id, complaint_id=ticket.id, comment_id=note.id,
                      mentioned_membership_id=self.actor.id, created_at=self.now)
        with self.rejected(FK, "fk_complaint_mentions_comment_id"):
            self.add(m.ComplaintMention, **(fields | {"complaint_id": other.id}))
        with self.rejected(FK, "fk_complaint_mentions_mentioned_membership_id"):
            self.add(m.ComplaintMention, **(fields | {"mentioned_membership_id": self.outsider.id}))
        with self.rejected(CHECK, "ck_complaint_mentions_removal_time"):
            self.add(m.ComplaintMention, **fields, removed_at=self.now - MINUTE)
        mention = self.add(m.ComplaintMention, **fields)
        with self.rejected(UNIQUE, "uq_mention_active"):
            self.add(m.ComplaintMention, **fields)
        # Two same-hotel identities isolate the recipient component of the composite FK.
        self.actor.is_active = False
        self.actor.deactivated_at = self.now
        self.db.flush()
        replacement = self.membership(self.dept)
        notice = dict(hotel_id=self.local.id, complaint_id=ticket.id, kind="MENTION",
                      mention_id=mention.id, created_at=self.now)
        with self.rejected(FK, "fk_notifications_mention_id"):
            self.add(m.Notification, **notice, recipient_membership_id=replacement.id)
        notice["recipient_membership_id"] = self.actor.id
        self.add(m.Notification, **notice)
        with self.rejected(UNIQUE, "uq_notice_mention"):
            self.add(m.Notification, **notice)
        mention.removed_at = self.now
        self.db.flush()
        again = self.add(m.ComplaintMention, **fields)
        self.add(m.Notification, **(notice | {"mention_id": again.id}))

    def test_notification_sources_thresholds_and_read_time(self):
        review = self.review()
        ticket, other = self.ticket(review), self.ticket(review)
        event = self.event(ticket, 1, new_status="OPEN")
        fields = dict(hotel_id=self.local.id, complaint_id=ticket.id, created_at=self.now,
                      recipient_membership_id=self.actor.id, history_event_id=event.id, kind="CRITICAL")
        with self.rejected(FK, "fk_notifications_history_event_id"):
            self.add(m.Notification, **(fields | {"complaint_id": other.id}))
        with self.rejected(FK, "fk_notifications_recipient_membership_id"):
            self.add(m.Notification, **(fields | {"recipient_membership_id": self.outsider.id}))
        for changes in ({"kind": "INVALID"}, {"kind": "MENTION"}, {"history_event_id": None},
                        {"mention_id": uuid4()}, {"threshold": 75}):
            with self.rejected(CHECK, "ck_notifications_source_shape"):
                self.add(m.Notification, **(fields | changes))
        notice = self.add(m.Notification, **fields)
        with self.rejected(UNIQUE, "uq_notice_event"):
            self.add(m.Notification, **fields)
        with self.rejected(CHECK, "ck_notifications_read_time"):
            notice.read_at = self.now - MINUTE
        notice.read_at = self.now
        self.db.flush()
        threshold = fields | dict(kind="THRESHOLD", clock="STAFF_RESOLUTION", threshold=75)
        for changes in ({"clock": None}, {"clock": "OTHER"}, {"threshold": None},
                        {"threshold": 50}, {"history_event_id": None}):
            with self.rejected(CHECK, "ck_notifications_source_shape"):
                self.add(m.Notification, **(threshold | changes))
        for level in (75, 90, 100, 150):
            item = threshold | {"threshold": level}
            self.add(m.Notification, **item)
            with self.rejected(UNIQUE, "uq_notice_threshold"):
                self.add(m.Notification, **item)

    def test_independent_complaint_lifecycles_and_ordered_history(self):
        review = self.review()
        lamp = self.ticket(review, department_id=self.dept.id)
        leak = self.ticket(review, title="Leak", description="Shower leaks")
        for ticket in (lamp, leak):
            self.event(ticket, 1, new_status="OPEN")
        for field in ("first_response_at", "resolved_at", "assigned_at"):
            values = {field: self.now - MINUTE}
            if field == "resolved_at":
                values["status"] = "RESOLVED"
            if field == "assigned_at":
                values.update(assigned_to=self.actor.id, assigned_by=self.actor.id)
            with self.subTest(field=field), self.rejected(CHECK, "ck_complaints_event_times"):
                self.db.execute(sa.update(m.Complaint).where(m.Complaint.id == lamp.id).values(**values))
        with self.rejected(CHECK, "ck_complaints_resolution"):
            lamp.status = "RESOLVED"
        with self.rejected(CHECK, "ck_complaints_resolution"):
            lamp.resolution_note = "Premature"
        lamp.status, lamp.first_response_at = "IN_PROGRESS", self.now
        self.event(lamp, 2, previous_status="OPEN", new_status="IN_PROGRESS")
        lamp.status, lamp.resolved_at, lamp.resolution_note = "RESOLVED", self.now, "Replaced"
        self.event(lamp, 3, previous_status="IN_PROGRESS", new_status="RESOLVED",
                   resolution_note="Replaced")
        self.db.expire_all()
        self.assertEqual({c.title: c.status for c in review.complaints},
                         {"Lamp": "RESOLVED", "Leak": "OPEN"})
        self.assertIs(lamp.review, review)
        self.assertEqual([e.new_status for e in lamp.history], ["OPEN", "IN_PROGRESS", "RESOLVED"])
        self.assertEqual(lamp.history[0].created_at, lamp.created_at)

    def test_event_shapes_and_corrections(self):
        ticket = self.ticket(self.review())
        with self.rejected(CHECK, "ck_complaint_history_transition"):
            self.event(ticket, 1, new_status="RESOLVED", resolution_note="Invalid initial resolution")
        self.event(ticket, 1, new_status="OPEN")
        with self.rejected(UNIQUE, "uq_complaint_history_complaint_id_event_number"):
            self.event(ticket, 1, new_status="OPEN")
        with self.rejected(CHECK, "ck_complaint_history_transition"):
            self.event(ticket, 2, previous_status="OPEN", new_status="RESOLVED", resolution_note="Skipped")
        with self.rejected(CHECK, "ck_complaint_history_reason_required"):
            self.event(ticket, 2, previous_status="OPEN", new_status="CANCELLED", cancellation_code="OTHER")
        correction = dict(event_type="CORRECTION", reason="Correct title",
                          previous_values={"title": "Lamp"}, new_values={"title": "Light"})
        for check, change in (
            ("actor", {"changed_by": None}), ("reason_required", {"reason": None}),
            ("correction", {"previous_values": {}}), ("correction", {"new_values": []}),
            ("correction", {"new_values": correction["previous_values"]}),
        ):
            with self.subTest(change=change), self.rejected(CHECK, f"ck_complaint_history_{check}"):
                self.event(ticket, 2, **(correction | change))
        self.event(ticket, 2, **correction)
        cancel = dict(previous_status="OPEN", new_status="CANCELLED", reason="Duplicate")
        for fields in ({}, {"cancellation_code": "DUPLICATE"},
                       {"cancellation_code": "DUPLICATE", "duplicate_of_id": ticket.id},
                       {"cancellation_code": "OTHER", "duplicate_of_id": ticket.id}):
            with self.subTest(fields=fields), self.rejected(CHECK, "ck_complaint_history_cancellation"):
                self.event(ticket, 3, **cancel, **fields)
        original = self.ticket(self.review())
        event = self.event(ticket, 3, **cancel, cancellation_code="DUPLICATE", duplicate_of_id=original.id)
        self.assertIs(event.duplicate_of, original)
        with self.rejected(CHECK, "ck_complaint_history_reason_required"):
            self.event(ticket, 4, previous_status="CANCELLED", new_status="OPEN")
        self.event(ticket, 4, previous_status="CANCELLED", new_status="OPEN", reason="Distinct report")

    def test_assignment_history_shared_key_and_both_scopes(self):
        ticket = self.ticket(self.review())
        self.event(ticket, 1, new_status="OPEN")
        event = self.event(ticket, 2, event_type="ASSIGNMENT", reason="Route")
        fields = dict(id=event.id, hotel_id=ticket.hotel_id)
        other_team = self.department(self.local, "SECOND")
        with self.rejected(CHECK, "ck_complaint_assignment_history_pair_changed"):
            self.add(m.ComplaintAssignmentHistory, **fields)
        for side in ("previous", "new"):
            prefix = f"fk_complaint_assignment_history_{side}"
            with self.rejected(CHECK, f"ck_complaint_assignment_history_{side}_department"):
                self.add(m.ComplaintAssignmentHistory, **fields, **{side + "_assignee_id": self.actor.id})
            with self.rejected(FK, prefix + "_assignee_id"):
                self.add(m.ComplaintAssignmentHistory, **fields, **{
                    side + "_department_id": other_team.id, side + "_assignee_id": self.actor.id,
                })
            with self.rejected(FK, prefix + "_department_id"):
                self.add(m.ComplaintAssignmentHistory, **fields, **{side + "_department_id": self.other.id})
            with self.rejected(FK, prefix + "_assignee_id"):
                self.add(m.ComplaintAssignmentHistory, **fields, **{
                    side + "_department_id": self.dept.id, side + "_assignee_id": self.outsider.id,
                })
        with self.rejected(FK, "fk_complaint_assignment_history_id"):
            self.add(m.ComplaintAssignmentHistory, id=event.id, hotel_id=self.foreign.id,
                     new_department_id=self.other.id)
        detail = self.add(m.ComplaintAssignmentHistory, event=event, hotel_id=ticket.hotel_id,
                          new_department_id=self.dept.id, new_assignee_id=self.actor.id)
        self.db.expire_all()
        self.assertIs(event.assignment, detail)
        self.assertIs(detail.event, event)
        self.assertEqual(detail.id, event.id)
        with self.rejected(UNIQUE, "pk_complaint_assignment_history"):
            self.db.execute(sa.insert(m.ComplaintAssignmentHistory.__table__).values(
                **fields, new_department_id=self.dept.id))
        removal = self.event(ticket, 3, event_type="ASSIGNMENT", reason="Unroute")
        self.add(m.ComplaintAssignmentHistory, event=removal, hotel_id=ticket.hotel_id,
                 previous_department_id=self.dept.id, previous_assignee_id=self.actor.id)

    def test_deletion_pairs_on_all_six_tables(self):
        review = self.review()
        ticket = self.ticket(review)
        note = self.add(m.ComplaintComment, hotel_id=ticket.hotel_id, complaint_id=ticket.id,
                        author_id=self.actor.id, content="Internal")
        with Session(self.owner) as owner:
            for row in (self.account, self.local, self.dept, review, ticket, note):
                table = row.__table__
                db = owner if row in (self.account, self.local) else self.db
                scoped = row in (review, ticket, note)
                change = table.update().where(table.c.id == row.id)
                with self.subTest(table=table.name):
                    with self.rejected(CHECK, f"ck_{table.name}_deletion", session=db):
                        db.execute(change.values(deleted_by=self.account.id))
                    fields = dict(deleted_at=self.now,
                                  deleted_by=self.actor.id if scoped else self.account.id)
                    if not scoped:
                        with self.rejected(CHECK, f"ck_{table.name}_deleted_inactive", session=db):
                            db.execute(change.values(**fields))
                        fields["is_active"] = False
                    self.assertEqual(db.execute(change.values(**fields)).rowcount, 1)

    def test_manual_decision_timing_and_analysis_actor_scope(self):
        review = self.review()
        decision = dict(manual_decision="NO_COMPLAINT", reviewed_by=self.actor.id,
                        reviewed_at=self.now, review_reason="No issue")
        terminal = dict(status="NEEDS_REVIEW", completed_at=self.now)
        with self.rejected(CHECK, "ck_analysis_runs_manual_decision"):
            self.run_for(review, **decision)
        with self.rejected(CHECK, "ck_analysis_runs_manual_decision"):
            self.run_for(review, **terminal, **(decision | {"reviewed_at": self.now - MINUTE}))
        with self.rejected(FK, "fk_analysis_runs_triggered_by"):
            self.run_for(review, trigger_type="MANUAL", triggered_by=self.outsider.id)
        with self.rejected(FK, "fk_analysis_runs_reviewed_by"):
            self.run_for(review, **terminal, **(decision | {"reviewed_by": self.outsider.id}))
        self.run_for(review, **terminal, **decision)

        step = self.completed_step(self.review())
        rejection = dict(disposition="REJECTED", decided_at=self.now, reason="Unrelated")
        with self.rejected(FK, "fk_analysis_issues_decided_by"):
            self.issue(step, "a", **rejection, decided_by=self.outsider.id)
        self.issue(step, "a", **rejection, decided_by=self.actor.id)

    def test_run_outcomes_and_active_attempt(self):
        review = self.review()
        for check, fields in (
            ("status", dict(status="PENDING", completed_at=self.now)),
            ("initiator", dict(trigger_type="MANUAL")),
            ("expiry", dict(expires_at=self.now)),
            ("completion", dict(status="COMPLETED", completed_at=self.now - MINUTE)),
            ("failure", dict(status="FAILED", completed_at=self.now)),
            ("manual_decision", dict(manual_decision="NO_COMPLAINT")),
        ):
            with self.subTest(check=check), self.rejected(CHECK, f"ck_analysis_runs_{check}"):
                self.run_for(review, **fields)
        run = self.run_for(review)
        with self.rejected(UNIQUE, "uq_run_active"):
            self.run_for(review, attempt_number=2)
        run.status, run.completed_at, run.error_code = "FAILED", self.now, "TIMEOUT"
        self.db.flush()
        with self.rejected(UNIQUE, "uq_analysis_runs_review_id_attempt_number"):
            self.run_for(review)
        retry = self.run_for(review, attempt_number=2, trigger_type="RETRY")
        self.assertEqual(review.analysis_runs, [run, retry])

    def test_step_shapes_measurements_and_escalation(self):
        run = self.run_for(self.review())
        for check, fields in (
            ("layer_order", dict(layer="REASONING_MODEL")),
            ("layer_order", dict(step_number=3)),
            ("confidence", dict(confidence_score=Decimal("1.01"))),
            ("measurements", dict(input_tokens=-1)),
            ("measurements", dict(output_tokens=-1)),
            ("measurements", dict(duration_ms=-1)),
            ("failure", dict(status="FAILED", completed_at=self.now)),
            ("completion", dict(status="FAILED", error_code="TIMEOUT", completed_at=self.now - MINUTE)),
            ("result", dict(structured_result={})),
        ):
            with self.subTest(fields=fields), self.rejected(CHECK, f"ck_analysis_steps_{check}"):
                self.step(run, **fields)
        for value in (None, sa.JSON.NULL, []):
            with self.subTest(value=value), self.rejected(CHECK, "ck_analysis_steps_result"):
                self.step(run, status="COMPLETED", completed_at=self.now, structured_result=value)
        first = self.step(run)
        escalation = dict(step_number=2, layer="REASONING_MODEL")
        with self.rejected(UNIQUE, "uq_step_active"):
            self.step(run, **escalation)
        first.status, first.completed_at = "COMPLETED", self.now
        first.structured_result = {"outcome": "ESCALATE"}
        first.confidence_score = Decimal("0.899999999999999999")
        self.db.flush()
        with self.rejected(CHECK, "ck_analysis_steps_confidence"):
            self.step(run, **escalation, confidence_score=0)
        second = self.step(run, **escalation)
        self.db.expire_all()
        self.assertEqual(run.steps, [first, second])
        self.assertEqual(first.confidence_score, Decimal("0.899999999999999999"))

    def test_issue_dispositions_origins_and_matches(self):
        review = self.review()
        step = self.completed_step(review)
        ticket = self.ticket(review)
        issue = self.issue(step, "a")
        with self.rejected(UNIQUE, "uq_analysis_issues_analysis_step_id_issue_key"):
            self.issue(step, "a")
        for check, changes in (
            ("ticket", dict(complaint_id=ticket.id)),
            ("decision_time", dict(decided_at=self.now)),
            ("decision", dict(disposition="MATCHED", decided_at=self.now, complaint_id=ticket.id)),
            ("decision", dict(disposition="REJECTED", decided_at=self.now)),
            ("decision", dict(disposition="CREATED", decided_at=self.now, complaint_id=ticket.id)),
        ):
            with self.subTest(changes=changes), self.rejected(CHECK, f"ck_analysis_issues_{check}"):
                self.issue(step, "b", **changes)
        origin = dict(disposition="CREATED", complaint_id=ticket.id, decided_at=self.now,
                      predicted_department_id=self.dept.id, predicted_severity="HIGH")
        self.issue(step, "b", **origin)
        with self.rejected(UNIQUE, "uq_issue_origin"):
            self.issue(step, "c", **origin)
        issue.disposition, issue.complaint_id = "MATCHED", ticket.id
        issue.decided_by, issue.decided_at, issue.reason = self.actor.id, self.now, "Same item"
        self.issue(step, "c", disposition="MATCHED", complaint_id=ticket.id,
                   decided_by=self.actor.id, decided_at=self.now, reason="Same item")
        self.db.expire_all()
        self.assertCountEqual([i.disposition for i in ticket.predictions],
                              ["CREATED", "MATCHED", "MATCHED"])

    def test_same_review_and_step_links(self):
        review, other = self.review(), self.review()
        first = self.completed_step(review)
        second = self.step(first.analysis_run, step_number=2, layer="REASONING_MODEL")
        issue = self.issue(first, "a")
        unrelated = self.ticket(other)
        with self.rejected(FK, "fk_analysis_issues_analysis_step_id"):
            self.issue(first, "b", review_id=other.id)
        with self.rejected(FK, "fk_analysis_issues_complaint_id"):
            self.issue(first, "b", complaint_id=unrelated.id, disposition="MATCHED",
                       decided_by=self.actor.id, decided_at=self.now, reason="Match")
        with self.rejected(FK, "fk_ai_feedback_analysis_issue_id"):
            self.feedback(second, analysis_issue_id=issue.id)
        with self.rejected(FK, "fk_ai_feedback_complaint_id"):
            self.feedback(first, complaint_id=unrelated.id)
        with self.rejected(FK, "fk_ai_feedback_reviewed_by"):
            self.feedback(first, reviewed_by=self.outsider.id)
        with self.rejected(FK, "fk_ai_feedback_corrected_department_id"):
            self.feedback(first, feedback_type="WRONG_DEPARTMENT", analysis_issue_id=issue.id,
                          corrected_department_id=self.other.id)

    def test_feedback_matrix_and_pending_predictions(self):
        step = self.completed_step(self.review())
        a, b = self.issue(step, "a"), self.issue(step, "b")
        self.feedback(step, analysis_issue_id=a.id, feedback_type="WRONG_DEPARTMENT",
                      corrected_department_id=self.dept.id)
        self.feedback(step, analysis_issue_id=b.id, feedback_type="WRONG_SEVERITY",
                      corrected_severity="LOW")
        self.feedback(step, feedback_type="MISSED_COMPLAINT", comment="Missed leak")
        self.feedback(step, feedback_type="INCORRECT_SPLIT")
        self.feedback(step, feedback_type="FALSE_POSITIVE", analysis_issue_id=a.id)
        self.feedback(step, feedback_type="CORRECT", analysis_issue_id=b.id)
        for kind, check, fields in (
            ("WRONG_DEPARTMENT", "corrections", dict(analysis_issue_id=a.id)),
            ("WRONG_SEVERITY", "corrections", dict(analysis_issue_id=b.id)),
            ("MISSED_COMPLAINT", "target", dict(analysis_issue_id=a.id)),
            ("FALSE_POSITIVE", "target", {}),
            ("CORRECT", "corrections", dict(corrected_severity="LOW")),
            ("INCORRECT_SPLIT", "corrections", dict(corrected_department_id=self.dept.id)),
        ):
            with self.subTest(kind=kind), self.rejected(CHECK, f"ck_ai_feedback_{check}"):
                self.feedback(step, feedback_type=kind, **fields)
        self.db.expire_all()
        self.assertEqual((a.disposition, b.disposition), ("PENDING", "PENDING"))
        self.assertEqual(len(step.feedback), 6)

    def test_timestamp_pairs_bulk_and_guarded_updates(self):
        review = self.review()
        ticket = self.ticket(review)
        category = self.add(m.ComplaintCategory, hotel_id=self.local.id, department_id=self.dept.id,
                            code="POWER", name="Electrical")
        note = self.add(m.ComplaintComment, hotel_id=ticket.hotel_id, complaint_id=ticket.id,
                        author_id=self.actor.id, content="Check socket")
        sources = self.db.scalars(sa.select(m.ReviewSource)).all()
        self.assertEqual(len(sources), 7)
        paired = [self.account, self.local, self.actor, self.dept, category, self.policy(self.local),
                  review, ticket, note, *sources]
        self.assertEqual({row.__table__ for row in paired},
                         {t for t in Base.metadata.tables.values() if "updated_at" in t.c})
        for row in paired:
            self.assertEqual(row.created_at, row.updated_at, row.__tablename__)
        with self.rejected(CHECK, "ck_reviews_timestamps"):
            self.db.execute(sa.update(m.Review).where(m.Review.id == review.id)
                            .values(updated_at=review.created_at - MINUTE))

        bulk = m.ComplaintComment.__table__
        ids = [uuid4(), uuid4()]
        instant = self.db.scalar(sa.select(sa.func.clock_timestamp()))
        self.db.execute(bulk.insert(), [
            dict(id=key, hotel_id=ticket.hotel_id, complaint_id=ticket.id,
                 author_id=self.actor.id, content="Bulk", **insert_timestamps(instant))
            for key in ids
        ])
        times = sa.select(bulk.c.created_at, bulk.c.updated_at).where(bulk.c.id.in_(ids))
        self.assertEqual(self.db.execute(times).all(), [(instant, instant)] * 2)
        before_edit = self.db.scalar(sa.select(sa.func.clock_timestamp()))
        self.db.execute(bulk.update().where(bulk.c.id.in_(ids)).values(content="First edit"))
        edited = self.db.execute(times).all()
        self.assertEqual(len(edited), 2)
        for created, updated in edited:
            self.assertEqual(created, instant)
            self.assertGreater(updated, instant)
            self.assertGreaterEqual(updated, before_edit)
        # Simulate a wall clock behind the previous update.
        future = instant + timedelta(days=1)
        self.db.execute(bulk.update().where(bulk.c.id.in_(ids)).values(updated_at=future))
        self.db.execute(bulk.update().where(bulk.c.id.in_(ids)).values(content="Edited"))
        self.assertEqual(self.db.execute(times).all(), [(instant, future)] * 2)
        note.content = "Edited"
        self.db.flush()
        self.db.refresh(note)
        self.assertGreaterEqual(note.updated_at, instant)

    def test_runtime_role_denies_immutable_updates_and_physical_deletion(self):
        # DEFAULT and a constant predicate require no SELECT privilege. Raw SQL
        # avoids SQLAlchemy adding an unrelated updated_at expression.
        for table in Base.metadata.tables.values():
            for key in table.c.keys():
                statement = sa.text(f'UPDATE "{table.name}" SET "{key}" = DEFAULT WHERE false')
                with self.subTest(table=table.name, key=key):
                    if key in UPDATE_COLUMNS.get(table.name, set()):
                        self.assertEqual(self.db.execute(statement).rowcount, 0)
                    else:
                        with self.rejected(DENIED):
                            self.db.execute(statement)
            with self.subTest(table=table.name, operation="delete"), self.rejected(DENIED):
                self.db.execute(table.delete().where(sa.false()))
        for sql in (
            "CREATE TABLE forbidden (id integer)",
            "SELECT * FROM alembic_version",
            "INSERT INTO roles DEFAULT VALUES",
            "INSERT INTO review_sources DEFAULT VALUES",
            "INSERT INTO users DEFAULT VALUES",
            "INSERT INTO hotels DEFAULT VALUES",
            "TRUNCATE ai_feedback",
        ):
            with self.subTest(sql=sql), self.rejected(DENIED):
                self.db.execute(sa.text(sql))

    def test_runtime_row_locks_and_lookup_access(self):
        self.assertEqual(set(self.db.scalars(sa.select(m.Role.code))),
                         {"STAFF", "HOTEL_MANAGER", "DEPARTMENT_MANAGER", "RECEPTIONIST"})
        self.assertEqual(set(self.db.scalars(sa.select(m.ReviewSource.code))),
                         {"GOOGLE", "BOOKING", "TRIPADVISOR", "EXPEDIA", "EMAIL", "IN_PERSON", "OTHER"})
        review = self.review()
        ticket = self.ticket(review)
        step = self.completed_step(review)
        issue = self.issue(step, "a")
        note = self.add(m.ComplaintComment, hotel_id=ticket.hotel_id, complaint_id=ticket.id,
                        author_id=self.actor.id, content="Check")
        for row in (self.account, self.local, review, step.analysis_run, step, issue, ticket, note):
            key = row.__table__.c.id
            query = sa.select(key).where(key == row.id).with_for_update()
            self.assertEqual(self.db.scalar(query), row.id)
