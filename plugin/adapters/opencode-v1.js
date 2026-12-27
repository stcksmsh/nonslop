// The guards for OpenCode 1.x. `adapter.py opencode --config` prints the line that loads this file.
import { ask } from "./ask.js"

export const Nonslop = async ({ directory }) => ({
  "tool.execute.before": async (input, output) => {
    const reason = await ask({
      cwd: directory, tool_name: input.tool, tool_input: output.args, session_id: input.sessionID,
    })
    if (reason) throw new Error(reason)
  },
})
