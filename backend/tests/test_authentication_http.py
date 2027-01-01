"""End-to-end synthetic browser requests against the guarded PG17 release."""

import asyncio
import http.client
import json
import os
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from argon2 import low_level
from fastapi.testclient import TestClient

from app.authentication import credentials, passwords, sessions
from app.authentication.browser import csrf
from app.authentication.throttle import Limits
from app.business.sessions import business_engine
from app.main import app
from tests.isolated import RUN_ID, check_url
from tests.test_session_service import PASSWORD, SessionFixtures


ORIGIN = "http://localhost:5173"
COOKIE = "hotelscope_session"
CHANGE = "password/change"
REPLACEMENT = {"current_password": PASSWORD, "new_password": PASSWORD + "!"}
HEADERS = {"Origin": ORIGIN, "X-HotelScope-Request": "1"}
ROUTING_ERRORS = (
    ("POST", "login/", 404), ("GET", "me/", 404), ("POST", "logout/?extra=1", 404),
    ("POST", "logout-all/", 404), ("GET", "unknown", 404),
    ("OPTIONS", "login", 405), ("POST", "me", 405), ("GET", "logout", 405),
)


@unittest.skipUnless(RUN_ID, "Requires compose.integrity.yaml")
class AuthenticationLifespan(SessionFixtures, unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, AUTH_PROFILE="loopback", AUTH_ORIGIN=ORIGIN))

    def test_unavailable_logout_across_restarts(self):
        """HS45A-R01. Only a trusted logout may clear a locally retained cookie."""
        self.subject, email = self.account()
        with TestClient(app, base_url=ORIGIN) as client:
            result = client.post("/auth/login", json={"email": email, "password": PASSWORD}, headers=HEADERS)
            self.assertEqual(result.status_code, 200)
            headers = HEADERS | {"X-CSRF-Token": result.json()["csrf_token"]}
            jar = client.cookies
        before = self.rows()
        with patch.dict(os.environ, AUTH_PASSWORD=""), TestClient(app, base_url=ORIGIN, cookies=jar) as client:
            for changes, data, status in (
                ({"Origin": "https://example.invalid"}, {}, 403),
                ({"Host": "other.invalid"}, {}, 403),
                ({"X-HotelScope-Request": ""}, {}, 403),
                ({"Cookie": f"{COOKIE}=x; {COOKIE}=y"}, {}, 401),
                ({}, {"extra": True}, 422),
            ):
                with self.subTest(status=status):
                    denied = client.post("/auth/logout", json=data, headers=headers | changes)
                    self.assertEqual(denied.status_code, status)
                    self.assertNotIn("set-cookie", denied.headers)
            repeated = client.post("/auth/logout", json={}, headers=[*headers.items(), ("X-CSRF-Token", "other")])
            self.assertEqual(repeated.status_code, 403)
            self.assertNotIn("set-cookie", repeated.headers)
            self.assertTrue(COOKIE in client.cookies)
            failed = client.post("/auth/logout", json={}, headers=headers)
            self.assertEqual(failed.status_code, 503)
            self.assertEqual(failed.json(), {"detail": "Authentication unavailable"})
            self.assertEqual(failed.headers["cache-control"], "no-store")
            self.assertFalse(COOKIE in client.cookies)
            self.assertIn("Max-Age=0", failed.headers["set-cookie"])
            jar = client.cookies
        with TestClient(app, base_url=ORIGIN, cookies=jar) as client:
            self.assertEqual(client.get("/auth/me").status_code, 401)
        self.assertTrue(self.rows() == before)

    def test_disabled_and_failed_startup_recover(self):
        """HS45A-R06. Health never needs a credential service."""
        def unavailable():
            with TestClient(app, base_url=ORIGIN) as client:
                self.assertEqual(client.get("/health").status_code, 200)
                self.assertEqual(client.get("/auth/me").status_code, 503)
                result = client.post("/auth/login", json={}, headers=HEADERS)
                self.assertEqual(result.status_code, 503)
                self.assertNotIn("set-cookie", result.headers)
            self.assertIsNone(app.state.authentication)

        with patch.dict(os.environ, AUTH_PROFILE="production", AUTH_ORIGIN=""):
            unavailable()
            with TestClient(app, base_url=ORIGIN) as client:
                result = client.post("/auth/logout", json={}, headers=HEADERS)
                self.assertEqual(result.status_code, 503)
                self.assertNotIn("set-cookie", result.headers)
        with patch.dict(os.environ, AUTH_PASSWORD=""):
            unavailable()
        with patch.object(credentials, "_dummy_verifier", side_effect=credentials.CredentialsUnavailable()):
            unavailable()
        with TestClient(app, base_url=ORIGIN) as client:
            self.assertEqual(client.get("/auth/me").status_code, 401)
            self.assertEqual(client.get("/health").status_code, 200)


