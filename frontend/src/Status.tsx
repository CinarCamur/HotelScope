import { useEffect, useState } from "react"
import { Database, RefreshCw, Server, type LucideIcon } from "lucide-react"
import { Card, CardContent } from "@/components/ui/card"
import { Brand } from "./Brand"
import { cn } from "@/lib/utils"
import { checkHealth, type Health, type Status } from "@/health"

const colors: Record<Status, string> = {
  Checking: "bg-white/5 text-muted-foreground",
  Connected: "bg-emerald-400/10 text-emerald-300",
  Unavailable: "bg-rose-400/10 text-rose-300",
  Unknown: "bg-amber-400/10 text-amber-300",
}

type ServiceProps = {
  icon: LucideIcon
  name: string
  technology: string
  status: Status
}

function Service({ icon: Icon, name, technology, status }: ServiceProps) {
  return (
    <div className="flex items-center gap-3 py-5 sm:gap-4 sm:py-6">
      <div className="rounded-xl bg-primary/10 p-2.5 text-primary">
        <Icon size={21} aria-hidden />
      </div>
      <div className="grow">
        <h2 className="font-semibold">{name}</h2>
        <p className="text-sm text-muted-foreground">{technology}</p>
      </div>
      <span className={cn("flex items-center gap-2 rounded-full px-3 py-1.5 text-xs font-medium", colors[status])}>
        <span className="size-1.5 rounded-full bg-current" />
        {status}
      </span>
    </div>
  )
}

export default function Status() {
  const [health, setHealth] = useState<Health>({ backend: "Checking", database: "Checking" })
  const [checked, setChecked] = useState<Date>()
  const [refreshing, setRefreshing] = useState(true)

  useEffect(() => {
    if (!refreshing) {
      const timer = setTimeout(() => setRefreshing(true), 15000)
      return () => clearTimeout(timer)
    }

    const controller = new AbortController()
    // Allow for database initialization on the first check only.
    const retryUntil = performance.now() + 5000
    let retry: number | undefined
    async function refresh() {
      const result = await checkHealth(controller.signal)
      if (controller.signal.aborted) return
      if (!checked && result.backend === "Unavailable" && performance.now() < retryUntil) {
        retry = window.setTimeout(refresh, 1000)
        return
      }
      setHealth(result)
      setChecked(new Date())
      setRefreshing(false)
    }

    void refresh()
    return () => {
      clearTimeout(retry)
      controller.abort()
    }
  }, [refreshing, checked])

  return (
    <main className="mx-auto flex min-h-dvh max-w-xl flex-col justify-center px-4 py-10">
      <header className="mb-8 flex items-center gap-2.5">
        <a href="/"><Brand /></a>
        <span className="ml-auto text-sm text-muted-foreground">Local development</span>
      </header>
      <Card className="gap-0 overflow-hidden rounded-2xl py-0">
        <CardContent className="px-4 sm:px-7">
          <div className="flex items-center justify-between border-b py-6">
            <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">System status</h1>
            <button
              className="flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-2 text-sm font-medium shadow-xs hover:bg-white/5 disabled:cursor-wait"
              disabled={refreshing}
              onClick={() => setRefreshing(true)}
            >
              <RefreshCw size={15} className={refreshing ? "motion-safe:animate-spin" : ""} aria-hidden />
              Refresh
            </button>
          </div>
          <div className="divide-y" aria-live="polite">
            <Service icon={Server} name="Backend API" technology="FastAPI" status={health.backend} />
            <Service icon={Database} name="Database" technology="PostgreSQL" status={health.database} />
          </div>
        </CardContent>
        <footer className="flex flex-wrap justify-between gap-2 border-t bg-white/5 px-4 py-4 text-xs text-muted-foreground sm:px-7">
          <span>{checked ? `Last checked at ${checked.toLocaleTimeString()}` : "Checking connections…"}</span>
          <span>Updates every 15s</span>
        </footer>
      </Card>
    </main>
  )
}
