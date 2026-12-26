export type Status = "Checking" | "Connected" | "Unavailable" | "Unknown"
export type Health = { backend: Status; database: Status }

export async function checkHealth(signal: AbortSignal, timeoutMs = 6000): Promise<Health> {
  const timeout = AbortSignal.timeout(timeoutMs)
  try {
    const response = await fetch("/api/health", { signal: AbortSignal.any([signal, timeout]) })
    const data = await response.json()
    if (response.status === 200 && data.backend === "ok" && data.database === "ok") {
      return { backend: "Connected", database: "Connected" }
    }
    if (response.status === 503 && data.backend === "ok" && data.database === "unavailable") {
      return { backend: "Connected", database: "Unavailable" }
    }
  } catch {
    // A proxy error or timeout tells us nothing about PostgreSQL.
  }
  return { backend: "Unavailable", database: "Unknown" }
}
