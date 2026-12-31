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

from app.authentication import credentials, sessions
from app.authentication.throttle import Limits
from app.business.sessions import business_engine
from app.main import app
from tests.isolated import RUN_ID, check_url
from tests.test_session_service import PASSWORD, SessionFixtures


ORIGIN = "http://localhost:5173"
COOKIE = "hotelscope_session"
HEADERS = {"Origin": ORIGIN, "X-HotelScope-Request": "1"}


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
            "/health", "/auth/login", "/auth/me", "/auth/logout", "/auth/logout-all",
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
        proof = self.start()
        for _ in range(5):
            self.assertEqual(self.post("logout-all", {"current_password": PASSWORD + "!"}, proof).status_code, 401)
        self.assertEqual(self.post("logout-all", {"current_password": PASSWORD}, proof).status_code, 429)
        with patch.object(self.auth.throttle, "limits", Limits(requests=1)):
            self.assertEqual(self.post(**{"X-Forwarded-For": "192.0.2.1"}).status_code, 429)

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
        with patch.object(self.auth.service, "lookup", side_effect=credentials.CredentialsUnavailable()):
            self.assertEqual(self.me().status_code, 503)
            result = self.post("logout", {}, proof)
            self.assertEqual(result.status_code, 503)
            self.assertIn("Max-Age=0", result.headers["set-cookie"])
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

    def test_vite_proxy(self):
        conn = http.client.HTTPConnection("frontend", 5173, timeout=8)
        self.addCleanup(conn.close)
        headers = HEADERS | {"Host": "localhost:5173", "Content-Type": "application/json"}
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