@unittest.skipUnless(RUN_ID, "Requires compose.integrity.yaml")
class AuthenticationHTTP(SessionFixtures, unittest.TestCase):
    def setUp(self):
        self.subject, self.email = self.account()
        self.data = {"email": self.email, "password": PASSWORD}
        self.enterContext(patch.dict(os.environ, AUTH_PROFILE="loopback", AUTH_ORIGIN=ORIGIN))
        self.client = self.enterContext(TestClient(app, base_url=ORIGIN))
        self.auth = app.state.authentication
        self.engine = self.auth.service._sessions.kw["bind"]
        check_url(self.engine.url, "hotelscope_auth")
        check_url(business_engine.url, "hotelscope_app")

    def tearDown(self):
        self.assertEqual(self.engine.pool.checkedout(), 0)
        self.assertEqual(business_engine.pool.checkedout(), 0)

    def post(self, path="login", data=None, csrf=None, **headers):
        if csrf is not None:
            headers["X-CSRF-Token"] = csrf
        result = self.client.post("/auth/" + path, json=self.data if data is None else data,
                                  headers=HEADERS | headers)
        self.assertEqual(result.headers["cache-control"], "no-store")
        return result

    def start(self):
        result = self.post()
        self.assertEqual(result.status_code, 200)
        return result.json()["csrf_token"]

    def me(self, **headers):
        result = self.client.get("/auth/me", headers=headers)
        self.assertEqual(result.headers["cache-control"], "no-store")
        return result

    def test_zero_hotels_cookie_and_passive_me(self):
        result = self.post()
        self.assertEqual(result.status_code, 200)
        secret = self.client.cookies[COOKIE]
        proof = result.json()["csrf_token"]
        self.assertTrue(proof and proof != secret)
        self.assertEqual(result.json(), {
            "display_name": "Synthetic Session", "hotels": [],
            "user_id": str(self.subject), "csrf_token": proof,
        })
        self.assertEqual(set(result.headers["set-cookie"].split("; ")[1:]),
                         {"HttpOnly", "Path=/", "SameSite=lax"})
        before = self.rows()
        self.assertTrue(all(x not in result.text for x in (
            self.current, secret, str(before[0].id), self.email, PASSWORD,
        )))
        self.assertTrue(self.me().json() == result.json())
        self.assertNotIn("set-cookie", self.me().headers)
        self.assertTrue(before == self.rows())

    def test_bodyless_identity(self):
        """HS45A-R04. Reject the first nonempty chunk before lookup, even without Content-Length."""
        self.start()
        before = self.rows()
        with patch.object(self.auth.service, "lookup", wraps=self.auth.service.lookup) as lookup:
            response = self.client.request("GET", "/auth/me", content=b"{}")
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json(), {"detail": "Invalid input"})
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertNotIn("set-cookie", response.headers)
            scope = {
                "type": "http", "scheme": "http", "path": "/auth/me", "method": "GET",
                "query_string": b"", "headers": [(b"host", b"localhost:5173")],
            }
            receive = AsyncMock(side_effect=[
                {"type": "http.request", "body": b"", "more_body": True},
                {"type": "http.request", "body": b"x", "more_body": True},
            ])
            send = AsyncMock()
            self.client.portal.call(app, scope, receive, send)
            self.assertEqual(receive.await_count, 2)
            self.assertEqual(send.await_args_list[0].args[0]["status"], 422)
            lookup.assert_not_called()
        self.assertEqual(self.me().status_code, 200)
        self.assertTrue(before == self.rows())

    def test_production_cookie_and_clear(self):
        origin = "https://example.invalid:8443"
        headers = HEADERS | {"Origin": origin}
        with patch.dict(os.environ, AUTH_PROFILE="production", AUTH_ORIGIN=origin):
            with TestClient(app, base_url=origin) as client:
                result = client.post("/auth/login", json=self.data, headers=headers)
                self.assertEqual(result.status_code, 200)
                cookie = result.headers["set-cookie"]
                self.assertTrue(cookie.startswith("__Host-" + COOKIE + "="))
                attrs = {"Secure", "HttpOnly", "Path=/", "SameSite=lax"}
                self.assertEqual(set(cookie.split("; ")[1:]), attrs)
                cleared = client.post("/auth/logout", json={}, headers=headers | {
                    "X-CSRF-Token": result.json()["csrf_token"],
                })
                self.assertEqual(cleared.status_code, 204)
                expired = cleared.headers["set-cookie"]
                self.assertTrue(expired.startswith("__Host-" + COOKIE + "="))
                self.assertTrue(attrs <= set(expired.split("; ")))
                self.assertIn("Max-Age=0", expired)
                self.assertNotIn("Domain", expired)
                self.assertEqual(client.get("/auth/me").status_code, 401)

    def test_restricted_current_hotel_choices(self):
        a, b, dept = uuid4(), uuid4(), uuid4()
        def enroll(conn, hotel, user, role, department=None):
            conn.exec_driver_sql("""
                INSERT INTO hotel_memberships(id,hotel_id,user_id,role_id,department_id,
                                              joined_at,created_at,updated_at)
                SELECT gen_random_uuid(),%s,%s,id,%s,now(),now(),now() FROM roles WHERE code=%s
            """, (hotel, user, department, role))

        other, _ = self.account()
        with self.owner.begin() as conn:
            for hotel, name in ((a, "Alpha"), (b, "Beta")):
                conn.exec_driver_sql("""
                    INSERT INTO hotels(id,name,country_code,city,timezone,created_at,updated_at)
                    VALUES (%s,%s,'TR','Synthetic','UTC',now(),now())
                """, (hotel, name))
            conn.exec_driver_sql("""
                INSERT INTO departments(id,hotel_id,name,code,created_at,updated_at)
                VALUES (%s,%s,'Desk','DESK',now(),now())
            """, (dept, b))
            enroll(conn, a, self.subject, "HOTEL_MANAGER")
            enroll(conn, b, other, "STAFF", dept)
        first = {"hotel_id": str(a), "display_name": "Alpha", "role_code": "HOTEL_MANAGER",
                 "department_id": None, "department_name": None}
        second = {"hotel_id": str(b), "display_name": "Beta", "role_code": "STAFF",
                  "department_id": str(dept), "department_name": "Desk"}
        self.assertEqual(self.post().json()["hotels"], [first])
        with self.owner.begin() as conn:
            enroll(conn, b, self.subject, "STAFF", dept)
        self.assertEqual(self.me().json()["hotels"], [first, second])
        with self.owner.begin() as conn:
            conn.exec_driver_sql("UPDATE hotels SET is_active=false WHERE id=%s", (a,))
            conn.exec_driver_sql("UPDATE departments SET is_active=false WHERE id=%s", (dept,))
        self.assertEqual(self.me().json()["hotels"], [])
        with self.owner.begin() as conn:
            conn.exec_driver_sql("""
                UPDATE hotel_memberships SET is_active=false,deactivated_at=now()
                WHERE user_id=%s AND hotel_id=%s
            """, (self.subject, b))
            conn.exec_driver_sql("UPDATE departments SET is_active=true WHERE id=%s", (dept,))
            enroll(conn, b, self.subject, "DEPARTMENT_MANAGER", dept)
        self.assertEqual(self.me().json()["hotels"], [second | {"role_code": "DEPARTMENT_MANAGER"}])
        self.update(is_active=False)
        self.assertEqual(self.me().status_code, 401)

    def test_uniform_rejection(self):
        for email in (self.email, "unknown@example.invalid", self.account(active=False)[1],
                      self.account(active=False, deleted=True)[1], self.account(activated=False)[1]):
            result = self.post(data={"email": email, "password": PASSWORD + ("!" if email == self.email else "")})
            self.assertEqual(result.status_code, 401)
            self.assertEqual(result.json(), {"detail": "Invalid credentials"})
            self.assertNotIn("set-cookie", result.headers)
        self.assertFalse(self.rows())

    def test_session_replacement_and_csrf_isolation(self):
        old = self.start()
        previous = self.client.cookies[COOKIE]
        new = self.start()
        self.assertTrue(old != new and self.client.cookies[COOKIE] != previous)
        self.assertEqual(self.me(Cookie=f"{COOKIE}={previous}").status_code, 401)
        self.assertEqual(self.rows()[0].revocation_reason, "REPLACEMENT")
        for proof in (None, old, "invalid"):
            self.assertEqual(self.post("logout", {}, proof).status_code, 403)
        self.assertEqual(self.me().status_code, 200)
        self.client.cookies.clear()
        another = self.start()
        self.assertEqual(self.post("logout", {}, new).status_code, 403)
        result = self.post("logout", {}, another)
        self.assertEqual((result.status_code, result.content), (204, b""))
        self.assertIn("Max-Age=0", result.headers["set-cookie"])
        self.assertNotIn("Secure", result.headers["set-cookie"])
        self.assertEqual(self.post("logout", {}).status_code, 204)
        self.assertEqual([r.revocation_reason for r in self.rows()], ["REPLACEMENT", None, "LOGOUT"])

    def test_invalid_revoked_and_expired(self):
        self.assertEqual(self.me().status_code, 401)
        proof = self.start()
        revoked = self.client.cookies[COOKIE]
        self.post("logout", {}, proof)
        expired, digest = sessions._generate()
        with self.owner.begin() as conn:
            conn.exec_driver_sql("""
                INSERT INTO auth_sessions(id,user_id,token_digest,created_at,last_seen_at,
                                          idle_expires_at,absolute_expires_at)
                VALUES(gen_random_uuid(),%s,%s,now()-interval '30 minutes',now()-interval '30 minutes',
                       now(),now()+interval '450 minutes')
            """, (self.subject, digest))
        for value in ("", "garbage", sessions._generate()[0].get_secret_value(),
                      revoked, expired.get_secret_value()):
            cookie = f"{COOKIE}={value}"
            self.assertEqual(self.me(Cookie=cookie).status_code, 401)
            self.assertEqual(self.post("logout-all", {"current_password": PASSWORD}, Cookie=cookie).status_code, 401)
            result = self.post("logout", {}, Cookie=cookie)
            self.assertEqual(result.status_code, 204)
            self.assertIn("Max-Age=0", result.headers["set-cookie"])
        self.assertEqual(self.post(Cookie=f"{COOKIE}=broken").status_code, 401)

    def test_logout_all_only_with_fresh_proofs(self):
        data = {"current_password": PASSWORD}
        self.assertEqual(self.post("logout-all", data).status_code, 401)
        other = self.start()
        previous = self.client.cookies[COOKIE]
        self.client.cookies.clear()
        proof = self.start()
        for token in (None, other):
            self.assertEqual(self.post("logout-all", data, token).status_code, 403)
        self.assertEqual(self.post("logout-all", {"current_password": PASSWORD + "!"}, proof).status_code, 401)
        self.assertTrue(all(row.revoked_at is None for row in self.rows()))
        result = self.post("logout-all", data, proof)
        self.assertEqual((result.status_code, result.content), (204, b""))
        self.assertIn("Max-Age=0", result.headers["set-cookie"])
        self.assertEqual(self.me(Cookie=f"{COOKIE}={previous}").status_code, 401)
        self.assertEqual([r.revocation_reason for r in self.rows()], ["LOGOUT_ALL"] * 2)

    def test_origin_header_and_cors(self):
        self.start()
        for path in ("login", "logout", "logout-all"):
            for headers in ({}, {"Origin": ORIGIN}, {"X-HotelScope-Request": "1"},
                            HEADERS | {"Origin": "null"}, HEADERS | {"Origin": "http://localhost:5174"},
                            HEADERS | {"Origin": "https://evil.invalid"}, HEADERS | {"Host": "evil.invalid"},
                            HEADERS | {"Sec-Fetch-Site": "cross-site"}):
                response = self.client.post("/auth/" + path, json={}, headers=headers)
                self.assertEqual(response.status_code, 403)
                self.assertNotIn("set-cookie", response.headers)
            for kind in ("text/plain", "multipart/form-data", "application/x-www-form-urlencoded"):
                self.assertEqual(self.post(path, {}, **{"Content-Type": kind}).status_code, 422)
        for headers in ({"Origin": "null"}, {"Origin": "http://localhost:5174"},
                        {"Sec-Fetch-Site": "cross-site"}, {"Host": "example.invalid"}):
            response = self.me(**headers)
            self.assertEqual(response.status_code, 403)
            self.assertNotIn("csrf_token", response.text)
        result = self.client.options("/auth/login", headers={
            "Origin": "https://evil.invalid", "Access-Control-Request-Method": "POST",
        })
        self.assertNotIn("access-control-allow-origin", result.headers)

    def test_authentication_routing_errors(self):
        """HS45A-R03. Include errors produced outside the route handler."""
        for method, path, status in ROUTING_ERRORS:
            with self.subTest(method=method, path=path):
                result = self.client.request(method, "/auth/" + path, headers=HEADERS, follow_redirects=False)
                self.assertEqual(result.status_code, status)
                self.assertEqual(result.headers.get("cache-control"), "no-store")
                self.assertEqual(set(result.json()), {"detail"})
                for name in ("location", "set-cookie", "access-control-allow-origin"):
                    self.assertNotIn(name, result.headers)
        self.assertEqual(self.client.get("/health", follow_redirects=False).status_code, 200)

    def test_ambiguous_browser_credentials(self):
        """HS45A-R09. Never select one of two credentials or competing admission headers."""
        proof = self.start()
        before = self.rows()
        pair = f"{COOKIE}={self.client.cookies[COOKIE]}"
        for value in (f"{pair}; {pair}", f"{COOKIE}=broken; {pair}"):
            self.assertEqual(self.me(Cookie=value).status_code, 401)
            for path, data in (("login", self.data), ("logout", {}), ("logout-all", {"current_password": PASSWORD})):
                response = self.post(path, data, proof, Cookie=value)
                self.assertEqual(response.status_code, 401)
                self.assertNotIn("set-cookie", response.headers)
        headers = HEADERS | {"Host": "localhost:5173", "Content-Type": "application/json", "X-CSRF-Token": proof}
        for name, value in headers.items():
            with self.subTest(header=name):
                result = self.client.post("/auth/logout", content=b"{}", headers=[*headers.items(), (name, value)])
                self.assertEqual(result.status_code, 403)
                self.assertNotIn("set-cookie", result.headers)
        self.assertTrue(before == self.rows())

    def test_redacted_strict_validation_and_openapi(self):
        proof = self.start()
        secret = self.client.cookies[COOKIE]
        with self.assertNoLogs("app", level="DEBUG"):
            for raw in (b"{", b"[]", b"null", b'{"password":"a","password":"b"}', b" " * 16385,
                        json.dumps(self.data | {"actor": self.current}).encode(),
                        json.dumps(self.data | {"password": 123}).encode(),
                        json.dumps(self.data | {"password": "a" * 513}).encode()):
                result = self.client.post("/auth/login", content=raw, headers=HEADERS | {
                    "Content-Type": "application/json", "X-CSRF-Token": proof,
                })
                self.assertEqual(result.status_code, 422)
                self.assertEqual(result.json(), {"detail": "Invalid input"})
            self.assertEqual(self.post("logout", self.data, proof).status_code, 422)
            self.assertEqual(self.post("logout-all", self.data, proof).status_code, 422)
        schema = self.client.get("/openapi.json")
        self.assertTrue(all(x not in schema.text for x in (proof, secret, PASSWORD, self.current)))
        self.assertEqual(set(schema.json()["paths"]), {
            "/health", "/auth/login", "/auth/me", "/auth/logout", "/auth/logout-all", "/auth/password/change",
            "/auth/activate", "/auth/password/reset",
        })

    def test_normalized_throttling_and_recovery(self):
        now = 0
        with patch.object(self.auth.throttle, "clock", lambda: now):
            for email in (self.email, "absent@example.invalid"):
                for i in range(5):
                    data = {"email": email if i % 2 else " " + email.upper(), "password": PASSWORD + "!"}
                    self.assertEqual(self.post(data=data).status_code, 401)
                result = self.post(data={"email": email, "password": PASSWORD})
                self.assertEqual(result.status_code, 429)
                self.assertEqual(result.headers["retry-after"], "30")
            now = 30
            self.start()

    def test_address_and_confirmation_limits(self):
        """HS45A-R12. All devices share a confirmation bucket, separate from login."""
        now = 0
        with patch.object(self.auth.throttle, "clock", lambda: now):
            first = self.start()
            cookie = f"{COOKIE}={self.client.cookies[COOKIE]}"
            self.client.cookies.clear()
            second = self.start()
            for i in range(5):
                result = self.post("logout-all", {"current_password": PASSWORD + "!"},
                                   second if i % 2 else first, **({} if i % 2 else {"Cookie": cookie}))
                self.assertEqual(result.status_code, 401)
            data = {"current_password": PASSWORD}
            self.assertEqual(self.post("logout-all", data, second).status_code, 429)
            self.assertEqual(self.post("logout-all", data, first, Cookie=cookie).status_code, 429)
            self.start()
            now = 30
            self.assertEqual(self.post("logout-all", data, first, Cookie=cookie).status_code, 204)
            self.assertFalse(self.auth.throttle._accounts)
            with patch.object(self.auth.throttle, "limits", Limits(requests=1)):
                self.assertEqual(self.post(**{"X-Forwarded-For": "192.0.2.1"}).status_code, 429)

    def test_confirmation_peer_admission(self):
        """HS45A-R02. Reserve before lookup, charge outages once, never as a bad password."""
        now = 0
        service = self.auth.service
        throttle = self.auth.throttle

        def confirm(token):
            return self.post("logout-all", {"current_password": PASSWORD}, token)

        with patch.object(throttle, "clock", lambda: now), patch.object(throttle, "limits", Limits(requests=4)):
            proof = self.start()
            self.assertEqual(confirm("invalid").status_code, 403)
            with patch.object(service, "lookup", return_value=None):
                self.assertEqual(confirm(proof).status_code, 401)
            with patch.object(service, "lookup", side_effect=credentials.CredentialsUnavailable()):
                self.assertEqual(confirm(proof).status_code, 503)
            with patch.object(sessions, "_verify_password", side_effect=credentials.CredentialsUnavailable()):
                self.assertEqual(confirm(proof).status_code, 503)
            dialect = self.engine.sync_engine.dialect
            commit = dialect.do_commit
            calls = 0

            def fail_revocation(conn):
                nonlocal calls
                calls += 1
                if calls == 3:
                    raise RuntimeError("synthetic commit failure")
                commit(conn)

            with patch.object(dialect, "do_commit", fail_revocation):
                self.assertEqual(confirm(proof).status_code, 503)
            self.assertEqual(calls, 3)
            self.assertFalse(throttle._accounts)
            self.assertIsNone(self.rows()[0].revoked_at)
            with patch.object(service, "lookup", wraps=service.lookup) as lookup:
                denied = confirm(proof)
                self.assertEqual(denied.status_code, 429)
                self.assertEqual(denied.headers["retry-after"], "60")
                lookup.assert_not_called()
            self.assertEqual(self.post().status_code, 429)
            now = 60
            self.assertEqual(confirm(proof).status_code, 204)

    def test_native_operational_failure_and_mismatch(self):
        native = low_level.lib
        with patch.object(low_level, "lib", wraps=native) as binding:
            binding.ARGON2_OK = native.ARGON2_OK
            binding.ARGON2_VERIFY_MISMATCH = native.ARGON2_VERIFY_MISMATCH
            binding.argon2_verify.return_value = native.ARGON2_MEMORY_ALLOCATION_ERROR
            for email in (self.email, "unknown@example.invalid"):
                result = self.post(data=self.data | {"email": email})
                self.assertEqual(result.status_code, 503)
                self.assertNotIn("set-cookie", result.headers)
                self.assertFalse(self.auth.throttle._accounts)
            binding.argon2_verify.return_value = native.ARGON2_VERIFY_MISMATCH
            self.assertEqual(self.post().status_code, 401)
            self.assertEqual(len(self.auth.throttle._accounts), 1)
        self.start()

    def test_storage_timeout_and_recovery(self):
        with self.owner.begin() as conn:
            conn.exec_driver_sql("LOCK TABLE auth_events IN SHARE MODE")
            response = self.post()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "Authentication unavailable"})
        self.assertNotIn("set-cookie", response.headers)
        self.assertFalse(self.rows() or self.auth.throttle._accounts)
        proof = self.start()
        secret = self.client.cookies[COOKIE]
        with patch.object(self.auth.service, "lookup", side_effect=credentials.CredentialsUnavailable()):
            self.assertEqual(self.me().status_code, 503)
            result = self.post("logout", {}, proof)
            self.assertEqual(result.status_code, 503)
            self.assertIn("Max-Age=0", result.headers["set-cookie"])
        with patch.object(self.auth.service, "logout", side_effect=credentials.CredentialsUnavailable()) as revoke:
            self.assertEqual(self.post("logout", {}, "invalid", Cookie=f"{COOKIE}={secret}").status_code, 403)
            revoke.assert_not_called()
            result = self.post("logout", {}, proof, Cookie=f"{COOKIE}={secret}")
            self.assertEqual(result.status_code, 503)
            self.assertIn("Max-Age=0", result.headers["set-cookie"])
            self.assertEqual(revoke.await_count, 1)
        self.assertIsNone(self.rows()[0].revoked_at)

    def test_commit_failure_and_lost_acknowledgement(self):
        """HS44C-R11. Inject at the driver boundary around a real replacement and cost upgrade."""
        self.start()
        self.update(password_hash=self.old)
        before = self.state(), self.events(), self.rows()
        dialect = self.engine.sync_engine.dialect
        commit = dialect.do_commit
        for lost in (False, True):
            generated = sessions._generate()
            calls = []

            def observe(conn, cursor, sql, params, *args):
                if "auth_session_issue" in sql or "auth_rehash" in sql:
                    calls.append((sql, params))

            def fail(connection):
                if not calls or lost:
                    commit(connection)
                if calls:
                    raise RuntimeError(PASSWORD, self.old, generated[0].get_secret_value())

            with (patch.object(dialect, "do_commit", fail), self.listen("before_cursor_execute", observe),
                  patch.object(sessions, "_generate", return_value=generated),
                  patch.object(sessions._IssuedSession, "take_secret_for_transport") as deliver,
                  self.assertNoLogs("app", level="DEBUG"), self.assertNoLogs("sqlalchemy.engine", level="DEBUG")):
                result = self.post()
                deliver.assert_not_called()
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.json(), {"detail": "Authentication unavailable"})
            self.assertNotIn("set-cookie", result.headers)
            self.assertFalse(self.auth.throttle._accounts)
            self.assertEqual(len(calls), 2)
            self.assertIn("auth_session_issue", calls[0][0])
            self.assertIn("auth_rehash", calls[1][0])
            self.assertEqual(calls[0][1]["request"], calls[1][1]["request"])
            self.assertTrue(calls[0][1]["expected"] == calls[1][1]["expected"] == self.old)
            if not lost:
                self.assertTrue(before == (self.state(), self.events(), self.rows()))
                self.assertEqual(self.me().status_code, 200)
            else:
                self.assertEqual(len(self.rows()), 2)
                self.assertEqual(self.me().status_code, 401)
        self.start()

    def test_cancel_after_issuance(self):
        """Cancel the ASGI task while the transaction is still open."""
        sent = AsyncMock()
        receive = AsyncMock(return_value={"type": "http.request", "body": json.dumps(self.data).encode()})
        scope = {
            "type": "http", "scheme": "http", "path": "/auth/login", "method": "POST",
            "query_string": b"", "client": ("127.0.0.1", 12345),
            "headers": [(k.lower().encode(), v.encode()) for k, v in (
                HEADERS | {"Host": "localhost:5173", "Content-Type": "application/json"}
            ).items()],
        }

        async def cancel():
            ready = asyncio.Event()

            async def pause(*args):
                ready.set()
                await asyncio.Event().wait()

            with patch.object(credentials._LoginProof, "rehash", pause):
                task = asyncio.create_task(app(scope, receive, sent))
                try:
                    await asyncio.wait_for(ready.wait(), 4)
                finally:
                    task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        self.client.portal.call(cancel)
        sent.assert_not_called()
        self.assertFalse(self.rows() or self.events() or self.auth.throttle._accounts)
        self.start()

    def test_projection_failure_after_replacement(self):
        """HS45A-R05. A committed issuance must not be retried or delivered on projection failure."""
        self.start()
        self.update(password_hash=self.old)
        with (patch("app.authentication.http.navigation", side_effect=TimeoutError()),
              patch.object(sessions._IssuedSession, "take_secret_for_transport") as deliver):
            result = self.post()
            deliver.assert_not_called()
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json(), {"detail": "Authentication unavailable"})
        self.assertNotIn("set-cookie", result.headers)
        self.assertEqual([r.revocation_reason for r in self.rows()], ["REPLACEMENT", None])
        self.assertCountEqual([e.event_type for e in self.events()], ["LOGIN", "LOGIN", "SESSION_REVOKE", "REHASH"])
        self.assertTrue(self.state().password_hash != self.old)
        self.assertEqual(self.me().status_code, 401)
        self.start()

    def test_vite_proxy(self):
        conn = http.client.HTTPConnection("frontend", 5173, timeout=8)
        self.addCleanup(conn.close)
        headers = HEADERS | {"Host": "localhost:5173", "Content-Type": "application/json"}
        for method, path, status in ROUTING_ERRORS:
            with self.subTest(method=method, path=path):
                conn.request(method, "/api/auth/" + path, headers=headers)
                error = conn.getresponse()
                error.read()
                self.assertEqual(error.status, status)
                self.assertEqual(error.getheader("cache-control"), "no-store")
                for name in ("Location", "Set-Cookie", "Access-Control-Allow-Origin"):
                    self.assertIsNone(error.getheader(name))
        conn.request("GET", "/api/health", headers=headers)
        self.assertEqual(json.load(conn.getresponse()), {"backend": "ok", "database": "ok"})
        conn.request("POST", "/api/auth/login", json.dumps(self.data), headers)
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        proof = json.load(response)["csrf_token"]
        headers["Cookie"] = response.headers["Set-Cookie"].split(";")[0]
        conn.request("GET", "/api/auth/me", headers=headers | {"Origin": "http://localhost:5174"})
        denied = conn.getresponse()
        self.assertEqual(denied.status, 403)
        self.assertNotIn("Access-Control-Allow-Origin", denied.headers)
        denied.read()
        conn.request("GET", "/api/auth/me", headers=headers)
        self.assertTrue(json.load(conn.getresponse())["csrf_token"] == proof)
        conn.request("POST", "/api/auth/logout", "{}", headers | {"X-CSRF-Token": proof})
        self.assertEqual(conn.getresponse().status, 204)

    def change_error(self, result, status):
        self.assertEqual(result.status_code, status)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertNotIn("set-cookie", result.headers)
        self.assertNotIn("location", result.headers)
        messages = {401: "Invalid credentials", 403: "Forbidden", 422: "Invalid input",
                    429: "Too many requests", 503: "Authentication unavailable"}
        self.assertEqual(result.json(), {"detail": messages[status]})

    def test_change_without_hotels_and_fresh_login(self):
        proof = self.start()
        old = self.client.cookies[COOKIE]
        self.assertEqual(self.me().json()["hotels"], [])
        result = self.post(CHANGE, REPLACEMENT, proof)
        self.assertEqual((result.status_code, result.content), (204, b""))
        self.assertFalse(self.client.cookies)
        self.assertTrue({"HttpOnly", "Max-Age=0", "Path=/", "SameSite=lax"}
                        <= set(result.headers["set-cookie"].split("; ")))
        self.assertEqual(self.me().status_code, 401)
        self.assertEqual(self.me(Cookie=f"{COOKIE}={old}").status_code, 401)
        self.assertEqual(self.post().status_code, 401)
        fresh = self.post(data=self.data | {"password": REPLACEMENT["new_password"]})
        self.assertEqual(fresh.status_code, 200)
        self.assertEqual(fresh.json()["user_id"], str(self.subject))
        self.assertTrue(fresh.json()["csrf_token"] != proof)

    def test_change_nfc_equality_only_after_proof_and_policy_boundaries(self):
        current = PASSWORD + "\u00e9"
        self.update(password_hash=passwords._HASHER.hash(current))
        self.data["password"] = current
        proof = self.start()
        self.seed_codes()
        before = self.security_state()
        decomposed = PASSWORD + "e\u0301"
        for old, new, status in (
            (PASSWORD, PASSWORD, 401), (PASSWORD, "short", 401),
            (current, current, 422), (decomposed, current, 422), (current, decomposed, 422),
            (current, "e\u0301" * 14, 422), (current, "z" * 129, 422),
            (current, "  HotelScope Password ", 422), (current, " " * 15, 422),
        ):
            data = {"current_password": old, "new_password": new}
            self.change_error(self.post(CHANGE, data, proof), status)
            self.assertTrue(before == self.security_state())
        malformed = json.dumps({"current_password": current, "new_password": "\ud800" * 15})
        self.change_error(self.client.post("/auth/" + CHANGE, content=malformed, headers=HEADERS | {
            "Content-Type": "application/json", "X-CSRF-Token": proof,
        }), 422)
        self.assertTrue(before == self.security_state())
        self.assertFalse(self.auth.throttle._accounts)
        data = {"current_password": decomposed, "new_password": "e\u0301" * 15}
        self.assertEqual(self.post(CHANGE, data, proof).status_code, 204)
        self.assertEqual(self.post(data=self.data | {"password": "\u00e9" * 15}).status_code, 200)

    def test_change_strict_body_origin_and_csrf(self):
        other = self.start()
        self.client.cookies.clear()
        proof = self.start()
        before = self.security_state()
        for headers in ({"Origin": "null"}, {"Host": "other.invalid"}, {"X-HotelScope-Request": ""},
                        {"Origin": "http://localhost:5174"}, {"Sec-Fetch-Site": "same-site"}):
            self.change_error(self.post(CHANGE, REPLACEMENT, proof, **headers), 403)
        for token in (None, "wrong", other):
            self.change_error(self.post(CHANGE, REPLACEMENT, token), 403)
        for name in ("user_id", "session_id", "email", "role", "hotel_id"):
            self.change_error(self.post(CHANGE, REPLACEMENT | {name: str(uuid4())}, proof), 422)
        for field in REPLACEMENT:
            missing = REPLACEMENT.copy()
            del missing[field]
            self.change_error(self.post(CHANGE, missing, proof), 422)
            for value in (123, None, "x" * 513):
                self.change_error(self.post(CHANGE, REPLACEMENT | {field: value}, proof), 422)
        for content in (b"{", b'{"new_password":"a","new_password":"b"}', b" " * 16385):
            self.change_error(self.client.post("/auth/" + CHANGE, content=content, headers=HEADERS | {
                "Content-Type": "application/json", "X-CSRF-Token": proof,
            }), 422)
        self.change_error(self.post(CHANGE + "?id=x", REPLACEMENT, proof), 422)
        slash = self.post(CHANGE + "/", REPLACEMENT, proof)
        self.assertEqual(slash.status_code, 404)
        self.assertFalse(slash.history)
        self.assertTrue(before == self.security_state())

    def test_change_missing_invalid_expired_and_revoked_sessions(self):
        self.change_error(self.post(CHANGE, REPLACEMENT), 401)
        self.change_error(self.post(CHANGE, REPLACEMENT, Cookie=f"{COOKIE}=invalid"), 401)
        proof = self.start()
        cookie = f"{COOKIE}={self.client.cookies[COOKIE]}"
        self.assertEqual(self.post("logout", {}, proof).status_code, 204)
        self.change_error(self.post(CHANGE, REPLACEMENT, proof, Cookie=cookie), 401)
        secret, digest = sessions._generate()
        with self.owner.begin() as conn:
            conn.exec_driver_sql("""
                INSERT INTO auth_sessions
                SELECT gen_random_uuid(),%s,%s,t,t,t+interval '30 min',t+interval '8 hours',NULL,NULL
                FROM (SELECT now()-interval '31 minutes' t) base
            """, (self.subject, digest))
        value = secret.get_secret_value()
        self.change_error(self.post(CHANGE, REPLACEMENT, csrf(value), Cookie=f"{COOKIE}={value}"), 401)
        self.assertTrue(self.state().password_hash == self.current)

    def test_change_verifier_and_worker_failures(self):
        proof = self.start()
        self.seed_codes()
        for invalid in ("unsupported", "x" * 129):
            self.update(password_hash=invalid)
            before = self.security_state()
            self.change_error(self.post(CHANGE, REPLACEMENT, proof), 401)
            self.assertTrue(before == self.security_state())
        self.update(password_hash=self.current)
        before = self.security_state()
        native = low_level.lib
        with patch.object(low_level, "lib", wraps=native) as binding:
            binding.ARGON2_OK = native.ARGON2_OK
            binding.ARGON2_VERIFY_MISMATCH = native.ARGON2_VERIFY_MISMATCH
            binding.argon2_verify.return_value = native.ARGON2_MEMORY_ALLOCATION_ERROR
            self.change_error(self.post(CHANGE, REPLACEMENT, proof), 503)
            self.assertEqual(binding.argon2_verify.call_count, 1)
        with patch.object(passwords, "_hash", side_effect=RuntimeError(PASSWORD)):
            self.change_error(self.post(CHANGE, REPLACEMENT, proof), 503)
        self.assertTrue(before == self.security_state())
        self.assertEqual(self.me().status_code, 200)

    def test_change_shared_throttles_and_peer_refunds(self):
        throttle = self.auth.throttle
        with patch.object(throttle, "clock", lambda: 0), patch.object(throttle, "limits", Limits(
            requests=5, failures=1,
        )):
            proof = self.start()
            self.client.cookies.clear()
            second = self.start()
            self.change_error(self.post(CHANGE, REPLACEMENT, proof), 403)
            with patch.object(self.auth.service, "lookup", return_value=None):
                self.change_error(self.post(CHANGE, REPLACEMENT, second), 401)
            with patch.object(self.auth.service, "lookup", side_effect=credentials.CredentialsUnavailable()):
                self.change_error(self.post(CHANGE, REPLACEMENT, second), 503)
            self.assertFalse(throttle._accounts)
            self.change_error(self.post(CHANGE, REPLACEMENT | {"current_password": PASSWORD + "?"}, second), 401)
            blocked = self.post("logout-all", {"current_password": PASSWORD}, second)
            self.change_error(blocked, 429)
            self.assertEqual(blocked.headers["retry-after"], "30")
            with patch.object(self.auth.service, "lookup") as lookup:
                full = self.post(CHANGE, REPLACEMENT, second)
                self.change_error(full, 429)
                self.assertEqual(full.headers["retry-after"], "60")
                lookup.assert_not_called()
            self.change_error(self.post(), 429)
            self.assertTrue(all(r.revoked_at is None for r in self.rows()))

    def test_change_failed_commit_and_lost_acknowledgement(self):
        proof = self.start()
        self.seed_codes()
        before = self.security_state()
        dialect = self.engine.sync_engine.dialect
        commit = dialect.do_commit
        for lost in (False, True):
            calls = 0

            def interrupt(conn):
                nonlocal calls
                calls += 1
                if calls != 3 or lost:
                    commit(conn)
                if calls == 3:
                    raise RuntimeError(PASSWORD, proof, self.current)

            with (patch.object(dialect, "do_commit", interrupt), self.assertNoLogs("app", level="DEBUG"),
                  self.assertNoLogs("sqlalchemy.engine", level="DEBUG")):
                self.change_error(self.post(CHANGE, REPLACEMENT, proof), 503)
            self.assertEqual(calls, 3)
            self.assertFalse(self.auth.throttle._accounts)
            if not lost:
                self.assertTrue(before == self.security_state())
                self.assertEqual(self.me().status_code, 200)
        self.assertEqual(self.me().status_code, 401)
        self.assertEqual([e.event_type for e in self.events()], ["LOGIN", "PASSWORD_CHANGE"])
        self.assertTrue(all(code.used_at or code.revoked_at for code in self.codes()))
        self.assertEqual(self.post(data=self.data | {"password": PASSWORD + "!"}).status_code, 200)

    def test_change_vite_proxy_preserves_membership(self):
        with self.owner.begin() as conn:
            conn.exec_driver_sql("""
                WITH hotel AS (
                    INSERT INTO hotels(id,name,country_code,city,timezone,created_at,updated_at)
                    VALUES (gen_random_uuid(),'Change','TR','Synthetic','UTC',now(),now()) RETURNING id
                )
                INSERT INTO hotel_memberships(id,hotel_id,user_id,role_id,joined_at,created_at,updated_at)
                SELECT gen_random_uuid(),hotel.id,%s,roles.id,now(),now(),now()
                FROM hotel,roles WHERE code='HOTEL_MANAGER'
            """, (self.subject,))
        conn = http.client.HTTPConnection("frontend", 5173, timeout=8)
        self.addCleanup(conn.close)
        headers = HEADERS | {"Host": "localhost:5173", "Content-Type": "application/json"}
        conn.request("POST", "/api/auth/login", json.dumps(self.data), headers)
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        identity = json.load(response)
        self.assertEqual(len(identity["hotels"]), 1)
        headers["Cookie"] = response.headers["Set-Cookie"].split(";")[0]
        headers["X-CSRF-Token"] = identity["csrf_token"]
        conn.request("POST", "/api/auth/" + CHANGE, json.dumps(REPLACEMENT), headers)
        changed = conn.getresponse()
        self.assertEqual((changed.status, changed.read()), (204, b""))
        self.assertIn("Max-Age=0", changed.headers["set-cookie"])
        self.assertEqual(changed.headers["cache-control"], "no-store")
        conn.request("GET", "/api/auth/me", headers=headers)
        expired = conn.getresponse()
        expired.read()
        self.assertEqual(expired.status, 401)
        fresh = self.post(data=self.data | {"password": PASSWORD + "!"})
        self.assertEqual(fresh.json()["hotels"], identity["hotels"])
