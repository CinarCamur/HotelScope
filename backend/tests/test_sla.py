"""Pure timeline replay, with microsecond boundary checks and no process clock."""

import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.business.classification import evidence
from app.business.sla import calculate
from app.business.sla_alerts import thresholds

C = datetime(2026, 1, 5, 10, tzinfo=UTC)
MIN = timedelta(minutes=1)
TICK = timedelta(microseconds=1)


def terms(response=10, budget=60, severity="HIGH", kind="OPERATIONAL"):
    return dict(severity=severity, complaint_type=kind, sla_policy_id=uuid4() if budget else None,
                response_due_at=C + response * MIN if response else None,
                due_at=C + budget * MIN if budget else None)


class Ledger:
    def __init__(self, **initial):
        self.snapshot = initial or terms()
        self.status = self.first = self.resolved = self.proposal = None
        self.rows = []
        self.move(0, "OPEN")

    def add(self, minute, kind, **fields):
        event = SimpleNamespace(**(dict(
            id=uuid4(), event_type=kind, created_at=C + MIN * minute, event_number=len(self.rows) + 1,
            previous_status=None, new_status=None, submission_event_id=None, decision=None,
            evidence_version=2, role="HOTEL_MANAGER",
        ) | fields))
        self.rows.append(event)
        return event

    def move(self, minute, status, decision=None):
        event = self.add(minute, "STATUS", previous_status=self.status, new_status=status,
                         decision=decision, submission_event_id=self.proposal if decision else None)
        self.status = status
        if status == "PENDING_APPROVAL":
            self.proposal = event.id
        if status == "IN_PROGRESS" and self.first is None:
            self.first = event.created_at
        self.resolved = event.created_at if status == "RESOLVED" else None

    def assess(self, minute, **new):
        event = self.add(minute, "CORRECTION", previous_values=evidence(self.snapshot),
                         new_values=evidence(new))
        self.snapshot = new
        return event

    def result(self, minute, delta=timedelta()):
        ticket = SimpleNamespace(created_at=C, status=self.status, first_response_at=self.first,
                                 resolved_at=self.resolved, **self.snapshot)
        return calculate(ticket, self.rows, C + minute * MIN + delta)

    def view(self, minute, delta=timedelta()):
        return self.result(minute, delta).timing


def improvement():
    return Ledger(**terms(None, None, "CRITICAL", "IMPROVEMENT"))


