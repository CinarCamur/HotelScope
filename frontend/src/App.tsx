import { lazy, Suspense, useLayoutEffect, useState, type FormEvent } from "react"
import { ArrowRight, Building2, Eye, EyeOff, LayoutDashboard, LockKeyhole, Mail } from "lucide-react"
import { createSession, type AccountState } from "./auth"
import { Brand } from "./Brand"
import { HotelArt } from "./HotelArt"
import Status from "./Status"

const Preview = import.meta.env.DEV ? lazy(() => import("./Preview")) : null

type LoginProps = {
  onLogin: (email: string, password: string) => void
  busy: boolean
  error?: string
}

function Login({ onLogin, busy, error }: LoginProps) {
  const [visible, setVisible] = useState(false)

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const form = event.currentTarget
    const data = new FormData(form)
    form.password.value = ""
    onLogin(String(data.get("email")).trim(), String(data.get("password")))
  }

  return <form onSubmit={submit}>
    <h1>Welcome back</h1>
    <p>Sign in to your HotelScope account.</p>
    <label htmlFor="email">Work email</label>
    <div className="field"><Mail /><input id="email" name="email" type="email" placeholder="you@hotel.com" autoComplete="username" required /></div>
    <label htmlFor="password">Password</label>
    <div className="field"><LockKeyhole />
      <input id="password" name="password" type={visible ? "text" : "password"} placeholder="Enter your password" autoComplete="current-password" required />
      <button type="button" aria-label={visible ? "Hide password" : "Show password"} onClick={() => setVisible(!visible)}>
        {visible ? <EyeOff /> : <Eye />}
      </button>
    </div>
    {error && <p role="alert">{error}</p>}
    <button className="primary" disabled={busy}>{busy ? "Signing in…" : "Sign in"}<ArrowRight /></button>
  </form>
}

function Account() {
  const [state, setState] = useState<AccountState>({ phase: "checking" })
  const [session] = useState(() => createSession(setState))

  useLayoutEffect(() => {
    void session.start()
    return session.stop
  }, [session])

  return <main className="account">
    <div className="split">
      <div className="art"><Brand /><HotelArt /></div>
      <section>
        {state.phase === "checking" ? <p role="status">Checking session…</p> : state.phase === "authenticated" ? <>
          <h1>{state.user.display_name}</h1>
          <p>{state.user.hotels.length ? "Your hotel access" : "You have no active hotel memberships."}</p>
          {state.user.hotels.map(hotel => <div className="membership" key={hotel.hotel_id}>
            <Building2 /><div>{hotel.display_name}<small>{hotel.role_code.replaceAll("_", " ").toLowerCase()} {hotel.department_name}</small></div>
          </div>)}
          <button className="primary" onClick={session.signOut}>Sign out</button>
        </> : <>
          {state.notice && <p role="alert">{state.notice}</p>}
          <Login onLogin={session.signIn} busy={state.pending} error={state.error} />
        </>}
        {import.meta.env.DEV && (
          <a className="mt-[1.75em] flex items-center justify-center gap-[.75em] text-[.9em] font-medium text-primary" href="/preview">
            <LayoutDashboard /> Preview sample dashboard
          </a>
        )}
      </section>
    </div>
    <a href="/status">System status</a>
  </main>
}

export default function App() {
  if (location.pathname === "/status") return <Status />
  if (Preview && location.pathname === "/preview") {
    return <Suspense fallback={null}><Preview /></Suspense>
  }
  return <Account />
}
