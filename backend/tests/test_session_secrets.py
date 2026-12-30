"""Offline transport and proof boundaries."""

import base64
import hashlib
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from pydantic import SecretStr

from app.authentication import credentials as c
from app.authentication import sessions as s


class SessionSecretTests(unittest.IsolatedAsyncioTestCase):
    def test_random_bytes_and_canonical_digest(self):
        raw = bytes(range(224, 256))
        with patch.object(s.secrets, "token_bytes", return_value=raw) as random:
            secret, digest = s._generate()
            random.assert_called_once_with(32)
        value = secret.get_secret_value()
        self.assertEqual(len(value), 43)
        self.assertTrue(base64.urlsafe_b64encode(raw) == (value + "=").encode())
        self.assertTrue(s._digest(value) == digest == hashlib.sha256(raw).digest())
        self.assertTrue(value not in repr(secret))

    def test_noncanonical_and_non_string_denied(self):
        valid = "A" * 43
        self.assertTrue(s._digest(valid) == hashlib.sha256(bytes(32)).digest())
        for bad in (
            None, "", b"A" * 43, uuid4(), str(uuid4()), bytes(32), "a" * 64,
            valid + "=", valid[:-1], valid + "\n", "a" * 1_000_000,
            *(valid[:-1] + char for char in "BCD+/= \né\ud800"),
        ):
            self.assertIsNone(s._digest(bad))

    async def test_invalid_input_never_opens_transaction(self):
        credentials = Mock(spec=c.CredentialService)
        credentials._sessions = Mock()
        service = s.SessionService(credentials)
        for value in (None, "", bytes(32), "!" * 43, "A" * 42 + "B", uuid4()):
            self.assertIsNone(await service.lookup(value))
            self.assertFalse(await service.touch(value))
            self.assertIsNone(await service.logout(value))
            with self.assertRaises(c.InvalidCredentials):
                await service.logout_all(value, current_password="unused")
            if value is not None:
                with self.assertRaises(c.InvalidCredentials):
                    await service.login(email="unused", password="unused", previous_secret=value)
        credentials._prove.assert_not_called()
        credentials._sessions.begin.assert_not_called()

    def test_short_lived_proof_and_single_use_transport_result(self):
        secret, _ = s._generate()
        subject = uuid4()
        proof = c._LoginProof("hidden@example.invalid", c._Account(subject, secret), SecretStr("hidden"))
        issued = s._IssuedSession(s._SessionIdentity(uuid4(), subject), secret)
        for obj in (proof, proof.account, issued, issued.identity):
            self.assertTrue(secret.get_secret_value() not in repr(obj))
            self.assertNotIn("hidden", repr(obj))
        self.assertTrue(issued.take_secret_for_transport() == secret.get_secret_value())
        with self.assertRaises(RuntimeError):
            issued.take_secret_for_transport()
