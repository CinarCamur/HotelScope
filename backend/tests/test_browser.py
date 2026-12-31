import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from app.authentication.browser import Browser, Confirmation, Login
from app.authentication.credentials import InvalidCredentials
from app.authentication.passwords import CredentialsUnavailable
from app.authentication.throttle import Limits, Throttle, Throttled


class BrowserTests(unittest.TestCase):
    def test_unsafe_profiles(self):
        for profile, origin in [
            ("production", "http://localhost:5173"), ("production", "https://*"),
            ("loopback", "http://localhost.evil.invalid"), ("loopback", "http://0.0.0.0"),
            ("loopback", "http://user@localhost"), ("loopback", "http://localhost:65536"),
            ("loopback", "http://localhost/"), ("loopback", "http://localhost?"),
            ("loopback", "http://127.0.0.1#test"), ("demo", "https://example.invalid"),
        ]:
            with self.assertRaises(ValueError):
                Browser(origin, profile)
        with patch.dict(os.environ, AUTH_PROFILE="production", AUTH_ORIGIN=""):
            self.assertIsNone(Browser.configured())
        self.assertTrue(Browser("https://example.invalid:4433", "production").secure)
        self.assertFalse(Browser("http://[::1]:5173", "loopback").secure)

    def test_private_representations(self):
        for data in (Login(email="private", password="private"), Confirmation(current_password="private")):
            self.assertNotIn("private", repr(data))
            self.assertNotIn("private", data.model_dump_json(exclude={"email"}))

    def test_cooldown_progression_expiry_and_configuration(self):
        now = 0
        limiter = Throttle(Limits(), lambda: now)
        for wait in (0, 0, 0, 0, 30, 60, 120, 240, 480, 900):
            with self.assertRaises(InvalidCredentials), limiter.attempt("one"):
                raise InvalidCredentials()
            if wait:
                with self.assertRaises(Throttled) as error, limiter.attempt("one"):
                    self.fail()
                self.assertEqual(error.exception.retry_after, wait)
                now += wait
        with limiter.attempt("one"):
            pass
        self.assertFalse(limiter._accounts)
        for config in (dict(initial=0), dict(maximum=999), dict(requests=-1), dict(keys=0)):
            with self.assertRaises(ValueError):
                Limits(**config)

    def test_storage_bounds_and_operational_failure(self):
        now = 0
        limiter = Throttle(Limits(keys=1), lambda: now)
        with self.assertRaises(CredentialsUnavailable), limiter.attempt("one"):
            raise CredentialsUnavailable()
        with self.assertRaises(InvalidCredentials), limiter.attempt("two"):
            raise InvalidCredentials()
        with self.assertRaises(Throttled), limiter.attempt("three"):
            self.fail()
        for _ in range(30):
            limiter.request("peer")
        for peer in ("peer", "another"):
            with self.assertRaises(Throttled):
                limiter.request(peer)
        now = 60
        limiter.request("another")
        now = 900
        with limiter.attempt("three"):
            pass
        self.assertFalse(limiter._addresses or limiter._accounts)

    def test_concurrent_reservations(self):
        limiter = Throttle(Limits())
        barrier = threading.Barrier(12)

        def attempt(_):
            try:
                with limiter.attempt("one"):
                    barrier.wait(timeout=5)
                    raise InvalidCredentials()
            except Throttled:
                barrier.wait(timeout=5)
                return False
            except InvalidCredentials:
                return True

        with ThreadPoolExecutor(max_workers=12) as pool:
            self.assertEqual(sum(pool.map(attempt, range(12))), 5)
        with self.assertRaises(Throttled), limiter.attempt("one"):
            self.fail()
