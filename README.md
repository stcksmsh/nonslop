# nonslop

> **Covers:** what the plugin is, how to install it (`claude plugin install`, `/nonslop:wire`), what it checks and how the repository is laid out. **Read when:** you meet the project for the first time or need the install command.

A Claude Code plugin that keeps agent-written code from shipping slop. Agents write most of the code; nonslop is the part around them that checks the result. Static checks, which spend no tokens, run on every edit and look only at the lines the agent added: new lint suppressions, skipped or weakened tests, stubs, silent fallbacks, narrating comments, renamed copies, edits to lint, test or CI configuration. A coordinator splits your goal into small slices, a builder subagent implements each one in its own worktree, and before anything is merged the pushed commit is checked again in a fresh worktree and read by a reviewer that did not write it. The coordinator merges once those checks pass and CI is green; you get tags, releases and decisions only you can make.

It is for people who already let Claude Code agents write most of their code and want the same checks and the same way of working in every project, without reading every diff for the usual agent mistakes.

## What it does

1. **Static gates, no model.** `tools/slopstop` checks the diff on every edit and when an agent tries to finish. A guard denies what the rules forbid outright: force pushes, pushes to the default branch, rewriting pushed commits, a subagent merging, an edit from a worktree into the main checkout, edits to nonslop's own state or to the installed plugin, reading secret files. Each project adds its own lint and test commands as gates.
2. **Workflow.** A coordinator plans and dispatches. Each slice has a written brief with a list of checkable "Done means" items and a scope. A builder implements it and opens a pull request (ready, not draft), `nonslop slice verify` re-checks the pushed commit on its own, a reviewer judges the diff, and a hook refuses the coordinator's merge until all of that holds at the pull request's current head.
3. **Wiring.** One tracked file per project, `.nonslop.toml`, names its commands, which gates run, rule tuning and merge policy. A project without the file is untouched, so the plugin can be enabled for your whole user. The one exception is slopstop's edit hooks, which also act in a project that has a standalone `.slop.toml`, or anywhere when `SLOP_ALL=1` is set.

How the pieces fit: [docs/reference/workflow.md](docs/reference/workflow.md). A full example on a toy project, with real output: [docs/how-to/quickstart.md](docs/how-to/quickstart.md).

## Enforced and asked

Hooks check these, without relying on the model to follow a rule: the guard's denials above, the slop checks on edits and at finish, a slice's finish checks (scope, clean tree, pushed, pull request, gates) and the merge guard (verify, review, CI, as `[merge]` sets them). A finish check that keeps failing lets the agent go after a few tries and records the slice as `released`, not done. The guard protects against slips and is no sandbox ([SECURITY.md](SECURITY.md)).

These are only asked of the model, in rules and prompts: that the coordinator implements nothing beyond a few small edits, that a report states only results the agent saw, that a slice makes no unasked changes inside its scope, that product and taste decisions come to you, and that merges wait for your word under `[merge] coordinator = "ask"`. The rules reach main sessions, builders and reviewers; other subagent types get none, though the guard still applies to them.

Agents commit and push by themselves. A builder pushes its branch and opens the pull request without asking, and under the default `[merge] coordinator = "auto"` the coordinator merges.

## What the gates stop, and what they do not

The gates are a check on an agent that takes shortcuts, not a sandbox. The line they draw: they aim at a single obvious step that changes a gate file, skips a test or adds a suppression, and the known gaps are listed below; a chain that first builds a helper (module, alias, symlink, filter program) and then triggers it is out of scope.

- Checked: the hooks look for edits to a lint config made with the edit tools or with the usual shell forms (redirect, `cp`, `mv`, `rm`, `sed -i` on the file), and for skip markers such as `@pytest.mark.skip`, `it.skip`, `t.Skip(` and similar markers the hook knows, added to a test with the Write or Edit tool. The checks are not exhaustive.
- Not stopped, for example: writing a helper module that is then imported and changes the gate file; a script that edits the file through another program or a library call (`subprocess.run(['sed', '-i', ..., 'ruff.toml'])`, `fileinput`), or `sed -i -e'w ruff.toml' a.py`; a Bash command or script that adds a skip or suppression to a file without naming a gate file, or that disables a test some other way: the skip or suppression such a command adds is not looked for before it runs (the Write and Edit tools are checked for the removed or weakened test patterns the hook knows, Bash scripts are not checked that way yet). The diff check (`nonslop slop check`, run at Stop and by `slice verify`) looks for the suppression afterwards and reports the markers it knows, such as `noqa` or `@pytest.mark.skip`, as `suppression-added`, but it does not read git-ignored or excluded files (`vendor/`, `build/` and the like), and a suppression with a reason in a comment of a few words is only advisory. The Stop check does not run in a coordinator session. On a slice branch it lets the agent go after repeated blocks on the same findings. A plain main session on no slice is blocked once per set of findings and let go at the next stop with only a message, and there the check does not run with `[done] plain = false` or when the last message starts with `BLOCKED`; code that reaches a key or secret file through a variable (a name put together from parts, or taken from a directory listing), as the guard looks for names written out in the command; a key file named like a property (`e.key`) in inline code whose nested same-quote f-strings or escaped quotes fool the guard's simple quote pairing; an agent that deliberately attacks the gates.

