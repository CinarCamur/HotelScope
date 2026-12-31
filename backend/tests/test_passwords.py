"""Offline credential boundary regressions. Only synthetic inputs."""

import asyncio
import os
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

from argon2 import PasswordHasher, Type, extract_parameters
from pydantic import SecretStr

from app.authentication import credentials as c
from app.authentication import passwords as p


PASSWORD = "Autumn river ferry 🌊"


class PasswordTests(unittest.IsolatedAsyncioTestCase):
    async def test_hash_parameters_salts_and_proof(self):
        one, two = await asyncio.gather(p.hash_password(PASSWORD), p.hash_password(PASSWORD))
        encoded = one.get_secret_value()
        self.assertNotEqual(encoded.split("$")[4], two.get_secret_value().split("$")[4])
        params = extract_parameters(encoded)
        self.assertEqual((params.type, params.version, params.memory_cost, params.time_cost,
                          params.parallelism, params.salt_len, params.hash_len),
                         (Type.ID, 19, 65536, 3, 1, 16, 32))
        match = await p._verify_password(PASSWORD, one, two)
        self.assertIsNone(match.replacement)
        self.assertIsNone(await p._verify_password(PASSWORD + "!", one, two))

    async def test_length_after_nfc_and_no_truncation(self):
        for length in (15, 128):
            original = "e\u0301" * length
            one = await p.hash_password(original)
            self.assertIsNotNone(await p._verify_password("é" * length, one, one))
            self.assertIsNone(await p._verify_password(original + "!", one, one))
        for invalid in ("é" * 14, "é" * 129, "e\u0301" * 14, "x" * 4096):
            with self.assertRaises(p.PasswordRejected):
                await p.hash_password(invalid)

    async def test_unicode_whitespace_and_case_preserved(self):
        value = " \t旅行 İstanbul 🛎️\n🪴\x00  "
        verifier = await p.hash_password(value)
        self.assertIsNotNone(await p._verify_password(value, verifier, verifier))
        for different in (value.strip(), value.lower(), value.replace("\x00", "")):
            self.assertIsNone(await p._verify_password(different, verifier, verifier))

    async def test_malformed_inputs_rejected_before_native_work(self):
        with patch.object(p, "_work") as work:
            for invalid in (None, b"no", 12, PASSWORD + "\ud800", PASSWORD + "\udfff"):
                with self.assertRaises(p.PasswordRejected) as failure:
                    await p.hash_password(invalid)
                self.assertNotIn(PASSWORD, str(failure.exception))
                self.assertIsNone(await p._verify_password(invalid, None, SecretStr("")))
            work.assert_not_called()

    async def test_local_blocklist_only_for_new_secrets(self):
        for value in ("PasswordPassword", "123456789012345", "HotelScope2026!",
                      "correct horse battery staple", "  HOTELSCOPE PASSWORD  "):
            with self.assertRaises(p.PasswordRejected):
                await p.hash_password(value)
        old = SecretStr(await asyncio.to_thread(p._HASHER.hash, value))
        self.assertIsNotNone(await p._verify_password(value, old, old))
        await p.hash_password("a longer phrase containing HotelScope Password")

    async def test_bad_encodings_only_use_dummy(self):
        dummy = await p.hash_password(PASSWORD)
        encoded = dummy.get_secret_value()
        with patch.object(PasswordHasher, "verify", return_value=True) as verify:
            for bad in (
                None, "", "legacy", "x" * 5000, encoded[:-1], encoded + "\n",
                encoded.replace("id$", "i$"), encoded.replace("19$", "16$"),
                encoded.replace("65536", "9999999999"), encoded.replace("65536", "65537"),
                encoded.replace("t=3", "t=400"), encoded.replace("p=1", "p=8"),
                encoded[:-1] + "B",
            ):
                self.assertIsNone(await p._verify_password(
                    PASSWORD, SecretStr(bad) if bad is not None else None, dummy,
                ))
                self.assertEqual(verify.call_count, 1)
                self.assertTrue(verify.call_args.args == (encoded, PASSWORD))
                verify.reset_mock()

    async def test_sensitive_representations_and_native_error(self):
        verifier = await p.hash_password(PASSWORD)
        for obj in (verifier, c._Account(uuid4(), verifier), p._Match(verifier)):
            self.assertNotIn("$argon2", repr(obj))
            self.assertNotIn(PASSWORD, repr(obj))
        with patch.object(PasswordHasher, "hash", side_effect=RuntimeError(PASSWORD)):
            with self.assertRaises(p.CredentialsUnavailable) as failure:
                await p.hash_password(PASSWORD)
        self.assertIsNone(failure.exception.__context__)
        self.assertNotIn(PASSWORD, repr(failure.exception))

    async def test_bounded_workers_cancellation_and_responsive_loop(self):
        """HS45A-R11. Shutdown waits for cancelled jobs and permits a fresh pool."""
        loop = asyncio.get_running_loop()
        ready = asyncio.Event()
        release = threading.Event()
        lock = threading.Lock()
        entered = 0

        def blocked(*args):
            nonlocal entered
            with lock:
                entered += 1
                if entered == 2:
                    loop.call_soon_threadsafe(ready.set)
            if not release.wait(5):
                raise TimeoutError()
            return "synthetic"

        with patch.object(PasswordHasher, "hash", blocked), patch.object(p, "_verify", blocked):
            draining = None
            jobs = [asyncio.create_task(
                p.hash_password(PASSWORD) if i % 2 else p._verify_password(PASSWORD, None, SecretStr(""))
            ) for i in range(10)]
            try:
                await asyncio.wait_for(ready.wait(), 2)
                jobs[0].cancel()
                jobs[-1].cancel()
                await asyncio.sleep(0)
                with self.assertRaises(p.CredentialsUnavailable):
                    await p.hash_password(PASSWORD)
                self.assertEqual(entered, 2)
                draining = asyncio.create_task(p.drain_workers())
                await asyncio.sleep(0)
                self.assertIsNone(p._POOL)
                self.assertFalse(draining.done())
            finally:
                release.set()
                results = await asyncio.gather(*jobs, return_exceptions=True)
                if draining:
                    await asyncio.wait_for(draining, 5)
            self.assertEqual(sum(isinstance(r, asyncio.CancelledError) for r in results), 2)
            self.assertEqual(sum(isinstance(r, Exception) for r in results), 0)
            self.assertEqual(entered, 10)
        self.assertIsNone(p._POOL)
        self.assertTrue(p._supported((await p.hash_password(PASSWORD)).get_secret_value()))

    def test_identifier_syntax_without_provider_rewrites(self):
        address = "İnfo.Desk+alias@Example.invalid"
        self.assertEqual(c.normalize_email(f" \t{address}\n"), address)
        maximum = "a" * 64 + "@" + ("b" * 62 + ".") * 2 + "c" * 63
        self.assertEqual(len(c.normalize_email(maximum)), 254)
        for bad in (None, "a@b", "a@-b.example", "a..b@example.invalid", "a@a@b.net",
                    "a b@example.invalid", "@example.invalid", "x\ud800@a.net", "x@a.\x00",
                    maximum.replace("@", "@x"), " a@b..net", "x@foo_bar.net"):
            with self.assertRaises(c.InvalidCredentials):
                c.normalize_email(bad)

    async def test_missing_or_shared_auth_secret_fails_closed(self):
        for password in ("", "shared"):
            with patch.dict(os.environ, POSTGRES_PASSWORD="shared", AUTH_PASSWORD=password):
                with self.assertRaises(p.CredentialsUnavailable):
                    async with c.credential_service():
                        self.fail("Unexpected fallback")
