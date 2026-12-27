// The guards for OpenCode 2.x. `adapter.py opencode --config` prints the line that loads this file.
import { ask } from "./ask.js"

export default {
  id: "nonslop",
  async setup(ctx) {
    await ctx.tool.hook("execute.before", async (event) => {
      const reason = await ask({
        cwd: ctx.location.directory, tool_name: event.tool, tool_input: event.input, session_id: event.sessionID,
      })
      if (reason) throw new Error(reason)
    })
  },
}
