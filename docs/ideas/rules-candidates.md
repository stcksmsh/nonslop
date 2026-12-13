# nonslop rules candidates (2026-12-12)

> **Covers:** the project-agnostic rules R0 onward that are enforced or planned, with their `[rules]` opt-out keys, cost and wire behavior. **Read when:** you add, change or opt out of a rule, or ask why a rule exists.

Purpose: project-agnostic rules that avoid recurring, costly problems seen in nonslop, kabl, aegis and Overgrown. Merged from the four rules-mine-*.md files plus the owner's seed list.
On by default for every wired project. Each rule has an opt-out key under `[rules]` in `.nonslop.toml` (set `<key> = false`). `/nonslop:wire` infers what it can and asks only what it cannot, including "does this project even need CI?" (answer no turns off every CI rule: R1, R2 CI half, R3a, R5, R6, R22).
Sources use short names: nonslop-N, kabl-N, aegis-N, OG-N = item N in rules-mine-<repo>.md. Order is value over build cost, best first. Cost: S under a day, M a few days, L a week or more. Existing components referred to: guard (scripts/guard.py PreToolUse, with tools/slopstop/shellcmd.py parser), slop (tools/slopstop/slop.py), gate (scripts/gate.py: mem/load/power/disk), gates (scripts/gates.py, `nonslop gates`), verify/review/status (scripts/slice_cli.py), done-check (scripts/done_check.py), SessionStart (scripts/session_start.py), dispatch (scripts/dispatch.py), merge guard (`[merge] guard`, `require`, `allow_no_ci` in templates/nonslop.toml), wire (skills/wire/SKILL.md), `nonslop doctor`. "Wire" lines say what /nonslop:wire infers or asks.

## R0. No Claude attribution anywhere
- Status: done, enforced (0.2.73).
- Issue: harness defaults add a Claude `Co-Authored-By` trailer and a "Generated with Claude Code" line to commits and pull requests; the owner wants none, anywhere.
- Seen: owner rule 2026-12-13.
- Rule: no commit message, pull request title or body, tag, release note or comment credits Claude: no `Co-Authored-By` trailer naming Claude or `noreply@anthropic.com`, no "Generated with Claude Code" line (case-insensitive). The words "Claude Code" in ordinary text are not attribution.
- Enforced by: agent text (builder, reviewer, coordinator, core rules); verify fails on such a commit in `origin/<default>..<head>`; the merge guard refuses such a pull request title or body.
- Opt-out: `no_attribution = false`.
- Wire: nothing to infer or ask.
- Cost: S. Value rank: owner rule.

## R1. No hand-written CI polling
- Issue: agents wait on CI with sleep/until loops and `--watch`, each poll burning context.
- Seen: nonslop-6 (162 `sleep N`, 101 loops, 128 watch calls; `gh pr checks --watch` right after create exits 1); kabl-4 (1524 `sleep`, 1436 loops, 408 `gh pr checks --watch`, 40 `gh run watch`, 7.7 h of sleep, 12 "watcher for an already merged PR" notes); aegis-10 (~300 `gh pr checks`, ~190 watch, ~170 sleep; one session 110 `gh pr checks`); OG-7 (120 sleep, 90 watch, 160 `gh run list/view`).
- Rule: no foreground `sleep` over 5 s, no `until/while ... sleep` loop, no foreground `gh ... --watch`. Wait through one backgrounded wait command (`nonslop ci wait <pr>` / `nonslop status --wait-ci <pr>`) that names every terminal state; no second watcher on a watched run; watchers die when the PR merges or closes.
- Enforced by: guard (PreToolUse; deny text names the wait command; exempt the wait command itself). New wait command in status. Coordinator merge step stops the PR's background tasks.
- Opt-out: `ci_polling = false`.
- Wire: infer GitHub Actions from .github/workflows; off if none. Nothing to ask.
- Cost: S (guard) + S (wait command). Value rank: 1.

