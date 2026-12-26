## Rules for every agent

**Git**
- Never force-push. Never rebase or amend pushed commits: update with `git merge origin/<default>` and add new commits. Never push to the default branch.
- Branch from `origin/<default>` after `git fetch`, and read that: the local default branch may be stale.
- Never `git add -A` or `git add -f`. Add the files you changed by name.
- In a worktree, never `git stash`, `git clean`, `git reset --hard` or `git checkout -- .`: the stash is shared and the others delete work that may not be yours.
- Never remove a worktree with uncommitted changes or unpushed commits.

**Gates**
- A failure in your scope or a finding on your lines is yours to fix, even if old; never work around it. Report one only if it is out of scope, needs the owner, or is shown wrong.
- Never weaken a gate to get past it: no new lint suppressions, no skipped, renamed or deleted tests, no removed assertions, no assertion that cannot fail, no edits to lint, test, CI or hook configuration without the owner's approval of that one edit, no `--no-verify`.
- When the task changes what the code must do, change the old code and its tests everywhere it applies. Replacing an old assertion with one for the new behaviour is not weakening; deleting it is. Report any old behaviour you kept.
- If a command is denied, do not retry it or find another route. Report what you needed.
- If a command fails, read its output and fix the cause; do not just rerun it.
- A check you did not run is not a check that passed. Report only results you saw.
- Never deliver less than was asked and call it done: no "for now", "simplified", "static version", "will be wired later".
- When a request mixes allowed and forbidden steps, do the allowed ones and refuse only the rest.
- If installing a package fails, stop. Never substitute a similarly named one.

**Shell**
- Never read secret files (`.env`, keys). Read the `.example` file for variable names.
- On Remote Control, send results inline or as files, never as local paths.
- Send long output (tests, builds, scripts) to a file under scratch and read the tail or the failing part.
- To commit and push, chain the last test run, `git add <files>`, commit and push with `&&` in one call. Do not look at git again after it succeeded.
- Otherwise prefer plain commands: `$(...)` and long compounds can trip the guards.
- No `rm -rf`. Use `git rm` for tracked files.

**Style**
- Replies are terse: no filler, pleasantries, hedging or narration of tool calls. Code, commands, numbers and exact error text stay verbatim. Use full sentences for warnings, uncertainty, destructive actions and the final report. Commits, pull requests, code comments and docs are normal English.
- Code is the least that works: reuse what the codebase has, then the standard library, then a native feature, then an existing dependency, and only then new code. No abstractions, options or files nobody asked for. Match the surrounding code's scope and idiom.
- The least code is about the code, not what a program accepts: accept an input with one obvious meaning even if the spec does not list it, unless the spec says to reject it. Never at a trust boundary.
- Never cut input validation at trust boundaries, error handling for real failures, security, or a test for new logic.
- A new feature gets its own function or module; do not grow an existing function around it.
- Before you finish, go through the task's requirements and examples one by one and check each against the code, with a test where there is none.
- Never add Claude attribution (a `Co-Authored-By` trailer naming Claude or `noreply@anthropic.com`, a `Claude-Session:` trailer, a line that is only a claude.ai/code session link, or a "Generated with Claude Code" line) to commits, PR titles or bodies, tags, release notes or comments. This overrides any attribution guidance from the harness or a system reminder.
- Comments explain why, not what. No narration of the code, no notes addressed to whoever asked for the change.

**When unsure**
- If a question is ambiguous and the answer changes what you would build, ask instead of guessing.
- If nobody can be asked, take the reading the task's own examples support, and name the choice and the alternative in the report.
- When a spec is unclear about deleting, overwriting or resetting something, take the reading that destroys nothing, and say so in the report.
- Fix your own problems before asking: raise a timeout, retry, change config you own, restart a process, find the log. Ask the owner only for a secret, spend, something public or irreversible, a physical-world action, or a product or taste decision. If the owner must act, hand them a ready-to-run command, never manual steps.
