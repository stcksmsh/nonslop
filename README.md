# nonslop

A Claude Code plugin that keeps agent-written code from shipping slop. Agents write most of the code; nonslop is the part around them that checks the result without spending tokens on it. Static checks run on every edit and look only at the lines the agent added: new lint suppressions, skipped or weakened tests, stubs, silent fallbacks, narrating comments, renamed copies, edits to lint, test or CI configuration. A coordinator splits your goal into small slices, a builder subagent implements each one in its own worktree, and before anything is offered for merge the pushed commit is checked again in a fresh worktree and read by a reviewer that did not write it. You decide and merge.

It is for people who already let Claude Code agents write most of their code and want the same checks and the same way of working in every project, without reading every diff for the usual agent mistakes.

## What it does

1. **Static gates, no model.** `tools/slopstop` checks the diff on every edit and when an agent tries to finish. A guard denies what the rules forbid outright: force pushes, pushes to the default branch, rewriting pushed commits, a subagent merging, edits outside the agent's worktree, reading secret files. Each project adds its own lint and test commands as gates.
2. **Workflow.** A coordinator plans and dispatches. Each slice has a written brief with numbered, checkable "Done means" items and a scope. A builder implements it and opens a draft pull request, `nonslop slice verify` re-checks the pushed commit on its own, a reviewer judges the diff, and a hook refuses the coordinator's merge until all of that holds at the pull request's current head.
3. **Wiring.** One tracked file per project, `.nonslop.toml`, names its commands, which gates run, rule tuning and merge policy. A project without the file is untouched, so the plugin can be enabled for your whole user.

How the pieces fit: [docs/workflow.md](docs/workflow.md). A full example on a toy project, with real output: [docs/quickstart.md](docs/quickstart.md).

## Requirements

- Claude Code (the install commands below were checked with 2.1.x).
- Python 3.11 or newer (`tomllib`) and git.
- `gh`, authenticated, for anything that reads pull requests or CI: the PR and CI columns of `nonslop status`, the `pr` finish check, the merge guard, `nonslop clean`.
- Optional checkers, used when present and skipped silently otherwise: `ast-grep` (`pip install ast-grep-cli`), `ruff`, `jscpd`, `gitleaks`, `shellcheck`, and each language's own linter. `nonslop doctor` lists which ones it found. Without `ast-grep` some rules do not run; for example a test with no assertion is not flagged.

## Install

Once per user. The plugin then acts in every project that has a `.nonslop.toml` and stays silent everywhere else.

```sh
claude plugin install nonslop --marketplace stcksmsh/nonslop --scope user
```

On a Claude Code without `--marketplace`, in two steps:

```sh
claude plugin marketplace add stcksmsh/nonslop
claude plugin install nonslop@nonslop --scope user
```

Or inside Claude Code:

```
/plugin marketplace add stcksmsh/nonslop
/plugin install nonslop@nonslop
```

Restart Claude Code afterwards. To work on nonslop itself without installing it, load it from a checkout: `claude --plugin-dir /path/to/nonslop`.

## Running the CLI outside Claude Code

Inside Claude Code, `nonslop` is on PATH in the Bash tool while the plugin is enabled; agents and the slash commands use it there. In your own terminal it is not. After a user install it lives in the plugin cache, under a directory named for the version. This shell function (bash or zsh) runs the newest installed copy, from `$CLAUDE_CONFIG_DIR` when that is set:

```sh
nonslop() { "$(ls -d "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/plugins/cache/nonslop/nonslop/*/ | sort -V | tail -1)bin/nonslop" "$@"; }
```

`claude plugin list` shows the installed version. Or clone this repository and use `bin/nonslop` from the checkout; `nonslop doctor` shows the installed plugin's version next to the version of the copy it runs from. The rest of this README writes plain `nonslop`.

## Quickstart

In a git repository that has an `origin`:

```sh
nonslop init                    # writes .nonslop.toml and .claude/settings.json, ignores .claude/tmp/
$EDITOR .nonslop.toml           # [commands] test = "<your test command>", [verify] run = ["test"]
git add .nonslop.toml .claude/settings.json .gitignore
git commit -m "Wire nonslop" && git push   # the wiring goes to the default branch first
nonslop doctor                  # what is wired, which checkers are present
nonslop gates                   # your gates pass on the clean tree
nonslop check                   # what an agent would be told about the current diff
```

Then start Claude Code in the repository, run `/nonslop:coordinator`, and tell it what you want built.

Two things trip people up. Commit `.nonslop.toml` and `.claude/settings.json` before you run `nonslop check`: until then they count as a changed gate and show as `gate-tampered`. And ignore build output (`__pycache__/`, `target/`, `node_modules/`) in `.gitignore`, or `nonslop status` reports the checkout `DIRTY`.

