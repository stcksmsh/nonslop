// Puts one OpenCode tool call to the guards and returns why it is refused, or "". Any failure is a refusal.
import { spawn } from "node:child_process"
import { fileURLToPath } from "node:url"

const adapter = fileURLToPath(new URL("../scripts/adapter.py", import.meta.url))
const python = process.platform === "win32" ? "python" : "python3"

export function ask(call) {
  return new Promise((resolve) => {
    const failed = (why) => resolve(`nonslop: this call was not checked, so it is refused (${why}).`)
    const harmless = (process.env.NONSLOP_HARMLESS ?? "").split(" ").filter(Boolean)
    const child = spawn(python, [adapter, "opencode", ...harmless.flatMap((name) => ["--harmless", name])])
    let out = ""
    let err = ""
    child.stdout.on("data", (data) => (out += data))
    child.stderr.on("data", (data) => (err += data))
    child.on("error", (error) => failed(error.message))
    child.stdin.on("error", () => {}) // a program that ended early is reported by its exit code
    child.on("close", (code) => {
      if (code !== 0) return failed(err.trim().slice(-300) || `exit code ${code}`)
      try {
        const answer = JSON.parse(out)
        if (answer.decision === "allow") return resolve("")
        resolve(answer.reason || "nonslop: refused")
      } catch (error) {
        failed(error.message)
      }
    })
    child.stdin.end(JSON.stringify(call))
  })
}
