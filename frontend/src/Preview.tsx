import { useEffect, useRef, useState, type ReactNode } from "react"
import {
  BedDouble, Bell, Building2, CalendarDays, ChartNoAxesColumn, ChevronDown, ChevronRight,
  CircleAlert, Clock, ConciergeBell, House, Layers, Menu, MessageCircle, MessageSquare,
  Plus, Search, Settings, TriangleAlert, Users, Wrench, X, Zap,
} from "lucide-react"
import { Brand } from "./Brand"
import "./preview.css"

const pages = [
  ["Overview", House], ["Reviews", MessageCircle], ["Complaints", TriangleAlert],
  ["Departments", Layers], ["Reports", ChartNoAxesColumn], ["Settings", Settings],
] as const
const departments = [
  ["Maintenance", Wrench, 9, 5], ["Housekeeping", BedDouble, 7, 4],
  ["Food & Beverage", ConciergeBell, 4, 2], ["Front Office", Layers, 3, 2], ["Others", Users, 1, 1],
] as const
const tickets = [
  { id: "C-7421", title: "Air conditioning failure", review: "The air conditioning stopped working overnight.", time: 12, critical: true },
  { id: "C-7418", title: "Room not cleaned", review: "Our room was still not cleaned when we returned.", time: 28, critical: false },
  { id: "C-7415", title: "Breakfast delay", review: "We waited nearly an hour for breakfast.", time: 45, critical: false },
]
const metrics = [
  ["Reviews", MessageSquare, 128, "var(--primary)", "0,25 16,22 30,13 44,20 59,16 72,9 86,15 99,4 116,9"],
  ["Open complaints", TriangleAlert, 24, "var(--danger)", "0,25 16,21 30,13 46,19 60,15 75,7 90,16 106,9 116,10"],
  ["Pending approval", Clock, 6, "var(--success)", "0,25 16,23 30,15 44,20 59,13 76,19 90,15 102,8 116,12"],
  ["SLA at risk", Zap, 3, "#ff6675", "0,25 14,21 30,24 45,13 59,18 74,14 85,6 98,17 110,12 116,14"],
] as const

function Metrics({ added }: { added: number }) {
  return <section className="metrics panel" aria-label="Weekly summary">
    {metrics.map(([label, Icon, value, color, points], i) => <div key={label}>
      <span><Icon />{label}</span>
      <div><strong>{value + (i === 0 ? added : 0)}</strong>
        <svg aria-hidden="true" viewBox="0 0 116 36">
          <defs><linearGradient id={`fill-${i}`} x2="0" y2="1">
            <stop stopColor={color} stopOpacity=".18" /><stop offset="1" stopColor={color} stopOpacity="0" />
          </linearGradient></defs>
          <polygon points={points + " 116,36 0,36"} fill={`url(#fill-${i})`} />
          <polyline points={points} stroke={color} strokeLinejoin="round" strokeWidth="2.3" fill="none" />
        </svg>
      </div>
    </div>)}
  </section>
}

const days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
const series = [
  { name: "New complaints", values: [12, 18, 14, 16, 20, 26, 22], color: "var(--primary)" },
  { name: "Resolved complaints", values: [8, 11, 12, 13, 17, 19, 20], color: "var(--success)" },
]

function Trend() {
  return <section className="panel chart">
    <header><h2>Complaints trend</h2>
      {series.map(line => <small key={line.name}><i style={{ background: line.color }} />{line.name}</small>)}
    </header>
    <div className="plot">
      {[0,5,10,15,20,25,30].map(n => <span key={n} style={{ bottom: n / 30 * 100 + "%" }}>{n}</span>)}
      {days.map((day, i) => <b key={day} style={{ left: 3 + i * 94 / 6 + "%" }}>{day}</b>)}
      <svg viewBox="0 0 600 210" preserveAspectRatio="none" role="img" aria-label={series.map(s => s.name + " Monday to Sunday " + s.values.join(", ")).join(". ")}>
        {series.map(({ values, color, name }) => <g key={name} stroke={color}>
          <polyline points={values.map((n,i) => `${18+i*94},${210-n*7}`).join(" ")} fill="none" strokeWidth="3" vectorEffect="non-scaling-stroke" />
          {values.map((n,i) => <circle key={i} cx={18+i*94} cy={210-n*7} r="5" fill={color}><title>{days[i]} · {name} · {n}</title></circle>)}
        </g>)}
      </svg>
    </div>
  </section>
}

function Departments() {
  return <section className="panel breakdown">
    <h2>Complaints by department</h2>
    {departments.map(([name, Icon, count, critical]) => <div key={name}>
      <Icon />{name}
      <div className="bar" title={`${critical} critical, ${count-critical} high`}>
        <i style={{ width: critical / 24 * 100 + "%" }} />
        <i style={{ width: (count-critical) / 24 * 100 + "%" }} />
      </div>
      <span>{count}</span>
    </div>)}
  </section>
}

function Modal({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => { dialog.current?.showModal() }, [])
  return <dialog ref={dialog} onClose={close} aria-label={title}>
    <header><h2>{title}</h2><button onClick={close} aria-label="Close"><X /></button></header>
    {children}
  </dialog>
}

