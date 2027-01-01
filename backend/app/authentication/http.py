"""Trusted HTTP transport. Never return model dumps or exception details."""

from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .browser import (
    Browser, Confirmation, Empty, Forbidden, InvalidInput, Login, PasswordChange, body, csrf, require_csrf,
    Redemption, require_empty_body,
)
from .credentials import InvalidCredentials, normalize_email
from .navigation import navigation
from .passwords import CredentialsUnavailable, PasswordRejected, drain_workers
from .sessions import SessionService, _digest, session_service
from .throttle import Limits, Throttle, Throttled


@dataclass(frozen=True, repr=False)
class Authentication:
    browser: Browser
    service: SessionService
    throttle: Throttle


@asynccontextmanager
async def authentication(app):
    app.state.authentication = None
    browser = Browser.configured()
    limits = Limits.configured()
    app.state.auth_browser = browser
    try:
        async with AsyncExitStack() as stack:
            if browser:
                try:
                    service = await stack.enter_async_context(session_service())
                except CredentialsUnavailable:
                    pass  # Health stays independent. Auth requests fail closed.
                else:
                    app.state.authentication = Authentication(browser, service, Throttle(limits))
            yield
    finally:
        app.state.authentication = None
        app.state.auth_browser = None
        await drain_workers()


class AuthenticationResponses:
    """Cover routing errors as well as matched handlers, without buffering request bodies."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or not (scope["path"] == "/auth" or scope["path"].startswith("/auth/")):
            return await self.app(scope, receive, send)

        async def no_store(message: Message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        # A slash redirect would replay POST outside the stripped /api prefix.
        if scope["path"].endswith("/"):
            return await JSONResponse({"detail": "Not Found"}, 404)(scope, receive, no_store)
        await self.app(scope, receive, no_store)


class AuthenticationRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def protected(request):
            try:
                response = await handler(request)
            except InvalidCredentials:
                response = JSONResponse({"detail": "Invalid credentials"}, 401)
            except Forbidden:
                response = JSONResponse({"detail": "Forbidden"}, 403)
            except (InvalidInput, PasswordRejected):
                response = JSONResponse({"detail": "Invalid input"}, 422)
            except Throttled as exc:
                response = JSONResponse(
                    {"detail": "Too many requests"}, 429, headers={"Retry-After": str(exc.retry_after)},
                )
            except Exception:
                # Fail closed on storage, worker and projection errors, even
                # after commit. Cancellation propagates without a response.
                response = JSONResponse({"detail": "Authentication unavailable"}, 503)
            return response

        return protected


def _ready(request: Request) -> Authentication:
    auth = request.app.state.authentication
    if not auth:
        raise CredentialsUnavailable()
    return auth


async def _admit(request: Request) -> Authentication:
    auth = _ready(request)
    auth.browser.check(request)
    return auth


def _address(request: Request) -> str:
    if not request.client:
        raise CredentialsUnavailable()
    return request.client.host


router = APIRouter(prefix="/auth", route_class=AuthenticationRoute, tags=["Authentication"])


@router.post("/login")
async def login(request: Request, auth: Authentication = Depends(_admit)):
    auth.throttle.request(_address(request))
    data = await body(request, Login)
    previous = auth.browser.read(request)
    if previous is not None and _digest(previous) is None:
        raise InvalidCredentials()
    try:
        email = normalize_email(data.email)
    except InvalidCredentials:
        raise InvalidInput() from None
    identifier = await auth.service.login_identifier(email)
    with auth.throttle.attempt("login:" + identifier):
        issued = await auth.service.login(
            email=email, password=data.password.get_secret_value(), previous_secret=previous,
        )
    payload = await navigation(issued.identity)
    secret = issued.take_secret_for_transport()
    response = JSONResponse({**payload, "csrf_token": csrf(secret)})
    auth.browser.cookie(response, secret)
    return response


@router.post("/activate", status_code=204)
async def activate(request: Request, auth: Authentication = Depends(_admit)):
    return await _redeem(request, auth, "ACTIVATION")


@router.post("/password/reset", status_code=204)
async def reset(request: Request, auth: Authentication = Depends(_admit)):
    return await _redeem(request, auth, "PASSWORD_RESET")


async def _redeem(request: Request, auth: Authentication, purpose: str):
    # Pre-authentication. Never read or replace the browser's existing cookie.
    auth.throttle.request(_address(request))
    data = await body(request, Redemption)
    code = data.code.get_secret_value()
    digest = _digest(code)
    if digest is None:
        raise InvalidInput()
    try:
        with auth.throttle.attempt(f"{purpose}:{digest.hex()}"):
            await auth.service.redeem(
                purpose=purpose, code=code, new_password=data.new_password.get_secret_value(),
            )
    except InvalidCredentials:
        raise InvalidInput() from None
    return Response(status_code=204)


@router.get("/me")
async def me(request: Request, auth: Authentication = Depends(_admit)):
    await require_empty_body(request)
    secret = auth.browser.read(request)
    identity = await auth.service.lookup(secret)
    if identity is None:
        raise InvalidCredentials()
    return JSONResponse({**await navigation(identity), "csrf_token": csrf(secret)})


@router.post("/logout", status_code=204)
async def logout(request: Request):
    # Local cleanup needs a trusted origin and cookie scope even if startup
    # could not initialize the credential service.
    browser = request.app.state.auth_browser
    if browser is None:
        raise CredentialsUnavailable()
    browser.check(request)
    await body(request, Empty)
    secret = browser.read(request)
    try:
        service = _ready(request).service
        if await service.lookup(secret) is not None:
            require_csrf(request, secret)
            await service.logout(secret)
    except CredentialsUnavailable:
        response = JSONResponse({"detail": "Authentication unavailable"}, 503)
    else:
        response = Response(status_code=204)
    browser.cookie(response)
    return response


@router.post("/logout-all", status_code=204)
async def logout_all(request: Request, auth: Authentication = Depends(_admit)):
    return await _confirmed(request, auth, await body(request, Confirmation))


@router.post("/password/change", status_code=204)
async def change_password(request: Request, auth: Authentication = Depends(_admit)):
    return await _confirmed(request, auth, await body(request, PasswordChange))


async def _confirmed(request: Request, auth: Authentication, data: Confirmation):
    secret = auth.browser.read(request)
    if _digest(secret) is None:
        raise InvalidCredentials()
    address = _address(request)
    stamp = auth.throttle.request(address)
    try:
        identity = await auth.service.lookup(secret)
        if identity is None:
            raise InvalidCredentials()
        require_csrf(request, secret)
    except (InvalidCredentials, Forbidden):
        auth.throttle.discard_request(address, stamp)
        raise
    with auth.throttle.attempt(f"confirm:{identity.current_user_id()}"):
        current = data.current_password.get_secret_value()
        if isinstance(data, PasswordChange):
            await auth.service.change_password(
                secret, current_password=current, new_password=data.new_password.get_secret_value(),
            )
        else:
            await auth.service.logout_all(secret, current_password=current)
    response = Response(status_code=204)
    auth.browser.cookie(response)
    return response
