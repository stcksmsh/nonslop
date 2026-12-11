# Compatibility

This page lists what nonslop keeps stable for scripts, CI and wired projects, and how version numbers say when that changes. It is read off the code on `main` at 0.2.33. Each exit code names the file and function it comes from.

## Versioning policy

The version is `version` in [.claude-plugin/plugin.json](../.claude-plugin/plugin.json), and it follows semantic versioning.

- From 1.0.0, a change that breaks anything listed under [Stable surface](#stable-surface) needs a major bump. Its [CHANGELOG.md](../CHANGELOG.md) entry has an `Upgrade:` line that says what a wired project or script must change.
- A new command, argument, key, record field or output field is a minor bump. Scripts should ignore fields and keys they do not know.
- A fix that leaves the listed surface as it is, is a patch bump.
- Before 1.0.0, minor and patch bumps may still break the surface. The `Upgrade:` line of each entry says what to change.

## Stable surface

### Commands and exit codes

`nonslop --help`, `-h` or `help` prints the usage and exits 0. No command, or an unknown one, prints the same usage and exits 2 ([bin/nonslop](../bin/nonslop) `main`).

Every command below that reads `.nonslop.toml` exits 1 with a message when the current directory is not in a git repository or the project has no `.nonslop.toml` (`bin/nonslop` `project_root`, `load_project`; [scripts/slice_cli.py](../scripts/slice_cli.py) `project`; [scripts/stats.py](../scripts/stats.py) `cmd_stats`). A usage error exits 1, except where the table says otherwise; it is printed by `sys.exit` with the usage line.

| Command | Exit codes | Read from |
|---|---|---|
| `nonslop init [--from <file.toml>]` | 0 wired; 1 usage error, unreadable or invalid `--from` file, `.claude/settings.json` that is not valid JSON, or not in a git repository | `bin/nonslop` `cmd_init`, `merge_settings` |
| `nonslop doctor` | the exit code of `slop doctor`, which is 0 ([tools/slopstop/slop.py](../tools/slopstop/slop.py) `cmd_doctor`); 1 when not wired. No other code | `bin/nonslop` `cmd_doctor` |
| `nonslop check [--all \| --staged \| --base <ref>] [--fast] [--json]` | 0 no blocking slop finding and every `[done].run` gate passed; 1 otherwise. The arguments go to `slop check` | `bin/nonslop` `cmd_check`; `slop.py` `cmd_check` |
| `nonslop gates` | 0 every gate in `[verify].run` (else `[done].run`) passed; 1 a gate failed, timed out or could not start, or no gates are configured | `bin/nonslop` `cmd_gates`; [scripts/gates.py](../scripts/gates.py) `run_gates` |
| `nonslop rules` | 0, also outside a wired project | `bin/nonslop` `cmd_rules`; [scripts/session_start.py](../scripts/session_start.py) `main` |
| `nonslop slice new <brief.md> [--force]` | 0 record written; 1 brief not ready, a record for the branch already open (without `--force`), `[slice] max_in_flight` reached (`--force` does not pass it), scope overlaps an open slice or covers more than 12 files (without `--force`), unreadable brief, usage error | `slice_cli.py` `cmd_new` |
| `nonslop slice verify <branch>` | 0 verified; 1 a check failed. Also 1, with no verdict line, when the branch is not on origin, is missing, or its worktree cannot be created, and on a usage error | `slice_cli.py` `cmd_verify` |
| `nonslop slice review <branch> <clean\|minor\|must-fix> [--sha <sha>]` | 0 verdict recorded; 1 `--sha` does not match the branch head (stale verdict), branch missing, usage error | `slice_cli.py` `cmd_review` |
| `nonslop slice close <branch> <merged\|closed>` | 0 record closed, whether or not the worktree could be removed; 1 no record for the branch, usage error | `slice_cli.py` `cmd_close` |
| `nonslop slice show <branch>` | 0 record printed; 1 no record, usage error | `slice_cli.py` `cmd_show` |
| `nonslop slice` (no or unknown subcommand) | 2, with the subcommand usage | `slice_cli.py` `cmd_slice` |
| `nonslop status [--no-remote]` | 0 | `slice_cli.py` `cmd_status` |
| `nonslop clean [--apply]` | 0; 1 `gh pr list` failed or gh is missing (nothing removed), usage error | `slice_cli.py` `cmd_clean` |
| `nonslop stats [--json] [--since <days>]` | 0; 1 `--since` without a number after it | `stats.py` `cmd_stats` |
| `nonslop slop <args>` | the exit code of `tools/slopstop/slop.py <args>`, passed through | `bin/nonslop` `cmd_slop`; `slop.py` `main` |
| `nonslop gate [--wait] [--interval <s>] [--path <dir>]` | 0 every check passed; 1 a check failed, or usage error; 2 park (on battery below 20%). `--wait` repeats on 1 only | [scripts/gate.py](../scripts/gate.py) `cmd_gate`, `evaluate` |
| `nonslop dispatch next <queue.toml> --owner <id> --pid <pid>` | 0 a job claimed; 1 nothing can be claimed now, the gate failed, invalid queue or state file, usage error; 2 park | [scripts/dispatch.py](../scripts/dispatch.py) `cmd_next`, `cmd_dispatch` |
| `nonslop dispatch done <queue.toml> <n>` | 0 marked done; 1 no job `n`, invalid queue or state file, usage error | `dispatch.py` `cmd_done` |
| `nonslop dispatch show <queue.toml>` | 0; 1 invalid queue or state file, usage error | `dispatch.py` `cmd_show` |
| `nonslop dispatch label <repo-dir> <pr> needs-device\|cloud-ok` | 0 label set and the other removed; 1 a GitHub call failed, gh is missing, not a directory, usage error | `dispatch.py` `cmd_label` |

A command name, an argument listed here, or the meaning of one of these exit codes does not change within a major version.

### Lines meant for scripts

These are printed on stdout. Other lines around them are for people and may change.

- `ok  <text>`: success of `slice new`, `slice verify`, `slice review` and `slice close` (two spaces after `ok`).
- `FAIL <text>`: one per failure of `slice verify`, then a summary `FAIL <branch> at <sha9>: <n> failure(s)`. The text of a gate failure ([scripts/gates.py](../scripts/gates.py) `run_gate`) and of a slop-check failure spans several lines, so a `FAIL` line can be followed by continuation lines without the prefix. Count failures from the verdict line, not by counting `FAIL` lines.
- `ESCALATE: <text>`: `slice review` recorded the third must-fix round or more.
- The last line of `slice verify` when it reached a verdict: one JSON object, `{"type": "verdict", "slice": <branch>, "sha": <full sha>, "ok": <bool>, "failures": <int>}` (`slice_cli.py` `cmd_verify`).
- `slice show`: the slice record as one JSON object (see [Slice records](#slice-records)).
- `nonslop check --json`: slopstop's findings as a JSON array of objects with `rule`, `file`, `line`, `msg`, `sev` (`block` or `warn`), `tool` and `hint` (`slop.py` `cmd_check`). See the gap below about the lines that follow it.
- `stats --json`: one JSON object with `gates`, `hook_logs`, `tokens_by_branch` and `slices`. `slices` maps each slice branch to `{status, dispatches, review_rounds, must_fix_rounds, verify}`, where `verify` is `true`, `false` or `null` (`stats.py` `collect`, `slice_stats`). The keys inside `gates`, `hook_logs` and `tokens_by_branch` follow slopstop's rules and the hook logs, and are not covered.
- `dispatch next`: a claim prints `job <n>: <repo> <branch> ...`; `<n>` is the number `dispatch done` takes (`dispatch.py` `describe`).

### `.nonslop.toml`

The tables and keys are listed in [docs/workflow.md, Configuration](workflow.md#configuration), with defaults in [templates/nonslop.toml](../templates/nonslop.toml) and, for `[slop]`, `DEFAULTS` in [tools/slopstop/slop.py](../tools/slopstop/slop.py). Removing or renaming one of those keys, or changing what a value means, is a breaking change. `[profile.cloud]` and `[profile.laptop]`, and the `NONSLOP_SIDE` variable that picks the side (`cloud` or `laptop`), are part of it ([scripts/nonslop_config.py](../scripts/nonslop_config.py) `side`, `apply_profile`).

### Briefs

`nonslop slice new` reads a brief with `## Task`, `## Branch`, `## Scope` (with `In:` paths and optional `Out:` text), `## Done means` (one item per line, numbered or bulleted) and optional `## Gate files` ([scripts/slices.py](../scripts/slices.py) `parse_brief`). Making a brief that passes today fail is a breaking change.

### Slice records

One JSON file per slice branch under `<scratch>/nonslop/slices/` in the main checkout (`slices.py` `record_path`; `nonslop_config.py` `state_dir`). The merge guard, `status`, `stats` and the finish hooks read these fields:

| Field | Written by |
|---|---|
| `branch`, `title`, `scope_in`, `scope_out`, `done`, `gate_files`, `brief`, `created`, `dispatches` | `slice new` |
| `status`: `open`, `blocked`, `released`, `merged` or `closed` (the first three count as in flight) | every writer |
| `updated` | every save |
| `reviews`: list of `{sha, verdict, ts}` | `slice review` |
| `verify`: `{sha, ok, failures, notes, ts}` | `slice verify` |
| `done_check`: `{sha, ok}`, with `failures` when `ok` is false | the finish check ([scripts/done_check.py](../scripts/done_check.py)) |
| `blocked`: `{sha, uncommitted, worktree}` | the finish check, when a builder stops to ask |
| `slop_released`: `{ts, session, sha, output}` or slopstop's own release entry | the slop-stop hook ([scripts/slop_stop.py](../scripts/slop_stop.py)) |

### What `nonslop init` sets up, and the hooks

`nonslop init` writes no hooks. It copies the template to `.nonslop.toml` when that file is missing, merges `env` (`CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH`) and the `permissions` lists of [templates/settings.json](../templates/settings.json) into `.claude/settings.json`, removes the retired allow rules in `RETIRED_ALLOW`, and adds `.claude/tmp/` to `.gitignore` (`bin/nonslop` `cmd_init`, `merge_settings`). Which files it touches is stable; the rules inside the permission lists are not (see [Not covered](#not-covered)).

The hooks come from the plugin itself, [hooks/hooks.json](../hooks/hooks.json), for every project with the plugin enabled. The events it uses are stable: `SessionStart`, `PreCompact`, `SubagentStart` (for `nonslop:builder` and `nonslop:reviewer`), `PreToolUse` (edits, Bash, Read, Grep and `SubagentHandback`), `PostToolUse` (edits), `PermissionDenied`, `Stop` and `SubagentStop` (for `nonslop:builder`). So are the agent names `nonslop:builder` and `nonslop:reviewer`.

## Not covered

- Wording of human-readable output: messages, notes, warnings, `status`, `clean`, `doctor`, `rules`, `gate` and `dispatch show` text, and the order of lines other than those above.
- `nonslop stats` text output.
- slopstop's own rule set, rule ids, findings, messages and `selftest` output. A new rule can make `nonslop check` exit 1 on code that passed before.
- The formats of the hook logs (`hits.jsonl`, `<scratch>/nonslop/*.jsonl`) and other state files.
- `eval/`.
- `tools/cloud/`, which is the author's setup for their own repositories ([tools/cloud/README.md](../tools/cloud/README.md)).
- The rules text agents receive (`rules/core.md`), the agent and skill prompts, and the guard's list of denied commands.
- The `permissions` allow and deny lists in [templates/settings.json](../templates/settings.json) and `RETIRED_ALLOW` in `bin/nonslop`, which `nonslop init` merges into a project.

## Known gaps before 1.0

Behaviour the code has today that a script may trip on. They are listed here, not fixed in this change.

- The commands that check their arguments (`init`, `slice new`, `slice verify`, `slice review`, `slice close`, `slice show`, `clean`, `stats --since`, `gate` and `dispatch`) exit 1 with a usage line on a bad call, the same code as a failure. Only an unknown top-level command and `nonslop slice` without a subcommand exit 2. So for `gate` and `slice verify` a script cannot tell a mistyped call from a failed check by the exit code. `dispatch` documents this; the others do not.
- Some commands ignore arguments they do not know and run as if they were absent, with no usage error: `doctor`, `gates` and `rules` ignore all arguments (`bin/nonslop` `cmd_doctor`, `cmd_gates`, `cmd_rules`); `check` ignores unknown flags and stray words (`slop.py` `cmd_check`), so `nonslop check --bogus` runs and can exit 0; `stats` ignores everything but `--json` and `--since`, so `nonslop stats --jsn` prints text and exits 0 (`stats.py` `cmd_stats`); `status` ignores everything but `--no-remote` (`slice_cli.py` `cmd_status`); `slice new` ignores any argument starting with `--` other than `--force` (`slice_cli.py` `cmd_new`). `--no-remote` is not in `nonslop --help`.
- `nonslop check --base` with no ref after it makes the slopstop step end with a Python traceback; the gates still run and the command exits 1 (`slop.py` `cmd_check`, `bin/nonslop` `cmd_check`).
- A `.nonslop.toml` that is not valid TOML ends every command that reads it with a Python traceback and exit 1 (`bin/nonslop` `load_project`, `nonslop_config.py` `load_config` do not catch `tomllib.TOMLDecodeError`).
- `nonslop check --json` prints the JSON array, then `nonslop: gates passed` or the gate failures on the same stdout when `[done].run` is set, so stdout is not one JSON document (`bin/nonslop` `cmd_check`).
- `nonslop slice review <branch> <verdict> --sha` with no value after `--sha` records the verdict against the current head without the stale check (`slice_cli.py` `cmd_review`).
- `nonslop rules` outside a wired project prints nothing and exits 0, where the other commands exit 1 with a message (`session_start.py` `main`).