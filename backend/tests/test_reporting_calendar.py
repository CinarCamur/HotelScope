"""Independent local-date expectations and request validation."""

import unittest
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from app.business.errors import InvalidInput
from app.business.reporting.calendar import windows
from app.business.reporting.contracts import ReportRequest


class CalendarTests(unittest.TestCase):
    def period(self, zone, day):
        request = ReportRequest(hotel_id=uuid4(), period="custom", start=day, end=day, compare=True)
        return windows(request, zone, datetime(2026, 12, 20, tzinfo=UTC))[1]

    def test_short_and_long_days_and_folds(self):
        spring, previous = self.period("America/New_York", "2026-03-08")
        self.assertEqual(spring.start, datetime(2026, 3, 8, 5, tzinfo=UTC))
        self.assertEqual(spring.stop - spring.start, timedelta(hours=23))
        self.assertEqual(previous.stop, spring.start)
        self.assertEqual(previous.stop - previous.start, timedelta(days=1))
        fall, _ = self.period("America/New_York", "2026-11-01")
        self.assertEqual(fall.stop - fall.start, timedelta(hours=25))
        for hour in (5, 6):
            self.assertTrue(fall.contains(datetime(2026, 11, 1, hour, 30, tzinfo=UTC)))
        self.assertFalse(fall.contains(fall.stop))

    def test_missing_midnight_and_skipped_day(self):
        brazil, _ = self.period("America/Sao_Paulo", "2018-11-04")
        self.assertEqual(brazil.start, datetime(2018, 11, 4, 3, tzinfo=UTC))
        samoa, _ = self.period("Pacific/Apia", "2011-12-30")
        self.assertEqual(samoa.start, samoa.stop)

    def test_partial_day_and_equivalent_comparison(self):
        now = datetime(2026, 3, 31, 21, 3, tzinfo=UTC)
        for period, days in (("today", 1), ("last_7", 7), ("last_30", 30)):
            request = ReportRequest(hotel_id=uuid4(), period=period, compare=True)
            _, (current, previous) = windows(request, "Europe/Istanbul", now)
            self.assertTrue(current.contains(now))
            self.assertFalse(current.contains(now + timedelta(microseconds=1)))
            self.assertEqual(current.last_day, date(2026, 4, 1))
            self.assertEqual(current.first_day, date(2026, 4, 2) - timedelta(days=days))
            self.assertEqual(previous.stop, current.start)
            self.assertEqual(previous.stop - previous.start, timedelta(days=days))

    def test_invalid_ranges_and_privilege_inputs(self):
        for options in (dict(start="2025-01-01"), dict(period="custom", start=0, end=0),
                        dict(period="custom", start="2025-02-02", end="2025-02-01"),
                        dict(period="custom"), dict(compare="false"), dict(role="HOTEL_MANAGER"),
                        dict(observed_at=datetime.now(UTC)), dict(sla_state="bad")):
            with self.assertRaises(InvalidInput):
                ReportRequest.parse(dict(hotel_id=uuid4(), **options))
        with self.assertRaises(InvalidInput):
            self.period("UTC", "2027-01-01")
        with self.assertRaises(InvalidInput):
            self.period("Invalid/Zone", "2026-01-01")
