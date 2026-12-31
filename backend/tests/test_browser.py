import asyncio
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
        """HS45A-R08. A configured origin must match the canonical browser authority."""
        for profile, origin in [
            ("production", "http://localhost:5173"), ("production", "https://*"),
            ("loopback", "http://localhost.evil.invalid"), ("loopback", "http://0.0.0.0"),
            ("loopback", "http://user@localhost"), ("loopback", "http://localhost:65536"),
            ("loopback", "http://localhost/"), ("loopback", "http://localhost?"),
            ("loopback", "http://127.0.0.1#test"), ("demo", "https://example.invalid"),
            ("loopback", "http://localhost:80"), ("production", "https://example.invalid:443"),
            ("loopback", "http://[::1]:80"), ("loopback", "http://localhost:05173"),
            ("production", "https://Example.invalid"),
        ]:
            with self.assertRaises(ValueError):
                Browser(origin, profile)
        with patch.dict(os.environ, AUTH_PROFILE="production", AUTH_ORIGIN=""):
            self.assertIsNone(Browser.configured())
        self.assertTrue(Browser("https://example.invalid:4433", "production").secure)
        self.assertTrue(Browser("https://example.invalid", "production").secure)
        self.assertFalse(Browser("http://localhost", "loopback").secure)
        self.assertFalse(Browser("http://127.0.0.1:5173", "loopback").secure)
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

    def test_mixed_reservations_and_expired_refund(self):
        """HS45A-R07. Finish a success before the other three in-flight attempts."""
        now = 0
        limiter = Throttle(Limits(failures=4, requests=4, keys=1), lambda: now)
        admitted = threading.Barrier(5, timeout=5)
        release = threading.Event()

        def attempt(error):
            limiter.request("peer")
            with limiter.attempt("one"):
                admitted.wait()
                if error:
                    if not release.wait(5):
                        raise TimeoutError()
                    raise error()

        errors = (InvalidCredentials, CredentialsUnavailable, asyncio.CancelledError)
        with ThreadPoolExecutor(max_workers=4) as pool:
            success, *others = [pool.submit(attempt, error) for error in (None, *errors)]
            try:
                admitted.wait()
                success.result(timeout=5)
                with self.assertRaises(Throttled):
                    limiter.request("peer")
                row, = limiter._accounts.values()
                self.assertEqual(row.pending, 3)
            finally:
                release.set()
            for job, error in zip(others, errors, strict=True):
                with self.assertRaises(error):
                    job.result(timeout=5)
        self.assertEqual((row.pending, len(row.failures)), (0, 1))
        with limiter.attempt("one"):
            pass
        self.assertFalse(limiter._accounts)
        now = 60
        old = limiter.request("peer")
        now = 120
        fresh = limiter.request("peer")
        limiter.discard_request("peer", old)
        with self.assertRaises(Throttled):
            limiter.request("other")
        limiter.discard_request("peer", fresh)
        self.assertFalse(limiter._addresses)