## R2. No merge or tag on a red or unverified commit
- Issue: merges and release tags landed on a default branch whose CI was red, cancelled or never run.
- Seen: OG-1 (3 red-main windows, ~20 red main pushes, ~30 h red, 16+ PRs merged onto red; #125 broke main and #126, #128-#133, #136 merged on it; #162 then #163, #165, #166, #169 on red main, runs 48976064288..48984498579; PRs had no CI and `allow_no_ci = true`); aegis-2 (v1.1.0-beta.2 tagged 17:20Z on a2c653e whose run 48830111630 failed with SIGSEGV ~17:00Z; 1 of 5 tags); aegis "not found" section (cancelled master runs hide whether merges landed on red).
- Rule: (a) no `gh pr merge` while the default branch's latest completed run is red, unless the PR title/body names that run id as the fix; (b) with no PR CI, merge needs a green run at the PR head sha (workflow_dispatch counts); (c) no `git tag`, `git push` of `v*`/`--tags`, `gh release create` unless the default-branch run for that exact sha concluded success (cancelled or missing = red).
- Enforced by: merge guard (extend `[merge] require` and `allow_no_ci`) and guard on tag/release commands. Release workflow's first job repeats (c) for `GITHUB_SHA`. Config lint: `allow_no_ci = true` while a CI workflow lacks `pull_request`.
- Opt-out: `no_red_merge = false`, `no_red_tag = false`.
- Wire: infer from `on:` whether PRs get CI and from tag-triggered workflows. If PRs get none, ask "PRs get no CI. Require a dispatched green run at the head sha (recommended), or local tests plus green main?"
- Cost: S-M. Value rank: 2.

## R3. Every CI job and every test has a timeout, and a hang names its test
- Issue: a hung job runs until GitHub's 360 min default and the log does not say which test hung.
- Seen: OG-2 (run 47425451884 cancelled at 360 min; 48977728950 silent 152 min; 48976064288 54 min; 49005265023 ~80 min, last line a SQLite close warning, no test name; ~640 runner-minutes; no `timeout-minutes`, no Gradle `timeout`, no `testLogging`); nonslop-7 (a run hung over 2 h; ci.yml has no `timeout-minutes`; #77 test hung 8+ min; b2839255 guard parser 140 s vs hook kill at 120 s so the push went through); kabl-9 (test "running for over 60 seconds" 100 times in 29 transcripts; no per-test timeout, CI jobs do have `timeout-minutes`); aegis "not found" (no job sets `timeout-minutes`, preventive only).
- Rule: (a) every CI job sets `timeout-minutes` (default 3x median green duration); (b) the test runner has a per-test timeout (pytest-timeout, nextest `slow-timeout`, jest `testTimeout`, Gradle `Test.timeout`); (c) the runner logs test start and failure events (Gradle `testLogging` started/failed, nextest/pytest verbose) so the last line names the test; (d) on a gate timeout the done-check saves the process stack (jstack or py-spy where present) to scratch.
- Enforced by: workflow/build-file lint in doctor and wire; gates (`[done].gate_timeout_s` exists, add the stack dump).
- Opt-out: `timeouts = false` (per half: `ci_timeouts`, `test_timeouts`).
- Wire: infer runner from `[commands]` and build files; propose `timeout-minutes` = 3x median from `gh run list`; ask only the value.
- Cost: M. Value rank: 3.

## R4. One machine-wide heavy-build slot, memory cap, no daemon killing
- Issue: parallel builds exhaust RAM, disk and battery on the owner's machine.
- Seen: kabl-1 (OOM 2026-11-23 "LIMIT MEMORY"; `oom-kill` in 9 transcripts; 29 of 30 GB used; `systemd-run MemoryMax=10G` typed by hand in 2434 calls); OG-4 (owner "WE ARE FULL ON MEMORY", `Mem: 30Gi 29Gi`; `gradlew --stop` killed a sibling's build; 10 pkill/kill commands in 6 sessions; hand-written heavy.sh; "we ran out of battery"); aegis-12 (owner "DONT DO LOCAL BUILDS", heat, "dont hog disk/cpu/ram", 4 interventions in 5 days); nonslop-17 (kabl "two Rust builds at once ran out of memory", "Why is disk so full?", 13 unreported worktrees); kabl-8 (59 `cargo clean`, 334 `CARGO_TARGET_DIR=` overrides, "Blocking waiting for file lock" 15 times, shared-target races in #359 and #310).
- Rule: (a) a heavy command (patterns from `[env].heavy`, defaults per language: cargo build/test/clippy, gradlew/gradle, tauri build, npm run build, emulator) runs only under `nonslop gate --wait`'s machine-wide lock and the configured memory cap, one at a time across all sessions; (b) deny `gradlew --stop`, `pkill java`, `pkill -f Gradle`, `cargo clean`, `CARGO_TARGET_DIR=` and `rm -rf target` for agents unless the pattern names the session's own worktree or free disk is under `min_free_gb`; (c) at most K worktrees, merged ones removed, build cache shared; (d) lint Gradle memory settings (`org.gradle.workers.max`, `kotlin.daemon.jvmargs`, test `maxHeapSize`).
- Enforced by: guard (wrap or deny with the wrapped command); gate (advisory today: make it grant a lock; add thermal where sensors exist); dispatch refuses a second builder below the floor; SessionStart disk and worktree line; `auto_clean` already exists.
- Opt-out: `heavy_lock = false` (or leave `[env].heavy` empty).
- Wire: infer build tool from manifests; read RAM and disk; propose `max_heavy_jobs = floor(0.8*RAM / per-job peak)`. Ask "Is this a laptop that must stay usable while agents build?" and whether checkouts share a target dir. Off in cloud profile.
- Cost: M. Value rank: 4.

## R5. CI trigger and cost hygiene (workflow lint)
- Issue: CI cancels the default branch, runs twice per push, builds docs-only changes, and skips jobs on PRs that only run on main.
- Seen: aegis-4 (23 of 61 non-success master runs cancelled, e.g. 48836707921, 48787589539, 48503635761); kabl-2 (12 master pushes on 12-11 cancelled in a row, 48763185127..48788095672; state PR #285 with 100 commits, 35 CI + 35 D05 runs, 19.5 h wall time; 51 cancelled runs 15 h; D05 has no concurrency/paths/cache); nonslop-12 (68 of 110 branch/minute groups are duplicate push + pull_request runs, e.g. 49014080752 and 49014070080, ~340 runner-minutes in 2 days); aegis-8 (312 push vs 203 pull_request runs of 515; ~200 redundant; 48972274777 and 48972268720); aegis-9 and OG-6 (12 aegis and 47 of 171 Overgrown PRs were state/docs-only and ran full CI; aegis #44 flaked on a docs-only change; Overgrown ~12 min per run, same 892 tests run for two flavors, run 49014448771; owner switched CI off, D37/D50); OG-8 (jobs only on main broke there: runs 45817634943, 45881275196, 45911252844 reproducible build; 46427966611, 47420117952 submodule plugin; 5 red main runs).
- Rule: (a) `cancel-in-progress` is false on the default branch (e.g. `${{ github.event_name == 'pull_request' }}`); (b) no workflow runs on both `push` to feature branches and `pull_request` for them (push on default only, plus pull_request, plus `concurrency` for PR refs); (c) build/test jobs skip docs-only and state-file-only diffs (`paths-ignore` or a changes job that still reports the required check); (d) every job that runs on default-branch push also runs on PRs touching its paths, else it carries `# nonslop: main-only <reason>`; (e) a building workflow has a cache step; (f) flavors/variants with identical tests run once per PR, all on main/tags.
- Enforced by: workflow lint in doctor, wire and CI. Slop already blocks gate edits; classify trigger weakening there.
- Opt-out: `ci_hygiene = false` (per check: `ci_cancel_default`, `ci_dedupe`, `ci_paths`, `ci_main_only`).
- Wire: infer default branch, triggers and per-job durations from `gh run list`; ask which paths are docs-only (default `docs/**`, `*.md`, `[state].file`), the reason for each main-only job, and "Do flavors differ in behaviour under test?"
- Cost: M. Value rank: 5.

## R6. A flake is recorded and reported, never rerun away; one retry only for known crash signatures
- Issue: failed-then-passed runs count as green; the cause is never found, and one "flake" was a production bug.
- Seen: OG-5 (STATE tells agents to re-run once; fix PRs #56 (14/40 probe runs failed), #113, #128, #171; BringInTest was an app bug in `ui/BringIn.kt`, red in runs 48981117936, 48984498579, 48999314674; 21 PRs mention flaky; ~8 red runs); aegis-5 (SIGABRT after 76 of 91 tests on PR #27; SIGSEGV after 53/152 on run 48830111630; #72 reruns macOS with `--test-threads=1` and a pass is only a `::warning::`; ~6 `gh run rerun --failed`); nonslop-15 (1fc9863e and 73360814 on 12-12: "failed once and passed on a rerun", 15 rerun mentions); kabl-5 (builders repeatedly report "flaked under load, passes alone"); kabl-1 (subagent "Exit 137 = OOM kill").
- Rule: (a) CI may retry once, only when the failure matches a configured crash signature (`SIGSEGV`, `SIGABRT`, exit 137, runner lost); (b) every retry is reported: job and test go in a flake record (test name, run ids, issue); (c) a sha with both a failed and a passed run of the same job needs a flake record before merge; (d) no `if ! test; then test; fi` fail-to-pass pattern; (e) the runner isolates tests so a crash names its test (nextest, process per test); (f) an agent does not rerun the same test command after red with no tracked file changed; (g) state/handover/CLAUDE files do not say "re-run before blaming".
- Enforced by: merge guard queries check-runs for the head sha (c); workflow lint (d); PostToolUse hook comparing exit code and `git status` with the previous run (f); doc lint (g); slop classifies retry-on-fail workflow diffs as gate weakening.
- Opt-out: `flake_policy = false` (`flake_retry_signatures = []` turns off only the retry).
- Wire: infer language/runner (Rust suggests nextest) and a macOS matrix. Ask "Is a retry-on-failure in CI acceptable, and must every retry be reported?" and whether CI already retries (Gradle test-retry: set `failOnPassedAfterRetry = true`).
- Cost: M-L. Value rank: 6.

## R7. State notes are derived or checked, not hand-written stale
- Issue: state-file claims about merges, tags and open PRs go stale; the state branch lags master.
- Seen: nonslop-3 (14 PRs back-filled; "In flight (2026-12-11)" in a 12-12 file; #13 carried in 7+ summaries; tags 0.2.27-0.2.40 untagged; stale main checkout shows old STATE); kabl-3 (master STATE.md "2026-11-27 (3)" while merges ran to 12-11 (#341-#366); state on PR #285 with 48 revisions; owner typed "State" 19 times); aegis-3 (#53 said beta.2 not tagged, tagged 17:20 same day, stale until 12-12 17:09; 12 of 79 PRs only update STATE.md); OG-12 (47 STATE-only PRs).
- Rule: (a) facts git and GitHub hold (tags, releases, merged PRs, default-branch sha and CI result) are printed by SessionStart from live data, not stored by hand; (b) a state-file lint flags `#N` shown open but merged, `vX not tagged` while the tag exists, `master @ sha` that is not origin's head, and a highest `#N` below the newest merged PR; (c) sessions read state from `origin/<default>`; (d) no state-only PR stays open over 24 h, and none opens while a code PR of the same round is open (fold it in); (e) PRs untouched over N days are closed or in a dated "parked" list; (f) every version bump on main has its tag.
- Enforced by: SessionStart derived block; `nonslop status` prints `STATE STALE`; verify check on the state file; scheduled or on-default-push CI warning.
- Opt-out: `state_fresh = false`.
- Wire: read `[state].file`; infer tag scheme from release.yml and tags; ask whether state may be committed straight to the default branch, else require a short-lived auto-merging state PR.
- Cost: M. Value rank: 7.

## R8. A hand-back claim must match what ran and what changed
- Issue: builders report passing tests that did not run, edits that never landed, or runs at another sha.
- Seen: nonslop-2 (#100 run 49003681071: report said full run passed, `test_coordinator_flow.py` failed with 6 FAIL lines; #51 claimed a test never pushed; #77 suite hung and the report omitted it; #95 "gates were not run by me"; 4 slices in ~2 weeks, one extra round each); OG-10 (#77 reported edits that never landed).
- Rule: a pass claim must match a gate-run record at HEAD's sha with exit 0 and HEAD equal to the remote tip, else the report says `not run at <sha>`; every path in `done:`/`changed:` appears in `git diff --name-only origin/<default>...HEAD`.
- Enforced by: gates writes `gates-<sha>.json`; SubagentHandback PreToolUse hook appends the recorded verdict or "UNVERIFIED: no gate run at <sha>"; verify gains the path-vs-diff check.
- Opt-out: `handback_check = false`.
- Wire: always on; infer gate commands from `[commands]`.
- Cost: M. Value rank: 8.

## R9. No live background task or Monitor at hand-back
- Issue: agents leave Monitors and background jobs that wake them after they report.
- Seen: nonslop-5 (15 "Monitor expired after 10m" wake-ups in subagent transcripts; #51 builder re-sent its hand-back 4 times; 1fc9863e twice on 12-12; 57 Monitor calls, 231 `run_in_background`; recurred after prose fix #85).
- Rule: at hand-back the agent owns no live background task or Monitor.
- Enforced by: SubagentHandback PreToolUse hook lists the agent's open background tasks and denies with "stop task <id> first".
- Opt-out: `no_stray_background = false`.
- Wire: always on, nothing to ask.
- Cost: S-M. Value rank: 9.

## R10. Tests never touch the real user's config or data
- Issue: test runs overwrote the owner's real app settings.
- Seen: aegis-1 (transcript 7ece0f42, 2026-12-10: S11a tests overwrote `~/.config/aegis/config.json` at 14:37; owner lost his beta setup; the builder named the fix and left it out of scope; same risk reported 3 more times).
- Rule: gate and slice-verify test runs set `HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME`, `APPDATA`, `LOCALAPPDATA` to an empty temp dir; mtimes of `[env].protect_dirs` before and after must match, else the gate fails. A bare `cargo test`/`npm test` in a worktree outside the gate runner is wrapped or denied.
- Enforced by: gates, verify, guard; optional slop advisory for added test code naming `dirs::config_dir`, `~/.config`, `%APPDATA%` with no env override.
- Opt-out: `test_isolation = false`.
- Wire: grep for `dirs::config_dir`, `ProjectDirs`, `app_config_dir`, `XDG_CONFIG_HOME`, `appdirs`, `platformdirs`, electron `app.getPath`; ask "Is this app installed and used on this machine? Name its real config/data dirs."
- Cost: M. Value rank: 10.

## R11. Goldens and snapshots change only on purpose (stale goldens)
- Issue: goldens re-recorded freely, recorded under different settings than CI, or stale against main; pixel goldens do not prove the UI is right.
- Seen: OG-9 (33 PRs re-recorded goldens, 441 goldens, ~20% of PRs; run 49014448771 stale goldens; owner "2.0x ... Theyre bad", PRECEPTS I2; PR #26 closed "Doesnt look like the mockup"); kabl-10 (0999f6a5 re-recorded a corpus hash inside a sound-change PR; #237 Linux-only hashes after Windows libm drift `a8773dc390474d04` vs `15b6969b4a280f2c`; #239, #232 path separators; 10 golden commits, 16 notes); OG-3 (#138 goldens recorded in Europe/Belgrade, checked on UTC, red main since #125).
- Rule: (a) a diff changing a golden/snapshot (configured globs) is a gate change: PR body names each file and why, and the slice's Done means allows it; (b) a golden change in a PR whose Scope In has no source path for it is flagged as drift; (c) the update env var or flag (`WRITE_GOLDEN`, `UPDATE_SNAPSHOTS`, `--update-snapshots`, `INSTA_UPDATE`, `roborazzi.record`) never appears in workflows or committed scripts; goldens are recorded only by the recording task under pinned settings (R12); (d) UI projects: a text-fit test at the owner's invariant (e.g. fontScale 2.0, 360 dp, no overflow).
- Enforced by: slop rule `golden-updated` (blocking unless the slice allows); workflow grep; verify/review cross-checks the PR body; a wire template generates the (d) test.
- Opt-out: `golden_guard = false`.
- Wire: infer insta, jest snapshots, `__snapshots__`, Roborazzi/Paparazzi dirs; ask golden paths, update var, and "Which UI invariants must hold on every screen?"
- Cost: M. Value rank: 11.

## R12. Tests do not read the wall clock, zone or locale
- Issue: tests and goldens depend on the runner's time zone or the real date.
- Seen: OG-3 (#138 Belgrade vs UTC, ~14 red main runs; #144 failed 23:00-24:00 UTC in Belgrade; #169 "no longer 'water now'" on 12 Dec 2026, TodayTest.kt:303).
- Rule: test tasks pin `user.timezone`, `user.language`, `user.country` (or `TZ`, `LANG`); CI runs the tests once more under a far-off TZ (`Pacific/Kiritimati`); advisory: `Clock.System.now()`, `System.currentTimeMillis()`, `LocalDate.now()`, `Instant.now()` in test sources outside an injected-clock fixture.
- Enforced by: build-file lint (doctor/wire); optional CI matrix leg; slop advisory.
- Opt-out: `pinned_clock = false`.
- Wire: infer from golden dirs or date APIs in tests; ask "Is the test JVM's time zone pinned? Where are goldens recorded?"
- Cost: S-M. Value rank: 12.

## R13. Tests wait on events, not on sleeps or vacuous timeouts
- Issue: sleep-based synchronization makes flaky tests; helpers turn a timeout into a pass.
- Seen: kabl-5 (`code_examples` flake across #173, #176, #177, #179 (60 repro runs), #180; #257 Windows flake, runs 45627105137, 45648999842, from `sleep(2ms)`; 4d17341e, b2e9fd6d, fe1df275; 4+ tests, 7+ PRs); OG-5 (no `Thread.sleep`/`delay(n)` waits or fixed-ms timing assertions in UI tests); OG-2 (d, e): `runBlocking` inside `waitUntil { }` deadlocked the main looper (grep from #171: `waitUntil[A-Za-z]*\([^)]*\)? *\{[^}]*runBlocking`); `withTimeoutOrNull(1_000)` returned empty so waits passed vacuously.
- Rule: no new `thread::sleep`, `tokio::time::sleep`, `time.sleep`, `setTimeout`, `Thread.sleep`, `delay(n)` as a wait in test code (wait on channel, condvar, join, event); no `runBlocking` inside `waitUntil`; a timed-out wait fails, it does not return a default.
- Enforced by: slop rule `test-sleep-sync` on added lines in test paths (blocking in tests, advisory in product code); allowlist path for real-time/audio tests.
- Opt-out: `test_waits = false`.
- Wire: infer test layout from language; ask whether real-time or audio tests legitimately sleep.
- Cost: S. Value rank: 13.

## R14. Cheap gates run before push even when CI repeats them
- Issue: fmt and lint fixups pushed as follow-up commits, each costing a full CI cycle.
- Seen: kabl-7 (19 fmt-only commits e.g. 0520efb6, 2db22069, 65f37aff, plus 10+ clippy fixups; `[done] run = []` because "CI runs fmt, clippy"; one CI cycle ~40 min).
- Rule: the done-check always runs `[commands].fmt` in check mode (and lint on changed crates under N s); config lint warns when `[done].run` is empty while `[commands].fmt` exists.
- Enforced by: done-check (Stop hook), doctor lint.
- Opt-out: `cheap_gates = false`.
- Wire: infer the check flag per language; ask the time budget for lint at done.
- Cost: S. Value rank: 14.

## R15. Run every test that names a changed file before push
- Issue: tests pin prose from .md files, so doc and state edits break them unseen.
- Seen: nonslop-8 (run 49003681071 #100: 6 FAILs on removed SKILL.md sentences; run 49010417616 #102, a coordinator's state PR, `test_compaction.py` looked for the old `## Waiting on owner` heading; 2 of the 4 failing pushes in 200 runs).
- Rule: before push, for each changed path run the tests that reference it (`grep -rl <path> tests/`), including doc-only and state PRs; advisory when a test asserts a literal over 60 characters copied from a .md file.
- Enforced by: pre-push or Stop gate in done-check; slop advisory.
- Opt-out: `doc_tests = false`.
- Wire: infer whether any test reads .md files; if none, off.
- Cost: M. Value rank: 15.

## R16. Agent-facing text never tells an agent to stop, hand off or wait for the owner
- Issue: injected text makes autonomous agents stop for context or ask the owner. This is the agent-text half of the seed item "stop hooks"; R17 is the hook-robustness half.
- Seen: nonslop-1 (1fc9863e stopped at 210k "start a fresh session and run /coordinator"; 73360814 had to be told "Don't stop for context"; audit A3-A6, B1, B6, C5 same class; 15+ sentences across hooks, skills, docs; owner-only topics tags, releases, public, spend are exempt); OG-12 (owner: "Why restart coordinator? ... autocompact hooks").
- Rule: no text injected into an agent (hook output, deny messages, skills, agent prompts, rules, CLAUDE.md) contains "end the session", "fresh session", "stop and", "wait for the owner", "ask the owner", "the owner merges", except lines tagged owner-only.
- Enforced by: CI phrase lint over agent-facing files and hook string literals (generalise tests/test_agent_text.py, allowlist file); offered to wired projects for their CLAUDE.md/.claude/agents.
- Opt-out: `agent_text_lint = false`.
- Wire: infer whether the repo ships agent text; ask only for extra owner-only topics.
- Cost: S. Value rank: 16.

## R17. Hooks fail closed, finish in time, and never fail silently
- Issue: hooks time out and let the action through, exit 1 with no message, or emit output the harness truncates.
- Seen: nonslop-16 (SessionStart output over 10 KB persisted with a 2 KB preview, state never reached the coordinator, #52; malformed slice record made startup "exit 1 with no output"; `rules` exited 1 silently, #93); nonslop-7 (b2839255 guard parser 140 s vs 120 s kill, "the push goes through", fixed #49).
- Rule: (a) every gating hook declares `timeout` and fails closed; (b) every injected output stays at or under 8000 B on a worst-case fixture; (c) every hook on empty, garbled and malformed-config input exits with a one-line message.
- Enforced by: hooks.json/settings lint in doctor; CI fuzz test over hook commands.
- Opt-out: `hook_checks = false`.
- Wire: applies only if the repo defines hooks (.claude/settings.json, hooks/).
- Cost: M. Value rank: 17.

## R18. One toolchain pin, matching CI and local commands
- Issue: CI on `@stable`, local on an older version, so lints change under agents.
- Seen: kabl-6 (CI on `dtolnay/rust-toolchain@stable` until b89c448b 11-14; 7+ fix commits 13822083, a2659f43, e54fae9f, 63ad5acb, 4787410f, 6cb35376, 240e2e63; #186 CI 1.100.0, local newest 1.99.0, stable 1.93.0; #352 profile; no root rust-toolchain.toml; pin repeated in 9 workflow steps and `.nonslop.toml`).
- Rule: one pin file (`rust-toolchain.toml`, `.nvmrc`, `.python-version`, go.mod toolchain); every CI toolchain action and every `+version` in `[commands]` matches it; no `@stable`/`latest`.
- Enforced by: doctor lint; SessionStart warns when the local toolchain lacks the pinned version.
- Opt-out: `toolchain_pin = false`.
- Wire: infer language; read the pin from workflows and propose the file.
- Cost: S-M. Value rank: 18.

## R19. Base wiring has no machine-specific values (cloud wiring check)
- Issue: `.nonslop.toml` base values assume one laptop and break cloud sessions.
- Seen: kabl-11 (#352: `+1.99.0`, the `kabl_agents` sink, auto-merge in base; CLAUDE.md hardcodes absolute machine paths; every cloud session affected before the profile fix).
- Rule: no absolute host paths, local sink names or non-CI toolchains in base `.nonslop.toml`; they live under `[profile.laptop]`/`[profile.cloud]`; wire verifies with `CLAUDE_CODE_REMOTE=true nonslop doctor`.
- Enforced by: doctor lint; wire verify step.
- Opt-out: `portable_wiring = false`.
- Wire: ask "Does the project also run in cloud sessions?"
- Cost: S. Value rank: 19.

## R20. Release safety: version fields match the tag, published releases are not deleted
- Issue: version fields drift from the tag; an agent deleted a published release.
- Seen: aegis-13 (`wix.version` and MSIX `X.Y.Z.0` rules live in prose; release.yml checks tag vs tauri.conf only; beta.3 #79 hand-set; v1.0.0 released twice, runs 44932003649 and 44934617206, `gh release delete v1.0.0 --cleanup-tag` run in the same command that printed download counts); aegis "not found" (release workflow's first step fails on empty signing secrets, commit 5cd6ed5: a pattern to generalise).
- Rule: (a) release CI checks every version field against the tag; (b) the release workflow's first step checks each secret it uses is non-empty; (c) agents never delete or move a published release or tag (`gh release delete`, `git push --delete ... v*`, `git tag -f`).
- Enforced by: guard (extend the force-push denial); generated release preflight; doctor lint for (b).
- Opt-out: `release_safety = false`.
- Wire: infer version files and tag-triggered workflows; ask which fields must match the tag and how prereleases map to Windows numeric versions.
- Cost: S-M. Value rank: 20.

## R21. Paths written by an outside tool are not edited by agents
- Issue: bot-owned files (translations) conflicted with agent edits, and a data-coupled test broke the bot's PR for 11 hours.
- Seen: aegis-6 (weblate-aegis-app PR #30 failed 14 runs 12-11 05:51..16:54, 48723838516..48830199914, `i18n::tests::mostly_empty_files_are_not_offered`; fix #67 swapped Spanish for French, STATE: "first French translation will break it again"; Weblate rebase conflicts 12-07, owner rescue).
- Rule: (a) `[paths].external` globs are not edited by agents (hook denies; the slice reports BLOCKED); (b) tests use fixtures, not live content of external paths; (c) `nonslop status` lists open bot PRs (weblate, dependabot, renovate) with CI state.
- Enforced by: guard Edit/Write deny; slop advisory on tests referencing external paths; status.
- Opt-out: `external_paths = false` (or leave `[paths].external` empty).
- Wire: infer bot configs and bot PR authors; ask "Which paths does an outside tool write?"
- Cost: M. Value rank: 21.

## R22. Network fetches in scripts and workflows retry
- Issue: one transient 504 failed every job that fetches a tool.
- Seen: aegis-11 (run 48584572968 PR #48: `fetch-restic.sh` `curl: (22) ... 504` on windows-latest and both E2E jobs; `curl -sSfL` with no `--retry`; the script is a pre-step for every job and fresh worktree).
- Rule: `curl`, `wget`, `Invoke-WebRequest` in scripts and workflows carry a retry (`--retry 3 --retry-all-errors`, `--tries`, or a loop).
- Enforced by: slop/static lint on `scripts/**`, `*.sh`, `.github/workflows/*.yml` for added fetch lines; `check --all` for existing.
- Opt-out: `fetch_retry = false`.
- Wire: grep scripts CI calls; nothing to ask.
- Cost: S. Value rank: 22.

## R23. OS-gated code gets its cross-target check before push
- Issue: OS-only failures cost a CI round per OS.
- Seen: aegis-7 (#27 Windows clippy `unused_mut`; #32 Windows E2E missing `unzip`, gate change #33; #50 MSIX failed twice, runs 48613203064, 48615300773; #46 `.fold` failed on all 3 OS, run 48567657974; `check_windows`/`check_macos` are `cargo check -p aegis-agent` only; 40 CI failures; local builds banned).
- Rule: a diff adding `cfg(target_os)`, `#[cfg(windows)]`, `process.platform` or OS paths needs `[commands].check_<os>` evidence this session (or the gates run them); a `check_<os>` command narrower than the CI job is flagged.
- Enforced by: done-check; doctor lint.
- Opt-out: `os_checks = false`.
- Wire: infer CI matrix OSes and cfg-gated code; ask "May agents cross-check locally, or must every OS check go to CI?"
- Cost: M. Value rank: 23.

## R24. A builder holds at most one unpushed commit
- Issue: work lost when an agent hits its turn or time cap.
- Seen: nonslop-10 (c0c99fc7 12-10 kabl: 2-hour limit, half-done edit only local; audit B3: maxTurns drops the report; 1 seen).
- Rule: HEAD at most 1 commit ahead of upstream in a slice worktree.
- Enforced by: PostToolUse hook on `git commit` prints "push now" at 2 or more ahead.
- Opt-out: `push_early = false`.
- Wire: always on.
- Cost: S. Value rank: 24.

## R25. Read-only agents do not move a shared checkout
- Issue: reviewers detached or moved the main checkout.
- Seen: nonslop-11 (STATE.md:23 reviewer `git checkout <sha>`; 60f9ae11 12-06 "main checkout is detached at bdb0ae7"; 2 calls in transcripts).
- Rule: an agent of read-only type may not run checkout, switch, reset, merge, pull, stash outside a scratch worktree it created; main stays on the default branch.
- Enforced by: guard keyed on agent_type; SessionStart warns on a detached or off-default main.
- Opt-out: `readonly_agents = false`.
- Wire: always on; infer default branch.
- Cost: S. Value rank: 25.

## R26. Concurrent agents write scratch only under their own id
- Issue: subagents share the parent's scratchpad and clobber files.
- Seen: nonslop-13 (this mining run: `runs.json` got a second writer's JSON; STATE.md:12 builders overwrote compact-<parent>.md; 2 seen).
- Rule: scratch writes go under a directory keyed by agent_id; shared files have one owner.
- Enforced by: guard advisory on Write/redirect into the scratch root without an agent-id segment.
- Opt-out: `scratch_isolation = false`.
- Wire: always on.
- Cost: S. Value rank: 26.

## R27. Every command the agent text requires is allowed
- Issue: unattended agents park on a permission prompt for a command their own instructions require.
- Seen: nonslop-14 (audit A8 `gh api`; STATE.md:70 classifier denied `gh pr merge` after /clear; STATE.md:83 `gh pr edit` fails; 3 commands).
- Rule: every backticked command in agent text matches an allow rule and no deny rule.
- Enforced by: CI test matching agent text against .claude/settings.json permissions; doctor.
- Opt-out: `allowlist_check = false`.
- Wire: infer from settings.json and agent text; ask only when a required command is under a deny rule.
- Cost: M. Value rank: 27.

## R28. Slice and file size caps
- Issue: oversized slices and huge files make builders compact repeatedly.
- Seen: nonslop-4 (audit 2026-12-10: 243 PRs, 2.6M tokens per slice; STATE.md:87 6 of 8 aegis builders compacted twice, 31 sed reads of app.js, 22 of ipc.rs; slop.py is 1617 lines).
- Rule: non-test, non-lock PR diff at or under N lines and M files (p75 of last 50 merged PRs, label overrides); no source file past L lines without an `allow_large` entry.
- Enforced by: CI PR-size check; slop advisory that blocks past L. `slice new` already caps Scope In at 12 files (#53).
- Opt-out: `size_caps = false`.
- Wire: infer N, M from `gh pr list --state merged --json additions,files` and L from the repo's p95 file length; ask only if under 20 merged PRs.
- Cost: M. Value rank: 28.

## Not rules (nonslop bugs or features, with evidence)
- Plugin version skew in a running session (nonslop-9): STATE.md:74 builders under 0.2.26 hooks denied `python3 cli/nonslop`; 1fc9863e "older hooks block" two checks; the mining run's guard denied `cd .../nonslop; wc` and `gh -R` that 0.2.56 (B8) fixed. Fix: SessionStart records loaded version, PreToolUse notes it once.
- `slice verify` leaves the main checkout detached (aegis-14; STATE.md "`git switch master` after"; 12-10 night report; at least twice). Restore HEAD in a `finally`.
- Squash merges make merged worktrees show UNPUSHED (aegis-14; cc14db5f 12-07, #7..#20). status/clean should treat a merged-PR branch as pushed.
- Stop hook flags a merged release branch with a deleted remote as "no upstream" (aegis-14; e0d96f19 11-21). Done-check should accept a merged PR.
- A builder can end with no report (aegis-14; STATE: "check `nonslop status` and verify yourself"). SubagentStop should require a DONE/BLOCKED line.
- Moving an `#[allow]` block to a new file is blocked as `suppression-added` (aegis-14, ipc split). Diff mode should match moved lines.
- Merges blocked by the auto-mode classifier unless the owner's words are in session (aegis-14, 6 hits; nonslop-14 STATE.md:70). Relay the merge-policy line into the session.
- `nonslop clean --apply` cannot remove worktrees holding a clean pushed submodule (OG-11; 19 worktrees, 3.0 GB; 55cc9554 brief). Treat as removable.
- `gh run view --log-failed` printed nothing for Overgrown (OG sources note; logs fetched via `gh api .../actions/jobs/<id>/logs`). Tool-fix candidate; evidence is one line.
- Owner-initiated pause/restart (kabl-12: ~45 owner messages to save state or restart; "STOP WORK AND SAVE STATE FOR A RESTART" 11-23): a `nonslop pause` flag is a feature, not a project rule, and OG-12 plus the owner's rule ("autocompact handles it") already cover restarts. Not carried as a rule.
- Weblate token readable in `.claude/settings.local.json` env (aegis "not found"): advisory only, no evidence of misuse. Dropped.
