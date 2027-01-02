"""Persistent global sessions. Only the trusted transport adapter handles bearer strings."""

import base64
import hashlib
import re
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID, uuid4

from pydantic import SecretStr
from sqlalchemy import text

from .credentials import (
    CredentialService, InvalidCredentials, _account, _credential_errors, credential_service,
)
from .passwords import CredentialsUnavailable, PasswordRejected, _normalize, _supported, _verify_password, hash_password


def _generate() -> tuple[SecretStr, bytes]:
    raw = secrets.token_bytes(32)
    encoded = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    return SecretStr(encoded), hashlib.sha256(raw).digest()


def _digest(secret: str | None) -> bytes | None:
    if type(secret) is not str or len(secret) != 43 or not re.fullmatch("[A-Za-z0-9_-]+", secret):
        return None
    padded = secret.encode("ascii") + b"="
    raw = base64.urlsafe_b64decode(padded)
    # Reject aliases with nonzero unused bits in the final character.
    if base64.urlsafe_b64encode(raw) != padded:
        return None
    return hashlib.sha256(raw).digest()


@dataclass(frozen=True, slots=True, repr=False)
class _SessionIdentity:
    """Request-local IdentityProvider. Keep the binding internal for business rechecks."""

    _session_id: UUID
    _user_id: UUID

    def current_user_id(self) -> UUID:
        return self._user_id


class _IssuedSession:
    __slots__ = ("identity", "_secret")

    def __init__(self, identity: _SessionIdentity, secret: SecretStr):
        self.identity = identity
        self._secret: SecretStr | None = secret

    def take_secret_for_transport(self) -> str:
        """Consume once at the trusted adapter boundary. Never serialize this result."""
        if self._secret is None:
            raise RuntimeError("Session secret already consumed")
        secret, self._secret = self._secret, None
        return secret.get_secret_value()


