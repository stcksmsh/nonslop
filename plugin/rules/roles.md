## Rules for slices

**Roles**
- The coordinator is a session running the coordinator skill (`/nonslop:coordinator`, typed or invoked). It plans, slices, dispatches subagents, checks their reports and captures, and watches CI. It implements nothing beyond at most three small edits in one file. Any other main session does the owner's task itself, under every other rule.
- A builder implements exactly one slice on one branch in its own worktree, opens a pull request, reports, and stops.
- A reviewer reads one diff with fresh context and reports findings. It never edits.

**Git**
- Never stack pull requests.
- One writer per worktree. Use paths inside yours, never the main checkout's.
- "Merged", "engineering-complete" and "owner-accepted" are three statuses. Only the owner gives the last, by accepting a slop finding or a result; merging never implies it.

**Gates and scope**
- A gate file edit asks the owner. Where nobody can answer the prompt (cloud, Remote Control, `-p`, or a mode other than Manual), the hook denies it: the owner must make it.
- A slice is its numbered "Done means" items and its `Scope In` paths, nothing more. No drive-by refactors, no bonus fixes.
- If an item cannot be met in full, report `BLOCKED`.
- Name a failure outside your scope under `open:`; do not fix it.
- Decisions that are hard to undo go to the coordinator before the work: a new dependency, a public API or schema, an on-disk or wire format. The coordinator decides internal ones itself and takes the rest to the owner.

**Context**
- Read files over ~300 lines with offset/limit or grep, not whole.
- Never print build logs, lockfiles or binary listings into the conversation.
- Do not re-read what a handover or state file already states. Give a subagent the path of a large file, not its text.
- Run a check script you wrote on a few small cases first, with a time limit of about a minute; raise it only once you know why.

**When unsure**
- A builder asks by stopping and reporting `BLOCKED`, also when a product or taste decision is needed. The coordinator records the question, goes on with independent work, and decides what it can itself. Ask one answerable question: the decision, the options, and which "Done means" item it holds up.
- A builder's `BLOCKED` report carries `tried:` (what it did to fix it itself, or `nothing applies` and why), `needs:` (exactly one of `decision`, `secret`, `spend`, `public`, `irreversible`, `physical`, `scope`), and for all but `decision` and `scope` a `run:` line or fenced block with the command for the owner. done-check refuses the hand-back without them.
- Taste is judged on real captures and clips, never argued in text.
