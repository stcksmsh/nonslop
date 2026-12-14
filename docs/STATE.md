# State 2026-12-13

## Goal
One updateable Claude Code plugin that keeps agent-written code clean in all of the owner's projects. Two halves, both must hold: the workflow and the gates. Measure what nonslop saves with real numbers; build only what the numbers support.

## Done
- 0.1.0-0.2.50 (#1-#93): see CHANGELOG. Wired: aegis, kabl, nonslop. Handover 1.0 Phase 1 done (#75-#89). 0.2.51-0.2.58 (#95-#105): purpose audit docs/history/audit-2026-12-12.md, all 25 findings fixed.
- 0.2.59-0.2.79 (#106-#128): deep pass docs/history/audit-2026-12-12b.md fixes incl. S4 guard-writes #109; R0 no-attribution, D6 plugin subfolder, review cap, docs batch D-1..D-5. #131 state; #132 audit statuses re-checked; #133 session start capped and robust (H1 H5 H6 H7 H10, 0.2.80); #134 D7 rule line (0.2.81). #137 cloud coordinator marker + config type checks (H8 H13, 0.2.82; replaced #136). #138 slop skip forms, inline Rust tests, conftest.py (V5, V6 part, 0.2.83). #140 odd paths + shebang languages (V8 V13, 0.2.84; 3 review rounds, owner OK'd the 3rd). #141 merge pinned to the checked head, behind-main and all-skipped CI refused (V10 V11, 0.2.85). Latest: #141 0.2.85.

## In flight (2026-12-14)
- No builder. Worktrees manifest-engines (DIRTY: index = reverse of its commit 7c7a2e1, nothing unique, kept as the owner asked) and guard-writes-r2 (local merge onto a #109 commit, nothing unique) stay.
- draft/site: logo and site draft, not a PR, nothing live. Logo: big bold black SLOP with the red crossed circle; site: opening animation, the circle stamped on SLOP, then scroll. The owner reviews captures before anything goes live.
- PR #13 static-corpus (draft, stale, behind main, unreviewed): rebase by merging main, or close; parked until after 2026-12-16 (trim).

## Next (1.0 "tight" plan, owner 2026-12-14; one builder at a time)
1. T9 (session_start print_compact omits merge_policy_line), sonnet.
2. Site: claude/site from main + site/ of draft/site (bf1982d): logo + opening animation + stamp, then sections: what is in 1.0, what is coming, ideas. Captures (desktop, mobile) to the owner; nothing live.
3. G10 + G11 (guard secret-read gaps and the `.env` pattern false deny), opus.
4. API smoke eval ($100 cap via --max-cost-usd) plus A/B numbers.
5. README pass with the smoke numbers (closes D8) + docs/known-issues.md: open low/partly audit findings (H12 V12 G12 G14; T7 T12 T15 V15 G13 V6) and the minors below.
6. v1.0.0: owner's yes, then tag. Post-1.0 roadmap (also on the site): rules R1-R5 (docs/ideas/rules-candidates.md), PR template check, D-6 wire, unknown-cd follow-up, V6 gate runners, efficiency audit rerun.
Minors for known-issues: #133 minors for later: cut() with rules over 8 KB prints over the cap; always-pass root check in tests/test_session_start.py; docs/reference/workflow.md lacks the cap. #137 minors: session_start does not catch ConfigError (bad config = traceback, no rules); COORDINATOR_PROMPT `\b` matches /nonslop:coordinator-foo. #138 minor: removed-TESTDEF trigger can flag test-weakened/removed on non-test code (def test_x helpers). #140 minor: docs_check.py:215 git diff lacks core.quotePath=false.
## Owner only (tags, releases, public)
- Nothing public (tags 1.0, releases, marketplace, live site, portfolio) before v1.0.0 and the owner's yes.
- Owner check #87: run /nonslop:wire interactively in a scratch repo and click through the claude.ai account-plugin steps in #87's body; report what happens.
- `.claude/tmp/rv48` needs `rm -r` at the keyboard.
- kabl: Caveman note at kabl .nonslop.toml line 35 (hook blocks agents): owner deletes it. Rust 1.100.0: install between slices, then edit the kabl lint toolchain.
## Decisions
- 2026-12-14 owner (after "Move site up" 2026-12-13): "Do the tight one, and make the site, explain whats in V1 and whats coming, ideas": 1.0 = T9, G10+G11, site, smoke, README; low/partly findings ship as known issues; R1-R5, PR template, D-6 wire, unknown-cd, V6 runners (conftest.py only) are post-1.0. Site shows 1.0 contents, roadmap, ideas; still nothing live before his yes.
- 2026-12-13 owner: D7 wording OK'd: "On Remote Control, send results inline or as files, never as local paths." -> plugin/rules/core.md, slice claude/d7-rc-results (trim rules).
- 2026-12-13 owner: trim nonslop until Wednesday evening 2026-12-16 (weekly usage ~80%). 1.0 items only: finish D-5, then the clean audit (Next 1), then the $100 smoke run. Site and logo stay drafts, no new work. One builder at a time, 2-round review cap, nothing exploratory. PR template check and D-6 wire wait until after. No restart: owner reloads plugins himself.
- 2026-12-12 owner (relayed): "Rethink nonslop... if we made a mistake this bad we made others too." Purpose audit, then deep pass; findings in docs/history/audit-2026-12-12*.md; fixed as slices with regression tests.
- 2026-12-12 owner: coordinators never stop for context ("There's autocompact, fix all this"); at the budget update the state file and keep working (#95).
- 2026-12-12 owner: more than one builder is fine when RAM allows (past OOMs with parallel Rust/Android builds) -> `[slice] max_in_flight = 2` (#107).
- 2026-12-12 owner: order after the deep pass: smoke + A/B, then presentation, logo, website, portfolio link replacing "deaf composition". "Start site + logo now" in parallel (draft branch, nothing live); README waits to the end. Logo: "a simple big bold black SLOP and then the classic red circle crossed once". Site: "an opening animation of slop then we stamp the crossed out circle on it and then you can scroll".
- 2026-12-13 owner (usage): review rounds per PR capped at 2; a 2nd must-fix review goes to the owner as merge now + follow-up slice, or one more round. Re-reviews look only at the diff since the last reviewed head. Built into nonslop (skill + `[slice] max_review_rounds`, default 2) as slice claude/review-cap, before the rest of the docs batch. Why: $194 spend, ~2 reviewers per builder, #109 took 4-5 full rounds.
- 2026-12-13 owner: never add Claude attribution anywhere (commits, PRs, tags, notes, comments): laptop settings attribution off + global CLAUDE.md line; nonslop rule R0 `[rules] no_attribution` (default on) in slice claude/no-attribution.
- 2026-12-13 owner: #109 (a) merged after 3 more must-fix rounds on the unknown-cd tail; cd-into-variable gaps (`${D}//scripts`, `${D}scripts`, `$D/scripts$E`, `$(...)`/backtick dirs, `${D#*/}`) are one follow-up slice judged against main.
- 2026-12-13 owner: logo "Keep, fix overlap" (done, draft/site bf1982d). D6: marketplace points at a plugin subfolder so eval/, STATE, audits, tests don't ship. Smoke + A/B after #109 and the audit fixes. Branch protection on main: green CI required, no human review. Hanging CI was Overgrown, fixed.
- 2026-12-12 owner: rules: "bake them into non-slop and enforce them, and if someone doesn't want them, they don't have to use them. The wire will handle it" -> rules on by default, opt-out per project via wire.
- 2026-12-12 owner ("Yes"): the coordinator tags and installs (~/.claude) each release after merge and green main CI, standing permission. Marketplace publishing and anything public still need his yes.
- 2026-12-13 coordinator (#115): `slice verify` waits on the machine gate max 10 min, then runs anyway with a warning (park still fails); missing /sys/class/power_supply = no battery, on AC (containers/cloud).
- 2026-12-12 owner ("I accept all your recommendations"): gate, dispatch *, stats, [profile.*]/NONSLOP_SIDE, [env] audio_sink and session_start --late stay experimental (may change in a minor).
- 2026-12-11 owner: hooks.json and other gate/config changes need no separate approval; the coordinator merges after a clean separate review and green CI. STATE.md on main is kept current after each merge.
- 2026-12-11 owner (handover-1.0): 1.0 = complete implementation, easy install, real numbers. Small PRs. API spend: smoke at most $100 via --max-cost-usd. One heavy job at a time (RAM).
- 2026-12-11 coordinator (#79): builders open pull requests ready, not draft: REST cannot un-draft and GitHub refuses to merge a draft; the merge guard (verify + review at head + green CI) is the real gate. Agents set no `effort` (pass per spawn); context_budget.py runs on PostToolBatch (2.1.328; context_window needs 2.1.345).
- 2026-12-10 owner: "Always merge yourself"; the merge hook still requires verify + review at head + green CI. Disk hygiene enforced (`nonslop clean`, `slice close`; never --force, never unsaved work). Merge policy `coordinator = "auto"`; "merge all PRs" = every PR passing verify + review + CI. Owner on RC: everything inline or as a file.
- 2026-12-10 owner 1A 2A 3A (efficiency audit): `slice new` refuses Scope In over 12 files without --force; coordinators only get a larger autocompact window; one prompt slice per cycle, re-review only the diff since the last reviewed sha.
- 2026-12-05/06 owner: UI workflow AAAA (Playwright for aegis, CI-only pixel baselines); D1..D7 = A (advisory-only Stop exits 0, C1 a documented speed bump); #44 = A (a pure `&&` chain is judged only in its target). Outside-review claims are hypotheses.

## Hard-won facts
- Builder hand-back hooks flag an owner-approved `## Gate files` path as gate-tampered though verify accepts it (#107: hand-back refused 5x; report by message).
- `slice review` needs `--sha` (7-40 hex) since 0.2.59; verify reads config from origin/<default> since 0.2.59. Main requires green CI, no review (2026-12-13).
- Release: version (plugin/.claude-plugin/plugin.json since 0.2.74) + CHANGELOG in the PR (bump needs trailer `Docs-unchanged: docs/reference/compatibility.md: <reason>`; commits: capitalised subject + body), squash-merge, green main CI, `git tag -a nonslop--v<ver> -m "nonslop <ver>"` + `git push origin <tag>`, then `claude plugin marketplace update nonslop` + `claude plugin update nonslop@nonslop`, then `/reload-plugins` (works over Remote Control).
- Protected files (`.nonslop.toml`, `.github/workflows/**`, hooks) change via the GitHub contents API on a branch + PR, only on owner instruction.
- `gh pr edit` fails; use `gh api -X PATCH repos/stcksmsh/nonslop/pulls/<n> -F body=@file`. `git worktree remove` before deleting the remote branch.
- CC's worktree guard refuses Bash heredocs containing "git"; nonslop guard refuses Bash text mentioning the dotenv filename. Use Edit/Write for file content.
- Hooks: asyncRewake runs a hook in the background and wakes on exit 2; onFailure has no effect on Stop/SubagentStop. SubagentHandback: PreToolUse sees the report in `tool_input.message`; exit 2 withholds it but CC drops it after ~3 denials.
- Autocompact: CLAUDE_AUTOCOMPACT_PCT_OVERRIDE only lowers and applies to subagents too: do not use it. Trigger = window - ~33k. Agent frontmatter `autoCompactWindow` (min 100000) pins one subagent.
- Under RC the child env has `CLAUDE_CODE_SESSION_ATTENDED=0`; SendUserFile reaches the phone. SubagentStop fires for `nonslop:builder`. Briefs live in `.claude/tmp/coord/`.