class TimeTests(unittest.TestCase):
    def test_exact_boundaries(self):
        for delta in (-TICK, timedelta(), TICK):
            case = Ledger()
            self.assertEqual(case.view(10, delta).response.ever_breached, delta > timedelta())
            self.assertEqual(case.view(60, delta).resolution.ever_breached, delta > timedelta())
            case.move(10, "IN_PROGRESS")
            case.rows[-1].created_at += delta
            case.first += delta
            case.move(60, "RESOLVED")
            case.rows[-1].created_at += delta
            case.resolved += delta
            view = case.view(61)
            expected = "LATE" if delta > timedelta() else "ON_TIME"
            self.assertEqual((view.response.outcome, view.resolution.outcome), (expected, expected))
            self.assertEqual(view.resolution.remaining, -delta)

    def test_repeated_approval_and_historical_evaluation(self):
        case = Ledger()
        case.move(8, "IN_PROGRESS")
        case.move(40, "PENDING_APPROVAL")
        case.move(90, "IN_PROGRESS", "REJECT")
        case.move(100, "PENDING_APPROVAL")
        case.move(105, "RESOLVED", "APPROVE")
        pending = case.view(89)
        self.assertEqual(pending.approval, MIN * 49)
        self.assertEqual(pending.resolution.outcome, "PAUSED")
        self.assertIsNone(pending.resolution.effective_due_at)
        self.assertEqual(case.view(90).resolution.effective_due_at, C + MIN * 110)
        done = case.view(105)
        self.assertEqual((done.staff, done.approval, done.first_response), (50 * MIN, 55 * MIN, 8 * MIN))
        self.assertEqual(done.closure_durations, (105 * MIN,))

    def test_withdraw_cancel_reopen_and_conservation(self):
        case = Ledger()
        case.move(4, "IN_PROGRESS")
        case.move(20, "PENDING_APPROVAL")
        case.move(30, "IN_PROGRESS", "WITHDRAW")
        case.move(40, "CANCELLED")
        case.move(100, "OPEN")
        case.move(105, "IN_PROGRESS")
        case.move(110, "PENDING_APPROVAL")
        case.move(120, "RESOLVED", "APPROVE")
        case.move(180, "REOPENED")
        case.move(185, "IN_PROGRESS")
        case.move(205, "PENDING_APPROVAL")
        case.move(215, "RESOLVED", "APPROVE")
        case.move(225, "REOPENED")
        self.assertEqual(case.view(120).staff, 40 * MIN)
        view = case.view(215)
        self.assertEqual((view.staff, view.approval, view.cancelled, view.closed),
                         (65 * MIN, 30 * MIN, 60 * MIN, 60 * MIN))
        self.assertEqual(view.closure_durations, (120 * MIN, 215 * MIN))
        self.assertEqual(view.resolution.remaining, -5 * MIN)
        self.assertTrue(view.resolution.ever_breached)
        for i in range(226):
            view = case.view(i)
            self.assertEqual(view.staff + view.approval + view.closed + view.cancelled, view.elapsed)
            self.assertEqual(view.excluded + view.staff, view.elapsed)
        self.assertEqual(case.view(225).closed, 70 * MIN)
        self.assertEqual(case.view(225).first_response, 4 * MIN)

    def test_pre_response_cancellation_and_same_time_assignments(self):
        case = Ledger()
        case.move(3, "CANCELLED")
        case.move(63, "OPEN")
        case.add(63, "ASSIGNMENT")
        case.add(63, "ASSIGNMENT")
        case.move(69, "IN_PROGRESS")
        case.move(69, "CANCELLED")
        case.move(80, "OPEN")
        self.assertEqual(case.view(63).response.effective_due_at, C + 70 * MIN)
        view = case.view(90)
        self.assertEqual(view.response_excluded, MIN * 60)
        self.assertEqual(view.first_response, MIN * 9)
        self.assertEqual(view.response.outcome, "ON_TIME")

    def test_late_triage_and_response_score_frozen(self):
        case = Ledger(**terms(None, None, None, None))
        case.move(12, "IN_PROGRESS")
        case.assess(65, **terms())
        case.assess(70, **terms(30, 180))
        self.assertEqual(case.view(64).response.outcome, "UNMEASURED")
        self.assertEqual(case.view(65).response.remaining, -2 * MIN)
        self.assertEqual(case.view(65).resolution.remaining, -5 * MIN)
        view = case.view(70)
        self.assertEqual(view.response.outcome, "LATE")
        self.assertTrue(view.resolution.ever_breached)
        self.assertEqual(view.resolution.remaining, 110 * MIN)

    def test_tightening_after_response_does_not_rescore(self):
        case = Ledger()
        case.move(8, "IN_PROGRESS")
        case.assess(12, **terms(5, 10))
        case.assess(12, **terms(None, None))
        view = case.view(13)
        self.assertFalse(view.response.ever_breached)
        self.assertEqual(view.resolution.outcome, "UNMEASURED")
        self.assertTrue(view.resolution.ever_breached)

    def test_legacy_preserves_severity_only_terms(self):
        case = Ledger(**terms(kind=None))
        case.rows[0].evidence_version = 1
        change = case.assess(62, **terms(30, 180, kind=None))
        change.evidence_version = 1
        for fields in (change.previous_values, change.new_values):
            del fields["complaint_type"]
        self.assertEqual(case.view(60).resolution.remaining, timedelta())
        self.assertTrue(case.view(62).resolution.ever_breached)
        self.assertTrue(case.view(62).response.ever_breached)

    def test_unavailable_incomplete_backwards_or_corrupt_history(self):
        case = Ledger()
        case.move(5, "IN_PROGRESS")
        case.rows[-1].event_number = 3
        self.assertIsNone(case.view(6))
        case.rows[-1].event_number = 2
        case.rows[-1].created_at = C - TICK
        self.assertIsNone(case.view(6))
        case.rows[-1].created_at = case.first
        case.assess(7, **terms(20, 120)).new_values["due_at"] = None
        self.assertIsNone(case.view(10))
        case.rows.clear()
        self.assertIsNone(case.view(10))

    def test_dst_transitions_in_both_directions(self):
        zone = ZoneInfo("America/New_York")
        for month, day, hour in ((3, 8, 1), (11, 1, 1)):
            start = datetime(2026, month, day, hour, 30, tzinfo=zone)
            end = (start.astimezone(UTC) + 60 * MIN).astimezone(zone)
            case = Ledger()
            case.rows[0].created_at = start
            ticket = SimpleNamespace(created_at=start, status="OPEN", first_response_at=None,
                                     resolved_at=None, **terms(None, None))
            self.assertEqual(calculate(ticket, case.rows, end).timing.staff, 60 * MIN)
            with self.assertRaises(ValueError):
                calculate(ticket, case.rows, end.replace(tzinfo=None))

    def test_r16_completed_local_snapshots_equal_utc_in_both_folds(self):
        zone = ZoneInfo("America/New_York")
        for fold in (0, 1):
            local = datetime(2026, 11, 1, 1, 30, 0, 123456, tzinfo=zone, fold=fold)
            first = local.astimezone(UTC)
            end = first + TICK
            created = first - MIN
            case = Ledger(**terms(None, None, "LOW"))
            case.move(1, "IN_PROGRESS")
            case.move(2, "RESOLVED")
            for event, at in zip(case.rows, (created, first, end)):
                event.created_at = at.astimezone(zone)
            ticket = SimpleNamespace(created_at=created, status="RESOLVED", first_response_at=first,
                                     resolved_at=end, **case.snapshot)
            expected = calculate(ticket, case.rows, end).timing
            self.assertEqual((expected.first_response, expected.staff), (MIN, MIN + TICK))
            ticket.first_response_at, ticket.resolved_at = local, end.astimezone(zone)
            self.assertEqual(calculate(ticket, case.rows, ticket.resolved_at).timing, expected)
            ticket.first_response_at = local.replace(fold=1 - fold)
            self.assertIsNone(calculate(ticket, case.rows, end).timing)

    def test_r17_replay_validates_future_decision_reference_and_snapshot(self):
        case = Ledger()
        case.move(1, "IN_PROGRESS")
        case.move(2, "PENDING_APPROVAL")
        case.move(4, "RESOLVED", "APPROVE")
        self.assertEqual(case.view(3).approval, MIN)
        case.rows[-1].submission_event_id = uuid4()
        self.assertIsNone(case.view(3))
        case.rows[-1].submission_event_id = case.proposal
        case.resolved += TICK
        self.assertIsNone(case.view(3))

    def test_provisional_credit_loss_and_alternate_mitigation(self):
        for decision in ("WITHDRAW", "REJECT"):
            for interim in (False, True):
                case = improvement()
                case.move(4, "IN_PROGRESS")
                case.add(480, "FINAL_DEADLINE", final_due_at=C + MIN * 4440)
                if interim:
                    case.add(480, "ACTION_PLAN")
                case.move(1430, "PENDING_APPROVAL")
                case.move(1500, "IN_PROGRESS", decision)
                case.move(1600, "PENDING_APPROVAL")
                case.move(4430, "RESOLVED", "APPROVE")
                pending = case.view(1440).critical
                self.assertEqual(pending.action_outcome, "CONFIRMED" if interim else "PROVISIONAL")
                self.assertEqual(case.view(1500).critical.action_missed, not interim)
                closed = case.view(4430).critical
                self.assertEqual(closed.final_outcome, "ON_TIME")
                self.assertEqual(closed.action_outcome, "CONFIRMED" if interim else "LATE")

    def test_exact_action_and_final_deadlines(self):
        for delta in (-TICK, timedelta(), TICK):
            case = improvement()
            case.move(5, "IN_PROGRESS")
            case.add(30, "FINAL_DEADLINE", final_due_at=C + MIN * 1500)
            case.move(1440, "PENDING_APPROVAL")
            case.rows[-1].created_at += delta
            case.move(1500, "RESOLVED", "APPROVE")
            case.rows[-1].created_at += delta
            case.resolved += delta
            view = case.view(1501).critical
            self.assertEqual(view.action_missed, delta > timedelta())
            self.assertEqual(view.final_ever_breached, delta > timedelta())

    def test_reclassification_reentry_and_late_revision(self):
        case = improvement()
        case.move(6, "IN_PROGRESS")
        case.assess(7, **terms(30, 180))
        case.assess(8, **terms(5, 1440, "CRITICAL", "IMPROVEMENT"))
        self.assertEqual(case.result(8).critical_id, case.rows[0].id)
        self.assertEqual(case.view(7).critical.response.outcome, "LATE")
        self.assertEqual(case.view(8).resolution.outcome, "NOT_APPLICABLE")
        self.assertFalse(case.view(1440, -TICK).critical.deadline_missing)
        self.assertTrue(case.view(1440).critical.deadline_missing)
        case.add(1620, "FINAL_DEADLINE", final_due_at=C + MIN * 1700)
        case.add(1701, "FINAL_DEADLINE", final_due_at=C + MIN * 1800)
        view = case.view(1702).critical
        self.assertTrue(view.establishment_late)
        self.assertTrue(view.final_ever_breached)
        self.assertEqual(view.original_outcome, "OVERDUE")
        self.assertEqual(view.final_outcome, "OPEN")

    def test_threshold_boundaries_fallback_and_exact_completion(self):
        for level in (75, 90, 100, 150):
            for offset in (-TICK, timedelta(), TICK):
                levels = thresholds(level * MIN + offset, 100 * MIN, {1}, {2}, {3})
                self.assertEqual(level in levels.values(), offset >= timedelta())
        self.assertEqual(thresholds(100 * MIN, 100 * MIN, {1}, {2}, {3}, completing=True),
                         {1: 75, 2: 90})
        self.assertEqual(thresholds(150 * MIN, 100 * MIN, set(), set(), {3}), {3: 150})
        self.assertEqual(thresholds(50 * MIN, 100 * MIN, {1}, {2}, {3}), {})
