"""Independent v1.3 metadata expectations. No database or migration execution."""

import re
import unittest
from unittest.mock import Mock
from uuid import uuid4

from sqlalchemy import CheckConstraint, inspect, select
from sqlalchemy.dialects.postgresql import ENUM, dialect
from sqlalchemy.orm import make_transient_to_detached
from sqlalchemy.schema import CreateColumn, CreateIndex

from app import models
from app.database import Base
from tests.schema_contract import USER_READ


PG = dialect()
TABLES = Base.metadata.tables


def compile_sql(statement):
    return str(statement.compile(dialect=PG))


def checks(table):
    prefix = f"ck_{table}_"
    return {
        c.name.removeprefix(prefix): " ".join(str(c.sqltext).split())
        for c in TABLES[table].constraints if isinstance(c, CheckConstraint)
    }


class ContractTests(unittest.TestCase):
    def test_appended_columns_in_physical_order(self):
        instant = "TIMESTAMP WITH TIME ZONE"
        scope = (
            "policy_scope SMALLINT GENERATED ALWAYS AS (CAST(CASE WHEN complaint_type IS NULL "
            "THEN 0 WHEN complaint_type = 'OPERATIONAL' THEN 1 ELSE 2 END AS smallint)) STORED NOT NULL"
        )
        expected = {
            "hotels": ["working_language VARCHAR(35)"],
            "reviews": ["stay_status stay_status DEFAULT 'UNKNOWN' NOT NULL"],
            "complaints": [
                "complaint_type complaint_type", "location VARCHAR(120)",
                "manual_request_version SMALLINT", scope,
            ],
            "sla_policies": ["complaint_type complaint_type", scope],
            "analysis_issues": ["predicted_category_id UUID", "predicted_type complaint_type"],
            "complaint_comments": [f"edited_at {instant}"],
            "complaint_history": [
                "evidence_version SMALLINT DEFAULT 2 NOT NULL", "submitted_solution TEXT",
                "submission_event_id UUID", "decision VARCHAR(8)", "cancellation_code cancellation_code",
                "duplicate_of_id UUID", "interim_measure TEXT", "action_plan TEXT",
                f"final_due_at {instant}", "requested_department_id UUID", "classification_issue_id UUID",
            ],
            "complaint_mentions": [
                "id UUID NOT NULL", "hotel_id UUID NOT NULL", "complaint_id UUID NOT NULL",
                "comment_id UUID NOT NULL", "mentioned_membership_id UUID NOT NULL",
                f"created_at {instant} NOT NULL", f"removed_at {instant}",
            ],
            "notifications": [
                "id UUID NOT NULL", "hotel_id UUID NOT NULL", "recipient_membership_id UUID NOT NULL",
                "complaint_id UUID NOT NULL", "kind VARCHAR(32) NOT NULL", "history_event_id UUID",
                "mention_id UUID", "clock VARCHAR(16)", "threshold SMALLINT",
                f"created_at {instant} NOT NULL", f"read_at {instant}",
            ],
        }
        for name, definitions in expected.items():
            with self.subTest(table=name):
                columns = list(TABLES[name].c)[-len(definitions):]
                self.assertEqual([compile_sql(CreateColumn(c)) for c in columns], definitions)
                for column in columns:
                    if column.name != "id":
                        self.assertIsNone(column.default)

    def test_server_supplied_fields(self):
        for table, field in (("complaints", "policy_scope"), ("sla_policies", "policy_scope"),
                             ("complaint_history", "evidence_version"), ("reviews", "stay_status")):
            target = TABLES[table]
            sql = compile_sql(target.insert().values(hotel_id=uuid4()).return_defaults())
            inputs, outputs = sql.split(" RETURNING ")
            self.assertNotIn(field, inputs)
            self.assertIn(f"{table}.{field}", outputs)

    def test_ordered_native_enum_labels(self):
        expected = {
            "complaint_status": "OPEN IN_PROGRESS RESOLVED REOPENED CANCELLED PENDING_APPROVAL",
            "complaint_event_type": (
                "STATUS ASSIGNMENT CORRECTION DELETED RESTORED "
                "CLASSIFIED ACTION_PLAN FINAL_DEADLINE TRANSFER_REQUEST"
            ),
            "stay_status": "CURRENT PAST UNKNOWN",
            "complaint_type": "OPERATIONAL IMPROVEMENT",
            "cancellation_code": "DUPLICATE INVALID AI_MISCLASSIFICATION GUEST_WITHDRAWN OTHER",
            "analysis_status": "PENDING PROCESSING COMPLETED FAILED NEEDS_REVIEW",
            "severity_level": "LOW MEDIUM HIGH CRITICAL",
            "trigger_type": "AUTOMATIC MANUAL RETRY",
            "analysis_layer": "DECISIONS_API REASONING_MODEL",
            "step_status": "PROCESSING COMPLETED FAILED",
            "issue_disposition": "PENDING CREATED MATCHED REJECTED",
            "manual_decision": "NO_COMPLAINT COMPLAINTS_CONFIRMED",
            "feedback_type": (
                "CORRECT WRONG_DEPARTMENT WRONG_SEVERITY MISSED_COMPLAINT FALSE_POSITIVE INCORRECT_SPLIT"
            ),
        }
        actual = {
            c.type.name: " ".join(c.type.enums)
            for table in TABLES.values() for c in table.c if isinstance(c.type, ENUM)
        }
        self.assertEqual(actual, expected)

    def test_scoped_references(self):
        # Ordered local and remote columns, including the legacy-compatible policy key.
        expected = [
            ("complaints", "hotel_id policy_scope severity sla_policy_id",
             "sla_policies", "hotel_id policy_scope severity id"),
            ("analysis_issues", "hotel_id predicted_department_id predicted_category_id",
             "complaint_categories", "hotel_id department_id id"),
            ("complaint_history", "hotel_id complaint_id submission_event_id",
             "complaint_history", "hotel_id complaint_id id"),
            ("complaint_history", "hotel_id duplicate_of_id", "complaints", "hotel_id id"),
            ("complaint_history", "hotel_id requested_department_id", "departments", "hotel_id id"),
            ("complaint_history", "hotel_id complaint_id classification_issue_id",
             "analysis_issues", "hotel_id complaint_id id"),
            ("complaint_mentions", "hotel_id", "hotels", "id"),
            ("complaint_mentions", "hotel_id complaint_id comment_id",
             "complaint_comments", "hotel_id complaint_id id"),
            ("complaint_mentions", "hotel_id mentioned_membership_id", "hotel_memberships", "hotel_id id"),
            ("notifications", "hotel_id", "hotels", "id"),
            ("notifications", "hotel_id complaint_id", "complaints", "hotel_id id"),
            ("notifications", "hotel_id recipient_membership_id", "hotel_memberships", "hotel_id id"),
            ("notifications", "hotel_id complaint_id history_event_id",
             "complaint_history", "hotel_id complaint_id id"),
            ("notifications", "hotel_id complaint_id recipient_membership_id mention_id",
             "complaint_mentions", "hotel_id complaint_id mentioned_membership_id id"),
        ]
        for name, local, parent, remote in expected:
            with self.subTest(table=name, key=local):
                fks = [fk for fk in TABLES[name].foreign_key_constraints if fk.column_keys == local.split()]
                self.assertEqual(len(fks), 1)
                self.assertEqual([e.target_fullname for e in fks[0].elements],
                                 [f"{parent}.{key}" for key in remote.split()])

        history = inspect(models.Complaint).relationships.history
        self.assertEqual({r.key for _, r in history.local_remote_pairs}, {"hotel_id", "complaint_id"})
        self.assertEqual(list(history.order_by), [TABLES["complaint_history"].c.event_number])

    def test_partial_uniqueness_and_inbox_sorting(self):
        expected = {
            "uq_policy_active": "sla_policies (hotel_id, policy_scope, severity) WHERE is_active",
            "uq_history_decision": (
                "complaint_history (submission_event_id) WHERE submission_event_id IS NOT NULL"
            ),
            "uq_mention_active": (
                "complaint_mentions (comment_id, mentioned_membership_id) WHERE removed_at IS NULL"
            ),
            "uq_notice_event": (
                "notifications (hotel_id, recipient_membership_id, kind, history_event_id) "
                "WHERE kind NOT IN ('MENTION', 'THRESHOLD')"
            ),
            "uq_notice_mention": (
                "notifications (hotel_id, recipient_membership_id, mention_id) WHERE kind = 'MENTION'"
            ),
            "uq_notice_threshold": (
                "notifications (hotel_id, complaint_id, recipient_membership_id, history_event_id, "
                "clock, threshold) WHERE kind = 'THRESHOLD'"
            ),
            "ix_notice_inbox": "notifications (hotel_id, recipient_membership_id, created_at DESC, id DESC)",
        }
        indexes = {i.name: i for t in TABLES.values() for i in t.indexes}
        for name, definition in expected.items():
            unique = "UNIQUE " if name.startswith("uq_") else ""
            self.assertEqual(compile_sql(CreateIndex(indexes[name])),
                             f"CREATE {unique}INDEX {name} ON {definition}")

    def test_restricted_account_projection(self):
        mapper = inspect(models.User)
        self.assertEqual({p.key for p in mapper.column_attrs if not p.deferred}, USER_READ)
        sql = compile_sql(select(models.User))
        for prop in mapper.column_attrs:
            if prop.key not in USER_READ:
                self.assertTrue(prop.raiseload)
                self.assertNotIn(f"users.{prop.key}", sql)

    def test_immutable_evidence_and_delivery_identity(self):
        protected = {
            models.Review: {"stay_status"},
            models.AnalysisIssue: {"predicted_category_id", "predicted_type"},
            models.SLAPolicy: {"severity", "response_time_minutes", "resolution_time_minutes",
                               "complaint_type", "policy_scope"},
            models.ComplaintHistory: set(TABLES["complaint_history"].c.keys()),
            models.ComplaintAssignmentHistory: set(TABLES["complaint_assignment_history"].c.keys()),
            models.AIFeedback: set(TABLES["ai_feedback"].c.keys()),
            models.ComplaintMention: set(TABLES["complaint_mentions"].c.keys()) - {"removed_at"},
            models.Notification: set(TABLES["notifications"].c.keys()) - {"read_at"},
        }
        for model, keys in protected.items():
            mapper = inspect(model)
            for key in keys:
                with self.subTest(table=model.__tablename__, column=key):
                    row = model(id=uuid4())
                    make_transient_to_detached(row)
                    setattr(row, key, None)
                    with self.assertRaisesRegex(ValueError, f"{key} is immutable"):
                        mapper.dispatch.before_update(mapper, Mock(), inspect(row))

    def test_legacy_and_current_history_checks(self):
        history = checks("complaint_history")
        self.assertEqual(set(history), {
            "sequence", "transition", "actor", "reason_nonblank", "reason_required",
            "resolution_note", "resolution_note_nonblank", "correction", "version", "submission",
            "decision", "cancellation", "classification", "request", "action", "deadline",
        })
        version = history["version"]
        self.assertIn("evidence_version = 2 OR (evidence_version = 1", version)
        self.assertIn("event_type IN ('STATUS', 'ASSIGNMENT', 'CORRECTION', 'DELETED', 'RESTORED')",
                      version)
        for column in list(TABLES["complaint_history"].c)[14:]:
            self.assertIn(f"{column.name} IS NULL", version)

        transition = history["transition"]
        self.assertIn("previous_status IS NOT NULL AND new_status IS NOT NULL", transition)
        legacy, added = transition.split("evidence_version = 2")
        self.assertEqual(re.findall(r"'([A-Z_]+)'", added), [
            "IN_PROGRESS", "PENDING_APPROVAL", "PENDING_APPROVAL", "RESOLVED", "IN_PROGRESS",
            "CANCELLED", "OPEN",
        ])
        self.assertNotIn("PENDING_APPROVAL", legacy)
        self.assertIn("ELSE previous_status IS NULL AND new_status IS NULL", added)
        self.assertIn("evidence_version = 1 OR resolution_note IS NOT NULL", history["resolution_note"])
        self.assertIn("previous_status IS DISTINCT FROM 'CANCELLED'", history["reason_required"])
        self.assertIn("submitted_solution IS NOT NULL AND submitted_solution ~", history["submission"])
        self.assertIn("submission_event_id IS NOT NULL AND submission_event_id <> id", history["decision"])
        self.assertIn("new_status = 'RESOLVED' AND decision = 'APPROVE'", history["decision"])
        self.assertIn("new_status = 'IN_PROGRESS' AND decision IN ('REJECT', 'WITHDRAW')", history["decision"])
        self.assertIn("cancellation_code = 'DUPLICATE'", history["cancellation"])
        self.assertIn("duplicate_of_id IS NOT NULL AND duplicate_of_id <> complaint_id", history["cancellation"])
        self.assertIn("classification_issue_id IS NULL OR event_type = 'CLASSIFIED'", history["classification"])
        self.assertIn("requested_department_id IS NOT NULL", history["request"])
        for key in ("interim_measure", "action_plan"):
            self.assertIn(f"{key} IS NOT NULL AND {key} ~ '[^[:space:]]'", history["action"])
        self.assertIn("final_due_at IS NOT NULL AND final_due_at > created_at", history["deadline"])

    def test_input_policy_and_timestamp_checks(self):
        for table, field in (("hotels", "working_language"), ("complaints", "location")):
            self.assertEqual(checks(table)[f"{field}_nonblank"], f"{field} IS NULL OR {field} ~ '[^[:space:]]'")
        self.assertEqual(checks("complaints")["request_version"], (
            "CASE WHEN created_by IS NULL THEN manual_request_version IS NULL "
            "ELSE manual_request_version IS NOT NULL AND manual_request_version IN (1, 2) END"
        ))
        self.assertEqual(checks("sla_policies")["critical_improvement"], (
            "complaint_type IS DISTINCT FROM 'IMPROVEMENT' OR severity <> 'CRITICAL' "
            "OR (response_time_minutes = 5 AND resolution_time_minutes = 1440)"
        ))
        self.assertEqual(checks("analysis_issues")["category_department"],
                         "predicted_category_id IS NULL OR predicted_department_id IS NOT NULL")
        self.assertEqual(checks("complaint_comments")["edit_time"],
                         "edited_at IS NULL OR edited_at BETWEEN created_at AND updated_at")
        self.assertEqual(checks("complaint_mentions")["removal_time"],
                         "removed_at IS NULL OR removed_at >= created_at")
        self.assertEqual(checks("notifications")["read_time"], "read_at IS NULL OR read_at >= created_at")

    def test_notification_source_shapes(self):
        shape = checks("notifications")["source_shape"]
        self.assertIn("kind = 'MENTION' THEN mention_id IS NOT NULL AND history_event_id IS NULL "
                      "AND clock IS NULL AND threshold IS NULL", shape)
        self.assertIn("kind = 'THRESHOLD' THEN history_event_id IS NOT NULL AND mention_id IS NULL "
                      "AND clock IS NOT NULL AND clock = 'STAFF_RESOLUTION' "
                      "AND threshold IS NOT NULL AND threshold IN (75, 90, 100, 150)", shape)
        ordinary = shape.split("ELSE kind IN (")[1]
        self.assertEqual(set(re.findall(r"'([A-Z_]+)'", ordinary)), {
            "ASSIGNED", "ROUTED", "TRANSFER_REQUESTED", "SUBMITTED", "APPROVED", "REJECTED",
            "WITHDRAWN", "REOPENED", "REACTIVATED", "CRITICAL", "IMPROVEMENT", "FROZEN",
            "ACTION_MISSED", "DEADLINE_REQUIRED", "FINAL_MISSED",
        })
        self.assertTrue(ordinary.endswith("AND history_event_id IS NOT NULL AND mention_id IS NULL "
                                         "AND clock IS NULL AND threshold IS NULL END"))
