"""Shared password proof. Public verification returns only a point-in-time UUID."""

import logging
import os
import re
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import wraps
from uuid import UUID, uuid4

from pydantic import SecretStr
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .passwords import CredentialsUnavailable, PasswordRejected, _dummy_verifier, _verify_password


@dataclass(frozen=True, slots=True)
class VerifiedCredential:
    user_id: UUID


class InvalidCredentials(Exception):
    def __init__(self):
        super().__init__("Invalid credentials")


@dataclass(frozen=True, slots=True)
class _Account:
    user_id: UUID
    verifier: SecretStr = field(repr=False)
    generation: int = field(default=0, repr=False)


@dataclass(frozen=True, slots=True, repr=False)
class _LoginProof:
    address: str
    account: _Account
    replacement: SecretStr | None

    async def rehash(self, session: AsyncSession, request: UUID) -> _Account:
        if self.replacement is None:
            return self.account
        changed = await session.scalar(text("""
            SELECT public.auth_rehash(:subject, :expected, :replacement, :request)
        """), {
            "subject": self.account.user_id,
            "expected": self.account.verifier.get_secret_value(),
            "replacement": self.replacement.get_secret_value(),
            "request": request,
        })
        if changed is not True:
            raise InvalidCredentials()
        return _Account(self.account.user_id, self.replacement, self.account.generation)


def _credential_errors[**P, T](operation: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    """Translate outside the exception handler to discard native exception context."""
    @wraps(operation)
    async def protected(*args: P.args, **kwargs: P.kwargs) -> T:
        # Bind the original signature before handling operational failures.
        attempt = operation(*args, **kwargs)
        del args, kwargs
        try:
            return await attempt
        except InvalidCredentials:
            failure = InvalidCredentials()
        except PasswordRejected:
            failure = PasswordRejected()
        except Exception:
            failure = CredentialsUnavailable()
        del attempt
        raise failure

    return protected


def normalize_email(email: str) -> str:
    """Trim only. Leave case comparison to PostgreSQL lower() on both operands."""
    if type(email) is not str or len(email) > 1024:
        raise InvalidCredentials()
    email = email.strip()
    local, _, domain = email.partition("@")
    labels = domain.split(".")
    if (
        len(email) > 254
        or not 1 <= len(local) <= 64
        or not all(re.fullmatch(r"[\w!#$%&'*+/=?^}|{~\x60-]+", part) for part in local.split("."))
        or len(labels) < 2
        or any(
            not 1 <= len(label) <= 63 or label.startswith("-") or label.endswith("-")
            or not all(c.isalnum() or c == "-" for c in label)
            for label in labels
        )
    ):
        raise InvalidCredentials()
    return email


def _account(row) -> _Account | None:
    if row is None or row[0].version != 4 or not row[1]:
        return None
    return _Account(row[0], SecretStr(row[1]), row[2] if len(row) == 3 else 0)


async def _lookup(session: AsyncSession, email: str) -> _Account | None:
    return _account((await session.execute(text("""
        SELECT user_id, CASE WHEN octet_length(verifier) <= 128 THEN verifier END, generation
        FROM public.auth_lookup_versioned(CAST(:email AS text))
    """), {"email": email})).one_or_none())


class CredentialService:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], dummy: SecretStr):
        self._sessions = sessions
        self._dummy = dummy

    async def _prove(self, email: str, password: str) -> _LoginProof:
        address = normalize_email(email)
        async with self._sessions.begin() as session:
            account = await _lookup(session, address)

        # No connection or lock held during either expensive operation.
        match = await _verify_password(password, account.verifier if account else None, self._dummy)
        if not account or not match:
            raise InvalidCredentials()
        return _LoginProof(address, account, match.replacement)

    @_credential_errors
    async def verify(self, *, email: str, password: str) -> VerifiedCredential:
        proof = await self._prove(email, password)

        async with self._sessions.begin() as session:
            expected = await proof.rehash(session, uuid4())
            # A successful rehash holds the user lock. Recheck the login
            # identifier too, rolling back both write and event on mismatch.
            if await _lookup(session, proof.address) != expected:
                raise InvalidCredentials()
        return VerifiedCredential(expected.user_id)


def _engine():
    password = os.getenv("AUTH_PASSWORD")
    if not password or password == os.getenv("POSTGRES_PASSWORD"):
        raise CredentialsUnavailable()
    url = URL.create(
        "postgresql+psycopg", username="hotelscope_auth", password=password,
        host=os.environ["POSTGRES_HOST"], database=os.environ["POSTGRES_DB"],
    )
    # hide_parameters protects binds. Suppress DEBUG result rows independently.
    logging.getLogger("sqlalchemy.engine.Engine.credentials").setLevel(logging.WARNING)
    return create_async_engine(
        url, hide_parameters=True, logging_name="credentials", isolation_level="READ COMMITTED",
        pool_size=2, max_overflow=0, pool_timeout=2, pool_pre_ping=True,
        connect_args={
            "connect_timeout": 3, "require_auth": "scram-sha-256",
            "options": "-c statement_timeout=3000 -c lock_timeout=1500",
        },
    )


@asynccontextmanager
async def credential_service():
    """Open once per application lifespan, independently of business and health."""
    try:
        engine = _engine()
    except Exception:
        engine = None
    if engine is None:
        raise CredentialsUnavailable()
    try:
        sessions = async_sessionmaker(engine, autobegin=False)
        yield CredentialService(sessions, await _dummy_verifier())
    finally:
        await engine.dispose()