class SessionService:
    def __init__(self, credentials: CredentialService):
        self._credentials = credentials
        self._sessions = credentials._sessions

    @_credential_errors
    async def login_identifier(self, email: str) -> str:
        """Match uq_users_email_ci exactly, including database locale, before hashing."""
        async with self._sessions.begin() as session:
            return await session.scalar(text("SELECT lower(CAST(:email AS text))"), {"email": email})

    @_credential_errors
    async def login(
        self, *, email: str, password: str, previous_secret: str | None = None,
    ) -> _IssuedSession:
        previous = _digest(previous_secret)
        if previous_secret is not None and previous is None:
            raise InvalidCredentials()
        proof = await self._credentials._prove(email, password)
        secret, digest = _generate()
        request = uuid4()
        async with self._sessions.begin() as session:
            # Issue first to lock both identities in database order. Never retry.
            ref = await session.scalar(text("""
                SELECT public.auth_session_issue_checked(
                    :subject, :address, :expected, :digest, :previous, :request, :generation
                )
            """), {
                "subject": proof.account.user_id, "generation": proof.account.generation,
                "address": proof.address,
                "expected": proof.account.verifier.get_secret_value(),
                "digest": digest, "previous": previous, "request": request,
            })
            if ref is None or ref.version != 4:
                raise InvalidCredentials()
            await proof.rehash(session, request)
        return _IssuedSession(_SessionIdentity(ref, proof.account.user_id), secret)

    @_credential_errors
    async def lookup(self, secret: str | None) -> _SessionIdentity | None:
        """Passive restoration only. Neither renew activity nor infer hotel access."""
        digest = _digest(secret)
        if digest is None:
            return None
        async with self._sessions.begin() as session:
            row = (await session.execute(text("""
                SELECT session_id, user_id FROM public.auth_session_lookup(:digest)
            """), {"digest": digest})).one_or_none()
        if row is None or row.session_id.version != 4 or row.user_id.version != 4:
            return None
        return _SessionIdentity(row.session_id, row.user_id)

    @_credential_errors
    async def touch(self, secret: str | None) -> bool:
        """Call only after meaningful authorized interaction, outside business locks."""
        digest = _digest(secret)
        if digest is None:
            return False
        async with self._sessions.begin() as session:
            renewed = await session.scalar(
                text("SELECT public.auth_session_touch(:digest)"), {"digest": digest},
            )
        return renewed is True

    @_credential_errors
    async def logout(self, secret: str | None) -> None:
        """Intentionally indistinguishable for live and already absent sessions."""
        digest = _digest(secret)
        if digest is None:
            return
        async with self._sessions.begin() as session:
            revoked = await session.scalar(
                text("SELECT public.auth_session_logout(:digest, :request)"),
                {"digest": digest, "request": uuid4()},
            )
            if type(revoked) is not bool:
                raise CredentialsUnavailable()

    @_credential_errors
    async def redeem(self, *, purpose: str, code: str, new_password: str) -> None:
        digest = _digest(code)
        if digest is None or purpose not in ("ACTIVATION", "PASSWORD_RESET"):
            raise InvalidCredentials()
        params = {"digest": digest, "purpose": purpose}
        compromised = None
        async with self._sessions.begin() as session:
            proof = await session.scalar(text("SELECT public.auth_code_proof(:digest,:purpose)"), params)
            if proof is None and purpose == "PASSWORD_RESET":
                row = (await session.execute(text("""
                    SELECT proof, verifier FROM public.auth_replacement_credential(:digest)
                """), {"digest": digest})).one_or_none()
                if row and _supported(row.verifier):
                    params["purpose"] = "SUSPENDED_RESET"
                    proof, compromised = row.proof, SecretStr(row.verifier)
        if proof is None:
            raise InvalidCredentials()
        replacement = await hash_password(new_password)
        # A new salt alone cannot establish a different password. The proof
        # rechecked under lock binds the exact verifier compared here.
        if compromised and await _verify_password(
            new_password, compromised, self._credentials._dummy, upgrade=False,
        ):
            raise PasswordRejected()
        async with self._sessions.begin() as session:
            redeemed = await session.scalar(text("""
                SELECT public.auth_code_redeem(:digest,:purpose,:proof,:replacement,:request)
            """), params | {
                "proof": proof, "replacement": replacement.get_secret_value(), "request": uuid4(),
            })
            if redeemed is not True:
                raise InvalidCredentials()

    async def _confirm(self, secret: str | None, current_password: str):
        digest = _digest(secret)
        if digest is None:
            raise InvalidCredentials()
        async with self._sessions.begin() as session:
            account = _account((await session.execute(text("""
                SELECT user_id, CASE WHEN octet_length(verifier) <= 128 THEN verifier END
                FROM public.auth_session_credential(:digest)
            """), {"digest": digest})).one_or_none())

        if not account or not await _verify_password(
            current_password, account.verifier, self._credentials._dummy, upgrade=False,
        ):
            raise InvalidCredentials()
        return digest, account

    @_credential_errors
    async def logout_all(self, secret: str | None, *, current_password: str) -> None:
        digest, account = await self._confirm(secret, current_password)
        async with self._sessions.begin() as session:
            revoked = await session.scalar(text("""
                SELECT public.auth_session_logout_all(:digest, :subject, :expected, :request)
            """), {
                "digest": digest, "subject": account.user_id,
                "expected": account.verifier.get_secret_value(), "request": uuid4(),
            })
            if revoked is not True:
                raise InvalidCredentials()

    @_credential_errors
    async def change_password(
        self, secret: str | None, *, current_password: str, new_password: str,
    ) -> None:
        digest, account = await self._confirm(secret, current_password)
        if _normalize(current_password) == _normalize(new_password):
            raise PasswordRejected()
        replacement = await hash_password(new_password)
        async with self._sessions.begin() as session:
            changed = await session.scalar(text("""
                SELECT public.auth_password_change(:digest, :subject, :expected, :replacement, :request)
            """), {
                "digest": digest, "subject": account.user_id,
                "expected": account.verifier.get_secret_value(),
                "replacement": replacement.get_secret_value(), "request": uuid4(),
            })
            if changed is not True:
                raise InvalidCredentials()


@asynccontextmanager
async def session_service():
    """Open once per application lifespan, or share an existing CredentialService."""
    async with credential_service() as credentials:
        yield SessionService(credentials)
