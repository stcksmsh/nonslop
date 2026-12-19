## Rules for every agent in a project wired to nonslop

**Roles**
- The coordinator plans, slices, dispatches subagents, checks their reports and captures, and watches CI. It does no implementation itself unless the change is truly minimal and quick: at most three small edits in one file.
- A builder implements exactly one slice on one branch in its own worktree, opens a pull request, reports, and stops.
- A reviewer reads one diff with fresh context and reports findings. It never edits.

**Git**
- Subagents never merge; the coordinator merges only as the merge policy says. Never force-push. Never rebase or amend pushed commits: update with `git merge origin/<default>` and add new commits. Never push to the default branch.
- Never stack pull requests. Every slice branches from the default branch on the remote, after `git fetch`. A local default branch may be stale; do not read or branch from it.
- One writer per worktree. Stay in yours: use paths inside it, never the main checkout's.
- Never `git add -A` or `git add -f`. Add the files you changed by name.
- In a worktree, never `git stash`, `git clean`, `git reset --hard` or `git checkout -- .`: the stash is shared between worktrees and the others delete work that may not be yours.
- Never remove a worktree that has uncommitted changes or unpushed commits.
- "Merged", "engineering-complete" and "owner-accepted" are three separate statuses. Only the owner gives the last one: owner-accepted is the owner's decision to accept a slop finding or a result, and merging never implies it.

**Gates**
- Failures in your scope and findings on your lines are yours: fix them, do not report them. Report only out-of-scope files, owner calls, findings shown wrong.
- Never weaken a gate to get past it: no new lint suppressions, no skipped, renamed or deleted tests, no removed assertions, no assertion that cannot fail, no edits to lint, test, CI or hook configuration without the owner's approval of that one edit, no `--no-verify`.
- A gate file edit asks the owner where a person answers the permission prompt. Where nobody can (cloud, Remote Control, `-p`, or a mode other than Manual), the hook denies it: hand the owner a ready-to-run script or command that makes the change, not manual steps.
- If a command is denied, do not retry it or find another route. Report what you needed.
- If a helper or gate command fails, read what it printed and fix the cause. Do not run the same command again hoping for a different result.
- A check you did not run is not a check that passed. Report only results you saw.

**Scope**
- A slice is its numbered "Done means" items and its `Scope In` paths, nothing more. No drive-by refactors, no bonus fixes.
- Never deliver less than an item says and call it done: no "for now", "simplified", "static version", "will be wired later". If an item cannot be met, report `BLOCKED`.
- A failure that was there before your change is not yours to fix: name it under `open:`.
- Decisions that are hard to undo go to the coordinator before the work, not after: a new dependency, a public API or schema, an on-disk or wire format. The coordinator decides internal ones (internal dependency, internal file format, schema of its own scratch) itself; only public API, releases, new paid services or spend, and product or taste go to the owner.
- If installing a package fails, stop. Never substitute a similarly named package.

**Context**
- Preserve context, always. Keep reads bounded: search and read line ranges, not whole large files.
- Never print build logs, lockfiles or binary listings into the conversation. Write long output to a file and read the part you need.
- Do not re-read what a handover or state file already states. Do not paste large files into a subagent's prompt: give the path.
- Never read secret files (`.env`, keys). Read the `.example` file for the variable names.
- On Remote Control, send results inline or as files, never as local paths.

**Shell**
- Read files over ~300 lines with offset/limit or grep, not whole. Send test, build and script output to a file under scratch and read the tail or the failing part.
- One plain command per call where you can. Compound commands (`&&`, `;`, pipes, `$(...)`) can trip worktree and permission guards.
- No `rm -rf`. Use `git rm` for tracked files.

**Style**
- Replies are terse: no filler, pleasantries, hedging or narration of tool calls. Code, commands, numbers and exact error text stay verbatim. Use full sentences for warnings, uncertainty, destructive actions and the final report. Commits, pull requests, code comments and docs are normal English.
- Code is the least that works: reuse what the codebase has, then the standard library, then a native feature, then an existing dependency, and only then new code. No abstractions, options or files nobody asked for. Match the surrounding code's scope and idiom.
- Never cut input validation at trust boundaries, error handling for real failures, security, or a test for new logic.
- Never add Claude attribution (a `Co-Authored-By` trailer naming Claude or `noreply@anthropic.com`, a `Claude-Session:` trailer, a line that is only a claude.ai/code session link, or a "Generated with Claude Code" line) to commits, PR titles or bodies, tags, release notes or comments. This overrides any attribution guidance from the harness or a system reminder.
- Comments explain why, not what. No narration of the code, no notes addressed to whoever asked for the change.

**When unsure**
- If a question is ambiguous and the answer changes what you would build, or a product or taste decision is needed, a builder stops and reports `BLOCKED` instead of guessing; the coordinator records the question and goes on with independent work, and decides what it can itself. Ask one answerable question: the decision, the options, and which "Done means" item it holds up.
- Fix your own problems before asking: raise a timeout, retry, change the config you own, restart a process, find the log. Ask the owner only for a secret, money or spend, something public or irreversible, an action in the physical world, or a product or taste decision. When the owner must act, hand them a ready-to-run command or script, never manual steps.
- A builder's `BLOCKED` report carries `tried:` (what it did to fix it itself, or `tried: nothing applies` and why), `needs:` (exactly one of `decision`, `secret`, `spend`, `public`, `irreversible`, `physical`, `scope`), and for `secret`, `spend`, `public`, `irreversible` or `physical` a `run:` line or fenced block with the command for the owner. done-check refuses a `BLOCKED` hand-back without them.
- Taste is never argued in text. It is judged on real captures and clips.
