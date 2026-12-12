# State 2026-12-12

## Goal
One updateable Claude Code plugin that keeps agent-written code clean in all of the owner's projects. Two halves, both must hold: the workflow and the gates. Measure what nonslop saves with real numbers; build only what the numbers support.

## Done
- 0.1.0-0.2.50 (#1-#93): see CHANGELOG. Wired: aegis, kabl, nonslop. Handover 1.0 Phase 1 done (#75-#89). 0.2.51-0.2.58 (#95-#105): purpose audit docs/audit-2026-12-12.md, all 25 findings fixed.
- 0.2.59-0.2.61 (#106-#108): deep pass docs/audit-2026-12-12b.md, 19 IDs fixed (verify, guard push/api, agent texts). Latest: #106-#108 0.2.59-0.2.61.

## In flight (2026-12-12)
- claude/guard-writes (S4: G4 G5 G6 G7 D1): guard fails open on a malformed or missing .nonslop.toml, shell writes to gate files (heredocs, interpreters, find -delete, git apply, relative paths), unexpanded ~ and $HOME targets, `git -C` and `rm -r -f` removal of a dirty worktree, and Python below 3.11 blocking every tool call.
- draft/site: logo and site draft, not a PR, nothing live. Logo: big bold black SLOP with the red crossed circle; site: opening animation, the circle stamped on SLOP, then scroll. The owner reviews captures before anything goes live.
- PR #13 static-corpus (draft, stale, behind main, unreviewed): rebase by merging main, or close; the coordinator decides after S4.
- Rerun the efficiency audit around 2026-12-24 (tokens per merged slice, must-fix per slice, merged per day).

## Next
1. Remaining deep-pass findings by severity (details in docs/audit-2026-12-12b.md): S5 hooks H1-H7 (H1 startup output uncapped over the 2 KB preview; H2 cloud coordinator Stop runs slice checks and releases the session branch; H3 coordinator in a builder worktree is blocked by builder checks; H4 retry counts keyed by branch only; H5 unwritable scratch loses the rules; H6 slow git before printing kills the hook; H7 subagent compaction deletes the parent's markers); then V5 (skip forms and Rust inline tests unseen), V6 (conftest and gate runners unprotected), V8 (paths with spaces or non-ASCII skip checks), G10-G14 (secret-read gaps, false denies, malformed hook input fails open), T6-T15 (CI wait command, state PR rule, wait-for-answer text, merge policy after compaction, builder delegates, re-dispatch, RAM guidance, cloud status, init text, wording), D1 if not in S4 (Python below 3.11 blocks every tool call), D5-D15 (Claude Code version text, marketplace ships internal files, private names in public docs, README opening and precision figure, config type validation, non-Linux gate, ignored settings.json, stale quickstart output, limit wording, double plugin load, monorepo config), H8-H15 (cloud coordinator marker, budget write errors, non-object stdin, duplicate tree_state, per-call --late start, config type errors, note_handback in finally, shared gate deadline).
2. Rules R1-R5 from docs/rules-candidates.md as slices, each on by default with a per-project opt-out the wire sets (value order): R1 no hand-written CI polling (guard denies sleep loops and `--watch`; one backgrounded wait command; opt-out `ci_polling = false`); R2 no merge or tag on a red or unverified commit (merge guard plus tag/release commands; opt-outs `no_red_merge`, `no_red_tag`); R3 every CI job and test has a timeout and a hang names its test (workflow and build-file lint; opt-out `timeouts = false`); R4 one machine-wide heavy-build slot with a memory cap and no daemon killing (guard wraps or denies heavy commands via the gate lock; opt-out `heavy_lock = false`); R5 CI trigger and cost hygiene (workflow lint for cancel-in-progress on the default branch, duplicate push and pull_request runs, docs-only builds; opt-out `ci_hygiene = false`). R6-R28 stay candidates until the owner picks them.
3. API smoke eval ($100 cap via --max-cost-usd) plus A/B numbers; needs the owner's yes before any spend above the cap.
4. README and docs presentation (last, after the rules and the smoke numbers), then logo, website and the portfolio link.
5. Portfolio link replaces "deaf composition" only after v1.0.0 and the owner's yes.
Earlier plan (UI workflow, 2a-2h fix order, older backlog) is parked: `git log -p docs/STATE.md`.

## Owner only (tags, releases, public)
- Nothing public (tags 1.0, releases, marketplace, live site, portfolio) before v1.0.0 and the owner's yes.
- Branch protection on main (yes/no).
- Logo: keep the draft or compare variants.
- Owner check #87: run /nonslop:wire interactively in a scratch repo and click through the claude.ai account-plugin steps in #87's body; report what happens.
- D7 wording. Draft: "When the owner is on Remote Control, send results inline or as files, never as local paths." `.claude/tmp/rv48` (reviewer probe scratch) needs `rm -r` at the keyboard.
- kabl: Caveman note at kabl .nonslop.toml line 35 (hook blocks agents): owner deletes it. Rust 1.100.0: install between slices, then edit the kabl lint toolchain.

## Decisions
- 2026-12-12 owner (relayed): "Rethink nonslop... if we made a mistake this bad we made others too." Purpose audit, then deep pass; findings in docs/audit-2026-12-12*.md; fixed as slices with regression tests.
- 2026-12-12 owner: coordinators never stop for context ("There's autocompact, fix all this"); at the budget update the state file and keep working (#95).
- 2026-12-12 owner: more than one builder is fine when RAM allows (past OOMs with parallel Rust/Android builds) -> `[slice] max_in_flight = 2` (#107).
- 2026-12-12 owner: order after the deep pass: smoke + A/B, then presentation, logo, website, portfolio link replacing "deaf composition".
- 2026-12-12 owner: "Start site + logo now" in parallel (draft branch, nothing live); README waits to the end. Logo: "a simple big bold black SLOP and then the classic red circle crossed once". Site: "an opening animation of slop then we stamp the crossed out circle on it and then you can scroll".
- 2026-12-12 owner: rules: "bake them into non-slop and enforce them, and if someone doesn't want them, they don't have to use them. The wire will handle it" -> rules on by default, opt-out per project via wire.
- 2026-12-12 owner: nothing public (tags 1.0, releases, live site, portfolio) before v1.0.0 and the owner's yes.
- 2026-12-12 owner ("Yes"): the coordinator tags and installs (~/.claude) each release after merge and green main CI, standing permission. Marketplace publishing and anything public still need his yes.
- 2026-12-12 owner ("I accept all your recommendations"): gate, dispatch *, stats, [profile.*]/NONSLOP_SIDE, [env] audio_sink and session_start --late stay experimental (may change in a minor).
- 2026-12-11 owner: hooks.json and other gate/config changes need no separate approval; the coordinator merges after a clean separate review and green CI. STATE.md on main is kept current after each merge.
- 2026-12-11 owner (handover-1.0): 1.0 = complete implementation, easy install, real numbers. Small PRs. API spend: smoke at most $100 via --max-cost-usd. One heavy job at a time (RAM).
- 2026-12-11 coordinator (#79): builders open pull requests ready, not draft: REST cannot un-draft and GitHub refuses to merge a draft; the merge guard (verify + review at head + green CI) is the real gate.
- 2026-12-11 coordinator: agents set no `effort` (pass it per spawn); context_budget.py runs on PostToolBatch (2.1.328; context_window needs 2.1.345).
- 2026-12-10 owner: "Always merge yourself"; the merge hook still requires verify + review at head + green CI. Disk hygiene enforced (`nonslop clean`, `slice close`; never --force, never unsaved work).
- 2026-12-10 owner 1A 2A 3A (efficiency audit): `slice new` refuses Scope In over 12 files without --force; coordinators only get a larger autocompact window; one prompt slice per cycle, re-review only the diff since the last reviewed sha.
- 2026-12-05/06 owner: UI workflow AAAA (Playwright for aegis, CI-only pixel baselines); D1..D7 = A (advisory-only Stop exits 0, C1 a documented speed bump); #44 = A (a pure `&&` chain is judged only in its target). Outside-review claims are hypotheses.
- Merge policy: `coordinator = "auto"` for nonslop; the classifier wants the owner's "merge <n>" per PR in the conversation unless he gave a standing permission. "merge all PRs" = every PR passing verify + review + CI. Owner on RC: everything inline or as a file.

## Hard-won facts
- Builder hand-back hooks flag an owner-approved `## Gate files` path as gate-tampered though verify accepts it (#107: hand-back refused 5x; report by message).
- `slice review` needs `--sha` (7-40 hex) since 0.2.59; verify reads config from origin/<default> since 0.2.59. Main has no GitHub branch protection (2026-12-12).
- Release: version + CHANGELOG in the PR, squash-merge, green main CI, `git tag -a nonslop--v<ver> -m "nonslop <ver>"` + `git push origin <tag>`, then `claude plugin marketplace update nonslop` + `claude plugin update nonslop@nonslop`, then `/reload-plugins` (works over Remote Control).
- Protected files (`.nonslop.toml`, `.github/workflows/**`, hooks) change via the GitHub contents API on a branch + PR, only on owner instruction.
- `gh pr edit` fails; use `gh api -X PATCH repos/stcksmsh/nonslop/pulls/<n> -F body=@file`. `git worktree remove` before deleting the remote branch.
- CC's worktree guard refuses Bash heredocs containing "git"; nonslop guard refuses Bash text mentioning the dotenv filename. Use Edit/Write for file content.
- Hooks: asyncRewake runs a hook in the background and wakes on exit 2; onFailure has no effect on Stop/SubagentStop. SubagentHandback: PreToolUse sees the report in `tool_input.message`; exit 2 withholds it but CC drops it after ~3 denials.
- Autocompact: CLAUDE_AUTOCOMPACT_PCT_OVERRIDE only lowers and applies to subagents too: do not use it. Trigger = window - ~33k. Agent frontmatter `autoCompactWindow` (min 100000) pins one subagent.
- Under RC the child env has `CLAUDE_CODE_SESSION_ATTENDED=0`; SendUserFile reaches the phone. SubagentStop fires for `nonslop:builder`. Briefs live in `.claude/tmp/coord/`.
