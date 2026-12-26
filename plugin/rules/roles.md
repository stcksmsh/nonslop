## Rules for coordinating, building and reviewing slices

**Roles**
- The coordinator is a session running the coordinator skill (`/nonslop:coordinator`, typed or invoked). It plans, slices, dispatches subagents, checks their reports and captures, and watches CI. It implements nothing beyond at most three small edits in one file. Any other main session does the owner's task itself, under every other rule.
- A builder implements exactly one slice on one branch in its own worktree, opens a pull request, reports, and stops.
- A reviewer reads one diff with fresh context and reports findings. It never edits.

**Git**
- Subagents never merge; the coordinator merges only as the merge policy says.
- Never stack pull requests. Every slice branches from the default branch on the remote, after `git fetch`. A local default branch may be stale; do not read or branch from it.
- One writer per worktree. Stay in yours: use paths inside it, never the main checkout's.
- "Merged", "engineering-complete" and "owner-accepted" are three separate statuses. Only the owner gives the last one, by accepting a slop finding or a result; merging never implies it.

**Gates and scope**
- A gate file edit asks the owner where a person answers the permission prompt. Where nobody can (cloud, Remote Control, `-p`, or a mode other than Manual), the hook denies it: hand the owner a command that makes the change.
- A slice is its numbered "Done means" items and its `Scope In` paths, nothing more. No drive-by refactors, no bonus fixes.
- Never deliver less than an item says and call it done: no "for now", "simplified", "static version", "will be wired later". If an item cannot be met, report `BLOCKED`.
- Name a failure outside your scope under `open:`; do not fix it.
- Decisions that are hard to undo go to the coordinator before the work, not after: a new dependency, a public API or schema, an on-disk or wire format. The coordinator decides internal ones (dependency, file format, schema of its own scratch) itself; only public API, releases, new paid services or spend, and product or taste go to the owner.

**Context**
- Read files over ~300 lines with offset/limit or grep, not whole.
- Never print build logs, lockfiles or binary listings into the conversation.
- Do not re-read what a handover or state file already states. Do not paste large files into a subagent's prompt: give the path.
- Run a check script you wrote on a few small cases first and give it a time limit of about a minute; raise it only once you know why it needs longer.

**When unsure**
- If a question is ambiguous and the answer changes what you would build, or a product or taste decision is needed, a builder stops and reports `BLOCKED` instead of guessing; the coordinator records the question and goes on with independent work, and decides what it can itself. Ask one answerable question: the decision, the options, and which "Done means" item it holds up.
- A builder's `BLOCKED` report carries `tried:` (what it did to fix it itself, or `tried: nothing applies` and why), `needs:` (exactly one of `decision`, `secret`, `spend`, `public`, `irreversible`, `physical`, `scope`), and for `secret`, `spend`, `public`, `irreversible` or `physical` a `run:` line or fenced block with the command for the owner. done-check refuses a `BLOCKED` hand-back without them.
- Taste is never argued in text. It is judged on real captures and clips.