export default function Preview() {
  const [page, setPage] = useState("Overview")
  const [menu, setMenu] = useState(false)
  const [modal, setModal] = useState("")
  const [query, setQuery] = useState("")
  const [added, setAdded] = useState<string[]>([])
  const search = useRef<HTMLInputElement>(null)
  const overview = page === "Overview"
  const selected = tickets.find(ticket => ticket.id === modal)
  const matches = (value: string) => value.toLowerCase().includes(query.toLowerCase().trim())
  const results = tickets.filter((t,i) => matches([t.id,t.title,t.review,departments[i][0]].join(" ")))
  const reviews = [...added, ...tickets.map(t => t.review)].filter(matches)
  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault()
        search.current?.focus()
      }
      if (event.key === "Escape") setMenu(false)
    }
    window.addEventListener("keydown", shortcut)
    return () => window.removeEventListener("keydown", shortcut)
  }, [])

  function navigate(name: string) {
    setPage(name)
    setMenu(false)
    setQuery("")
    setModal("")
  }

  return <div className="dashboard">
    {menu && <button className="scrim" aria-label="Close navigation" onClick={() => setMenu(false)} />}
    <aside className={menu ? "open" : ""}>
      <Brand />
      <nav>{pages.map(([name, Icon]) => <button key={name} aria-current={page === name ? "page" : undefined} onClick={() => navigate(name)}>
        <Icon />{name}
      </button>)}</nav>
      <a href="/">Sample data · Exit preview</a>
    </aside>
    <div className="workspace">
      <header className="toolbar">
        <button className="mobile" aria-label="Open navigation" onClick={() => setMenu(true)}><Menu /></button>
        <button className="control hotel" onClick={() => setModal("Sample hotel")}><Building2 />Mira Bosphorus<ChevronDown /></button>
        <div className="field search"><Search />
          <input type="search" ref={search} aria-label="Search reviews and complaints" placeholder="Search reviews, complaints…" value={query} onChange={e => setQuery(e.target.value)} />
          <kbd>Ctrl K</kbd>
        </div>
        <button className="bell" aria-label="At-risk complaints" onClick={() => setModal("At-risk complaints")}><Bell /></button>
        <button className="profile" onClick={() => setModal("Preview account")}><b>CC</b><span>Hotel Manager</span><ChevronDown /></button>
      </header>
      <main>
        <header className="page-heading">
          <h1>{query ? "Search results" : page}</h1>
          <button className="control" onClick={() => setModal("Reporting period")}><CalendarDays />Last 7 days<ChevronDown /></button>
          <button className="primary" onClick={() => setModal("Add review")}><Plus />Add review</button>
        </header>
        {overview && !query && <Metrics added={added.length} />}
        {(query || page === "Reviews") && <section className="panel stack">
          <h2>Sample reviews</h2>
          {reviews.map((review,i) => <p key={i}>{review}</p>)}
          {!reviews.length && <p>No matching reviews</p>}
        </section>}
        {(query || overview || page === "Complaints") && <section className="panel attention">
          <h2>{query ? "Complaints" : "Needs attention"}</h2>
          <div className="ticket headings"><span>ID</span><span>Issue</span><span>Department</span><span>Severity</span><span>Time left</span></div>
          {results.map(t => {
            const [department, Icon] = departments[tickets.indexOf(t)]
            return <button className={`ticket ${t.critical ? "critical" : ""}`} key={t.id} onClick={() => setModal(t.id)}>
              <span>#{t.id}</span>
              <strong>{t.critical ? <CircleAlert /> : <TriangleAlert />}{t.title}</strong>
              <span><Icon />{department}</span>
              <em>{t.critical ? "Critical" : "High"}</em>
              <em><Clock />{t.time} min</em><ChevronRight />
            </button>
          })}
          {!results.length && <p>No matching complaints</p>}
        </section>}
        {!query && (overview || page === "Reports") && <div className="charts"><Trend /><Departments /></div>}
        {!query && page === "Departments" && <Departments />}
        {!query && page === "Settings" && <section className="panel stack"><h2>Preview settings</h2><p>All sample changes are temporary.</p>
          <button className="control" onClick={() => setAdded([])} disabled={!added.length}>Clear added reviews ({added.length})</button>
          <a href="/">Exit preview</a></section>}
      </main>
    </div>
    {modal && <Modal title={selected ? selected.title : modal} close={() => setModal("")}>
      {selected && <><p>#{selected.id} · {departments[tickets.indexOf(selected)][0]} · {selected.time} min left</p><p>{selected.review}</p></>}
      {modal === "At-risk complaints" && tickets.map(t => <button className="control" key={t.id} onClick={() => setModal(t.id)}>{t.title} · {t.time} min</button>)}
      {modal === "Sample hotel" && <p>Mira Bosphorus is the only hotel in this preview.</p>}
      {modal === "Reporting period" && <p>This sample covers one week, Monday through Sunday. All times are fixed.</p>}
      {modal === "Preview account" && <><p>Hotel Manager · Sample data</p><a href="/">Exit preview</a></>}
      {modal === "Add review" && <form onSubmit={event => {
        event.preventDefault()
        const review = String(new FormData(event.currentTarget).get("review")).trim()
        if (!review) return
        setAdded([review, ...added])
        navigate("Reviews")
      }}>
        <p>Use fictional feedback only. This sample clears on reload.</p>
        <label htmlFor="review">Guest review</label>
        <textarea required name="review" id="review" rows={4} maxLength={2000} />
        <button className="primary">Add sample review</button>
      </form>}
    </Modal>}
  </div>
}
