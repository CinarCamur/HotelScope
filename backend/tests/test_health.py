import asyncio
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.main import app, engine


class HealthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Keep the pooled async connections on one event loop for this suite.
        cls.client = cls.enterClassContext(TestClient(app))

    def assert_unavailable(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"backend": "ok", "database": "unavailable"})

    def test_live_database(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"backend": "ok", "database": "ok"})

    @patch("app.main.engine")
    def test_database_failure_is_reported_without_connection_details(self, mock_engine):
        mock_engine.connect.side_effect = OperationalError(None, None, Exception("private details"))
        self.assert_unavailable()

    def test_database_cancels_slow_query_and_recovers(self):
        with patch("app.main.HEALTH_QUERY", text("SELECT pg_sleep(8)")):
            start = time.monotonic()
            self.assert_unavailable()
            self.assertLess(time.monotonic() - start, 3)
        self.assertEqual(self.client.get("/health").status_code, 200)

    @patch("app.main.HEALTH_TIMEOUT", 0.1)
    @patch("app.main.engine")
    def test_total_deadline_bounds_a_stalled_connection(self, mock_engine):
        async def stalled():
            await asyncio.sleep(5)

        mock_engine.connect.return_value.__aenter__.side_effect = stalled
        start = time.monotonic()
        self.assert_unavailable()
        self.assertLess(time.monotonic() - start, 2)

    def test_application_cannot_change_schema_or_administer_database(self):
        async def privileges():
            async with engine.connect() as connection:
                return (await connection.execute(text("""
                    SELECT current_user, rolsuper, rolcreatedb, rolcreaterole,
                           has_schema_privilege('public', 'CREATE'),
                           has_database_privilege(current_database(), 'CREATE'),
                           has_database_privilege(current_database(), 'TEMP')
                    FROM pg_roles WHERE rolname = current_user
                """))).one()

        self.assertEqual(
            tuple(self.client.portal.call(privileges)),
            ("hotelscope_app", False, False, False, False, False, False),
        )