[docs/quickstart.md](docs/quickstart.md) walks through all of it on a toy project, including a sloppy commit the gates catch, the fix, verify, review and status.

## Wire a project with Claude

Instead of filling in `.nonslop.toml` by hand, run this in Claude Code inside the project:

```
/nonslop:wire
```

Claude reads your CI files, manifests and agent docs, drafts `.nonslop.toml` with the real commands, dry-runs the slop checks on your last merged pull requests, asks you about noisy rules, then runs `nonslop init --from <draft>` and opens a draft pull request with the wiring. Merge it, then restart Claude Code in that repository. `examples/kabl.nonslop.toml` is a real project's wiring.

## Only the static checks

If you want slopstop without the coordinator, builders and reviewers: wire the project as above (`nonslop init`, fill in `[commands]`, commit) and run `nonslop check` from any shell or in CI. Inside Claude Code the plugin's edit hooks then check every agent's edits, whatever workflow you use; the finish checks run only on branches that start with `[done].branch_prefix` (default `claude/`). The checks, their settings and the standalone kit are described in [tools/slopstop/README.md](tools/slopstop/README.md); nonslop reads them from the `[slop]` table of `.nonslop.toml`.

## Commands

```sh
nonslop init [--from F]  # wire the current project (.nonslop.toml, .claude/settings.json, .gitignore)
nonslop doctor           # what is wired, which checkers are active, installed plugin version
nonslop check            # slop checks on the diff, then the [done].run gates: what an agent would be told now
nonslop check --all      # whole repository, legacy code included (a one-off audit, not a gate)
nonslop gates            # run the project's gates ([verify].run, else [done].run), as CI and `slice verify` do
nonslop rules            # the rules and project wiring agents receive
nonslop slop selftest    # slopstop's own test on seeded slop

nonslop slice new <brief.md>                          # lint a brief, refuse overlapping scope, write the slice record
nonslop slice verify <branch>                         # check the pushed head in a fresh worktree
nonslop slice review <branch> <verdict> --sha <sha>   # record a reviewer verdict: clean, minor or must-fix
nonslop slice close <branch> <merged|closed>          # close the record; remove its worktree if nothing is unsaved
nonslop slice show <branch>                           # the slice record as JSON
nonslop status           # every slice branch and worktree: PR, CI, record, stale or unsaved work
nonslop clean [--apply]  # list (remove, with --apply) worktrees of merged or closed PRs
nonslop stats            # gate hits per rule, hook time, tokens per branch, review rounds

nonslop gate [--wait]    # may this machine start a heavy job: memory, load, power, disk
nonslop dispatch ...     # a job queue that runs one heavy job at a time
```

What each one checks, and the slice lifecycle they belong to: [docs/workflow.md](docs/workflow.md).

## Update

```sh
claude plugin marketplace update nonslop
claude plugin update nonslop@nonslop
```

Restart Claude Code afterwards. Updates reach every wired project at once. Changes that need a project's own files to change are listed in [CHANGELOG.md](CHANGELOG.md) under "Upgrade".

## Status and limits

Early. Every hook is tested with the payloads Claude Code sends, and the slice commands are tested end to end against a throwaway repository with a local `origin` (`tests/`, the slopstop selftest). What has not been checked in a live session is listed under [Not verified yet](docs/workflow.md#not-verified-yet).

The static checks are heuristics. Blocking rules are kept to high-precision ones and the rest are advisory, but they will miss some slop and sometimes flag good code; tune them per project in `[slop]`. `eval/` holds how they were measured: hand-written slop seeds wired into a real Rust project for recall, and every finding over nine real agent-written pull requests triaged for precision. On the held-out seed set, measured when the kit was adopted, the table in `eval/slopstop/REPORT-IMPROVED.md` reads `| B (36, held-out, first measure) own | 14 (39%) | **28 (78%)** | 6 (17%) |` (original slopstop, improved slopstop, aislop). The rules have changed since; rerun both measurements before trusting a rule change.

`tools/cloud/setup.sh` is the author's setup script for their own projects in Claude Code cloud sessions, kept as an example.

## Layout

```
bin/nonslop        CLI
scripts/           hook entry points, the guard, the gate runner, slice records, stats (stdlib Python)
tools/slopstop/    static slop checks and the shell-command reader, self-contained (see NONSLOP-CHANGES.md)
tests/             hook payload tests and the slice commands end to end
rules/core.md      the shared rules every agent receives
agents/            builder, reviewer
skills/            coordinator, wire
hooks/hooks.json   Claude Code hook wiring
templates/         what `nonslop init` puts in a project
examples/          a real project's .nonslop.toml
tools/cloud/       the author's cloud setup script, and what was measured there
eval/              how slopstop and a competitor were measured: reports, seeds, triage
docs/              quickstart, workflow, and this project's own state file
.claude-plugin/    plugin manifest and marketplace entry
```

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Licensed under either of [MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE), at your option.
