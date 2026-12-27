# Compatibility

> **Covers:** the complete list of the stable and experimental surface (commands, hooks, skills, agents, `.nonslop.toml` keys, environment variables, exit codes) and the versioning policy; tests/test_surface.py checks it against the code. **Read when:** you add, rename or remove a command, hook, config key or environment variable, or need to know whether a behavior may change in a release.

This page lists what nonslop keeps stable for scripts, CI and wired projects, and how version numbers say when that changes. It is the complete list of nonslop's surface for 1.0: every command, hook, skill, agent, `.nonslop.toml` key and environment variable a user can reach. It is read off the code at 0.2.48, and [tests/test_surface.py](../../tests/test_surface.py) fails when the code has an entry this page lacks, or this page names one the code no longer has. Each exit code names the file and function it comes from.

Every entry is **stable** or **experimental**. An experimental entry may change or go in a minor release, before and after 1.0.0, and says why it is experimental. Anything not listed here is not part of the surface.

## Versioning policy

The version is `version` in [plugin/.claude-plugin/plugin.json](../../plugin/.claude-plugin/plugin.json), and it follows semantic versioning.

- From 1.0.0, a change that breaks a stable entry under [Surface](#surface) needs a major bump. Its [CHANGELOG.md](../../CHANGELOG.md) entry has an `Upgrade:` line that says what a wired project or script must change.
- A new command, argument, key, record field or output field is a minor bump. Scripts should ignore fields and keys they do not know.
- A fix that leaves the listed surface as it is, is a patch bump.
- An entry marked **experimental** may change or be removed in a minor release; its `CHANGELOG.md` entry still has an `Upgrade:` line.
- Before 1.0.0, minor and patch bumps may still break the surface. The `Upgrade:` line of each entry says what to change.

## Surface

### Commands and exit codes

`nonslop --help`, `-h` or `help` prints the usage and exits 0. No command, or an unknown one, prints the same usage and exits 2 ([cli/nonslop](../../plugin/cli/nonslop) `main`).

Every command below that reads `.nonslop.toml` exits 1 with a message when the current directory is not in a git repository or the project has no `.nonslop.toml` (`cli/nonslop` `project_root`, `load_project`; [scripts/slice_cli.py](../../plugin/scripts/slice_cli.py) `project`; [scripts/stats.py](../../plugin/scripts/stats.py) `cmd_stats`). When `.nonslop.toml` is not valid TOML, every command that reads it, `rules` included, prints one line `nonslop: .nonslop.toml: <error>` on stderr and exits 1 ([scripts/nonslop_config.py](../../plugin/scripts/nonslop_config.py) `parse_config`, `ConfigError`).

A usage error, which includes an argument the table does not list, prints the command's usage line on stderr and exits 2, except `nonslop gate` and `nonslop ci`, where 2 means park or timeout and a usage error exits 64 (`nonslop_config.py` `usage_error`). It runs nothing.

| Command | Exit codes | Read from | Status |
|---|---|---|---|
| `nonslop init [--from <file.toml>]` | 0 wired; 1 unreadable or invalid `--from` file, a file `init` would change that it cannot read or merge (a settings file that is not valid JSON, is not an object or holds a wrongly typed key, `.claude` that is not a directory, a settings file or `.gitignore` that cannot be read and written, a symlink to nothing in place of any of these or of `.nonslop.toml`, a folder that cannot be written where one of them is missing; the file is named and nothing is written), or not in a git repository; 2 usage error | `cli/nonslop` `cmd_init`, `merge_settings` | stable |
| `nonslop doctor` | the exit code of `slop doctor`, which is 0 ([tools/slopstop/slop.py](../../plugin/tools/slopstop/slop.py) `cmd_doctor`); 1 when not wired; 2 any argument. Its build memory and compaction advice (`WARNING` and `note` lines, [workflow.md](workflow.md)) never changes the exit code, and its wording and rules are not part of the stable surface | `cli/nonslop` `cmd_doctor`; [scripts/advice.py](../../plugin/scripts/advice.py) | stable |
| `nonslop check [--all \| --staged \| --base <ref>] [--fast] [--json]` | 0 no blocking slop finding and every `[done].run` gate passed; 1 otherwise, also when `--base` or `[slop] base` names a ref git does not have; 2 usage error, also `--base` without a ref. The arguments go to `slop check`. With neither given, when no default branch in the clone shares history with HEAD (a shallow CI checkout), only uncommitted and untracked work is checked, so it can exit 0 without having read the commits: fetch the default branch with its history | `cli/nonslop` `cmd_check`; `slop.py` `cmd_check` | stable |
| `nonslop gates` | 0 every gate in `[verify].run` (else `[done].run`) passed; 1 a gate failed, timed out or could not start, or no gates are configured; 2 any argument | `cli/nonslop` `cmd_gates`; [scripts/gates.py](../../plugin/scripts/gates.py) `run_gates` | stable |
| `nonslop rules` | 0; 1 not in a git repository, no `.nonslop.toml` or invalid `.nonslop.toml`; 2 any argument | `cli/nonslop` `cmd_rules`; [scripts/session_start.py](../../plugin/scripts/session_start.py) `main` | stable |
| `nonslop slice new <brief.md> [--force]` | 0 record written; 1 brief not ready, a record for the branch already open (without `--force`), `[slice] max_in_flight` reached (`--force` does not pass it), scope overlaps an open slice or covers more than 12 files (without `--force`), unreadable brief; 2 usage error, also an option other than `--force` | `slice_cli.py` `cmd_new` | stable |
| `nonslop slice verify <branch>` | 0 verified; 1 a check failed. Also 1, with no verdict line, when the branch is not on origin, is missing, has no slice record (or none with `Scope In`), its worktree cannot be created, or `origin/<default branch>` (or the slice's base) is not in the clone or shares no history with the branch, so what changed cannot be told; 2 usage error | `slice_cli.py` `cmd_verify` | stable |
| `nonslop slice review <branch> <clean\|minor\|must-fix> --sha <sha>` | 0 verdict recorded; 1 `--sha` does not match the branch head (stale verdict), branch missing; 2 usage error, also `--sha` missing or not 7 to 40 hex characters | `slice_cli.py` `cmd_review` | stable |
| `nonslop slice close <branch> <merged\|closed>` | 0 record closed, whether or not the worktree could be removed; 1 no record for the branch; 2 usage error | `slice_cli.py` `cmd_close` | stable |
| `nonslop slice show <branch>` | 0 record printed; 1 no record; 2 usage error | `slice_cli.py` `cmd_show` | stable |
| `nonslop slice` (no or unknown subcommand) | 2, with the subcommand usage | `slice_cli.py` `cmd_slice` | stable |
| `nonslop status [--no-remote]` | 0; 2 any other argument. `--no-remote` skips fetching and GitHub. After a fetch that succeeded it prints a WARNING when the state file is not what the default branch on origin has | `slice_cli.py` `cmd_status` | stable |
| `nonslop clean [--apply]` | 0; 1 GitHub unreadable: the REST pulls list (`gh api repos/{owner}/{repo}/pulls`) failed or gh is missing (no worktree removed); 2 usage error. Also lists (removes, with `--apply`) the scratch of finished agents | `slice_cli.py` `cmd_clean` | stable |
| `nonslop scratch rm <path>...` | 0 every path removed, or nothing to remove at a missing one; 1 a path refused (outside the scratch directory, the root, `<scratch>/nonslop`, a symlink on the way or in the tree: nothing deleted) or a delete failed; 2 usage error | `slice_cli.py` `cmd_scratch` | stable |
| `nonslop docs <word> [<word>...]` | 0 something matched: first one line `<path>  <Covers sentence>` per indexed doc whose index row holds every word, then each other indexed doc whose text holds every word as `<path>` followed by up to 3 lines `  <line>: <text, cut at 160 characters>`; ranked by match count, then path; at most 10 docs; words are literal substrings, any case; reads the working tree; 1 `no doc matches: <words>`; 2 no index in the working tree or no word | [scripts/docs_check.py](../../plugin/scripts/docs_check.py) `cmd_docs` | **experimental**: new; its output is meant for people and agents, and its layout may still change |
| `nonslop docs uncovered` | 0, also when files are uncovered: advisory, never a gate. Prints `<n> files no Code glob in <index> matches:`, then per top-level folder `<folder>/ (<n>)` (`./` for the repository root) and its files indented by two spaces, or `all code is covered`. Leaves out `*.md`, `eval/` and `[docs] uncovered_ignore`; 1 not in a git repository or invalid `.nonslop.toml`; 2 no index at `HEAD` or usage error | [scripts/docs_check.py](../../plugin/scripts/docs_check.py) `cmd_docs` | **experimental**: new; its output is advisory and meant for people, and its layout may still change |
| `nonslop stats [--json] [--since <days>]` | 0; 2 usage error, also `--since` without a number after it | `stats.py` `cmd_stats` | **experimental**: built on the hook logs, whose formats are not covered; what it counts is still being worked out |
| `nonslop slop <args>` | the exit code of `tools/slopstop/slop.py <args>`, passed through | `cli/nonslop` `cmd_slop`; `slop.py` `main` | stable |
| `nonslop gate [--wait] [--interval <s>] [--path <dir>]` | 0 every check passed; 1 a check failed; 2 park (on battery below 20%); 64 usage error. `--wait` repeats on 1 only | [scripts/gate.py](../../plugin/scripts/gate.py) `cmd_gate`, `evaluate` | **experimental**: new, written for the author's own machines, and used by nobody else yet |
| `nonslop ci <pr> [--timeout <s>] [--interval <s>]` | 0 every check run and commit status on the pull request's head passed; 1 a check failed (each failing name and its URL printed, and again at the end for the checks failing now); 2 `--timeout` (default 1800) passed with checks still running (each printed); 3 no check appeared within 120 s of the head, or every check was skipped or neutral (none passed); 4 GitHub could not be read in 3 polls in a row (a `GitHub unreadable, retrying` line for the first two, `GitHub unreadable, giving up` for the third; a good poll resets the count; the timeout still applies; a 404 on the head's checks counts as an unreadable poll), also at once a pull request that does not exist (404 on the pull request), gh not installed, or gh not logged in (HTTP 401 or `gh auth login`) (gh's error printed); 5 closed without merging; 6 merged (whatever its checks did); 64 usage error, also an `--interval` (default 30) below 5 or not finite; 130 Ctrl-C. Waits on the new head when the head moves | [scripts/ci_wait.py](../../plugin/scripts/ci_wait.py) `cmd_ci`, `wait` | stable |
| `nonslop dispatch next <queue.toml> --owner <id> --pid <pid>` | 0 a job claimed; 1 nothing can be claimed now, the gate failed, invalid queue or state file; 2 park or usage error | [scripts/dispatch.py](../../plugin/scripts/dispatch.py) `cmd_next`, `cmd_dispatch` | **experimental**: new; the queue file format and claim rules are proven only on the author's own machines |
| `nonslop dispatch done <queue.toml> <n>` | 0 marked done; 1 no job `n`, invalid queue or state file; 2 usage error | `dispatch.py` `cmd_done` | **experimental**: new; the queue file format and claim rules are proven only on the author's own machines |
| `nonslop dispatch show <queue.toml>` | 0; 1 invalid queue or state file; 2 usage error | `dispatch.py` `cmd_show` | **experimental**: new; the queue file format and claim rules are proven only on the author's own machines |
| `nonslop dispatch label <repo-dir> <pr> needs-device\|cloud-ok` | 0 label set and the other removed; 1 a GitHub call failed, gh is missing, not a directory; 2 usage error | `dispatch.py` `cmd_label` | **experimental**: new; the queue file format and claim rules are proven only on the author's own machines |
| `nonslop machine [use <profile> \| profiles \| init]` | 0 shown, switched, listed, or `init` wrote the defaults or kept an existing `machine.toml`; 1 not Linux; 2 usage error, an unknown profile (the valid names printed), a malformed `machine.toml` (its path and the error printed; also a top-level `enforce` that is not `true` or `false`), an active profile `machine.toml` no longer has, unreadable `/proc/meminfo` or reservation file | [scripts/machine.py](../../plugin/scripts/machine.py) `cmd_machine`, `load_config` | **experimental**: new; the `machine.toml` format, the presets and the admission rule are proven only on the author's own machine |
| `nonslop heavy [--size <S> \| --kind <kind>] [--no-wait] -- <cmd...>` | the command's exit code (128 + n when a signal n ended it, 127 when it could not start); 75 not admitted under `--no-wait`; 2 usage error, a size that never fits (MemTotal - `keep_free`; the message names the key to lower), an unknown kind, or the errors `machine` exits 2 on; 128 + n when signal n stopped it while waiting. Not Linux: runs the command directly and exits with its code. Heavy-build gates run through it, and the guard denies a heavy build not run through it unless `machine.toml` sets `enforce = false` ([workflow](workflow.md#machine-wide-memory-machine-and-heavy)) | `machine.py` `cmd_heavy`, `admit`, `refusal` | **experimental**: new; the `machine.toml` format, the presets and the admission rule are proven only on the author's own machine |

A command name, an argument listed here, or the meaning of one of these exit codes does not change within a major version.

### Lines meant for scripts

These are printed on stdout. Other lines around them are for people and may change.

- `ok  <text>`: success of `slice new`, `slice verify`, `slice review` and `slice close` (two spaces after `ok`). The `slice verify` one starts `ok  <branch> verified at <sha9>` and may go on with ` (slop checks and scope only: no gates configured)` and ` (slop tools missing: <names>)`.
- `FAIL <text>`: one per failure of `slice verify`, then a summary `FAIL <branch> at <sha9>: <n> failure(s)`. The text of a gate failure ([scripts/gates.py](../../plugin/scripts/gates.py) `run_gate`) and of a slop check that crashed can span several lines, so a `FAIL` line can be followed by continuation lines without the prefix. Count failures from the verdict line, not by counting `FAIL` lines.
- `FAIL docs: ...` lines of `slice verify` ([scripts/docs_check.py](../../plugin/scripts/docs_check.py) `docs_failures`): ``docs: <files> is covered by <doc>: update <doc>, or add a commit trailer `Docs-unchanged: <doc>: <reason>` `` (one per doc, naming up to 3 files, then `and <n> more`); `docs: <doc> Code glob <glob> matches no file`; `docs: <index> links to <path>, which does not exist`; `docs: <index>:<line> cannot be read` (with `: the table has no Code column` on a table header); `docs: <index>:<line> row lacks Covers/Read when` (an empty cell under a **Covers** or **Read when** column); `docs: <path> is not in <index>` (a tracked `*.md` under the index's folder that no row lists); `docs: <doc> header missing` and `docs: <doc> header differs from <index>` (the first non-blank line after the doc's H1 is not `> **Covers:** <cell> **Read when:** <cell>`, or its sentences differ from the row's cells); `docs: <path>:<line> links to <target>, which does not exist` (a relative link, `<target>` as written, in a `.md` changed in the slice); `docs: could not read the docs at <head>: <error>`; `.nonslop.toml: <error>` (an unreadable config or a `[docs]` key of the wrong type); `docs: <index> exists on origin/<default> but not at the slice head`; `docs: could not read <index>, the files or the commits of <base>..<head>`. In these lines `<doc>` is the doc's path from the repo root (the link target resolved against the index's folder, without `#fragment` or `?query`). The commit trailer that excuses a doc is `Docs-unchanged: <doc path from the repo root>: <reason of three words or more>`, its key matched in any case; only git's trailer block (the last paragraph of the message) counts.
- `ESCALATE: <text>`: `slice review` recorded a must-fix round at or past `[slice] max_review_rounds` (default 2, so the second); the text carries `ACTION: decide <branch>: merge now ... or one more round`.
- The last line of `slice verify` when it reached a verdict: one JSON object, `{"type": "verdict", "slice": <branch>, "sha": <full sha>, "ok": <bool>, "failures": <int>}` (`slice_cli.py` `cmd_verify`).
- `slice show`: the slice record as one JSON object (see [Slice records](#slice-records)).
- `nonslop check --json`: slopstop's findings as a JSON array of objects with `rule`, `file`, `line`, `msg`, `sev` (`block` or `warn`), `tool` and `hint` (`slop.py` `cmd_check`). With `--json`, stdout holds only that array; the gate lines go to stderr (`cli/nonslop` `cmd_check`).
- `stats --json` (experimental, as `stats` is): one JSON object with `gates`, `hook_logs`, `tokens_by_branch` and `slices`. `slices` maps each slice branch to `{status, dispatches, review_rounds, must_fix_rounds, verify}`, where `verify` is `true`, `false` or `null` (`stats.py` `collect`, `slice_stats`). The keys inside `gates`, `hook_logs` and `tokens_by_branch` follow slopstop's rules and the hook logs, and are not covered.
- `dispatch next` (experimental, as `dispatch` is): a claim prints `job <n>: <repo> <branch> ...`; `<n>` is the number `dispatch done` takes (`dispatch.py` `describe`).

### `.nonslop.toml`

Every table and key the code reads. This is the reference; [docs/workflow.md, Configuration](workflow.md#configuration) points here. The default is what the code uses when the key is missing; [templates/nonslop.toml](../../plugin/templates/nonslop.toml), which `nonslop init` copies, sets some keys to other values and leaves some out; [templates/nonslop.reference.toml](../../plugin/templates/nonslop.reference.toml) has the same values and explains them. `[slop]` defaults are `DEFAULTS` in [tools/slopstop/slop.py](../../plugin/tools/slopstop/slop.py). Removing or renaming a stable key, or changing what a value means, is a breaking change. A key `<name>` means the project names the keys itself.

| Table | Key | Default | Meaning | Status |
|---|---|---|---|---|
| `[commands]` | `<name>` | none | A command agents must use, shown to every agent when not empty; run without a shell. `[done].run`, `[verify].run` and `[verify].setup` name these keys, and a command they name may not hold an unquoted shell operator or a newline between two commands | stable |
| `[commands]` | `clean` | none | Run after a slice passes, when `[done] auto_clean` is true | stable |
| `[slop]` | `allow_suppress` | `[]` | Substrings of lint suppressions agents may still add | stable |
| `[slop]` | `allow_suppressions` | `false` | `true` lets agents add any suppression | stable |
| `[slop]` | `base` | `"auto"` | What `nonslop check` diffs against: `auto`, `HEAD` or a ref | stable |
| `[slop]` | `block` | `[]` | Rule ids forced to block | stable |
| `[slop]` | `clone_min_lines` | `8` | Fewest lines of an added block that `near-duplicate-code` matches against existing code | stable |
| `[slop]` | `disable` | `[]` | Rule ids, or prefixes ending in `*`, to drop | stable |
| `[slop]` | `exclude` | build and vendor folders | Globs not checked; extends the built-in list | stable |
| `[slop]` | `jscpd_min_tokens` | `50` | Smallest clone jscpd reports | stable |
| `[slop]` | `large_file_lines` | `1500` | Line count at which `file-too-large` fires | stable |
| `[slop]` | `max_findings` | `8` | Most findings shown at once | stable |
| `[slop]` | `protected` | `[]` | More globs agents may not edit; extends the built-in list | stable |
| `[slop]` | `stop_retries` | `2` | Times Stop blocks on the same findings before letting go | stable |
| `[slop]` | `warn` | `[]` | Rule ids forced to warn | stable |
| `[slice]` | `max_in_flight` | `1` | Most open slices; `slice new` refuses another | stable |
| `[slice]` | `max_review_rounds` | `2` | Must-fix review rounds before `slice review` prints `ESCALATE:` and `status` asks for an owner decision | stable |
| `[done]` | `branch_prefix` | `"claude/"` | Branches the finish checks and the merge guard treat as slices | stable |
| `[done]` | `require` | `["clean_tree", "pushed", "pr"]` | Finish checks a slice must pass; `pr` is skipped when the URL of every remote shows it is not on GitHub ([workflow](workflow.md#hooks)) | stable |
| `[done]` | `run` | `[]` | `[commands]` keys run as gates before a slice may end | stable |
| `[done]` | `gate_timeout_s` | `1800` | Seconds one gate may run; all the gates of one run share a 1800 s deadline, so a gate gets less when less is left | stable |
| `[done]` | `auto_clean` | `false` | Run `[commands] clean` once a slice passes | stable |
| `[done]` | `min_free_gb` | `0` (off) | Refuse to finish below this much free disk | stable |
| `[done]` | `stop_retries` | `2` | Times the same failures may come back before the agent is let go as `released` | stable |
| `[done]` | `plain` | `true` | A main session on no slice that changed the project runs the `run` gates when it stops, 120 s for all of them, and the slop check over the files it changed, 60 s; a failing set of gates blocks once per session, a set of findings once. `false` turns both off; not a boolean is a config error ([workflow.md](workflow.md#plain-sessions)) | stable |
| `[done.expect]` | `<name>` | none | A pattern gate `<name>`'s output must contain, so a gate that ran nothing fails | stable |
| `[verify]` | `run` | `[]` (then `[done].run`) | Gates `nonslop gates` and `slice verify` run | stable |
| `[verify]` | `setup` | `[]` | `[commands]` keys `slice verify` runs in its fresh worktree before the gates (install, code generation); the first failure fails verify and no gate runs; `nonslop gates` does not run them | stable |
| `[merge]` | `guard` | `true` | Check a slice is verified, reviewed and green before the coordinator's `gh pr merge` | stable |
| `[merge]` | `require` | `["verify", "review", "ci"]` | What the merge guard checks | stable |
| `[merge]` | `allow_no_ci` | `false` | Let the guard pass a pull request with no CI checks | stable |
| `[merge]` | `coordinator` | `"auto"` | `auto`: the coordinator merges once the guard passes; `ask` (or anything else): only on the owner's word | stable |
| `[guard]` | `secret_read` | `true` | Deny reading secret files into the conversation | stable |
| `[context]` | `budget_tokens` | three quarters of the context window, at most 200000; 200000 when Claude Code sends no window | Main-session token budget; `0` turns it off. In a cloud session it is capped at 90% of the host's auto-compaction point, `(CLAUDE_CODE_AUTO_COMPACT_WINDOW - 20000) * CLAUDE_AUTOCOMPACT_PCT_OVERRIDE / 100` (an unset percentage counts as 100) | stable |
| `[context]` | `cloud_base_tokens` | `150000` | Starting figure of the token estimate in a cloud session whose transcript carries no usage, deliberately below the ~226k a fresh Duet cloud thread measured (2026-12-11); a value that is not a positive whole number keeps the default | stable |
| `[state]` | `file` | none (template: `docs/STATE.md`) | The coordinator's handover file, printed at session start | stable |
| `[env]` | `scratch` | `".claude/tmp"` | Project-relative, git-ignored scratch root | stable |
| `[env]` | `audio_sink` | none | A null audio sink agents must use | **experimental**: written for one project's audio tests; no other use seen |
| `[docs]` | `index` | `"docs/INDEX.md"` | The docs index whose **Code** column `slice verify` checks changed files against, read at the slice's head; missing there and on `origin/<default>` skips the check, missing only at the head fails | stable |
| `[docs]` | `check` | `true` | `false` turns the docs gate in `slice verify` off; a value that is not a boolean fails verify as a config error | stable |
| `[docs]` | `header_exempt` | `["CHANGELOG.md", "THIRD_PARTY.md"]` | Globs of indexed docs that need no `> **Covers:** ... **Read when:** ...` header; a list replaces the default, it does not extend it. The `[state] file`, docs under `plugin/` and docs outside the repository are always exempt; a value that is not a list of globs fails verify as a config error | stable |
| `[docs]` | `uncovered_ignore` | `[]` | Globs `nonslop docs uncovered` leaves out, besides `*.md` and `eval/`; a value that is not a list of globs is a config error | stable |
| `[queue]` | `tests` | `[]` | Test files, or globs of them, that the gate named by `gate` stands for ([tools/queue.md](../tools/queue.md)) | **experimental**: new, used in this repository only |
| `[queue]` | `run` | none | How one test file is run, with `{test}` in place of its path; needed with `tests` | **experimental**: new |
| `[queue]` | `gate` | `"tests"` | The `[commands]` key those test files stand for | **experimental**: new |
| `[queue]` | `select` | `"off"` | `off`: the gate runs whole. `first`: the tests a change can affect run first, then the others. `only`: the others are left out, and everything still runs every `full_every_h` hours. Needs `NONSLOP_PASS_KEY` in the environment; without it the gate runs whole | **experimental**: new |
| `[queue]` | `reuse` | `false` | Leave out a test that passed on exactly this code, tools and environment. Needs `NONSLOP_PASS_KEY` as `select` does | **experimental**: new |
| `[queue]` | `full_every_h` | `24` | With `select = "only"`, hours between runs of everything | **experimental**: new |
| `[queue]` | `max_age_h` | `168` | A recorded pass older than this never counts | **experimental**: new |
| `[queue]` | `timeout_s` | `600` | Seconds one test file may run | **experimental**: new |
| `[queue]` | `jobs` | `0` (one per CPU) | Test files run at the same time | **experimental**: new |
| `[queue]` | `env` | all variables | The only environment variables the tests get, besides `PATH` and `HOME` | **experimental**: new |
| `[queue]` | `set_env` | none | Variables set for the tests; `{tmp}` and `{scratch}` stand for folders made for each test | **experimental**: new |
| `[queue]` | `trust` | `[]` | Network addresses and live files the owner answers for: a test may use them and still be recorded | **experimental**: new |
| `[queue]` | `depends` | `[]` | Globs of what the tests use, where they cannot be watched | **experimental**: new |
| `[queue]` | `branch_prefix` | `"nonslop-queue/"` | Reserved for the merge queue's own branches; nothing reads it yet | **experimental**: new |
| `[commits]` | `check` | `true` | `false` turns the commit message check in `slice verify` off; a value that is not a boolean fails verify as a config error | stable |
| `[commits]` | `subject_max` | `72` | Longest allowed commit subject; a whole number of at least 20, else a config error | stable |
| `[commits]` | `body` | `false` | `true` requires a body line besides trailers. The subject rule accepts an upper-case, digit or backtick first character (`str.isupper()` decides for a non-ASCII letter), a type prefix such as `feat: ` or `fix(api): ` and a first word with an inner capital (`iOS`) | stable |
| `[rules]` | `notes` | `[]` | Extra one-line rules shown to every agent | stable |
| `[rules]` | `self_fix` | `true` | done-check refuses a builder's `BLOCKED` hand-back without `tried:`, exactly one `needs:` (`decision`, `secret`, `spend`, `public`, `irreversible`, `physical`, `scope`) and, when the owner must act, a `run:` command; `false` lets a bare `BLOCKED` through. A value that is not a boolean keeps the rule on there and is a config error for `self_fix()` | stable |
| `[rules]` | `no_attribution` | `true` | Fail verify and refuse a merge when a slice commit or the PR title or body credits Claude (a Co-Authored-By or Claude-Session trailer, a line that is only a claude.ai/code session link, a "Generated with/by Claude Code" line); the Bash guard also denies a `git commit`, `git commit-tree`, `git tag` command, or a pull request created or edited with `gh`, whose message carries such a line; `false` turns all three off | stable |
| `[rules]` | `ci_polling` | `true` | The Bash guard denies, in the main session and subagents: `gh pr checks --watch`; `gh run watch` without `run_in_background`; a `for`, `while` or `until` loop (or `watch`) that sleeps between CI reads (not a `for` loop whose every CI read uses its loop variable); and a foreground `sleep` over 5 seconds beside a CI read or as the whole command. `false` turns it off; a value that is not a boolean keeps the rule on in the guard and is a config error for `ci_polling()` | stable |
| `[profile.cloud]` | `<table>` | none | Tables laid over the rest of the file, key by key, in a cloud session ([scripts/nonslop_config.py](../../plugin/scripts/nonslop_config.py) `apply_profile`) | **experimental**: new; the cloud and laptop split is used only in the author's own setup |
| `[profile.laptop]` | `<table>` | none | The same, outside a cloud session | **experimental**: as `[profile.cloud]` |

### Environment variables

Variables a user may set. Variables nonslop only reads from Claude Code or the shell, and the selftest's own, are under [Not covered](#not-covered).

| Variable | Read by | Meaning | Status |
|---|---|---|---|
| `NONSLOP_BUDGET_TOKENS` | [scripts/context_budget.py](../../plugin/scripts/context_budget.py) `budget` | Replaces `[context] budget_tokens`; a value that is not a number is ignored. Capped in a cloud session like the file's value | stable |
| `NONSLOP_SIDE` | [scripts/nonslop_config.py](../../plugin/scripts/nonslop_config.py) `side` | `cloud` or `laptop`: which `[profile.*]` applies; unset, `cloud` when `CLAUDE_CODE_REMOTE=true`, else `laptop` | **experimental**: as `[profile.cloud]` |
| `SLOP_ALL` | [tools/slopstop/slop.py](../../plugin/tools/slopstop/slop.py) `opted_in` | `1`: slopstop's edit hooks act in a project without `.nonslop.toml` or `.slop.toml` | stable |
| `SLOP_FAIL_OPEN` | `slop.py` `hook_crashed`; [scripts/guard.py](../../plugin/scripts/guard.py) | `1`: a denying hook that crashes lets the call through instead of denying it | stable |

### Briefs

`nonslop slice new` reads a brief with `## Task`, `## Branch`, `## Scope` (with `In:` paths and optional `Out:` text), `## Done means` (one item per line, numbered or bulleted) and optional `## Gate files` ([scripts/slices.py](../../plugin/scripts/slices.py) `parse_brief`). Making a brief that passes today fail is a breaking change.

### Slice records

One JSON file per slice branch under `<scratch>/nonslop/slices/` in the main checkout (`slices.py` `record_path`; `nonslop_config.py` `state_dir`). The merge guard, `status`, `stats` and the finish hooks read these fields:

| Field | Written by |
|---|---|
| `branch`, `title`, `scope_in`, `scope_out`, `done`, `gate_files`, `brief`, `created`, `dispatches`, `base` (the branch the pull request targets, when the brief names one; `""` or absent means the default branch) | `slice new` |
| `status`: `open`, `blocked`, `released`, `merged` or `closed` (the first three count as in flight) | every writer |
| `updated` | every save |
| `reviews`: list of `{sha, verdict, ts}` | `slice review` |
| `verify`: `{sha, ok, failures, notes, ts, base}` (`base` is the branch it compared with; absent means the default branch) | `slice verify` |
| `done_check`: `{sha, ok}`, with `failures` when `ok` is false | the finish check ([scripts/done_check.py](../../plugin/scripts/done_check.py)) |
| `blocked`: `{sha, uncommitted, worktree}` | the finish check, when a builder stops to ask |
| `slop_released`: `{ts, session, sha, output}` or slopstop's own release entry | the slop-stop hook ([scripts/slop_stop.py](../../plugin/scripts/slop_stop.py)) |

### What `nonslop init` sets up

`nonslop init` writes no hooks. It copies the template to `.nonslop.toml` when that file is missing, merges `env` (`CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH`), writes no auto-compact window (a project `autoCompactWindow` or `CLAUDE_CODE_AUTO_COMPACT_WINDOW` would override the user's `/autocompact`), removes `env.CLAUDE_CODE_AUTO_COMPACT_WINDOW` left by older runs only when it is exactly `"200000"` (any other value stays, with a printed note), `extraKnownMarketplaces.nonslop`, `enabledPlugins["nonslop@nonslop"]` (keeping any value already set) and the `permissions` lists of [templates/settings.json](../../plugin/templates/settings.json) into the project's settings, removes the retired allow rules in `RETIRED_ALLOW` from `.claude/settings.json`, and adds `.claude/tmp/` to `.gitignore`. The deny rules, `env`, the marketplace and the plugin entry go into `.claude/settings.json`, which the team shares. The allow rules go into `.claude/settings.local.json`, each person's own, which `init` adds to `.gitignore` when git does not ignore it yet (it warns when git still does not); allow rules already in `settings.json` stay, apart from the retired ones. In a git worktree Claude Code 2.1.211 and later reads the local file at the main checkout's root, so builders get the allow rules too (`cli/nonslop` `cmd_init`, `merge_settings`). Which files it touches is stable; the rules inside the permission lists are not (see [Not covered](#not-covered)).

### Hooks

The hooks come from the plugin itself, [hooks/hooks.json](../../plugin/hooks/hooks.json), for every project with the plugin enabled; `nonslop init` writes none. Every registration, with the script it runs under the plugin root. An event, its matcher and the script it runs are the surface; what a hook prints and which commands the guard denies are not (see [Not covered](#not-covered)).

| Event | Matcher | Runs | Status |
|---|---|---|---|
| `SessionStart` | `startup\|clear\|compact` | `scripts/session_start.py` | stable |
| `SessionStart` | `resume` | `scripts/session_start.py --resume` | stable |
| `PreCompact` | `auto\|manual` | `scripts/pre_compact.py` | stable |
| `SubagentStart` | `^nonslop:(builder\|reviewer)$` | `scripts/session_start.py --subagent` | stable |
| `PreToolUse` | `Edit\|Write\|MultiEdit\|NotebookEdit\|Bash` | `scripts/launch.py tools/slopstop/slop.py hook pre` | stable |
| `PreToolUse` | `Edit\|Write\|MultiEdit\|NotebookEdit\|Bash\|Read\|Grep` | `scripts/launch.py scripts/guard.py` | stable |
| `PreToolUse` | `^SubagentHandback$` | `scripts/slop_stop.py` | stable |
| `PreToolUse` | `^SubagentHandback$` | `scripts/done_check.py` | stable |
| `PostToolUse` | `Edit\|Write\|MultiEdit\|NotebookEdit` | `scripts/launch.py tools/slopstop/slop.py hook post` | stable |
| `PostToolUse` | `^Bash$` | `scripts/log_event.py worktree-owner` | stable |
| `PostToolUse` | (any) | `scripts/session_start.py --late` | **experimental**: works around cloud sessions that start before the repository is cloned; tied to how cloud sessions behave today |
| `PostToolBatch` | (any) | `scripts/context_budget.py` | stable |
| `PermissionDenied` | (any) | `scripts/log_event.py permission-denied` | stable |
| `Stop` | (any) | `scripts/slop_stop.py` | stable |
| `Stop` | (any) | `scripts/done_check.py` | stable |
| `SubagentStop` | `^nonslop:builder$` | `scripts/slop_stop.py` | stable |
| `SubagentStop` | `^nonslop:builder$` | `scripts/done_check.py` | stable |
| `SubagentStop` | `^nonslop:(builder\|reviewer)$` | `scripts/session_start.py --subagent-stop` | stable |
| `UserPromptSubmit` | (any) | `scripts/session_start.py --late` | **experimental**: as the `PostToolUse` `--late` hook |
| `UserPromptSubmit` | (any) | `scripts/context_budget.py` | stable |

The context budget's default follows `context_window.context_window_size` in hook input when Claude Code sends it (2.1.345 and later): three quarters of the window, capped at 200000; without it, 200000 ([scripts/context_budget.py](../../plugin/scripts/context_budget.py) `budget`). At or over the budget the hook adds one `additionalContext` note per crossing and never blocks; the session carries on and auto-compaction follows. For `settings.json` the changelog says an unrecognized event name made the whole file ignored before 2.1.101.

### Skills and agents

| Kind | Name | Status |
|---|---|---|
| skill | `nonslop:coordinator` | stable |
| skill | `nonslop:wire` | stable |
| agent | `nonslop:builder` | stable |
| agent | `nonslop:reviewer` | stable |

The names are stable; their prompts are not (see [Not covered](#not-covered)).

### Claude Code versions

`plugin.json` declares `"engines": {"claude-code": ">=2.1.328"}`. The minimum is the highest release in the table whose feature is required. Claude Code enforces `engines` from 2.1.323: "plugins outside their stated Claude Code version range are not installed, updated or loaded, and install and update pick the newest version that fits" (changelog 2.1.323). The [manifest reference](https://code.claude.com/docs/en/plugins-reference) says to omit `engines` to keep a plugin working on 2.0.15 through 2.1.75, because "Those versions reject the manifest with an `Unrecognized key` error when it has the field", and says an unrecognized top-level key is otherwise "stripped and the plugin loads". It documents nothing for 2.1.76 to 2.1.322, so behaviour in that range is undocumented.

| Feature | File | Claude Code | Need | Source (changelog) |
|---|---|---|---|---|
| `engines` in `plugin.json` | `plugin/.claude-plugin/plugin.json` | 2.1.323 | enforced from here | 2.1.323: "Added `engines["claude-code"]` to `plugin.json`" |
| `network` in `plugin.json` | `plugin/.claude-plugin/plugin.json` | 2.1.328 | informational | manifest reference: "Requires Claude Code v2.1.328 or later"; no changelog line |
| `SubagentHandback` tool, `PreToolUse` on it | `hooks/hooks.json` | 2.1.271 | required | 2.1.271: "a subagent reports back to its caller through a dedicated hand-back call"; the changelog never names `SubagentHandback`, this is the first line about it |
| `onFailure: "block"` on command hooks | `hooks/hooks.json` | 2.1.295 | required | 2.1.295: "Added `onFailure: "block"` for command and HTTP hooks" |
| `autoCompactWindow` in agent frontmatter | `agents/builder.md`, `agents/reviewer.md` | 2.1.296 | required | 2.1.296: "Added `autoCompactWindow` to subagent frontmatter" |
| `PostToolBatch` event | `hooks/hooks.json`, `scripts/context_budget.py` | 2.1.328 | required | 2.1.328 is the first changelog line naming it ("`PostToolBatch` gets most, not marked as refused"); no line says when it was added, so the real release may be earlier. What an older Claude Code does with an event name it does not know in a plugin's `hooks/hooks.json` is not documented, so it counts as required |
| `PermissionDenied` event | `hooks/hooks.json` | 2.1.89 | required | 2.1.89: "Added `PermissionDenied` hook" |
| `agent_id`, `agent_type` in hook input | `scripts/*.py` | 2.1.69 | required | 2.1.69: "Added `agent_id` (for subagents) and `agent_type`" |
| `maxTurns` in plugin agent frontmatter | `agents/builder.md`, `agents/reviewer.md` | 2.1.78 | required; from 2.1.246 a subagent stopped at the limit returns its output marked partial | 2.1.78: "Added `effort`, `maxTurns`, and `disallowedTools` frontmatter support for plugin-shipped agents"; 2.1.246: "a subagent that stops at its `maxTurns` limit now returns its output marked as partial, with a hint to continue it via `SendMessage`, instead of appearing finished" |
| `isolation: worktree` in agent frontmatter | `agents/builder.md` | 2.1.49 | required | 2.1.49: "Subagents support `isolation: "worktree"`" |
| `.claude/settings.local.json` of the main checkout used in a worktree | `cli/nonslop` `merge_settings` | 2.1.211 | required: older versions looked in the starting directory, so a worktree had no allow rules | settings docs: "In a worktree, it uses the file at the main checkout's root." |
| `last_assistant_message` in `SubagentStop` input | `scripts/done_check.py` | 2.1.47 | required | 2.1.47: "Added `last_assistant_message` field to Stop and SubagentStop hook inputs" |
| `SubagentStart` event | `hooks/hooks.json` | 2.0.43 | required | 2.0.43: "Added the `SubagentStart` hook event" |
| `PreCompact` event | `hooks/hooks.json` | 1.0.48 | required | 1.0.48: "Hooks: Added a PreCompact hook" |
| `context_window.context_window_size` in hook input | `scripts/context_budget.py` | 2.1.345 | optional: without it the budget is 200000 | 2.1.345: "Added `model` and `context_window.context_window_size` to what tool, permission and Stop hooks receive" |

`SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Stop` and `SubagentStop`, and the agent `model` and `tools` and skill `name` and `description` fields, are older than the minimum. Checked against the changelog on 2026-12-11, 2.1.346 being its newest entry.

### Network hosts

`network.hosts` lists the hosts the plugin's own code reaches: `api.github.com`, through `gh api repos/...` in [scripts/done_check.py](../../plugin/scripts/done_check.py), [scripts/guard.py](../../plugin/scripts/guard.py), [scripts/dispatch.py](../../plugin/scripts/dispatch.py), [scripts/ci_wait.py](../../plugin/scripts/ci_wait.py) and [scripts/slice_cli.py](../../plugin/scripts/slice_cli.py) (`pulls?state=all`, `pulls/<n>`, `commits/<sha>/check-runs` and `commits/<sha>/status`). Checked by grepping `scripts/`, `tools/`, `cli/` and `hooks/` for `gh`, `git fetch|push|clone|ls-remote`, `curl`, `wget`, `urllib`, `http.client`, `requests`, `socket` and `http(s)://`. `git fetch origin` in `scripts/session_start.py` and `scripts/slice_cli.py` goes to the project's own remote, which the plugin does not choose, so it is not listed. Not plugin runtime, so left out: `tools/cloud/setup.sh` (clones from github.com, the author's own setup) and `tools/slopstop/install.sh` (optional linter downloads). The field "doesn't allow or block any host"; it is what `claude plugin validate` lists.

## Not covered

- Wording of human-readable output: messages, notes, warnings, `status`, `clean`, `doctor`, `rules`, `gate`, `ci` and `dispatch show` text, and the order of lines other than those above.
- `nonslop stats` text output.
- slopstop's own rule set, rule ids, findings, messages and `selftest` output. A new rule can make `nonslop check` exit 1 on code that passed before.
- The formats of the hook logs (`hits.jsonl`, `<scratch>/nonslop/*.jsonl`) and other state files.
- `eval/`.
- `tools/cloud/`, which is the author's setup for their own repositories ([tools/cloud/README.md](../../tools/cloud/README.md)).
- The rules text agents receive (`rules/core.md`, `rules/roles.md`), the agent and skill prompts, and the guard's list of denied commands.
- The `permissions` allow and deny lists in [templates/settings.json](../../plugin/templates/settings.json) and `RETIRED_ALLOW` in `cli/nonslop`, which `nonslop init` merges into a project.
- Environment variables nonslop reads but does not own: `CLAUDE_CODE_REMOTE`, `CLAUDE_CODE_ENTRYPOINT` and `CLAUDE_CODE_SESSION_ATTENDED` (slopstop's gate guard asks the owner only in an attended interactive CLI session), `CLAUDE_ENV_FILE`, `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_AUTO_COMPACT_WINDOW` and `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`, which Claude Code sets or reads itself (the last two cap the context budget in a cloud session), `CDPATH`, which the guard reads to judge `cd`, and `GH_REPO` and `GH_HOST`, which are `gh`'s own: the guard treats either one being set (in the environment, in an assignment or after `env`) as "cannot tell which repo a merge targets" and refuses the merge. `SLOP_ONLY_TOOLS` is set by slopstop's selftest only, to keep its verdict independent of the machine. `XDG_CONFIG_HOME` and `XDG_STATE_HOME` are the XDG base directories `machine` and `heavy` keep their files under. `CI`, which CI services set: while it is set, gates run heavy builds directly, not through `heavy`. `CARGO_BUILD_JOBS`, `CARGO_HOME` and `GRADLE_USER_HOME` are cargo's and Gradle's own, read by `doctor`'s build memory advice. `NONSLOP_MACHINE_PROC` is for tests only: it points `machine` and `heavy` at a fake `meminfo` and `pressure/memory`.
