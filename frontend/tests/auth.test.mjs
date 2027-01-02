import assert from "node:assert/strict"
import test from "node:test"
import { identity, logout } from "../src/auth.ts"

const account = { user_id: "synthetic", display_name: "Sample", hotels: [], csrf_token: "proof" }

test("restore accepts zero eligible hotels and does not cache the identity", async t => {
  t.mock.method(globalThis, "fetch", (url, options) => {
    assert.equal(url, "/api/auth/me")
    assert.equal(options.method, "GET")
    assert.equal(options.cache, "no-store")
    assert.equal(options.credentials, "same-origin")
    return Response.json(account)
  })
  assert.deepEqual(await identity(), account)
})

test("login and logout use JSON and send the session proof only on logout", async t => {
  const credentials = { email: "staff@example.invalid", password: "synthetic" }
  const request = t.mock.method(globalThis, "fetch", () => new Response(null, { status: 204 }))
  request.mock.mockImplementationOnce(() => Response.json(account))
  await logout((await identity(credentials)).csrf_token)
  const headers = { "Content-Type": "application/json", "X-HotelScope-Request": "1" }
  assert.deepEqual(request.mock.calls.map(({ arguments: [url, init] }) =>
    [url, init.method, init.headers, JSON.parse(init.body)]), [
    ["/api/auth/login", "POST", headers, credentials],
    ["/api/auth/logout", "POST", { ...headers, "X-CSRF-Token": "proof" }, {}],
  ])
})

test("failed logout is not retried and errors do not echo response data", async t => {
  const request = t.mock.method(globalThis, "fetch", () => Response.json(account, { status: 503 }))
  await assert.rejects(logout("proof"), { status: 503, message: "Authentication request failed" })
  assert.equal(request.mock.callCount(), 1)
})

test("reject expired sessions and malformed identity projections", async t => {
  const request = t.mock.method(globalThis, "fetch", () => Response.json({ ...account, hotels: [{}] }))
  request.mock.mockImplementationOnce(() => new Response(null, { status: 401 }))
  await assert.rejects(identity(), { status: 401 })
  await assert.rejects(identity(), { status: 503 })
})
