"""Exact public origin, bounded browser inputs and host-only cookies."""

import hmac
import json
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from .credentials import InvalidCredentials


class Forbidden(Exception):
    pass


class InvalidInput(Exception):
    pass


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Login(Empty):
    email: str = Field(max_length=1024, repr=False)
    password: SecretStr = Field(max_length=512, repr=False)


class Confirmation(Empty):
    current_password: SecretStr = Field(max_length=512, repr=False)


class PasswordChange(Confirmation):
    new_password: SecretStr = Field(max_length=512, repr=False)


class Redemption(Empty):
    code: SecretStr = Field(max_length=43, repr=False)
    new_password: SecretStr = Field(max_length=512, repr=False)


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise InvalidInput()
    return dict(pairs)


async def body[T: Empty](request: Request, schema: type[T]) -> T:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 16384:
            raise InvalidInput()
        data.extend(chunk)
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
        return schema.model_validate(value)
    except (ValueError, RecursionError):
        pass
    raise InvalidInput()


async def require_empty_body(request: Request):
    # Content-Length may be absent. Reject immediately without buffering the stream.
    async for chunk in request.stream():
        if chunk:
            raise InvalidInput()


def _header(request, name):
    values = request.headers.getlist(name)
    if len(values) > 1:
        raise Forbidden()
    return values[0] if values else None


def csrf(secret: str) -> str:
    # The high-entropy session bearer is the per-session MAC key. Never use
    # the database digest as the public proof, or accept the proof as a key.
    return hmac.digest(secret.encode("ascii"), b"HotelScope/browser-csrf/v1", "sha256").hex()


def require_csrf(request: Request, secret: str):
    proof = _header(request, "x-csrf-token") or ""
    if not proof.isascii() or not hmac.compare_digest(proof, csrf(secret)):
        raise Forbidden()


@dataclass(frozen=True)
class Browser:
    origin: str
    profile: str

    def __post_init__(self):
        url = urlsplit(self.origin)
        host = url.hostname or ""
        authority = f"[{host}]" if ":" in host else host
        if url.port is not None and url.port != {"http": 80, "https": 443}.get(url.scheme):
            authority += f":{url.port}"
        if self.profile == "loopback":
            valid = url.scheme == "http" and host in ("localhost", "127.0.0.1", "::1")
        else:
            valid = (
                self.profile == "production" and url.scheme == "https"
                and len(host) <= 253 and all(
                    re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                    for label in host.split(".")
                )
            )
        if not valid or self.origin != f"{url.scheme}://{authority}" or url.port == 0:
            raise ValueError("Unsafe browser configuration")

    @classmethod
    def configured(cls):
        origin = os.getenv("AUTH_ORIGIN", "")
        profile = os.getenv("AUTH_PROFILE", "production")
        if not origin and profile == "production":
            return None
        try:
            return cls(origin, profile)
        except ValueError:
            raise ValueError("Unsafe browser configuration") from None

    @property
    def secure(self):
        return self.profile == "production"

    @property
    def name(self):
        return ("__Host-" if self.secure else "") + "hotelscope_session"

    def check(self, request: Request):
        origin = _header(request, "origin")
        if (f"{request.scope['scheme']}://{_header(request, 'host')}" != self.origin
                or origin is not None and origin != self.origin
                or _header(request, "sec-fetch-site") not in (None, "same-origin", "none")):
            raise Forbidden()
        if request.scope["query_string"]:
            raise InvalidInput()
        if request.method == "POST":
            # Reject ambiguous proofs even when logout cannot check session liveness.
            _header(request, "x-csrf-token")
            if not origin or not (_header(request, "x-hotelscope-request") or "").strip():
                raise Forbidden()
            if not re.fullmatch(
                r'application/json(?:\s*;\s*charset=(?:utf-8|"utf-8"))?',
                _header(request, "content-type") or "", re.IGNORECASE,
            ) or _header(request, "content-encoding") is not None:
                raise InvalidInput()

    def read(self, request: Request) -> str | None:
        values = []
        for header in request.headers.getlist("cookie"):
            for pair in header.split(";"):
                name, _, value = pair.strip().partition("=")
                if name.strip() == self.name:
                    values.append(value)
        if len(values) > 1:
            raise InvalidCredentials()
        return values[0] if values else None

    def cookie(self, response: Response, secret: str | None = None):
        if secret is None:
            response.delete_cookie(self.name, path="/", secure=self.secure, httponly=True, samesite="lax")
        else:
            response.set_cookie(self.name, secret, path="/", secure=self.secure, httponly=True, samesite="lax")
