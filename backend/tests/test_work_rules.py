"""Offline work command, evidence and immediate delivery rules."""

import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.business.classification import evidence
from app.business.errors import InvalidInput
from app.business.events import critical_notice
from app.business.work_schemas import Assignment, Change, Classification, QueueCursor, QueueLookup, Routing
from app.models import ComplaintHistory


class WorkRuleTests(unittest.TestCase):
    def setUp(self):
        self.data = dict(hotel_id=uuid4(), complaint_id=uuid4(), expected_event_number=2,
                         reason="Guest request")

    def test_stale_guard_reason_and_forbidden_fields(self):
        for fields in (dict(expected_event_number=0), dict(expected_event_number=True),
                       dict(reason=" "), dict(reason="\x00"), dict(reason="private\udfff"),
                       dict(actor_id=uuid4()),
                       dict(assigned_to=uuid4()), dict(status="RESOLVED"), dict(assigned_by=uuid4())):
            with self.subTest(fields=fields), self.assertRaises(InvalidInput):
                Change.parse(self.data | fields)
        with self.assertRaises(InvalidInput):
            Assignment.parse(self.data)
        self.assertIsNone(Assignment.parse(self.data | dict(assigned_to=None)).assigned_to)
        with self.assertRaises(InvalidInput):
            Routing.parse(self.data | dict(department_id=None))

    def test_classification_omitted_and_explicit_clear_are_distinct(self):
        base = Classification.parse(self.data)
        self.assertNotIn("category_id", base.model_fields_set)
        cleared = Classification.parse(self.data | dict(category_id=None))
        self.assertIn("category_id", cleared.model_fields_set)
        for fields in (dict(department_id=None), dict(confirm=1), dict(severity="SEVERE"),
                       dict(classification_issue_id=uuid4()), dict(sla_policy_id=uuid4()),
                       dict(complaint_type="UNKNOWN"), dict(reason="   "), dict(due_at=None)):
            with self.subTest(fields=fields), self.assertRaises(InvalidInput):
                Classification.parse(self.data | fields)

    def test_queue_limits_filter_and_aware_cursor(self):
        for fields in (dict(limit=0), dict(limit=101), dict(limit=True), dict(assignment="staff"),
                       dict(after=QueueCursor.model_construct(created_at="bad", complaint_id=uuid4())),
                       dict(after=dict(created_at="2026-01-01T00:00:00", complaint_id=uuid4())),
                       dict(user_id=uuid4())):
            with self.subTest(fields=fields), self.assertRaises(InvalidInput):
                QueueLookup.parse(dict(hotel_id=uuid4()) | fields)

    def test_evidence_uses_utc_uuid_strings_and_explicit_nulls(self):
        instant = datetime(2026, 2, 2, 3, 1, 2, 543210, timezone(timedelta(hours=3)))
        key = uuid4()
        self.assertEqual(evidence(dict(due_at=instant, category_id=key, severity=None)),
                         dict(due_at="2026-02-02T00:01:02.543210+00:00",
                              category_id=str(key), severity=None))

    def test_immediate_notice_boundaries(self):
        for previous, kind, severity, new_kind, expected in (
            ("HIGH", "IMPROVEMENT", "CRITICAL", "IMPROVEMENT", "CRITICAL"),
            (None, None, "CRITICAL", None, "CRITICAL"),
            ("CRITICAL", "OPERATIONAL", "CRITICAL", "IMPROVEMENT", "IMPROVEMENT"),
            ("CRITICAL", "IMPROVEMENT", "CRITICAL", "IMPROVEMENT", None),
            ("CRITICAL", "IMPROVEMENT", "LOW", "IMPROVEMENT", None),
        ):
            event = ComplaintHistory(previous_values=dict(severity=previous, complaint_type=kind),
                                     new_values=dict(severity=severity, complaint_type=new_kind))
            self.assertEqual(critical_notice(event), expected)
