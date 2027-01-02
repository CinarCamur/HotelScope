import assert from "node:assert/strict"
import test from "node:test"
import { build } from "vite"

test("production excludes the preview route, dashboard modules and sample data", async () => {
  const { output } = await build({
    mode: "production",
    envFile: false,
    logLevel: "error",
    build: { write: false },
  })
  const chunks = output.filter(file => file.type === "chunk")
  assert.ok(chunks.some(chunk => chunk.isEntry && chunk.code.includes("/api/auth/")))
  for (const chunk of chunks) {
    for (const id of chunk.moduleIds) {
      assert.doesNotMatch(id, /\/src\/preview\.(tsx|css)\b/i)
    }
  }

  for (const file of output) {
    const content = file.type === "chunk" ? file.code : file.source
    if (typeof content !== "string") continue
    for (const marker of ["/preview", "Preview sample dashboard", "Mira Bosphorus",
      "C-7421", "Air conditioning failure", "Add sample review", ".dashboard .ticket"]) {
      assert.ok(!content.includes(marker), `${file.fileName} contains ${marker}`)
    }
  }
})
