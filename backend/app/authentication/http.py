"""Trusted HTTP transport. Never return model dumps or exception details."""

from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from .browser import (
    Browser, Confirmation, Empty, Forbidden, InvalidInput, Login, body, csrf, require_csrf,
)
from .credentials import InvalidCredentials, normalize_email
from .navigation import navigation
from .passwords import CredentialsUnavailable, drain_workers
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
        await drain_workers()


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
            except InvalidInput:
                response = JSONResponse({"detail": "Invalid input"}, 422)
            except Throttled as exc:
                response = JSONResponse(
                    {"detail": "Too many requests"}, 429, headers={"Retry-After": str(exc.retry_after)},
                )
            except Exception:
                # Fail closed on storage, worker and projection errors, even
                # after commit. Cancellation propagates without a response.
                response = JSONResponse({"detail": "Authentication unavailable"}, 503)
            response.headers["Cache-Control"] = "no-store"
            return response

        return protected


async def _admit(request: Request) -> Authentication:
    auth = request.app.state.authentication
    if not auth:
        raise CredentialsUnavailable()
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


@router.get("/me")
async def me(request: Request, auth: Authentication = Depends(_admit)):
    secret = auth.browser.read(request)
    identity = await auth.service.lookup(secret)
    if identity is None:
        raise InvalidCredentials()
    return JSONResponse({**await navigation(identity), "csrf_token": csrf(secret)})


@router.post("/logout", status_code=204)
async def logout(request: Request, auth: Authentication = Depends(_admit)):
    await body(request, Empty)
    secret = auth.browser.read(request)
    try:
        if await auth.service.lookup(secret) is not None:
            require_csrf(request, secret)
            await auth.service.logout(secret)
    except CredentialsUnavailable:
        response = JSONResponse({"detail": "Authentication unavailable"}, 503)
    else:
        response = Response(status_code=204)
    auth.browser.cookie(response)
    return response


@router.post("/logout-all", status_code=204)
async def logout_all(request: Request, auth: Authentication = Depends(_admit)):
    data = await body(request, Confirmation)
    secret = auth.browser.read(request)
    identity = await auth.service.lookup(secret)
    if identity is None:
        raise InvalidCredentials()
    require_csrf(request, secret)
    auth.throttle.request(_address(request))
    with auth.throttle.attempt(f"confirm:{identity.current_user_id()}"):
        await auth.service.logout_all(secret, current_password=data.current_password.get_secret_value())
    response = Response(status_code=204)
    auth.browser.cookie(response)
    return response
