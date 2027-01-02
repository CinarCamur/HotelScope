type Hotel = {
  hotel_id: string
  display_name: string
  role_code: string
  department_name: string | null
}

export type Identity = {
  user_id: string
  display_name: string
  hotels: Hotel[]
  csrf_token: string
}

export class AuthError extends Error {
  status: number
  constructor(status: number) {
    super("Authentication request failed")
    this.status = status
  }
}

async function request(path: string, body?: object, csrf?: string) {
  const response = await fetch("/api/auth/" + path, {
    method: body ? "POST" : "GET",
    cache: "no-store",
    credentials: "same-origin",
    redirect: "error",
    signal: AbortSignal.timeout(15000),
    headers: body && {
      "Content-Type": "application/json",
      "X-HotelScope-Request": "1",
      ...(csrf && { "X-CSRF-Token": csrf }),
    },
    body: body && JSON.stringify(body),
  })
  if (response.status !== (path === "logout" ? 204 : 200)) throw new AuthError(response.status)
  return response
}

export async function identity(credentials?: { email: string; password: string }): Promise<Identity> {
  const response = await request(credentials ? "login" : "me", credentials)
  const data = await response.json()
  if (typeof data?.csrf_token !== "string" || !data.csrf_token ||
      typeof data.user_id !== "string" || !data.user_id || typeof data.display_name !== "string" ||
      !Array.isArray(data.hotels) || !data.hotels.every((hotel: Hotel) =>
        typeof hotel?.hotel_id === "string" && typeof hotel.display_name === "string" &&
        typeof hotel.role_code === "string" && (hotel.department_name === null || typeof hotel.department_name === "string")
      )) throw new AuthError(503)
  return data
}

export async function logout(csrf: string) {
  await request("logout", {}, csrf)
}

export type AccountState =
  | { phase: "checking" }
  | { phase: "login"; pending: boolean; notice?: string; error?: string }
  | { phase: "authenticated"; user: Identity }

function loginError(status: number) {
  if (status === 429) return "Too many attempts. Wait a minute and try again."
  if (status === 401 || status === 422) return "Check your email and password and try again."
  return "Sign-in is unavailable. Check your connection or contact your administrator."
}

// One coordinator per mounted account. Only the most recently started request
// may publish a result, even when focus and the timer fire in the same render.
export function createSession(update: (state: AccountState) => void, browser = window) {
  let generation = 0
  let current: AccountState | undefined
  let timer: number | undefined

  function publish(state: AccountState) {
    current = state
    browser.clearTimeout(timer)
    if (state.phase === "authenticated") {
      timer = browser.setTimeout(revalidate, 60_000)
    }
    update(state)
  }

  async function identify(credentials?: { email: string; password: string }) {
    const request = ++generation
    const restoring = current?.phase === "checking"
    let user: Identity
    try {
      user = await identity(credentials)
    } catch (error) {
      if (request !== generation) return
      const status = error instanceof AuthError ? error.status : 0
      if (credentials) {
        publish({ phase: "login", pending: false, error: loginError(status) })
      } else if (status === 401) {
        const notice = restoring ? undefined : "Your session has ended. Please sign in again."
        publish({ phase: "login", pending: false, notice })
      } else {
        publish({ phase: "login", pending: false, notice: "Session verification is unavailable. Please try again later." })
      }
      return
    }
    if (request === generation) publish({ phase: "authenticated", user })
  }

  function revalidate() {
    if (current?.phase === "authenticated") return identify()
  }

  function start() {
    publish({ phase: "checking" })
    browser.addEventListener("focus", revalidate)
    return identify()
  }

  function stop() {
    ++generation
    current = undefined
    browser.clearTimeout(timer)
    browser.removeEventListener("focus", revalidate)
  }

  function signIn(email: string, password: string) {
    if (current?.phase !== "login" || current.pending) return
    publish({ phase: "login", pending: true })
    return identify({ email, password })
  }

  async function signOut() {
    if (current?.phase !== "authenticated") return
    const request = ++generation
    const proof = current.user.csrf_token
    // Discard the entire projection and block passive reads before sending the POST.
    publish({ phase: "checking" })
    let notice: string | undefined
    try {
      await logout(proof)
    } catch {
      notice = "Sign-out could not be confirmed. Your server session may still be active."
    }
    if (request === generation) publish({ phase: "login", pending: false, notice })
  }

  return { start, stop, signIn, signOut }
}
