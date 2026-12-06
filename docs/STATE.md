# State 2026-12-05

## Goal
One updateable Claude Code plugin that keeps agent-written code clean in all of Kosta's projects. Two halves, both must hold: the workflow and the gates. Measure what nonslop saves with real numbers; build only what the numbers support.

## Done
- 0.1.0–0.2.7 (#1–#28): see CHANGELOG. Wired: aegis, kabl, nonslop. 0.2.7 (b1e581c) installed in `~/.claude` and `~/.claude-alt`; tags nonslop--v0.2.0–0.2.7 pushed.
- 2026-12-05: outside-review handover (claims C1–C9) checked. Probes: all confirmed on 0.2.7 (details in Hard-won facts). Usage report #30 merged b9b99b5 (eval/usage/REPORT.md, q.py, triage.csv). #31 (0.2.9 max_in_flight) merged a51d570. #29 (0.2.8, subagents run nonslop only as a plain command) merged 41030de; minors to backlog. #32 (0.2.10, advisory-only Stop exits 0) merged c5e0d37. #33 (0.2.11, 2b: hits.jsonl + released.json in git common dir with `branch`, flock on released.json) merged 2ea0ecb; minor open: flock OSError (NFS) drops the release silently; slop.py 1617 lines (file-too-large advisory). #34 (0.2.12, 2c part 1: off-branch HEAD == remote slice tip → checked as that slice; merged PR at/behind head → pass, even with remote branch deleted) merged a4a1cfa; minors: ancestor check lets an old-main HEAD on a reused branch name pass; misleading msg when merged head absent locally; untested multi-tip, detached HEAD, merged+dirty. 0.2.8–0.2.12 tagged + installed in both config dirs.
- 2026-12-05 cleanup: all stale worktrees and merged slice branches (local + remote) deleted; caveman/ponytail skills deleted from both config dirs.
- 2026-12-05 later: #36 (state docs) merged f0d8d05. #37 (0.2.13, slice new refuses prose words in Scope `In:`/Gate files; `Out:` stays prose) merged b1b65b1; minors: a word with `.` or `/` counts as a path (`path.`, `and/or`). #38 (0.2.14, 2c: slop_stop + done_check as PreToolUse on SubagentHandback, owner-approved hooks.json gate change; SubagentStop after a delivered checked hand-back skips, unchecked logs `undelivered`; release after 2 denied hand-backs so CC's ~3-deny drop never loses a report) merged 59d2443; minors: second SubagentHandback after a delivered one fails → SubagentStop blocks uselessly; no tool_use_id → race + double gate run. 0.2.13 and 0.2.14 NOT tagged/installed (tag push needs owner OK).

- 2026-12-06: #39 (state) merged f98f431. #40 (UI Phase 0: `q.py ui`, REPORT "UI work (Phase 0)", ui-bounce.csv) merged 2f530fd: UI PRs Overgrown 53, aegis 1, kabl 63; look bounces in 20-PR samples: Overgrown 2 (+1 unclear), kabl 0 (+2 redo, 2 unclear); pixel baselines not supported by the sample; overlap/clipping/large-font/contrast checks over tree dumps would have caught most.

## In flight (2026-12-05)
- Nothing dispatched. Open PR: #13 static-corpus (draft, unreviewed, behind main).

## Next (plan after restart)
0. UI workflow (docs/ideas/ui-workflow.md): Phase 0 done (#40). Next: Phase 1 nonslop side (PRECEPTS/DESIGN templates, brief `Precepts touched:`, reviewer cites IDs), then Overgrown PRECEPTS.md (builder drafts, owner approves). Pixels (Phase 4) deprioritised; tree dump + invariants + lint first.
1. Fix slices in D4 order (one PR each, failing test first, written as the payload Claude Code sends; re-derive probe snippets per claim from Hard-won facts; 2a, 2b, 2c done):
   c. 2c done (#34, #37, #38). Confirm on the next real builder run that a PreToolUse deny holds the hand-back and its tool_use_id matches the transcript (hooks log `handback` decisions).
   d. destructive-git FPs (1/18 precise: cd-chains, squash-merged, scratch repos) (guard.py).
   e. C3 suppression swap (track lines, not counts: slop.py:469,1226); C4 `assert True or X`, `if False:` assert, `== → is not None` (slop.py:337,407); C7 selftest hermetic (selftest.py:79 tools, :202 helpers.py).
   f. C1 cheap forms: globs/variables in secret operands, Grep `glob` reaching secret files (guard.py:157,712,854); per D2.
   g. D3 `onFailure: "block"` on both PreToolUse hooks in hooks/hooks.json (gate file: `## Gate files` + contents API).
   h. D7 rule line in rules/core.md; D6 mutant counts over ~20 kabl slice diffs.
2. Older backlog: `nonslop status` "finish checks currently failing" lists done-check.json entries for branches that no longer exist (the 6 branches were deleted by the owner 2026-12-06 and are still listed: status must skip or prune entries whose branch is gone); #29 minors (searcher | sh, guard.py:441; `nonslop()` function in a plain chain, :437; heredoc text_only under `git -c alias/core.editor` or `git config alias` chain, :823); static corpus re-run against 0.2.x; ANSI-C `$'...'` desyncs shellcmd.py _lex (`echo $'\'' ; git push` allowed); open minors in PR #28 body; audit 2026-12-02 items (extracts `.claude/tmp/audit/`): settings denies cleanup (`nonslop clean`), "commits on no remote", gate-tampered on scratch copies, cross-repo slices, stats books subagent tokens to parent branch, stale main checkout, noisy advisories.

## Waiting on owner
- Release 0.2.13 + 0.2.14: tag `nonslop--v0.2.13` at b1b65b1 and `nonslop--v0.2.14` at 59d2443, push, install in both config dirs. The coordinator's tag push was denied: owner says `release` or does it.
- kabl API PR dropped 2026-12-05: superseded by owner in kabl session (multiple builds OK, check ram/cpu; target dir already shared via untracked .cargo/config.toml; kabl merge = "auto"). kabl CLAUDE.md fixed 2026-12-05 (Workflow section: coordinator only). Caveman note still at kabl .nonslop.toml line 35 (hook blocks agents): owner deletes at the keyboard.
- kabl: Rust 1.100.0 (CI pins it; local lint uses +1.99.0): owner OK in kabl session, install between slices, then owner edits kabl .nonslop.toml lint toolchain. Allow rule + kabl_agents sink already fine (checked 2026-12-05).

## Decisions
- 2026-12-06 owner: UI workflow AAAA = Python Playwright for aegis; CI-only pixel baselines; `[ui].paths` drafts (Overgrown `app/src/main/kotlin/com/kostavukicevic/plants/ui/**` + `app/src/main/res/{values*,drawable*}/**`; aegis `apps/ui/frontend/**`; kabl `crates/ui/src/**`); builder drafts PRECEPTS.md, owner edits/approves. kabl plugin is 0.2.14 (project scope too).
- 2026-12-05 owner: #38 hooks.json = A (wire PreToolUse on SubagentHandback in #38). Brief Scope `Out:` stays free text (template defines it as prose); only `In:` and Gate files refuse prose.
- 2026-12-05 owner: D1..D7 = A, 29 = A (exit-0 advisory Stop; no sandbox, C1 documented speed bump; onFailure block; order 2a-h; no rule change for D5; mutants measure only; RC rule line; #29 round 4 narrows exceptions to a lone call).
- 2026-12-05: outside-review claims are hypotheses; nothing implemented before evidence; logs order the work.
- 2026-12-03 owner: hardening = B; max_in_flight = A ([slice] key, default 2, kabl 1); kabl = A (shared CARGO_TARGET_DIR + CARGO_BUILD_JOBS=4 via API PR after max_in_flight; superseded 2026-12-05 by owner in kabl session). #27 merged by owner despite gate-tampered.
- 2026-12-02 owner: fix all 11 audit findings; one release per slice, patch bumps in merge order. Cross-repo slices get a `repo` field. CI configurable via `nonslop gates`. #25: cd tracking dropped; parts judged in start place + each move target.
- Merge: `coordinator = "auto"` for nonslop, auto-mode classifier denies `gh pr merge` unless the owner said "merge <n>" for that PR in this conversation; then it works. 2026-12-05 owner: "You can merge yourself" also lets it through (worked for #36). 2026-12-05 owner: "You are allowed to merge yourself automatically" = standing permission; merge hook still needs verify + review at head (docs PRs too: #39). aegis stays `"ask"`; kabl is `"auto"` (seen 2026-12-05). Subagents never merge.
- Owner 2026-12-05: "merge all PRs" = merge every PR that passes verify+review+CI (not unreviewed ones like #13). Owner decisions: status says "N decisions pending"; full form when asked or blocking. Owner on RC: everything inline or sent as a file.
- 2026-12-05 owner: aegis `[slop]` tuning = A (leave BLE001/T201; revisit with hit data when aegis is active); kabl leftovers = A (kabl session checks).
- aegis/kabl: `allow_no_ci` false; `[verify].run` empty; `secret_read` true.
- Not taken from open-gsd: phase pipelines, daemon state, auto-merge without checks, review panels, code index.

## Hard-won facts
- Probes 2026-12-05 (0.2.7): C1 guard allows `cat .en?`, `cat .e*`, `awk 1 .en[v]`, `f=.env; cat $f`, find -exec cat, `grep -r KEY .`, cp + Read, xargs from <(); Grep without glob is safe (respects .gitignore). C2 timeout/crash lets PreToolUse through; never happened (pre max 216 ms). C5 docs warn only for additionalContext phrased as orders (slop.py:1263). C8 released survives only as `slop_released` in the slice record when Stop ran at the matching sha (0 found).
- Usage (#30): kabl 80/230 Stop exit-2 advisory-only, ~348k output tok after, 28 led to an edit; kabl Stop p95 149 s, max 504 s; gate-tampered kabl 0.83, suppression-added kabl 0.50; 113/117 kabl slice branches lost hits.jsonl.
- Reviewer (checked vs hooks reference): asyncRewake runs hook in background, wakes on exit 2; onFailure/timeout not applied to async hooks; PostToolBatch exists; onFailure no effect on Stop/SubagentStop. asyncRewake on Stop/SubagentStop unconfirmed.
- While owner is on RC, child env has `CLAUDE_CODE_SESSION_ATTENDED=0` and `CLAUDE_CODE_BRIDGE_SESSION_ID` (undocumented; at-keyboard value untested). SendUserFile reaches the phone.
- SubagentHandback (#38 evidence, hooks docs 2026-12-05): PreToolUse fires with tool_name `SubagentHandback`, report in `tool_input.message`, plus agent_id/agent_type; exit 2 withholds the report, but CC drops it after ~3 denials; SubagentStop has no hand-back marker (only agent_transcript_path).
- Release: version + CHANGELOG in the PR → squash-merge → green main CI → `git tag -a nonslop--v<ver> -m "nonslop <ver>"` + `git push origin <tag>` → `claude plugin marketplace update nonslop` + `claude plugin update nonslop@nonslop` → `/reload-plugins`.
- Protected files (`.nonslop.toml`, `.github/workflows/**`, hooks) change via GitHub contents API on a branch + PR, only on owner instruction.
- Cleanup: `git worktree remove` before deleting the remote branch. `gh pr checks --watch` right after create can exit 1 "no checks reported"; rerun. `gh pr edit` fails; use `gh api -X PATCH repos/stcksmsh/nonslop/pulls/<n> -F body=@file`.
- CC's worktree guard refuses Bash heredocs containing "git"; nonslop guard refuses Bash text mentioning the dotenv filename. Use Edit/Write for file content.
- SubagentStop fires for `nonslop:builder`. Max subscription only. Owner 2026-12-06: all projects run on `~/.claude` (kabl may use either); install releases there only. Briefs in `.claude/tmp/coord/`.