## What it changes about Claude

Besides checking code, the plugin's rules change how Claude writes in a wired project. Replies are terse: no filler, pleasantries or narration (commits, pull requests, comments and docs stay normal English). Claude attribution lines are forbidden: no `Co-Authored-By` trailer naming Claude, no session link and no "Generated with Claude Code" line in commits, pull requests, tags, release notes or comments. `[rules] no_attribution = false` in `.nonslop.toml` turns off only the enforcement of the attribution ban (the guard's refusal and the checks in `nonslop slice verify` and the merge guard): the rules Claude is given still forbid attribution. Read the full rules before installing in [core.md](plugin/rules/core.md) and [roles.md](plugin/rules/roles.md); in a wired project `nonslop rules` prints them.

## Requirements

- Claude Code 2.1.328 or newer (the plugin's `engines` setting).
- Python 3.11 or newer (`tomllib`) and git.
- Developed and tested on Linux; `heavy`, `machine` and `gate` limit nothing elsewhere, and macOS and Windows are untested.
- `gh`, authenticated, for anything that reads pull requests or CI: the PR and CI columns of `nonslop status`, the `pr` finish check, the merge guard, `nonslop clean`.
- A GitHub repository, for the coordinator workflow. With another `origin` (GitLab, Bitbucket, Codeberg, a local path) use the rules, the guard, the slop checks and your gates: the finish checks skip the pull request check, and `nonslop doctor` says so. All remotes count: the check is skipped only when every remote and push URL, as configured, shows it is not on GitHub. A URL it does not recognise is checked as GitHub (Enterprise); on such a self-hosted forge set `[done] require = ["clean_tree", "pushed"]`.
- Optional checkers, used when present: `ast-grep` (`pip install ast-grep-cli`), `ruff`, `jscpd`, `gitleaks`, `shellcheck`, and each language's own linter. `nonslop doctor` lists which ones it found. A missing one is skipped silently, except that `nonslop check` names a missing `ast-grep` when a changed file needs its rules. Without `ast-grep` some rules do not run, among them the blocking empty-handler rules for TypeScript, Go and Rust.

## Install

Two steps: the first once per user, the second once per project.

1. In your shell:

   ```sh
   claude plugin install nonslop --marketplace stcksmsh/nonslop --scope user
   ```

   Then start Claude Code, or run `/reload-plugins` in a session that is already open.

2. In Claude Code, inside the project's git repository:

   ```
   /nonslop:wire
   ```

   Claude drafts `.nonslop.toml` from the project's real commands and opens a pull request with the wiring ([Wire a project with Claude](#wire-a-project-with-claude) has the details). Merge it, then restart Claude Code in that repository.

The plugin then acts in every project that has a `.nonslop.toml` and stays silent everywhere else, apart from the `.slop.toml` and `SLOP_ALL=1` exception above. [tests/install/clean_install.sh](tests/install/clean_install.sh) runs step 1 and the model-free part of step 2 in a fresh container.

Other ways to do step 1:

- Inside a session: `/plugin marketplace add stcksmsh/nonslop`, then `/plugin install nonslop@nonslop`.
- Your claude.ai account: on [claude.ai/customize/plugins](https://claude.ai/customize/plugins) choose **Add > Add marketplace**, enter `stcksmsh/nonslop`, then add nonslop from the list. Claude Code signed in to that account syncs it as `nonslop@synced` when it starts, and cloud sessions get it too ([Plugins](https://claude.com/docs/plugins/overview#find-and-add-a-plugin), [synced plugins](https://code.claude.com/docs/en/plugins/loading#plugins-synced-from-claude-ai)). Not tested end to end yet. With such a copy enabled in your user or project settings, `nonslop init` does not add `nonslop@nonslop` to `enabledPlugins` (it prints a `skip` line), because two copies of the plugin may run every hook twice.
- Optional: to compact coordinator sessions earlier, run `/autocompact 250k` once in the main session, or set `autoCompactWindow` or `CLAUDE_CODE_AUTO_COMPACT_WINDOW` in your user settings. nonslop writes neither, so project settings never override your choice.
- Working on nonslop itself: load a checkout for one session with `claude --plugin-dir /path/to/nonslop`.

## Running the CLI outside Claude Code

Inside Claude Code, `nonslop` is on PATH in the Bash tool while the plugin is enabled; agents and the slash commands use it there. In your own terminal it is not. After a user install it lives in the plugin cache, under a directory named for the version. This shell function (bash or zsh) runs the newest installed copy, from `$CLAUDE_CONFIG_DIR` when that is set:

```sh
nonslop() { "$(ls -d "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/plugins/cache/nonslop/nonslop/*/ | sort -V | tail -1)cli/nonslop" "$@"; }
```

`claude plugin list` shows the installed version. Or clone this repository and use `plugin/cli/nonslop` from the checkout; `nonslop doctor` shows the installed plugin's version next to the version of the copy it runs from. The rest of this README writes plain `nonslop`.

## Quickstart

In a git repository that has an `origin`:

```sh
nonslop init                    # writes .nonslop.toml and .claude/settings*.json, updates .gitignore
$EDITOR .nonslop.toml           # [commands] test = "<your test command>", [verify] run = ["test"]
git switch -c wire-nonslop
git add .nonslop.toml .claude/settings.json .gitignore
git commit -m "Wire nonslop" && git push -u origin wire-nonslop   # then open a pull request with the wiring
nonslop doctor                  # what is wired, which checkers are present
nonslop gates                   # your gates pass on the clean tree
nonslop check                   # what an agent would be told about the current diff (see below)
```

Then start Claude Code in the repository, run `/nonslop:coordinator`, and tell it what you want built.

The `.nonslop.toml` that `init` writes is short. Every key is explained in [plugin/templates/nonslop.reference.toml](plugin/templates/nonslop.reference.toml).

`init` puts the deny rules and the plugin entry in `.claude/settings.json`, which you commit, and the allow rules in `.claude/settings.local.json`, which stays yours: each teammate runs `nonslop init` for their own. A `.nonslop.toml` in a repository you clone can run commands and switch checks off. A line at session start names some of that: the `[done].run` commands run at Stop, the `[commands] clean` command run at finish with `[done] auto_clean = true`, and the plain-session, slop, guard and merge-guard switches it turns off. It leaves out other things, among them `[verify] run` and `setup`, `[done] require` and `[merge] require`, so read the file before you run agents in that repository.

Two things trip people up. The wiring must be merged into the default branch before `nonslop check` (`slop check`) stops reporting `gate-tampered` on it: the check compares with the default branch, so committing and pushing the wiring branch is not enough. And ignore build output (`__pycache__/`, `target/`, `node_modules/`) in `.gitignore`, or `nonslop status` reports the checkout `DIRTY`.

[docs/how-to/quickstart.md](docs/how-to/quickstart.md) walks through all of it on a toy project, including a sloppy commit the gates catch, the fix, verify, review and status.

## Wire a project with Claude

Instead of filling in `.nonslop.toml` by hand, run this in Claude Code inside the project:

```
/nonslop:wire
```

Claude reads your CI files, manifests and agent docs, drafts `.nonslop.toml` with the real commands, dry-runs the slop checks on your last merged pull requests, asks you about noisy rules, then runs `nonslop init --from <draft>` and opens a pull request with the wiring. Merge it, then restart Claude Code in that repository. A minimal result looks like this (`examples/kabl.nonslop.toml` is a longer one):

```toml
[commands]
test = "pytest -q"

[verify]
run = ["test"]
```

## Only the static checks

If you want slopstop without the coordinator, builders and reviewers: wire the project as above (`nonslop init`, fill in `[commands]`, commit) and run `nonslop check` from any shell or in CI. Inside Claude Code the plugin's edit hooks then check every agent's edits, whatever workflow you use; the slice finish checks run on branches that start with `[done].branch_prefix` (default `claude/`). A main session on no slice, also on `main`, another branch or a detached HEAD, gets smaller ones: the slop check over what it changed and the `[done].run` gates ([plain sessions](docs/reference/workflow.md#plain-sessions); `[done] plain = false` turns both off). The checks, their settings and the standalone kit are described in [tools/slopstop/README.md](plugin/tools/slopstop/README.md); nonslop reads them from the `[slop]` table of `.nonslop.toml`.

## Commands

```sh
nonslop init [--from F]  # wire the current project (.nonslop.toml, .claude/settings*.json, .gitignore)
nonslop doctor           # what is wired, which checkers are active, installed plugin version
nonslop check            # slop checks on the diff, then the [done].run gates: what an agent would be told now
nonslop check --all      # whole repository, legacy code included (a one-off audit, not a gate)
nonslop gates            # run the project's gates ([verify].run, else [done].run), as CI and `slice verify` do
nonslop rules            # the full rules and project wiring, as builders and reviewers receive them
nonslop slop selftest    # slopstop's own test on seeded slop

nonslop slice new <brief.md>                          # lint a brief, refuse overlapping scope, write the slice record
nonslop slice verify <branch>                         # check the pushed head in a fresh worktree
nonslop slice review <branch> <verdict> --sha <sha>   # record a reviewer verdict: clean, minor or must-fix
nonslop slice close <branch> <merged|closed>          # close the record; remove its worktree if nothing is unsaved
nonslop slice show <branch>                           # the slice record as JSON
nonslop docs <words>     # find the docs on a topic: index rows first, then full text
nonslop docs uncovered   # tracked files no Code glob in the docs index matches (advisory)
nonslop ci <pr>          # wait until every check on the pull request's head finished
nonslop status           # every slice branch and worktree: PR, CI, record, stale or unsaved work
nonslop clean [--apply]  # list (remove, with --apply) worktrees of merged or closed PRs and finished agents' scratch
nonslop scratch rm <path>...  # delete under the scratch directory; refuses outside it or through a symlink
nonslop stats            # gate hits per rule, hook time, tokens per branch, review rounds

nonslop gate [--wait]    # may this machine start a heavy job: memory, load, power, disk
nonslop dispatch ...     # a job queue that runs one heavy job at a time
nonslop heavy -- <cmd>   # run a heavy build once the machine has the memory for it
nonslop machine          # that memory budget: active profile, running jobs; `machine use <profile>` switches
```

What each one checks, and the slice lifecycle they belong to: [docs/reference/workflow.md](docs/reference/workflow.md).

## Update

```sh
claude plugin marketplace update nonslop
claude plugin update nonslop@nonslop
```

Restart Claude Code afterwards. Updates reach every wired project at once. Changes that need a project's own files to change are listed in [CHANGELOG.md](CHANGELOG.md) under "Upgrade". What stays stable across versions, and when the version number says it changed: [docs/reference/compatibility.md](docs/reference/compatibility.md).

## Status and limits

Early. Every hook is tested with the payloads Claude Code sends, and the slice commands are tested end to end against a throwaway repository with a local `origin` (`tests/`, the slopstop selftest). What has not been checked in a live session is listed under [Not verified yet](docs/reference/workflow.md#not-verified-yet).

The static checks are heuristics. The aim is to block only on high-precision rules and keep the rest advisory, but they miss some slop and flag code that is fine, as the numbers below show; tune them per project in `[slop]`. `eval/` holds how they were measured when the kit was adopted: hand-written slop seeds wired into a real Rust project for recall, and every finding over nine real agent-written pull requests triaged for precision.

- Recall, held-out seed set: the table in `eval/slopstop/REPORT-IMPROVED.md` reads `| B (36, held-out, first measure) own | 14 (39%) | **28 (78%)** | 6 (17%) |` (original slopstop, improved slopstop, aislop).
- Precision, nine pull requests, new lines only: `eval/slopstop/REPORT.md` reads `Only **35 findings**, so all were triaged: **1 TP, 3 FP, 31 MEH.**` and `By severity, the 22 *blocking* findings were 1 TP, 2 FP, 19 MEH.` For the improved kit, `eval/slopstop/REPORT-IMPROVED.md` reads `35 findings -> **34**` and ``Triage of the rest is unchanged from `triage-diffmode.csv` (1 TP before, 2 now).`` MEH is a correct match that was not worth acting on, such as a house-style suppression or a pre-existing large file; the report counts it against precision.

So on that project the checks found most seeded slop, but few of their findings on real pull requests were worth a fix. The rules have changed since; rerun both measurements before trusting a rule change.

`tools/cloud/setup.sh` is the author's setup script for their own projects in Claude Code cloud sessions, kept as an example.

## Layout

```
plugin/                   what the marketplace installs, and nothing else
  .claude-plugin/         plugin manifest
  cli/nonslop             CLI
  scripts/                hook entry points, the guard, the gate runner, slice records, stats (stdlib Python)
  tools/slopstop/         static slop checks and the shell-command reader, self-contained (see NONSLOP-CHANGES.md)
  rules/core.md           the shared rules every agent receives
  rules/roles.md          the rules for coordinating, building and reviewing slices
  agents/                 builder, reviewer
  skills/                 coordinator, wire
  hooks/hooks.json        Claude Code hook wiring
  templates/              what `nonslop init` puts in a project
  examples/               an example .nonslop.toml
.claude-plugin/           marketplace entry (its plugin source is ./plugin)
tests/                    hook payload tests and the slice commands end to end
tools/cloud/              the author's cloud setup script, and what was measured there
eval/                     how slopstop and a competitor were measured: reports, seeds, triage
docs/                     index, how-to, reference, decisions, ideas, history, and this project's own state file
```

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Licensed under either of [MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE), at your option.
