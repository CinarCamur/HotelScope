"""Local password policy and bounded Argon2id work shared by all callers."""

import asyncio
import re
import secrets
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from threading import BoundedSemaphore, Lock

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from pydantic import SecretStr


class CredentialsUnavailable(Exception):
    def __init__(self):
        super().__init__("Credential service unavailable")


class PasswordRejected(ValueError):
    def __init__(self):
        super().__init__("Password does not meet policy")


_HASHER = PasswordHasher(
    memory_cost=65536, time_cost=3, parallelism=1, salt_len=16, hash_len=32, type=Type.ID,
)
# Process-wide. Bound submitted work too, even if callers disconnect.
_POOL: ThreadPoolExecutor | None = None
_POOL_LOCK = Lock()
_CAPACITY = BoundedSemaphore(10)

# v1 synthetic demo list. Whole-password matches only, never substring bans.
_BLOCKED = frozenset({
    "correct horse battery staple", "correcthorsebatterystaple",
    "this is a password", "thisismypassword", "iloveyouforever",
    "letmeinletmeinletmein", "qwertyuiopasdfghjkl", "qwertyuiop123456",
    "1234567890qwerty", "passwordpassword", "passwordpassword!",
    "password1234567", "password12345678", "password123456789",
    "password1234567890", "p@ssw0rdp@ssw0rd", "welcome123456789",
    "hotelscope password", "hotelscopepassword", "hotelscopepassword!",
    "hotelscopeadmin", "hotelscope admin", "hotelscope12345",
    "hotelscope123456", "hotelscope123456789",
} | {
    char * length
    for char in "0123456789a"
    for length in range(15, 129)
} | {
    stem + year + suffix
    for stem in ("hotelscope", "hotelscope!", "password", "welcome")
    for year in map(str, range(2020, 2036))
    for suffix in ("", "!", "!!", "123", "123!")
} | {
    (sequence * 13)[:length]
    for sequence in ("1234567890", "0123456789", "qwertyuiop", "abcdefghijklmnopqrstuvwxyz")
    for length in range(15, 129)
})


def _normalize(value: str) -> str | None:
    # Unicode canonical decomposition expands one code point to at most four.
    if type(value) is not str or len(value) > 512:
        return None
    try:
        value.encode("utf-8")
    except UnicodeError:
        return None
    value = unicodedata.normalize("NFC", value)
    return value if 15 <= len(value) <= 128 else None


def _supported(verifier: str) -> bool:
    # Canonical unpadded base64 including zero trailing bits, 16 and 32 bytes.
    if len(verifier) > 128:
        return False
    match = re.fullmatch(
        r"\$argon2id\$v=19\$m=([1-9][0-9]{4}),t=[23],p=1\$"
        r"[A-Za-z0-9+/]{21}[AQgw]\$[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]",
        verifier,
    )
    return bool(match and 19456 <= int(match[1]) <= 65536)


async def drain_workers():
    global _POOL
    with _POOL_LOCK:
        pool, _POOL = _POOL, None
    if pool:
        await asyncio.to_thread(pool.shutdown)


async def _work(function, *args):
    global _POOL
    if not _CAPACITY.acquire(blocking=False):
        raise CredentialsUnavailable()
    try:
        with _POOL_LOCK:
            if _POOL is None:
                _POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="argon2")
            job = _POOL.submit(function, *args)
    except Exception:
        _CAPACITY.release()
    else:
        job.add_done_callback(lambda _: _CAPACITY.release())
        # A cancelled waiter cannot free a queued slot before a worker
        # actually drains it. Observe late failures without logging secrets.
        future = asyncio.wrap_future(job)
        future.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        try:
            return await asyncio.shield(future)
        except Exception:
            pass
    # Raise outside except so even __context__ has no native error detail.
    raise CredentialsUnavailable()


def _hash(value: str) -> SecretStr:
    return SecretStr(_HASHER.hash(value))


async def hash_password(password: str) -> SecretStr:
    """For new passwords only. Keep the encoded value inside the credential boundary."""
    value = _normalize(password)
    if value is None or not value.strip() or value.strip().casefold() in _BLOCKED:
        raise PasswordRejected()
    return await _work(_hash, value)


@dataclass(frozen=True, slots=True)
class _Match:
    replacement: SecretStr | None = field(default=None, repr=False)


def _verify(value: str, encoded: str, dummy: str, upgrade: bool) -> _Match | None:
    valid = _supported(encoded)
    # Other verification errors (including dummy work) are sanitized by _work.
    try:
        if not _HASHER.verify(encoded if valid else dummy, value) or not valid:
            return None
    except (InvalidHashError, VerifyMismatchError):
        return None
    if upgrade and _HASHER.check_needs_rehash(encoded):
        return _Match(_hash(value))
    return _Match()


async def _dummy_verifier() -> SecretStr:
    return await _work(_hash, secrets.token_urlsafe(32))


async def _verify_password(
    password: str, verifier: SecretStr | None, dummy: SecretStr, *, upgrade: bool = True,
) -> _Match | None:
    value = _normalize(password)
    if value is None:
        return None
    return await _work(
        _verify, value, verifier.get_secret_value() if verifier else "", dummy.get_secret_value(), upgrade,
    )
