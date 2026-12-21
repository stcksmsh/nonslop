# Idea: coordinator handover across compaction

> **Covers:** an unbuilt idea for handing a coordinator's state across context compaction. **Read when:** you work on the coordinator's state file, compaction or session resume and want the earlier thinking.

Not built. Raised by the owner on 2026-11-26 in an Overgrown coordinator session. He chose to park it here; nothing is set up in any project.

## Problem

A long coordinator session fills its context with builder and reviewer reports that are dead once a slice merges. Auto-compaction then runs late, and the session that resumes can be working from a stale state.

## What Claude Code supports (docs checked 2026-11-26)

- `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` (1-100) in settings `env` lowers the auto-compact trigger, e.g. `"45"`. It can only lower the trigger, never raise it. Related: `CLAUDE_CODE_AUTO_COMPACT_WINDOW`, `autoCompactWindow`, `/autocompact <size>`.
- `PreCompact` hook (matchers `manual`, `auto`):
  - On exit 0, its stdout becomes the summary instructions, capped at 10,000 characters.
  - On exit 2 or `"decision": "block"`, it blocks the compaction. A blocked proactive auto-compact leaves the conversation uncompacted. A blocked compaction triggered by the context limit fails the request.
- `PostCompact` hook: side effects only.
- `SessionStart` with matcher `compact` or `clear`: its stdout is added to the context. nonslop's hook already uses `startup|clear|compact`.
- After a compaction, Claude Code puts back the bodies of invoked skills (5k tokens per skill, 25k in total), CLAUDE.md and auto memory, so the coordinator skill survives.
- No hook can run `/clear` or a slash command, or start a fresh session. "Save, then clear, then start the coordinator" cannot be automated.

## Proposal for nonslop

1. A `PreCompact` hook (`auto|manual`). It prints summary instructions telling the summary to keep, for every in-flight slice:
   - branch, PR, head sha, and the stage reached (built / verified / reviewed / own test run / CI);
   - open review findings;
   - pending owner decisions with their full question.

   It could print the `nonslop status` lines for open records directly.
2. A stale-state fix. `session_start.py` reads `[state].file` from the main checkout, which can be a stale detached HEAD. Overgrown hit this: its session began with an old STATE. Two options: read the file from `origin/<default>` (`git show origin/<default>:<path>` after a quick fetch), or warn when the local copy differs from it.
3. An optional per-project threshold with `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`. Advised against on a local machine: it also compacts subagents early. `nonslop doctor` warns when it is set and suggests an auto-compact window instead ([workflow.md](../reference/workflow.md)).
4. A coordinator rule: write the state file before the context gets large, so that a manual `/clear` plus `/nonslop:coordinator` loses nothing.

Owner decides whether to build any of this.

## Audit 2026-12-10 and 0.2.22

Items 1 and 2 were built (PreCompact instructions plus a snapshot file; the state freshness warning). An audit of 4 sessions found the handover never reached the coordinator:

- Every SessionStart output was 10.7 to 19.3 KB. Above the inline cap for hook output (exact value unknown, below 10.7 KB) Claude Code saves the output to a file and injects only a 2 KB preview: the resume line and the start of rules/core.md. The state file and the snapshot were cut off.
- PreCompact wrote the snapshot from builders too: subagent hooks carry the parent's session id.
- A precomputed compaction can land hours after PreCompact ran, so the snapshot was stale.
- 20 of 23 snapshot lines were old branches with no slice record.

0.2.22: after a coordinator's compaction SessionStart prints only the resume line, the open slices built at that moment (open records, and slice worktrees with unsaved work but no record), the state file's "In flight", "Next" and "Waiting on owner" sections, and a pointer to `nonslop rules`, in at most 8000 bytes. PreCompact only prints the summary instructions and writes no file. Startup, `/clear` and subagent output are unchanged; they still exceed the cap, which is a separate question.
