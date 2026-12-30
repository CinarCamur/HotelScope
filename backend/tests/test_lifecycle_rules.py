"""Exhaustive state and role checks without a database."""

import unittest
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.business.errors import AccessDenied, Conflict, InvalidInput
from app.business.lifecycle_rules import Evidence, transition
from app.business.lifecycle_schemas import (
    ActionPlan, Cancellation, Deadline, Decision, Reasoned, ReturnDecision, Solution,
)
from app.business.policies import Actor, ComplaintScope, RoleCode
from app.models import Complaint
from app.models.enums import ComplaintStatus


class LifecycleRules(unittest.TestCase):
    def setUp(self):
        self.site, self.team, self.owner = uuid4(), uuid4(), uuid4()
        self.manager = Actor(uuid4(), uuid4(), self.site, None, RoleCode.HOTEL_MANAGER)
        self.data = dict(hotel_id=self.site, complaint_id=uuid4(), expected_event_number=1)

    def test_all_command_and_state_pairs(self):
        graph = {
            "OPEN": dict(start="IN_PROGRESS", cancel="CANCELLED"),
            "IN_PROGRESS": dict(resolve="RESOLVED", submit="PENDING_APPROVAL", cancel="CANCELLED"),
            "REOPENED": dict(start="IN_PROGRESS", cancel="CANCELLED"),
            "PENDING_APPROVAL": dict(approve="RESOLVED", reject="IN_PROGRESS", withdraw="IN_PROGRESS"),
            "RESOLVED": dict(reopen="REOPENED"),
            "CANCELLED": dict(reactivate="OPEN"),
        }
        self.assertEqual(set(graph), set(ComplaintStatus))
        for status, allowed in graph.items():
            scope = ComplaintScope(self.site, self.team, self.owner, status)
            for op in set().union(*graph.values()):
                with self.subTest(status=status, op=op):
                    if op in allowed:
                        self.assertEqual(transition(op, scope, self.manager), allowed[op])
                    else:
                        with self.assertRaises(Conflict):
                            transition(op, scope, self.manager)

    def test_role_and_ownership_matrix(self):
        commands = dict(start="OPEN", resolve="IN_PROGRESS", submit="IN_PROGRESS",
                        cancel="REOPENED", approve="PENDING_APPROVAL", reject="PENDING_APPROVAL",
                        withdraw="PENDING_APPROVAL", reopen="RESOLVED", reactivate="CANCELLED")
        for role in RoleCode:
            for site, team, member in (
                (self.site, self.team, self.owner), (self.site, self.team, uuid4()),
                (self.site, uuid4(), self.owner), (uuid4(), self.team, self.owner),
            ):
                actor = Actor(uuid4(), member, site, None if role == "HOTEL_MANAGER" else team, role)
                for op, status in commands.items():
                    scope = ComplaintScope(self.site, self.team, self.owner, status)
                    allowed = site == self.site and (
                        role == "HOTEL_MANAGER" or team == self.team and (
                            role == "DEPARTMENT_MANAGER" and op != "reactivate"
                            or role == "STAFF" and member == self.owner
                            and op in ("start", "submit", "resolve", "withdraw")
                        )
                    )
                    with self.subTest(role=role, command=op, allowed=allowed):
                        if allowed:
                            transition(op, scope, actor)
                        else:
                            with self.assertRaises(AccessDenied):
                                transition(op, scope, actor)

    def test_payloads_fail_closed(self):
        for schema, fields in (
            (Solution, dict(solution=" \n")), (Solution, dict(solution="ok", changed_by=self.owner)),
            (Decision, dict(submission_event_id=uuid4(), solution="replace")),
            (Decision, dict(submission_event_id=uuid4(), expected_event_number=True)),
            (ReturnDecision, dict(submission_event_id=uuid4(), reason=" ")),
            (Reasoned, dict(reason="")), (Deadline, dict(reason="ok", final_due_at="2026-01-01")),
            (Cancellation, dict(reason="why", cancellation_code="DUPLICATE")),
            (Cancellation, dict(reason="why", cancellation_code="OTHER", duplicate_of_id=uuid4())),
            (Cancellation, dict(reason="why", cancellation_code="DUPLICATE",
                                duplicate_of_id=self.data["complaint_id"])),
        ):
            with self.subTest(schema=schema), self.assertRaises(InvalidInput):
                schema.parse(self.data | fields)

    def test_deadline_and_paired_action_require_exact_aware_timestamps(self):
        zone = ZoneInfo("America/New_York")
        for schema, fields in ((Deadline, {}), (ActionPlan, dict(interim_measure="Cover", action_plan="Fix"))):
            data = self.data | fields | dict(reason="Plan")
            for stamp in (1893456000, 1893456000.5, True, "1893456000", b"2030-01-01T00:00:00Z",
                          "2030-01-01T00:00:00.1234569Z", "2030-01-01T00:00:00,1234567+03:00",
                          "2030-01-01T00:00:00", datetime(2030, 1, 1),
                          datetime(2026, 3, 8, 2, 30, tzinfo=zone), "0001-01-01T00:00:00+01:00"):
                with self.subTest(schema=schema, stamp=stamp), self.assertRaises(InvalidInput):
                    schema.parse(data | dict(final_due_at=stamp))
            expected = datetime(2030, 1, 1, microsecond=123456, tzinfo=UTC)
            for stamp in (expected, "2030-01-01T00:00:00.123456Z", "2030-01-01T03:00:00.123456+03:00"):
                self.assertEqual(schema.parse(data | dict(final_due_at=stamp)).final_due_at, expected)
            for fold in (0, 1):
                local = datetime(2026, 11, 1, 1, 30, tzinfo=zone, fold=fold)
                value = schema.parse(data | dict(final_due_at=local)).final_due_at
                self.assertEqual(value, local.astimezone(UTC))

    def test_deadline_boundary_and_interim_action(self):
        start = datetime.now(UTC)
        boundary = start + timedelta(days=1)
        ticket = Complaint(created_at=start, department_id=self.team,
                           severity="LOW", complaint_type="OPERATIONAL")
        evidence = Evidence(None, None, False, None)
        evidence.check_solution("approve", ticket, False, True, boundary - timedelta(microseconds=1))
        with self.assertRaises(Conflict):
            evidence.check_solution("approve", ticket, False, True, boundary)
        with self.assertRaises(Conflict):
            Evidence(None, None, True, None).check_solution("approve", ticket, False, True, start)
        Evidence(None, None, True, boundary).check_solution(
            "approve", ticket, False, True, boundary + timedelta(days=1)
        )

    def test_required_fields_and_confirmation(self):
        evidence = Evidence(None, None, False, None)
        for severity, op in (("LOW", "resolve"), ("HIGH", "submit"), ("CRITICAL", "approve")):
            values = dict(department_id=self.team, severity=severity, complaint_type="OPERATIONAL")
            for missing in (*values, "confirmation"):
                ticket = Complaint(**(values | ({missing: None} if missing in values else {})))
                with self.subTest(op=op, missing=missing), self.assertRaises(Conflict):
                    evidence.check_solution(op, ticket, missing == "confirmation", False, datetime.now(UTC))
