import assert from "node:assert/strict"
import test from "node:test"
import { checkHealth } from "../src/health.ts"

const connected = { backend: "Connected", database: "Connected" }
const offline = { backend: "Unavailable", database: "Unknown" }
const ok = () => Response.json({ backend: "ok", database: "ok" })
const check = (timeout) => checkHealth(new AbortController().signal, timeout)

test("HTTP 200 reports two connected services", async (t) => {
  t.mock.method(globalThis, "fetch", ok)
  assert.deepEqual(await check(), connected)
})

test("HTTP 503 distinguishes database failure from backend failure", async (t) => {
  t.mock.method(globalThis, "fetch", () =>
    Response.json({ backend: "ok", database: "unavailable" }, { status: 503 }),
  )
  assert.deepEqual(await check(), { backend: "Connected", database: "Unavailable" })
})

test("network failure leaves the database status unknown", async (t) => {
  t.mock.method(globalThis, "fetch", () => Promise.reject(new TypeError("offline")))
  assert.deepEqual(await check(), offline)
})

test("invalid JSON from the proxy does not imply a database outage", async (t) => {
  t.mock.method(globalThis, "fetch", () => new Response("<html>Bad gateway</html>"))
  assert.deepEqual(await check(), offline)
})

test("a request that misses its deadline is aborted", async (t) => {
  let timedOut = false
  t.mock.method(globalThis, "fetch", (_, { signal }) => new Promise((resolve, reject) => {
    const pending = setTimeout(() => resolve(ok()), 1000)
    signal.addEventListener("abort", () => {
      clearTimeout(pending)
      timedOut = signal.reason.name === "TimeoutError"
      reject(signal.reason)
    }, { once: true })
  }))
  assert.deepEqual(await check(20), offline)
  assert.equal(timedOut, true)
})

test("a new successful check clears a previous outage", async (t) => {
  const request = t.mock.method(globalThis, "fetch", ok)
  request.mock.mockImplementationOnce(() => Promise.reject(new TypeError("offline")))
  assert.deepEqual(await check(), offline)
  assert.deepEqual(await check(), connected)
})
