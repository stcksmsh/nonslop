# The nonslop workflow

> **Covers:** the roles, slice lifecycle, brief format, hooks, gates, merge policy and configuration, with the files that implement each. **Read when:** you need to know what a hook, gate or `slice` command does, how a slice goes from goal to merged PR, or what `.nonslop.toml` controls.

How the parts of nonslop fit together: who does what, how one slice goes from a goal to a merged pull request, what each gate and hook checks, and what is configurable. Everything here is what the code in this repository does; file names are given so you can check. For a hands-on run, see [quickstart.md](../how-to/quickstart.md).

## Roles

- **Owner**: you. You give the goal, answer decisions and provide secrets; the coordinator merges (see [Merge policy](#merge-policy)), and you merge only under `ask` or by hand. Only you change `.nonslop.toml`, lint, test and CI configuration. "Merged", "engineering-complete" and "owner-accepted" are three separate statuses, and only you give the last one.
- **Coordinator**: the main Claude Code session running the coordinator skill, `/nonslop:coordinator`, whether the owner typed it (at start or mid-session) or the model invoked it ([skills/coordinator/SKILL.md](../../plugin/skills/coordinator/SKILL.md)). It turns the goal into slices, writes each brief, dispatches builders, runs `slice verify`, dispatches reviewers, watches CI and keeps the state file. It does not implement, except for truly minimal edits (at most three small edits in one file). It sends you one line when you have something to do: `ACTION: check <what>` or `ACTION: decide <question>`, and for tags, releases and anything public.
- **Builder**: a subagent, `nonslop:builder` ([agents/builder.md](../../plugin/agents/builder.md)). It implements exactly one slice on its own branch in its own worktree, opens a pull request, reports `DONE` or `BLOCKED`, and stops. It cannot ask you anything directly; a `BLOCKED` report with one answerable question is how it asks.
- **Reviewer**: a read-only subagent, `nonslop:reviewer` ([agents/reviewer.md](../../plugin/agents/reviewer.md)). It reads one diff with fresh context, judges it against the brief's numbered items, and returns a verdict. It never edits, and it does not run the tests: the coordinator's verify result is its evidence.
- **Plain session**: any other main session in a wired project. It is not the coordinator, so the coordinator's limit on implementing does not apply: it does your task itself, under every other rule.

Every agent in a wired project receives the same rules ([rules/core.md](../../plugin/rules/core.md)) plus the project's commands and `[rules].notes`, injected by the `SessionStart` and `SubagentStart` hooks ([scripts/session_start.py](../../plugin/scripts/session_start.py)). A main session also gets the state file and the open slice records, plus a warning when the state file differs from the remote default branch's copy and, on startup and clear, a "Disk:" line; a subagent gets neither the state file nor the slice records. `nonslop rules` prints the main session's version without the freshness warning and the "Disk:" line.

## A slice, start to merge

1. **Brief.** The coordinator writes the builder prompt to a file under the scratch directory and runs `nonslop slice new <brief.md>`. It refuses a brief without the required sections, without a "Done means" list of checkable items (numbered, or bulleted with `-` or `*`) or without `Scope In` paths; a branch that does not start with `[done].branch_prefix`; a scope that overlaps another open slice (`--force` passes an intended overlap); a scope over 12 files (`--force` passes it with a note; the coordinator aims for about eight); and a new slice once `[slice] max_in_flight` slices (default 1) are open, which `--force` does not pass. On success it writes the slice record.
2. **Build.** A builder implements it in its own worktree, from the remote default branch, and opens a pull request. When it tries to finish, the [finish checks](#finish-checks) run: slop checks, scope, clean tree, pushed, open pull request, the `[done].run` gates. Gates belong in `slice verify` and CI; `[done].run` stays empty by default and is only for projects without CI, because anything listed there also runs at every finish check.
3. **Verify.** `nonslop slice verify <branch>` repeats the checks on the pushed commit in a fresh worktree. See [Verify](#verify-independent-of-the-builder).
4. **Review.** A reviewer judges the diff; `nonslop slice review` records its verdict against the commit it judged. See [Review](#review-verdicts-and-rounds).
5. **CI.** The coordinator waits once for every check on the pull request: one background `gh api .../commits/<sha>/check-runs` wait, as in the coordinator skill's CI step. Polling loops in the coordinator's own turns are not allowed.
6. **Merge.** The coordinator merges per `[merge] coordinator` (under `ask`, once you say so). A hook refuses its merge until the slice is verified and reviewed at the pull request's current head and CI is green.
7. **Close.** `nonslop slice close <branch> merged` marks the record and removes the slice's worktree and local branch when nothing in them is unsaved.

A push after step 3 or 4 makes that result stale: it is pinned to the commit it was true for, and the merge guard, `nonslop status` and the next session all see that.

`nonslop status` is the coordinator's view of all this: every slice branch and worktree with its pull request, CI, record, verify and review, what is stale or holds unsaved work, and a `->` line saying what to do. The CI word is `ci-green` only when every check is successful, skipped or neutral and at least one is successful; `ci-skipped` when all were skipped or neutral; `ci-failing` for a failure, error, cancellation, timeout, action required or startup failure; `ci-running` for anything else (pending, waiting, stale); `no-ci` without checks and `ci-unknown` when GitHub would not say. It reads git and GitHub, so after a crash or a new session it is the truth, not anyone's memory.

## The slice brief

The brief is the builder's whole starting context besides the rules. The format, from the coordinator skill:

```
# <slice title>

## Task
<what and why>

## Branch
claude/<slice>, from origin/<base>

## Requires
<what must already exist, or: nothing>

## Scope
In:  <files, directories or globs the slice may change, comma-separated>
Out: <what must not be touched, and who is working there>

## Facts
<what earlier builders found that cost effort to find, each with the date or commit it was true at>

## Constraints
<slice-specific constraints>

## Edges
<cases the task does not state but the code will meet, and the behaviour wanted, or "owner to decide">

## Deliverables
PR. <captures, clips or renders, and how to make them>

## Precepts
<UI slices only: precept IDs from docs/PRECEPTS.md, tokens in docs/DESIGN.md>

## Gate files
<only when the owner approved a gate change for this slice: exactly those paths>

## Done means
1. <one observable end state, and the command or test that shows it: "X does Y; `<command>` fails when it does not">
2. <...>
```

`slice new` requires `## Task`, `## Branch`, `## Scope` (with `In:` paths) and `## Done means` ([scripts/slices.py](../../plugin/scripts/slices.py)); the other sections are for the builder. `Scope In` must hold only paths or globs: a word that is not a path is refused rather than silently dropped. A path that does not exist yet needs a `/` or an extension. One pair of backticks holds one path. With a space or comma in it, that path exists (a glob that matches counts), or it holds no comma and its first directory exists (`src/New Comp/x.ts`), and `slice new` notes that it names nothing yet; anything else is refused. Outside backticks, a bracketed route segment inside a path (`app/(auth)/x`) is part of it, and `(new)`, `(new file)`, `(new files)`, `(new directory)` or `(new folder)` in any case, before a comma or the end of a line, is dropped. Every other remark is refused, because a limit such as `(only the parser)` would be enforced by nothing: put it elsewhere in the brief. Brackets that hold only paths list paths. Outside backticks, commas separate paths. A part that holds a space is one path if the whole of it names something in the repository, and otherwise a list only if every word by itself does; so list a file that does not exist yet with a comma. Anything else is refused, as are brackets that hold a space or comma inside a path (`app/[a,b]/x`). In a glob a segment also matches itself, so the directory `[id]` is found. A heading may end in a colon (`## Done means:`).

**The base.** `from origin/<base>` in the `## Branch` section names the branch the slice starts from and its pull request targets: the default branch, or another one such as a release line (`claude/x, from origin/release/2`). Name one whenever the pull request targets a branch other than the default; a brief that names none, and a record made before 0.2.113, mean the default branch. `slice new` records it and refuses one that is not on `origin`. The slice is then compared with its base everywhere below: a commit, file or finding that is only on the base is not the slice's. The base never says what judges the slice: gates, protected paths, `[merge]` and slop settings are still read from the default branch.

**Why "Done means" must be checkable.** Each item is what the builder delivers, what the reviewer checks one by one, and what the pull request body gives evidence for. "Works", "done", "complete" and "tests pass" are refused by `slice new` because nothing can fail them. An item names what can be observed and how it fails: "`sub(5, 3)` returns 2; `python3 -m unittest discover -s tests` fails when it does not." A reviewer marks an item that is present but has no test that would fail without it as `unverified`, not `pass`.

`Scope In` is enforced twice: the builder's finish check refuses changes outside it, and so does `slice verify`. Include the tests, and the lockfile when the slice adds a dependency.

## Verify, independent of the builder

`nonslop slice verify <branch>` ([scripts/slice_cli.py](../../plugin/scripts/slice_cli.py)) fetches the branch, checks out its pushed head in a fresh detached worktree under the scratch directory, and checks:

- the branch contains the current `origin/<base>` ([the slice's base](#the-slice-brief); it need not contain the default branch's tip); a base that is no longer on `origin` stops verify with a message naming it;
- every commit message of `origin/<base>..<head>` (merge commits skipped; on by default, `[commits] check = false` turns it off): the subject is not empty, at most `[commits] subject_max` (72) characters, has no trailing `.`, starts with an upper-case letter (a digit or backtick also passes; `str.isupper()` decides for non-ASCII), a type prefix with text after it (`^[a-z]+(\([^)]*\))?!?: `, as in `feat: ` or `fix(api)!: `) or a first word with an inner capital (`iOS`); neither the subject nor the text after its prefix is `wip`, `fix`, `fixes`, `update`, `updates`, `changes`, `misc`, `tmp`, `temp`, `test`, `tests`, `cleanup`, `review fixes` or `address review` (any case, trailing punctuation ignored) and does not start with `fixup!`, `squash!` or `amend!`; and, with `[commits] body = true` (default `false`), the message has a body line that is not a trailer. A failure reads `commit <sha9>: <problem>: "<subject>"`, followed by a hint to make the same changes with good messages on a new branch from the base, or for the owner to set `[commits] check = false`. The config is the one verify judges with, `origin/<default>`'s, else the head's;
- no file changed outside the slice's `Scope In`;
- no file added or changed under the scratch directory (`[env] scratch`); deleting one is not flagged;
- the docs gate ([scripts/docs_check.py](../../plugin/scripts/docs_check.py)): every doc whose **Code** globs in the head's `docs/INDEX.md` match a changed file (deleted files and both sides of a rename included; a file the index lists as a doc is not itself looked up) is changed in the slice too, or a commit of the slice carries, in its trailer block (the last paragraph of the message), the trailer `Docs-unchanged: <doc path from the repo root>: <reason>`, the key in any case and the reason three words or more. A Code glob that matches no tracked file, a row linking to a missing file and a row that cannot be parsed fail as well. The index must stay the complete and true map: a tracked `*.md` under the index's folder that the index does not list fails; every indexed doc must have, as the first non-blank line after its H1, `> **Covers:** <sentence> **Read when:** <sentence>` with the two sentences equal to its row's **Covers** and **Read when** cells (surrounding whitespace ignored; the index's own row included), except the `[state] file`, docs under `plugin/` or outside the repository, and the `[docs] header_exempt` globs (default `CHANGELOG.md`, `THIRD_PARTY.md`); and every relative link in a `.md` the slice changed must point at a tracked file or folder (`#fragment` and `?query` stripped; `#anchor` links, links with any `scheme:` (`https:`, `mailto:`, `tel:`, `ftp:`) and links in code or in a fence skipped; a title after the target, `[x](a.md "title")`, is ignored), so old files nobody touches are never judged. A row of a table that has **Covers** and **Read when** columns must fill both cells, or it fails as `docs: <index>:<line> row lacks Covers/Read when`. The config these use is the one verify judges with, `origin/<default>`'s, else the head's; `nonslop docs` is not a gate and reads the working tree's own `.nonslop.toml` and index instead, so an unsaved edit is found. The index is read from the head, so a slice that edits the index is judged by its new map; the reviewer judges each trailer's reason. An index that exists on `origin/<default>` but not at the head fails, so deleting it cannot switch the gate off; with no index on either it is skipped, and `[docs] check = false` turns it off;
- the slop checks on everything the branch added since its merge base with `origin/<base>`;
- the `[verify].run` gates (else `[done].run`).

The fresh worktree holds no ignored files (`node_modules`, `.venv`, generated code). `[verify].setup` lists the `[commands]` keys that install or generate them, e.g. `setup = ["install"]`; verify runs them in order before the gates, with the gates' time limit, shared deadline and logs. The first failing one fails verify under its own name (`setup '<name>' failed`) with its log, and no gate runs. A setup command runs every time, even on a commit it passed on before. Setup runs even when no gates are configured. An absent or empty list changes nothing, and `nonslop gates` (CI, plain checkouts) does not run it. A builder runs the same commands once in its own new worktree.

A command that `[done].run`, `[verify].run` or `[verify].setup` runs may not hold an unquoted `&&`, `||`, `|`, `;`, `>`, `<` or `&`, or a newline between two commands: it is run without a shell, so only the first program would run, with the rest as its arguments. That is a config error. A plain session's check refuses that gate alone, says so once without blocking, and still runs the other gates and the slop check. Put it in a script or `bash -c '...'`; quoted and escaped operators are legal.

When a gate is stopped (time limit, Ctrl-C, SIGTERM), its processes are asked to end first, with SIGTERM, or SIGINT for one that catches only that, and killed 5 seconds later. Telling which a process catches needs `/proc`; without it (macOS) all of them get SIGINT, so one that catches only SIGTERM ends without cleaning up. A heavy build's `heavy` gets SIGTERM and 10 seconds.

The slop settings, gates and `[done.expect]` come from `origin/<default>`'s `.nonslop.toml`, not the branch's own, so a branch cannot switch off what judges it; when the default branch has none yet (a wiring branch), the branch's own is used and a `note:` line says so.

It removes the worktree afterwards, writes the result with the commit sha into the slice record, and prints each failure as a `FAIL` line, then a summary line (`ok  <branch> verified at <sha9>` or `FAIL <branch> at <sha9>: <n> failure(s)`), then one JSON line for scripts. The `ok` line adds what the pass did not prove: ` (slop checks and scope only: no gates configured)`, and ` (slop tools missing: <names>)` for tools the changed files have a use for that are not installed, so their checks were skipped. Exit 0 on pass, 1 on failure.

A branch that is not on `origin` yet is refused ("push it, then verify") and nothing is recorded: verify judges only what others can see. A branch with no slice record, or a record without `Scope In`, fails with "no slice record: run `nonslop slice new <brief>` first" and nothing is recorded.

`nonslop docs uncovered` is the docs gate's advisory half: it prints every tracked file at `HEAD` that no **Code** glob in the index matches, grouped by top-level folder with counts, leaving out `*.md` files, `eval/` and the `[docs] uncovered_ignore` globs. It prints `all code is covered` when nothing is left, always exits 0, and exits 2 only when there is no index at `HEAD`. Nothing runs it as a gate.

`nonslop docs <word> [<word>...]` finds the doc for a topic before anyone opens whole files; builders, reviewers and the coordinator are told to use it. It reads the index and every doc it lists from the working tree, not `HEAD`. Words are literal substrings, matched without regard to case. First it prints the docs whose index row (path, **Covers**, **Read when**) holds every word, one line each: `<path>  <Covers sentence>`. Then it prints the other indexed docs whose text holds every word: the path, and under it up to 3 matching lines as `  <line>: <text, cut at 160 characters>`. Each group is ranked by the number of matches, then by path, and at most 10 docs are printed in all. A doc the index lists but the working tree lacks is skipped; `slice verify` reports it. Exit 0 when something matched; with no match it prints `no doc matches: <words>` and exits 1; exit 2 when there is no index in the working tree, or no word was given.

What the builder said it ran is never read. A builder's `checks:` lines are not evidence; the verify result is. A verify that passes on a slice that was `released` puts it back to `open`.

## Review verdicts and rounds

The coordinator gives the reviewer the pull request number, the brief's numbered items and `Scope In`, and the verify result. The reviewer returns:

```
VERDICT: <clean | minor | must-fix> at <head sha>
done: <item number> <pass | fail | unverified> <where, or what is missing>
<file>:<line> [must-fix|minor] <the rule broken, and the input or state that shows it>
```

`nonslop slice review <branch> <clean|minor|must-fix> --sha <sha>` records it. A verdict for a sha that is no longer the branch head is refused as stale.

- `clean` or `minor`: the slice can go to merge. Open minors are listed with the merge action.
- `must-fix`: the findings go back to the same builder (or a fresh one with the branch name, if the first one's context is long), together with every minor the coordinator wants fixed. Then verify and review again. A later round reviews only the slice's own changes since the last reviewed sha.
- After `[slice] max_review_rounds` must-fix rounds (default 2), `slice review` prints `ESCALATE` and `status` adds the same action: the coordinator stops sending it back and asks you one question, `ACTION: decide`: merge now (you merge on GitHub) plus a follow-up slice for the open findings, or one more round. Every re-review looks only at the diff since the last reviewed sha. A project that wants the old behaviour sets 3.

## Merge policy

Two separate things decide a merge: who may start it, and whether the pull request is ready.

**Who.** `[merge] coordinator` in `.nonslop.toml`:

- `"auto"` (default): the coordinator merges a slice itself once verify passed, the review is `clean` or `minor` at the current head, and CI is green.
- `"ask"`: the coordinator merges only when you say "merge <n>" in the conversation.

Anything else counts as `"ask"`, with a warning at session start. This is an instruction the coordinator receives at session start; the hook below checks readiness, not who asked. You can always merge by hand. Subagents never merge: the guard denies the merge API inside any subagent.

**Ready.** The guard ([scripts/guard.py](../../plugin/scripts/guard.py)) checks the coordinator's merge (`gh api -X PUT repos/<owner>/<repo>/pulls/<n>/merge -f merge_method=squash -f sha=<head>`) on a branch that starts with `[done].branch_prefix`. Each item in `[merge] require` (default `["verify", "review", "ci"]`) must hold at the pull request's current head:

- `verify`: the last `slice verify` passed at that sha;
- `review`: the last recorded review is at that sha and is not `must-fix`;
- `ci`: no check run or commit status on the head failed (read with `gh api`, which works in cloud sessions), and at least one succeeded: skipped and neutral do not fail, but a head whose checks are all skipped or neutral is refused. Running checks are refused; a pull request with no checks at all is refused unless `[merge] allow_no_ci = true`.

Whatever `require` says, a slice branch's head must contain the current head of the branch its pull request targets, as GitHub gives it, not as the record does (the compare API's `behind_by` is 0); otherwise that branch must be merged in and `slice verify` run again. An unreadable compare is refused, and so is an answer that names no target branch. When `verify` is required, the guard also refuses a verify that compared the slice with another branch than the target (the brief named another base, or the pull request was retargeted since): name the target in the brief, re-run `slice new <brief> --force`, then verify. The target is not pinned the way the head is, so a merge into a branch other than the default must be a command of its own (a `cd` or a read-only filter beside it is fine).

The merge must be pinned to the head the guard read: `-f sha=<head>` (or `-F`/`--field`/`--raw-field`) on the REST merge, `--match-head-commit <head>` on gh's own merge subcommand. An unpinned merge, a body from `--input`, a `sha` read from a file, or a sha that is not the current head is refused, naming the flag and head to use; this applies to every guarded merge, slice branch or not.

If any fails, the merge is denied with the list of reasons. `[merge] guard = false` turns the check off, the pin included. A pull request whose branch is not a slice branch is checked only for CI and the pin. A merge in another repository takes its `[merge]` and `[done]` settings from that repository's own `.nonslop.toml`; its slice records are not loaded, so with the default `require` a slice-branch merge there is refused for missing verify and review.

## Gate files

Agents may not edit what decides whether their work passes without the owner's approval of that edit. The slop checks report a change to any of these as `gate-tampered`, and the `PreToolUse` hook stops the edit (also through Bash). In an attended interactive session in Manual mode (`permission_mode` `default`, `CLAUDE_CODE_ENTRYPOINT=cli`, not remote, not `CLAUDE_CODE_SESSION_ATTENDED=0`; subagents too, whose prompts reach the main session) it returns a permission `ask`, so the owner approves or refuses that one edit. Everywhere else (cloud, Remote Control, `claude -p`, and the `acceptEdits`, `plan`, `auto`, `dontAsk` and `bypassPermissions` modes, where an ask may be refused unseen or approved without the owner) it denies the edit and says to hand the owner a ready-to-run script or command for the change. `hits.jsonl` logs the decision as `ask` or `deny`. Added suppressions and weakened or removed tests are denied in every context. A marker named in a string is not a suppression, and a Python test refactor into a `parametrize` or a loop over literal cases, or into a helper of the same file, that still runs as many assertions is not weakening. A command may give a gate file to a script or module as an argument (`python3 -m pytest tests/conftest.py`); a visible write, a formatter or fixer, inline code or a heredoc that names one is still refused, and the slop checks report a file the script changed. The protected files:

- `.nonslop.toml`, `.slop.toml`, `.slop/**`, `.claude/settings.json`, `.claude/settings.local.json`, `.claude/hooks/**`;
- lint, type-check, test-runner and formatter configuration (`ruff.toml`, `pyrightconfig.json`, `pytest.ini`, `conftest.py`, `setup.cfg`, `biome.json`, `eslint.config.*`, `jest.config.*`, `clippy.toml`, `rustfmt.toml`, `.golangci.yml` and others), and the lint sections of `Cargo.toml`, `pyproject.toml`, `package.json`, Gradle files and `tsconfig.json`;
- CI and git hooks: `.github/workflows/**`, `.pre-commit-config.yaml`, `lefthook.yml`, `.husky/**`, `.git/hooks/**`;
- shell scripts a `[commands]` entry names (`.sh` and similar; a Python or extensionless runner such as `tests/run_all.py` is not protected), and the `Makefile`, `justfile` or `Taskfile` of a `make`, `just` or `task` command;
- anything in `[slop] protected`;
- slopstop's own state: its hit log and retry counters.

The full list is `PROTECTED_DEFAULT` in [tools/slopstop/slop.py](../../plugin/tools/slopstop/slop.py).

**New files that pass.** A file that the diff's base commit does not have judged nothing yet, so these may be added, through `Edit` or `Write` only (a shell write stays refused, since its content is not judged):

- a `conftest.py` that names no `collect_ignore` or `collect_ignore_glob` and defines no `pytest_*` hook other than `pytest_configure`, `pytest_addoption` and `pytest_generate_tests` (`pytest_plugins` and `import *` are refused too, since either can bring hooks in; so is a file that does not parse). Suppressions and skips are judged as in any file;
- a `jest.config.*`, `vitest.config.*`, `vitest.workspace.*`, `.mocharc*` or `karma.conf.*` in a directory below the repository root under which the base has no file;
- a file protected by its name alone below a `docs` or `examples` directory (`docs/examples/ruff.toml`); `conftest.py` is judged by the first rule.

Everything else stays refused, new or not: workflows, git hooks and their managers' files, `.claude/**`, nonslop's own files and anything in `[slop] protected`. `slop check` reports a file that passes as an advisory `gate-tampered` finding, which does not fail `slice verify`. When git cannot say whether the file is new (no commit yet), it is refused. A second edit of a file the branch added passes by the same rules. The `PreToolUse` hook compares with the default branch: in a slice based on another branch, a protected file that only that branch has can pass the hook as new, and `slice verify` still refuses it.

In a `find`, `-exec` of `grep`, `egrep`, `fgrep`, `cat`, `head`, `tail`, `wc` or `ls` only reads and may name a gate file. A command behind a shell keyword (`then`, `do`, `{`, `!`, a `case` arm, a function body) is judged like any other. A write through a variable is judged with every value the command assigns it.

nonslop's own state, `<scratch>/nonslop/` (logs, slice records, retry counters), is not on that list: the guard denies edits and shell writes there as `path-guard` (see [Hooks](#hooks)).

**An owner-approved gate change.** When you approve a change to a gate file for one slice, the coordinator adds a `## Gate files` section to the brief listing exactly those paths (globs stay inside one path segment). `slice verify` then passes `gate-tampered` on those paths and prints `owner-approved gate change: <path>`; any other gate path still fails. A builder's gate edit still needs the owner's answer to the prompt, or is denied where nobody can answer, so the coordinator applies the approved change itself through the GitHub API, or hands the owner a ready-to-run script for it.

## The state file

`[state] file` (default `docs/STATE.md`) is the coordinator's only handover between sessions. It is printed into every session's context at start when all of it fits (80 lines, and the hook output's size); a longer one gives its path and none of its text. A warning says when the local copy differs from the remote default branch's as last fetched: the session start fetches nothing. At most 60 lines, with these sections:

```
# State <date>
## Goal
## Done            (slice, PR, commit)
## In flight       (slice, branch, who; from `nonslop status`)
## Next            (ordered)
## Owner only (tags, releases, public)
## Decisions       (what was decided, and why)
## Hard-won facts
```

The coordinator edits it locally as things change, writes each of your decisions to Decisions in the same turn, and commits it through a state pull request after each merged slice; it merges through the same auto path. A new coordinator reads only this file, then runs `nonslop status`, which fetches and prints the same warning from what origin has now.

### State file behind origin

A WARNING about the state file is not a prompt to commit it: its local edits may be the only copy. If the main checkout is behind, run the command the WARNING names, then trust the local file. Commits not on origin: `git -C <root> merge origin/<default>` (on a state file conflict keep both sides' content). Uncommitted edits only: `git -C <root> checkout --merge --detach origin/<default>` (resolve conflict markers keeping both sides). No edits: `git -C <root> checkout --detach origin/<default>`. Never `git checkout origin/<default> -- <state file>`.

## Hooks

Wired in [hooks/hooks.json](../../plugin/hooks/hooks.json). A session that starts outside any repository, such as a cloud thread in the home folder with the repository cloned one level down, counts as working in that repository when exactly one repository directly below it holds `.nonslop.toml`; with two or more it counts as unwired. `SessionStart` also puts `cli/` on the Bash tool's PATH through `$CLAUDE_ENV_FILE`, also on resume and ahead of an older version's entry, so `nonslop` runs in every session where the plugin is enabled. In a wired project the session start records the plugin version in `<scratch>/nonslop/hooks-version`; an older `nonslop` than that warns once on stderr to run `/reload-plugins`, then to resume or restart the session if the warning stays, with its exit code unchanged. The hooks before and after a tool call that run `guard.py` and `slop.py` start through `scripts/launch.py`, which imports them, so Python keeps their compiled files (a read-only plugin folder only loses that). A script that fails to load denies the call in a wired project, and after a call blocks nothing. Every hook does nothing in a project without `.nonslop.toml`, except slopstop's own `PreToolUse` and `PostToolUse` hooks (`slop.py hook pre` and `hook post`): they also act in a project with a standalone `.slop.toml`, and in any project when `SLOP_ALL=1` is set.

| Hook | Runs | Effect |
|---|---|---|
| `SessionStart` (startup, clear, compact) | `scripts/session_start.py` | Rules, project commands, project rules and merge policy, the state file (with a freshness warning; a file too long to print gives its path alone) and the open slice records go into the new context. On startup and clear, a "Disk:" line when finished slices still have worktrees. After a compaction in a coordinator session: a line telling it to resume, the open slices built from disk, and the state file's working sections |
| `SessionStart` (resume) | `scripts/session_start.py --resume` | Puts this version's `cli/` on PATH, records the plugin version and takes anew what the [plain session](#plain-sessions) slop check compares with: HEAD and the uncommitted files. Prints nothing |
| `PreCompact` (auto, manual) | `scripts/pre_compact.py` | Tells the compaction summary what to keep (your latest instructions and undecided answers, unacted review findings and builder reports, what is being waited on, the step in progress) and what the start hook restores from disk. Never blocks |
| `SubagentStart` (builder, reviewer) | `scripts/session_start.py --subagent` | The same rules and project commands go into the subagent's context, with the path of its own [scratch directory](#scratch-directories), which it makes |
| `PreToolUse` (edits, Bash) | `scripts/launch.py tools/slopstop/slop.py hook pre` | **Denies** an edit to a gate file or slopstop's own state, a new suppression or skipped test, removing or disabling a test or assertion, and bypassing git hooks (`--no-verify`) |
| `PreToolUse` (edits, Bash, Read, Grep) | `scripts/launch.py scripts/guard.py` | **Denies** merges as in [Merge policy](#merge-policy); force push, push to the default branch, amend of a pushed commit; a rebase or rebasing pull of a pushed `HEAD`; a rebase, `reset`, rebasing pull or `filter-branch` that would drop or copy a commit the branch's remote counterpart holds (`<remote>/<branch>`, or a push target of another name; not the default branch or an upstream of another name), judged only where the guard can tell the directory, the branch and the commits: a directory in a variable or that the call itself makes, a commit in a variable, and a rewrite after a `git switch` in the same call are left to the check of `HEAD`; any of these also when git fails or takes over 5 seconds in a repository that opens; `git add -f`; `git add` or `git commit` of a file in the scratch directory (named, or staged for a commit); `ln -s` or `cp -s` making a link in the scratch directory; anywhere, a deletion that follows a symlink (`rm`, `rmdir`, `unlink`, `mv` or a deleting `find` given a symlink with a trailing `/` or `/.`, or a path through a symlinked directory; a path the shell may expand, which the guard does not expand: a glob or brace character or any `$`, quoted or not (quoting is not trusted for this check; `~/` and `$HOME` are expanded), a backtick or substitution, or a `~user`, and any remover after a `cd` to such a target, is refused while the project holds any symlink: the main checkout and the session's directory, leaving out `.git`, looked through once per command and refused past 200000 entries (links below `node_modules`, `.venv` and `venv` count only for a path that may reach them, so `rm -rf src/*` in a project with a link anywhere else is an accepted false deny, and so is a quoted pattern such as `rm 'l*'/keep`). The scratch directory and `.claude/worktrees/` are left out unless the path may reach `.claude`: its literal leading directories are the project root, an ancestor of `.claude` or inside it, or what follows them may climb (a variable, a leading `.`, a `..`, a brace or bracket holding a `.`). So in a project whose only link is in scratch, `rm -rf src/*` is allowed and `rm -rf */keep` at the root is refused; a pattern whose literal leading directories pass a symlink; a remover or `rsync --delete` after a `cd` through a symlink (walked from `/` when the cd leaves the session directory); paths reached through `xargs` or similar indirection are a known gap; `find -L`/`-H`/`-follow` with a deleting action; `rsync --delete*` with `-L`/`--copy-links`/`--copy-unsafe-links`, with `-K`/`--keep-dirlinks`, or into a symlinked destination), which only the owner runs, while `rm <link>` stays allowed; in a subagent or worktree `reset --hard`, `clean`, `stash`, `git restore` or `git checkout` of a directory, `git add -A`, `--all` or `.` (these not in a repository made under scratch, nor for a path that a substitution prints), forced checkout, `switch -f` or `--discard-changes` and `reset --merge`; removing a worktree with unsaved work; an edit or shell write into `<scratch>/nonslop/`, into the installed plugin (unless the plugin runs from this checkout), or from a linked worktree into the main checkout (other worktrees and the scratch directory excepted), also by a writing git command that runs there after `cd` or `git -C`; reading secret files (`[guard] secret_read`: `.env`, `.env.*`, `.envrc`, `.secrets`, `.netrc`, `.npmrc`, `.pypirc`, `.pgpass`, `.aws/credentials`, `credentials*.json`, `client_secret*.json`, `secrets.yml`, `secrets.yaml`, `*.tfvars`, `id_rsa` and the other private keys, every file directly in `~/.ssh` except `*.pub`, `known_hosts*`, `authorized_keys` and `config`, `*.pem`, `*.key`, but not names ending `.example`, `.sample`, `.template`, `.dist`, `.defaults` or `.pub`; a `*.pem` or `*.key` passes when it exists, is under 1 MB and every `-----BEGIN` line in it (at least one) is a certificate, certificate request or public key, in Read, Grep, or a Bash call in which every command only reads (`cat`, `head`, `tail`, `grep`, `rg`, `jq` and the like, `openssl x509 -in` with no `-out` or `--out`), with no wrapper, substitution, `$'...'` or redirect to a file, as the file is judged before the call runs; a `for` loop over such files is not refused for them), also out of a git revision (`git show HEAD:.env`, `git cat-file -p`; a `.pem` or `.key` name there is not judged), through a `for` loop over literal words, or through a link to one. A `tee` target counts as a read unless the whole call is one plain write: a single `tee`, alone or fed by one `echo` or `printf`, with literal words only and nothing else (`echo A=1 | tee -a .env`); with a variable, another command, another redirection or a wrapper it is refused. A direct `>` or `>>` target is not a read, except of an `exec` (`exec 3>>.env`), which keeps the file open. Any secret name in the text of `sh -c '...'` counts, also one that is only written. In an interpreter's arguments a secret name counts. When the call is one interpreter beside plain readers and `cd`, with no wrapper, assignment, substitution or redirect to a file, and its script or its `-c`, `-e` or `-p` code comes first, two things pass: a bare `name.pem` or `name.key` (no `/`) that does not exist and, in inline code, stands in no quotes; and the value of `-o`, `--out` or `--output` naming a file that does not exist. An option in front, such as `ruby -C dir`, turns both off. Also refused: a copy (`cp`), `dd if=`, `git diff --no-index` or a recursive `grep -r`, `rg` or `ag` over a directory holding one in its top two levels that it does not leave out (`--exclude=.env`, rg `-g '!.env'` or an rg `-t` type filter; rg and ag skip a gitignored file unless told not to, and with no path read a pipe or a `<<<` string instead; `--help`, `--version` and `rg --files` read no file), and `gh auth token`; a pattern such as `grep -rn .env src/` or `jq .env f.json` is not a file read; a subagent running `nonslop slice new`, `review` or `close`; unless `[rules] ci_polling = false`, hand-written CI waits, naming `nonslop ci <pr>` (from a checkout of the repository the command names, when it names one): `--watch` on the `pr checks` subcommand of `gh`, a foreground `gh run watch`, a `for`, `while` or `until` loop holding a `sleep` and a CI read (the `pr checks`, `pr view`, `run list` and `run view` subcommands, and a reading `api` call on a commit's status, check-runs, check-suites or Actions runs; a `for` loop whose every CI read uses its loop variable reads each item once and passes), `watch` of such a read, and a foreground `sleep` over 5 seconds beside such a read or with nothing but other sleeps (`--help` calls pass); in every session, unless `[rules] no_attribution = false`, a `git commit`, `git commit-tree`, `git tag`, or a pull request created or edited with `gh`, whose message credits Claude as `[rules] no_attribution` defines it (in `-m`, `--trailer`, `--title`, `--body`, a heredoc fed to its stdin, or a `-F`/`--file`/`--body-file` file inside the project), naming the line; the word Claude in a message, read-only git commands and other writes of such a line are allowed |
| `PreToolUse` (`SubagentHandback`) | `scripts/slop_stop.py`, `scripts/done_check.py` | The [finish checks](#finish-checks) for a builder that reports through `SubagentHandback`: a failure withholds the report and shows the builder what to fix |
| `PostToolUse` (edits) | `scripts/launch.py tools/slopstop/slop.py hook post` | Findings on the edited file are fed back at once |
| `PostToolUse` (Bash) | `scripts/log_event.py worktree-owner` | After a subagent's `git worktree add`, records in `<scratch>/nonslop/worktree-owners.json` (under a file lock) which agent, in which session, made each linked worktree whose branch or path the command names, read from `git worktree list` after the command. Only a worktree the command made counts: its creation stamp (the mtime of its admin dir's `commondir`, which `git worktree move` keeps) must be at most 120 seconds old when the hook runs, so a failed add, an echo, or a branch named only as a start point takes nothing over. A record is replaced only by a new, fresh stamp, so a worktree added again gets its latest maker. A failed record is logged to `worktree-owner.jsonl` and never fails the call |
| `PostToolUse` (every tool), `UserPromptSubmit` | `scripts/session_start.py --late` | When `SessionStart` found nothing wired (a cloud session that starts while its repository is still cloning), the first prompt or tool call after the repository appears adds the same start context, once per session. In a cloud session the first prompt or tool call adds it even when `SessionStart` printed; whichever comes first prints it and writes `.late`, and the other stays silent |
| `PostToolBatch` (each batch of tool calls), `UserPromptSubmit` | `scripts/context_budget.py` | In the main session, once the transcript (in a cloud session, an estimate) shows the context at or over `[context] budget_tokens` (unset: three quarters of the model's context window, capped at 200000), adds one note per crossing (again after a compaction brings usage back under it) and never blocks: update the state file and carry on; auto-compaction follows. Without a `session_id` the note repeats. Subagents are skipped; an unreadable transcript never blocks. |
| `Stop`, `SubagentStop` (builder) | `scripts/slop_stop.py`, `scripts/done_check.py` | The [finish checks](#finish-checks). Exit 2 keeps the agent working |
| `SubagentStop` (builder, reviewer) | `scripts/session_start.py --subagent-stop` | Writes `.nonslop-finished` into the agent's scratch directory, for `nonslop clean --apply` to remove it. Prints nothing |
| `PermissionDenied` | `scripts/log_event.py` | The refused call is appended to `<scratch>/nonslop/permission-denied.jsonl`, to tune allow lists from data |

A hook that denies says what it matched and what to do instead. If a denying hook hits an internal error it denies and logs the crash rather than pass silently; you can set `SLOP_FAIL_OPEN=1` in Claude Code's environment if a bug there ever blocks real work.

### Finish checks

The slice checks run only on branches that start with `[done].branch_prefix` (default `claude/`), and only once the session has changed something (HEAD, tracked or untracked files since it started), so a coordinator on the default branch is never blocked. A session without the coordinator gets the [plain session](#plain-sessions) checks instead.

1. `slop_stop.py`: the full slop check on the branch. Only blocking findings keep the agent working; advisories are logged, not shown. The one exception is [`function-growth`](#function-growth).
2. `done_check.py`: changes stay inside the slice's `Scope In`; then each item of `[done].require` (default `clean_tree`, `pushed`, `pr`); then, only when those pass, the `[done].run` gates; then `[done].min_free_gb` free disk. When all pass and `[done].auto_clean` is set, it runs `[commands].clean`. A builder that ends off its slice branch fails.

A builder's report names its branch (`branch: <name>`, or `BLOCKED <branch> <sha>`). When the hook's working folder is the main checkout on the default branch, as in a cloud session whose clone stays there while the builder works in a worktree it made itself, done-check and slop-stop judge the worktree of the same repository checked out on that branch (slop-stop runs the slop check there, and keeps its own hand-back state in the working folder). A report that names no branch, or a branch no worktree of this repository has checked out, is judged in the working folder as before, and a refusal then says no worktree was found for the branch. A worktree recorded as made by an agent of this session (the `PostToolUse` Bash hook above) is judged only for that agent; another agent naming its branch is judged in the working folder and told the branch's worktree was made by another builder. The record is matched by branch and stamp, not path, so a moved worktree keeps its maker. A record from another session, or for a worktree since removed and added again by hand, counts as none. For a worktree with no record (made by hand, by the main session, or before 0.2.95) the first agent to hand back a branch from the clone holds it until its turn ends (in `<scratch>/nonslop/handback-branches.json`, under a file lock); a hold from another session or older than 2 hours is stale and is replaced; another agent naming it is judged in the working folder and told the branch is being handed back by another builder. A builder in a linked worktree, or on any branch other than the default, is judged where it is, whatever its report names, so it cannot point the check at a sibling slice.

A report that starts with `BLOCKED` is a question, not a claim of done: it is let through and the record is marked `blocked`. A builder's `BLOCKED` hand-back must first carry `tried:`, exactly one `needs:` (`decision`, `secret`, `spend`, `public`, `irreversible`, `physical`, `scope`) and, for an owner action, a `run:` command (rule R29, `[rules] self_fix`, default on); done-check refuses one without them, naming what is missing, and a refused hand-back names `tried:` and `needs:` so a builder that gives up writes them the first time. When a gate fails and the slice record has a `scope_in`, the refusal names each failing gate with that scope: a cause inside the scope is the builder's to fix, even one that failed before its change, and `BLOCKED` is only for a cause outside it, naming the file. The hook does not read the gate's log to decide; the builder finds the cause. Without a record or a scope the refusal says only to end with `BLOCKED` if the builder cannot resolve it. A malformed `BLOCKED` hand-back let through after 2 denials reaches the coordinator with a line naming the fields it lacks. The agent is let go so it cannot loop forever: the finish check after the same failures come back more than `[done].stop_retries` times (default 2), in a row or not; the slop check after `[slop].stop_retries` stops in a row, in one session, that bring no finding (advisories included) it has not reported before; a builder's hand-back after 2 denials, whatever either setting says. That is recorded as `released`, not done; `status` and the next session show it. A later passing finish check or `slice verify` puts it back to `open`, and a `BLOCKED` report marks it `blocked`. The merge check still needs a passing verify and review at its head.

#### Plain sessions

`done_check.py` and `slop_stop.py` also check a session that is on no slice, on by default (`[done] plain = false` turns both off). They apply to a `Stop` of the main session, on any branch or a detached HEAD, when no slice record names the branch, the session is not a coordinator, and it has changed the tree since it started. A session started in a linked worktree counts there; one that moved into a worktree does not. A cloud session on its own `claude/...` branch counts. A last message that starts with `BLOCKED` lets it stop.

`done_check.py` runs the gates:

- It runs the `[done].run` gates and nothing else: no `require`, scope, `min_free_gb` or `auto_clean`, and it writes no slice record. With no `run` there is nothing to do. Unlike a slice check it runs every gate, not only up to the first failure.
- A plain session stops after every turn, so all gates of one stop share 120 seconds. A gate that does not end in that time or in its own `gate_timeout_s`, or cannot be run (a missing executable, heavy build or not, an empty command, a `gate_timeout_s` that is not a number above 0, an unusable `[done.expect]`), never blocks: you are told once why, and it is not started again in that session. A gate with an invalid `[done.expect]` pattern still blocks when it exits non-zero. A gate the time did not reach is tried at a later stop.
- A stop on the same tree as the last one judged runs nothing; a failure still unsaid is named as the result of the last run. A tree back at its state from the session start forgets the failure.
- With a scratch directory that cannot be used (a file in its place) nothing is checked.
- One set of failing gates blocks once per session, and never while Claude Code reports `stop_hook_active`. The block names each gate, its command and its log, and tells the agent to fix it if its change caused it or the fix is part of the task, else to say which gate fails and why. When a failing session is let go, a message names the failing gates.

Its state is per session (`<scratch>/nonslop/sessions/<session>.plain`), and its decisions go to the `done-check` log with a reason that starts with `plain session`.

`slop_stop.py` runs the slop checks (`slop.py check --base`), with or without `[done].run`, over what the session itself changed:

- At the session start, HEAD and the size and mtime of every modified or untracked file are recorded (`<session>.start`), and recorded anew when the session is resumed, so work done in between is not its own. With no such record (a session recorded by an older version, no git) nothing is checked.
- Judged are only files whose content differs from that start: files of commits made since, and files modified or untracked now with another size or mtime. Uncommitted work from before the start that is left untouched is never blamed, also when the session commits it. A file that was already uncommitted and is changed again is judged whole, and the block says a finding there may be older than the session.
- A commit counts when it was made since the start, is not on the remote default branch, and is on no remote or was made in this checkout (by its HEAD reflog), so what `git pull` brought in, also from a URL or a path, is not blamed. A file that other commits since the start changed too is judged whole, and the block says a finding there may be older. Merge commits are not looked at. The diff base is the start's HEAD; after a branch switch or a rebase that leaves it behind, the present HEAD, so only uncommitted work is judged.
- Only blocking findings and [`function-growth`](#function-growth) count, and `gate-tampered` does not: PreToolUse already denies or asks about a gate file, and you may have approved it.
- One set of findings blocks once; findings not seen before, or gone and written again, block once more. Never while `stop_hook_active` is set. When the session is let go with findings left, a message names them once. The block tells the agent not to undo something you asked for (a deleted test, a new dependency) but to tell you.
- Nothing runs on the tree of the start or of the last judged stop. A check has 60 seconds; over that it never blocks and is not run again in the session. A slopstop that crashes never blocks; you are told once.

Its state is `<session>.plain-slop`, and its decisions go to the `slop-stop` log with a reason that starts with `plain session`.

### Function growth

`function-growth` catches a new feature written inside an existing function. It reads Python only, with the standard library's `ast`, and counts cyclomatic complexity: 1, plus each `if`, `for`, `while`, `except`, conditional expression, comprehension, `assert`, `match` case and each extra `and` or `or` operand. A nested function is counted on its own, not in the outer one. It reports a function that grew by at least 10 to over 15, and a new function over 25. The limits are fixed. Functions are compared by name within a file, or with the file git takes it to be renamed from. A function that moved to another file of the same diff, also out of an excluded path, or was renamed, with its body unchanged, is not new; one moved to an unrelated file and edited counts as new. Test files, excluded paths and files that do not parse give no finding.

It is an advisory: `slice verify` prints each one of the branch as a `note:` line and does not fail on it. The `Stop` hook, in a slice session and in a plain session, stops the agent once per function for it, then lets go and tells you, because a function may rightly be long. A builder's `SubagentHandback` is not denied for it, so a builder that reports that way learns of it from no hook; the note of `slice verify` is where it shows. It is not reported after a single edit (`PostToolUse`), where a moved function looks new. Turn it off with `disable = ["function-growth"]` under `[slop]`.

## Scratch directories

Every agent writes its scratch in the main checkout's scratch root (`[env] scratch`, default `.claude/tmp`): a subagent in `<root>/<agent id>/`, which `SubagentStart` makes and names in its context, the main session in `<root>/main/`, which `SessionStart` makes. `<root>/nonslop/` is the hooks' own state and stays protected. Scratch holds only what can be deleted at any time without loss; what must survive goes in the repo or the state file. Both start hooks write `/<root>/` once to `.git/info/exclude` of the main checkout (from `git rev-parse --git-common-dir`, so linked worktrees share it). The guard refuses `git add` and `git commit` of scratch files, and `slice verify` fails a branch that adds or changes one.

`nonslop scratch rm <path>...` ([scripts/slice_cli.py](../../plugin/scripts/slice_cli.py)) deletes in Python, without a shell. A relative path is read from the current directory and `..` is resolved. It refuses, with the path and the reason, a path outside the scratch root, the root itself, `<root>/nonslop` or anything under it, a path with a symlink in any component (a symlinked scratch root refuses every path, and the start hooks warn about it), and a tree that holds a symlink anywhere. Every path is checked before anything is deleted, so one refusal deletes nothing and exits 1. A missing path prints "nothing to remove" and exits 0.

Both commands take the scratch root from the default branch's `.nonslop.toml` (`origin/<default>`, as `slice verify` does; the main checkout's file when the default branch has none), so a worktree's own config cannot point them at the project's files. They refuse every path when that `[env] scratch` is empty, `.`, contains `..`, is absolute, has a `.git` component (any case, trailing dots or spaces, or `git~1`), or is a directory the project tracks files under. Deletion opens each directory from `/` with `O_NOFOLLOW` and deletes relative to the parent's descriptor, so a symlink swapped in after the checks makes it fail rather than follow it.

`nonslop clean --apply` also removes the scratch of agents whose `SubagentStop` marked them finished, with the same checks. `SubagentStart` clears the marker, so a resumed agent's scratch is not finished. It keeps a finished scratch that holds a symlink, whose marker is less than 30 minutes old, or that was written to after the marker (a builder the finish checks sent back to work), and says why. Without `--apply` it lists them.

## Heavy jobs: `gate` and `dispatch`

For a machine that can run only one heavy build at a time ([scripts/gate.py](../../plugin/scripts/gate.py), [scripts/dispatch.py](../../plugin/scripts/dispatch.py)).

```sh
nonslop gate [--wait] [--interval 60] [--path DIR]   # memory >= 8 GB, 1-min load < 16, AC or battery >= 40%, disk >= 10 GB;
                                                     # exit 0 pass, 1 fail, 2 park (on battery below 20%)
nonslop dispatch next <queue.toml> --owner ID --pid PID     # gate, then claim the first free job; one heavy job at a time
nonslop dispatch done <queue.toml> <n>                      # mark job n done, release its claim and the heavy lock
nonslop dispatch show <queue.toml>                          # jobs with owner, lock, done
nonslop dispatch label <repo-dir> <pr> needs-device|cloud-ok   # set one label on the PR, remove the other
```

`gate` reads `/proc` and `/sys`, so it is Linux only; a missing `/proc` entry fails its check, and a missing `/sys/class/power_supply` (containers, cloud VMs) counts as no battery, on AC. The queue is `[[job]]` tables (`repo`, `branch`, `pr`, `heavy`, `note`) in priority order; claims, done marks and the heavy lock are in `<queue>.state.json` beside it. A claim lives while its `--pid` runs: from Claude Code's Bash tool pass `--pid $PPID`. A reused pid can keep a dead claim alive, `done` does not check who holds the job, and a USB power supply that is online counts as AC.

## Machine-wide memory: `machine` and `heavy`

`gate` and `dispatch` act per project. When several projects run agents on one machine, `nonslop heavy` admits each build against one memory budget for the whole machine, set by the active profile ([scripts/machine.py](../../plugin/scripts/machine.py)). Linux only.

```sh
nonslop machine                    # active profile and its settings, MemAvailable, memory PSI, running heavy jobs
                                   # (pid, size, age, command) and how many wait
nonslop machine use <profile>      # switch profile; an unknown name exits 2 and lists the valid ones
nonslop machine profiles           # every profile, the active one marked *
nonslop machine init               # write this machine's defaults to machine.toml, only when it does not exist
nonslop heavy [--size 6G | --kind gradle] [--no-wait] -- ./gradlew build
```

Profiles and job sizes are in `$XDG_CONFIG_HOME/nonslop/machine.toml` (`~/.config` by default). Without the file the shipped defaults apply; a file's `[sizes]` keys and `[profile.<name>]` tables are laid over them by name, so a file can change one preset or add a profile. A malformed file exits 2 with its path and the error. Each profile has `keep_free` (a size such as `"10G"`, default `"0"`), `max_heavy` (heavy jobs at once; `0` starts none, so `heavy` waits until another profile is chosen) and an optional `max_pressure` (the highest memory PSI `some avg10` a job may start at). The presets:

| Profile | `keep_free` | `max_heavy` | For |
|---|---|---|---|
| `all-in` (active until `machine use` picks another) | min(3G, MemTotal/8) | 8 | only Claude agents run |
| `vm` | 10G | 1 | working in a VM |
| `shared` | 8G | 1 | other projects or other work in parallel |
| `quiet` | 0 | 0 | no heavy job starts |

`[sizes]` gives the size `heavy` reserves for a kind: `gradle` min(14G, MemTotal/2), `cargo` and `default` min(4G, MemTotal/4). These shipped sizes and `all-in`'s `keep_free` shrink on a small machine, so that a build can start at all, and are rounded down to a tenth of a gigabyte; from 28 GB of MemTotal up they are 14G, 4G, 4G and 3G, and so they are where MemTotal cannot be read. A value from `machine.toml` is used as written. `machine init` writes the values that apply on this machine, which then stay as they are. The kind is `--kind`, else taken from the command's name, looking through leading assignments and wrappers such as `env` and `timeout 600` (`gradle` and `gradlew` are `gradle`, `cargo` is `cargo`, anything else `default`); `--size` sets the size directly. The active profile's name is in `$XDG_STATE_HOME/nonslop/profile` (`~/.local/state` by default), not in `machine.toml`. Switching never stops a running job; it applies to the next admission, also of a job already waiting.

A job of size S starts when all of these hold, judged under an exclusive `flock` on `$XDG_STATE_HOME/nonslop/heavy.json.lock`, which guards the reservation file `heavy.json` beside it (written whole and renamed into place), so two calls at once are admitted one after the other:

- fewer than `max_heavy` heavy jobs run;
- MemAvailable - S - the sizes of running jobs admitted under 2 minutes ago >= `keep_free`. A job that has just started has not used its memory yet, so MemAvailable alone would let a second one in at the same moment;
- memory PSI `some avg10` <= `max_pressure`, when the profile sets it (unreadable PSI refuses).

Until then `heavy` waits and prints one status line a minute; with `--no-wait` it exits 75. A size above MemTotal - `keep_free` can never start and exits 2 at once, naming the size, the key to lower (`keep_free` when that alone is at least MemTotal), `machine.toml`'s path and the profile to leave. Once admitted the command runs in a systemd user scope where `systemd-run --user --scope` works, with `MemoryMax` at S + 25%, so a build that outgrows its size is killed inside its own scope, and with `oom_score_adj` 500, so the kernel OOM killer takes it before the desktop or a VM. Where no user manager runs (containers, other OSes) the command runs directly. `heavy` exits with the command's code and releases the reservation when the command ends, also on SIGINT and SIGTERM. SIGTERM is passed on to the command. SIGINT is passed on unless the command is in the foreground process group of `heavy`'s terminal: a Ctrl-C there has already reached it, and a second SIGINT would interrupt it twice. A SIGINT sent to `heavy` alone in a terminal's foreground, with `kill -INT <pid>`, therefore reaches only `heavy`; send SIGTERM to stop the build that way. Each reservation is keyed by the `heavy` process's pid and its start time (field 22 of `/proc/<pid>/stat`), and every read drops the ones whose process is gone, so a job killed with SIGKILL frees its memory at the next call and a reused pid never keeps one alive. A process a build leaves running, such as a Gradle daemon, is no longer counted once the build's command exits. A `heavy.json.<pid>.tmp` left by a write that failed or was interrupted before its rename is removed at once, or at the next locked write once its pid is gone.

**Which commands are heavy builds** (`heavy_kind` in machine.py): `gradlew`, `gradle` and `mvn`, except a call with no task (no argument that is neither an option nor its value) and an option that only prints or stops a daemon (`--stop`, `--status`, `--version`, `-v`, `--help`), so `./gradlew -q --version` is not a build and `./gradlew --version build` is, and except a call whose every task only reports: gradle's `tasks`, `help`, `projects`, `properties`, `dependencies`, `dependencyInsight` and `buildEnvironment` (also with a project path, `:app:dependencies`) and maven's `help:*`, `dependency:tree` and `dependency:list`. `./gradlew tasks build` is a build, and so is a call with an argument the shell expands, or one `xargs` runs, since it adds words. And `cargo` with the subcommand `build`, `test`, `check`, `clippy`, `run`, `bench`, `doc` or `nextest`, after cargo's own options (a `+toolchain`, and `--manifest-path`, `--color`, `--config`, `-Z`, `-C`, `--target-dir`, `--lockfile-path` with their values). `cargo fmt`, `cargo metadata`, `cargo --version` and `cargo --explain E0499` are not. Leading assignments and wrappers (`FOO=1`, `env`, `timeout 600`, `nice`, `exec`, `command`) are looked through. A lookup runs nothing: `command -v gradle`, `type`, `which` and `hash` are never heavy.

**Gates run heavy builds through `heavy`.** A `[commands]` gate whose command is a heavy build runs as `nonslop heavy -- <command>` in `nonslop gates`, `slice verify` and the done-check hook ([scripts/gates.py](../../plugin/scripts/gates.py)), called through the plugin's own CLI, not `PATH`. The time it waits for admission counts against `[done].gate_timeout_s`; a gate that times out while still waiting says `timed out ... while waiting for memory, before the build started` with `heavy`'s last status line, not that the build hung. At its timeout the wrapped gate gets SIGTERM, which `heavy` passes on to the build before it releases the reservation, and is killed 10 s later. The gate pass cache is keyed by the command as written, so it does not change with the wrapping. The gate runs directly when the `CI` environment variable is set (a GitHub runner has no `machine.toml` and too little memory for a 14G gradle reservation, so it would fail as one that can never start) and off Linux. A malformed `machine.toml` fails the gate the way it fails `heavy`: exit 2 with the file's path in the log.

**The guard denies an unwrapped heavy build.** A Bash call that runs a heavy build without `nonslop heavy [options] --` before it is denied as `heavy-build` ([scripts/guard.py](../../plugin/scripts/guard.py)). The guard reads the command the way it reads every other: each simple command, also inside `bash -c`/`sh -c` scripts, `eval`, substitutions, package-manager runners and `find -exec`, with wrappers dropped. The deny names each build it found by its program and subcommand or first task (`cargo test`, `./gradlew build`), each once, and says to put `nonslop heavy -- ` directly before the build program, inside any `timeout`, `sudo`, `env` or `nice` wrapper, keeping its arguments exactly as written: `timeout 600 ./gradlew test` becomes `timeout 600 nonslop heavy -- ./gradlew test`. It gives no command to copy, because the parsed arguments have lost the shell's expansions (`$(pwd)`, `"$VAR"`, `~`, globs); the agent edits its own command. A subagent may run `nonslop` only as the first word of a simple command, with literal words, so the slice guard refuses `timeout 600 nonslop heavy -- ...` there; a subagent's deny says instead to put `nonslop heavy -- ` at the very start of the command, before any wrapper (`nonslop heavy -- timeout 600 ./gradlew test`, `nonslop heavy -- bash -c '...'`), to write a leading `FOO=1` as `env FOO=1` and drop a leading `exec` (`heavy` runs a program, not a shell word), and to write out literally the values the guard refuses in a `nonslop` call (`$VAR`, `$(..)`, globs). That wrapped form works in a subagent only for a plain simple command with literal words, standing alone or after `&&`, `||`, `;`, `|` or a newline (`cd a && nonslop heavy -- ./gradlew build`), also inside `( ... )`. Known gap: the plain-call rule refuses `nonslop heavy` after `if`, inside a `for`, `while` or `until` loop, `{ ...; }`, after `!` and inside `$( ... )`, and putting it before the whole compound (`nonslop heavy -- for ...`) is denied as `heavy-build` again, since the build inside still has no `nonslop heavy -- ` before it (and `heavy` cannot run a shell keyword). Such a build, and one whose words the shell expands (`$(pwd)`, `"$VAR"`, a glob, also quoted), is rewritten by hand: the subagent runs the build as its own command, with those values written out literally. Text inside quoted arguments is never a build (`grep -c 'cargo test' log.txt`), while a `bash -c` or `find -exec sh -c` script is read. Known gap: a build a runner starts through another program (`npx -y cross-env cargo test`, where the runner runs `cross-env`) is not seen. `./gradlew --stop`, `cargo fmt` and other calls that are not heavy builds pass. The deny is skipped off Linux, where `heavy` reserves nothing, and when the time to read the command runs out. It is on by default; the machine's owner turns it off with a top-level `enforce = false` in `machine.toml`. The deny does not mention that setting. That file is per user, not per project, so no `.nonslop.toml` can turn it off, and the guard refuses an agent's Edit or Write of it and a Bash write to it or into its directory (`path-guard`). `nonslop machine use` writes only the profile state file and is not affected. `nonslop machine init` writes `machine.toml` when it is missing; only the owner should run it. A malformed `machine.toml` keeps the deny on and is not reported by the guard; `heavy` and `machine` report it.

**A subagent may name `nonslop` as data.** Outside a plain call, a subagent's command that names `nonslop` passes when every part of it only reads: a read-only program (`ls ../nonslop`, `cat`, `grep`, `find` without an action that runs or deletes), `cd`, `echo` or `printf` to the terminal, a read-only git command, or `git clone <url> [<dir>]` with no option but `-q`, `--depth` and `--branch`. The parts may be joined by `;`, `&&`, `||` or `|`, or stand in a `for` over literal words. A redirection to a file, a program that writes files (`mkdir`, `cp`, `tee`), a `git commit` beside another command, a substitution, a heredoc and anything else are judged as before: the word is refused unless it stands in one of the few places known to be text, such as the message of a `git commit` alone.

**`nonslop doctor` says when a project's settings do not fit** ([scripts/advice.py](../../plugin/scripts/advice.py)). It only prints `WARNING` and `note` lines: it writes no file, and they never change its exit code. A missing file means unset, and so does a number of an implausible size; an unreadable or malformed settings, properties, cargo or `machine.toml` file gives one `note` naming it. It prints setting names, numbers and paths, never other content of those files.

Build advice is Linux only, and only for a tool the project uses: a `gradlew`, `build.gradle`, `build.gradle.kts` or `Cargo.toml` at the project root, or a gate that is a `gradle` or `cargo` build. It compares against the size of the kind in `machine.toml`:

- the size is above MemTotal - the active profile's `keep_free`, or the profile's `max_heavy` is 0: such a build cannot start;
- Gradle, from the project's `gradle.properties` and `$GRADLE_USER_HOME/gradle.properties` (`~/.gradle` by default; the user file wins): the `-Xmx` of `org.gradle.jvmargs` and `kotlin.daemon.jvmargs`, counting only those that are set, adds up to more than the size (it prints values that fit; keep your other arguments), or `org.gradle.workers.max`, else the CPU count, is above size / 2G;
- cargo: the jobs, from `CARGO_BUILD_JOBS`, else `[build] jobs` in `.cargo/config.toml`, else in `$CARGO_HOME/config.toml` (`~/.cargo` by default), else the CPU count, are above size / 1G.

The 2G per Gradle worker and 1G per cargo job are rules of thumb, not limits either tool enforces (`GRADLE_WORKER_BYTES`, `CARGO_JOB_BYTES`). Instead of lowering a setting you can raise the size in `machine.toml`.

Compaction advice is skipped in a remote session. It reads `.claude/settings.local.json`, `.claude/settings.json` and `~/.claude/settings.json` (`$CLAUDE_CONFIG_DIR` when set), in that order of precedence; a settings `env` entry replaces the shell's variable:

- `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` is set: remove it, it also compacts subagents early;
- `autoCompactEnabled` is false: nothing compacts a long coordinator session;
- no window is set (`autoCompactWindow`, also per model under `modelSettings` where `/autocompact` saves it, or `CLAUDE_CODE_AUTO_COMPACT_WINDOW`; a settings window under 100000 counts as none): a `note` suggests `"autoCompactWindow": 250000` in the user file, or `/autocompact 250k`. Not in the project's file, which would override everyone's `/autocompact`;
- the window minus 33000 (compaction starts about there) is at or below `[context] budget_tokens`, or 150000 when that is not set: compaction would come before nonslop's save-the-state note. `budget_tokens = 0` skips this check.

## Cloud and laptop

One repository can be worked on from two places: Claude Code cloud sessions, which implement and review, and your own machine, which builds, runs and tests what needs the hardware. They share work through git and pull requests. A pull request labelled `needs-device` belongs to the machine next, one labelled `cloud-ok` to the cloud; `nonslop dispatch label` sets one and removes the other.

The side is `NONSLOP_SIDE` when set to `cloud` or `laptop`, else `cloud` when `CLAUDE_CODE_REMOTE=true`, else `laptop`. `nonslop doctor` prints it. `[profile.cloud]` and `[profile.laptop]` tables in `.nonslop.toml` are laid over the rest of the file key by key on that side, so one file can pin a machine-only toolchain or path and still give cloud agents commands that work:

```toml
[commands]
test = "cargo +1.99.0 test --workspace"

[profile.cloud.commands]
test = "cargo +1.100.0 test --workspace"
```

A list such as `[rules].notes` in a profile replaces the whole list. nonslop's own hooks and the CLI read the same merged config. slopstop does not: it reads `[slop]` from the file as written ([tools/slopstop/slop.py](../../plugin/tools/slopstop/slop.py) `load_config`), so a `[profile.cloud.slop]` or `[profile.laptop.slop]` table has no effect on the slop checks.

[tools/cloud/setup.sh](../../tools/cloud/setup.sh) is the author's setup script for their own projects in a cloud session, an example of what one needs; [tools/cloud/README.md](../../tools/cloud/README.md) records what was measured there, including that cloud sessions ignore a project's `permissions.allow`.

## Logs and stats

- slopstop logs every hook call and each finding, with its timing and branch, to `slopstop/hits.jsonl` in the git common directory (`.git/`), shared by every worktree and kept when one is removed.
- The finish checks and the guard log their decisions to `<scratch>/nonslop/{slop-stop,done-check,guard,merge-guard}.jsonl` in the main checkout.
- Slice records are JSON files in `<scratch>/nonslop/slices/`, one per branch. `nonslop slice show <branch>` prints one.

`nonslop stats [--json] [--since <days>]` ([scripts/stats.py](../../plugin/scripts/stats.py)) reads those logs, the slice records, and Claude Code's session transcripts: gate hits per rule, hook time, tokens per branch, review rounds, verify results and releases. Nothing is estimated; a number it cannot measure is left out.

## Configuration

`nonslop init` copies [templates/nonslop.toml](../../plugin/templates/nonslop.toml), which documents the keys, most of them commented out, with a `[profile.cloud]` example (see [Cloud and laptop](#cloud-and-laptop)). All `[slop]` keys and their defaults are `DEFAULTS` in [tools/slopstop/slop.py](../../plugin/tools/slopstop/slop.py). The reference, with every key, its default and whether it is stable or experimental, is [docs/compatibility.md](compatibility.md#nonsloptoml). In short:

| Table | What it sets |
|---|---|
| `[commands]` | The exact commands agents must use; every non-empty one is shown to them. Run without a shell |
| `[slop]` | slopstop tuning; the template shows `exclude`, `warn`, `block`, `disable`, `protected`, `allow_suppress`, `stop_retries` |
| `[slice]` | `max_in_flight`, the most open slices (default 1); `max_review_rounds`, must-fix rounds before the owner decides (default 2) |
| `[done]` | Finish checks: `branch_prefix`, `require`, `run`, `gate_timeout_s`, `auto_clean`, `min_free_gb`, `stop_retries`, `plain` (the [plain session](#plain-sessions) check) |
| `[done.expect]` | A pattern a gate's output must contain, so a command that exits 0 having run nothing fails |
| `[verify]` | `run`: the gates `nonslop gates` and `slice verify` run (empty: `[done].run`); `setup`: what `slice verify` runs in its fresh worktree before them |
| `[merge]` | `guard`, `require`, `allow_no_ci`, `coordinator` |
| `[guard]` | `secret_read` |
| `[context]` | `budget_tokens`: main-session context budget (0 = off). Unset, it is three quarters of the context window Claude Code reports to hooks, capped at 200000, and 200000 when no window is reported. `NONSLOP_BUDGET_TOKENS` in the environment replaces it. In a cloud session either is clamped to 90% of the host's auto-compaction point, `(CLAUDE_CODE_AUTO_COMPACT_WINDOW - 20000) * CLAUDE_AUTOCOMPACT_PCT_OVERRIDE / 100`, when the window is set (an unset percentage counts as 100). `cloud_base_tokens`: the estimate base for a cloud session with no transcript (default 150000, deliberately below the ~226k a fresh Duet cloud thread measured on 2026-12-11) |
| `[state]` | `file`, the coordinator's handover file |
| `[env]` | `scratch` (git-ignored, default `.claude/tmp`), `audio_sink` |
| `[docs]` | `index`, the docs index `slice verify` checks changed code against (default `docs/INDEX.md`); `check = false` turns the docs gate off; `header_exempt`, globs of docs that need no header (default `["CHANGELOG.md", "THIRD_PARTY.md"]`, replaced, not extended); `uncovered_ignore`, globs `nonslop docs uncovered` leaves out (default none) |
| `[rules]` | `notes`: extra one-line rules shown to every agent |
| `[profile.cloud]`, `[profile.laptop]` | Per-side overrides, see [Cloud and laptop](#cloud-and-laptop) |

**What you are told about the config.** Whoever can edit `.nonslop.toml`, the author of a repository you cloned included, decides what runs and what is checked. A main session therefore says at its start, in one line, which `[done].run` commands run at Stop and what is switched off (`[done] plain = false`, `[slop] disable`, `warn`, `allow_suppressions = true`, `allow_suppress`, an `exclude` entry that matches every file (`*`, `**`, `**/*`), `[guard] secret_read = false`, `[merge] guard = false`). A config that does neither gets no line. The strings from the file are kept on their line and cut to 80 characters, and these lines stand at the top of the start context, before anything else taken from the file. Together they take about 1,000 characters at most: long lists end in `and N more`, and every switch is still named by its key. A second line warns about tables and keys the installed version does not read, such as `[guards]` or `[merge].polcy`: they do nothing, and are a warning rather than an error so that an older install accepts a newer file. `nonslop doctor` prints the same lines with every value in full. Names under `[commands]` and `[done.expect]` are yours and are never reported.

**Monorepos.** The hooks, `slice` and the `nonslop` commands that read the config use the nearest `.nonslop.toml` found walking up from the working directory, stopping at the repository's top. The directory holding that file is the project: its commands run there, and its scratch directory and state file resolve from it. A package with its own `.nonslop.toml` is wired by that file; run from the top, or from a package without one, you get the top file. With no file anywhere up to the top, the commands say `.nonslop.toml missing (run `nonslop init`)`. `init` follows the same nearest-config rule. Parts of nonslop look only at the git root, slopstop's edit checks and `slice verify` among them, so a config below the root leaves them off: session start and `doctor` warn and say to move it to the root.

**What `init` writes to Claude's settings.** `.claude/settings.json`, which the team shares, gets the deny rules, the marketplace and the plugin entry. The allow rules go to `.claude/settings.local.json`, which `init` adds to `.gitignore` when git does not ignore it, so one person wiring a project widens nobody else's permissions; a teammate who wants them runs `nonslop init` too. Allow rules already in `settings.json` stay, apart from the retired ones `init` removes. Before writing anything `init` reads every file it would change, and when it cannot read or merge one it names the file and the fault, exits 1 and writes nothing.

## Not verified yet

The whole loop runs in real sessions: nonslop itself and other projects are built with it, and [docs/STATE.md](../STATE.md) records what has been seen there, for example the merge guard refusing and allowing real pull requests and `SubagentStop` firing for `nonslop:builder`. Real hook denials up to 2026-12-05 are triaged in [eval/usage/REPORT.md](../../eval/usage/REPORT.md). Not seen yet:

- That a `PreToolUse` deny on `SubagentHandback` holds a real builder's report, and that its `tool_use_id` matches the transcript. That path is tested with scripted payloads (`tests/test_hooks.py`) only.
- The permission lists in `templates/settings.json` under auto mode. Cloud sessions ignore a project's `permissions.allow` ([tools/cloud/README.md](../../tools/cloud/README.md)).
- Precision of the newer slop rules (`test-removed`, `tautological-assert`, `assert-swallowed`, `dependency-added`) on real agent work: they have seeded cases, and none of their findings is in a triaged sample yet.
- `slice-guard` (a subagent running `nonslop slice new`, `review` or `close`) had not fired in a real session when the usage report was written, so its precision has no data.
- Whether the subagents of a cloud session that started before `tools/cloud/setup.sh` installed the plugin get its hooks ([tools/cloud/README.md](../../tools/cloud/README.md)).
