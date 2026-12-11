# Compatibility

This page lists what nonslop keeps stable for scripts, CI and wired projects, and how version numbers say when that changes. It is read off the code on `main` at 0.2.35. Each exit code names the file and function it comes from.

## Versioning policy

The version is `version` in [.claude-plugin/plugin.json](../.claude-plugin/plugin.json), and it follows semantic versioning.

- From 1.0.0, a change that breaks anything listed under [Stable surface](#stable-surface) needs a major bump. Its [CHANGELOG.md](../CHANGELOG.md) entry has an `Upgrade:` line that says what a wired project or script must change.
- A new command, argument, key, record field or output field is a minor bump. Scripts should ignore fields and keys they do not know.
- A fix that leaves the listed surface as it is, is a patch bump.
- Before 1.0.0, minor and patch bumps may still break the surface. The `Upgrade:` line of each entry says what to change.

## Stable surface

### Commands and exit codes

`nonslop --help`, `-h` or `help` prints the usage and exits 0. No command, or an unknown one, prints the same usage and exits 2 ([cli/nonslop](../cli/nonslop) `main`).

Every command below that reads `.nonslop.toml`, except `rules`, exits 1 with a message when the current directory is not in a git repository or the project has no `.nonslop.toml` (`cli/nonslop` `project_root`, `load_project`; [scripts/slice_cli.py](../scripts/slice_cli.py) `project`; [scripts/stats.py](../scripts/stats.py) `cmd_stats`). `rules` exits 0 silently there (see [Known gaps](#known-gaps-before-10)). When `.nonslop.toml` is not valid TOML, every command that reads it, `rules` included, prints one line `nonslop: .nonslop.toml: <error>` on stderr and exits 1 ([scripts/nonslop_config.py](../scripts/nonslop_config.py) `parse_config`, `ConfigError`).

A usage error, which includes an argument the table does not list, prints the command's usage line on stderr and exits 2, except `nonslop gate`, where 2 means park and a usage error exits 64 (`nonslop_config.py` `usage_error`). It runs nothing.

| Command | Exit codes | Read from |
|---|---|---|
| `nonslop init [--from <file.toml>]` | 0 wired; 1 unreadable or invalid `--from` file, `.claude/settings.json` that is not valid JSON, or not in a git repository; 2 usage error | `cli/nonslop` `cmd_init`, `merge_settings` |
| `nonslop doctor` | the exit code of `slop doctor`, which is 0 ([tools/slopstop/slop.py](../tools/slopstop/slop.py) `cmd_doctor`); 1 when not wired; 2 any argument | `cli/nonslop` `cmd_doctor` |
| `nonslop check [--all \| --staged \| --base <ref>] [--fast] [--json]` | 0 no blocking slop finding and every `[done].run` gate passed; 1 otherwise; 2 usage error, also `--base` without a ref. The arguments go to `slop check` | `cli/nonslop` `cmd_check`; `slop.py` `cmd_check` |
| `nonslop gates` | 0 every gate in `[verify].run` (else `[done].run`) passed; 1 a gate failed, timed out or could not start, or no gates are configured; 2 any argument | `cli/nonslop` `cmd_gates`; [scripts/gates.py](../scripts/gates.py) `run_gates` |
| `nonslop rules` | 0, also outside a wired project; 1 invalid `.nonslop.toml`; 2 any argument | `cli/nonslop` `cmd_rules`; [scripts/session_start.py](../scripts/session_start.py) `main` |
| `nonslop slice new <brief.md> [--force]` | 0 record written; 1 brief not ready, a record for the branch already open (without `--force`), `[slice] max_in_flight` reached (`--force` does not pass it), scope overlaps an open slice or covers more than 12 files (without `--force`), unreadable brief; 2 usage error, also an option other than `--force` | `slice_cli.py` `cmd_new` |
| `nonslop slice verify <branch>` | 0 verified; 1 a check failed. Also 1, with no verdict line, when the branch is not on origin, is missing, or its worktree cannot be created; 2 usage error | `slice_cli.py` `cmd_verify` |
| `nonslop slice review <branch> <clean\|minor\|must-fix> [--sha <sha>]` | 0 verdict recorded; 1 `--sha` does not match the branch head (stale verdict), branch missing; 2 usage error, also `--sha` without a value | `slice_cli.py` `cmd_review` |
| `nonslop slice close <branch> <merged\|closed>` | 0 record closed, whether or not the worktree could be removed; 1 no record for the branch; 2 usage error | `slice_cli.py` `cmd_close` |
| `nonslop slice show <branch>` | 0 record printed; 1 no record; 2 usage error | `slice_cli.py` `cmd_show` |
| `nonslop slice` (no or unknown subcommand) | 2, with the subcommand usage | `slice_cli.py` `cmd_slice` |
| `nonslop status [--no-remote]` | 0; 2 any other argument. `--no-remote` skips fetching and GitHub | `slice_cli.py` `cmd_status` |
| `nonslop clean [--apply]` | 0; 1 `gh pr list` failed or gh is missing (nothing removed); 2 usage error | `slice_cli.py` `cmd_clean` |
| `nonslop stats [--json] [--since <days>]` | 0; 2 usage error, also `--since` without a number after it | `stats.py` `cmd_stats` |
| `nonslop slop <args>` | the exit code of `tools/slopstop/slop.py <args>`, passed through | `cli/nonslop` `cmd_slop`; `slop.py` `main` |
| `nonslop gate [--wait] [--interval <s>] [--path <dir>]` | 0 every check passed; 1 a check failed; 2 park (on battery below 20%); 64 usage error. `--wait` repeats on 1 only | [scripts/gate.py](../scripts/gate.py) `cmd_gate`, `evaluate` |
| `nonslop dispatch next <queue.toml> --owner <id> --pid <pid>` | 0 a job claimed; 1 nothing can be claimed now, the gate failed, invalid queue or state file; 2 park or usage error | [scripts/dispatch.py](../scripts/dispatch.py) `cmd_next`, `cmd_dispatch` |
| `nonslop dispatch done <queue.toml> <n>` | 0 marked done; 1 no job `n`, invalid queue or state file; 2 usage error | `dispatch.py` `cmd_done` |
| `nonslop dispatch show <queue.toml>` | 0; 1 invalid queue or state file; 2 usage error | `dispatch.py` `cmd_show` |
| `nonslop dispatch label <repo-dir> <pr> needs-device\|cloud-ok` | 0 label set and the other removed; 1 a GitHub call failed, gh is missing, not a directory; 2 usage error | `dispatch.py` `cmd_label` |

A command name, an argument listed here, or the meaning of one of these exit codes does not change within a major version.

### Lines meant for scripts

These are printed on stdout. Other lines around them are for people and may change.

- `ok  <text>`: success of `slice new`, `slice verify`, `slice review` and `slice close` (two spaces after `ok`).
- `FAIL <text>`: one per failure of `slice verify`, then a summary `FAIL <branch> at <sha9>: <n> failure(s)`. The text of a gate failure ([scripts/gates.py](../scripts/gates.py) `run_gate`) and of a slop-check failure spans several lines, so a `FAIL` line can be followed by continuation lines without the prefix. Count failures from the verdict line, not by counting `FAIL` lines.
- `ESCALATE: <text>`: `slice review` recorded the third must-fix round or more.
- The last line of `slice verify` when it reached a verdict: one JSON object, `{"type": "verdict", "slice": <branch>, "sha": <full sha>, "ok": <bool>, "failures": <int>}` (`slice_cli.py` `cmd_verify`).
- `slice show`: the slice record as one JSON object (see [Slice records](#slice-records)).
- `nonslop check --json`: slopstop's findings as a JSON array of objects with `rule`, `file`, `line`, `msg`, `sev` (`block` or `warn`), `tool` and `hint` (`slop.py` `cmd_check`). With `--json`, stdout holds only that array; the gate lines go to stderr (`cli/nonslop` `cmd_check`).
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

`nonslop init` writes no hooks. It copies the template to `.nonslop.toml` when that file is missing, merges `env` (`CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH`), writes no auto-compact window (a project `autoCompactWindow` or `CLAUDE_CODE_AUTO_COMPACT_WINDOW` would override the user's `/autocompact`), removes `env.CLAUDE_CODE_AUTO_COMPACT_WINDOW` left by older runs only when it is exactly `"200000"` (any other value stays, with a printed note), `extraKnownMarketplaces.nonslop`, `enabledPlugins["nonslop@nonslop"]` (keeping any value already set) and the `permissions` lists of [templates/settings.json](../templates/settings.json) into `.claude/settings.json`, removes the retired allow rules in `RETIRED_ALLOW`, and adds `.claude/tmp/` to `.gitignore` (`cli/nonslop` `cmd_init`, `merge_settings`). Which files it touches is stable; the rules inside the permission lists are not (see [Not covered](#not-covered)).

The hooks come from the plugin itself, [hooks/hooks.json](../hooks/hooks.json), for every project with the plugin enabled. The events it uses are stable: `SessionStart`, `PreCompact`, `SubagentStart` (for `nonslop:builder` and `nonslop:reviewer`), `PreToolUse` (edits, Bash, Read, Grep and `SubagentHandback`), `PostToolUse` (edits), `PostToolBatch` and `UserPromptSubmit` (context budget), `PermissionDenied`, `Stop` and `SubagentStop` (for `nonslop:builder`). So are the agent names `nonslop:builder` and `nonslop:reviewer`. The context budget's default follows `context_window.context_window_size` in hook input when Claude Code sends it (2.1.345 and later): three quarters of the window, capped at 200000; without it, 200000 ([scripts/context_budget.py](../scripts/context_budget.py) `budget`). For `settings.json` the changelog says an unrecognized event name made the whole file ignored before 2.1.101.

### Claude Code versions

`plugin.json` declares `"engines": {"claude-code": ">=2.1.328"}`. The minimum is the highest release in the table whose feature is required. Claude Code enforces `engines` from 2.1.323: "plugins outside their stated Claude Code version range are not installed, updated or loaded, and install and update pick the newest version that fits" (changelog 2.1.323). The [manifest reference](https://code.claude.com/docs/en/plugins-reference) says to omit `engines` to keep a plugin working on 2.0.15 through 2.1.75, because "Those versions reject the manifest with an `Unrecognized key` error when it has the field", and says an unrecognized top-level key is otherwise "stripped and the plugin loads". It documents nothing for 2.1.76 to 2.1.322, so behaviour in that range is undocumented.

| Feature | File | Claude Code | Need | Source (changelog) |
|---|---|---|---|---|
| `engines` in `plugin.json` | `.claude-plugin/plugin.json` | 2.1.323 | enforced from here | 2.1.323: "Added `engines["claude-code"]` to `plugin.json`" |
| `network` in `plugin.json` | `.claude-plugin/plugin.json` | 2.1.328 | informational | manifest reference: "Requires Claude Code v2.1.328 or later"; no changelog line |
| `SubagentHandback` tool, `PreToolUse` on it | `hooks/hooks.json` | 2.1.271 | required | 2.1.271: "a subagent reports back to its caller through a dedicated hand-back call"; the changelog never names `SubagentHandback`, this is the first line about it |
| `onFailure: "block"` on command hooks | `hooks/hooks.json` | 2.1.295 | required | 2.1.295: "Added `onFailure: "block"` for command and HTTP hooks" |
| `autoCompactWindow` in agent frontmatter | `agents/builder.md`, `agents/reviewer.md` | 2.1.296 | required | 2.1.296: "Added `autoCompactWindow` to subagent frontmatter" |
| `PostToolBatch` event | `hooks/hooks.json`, `scripts/context_budget.py` | 2.1.328 | required | 2.1.328 is the first changelog line naming it ("`PostToolBatch` gets most, not marked as refused"); no line says when it was added, so the real release may be earlier. What an older Claude Code does with an event name it does not know in a plugin's `hooks/hooks.json` is not documented, so it counts as required |
| `PermissionDenied` event | `hooks/hooks.json` | 2.1.89 | required | 2.1.89: "Added `PermissionDenied` hook" |
| `agent_id`, `agent_type` in hook input | `scripts/*.py` | 2.1.69 | required | 2.1.69: "Added `agent_id` (for subagents) and `agent_type`" |
| `effort` in plugin agent frontmatter | `agents/builder.md`, `agents/reviewer.md` | 2.1.78 | required | 2.1.78: "Added `effort`, `maxTurns`, and `disallowedTools` frontmatter support for plugin-shipped agents" |
| `maxTurns` in plugin agent frontmatter | `agents/builder.md`, `agents/reviewer.md` | 2.1.78 | required; from 2.1.246 a subagent stopped at the limit returns its output marked partial | 2.1.78: same line; 2.1.246: "a subagent that stops at its `maxTurns` limit now returns its output marked as partial, with a hint to continue it via `SendMessage`, instead of appearing finished" |
| `isolation: worktree` in agent frontmatter | `agents/builder.md` | 2.1.49 | required | 2.1.49: "Subagents support `isolation: "worktree"`" |
| `last_assistant_message` in `SubagentStop` input | `scripts/done_check.py` | 2.1.47 | required | 2.1.47: "Added `last_assistant_message` field to Stop and SubagentStop hook inputs" |
| `SubagentStart` event | `hooks/hooks.json` | 2.0.43 | required | 2.0.43: "Added the `SubagentStart` hook event" |
| `PreCompact` event | `hooks/hooks.json` | 1.0.48 | required | 1.0.48: "Hooks: Added a PreCompact hook" |
| `context_window.context_window_size` in hook input | `scripts/context_budget.py` | 2.1.345 | optional: without it the budget is 200000 | 2.1.345: "Added `model` and `context_window.context_window_size` to what tool, permission and Stop hooks receive" |

`SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Stop` and `SubagentStop`, and the agent `model` and `tools` and skill `name` and `description` fields, are older than the minimum. Checked against the changelog on 2026-12-11, 2.1.346 being its newest entry.

### Network hosts

`network.hosts` lists the hosts the plugin's own code reaches: `api.github.com`, through `gh api repos/...` in [scripts/done_check.py](../scripts/done_check.py), [scripts/guard.py](../scripts/guard.py) and [scripts/dispatch.py](../scripts/dispatch.py), and `gh pr list` (GraphQL, same host) in [scripts/slice_cli.py](../scripts/slice_cli.py). Checked by grepping `scripts/`, `tools/`, `cli/` and `hooks/` for `gh`, `git fetch|push|clone|ls-remote`, `curl`, `wget`, `urllib`, `http.client`, `requests`, `socket` and `http(s)://`. `git fetch origin` in `scripts/session_start.py` and `scripts/slice_cli.py` goes to the project's own remote, which the plugin does not choose, so it is not listed. Not plugin runtime, so left out: `tools/cloud/setup.sh` (clones from github.com, the author's own setup) and `tools/slopstop/install.sh` (optional linter downloads). The field "doesn't allow or block any host"; it is what `claude plugin validate` lists.

## Not covered

- Wording of human-readable output: messages, notes, warnings, `status`, `clean`, `doctor`, `rules`, `gate` and `dispatch show` text, and the order of lines other than those above.
- `nonslop stats` text output.
- slopstop's own rule set, rule ids, findings, messages and `selftest` output. A new rule can make `nonslop check` exit 1 on code that passed before.
- The formats of the hook logs (`hits.jsonl`, `<scratch>/nonslop/*.jsonl`) and other state files.
- `eval/`.
- `tools/cloud/`, which is the author's setup for their own repositories ([tools/cloud/README.md](../tools/cloud/README.md)).
- The rules text agents receive (`rules/core.md`), the agent and skill prompts, and the guard's list of denied commands.
- The `permissions` allow and deny lists in [templates/settings.json](../templates/settings.json) and `RETIRED_ALLOW` in `cli/nonslop`, which `nonslop init` merges into a project.

## Known gaps before 1.0

Behaviour the code has today that a script may trip on, to be settled before 1.0.0.

- `nonslop rules` outside a wired project prints nothing and exits 0, where the other commands exit 1 with a message (`session_start.py` `main`).
