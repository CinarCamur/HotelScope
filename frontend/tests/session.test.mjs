import assert from "node:assert/strict"
import test from "node:test"
import { createSession } from "../src/auth.ts"

function account(name) {
  return {
    user_id: name, display_name: name, csrf_token: `proof-${name}`,
    hotels: [{ hotel_id: name, display_name: `Hotel ${name}`, role_code: "STAFF", department_name: null }],
  }
}

const alice = account("Alice")
const bob = account("Bob")

// Drive the registered browser callbacks directly. Each response waits for
// the production handler to finish, including JSON parsing and publication.
function setup(t) {
  const states = []
  const timers = new Set()
  const listeners = new Set()
  const session = createSession(state => states.push(state), {
    setTimeout(callback, delay) {
      assert.equal(delay, 60_000)
      timers.add(callback)
      return callback
    },
    clearTimeout: callback => timers.delete(callback),
    addEventListener(type, callback) {
      assert.equal(type, "focus")
      listeners.add(callback)
    },
    removeEventListener: (_, callback) => listeners.delete(callback),
  })
  t.after(session.stop)
  const requests = []
  t.mock.method(globalThis, "fetch", (url, options) => {
    const { resolve, promise } = Promise.withResolvers()
    requests.push({ url, options, resolve })
    return promise
  })

  function begin(trigger, endpoint = "me") {
    const index = requests.length
    const done = trigger()
    assert.equal(requests.length, index + 1)
    const request = requests[index]
    assert.equal(request.url, "/api/auth/" + endpoint)
    assert.equal(request.options.method, endpoint === "me" ? "GET" : "POST")
    return async (status, data) => {
      request.resolve(data ? Response.json(data, { status }) : new Response(null, { status }))
      await done
    }
  }

  function focus() {
    assert.equal(listeners.size, 1)
    return [...listeners][0]()
  }

  return {
    session, requests, states, timers, listeners, focus,
    state: () => states.at(-1),
    restore: () => begin(session.start),
    login: () => begin(() => session.signIn("staff@example.invalid", "synthetic"), "login"),
    logout: () => begin(session.signOut, "logout"),
    refocus: () => begin(focus),
    tick() {
      assert.equal(timers.size, 1)
      const [callback] = timers
      timers.delete(callback)
      return begin(callback)
    },
  }
}

test("HS47A-F01: timer success cannot suppress a newer focus failure", async t => {
  const app = setup(t)
  await app.restore()(200, alice)
  const timer = app.tick()
  const focus = app.refocus()
  const before = app.state()
  await timer(200, alice)
  assert.equal(app.state(), before)
  await focus(401)
  assert.equal(app.state().phase, "login")
  assert.match(app.state().notice, /session has ended/)
  assert.ok(!("user" in app.state()))
  assert.equal(app.timers.size, 0)
})

test("focus failure clears the projection before an older timer success arrives", async t => {
  const app = setup(t)
  await app.restore()(200, alice)
  const timer = app.tick()
  await app.refocus()(401)
  const cleared = app.state()
  await timer(200, alice)
  assert.equal(cleared.phase, "login")
  assert.equal(app.state(), cleared)
})

test("overlapping focus and timer reads keep only the newest successful projection", async t => {
  const app = setup(t)
  await app.restore()(200, alice)
  const focus = app.refocus()
  await app.tick()(200, bob)
  await focus(401)
  assert.deepEqual(app.state(), { phase: "authenticated", user: bob })
  assert.equal(app.timers.size, 1)
  const finish = app.logout()
  assert.equal(app.requests.at(-1).options.headers["X-CSRF-Token"], bob.csrf_token)
  await finish(204)
})

test("a StrictMode restoration still outstanding during logout cannot publish", async t => {
  const app = setup(t)
  const firstMount = app.restore()
  app.session.stop()
  await app.restore()(200, alice)
  const finishLogout = app.logout()
  assert.deepEqual(app.state(), { phase: "checking" })
  await firstMount(200, bob)
  app.focus()
  assert.equal(app.requests.length, 3)
  assert.deepEqual(app.state(), { phase: "checking" })
  await finishLogout(204)
  assert.equal(app.state().phase, "login")
  assert.equal(app.state().notice, undefined)
})

test("logout immediately invalidates a pending passive read even before the POST settles", async t => {
  const app = setup(t)
  await app.restore()(200, alice)
  const pending = app.refocus()
  const finishLogout = app.logout()
  assert.equal(app.timers.size, 0)
  await pending(200, alice)
  assert.deepEqual(app.state(), { phase: "checking" })
  await finishLogout(503)
  assert.equal(app.state().phase, "login")
  assert.match(app.state().notice, /may still be active/)
  assert.equal(app.requests.length, 3)
})

test("a late successful revalidation cannot undo completed logout", async t => {
  const app = setup(t)
  await app.restore()(200, alice)
  const pending = app.tick()
  await app.logout()(204)
  const signedOut = app.state()
  await pending(200, alice)
  assert.equal(signedOut.phase, "login")
  assert.equal(app.state(), signedOut)
  assert.equal(app.timers.size, 0)
})

test("a new login keeps its memberships and CSRF proof despite an old account response", async t => {
  const app = setup(t)
  await app.restore()(200, alice)
  const pending = app.refocus()
  await app.logout()(204)
  await app.login()(200, bob)
  await pending(200, alice)
  assert.deepEqual(app.state(), { phase: "authenticated", user: bob })
  const finish = app.logout()
  const proofs = app.requests.filter(r => r.url.endsWith("/logout")).map(r => r.options.headers["X-CSRF-Token"])
  assert.deepEqual(proofs, [alice.csrf_token, bob.csrf_token])
  await finish(204)
})

test("a failure from the previous account cannot clear a subsequent login", async t => {
  const app = setup(t)
  await app.restore()(200, alice)
  const pending = app.tick()
  await app.logout()(204)
  await app.login()(200, bob)
  await pending(401)
  assert.deepEqual(app.state(), { phase: "authenticated", user: bob })
})

test("an outage removes protected state without claiming the session expired", async t => {
  const app = setup(t)
  await app.restore()(200, alice)
  await app.refocus()(503)
  assert.equal(app.state().phase, "login")
  assert.match(app.state().notice, /unavailable/)
  assert.ok(!("user" in app.state()))
  app.focus()
  await app.session.signOut()
  assert.equal(app.requests.length, 2)
})

test("unmount removes listeners, cancels polling and ignores pending results", async t => {
  const app = setup(t)
  await app.restore()(200, alice)
  const pending = app.refocus()
  app.session.stop()
  const count = app.states.length
  assert.equal(app.timers.size, 0)
  assert.equal(app.listeners.size, 0)
  await pending(200, bob)
  assert.equal(app.states.length, count)
  assert.equal(app.timers.size, 0)
})

test("login cannot be duplicated, automatically replayed or applied after unmount", async t => {
  const app = setup(t)
  await app.restore()(401)
  assert.equal(app.state().notice, undefined)
  const attempt = app.login()
  app.session.signIn("staff@example.invalid", "synthetic")
  await attempt(503)
  assert.equal(app.requests.length, 2)
  assert.match(app.state().error, /unavailable/)
  await app.login()(401)
  assert.match(app.state().error, /email and password/)
  const retry = app.login()
  app.session.stop()
  const count = app.states.length
  await retry(200, bob)
  assert.equal(app.states.length, count)
})
