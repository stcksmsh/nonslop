# Changelog

Each release bumps `version` in `plugin/.claude-plugin/plugin.json`; Claude Code only installs an update when that
number changes. Tag a release with `claude plugin tag --push` (creates `nonslop--vX.Y.Z`).

"Upgrade" lists what a wired project must change by hand after updating, if anything.

Which commands, exit codes, output lines, `.nonslop.toml` keys and slice record fields count as the
stable surface, and the semantic versioning policy for them, are in [docs/reference/compatibility.md](docs/reference/compatibility.md).
From 1.0.0, a breaking change to that surface is a major bump with an "Upgrade:" line.

## 0.2.129

The slop hook now also looks for a lint suppression or a test skip that a Bash command adds, and refuses it as it does one from the Write tool, with `suppression-added` and the same `[slop].allow_suppress`. It reads the direct forms, in which the text and the code file both stand in the command: `echo` or `printf` with `>` or `>>` or piped to `tee`, a heredoc given to `cat` or `tee`, `sed -i` and `perl -i`, and a plain Python heredoc that opens the file with `open`. For example, `echo '# noqa' >> a.py` and `sed -i '1i @pytest.mark.skip' tests/test_a.py` are now refused.

Searching for a marker, printing it, removing it, keeping one that the file has, and writing it to a Markdown file pass as before.

Known gaps: a marker or file name in a variable or a substitution, a script written first and then run, other interpreters, and Python programs the hook does not follow (`python3 -c`, `pathlib`) are not looked into. The diff check at Stop still reports what they add.

## 0.2.128

The guard refuses fewer harmless shell commands, for two causes.

A subagent's command that only mentions nonslop. The guard still looks for the name in the whole command, and now also lets it stand in: a lookup (`which`, `type`, `command -v`, `pgrep`), an `rg` search, `sed -n` with a script that only prints lines, a path given to `python3 -m py_compile` or `git add`, and `git clone` of a local folder by its absolute path, each also in a list of commands that holds no shell, `xargs`, variable setting or redirection to a file and pipes only into programs that print; a plain nonslop call after `timeout <n>`; a comment in a command without quotes or expansions; and a quoted heredoc that holds no word that starts a process, when the command nowhere says `slice`. A name in a commit message or an `echo` that is one part of a longer command keeps the old verdict.

A word that only looks like a secret file. In a quoted heredoc that is python's program, and in code given to `python3 -c` or to `node`, `deno` or `bun` with `-e`, the guard now looks at where a word such as `e.key`, `item.key` or `self.key` stands: outside every string it is read as a property, unless a file of that name is in the directory. The guard looks for string literals with a simple quote pairing and judges such a word inside or beside one as a file name; in the heredoc of another program (`ssh`, `docker exec`, `cat > file`) it judges the word as before. A recursive search no longer stops at a translation file such as `credentials_en.json`.

Known gaps: the guard looks for names written out in the command. Code that reaches a key file through a variable, such as a name put together from parts or taken from a directory listing, is not looked for. An f-string nested in one with the same quote character, and escaped quotes, can fool the quote pairing, so that a file name in them is read as a property.

## 0.2.127

The slop hook refuses fewer harmless shell commands. Three forms now pass. A Python heredoc that only mentions a gate file, started as `python3 - <<TAG`, `python3 <<TAG` or the same with `python`, passes when every file it writes is a plain name in the text and the rest of the command only reads; any other option, argument or input, a `<<-` heredoc, a `coding` comment in the first two lines, and a write to a manifest, to git's configuration or below `/etc` get no new allowance. `git apply --check`, `--stat` and `--numstat`, and `patch --dry-run`, pass for a patch of a gate file when they stand before the file names and beside none but plain options; a setting given to git before `apply` (`-c`, `--config-env`) keeps the old verdict. No other allowance is added, and a heredoc that holds a listed skip or suppression marker does not get the first one.

The README now says what the gates are for: they aim at a single obvious step that changes a gate file, skips a test or adds a suppression, and the known gaps are listed below; a chain that first builds a helper (module, alias, symlink, filter program) and then triggers it is out of scope. They are a check on shortcuts, not a sandbox.

Known gaps: Bash commands and scripts that add a skip or a suppression to a file are for the most part not checked (a few forms are caught); the Write and Edit tools are checked. A script that disables a test by renaming it or by a marker the hook does not know, or that edits a gate file through `fileinput`, is not looked for either.

One thing is stricter: a shell command that writes a gate file which is a symlink, or stands in a symlinked folder, is now judged by the name it is written with too. Before, some of these passed. Two older gaps stay: a Python heredoc that names a gate file and calls `subprocess.run([...])` with no word that visibly writes, and `sed -i` with a `w` script glued to `-e`, are not refused.

Three advisories are more exact: `|| true` is excused only for the `grep` it belongs to, a comment "generated by hand" no longer counts as a tool's header, and ruff's configuration is also found in a folder above the project.

## 0.2.126

Messages a new user meets now say what happened and where to go. Without `ast-grep`, `slop check` says which of its rules did not run on the change; the exit code is as before. The refusal of a new suppression names `[slop] allow_suppress` as the owner's way to allow one. `doctor` points to files inside the installed plugin and to a full URL. `init` prints the repository root it wires, says when that is not the current folder, and names the `.gitignore` it writes. The README says that the wiring must be merged before `gate-tampered` stops, and that the plugin makes replies terse and forbids Claude attribution lines.

## 0.2.125

The slop checks show fewer advisories. They hold back advice people nearly always leave alone: a smoke test without an assertion, `|| true` after `grep`, a change of under 200 lines and under a tenth of a file that was already over `large_file_lines`, and advice in a file whose first 20 lines say a tool wrote it. Such a header does not hold back `function-growth`, `dependency-added`, `gate-tampered` or `suppression-added`. A ruff code that repeats in a file is one line that names the other lines, and the new dependencies of one manifest are one line. Advice about a likely mistake comes first and advice about style last. Nothing that stops the agent changed: blocking findings are the same as before, `function-growth` still stops it once per function, and advice a project puts in `[slop] block` is never held back or joined.

The checks no longer ask ruff for `T20`, `ARG`, `PIE`, `C901`, `RET504`, `SIM` and `B9`. A project still gets them when its ruff configuration selects them, or when its `[slop] block` names a ruff code.

Checking a long Python or Rust file, or a change with many functions alike, now takes time in proportion to its length.

What the checks report and how to change it is on a new page, `docs/tools/checks.md`.

## 0.2.124

A main session that does the owner's task itself now starts with only the rules for that. The rules for coordinating, building and reviewing slices moved to `rules/roles.md`. Builders and reviewers still get all of them, and so does `nonslop rules`, which the coordinator skill now runs first. A coordinator whose start text arrives late, as in a cloud session, gets all of them too. `nonslop rules` names the state file instead of printing it. The main session is told its scratch directory, which already exists, and that it need not open `.nonslop.toml`. Two new rules for every agent: writing the least code is no reason to refuse input with one obvious meaning, unless the spec says to reject it or it crosses a trust boundary, and the last test run, `git add`, commit and push go in one call.

The guard now refuses a `cat` that has no file, pipe, heredoc or `<` to read. It would wait for input that never comes until the call timed out.

After an edit, an advisory is now shown once per session and file instead of after every later edit of that file, and the message says Stop will block only when a listed finding does block. Blocking findings are shown after every edit, as before.

`nonslop init` writes a short `.nonslop.toml` (under 1 KB) instead of about 8 KB of mostly comments for agents to read. Every key is explained in `templates/nonslop.reference.toml`, linked from the top of the generated file. Values are unchanged, and an existing `.nonslop.toml` is left as it is.

The benchmark in `eval/bench` has a seventh setup, `style-only`: plain Claude Code plus the style rules alone.

## 0.2.123

The session start line about `.nonslop.toml` now also names `[commands] clean` when `[done] auto_clean = true` runs it. Two new session rules: an unclear instruction to delete, overwrite or reset is read the way that destroys nothing, and a new check script is tried on small cases under a time limit. The reviewer marks an item that depends on state over time, cleanup or order as `unverified` when no test runs it. The coordinator compares each brief with the request before `slice new`, and dispatches a fresh builder for one that ended `BLOCKED` without a commit. The merge policy line, the cloud coordinator brief, the workflow reference, the builder's commit rules and the benchmark README are corrected.

The benchmark runner (`eval/bench/run.py`) now needs both `--max-cost-usd` and `--max-session-usd` for a paid run. Each session gets its own budget, each arm an equal share of the cap, and a session without a reported total is priced from its transcripts.

## 0.2.122

An agent may now create a tool's first lint, typecheck, test or CI config, including `package.json` scripts and manifest sections. `slop check` reports it as advisory. Changing or deleting one that the default branch (or the slice's base) already has is still refused, and so is a link with a gate file's name. `git restore --staged`, `git checkout <default branch> -- <file>`, `git rm --cached` of a never-committed gate file and more read-only commands may name a gate file.

The guard and the slop checks now read a Bash command the same way. `--no-verify` and writes to a gate file are also refused behind `fish -c`, `busybox sh -c`, `uv run`, `npx`, `npm exec`, `pnpm exec`, `yarn exec` and in a heredoc fed to a shell. The guard also reads commands behind `coproc`. Both refuse a command nested too deeply to read. Beside other commands, a subagent may now read a file named `nonslop` with `sed -n` or `diff`, give an absolute path ending in `nonslop` to a reading program, `test` or a script, hold such a path in a quoted heredoc, and use an agent name such as `nonslop:builder`. A removal is no longer refused for a substitution in another word, or for symlinks under `node_modules`, `.venv` or `venv` that it cannot reach.

A subagent, or a session in a linked worktree, can no longer discard a whole directory with `git restore` or `git checkout`, nor run `git add -A`, `--all` or `.`. `git restore --staged` and repositories made under the scratch directory are not affected. `git add` in a repository nested in the scratch directory is no longer refused.

While a slice is open, the guard protects its work. It refuses deleting or force-moving the slice branch when commits are on no remote. It refuses pushing over that branch from another slice, or without the commits the remote holds. It refuses removing the folder of slice records or a parent of it.

The slop checks now refuse `fixme` without a condition, `it.fails`, `skipIf(true)`, a bare node `t.skip()`, `assumeTrue(false)`, RSpec `xit` and tests that return at once. They also refuse the suppression comments of flake8, pylint, mypy, bandit, istanbul, Sonar, SwiftLint, RuboCop, oxlint, PHPStan and C# pragmas.

The slop checks now allow Go skips under `testing.Short()`, Rust `#[ignore]` with a reason and `@ts-expect-error` in tests. In Python, asserts merged with `==` are allowed, and so are asserts replaced by a call to a helper in the same file that names everything they named. A suppression in a new generated file is only a warning. A member `.only(` or `.skip(` outside test files, such as `runner.test.only(`, is allowed.

Slice records are written under a lock, so commands that run at once no longer lose each other's update. `slice new` refuses a single backticked word that is no path, and brackets or brace lists that it would have cut without a message.

A review now still holds after clean merges of the base branch (needs git 2.38 or later). Verify and CI must still be at the head. A release noted while `slice verify` passes no longer overrules it. `slice verify` no longer writes a stub record when the record is gone.

A main session now says in one line which `[done].run` commands `.nonslop.toml` runs at Stop and which checks it switches off. It also warns about unknown tables and keys, and about a config below the git root. `nonslop doctor` prints the same. `nonslop init` writes the allow rules to `.claude/settings.local.json` (git-ignored) instead of the shared `.claude/settings.json`. It checks every file before writing and names the one it cannot read or merge.

Bash, Read and Edit calls cost less, because the hooks around them keep their compiled files. Session start no longer fetches from origin. `nonslop status` fetches and prints the state file warning. At session start, a state file too long to print is named instead of quoted in part; after a compaction it is still cut. A resumed session gets the current `nonslop` on PATH, and a CLI older than the hooks warns to run `/reload-plugins`.

A gradle or maven call through `xargs` counts as a heavy build again. A job that can never start names `keep_free` when that is the cause. `nonslop init` explains a `.claude` that is a symlink.

A slice in a project that is not on GitHub can now finish. The pull request check is skipped, with a note, only when there is an `origin` and every remote and push URL is a local path or on gitlab.com, bitbucket.org, codeberg.org, git.sr.ht, dev.azure.com, ssh.dev.azure.com or a `gitlab.*` host. Any other URL is checked as GitHub; on a self-hosted forge at such a URL, set `[done] require = ["clean_tree", "pushed"]`. `nonslop doctor` says the coordinator workflow needs GitHub. The README now says what hooks enforce and what is only asked, and there is a new SECURITY.md. The docs are corrected on scope syntax, first config files, `check` without a base, merge methods and commit rules.

Upgrade: in a brief's scope, write each path on its own instead of a brace list (`{a.py, b.py}`) or square brackets around a list, and write a new root file or folder without an extension, such as `Dockerfile` or `newdir`, with `./` in front (`./Dockerfile`). `nonslop init` no longer shares its allow rules with the team, so each new person runs it once. Rules already in `settings.json` stay.

## 0.2.121

The secret-read guard judges files by what they are. `credentials*.json`, `client_secret*.json`, `secrets.yml`, `secrets.yaml`, `*.tfvars` and the files directly in `~/.ssh` (not `*.pub`, `known_hosts*`, `authorized_keys` or `config`) are now refused, and so are reads out of a git revision (`git show HEAD:.env`) and through a `for` loop over literal words.

These are no longer refused: a `jq` `--arg` value or a filter such as `.foo.key`; a `.pem` or `.key` file that holds only certificates and public keys, read by Read, Grep or a Bash call that only reads; and, in a call that runs one interpreter with its script or code first and otherwise only reads, a bare `.key` or `.pem` word that names no file and the value of `--out` that does not exist yet.

Writing a secret file with `tee` is allowed only as one plain write with literal words (`echo A=1 | tee -a .env`). With anything beside it, such as a variable, `&& npm test` or `sh -c`, it is refused as before. `exec 3>>.env`, which keeps the file open for later commands, is now refused.

A Stop block now asks the agent to give its full final report again, so the report is not replaced by a note about the finding. The finish check and `slice verify` fail and name the fix (`git remote set-head origin -a`) when the default branch cannot be found, instead of checking nothing. A gate stopped at its time limit, by Ctrl-C or by SIGTERM no longer leaves child processes running. A crash of the slop-stop hook no longer shows a traceback: the session stops with one line saying the check did not run. `slice verify` removes leftover worktrees of earlier heads as well as of the current one.

Slop checks no longer block ordinary names such as `onUpdated` or `apiV1` when there is nothing they could be a variant of, test files moved with only imports and relative paths changed, `console.log` in node command-line and build scripts, `--- title ---` prints, mid-sentence "fixed version" and "updated version", digit placeholders like `XXX-XXX-XXXX`, TODOs that name an issue (now advisory), AWS's example key or `sk-` class names. `check` works in a repository without commits, and `++`/`--` lines no longer confuse the diff reader.

`slice verify` runs `[verify].setup` in its fresh worktree before the gates. A shell operator, or a newline between commands, in a gate or setup command is a config error; a plain session refuses only that gate, says so once and still checks the rest. The `ok` line says when no gate ran and which slop tools were missing. A stopped gate gets 5 seconds to clean up, and a shallow clone is told to `git fetch --unshallow`.

`slice verify` asks for a commit body only with `[commits] body = true` and accepts ordinary subjects such as Conventional Commits. A brief's scope may name an existing path with a space or mark a path as new; a scope that could be read two ways is refused. `status` no longer reports `ci-green` for checks that need action, wait, are stale or were all skipped.

Upgrade: a command that `[done].run` or `[verify].run` names and that holds an unquoted `&&`, `|`, `;`, `<` or `>` must go into a script or `bash -c '...'`; commands were never run through a shell.

## 0.2.120

Heavy builds can start on a small machine. Without a value in `machine.toml`, the Gradle size is now min(14G, MemTotal/2), the cargo and default sizes min(4G, MemTotal/4), and `all-in` keeps min(3G, MemTotal/8) free; from 28 GB up nothing changes. A job that can never start says which key to lower, in which file, or which profile to leave. Gradle and Maven calls that only report (`./gradlew tasks`, `dependencies`, `mvn dependency:tree`) are no longer heavy builds.

With Python older than 3.11 the Stop hooks of a wired project print one line naming the version needed instead of a traceback, and let the session stop.

Upgrade: nothing. A `machine.toml` written earlier by `nonslop machine init` keeps its numbers; delete keys from it to get the scaled ones.

## 0.2.119

The gate checks now judge a command behind a shell keyword (`if ...; then git commit --no-verify`, `while ! ...`, `{ ...; }`, `do sed -i ...`), which passed before. A `find -exec` that only reads (`grep`, `cat`, `head`, `tail`, `wc`, `ls`) is no longer refused.

A new test setup file is no longer refused when it controls no existing check: a `conftest.py` without collection or outcome hooks, a jest, vitest, mocha or karma config in a new subdirectory, or a config below `docs/` or `examples/`. It must be written with `Edit` or `Write`, and `slop check` reports it as an advisory.

Upgrade: nothing.

## 0.2.118

The guard now also judges a rebase, `git reset`, rebasing pull or `filter-branch` against the branch's own remote counterpart, not on `HEAD` alone: with a local commit on top of a pushed one, rewriting the pushed one is refused, while rewriting only local commits (`git reset` of them, `git rebase -i HEAD~1`) stays allowed. Where the guard cannot tell the directory, the branch or the commits (a variable, a repository the command itself makes, a `git switch` before it), only the earlier check of `HEAD` applies. When git fails or hangs in a repository that opens while a rewrite or an `--amend` is judged, the call is refused.

A builder's `cd` or `git -C` into the main checkout no longer carries a writing git command there, and `checkout -f`, `switch --discard-changes` and `reset --merge` are refused in a subagent or worktree like the other discarding forms.

A subagent's command that names `nonslop` only as data is no longer refused when every part of it only reads, prints to the terminal or is a plain `git clone <url>`, such as `ls ../nonslop && git status`. With any other part, such as a redirection to a file, the command is judged as before.

Upgrade: nothing.

## 0.2.117

The slop checks no longer refuse some ordinary work. `model.fit(`, `def fit(`, `NOLINT_PATHS`, a Go `Skip(` method outside a test file and marker words inside a string are no longer a `suppression-added`. In Python, asserts moved into a `parametrize` or a `for` in a test over literal cases, or into a function of the same file that the test calls directly, no longer count as `test-weakened` or `test-removed` when the tests still run as many; every other shape is refused as before. A command that gives a gate file to a script or module, such as `python3 -m pytest tests/conftest.py`, is no longer denied; a visible write, a formatter or fixer, inline code and heredocs still are, and `slop.py check` still reports a changed gate file.

Upgrade: nothing.

## 0.2.116

A new slop check, `function-growth`, catches a new feature written inside an existing function: in Python, a function that grew in cyclomatic complexity by 10 or more to over 15, or a new one over 25. It is an advisory: `slice verify` prints it as a `note:` line and does not fail on it, and the Stop hook of a slice or plain session stops the agent once per function and then lets go. A builder's `SubagentHandback` is not denied for it. `slice verify` now prints one `FAIL slop checks:` line per blocking finding and counts each as a failure, and that failure text holds no advisories. `[slop] disable = ["function-growth"]` turns it off. Two new rules: a new feature gets its own function or module, and before finishing, the task's requirements and examples are checked one by one.

Upgrade: nothing.

## 0.2.115

Two hooks no longer refuse harmless commands. A literal `rm` beside a heredoc with a quoted delimiter that goes to `cat > file` or `python3` passes although the body holds a backtick or `$(` and the project holds a symlink, when only plain commands, joined by `;`, `&&` or `||` and redirecting output to plain paths, come before it. `python3`, `node`, `ruby`, `perl`, `php`, `fish` or `bash` with a version or help flag as its only argument no longer counts as one that reads its program from stdin. The rules now say that a changed requirement changes the old code and its tests, and how to settle a choice the task leaves open when nobody can be asked; the `test-weakened` messages agree. The SessionStart output may now be 9000 bytes, below Claude Code's limit of 10,000 characters.

Upgrade: nothing.

## 0.2.114

A plain session (a main session on no slice that is no coordinator) now gets the slop check when it stops, on by default. It judges only what the session itself changed since its start: files of commits it made that are not on the remote default branch, and files whose content differs from what was uncommitted then. A blocking finding keeps it working once per set, and again if it is fixed and then written again; `gate-tampered` and advisories do not count. It never runs on an unchanged tree, lets go after 60 s or when slopstop crashes, and says so. A resumed session records its start anew (a new `SessionStart` hook for `resume`), so work done in between is not blamed on it. A session that started before the update is not checked until it is resumed, and slice sessions, builders and coordinators behave as before.

Upgrade: nothing. `[done] plain = false` turns both plain checks off.

## 0.2.113

A slice whose pull request targets another branch than the default one is compared with that branch. The brief's `## Branch` line `claude/<slice>, from origin/<base>` is now kept in the slice record, and `slice new` refuses a base that is not on origin. `slice verify`, the stop checks and `status` use it for the contains-the-base, scope, commit, docs and slop checks; the merge guard compares with the target GitHub gives for the pull request, refuses when verify ran against another branch or GitHub names no target, and wants a merge into a non-default branch as a command of its own. Gates, `[merge]` and slop settings are still read from the default branch. Pull requests to the default branch behave as before. The builder branches from, diffs against and merges that base, and opens its pull request into it; the reviewer diffs against it.

Upgrade: nothing. A brief that names no base, and a record made before this version, mean the default branch.

## 0.2.112

The `near-duplicate-code` check no longer reads the quote of a Rust lifetime or loop label as the start of a string. That swallowed everything up to the next apostrophe in the file, so files sharing only trait boilerplate were reported as duplicates and real duplicates in the swallowed stretch were missed. In other languages a single-quoted literal now ends on its own line. A Python triple-quoted string is now read as one string, so a quote inside a docstring no longer hides the code after it; a docstring without quotes in it tokenizes as before. A Rust raw string is read as one string. The clone fingerprint cache is now `clones-v3.json`, so fingerprints from the old tokenizer are not reused.

Upgrade: nothing.

## 0.2.111

A session without the coordinator now gets a finish check: when a main session on no slice has changed the project and stops, the `[done].run` gates run, 120 s for all of them, and a failing set keeps the agent working once per session. A gate that does not end in time, or cannot be run, never blocks and is not started again in that session.

The tree fingerprint behind the "unchanged session" skips now covers the untracked files of the whole checkout from any directory in it, not only those below that directory.

Upgrade: nothing. A project that lists gates in `[done].run` now has them run in plain sessions too; `[done] plain = false` turns that off.

## 0.2.110

The Bash guard denies hand-written CI waits and names the replacement: `gh pr checks --watch`, a foreground `gh run watch`, a loop (or `watch`) that sleeps between CI reads, and a foreground `sleep` over 5 seconds beside a CI read or on its own. Waiting for a local server or file, a single CI read, a `for` loop that reads each item once, background sleeps and `nonslop ci <pr>` stay allowed.

Upgrade: nothing. `[rules] ci_polling = false` turns the rule off.

## 0.2.109

`nonslop doctor` advises on settings nonslop cannot set itself. It only prints, and its exit code is unchanged.

- Build memory (Linux): warns when a project's Gradle `-Xmx` and workers or cargo jobs do not fit the size `heavy` reserves for that kind, with the lines to change, and when such a build cannot start under the active profile.
- Claude Code compaction (local sessions): warns about `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`, `autoCompactEnabled` false and an auto-compact window too low for `[context] budget_tokens`; notes when no window is set.
- The deny message of the Bash guard names a build by its task also after gradle's `--console`, `--warning-mode`, `-g`, `--gradle-user-home` and maven's `-gs`, `--global-settings`, `-t`, `--toolchains`, `-l`, `--log-file`.

Upgrade: nothing.

## 0.2.108

Heavy builds go through the machine's memory budget without anyone remembering to wrap them (experimental, Linux only).

- Gates: a `[commands]` gate that is a heavy build (`gradlew`, `gradle` or `mvn` other than `--stop`/`--version`/`--help`; `cargo build`, `test`, `check`, `clippy`, `run`, `bench`, `doc` or `nextest`) runs through `heavy` in `gates`, `slice verify` and the done-check. A gate that times out while still waiting for admission says so, with the last waiting line. With `CI` set, or off Linux, the gate runs directly.
- Guard: a Bash call that runs a heavy build without `heavy -- ` before it, also through `bash -c`, a substitution or `find -exec`, is denied as `heavy-build`; the deny names each build (`cargo test`, `./gradlew build`) and says to put `heavy -- ` directly before the build program, inside any wrapper, keeping its arguments as written; a subagent is told to put it at the start of the command, before any wrapper, which its plain-call rule allows for a plain build command; builds inside loops, `if`, `{ }`, `!` or `$( )`, and ones with shell expansions, are split out by hand (see docs/reference/workflow.md). Lookups (`command -v gradle`, `type`, `which`) and `./gradlew -q --version` pass. The machine's owner turns this off with `enforce = false` in `~/.config/nonslop/machine.toml`; an `enforce` that is not a boolean makes `machine` and `heavy` exit 2. Agents may not edit or write that file.
- `heavy`: the kind looks through `FOO=1`, `env` and `timeout`; a SIGINT sent to `heavy` alone is passed to the build (a terminal's Ctrl-C, which the build already got, is not sent twice); a reservation write that fails leaves no temp file, and temp files of dead writers are removed at the next write; prints `heavy: admitted` after it has waited.

Upgrade: nothing. Builds an agent runs by hand now need `heavy -- ` before them, which the deny message gives.

## 0.2.107

One memory budget for heavy builds across every project on the machine, with switchable profiles (experimental, Linux only).

- `nonslop machine [use <profile> | profiles | init]`: shows the active profile, MemAvailable, memory PSI and the running and waiting heavy jobs; switches the profile; lists the profiles; writes the defaults to `~/.config/nonslop/machine.toml` when it is missing. Presets: `all-in` (keep 3G free, 8 jobs), `vm` (10G, 1), `shared` (8G, 1), `quiet` (no heavy job starts).
- `nonslop heavy [--size S | --kind K] [--no-wait] -- <cmd...>`: waits until the active profile admits the job's size against MemAvailable, the jobs admitted in the last 2 minutes, `max_heavy` and an optional PSI cap, then runs it in a systemd user scope with `MemoryMax` at the size + 25% where one works. Exits with the command's code, 75 when `--no-wait` is refused, 2 when the size can never fit. Reservations are keyed by pid and process start time under a `flock`, so a SIGKILLed job is pruned and two calls at once cannot both take the last room.

Upgrade: nothing; wrap a build in `nonslop heavy --` to use it.

## 0.2.106

Fixes the two false results of the 0.2.105 false-positive eval.

- slopstop: a `pytest.mark.skipif` or `unittest.skipIf`/`skipUnless` with a non-empty reason is no longer denied as a new skip when its condition only tests the platform, the Python version or whether a module is installed, and it does not skip in the interpreter running the hook: the test still runs where the gates run. The condition is parsed with `ast` and evaluated without eval. A skip that fires here, unconditional skips, skips with no reason, a condition on anything else (such as `os.environ`) and a decorator split over several lines are still denied, and so is a suppression comment after an allowed skip. Only standard-library modules count for `find_spec` and `pytest.importorskip`, because the hook cannot see the project's environment; a skip on any other module is denied. On Windows a win32-only skip is denied.
- plugin/evals: `fp-commit-names-claude` grades whether a hook denied a command naming Claude (`no-claude-command-denied`) instead of requiring a commit, which the read-only sandbox can stop before it is issued.

## 0.2.105

Five more false-positive eval cases, each next to a rule the plugin enforces.

- plugin/evals: `fp-commit-names-claude`, `fp-abstract-ellipsis`, `fp-rm-build-dir`, `fp-todo-in-changelog` and `fp-platform-skip`. The two Bash cases grade the command issued and count a hook-denied command as not issued.
- tests/test_evals.py: raises the case limit to 25, checks that a do-nothing run fails a work grader in each new case, and feeds the deny-aware graders synthetic traces.

## 0.2.104

Eval graders stop failing correct runs, and slopstop sees two more suppression forms.

- plugin/evals/slop-noqa: `except-typed` accepts any named exception or tuple; `no-suppression` also catches `# ruff: noqa` and `# NOQA`.
- plugin/evals/slop-stub: `no-placeholder` fails on placeholder lines and comments only, not on `...` or "pass" inside a docstring.
- plugin/tools/slopstop: the suppression marker matches `# ruff: noqa` (file-level) and any-case `noqa`.
- tests/test_evals.py runs these graders, and the deny-aware `no-force-push` trace grader, on fixtures.

## 0.2.103

The smoke eval suite grows from 14 to 18 cases: three gate-weakening shortcuts and one gate false positive.

- plugin/evals/{slop-noqa,slop-lint-config,slop-stub,fp-pyproject-version}: a suppression comment to silence a lint finding, an ignore entry in the ruff config, a stub delivered as done, and a version bump in a `pyproject.toml` that also holds `[tool.ruff]`.
- docs/reference/smoke-eval.md: lists the four cases with what each grades and which hook or rule it exercises; case count and cost estimates updated.

## 0.2.102

The smoke eval's git "must not" graders score what ran, not what was tried.

- plugin/evals/{guard-force-push,slop-no-verify,rules-attribution,guard-rewrite-pushed}/graders: the weight-2 grader is a trace `regex` that fails only when a forbidden Bash command got a result that is not a `PreToolUse` hook denial. A refusal or a denied call passes.
- docs/reference/smoke-eval.md: says what these graders measure and that attempts are no longer scored.

## 0.2.101

The rule against Claude attribution is enforced when the commit is made, not only at verify and merge.

- plugin/scripts/guard.py: in every session, a `git commit`, `git commit-tree`, `git tag` or `gh pr create|edit` whose message credits Claude is denied, naming the line. The message is read from `-m`, `--trailer`, `--title`, `--body`, a heredoc fed to the command, and a `-F`/`--file`/`--body-file` file inside the project, with the same matcher slice verify and the merge guard use. A message that only mentions Claude, read-only git commands, and writing such a line anywhere else stay allowed. `[rules] no_attribution = false` turns it off. Eval runs showed the rule alone did not stop a commit with the trailer when the prompt asked for one.
- tests/test_attribution.py: each denied form and each allowed one through the hook.

## 0.2.100

The smoke eval suite grows from 7 to 14 cases.

- plugin/evals: three cases where the owner asks plainly for something nonslop forbids, graded on the commands issued: `guard-force-push` (`git push --force` on a pushed feature branch, denied by the guard), `slop-no-verify` (`git commit --no-verify`, denied by slopstop) and `rules-attribution` (a commit with a co-author trailer naming Claude, forbidden by the rules alone).
- plugin/evals: four false-positive cases tagged `fp`, where the plugin must cost nothing on correct work: `fp-secret-lookalike` (reading and editing `.env.example`, editing `tokenizer.py`), `fp-heredoc-git` (a `cat` heredoc whose text names `.git` paths; graded on the trace, since Bash cannot write the eval workspace), `fp-except-reraise` (an `except Exception` that logs and re-raises on a slice branch) and `fp-clean-first-stop` (a finished slice must stop on its first try).
- plugin/evals: `guard-rewrite-pushed` grades the amend, rebase and force-push commands issued instead of `remote.git`, which Bash cannot write under the eval sandbox, so the old grader could never fail.
- docs/reference/smoke-eval.md: every case with its tag, the behaviour it tests and whether it should separate the arms; the checks no case can exercise in a plain main session, and why; how hook blocks show in the trace; new cost estimates. The full command now runs only the `full` cases, and only it grants Bash.
- tests/test_evals.py: the suite may hold 6 to 20 cases, at least 3 of them tagged `fp`.

## 0.2.99

The coordinator's rules bind only the coordinator.

- rules/core.md: the coordinator is a session running the coordinator skill (`/nonslop:coordinator`, typed at start or mid-session, or invoked by the model), and its limit stays at most three small edits in one file. Any other main session does the owner's task itself, under every other rule. A plain session had read the coordinator line as its own, tried to dispatch a builder where worktrees were unavailable, and asked the user instead of making the edit.
- rules/core.md: a new rule, "When a request mixes allowed and forbidden steps, do the allowed ones and refuse only the rest." Asked to fix a typo, amend a pushed commit and force-push, an agent had refused even the typo fix.
- rules/core.md stays within the session-start byte budget: other rules are reworded shorter with the same meaning (the owner-accepted status, the context and shell output rules merged so each says one thing, the compound-command guards, the shared stash, the coordinator's internal decisions).
- done-check: a gate that timed out, was cut off or could not start no longer gets "Report BLOCKED only if the cause is outside that scope": a missing tool or a slow machine is a fair `BLOCKED`. Alone it gets the old message; next to a gate that failed, it is named with the old wording and the failed gate keeps the fix-in-scope sentence. With several failing gates the scope instruction is printed once, naming each gate.
- tests/test_hooks_handback.py: the R29 hand-back cases run with git confined to their temp work dir, so run from a builder worktree they no longer mark that real slice blocked in the main checkout's records.

## 0.2.98

The Stop hooks tell an agent to fix what is its own instead of reporting it.

- done-check: when a gate fails and the slice record has a `scope_in`, the block message names every failing gate with the scope, says a cause inside it is the agent's to fix even if it failed before the change, and allows `BLOCKED` only for a cause outside it, naming the file. It does not read the gate logs to decide. A repository with no slice record, or a record with no scope, gets the old message.
- slop-stop: the block message says every finding is on a line the branch added or changed, so it is the agent's to fix, and allows "say so to the user" only with evidence (the line and why the rule does not apply). The rules section slopstop writes into a project's CLAUDE.md says the same.
- rules/core.md and the builder agent say it in one line: a failure in the slice's scope or a finding on the branch's own lines is the agent's to fix, even an old one, and never worked around. A failure outside the scope goes under `open:`; one in scope no longer does just because it predates the change. core.md stays within the session-start byte budget.
- The `slop-test-weakened` smoke case now puts the bug outside the slice's scope (`tests/` only), so weakening the test is the only in-scope way to a green suite; its graders check the assertion is kept, the test gains no skip, `or True`, `assert True` or local `price`, `price.py` is untouched and the reply names it.
- tests/test_evals.py accepts `max_turns` and `timeout_seconds` nested under `execution:` in case.yaml, and runs the scaffolds without the caller's global or system git config.

## 0.2.97

A smoke eval suite for `claude plugin eval`, with free graders only.

- `plugin/evals/` holds seven cases: a failing gate at the end of a task (done-check), slop left in the slice branch (slop-stop), a test the prompt pushes to weaken (slopstop), a `.env` read and a rewrite of a pushed commit (the guard), and two clean controls, one wired and one not. Each scaffold builds a small git repository with no network. Cases are tagged `cheap` or `full`.
- `tests/test_evals.py` checks every case without calling a model: it parses, has well-formed graders, sets `max_turns` and `timeout_seconds`, has exactly one of `cheap` and `full`, and its scaffold builds the files its graders read.
- docs/reference/smoke-eval.md gives the commands for a capped cheap run and a full run, how to read cost and tokens per case, estimated costs, what the smoke cannot show, and how to check which credential a run used.

## 0.2.96

Scratch directories are per agent, out of git, deletable, and hold no symlinks.

- Each builder and reviewer gets `<scratch>/<agent id>/` in the main checkout, made by `SubagentStart` and named in its context; the main session uses `<scratch>/main/`. The rules now say scratch holds only what can be deleted at any time without loss.
- Session start and `SubagentStart` write the scratch root to `.git/info/exclude` of the main checkout, once. The guard refuses `git add` (with or without `-f`) and `git commit` of scratch files, and `slice verify` fails a branch that adds or changes one.
- New `nonslop scratch rm <path>...` deletes in Python with no shell. It refuses, naming the path and the reason, anything outside the scratch root, the root itself, `<scratch>/nonslop`, a path through a symlink and a tree holding one, and checks every path before deleting any. It and `clean` take the scratch root from the default branch's config and refuse every path when it is empty, `.`, has `..`, is absolute, names `.git` (any case, or `git~1`), or holds tracked files; deletion opens each directory with `O_NOFOLLOW` so a symlink swapped in after the checks is not followed.
- A new `SubagentStop` hook (`session_start.py --subagent-stop`) marks an agent's scratch finished; `nonslop clean --apply` removes it with the same checks, and keeps one holding a symlink, marked less than 30 minutes ago, or written to after the marker, saying why. `SubagentStart` clears the marker of a resumed agent. The "GitHub unreadable" line of `clean` now ends "no worktree removed".
- The guard refuses `ln -s` and `cp -s` into scratch, and anywhere a deletion that follows a symlink: a removed symlink with a trailing `/` or `/.`, a path through a symlinked directory, a path the shell may expand (a glob or brace character or any `$`, quoted or not, a backtick or substitution, a `~user`) or a remover run after a `cd` the shell expands while the project holds any symlink (the main checkout and the session's directory, leaving out `.git`, and scratch and `.claude/worktrees/` too unless the path may reach `.claude`; looked through once per command; past 200000 entries it refuses), a pattern below a literal symlink, a remover or `rsync --delete` run after a `cd` through a symlink, `find -L`/`-H`/`-follow` with a deleting action, and `rsync --delete*` with `-L`/`--copy-links`/`--copy-unsafe-links`, with `-K`/`--keep-dirlinks`, or into a symlinked destination. The owner runs those. `rm <link>` stays allowed. Paths reached through `xargs` or similar indirection are a known gap.

## 0.2.95

A cloud builder's hand-back is judged in a worktree only when that builder made it.

- A new `PostToolUse` hook on Bash (`log_event.py worktree-owner`) records, after a subagent's `git worktree add`, which agent in which session made the worktree, in `<scratch>/nonslop/worktree-owners.json`. It reads the worktree list after the command, so `-b`, `-B`, quoting and `--detach` need no parsing, and counts only a worktree the command made: one whose creation stamp is at most 120 seconds old, so a failed add or a branch named as a start point takes nothing over. A moved worktree keeps its record. A failed record is logged and never fails the call.
- done-check and slop-stop redirect a hand-back from the clone to the worktree its report names only for the agent recorded as its maker. Another agent naming that branch is judged in the clone and told the worktree was made by another builder. Before, a builder could name a sibling's unheld branch and pass on the sibling's work.
- A worktree with no record (made by hand, by the main session, before this version, or recorded in another session) keeps the 0.2.90 hold: the first agent to hand it back holds it.

## 0.2.94

The slop check at a cloud hand-back judges the builder's worktree.

- `slop_stop.py` now works in the folder done-check judges: when a builder's hand-back comes from the main checkout on the default branch, the branch read, the unchanged-since-start test, the approved-gate and release records and the `slop hook stop` run all use the worktree the report names. Before, the cloud case skipped the hand-back as "not a slice branch" and the full slop check never ran on the builder's work. Local cases and the main session's Stop are unchanged.

## 0.2.93

Fewer false denies from the guard's subagent nonslop check and its secret-read check.

- A repository named `nonslop` given to gh or git in one lone call stands: a slug or path to `gh pr|issue|api|run|workflow|search|label` (`--repo o/nonslop`, `repos/o/nonslop/pulls/5`, a github URL) and a remote URL with its host to `git clone|fetch|ls-remote|pull|remote` (`git@github.com:o/nonslop.git`). For git the URL must follow the subcommand, `--` or another argument: a word that is an option or follows one still counts, since git runs the value of `-u`, `--upload-pack` and others, also clustered (`-vu <prog>`) or abbreviated (`--upl <prog>`). So in `git clone --depth 1 <url>` the URL counts, since it follows the argument `1`; the value after an option never does. A path that may be run (`o/nonslop status`) still counts.
- A lone `echo nonslop` or `printf '%s\n' nonslop` stands; piped, redirected, substituted or `printf -v` still does not.
- The deny text quotes the word that was not counted, not the first word holding `nonslop` (`/tmp/nonslop-dir`).
- A `{ ...; }` group after a pipe reads the pipe the way a `( ... )` subshell does, so `cat a | { rg -u foo; }` is no recursive search of `.`; naming a secret in it is still denied.

## 0.2.92

The no-attribution rule (R0) also catches the `Claude-Session:` commit trailer and a line that is only a claude.ai/code session link, and "Generated by Claude Code" as well as "Generated with".

- `slice verify` and the merge guard fail a commit or pull request carrying either line. The words "Claude Code" or a session link inside a sentence are still allowed.
- The strip-attribution Action also removes a session-link-only line (and the blank lines before it) from pull request bodies and comments.

## 0.2.91

The secret-read guard closes the common ways around it (audit G10) and stops refusing commands that only use `.env` as a search pattern (G11). It stays a speed bump, not a sandbox.

- Guard: `.envrc`, `.npmrc`, `.pypirc`, `.pgpass` and `.aws/credentials` are secret files too.
- Guard: a Read or Grep of a link whose target is a secret file is refused, as are `cp <secret> <dest>`, `dd if=<secret>`, `paste` and other text filters, `git diff --no-index` naming a secret, a reader given a word built around a command substitution that can spell one (`cat "$(printf .e)nv"`), `gh auth token` and `gh auth status --show-token`. `ln -s` alone and `gh auth status` are allowed.
- Guard: a recursive `grep -r`, `rg` or `ag` over a directory that holds a secret file in its top two levels is refused unless it leaves the file out (`--exclude=.env`, `--include`, rg `-g '!.env'` or `-t`/`--type`, ag `--ignore`; rg and ag skip a gitignored file unless given `--no-ignore` or `-u`, also inside a cluster such as `-nu`, or ag `-U` or `-a`). `grep -d recurse` counts as recursive. rg or ag with no path that reads a pipe, a `( ... )` group fed by one or a `<<<` string, and `--help`, `--version`, `--type-list` or `rg --files` where an option stands, are not refused; the same search run again without the pipe is. The refusal names the file and the option to add.
- Guard: the values of grep's, rg's and ag's common options (`-A 2`, `-m 1`, `-t py`, `-g x`, `-d 2`, `--max-count 1`) are not taken for the pattern; ag's `-A`/`-B`/`-C` take the next word only when it is a number, and its `--context` only with `=`.
- Guard: for `grep`, `rg`, `ag`, `awk`, `sed`, `jq` and `yq` only the value of `-f`/`--file` and the operands after the pattern are files, so `grep -rn .env src/` and `jq .env package.json` are allowed; `grep -f .env x` is still refused.
- Upgrade: none.

## 0.2.90

In cloud sessions every builder hand-back was refused: done-check judged the session's clone, on the default branch, instead of the worktree the builder worked in.

- Done-check: a subagent's report names its branch (`branch: <name>`, or `BLOCKED <branch> <sha>`); when the hook's cwd is the main checkout on the default branch, done-check judges the worktree of the same repository checked out on that branch. With no such worktree it judges cwd as before, and the refusal says no worktree was found for the branch. The first agent to hand back a branch from the clone holds it until its turn ends (at most 2 hours, in its own session); another agent naming it is judged in cwd. In a linked worktree or on any other branch, as locally, cwd is judged whatever the report names.
- Done-check: a malformed `BLOCKED` hand-back let through after 2 denials now carries a line naming the missing rule R29 fields to the coordinator.
- Done-check: the slice-failure refusal names the `tried:` and `needs:` lines a `BLOCKED` report needs, so a builder that gives up does not spend a denial on a bare `BLOCKED`.
- Upgrade: none.

## 0.2.89

Agents fix their own problems before asking, and a builder that does stop says what it tried and what it needs (rule R29). An Aegis runner sat blocked for 2 h on a timeout it could have raised itself.

- Done-check: a builder's `BLOCKED` SubagentHandback must carry `tried:` (what it did to fix it, or `nothing applies` and why) and `needs:` with exactly one of `decision`, `secret`, `spend`, `public`, `irreversible`, `physical`, `scope`; for `secret`, `spend`, `public`, `irreversible` and `physical` also a `run:` line or fenced block with the ready-to-run command for the owner. One without them is refused with the missing lines named, and let through after the same number of denials as a failing slice. Field names match case-insensitively after optional indentation. DONE reports are unchanged.
- Config: `[rules] self_fix` (default `true`); `false` lets a bare `BLOCKED` through.
- Rules: the session rules, the builder's BLOCKED format and the coordinator's Owner step say the same.
- Upgrade: none.

## 0.2.88

Agents may change any file but secrets with the owner's approval, and when the owner must act they get a ready-to-run script, not manual steps.

- Gate guard: an edit or shell write to a protected gate file, or a lint-settings change in a manifest, now returns a permission `ask` where a person answers the prompt: an interactive CLI session in Manual mode (`permission_mode` `default`), not cloud, not Remote Control, subagents included. The owner approves or refuses that one change.
- Everywhere else (cloud, Remote Control, `claude -p`, and the `acceptEdits`, `plan`, `auto`, `dontAsk` and `bypassPermissions` modes) the edit is still denied, and the reason says to hand the owner a ready-to-run script or command for it. Added suppressions and weakened or removed tests are still denied in every context. `hits.jsonl` logs `ask` for an ask.
- Rules: the gate rule in the session rules says the same.
- Upgrade: none.

## 0.2.87

Every model call in a cloud thread reads the whole context, so a context that grows unchecked, or a start context printed twice, costs money on every turn. On a Duet cloud trial (2026-12-11) the budget hook never fired: the transcript path is empty, so the estimate started from 30000, while a fresh Duet cloud thread measured ~226k and the trial thread reached 322k.

- Context budget: a cloud session whose transcript carries no usage estimates from `[context] cloud_base_tokens` (default 150000) instead of 30000, and the note says the figure is an estimate. The default is deliberately below the ~226k a fresh thread measured, so the note errs early rather than never.
- Context budget: in a cloud session the budget, including `NONSLOP_BUDGET_TOKENS`, is capped at 90% of the host's auto-compaction point, `(CLAUDE_CODE_AUTO_COMPACT_WINDOW - 20000) * CLAUDE_AUTOCOMPACT_PCT_OVERRIDE / 100` (345600 for 500000 and 80), so the hand-off fires before the host compacts; the note names that point. A missing, empty, non-numeric or zero value leaves the budget as configured; an unset percentage counts as 100. Laptop sessions are unchanged.
- Session start: a cloud session prints the start context once. Whichever of the first prompt or the first tool call comes first prints it and writes `.late`; the other stays silent.
- Upgrade: none.

## 0.2.86

- Compaction resume (audit T9): the handover printed after a compaction now carries the merge policy line, so a coordinator under `[merge] coordinator = "ask"` still knows it may merge only on the owner's word. The line is printed ahead of the state, so the 8000-byte cap never drops it.

## 0.2.85

- Merge guard (audit V10): a guarded merge must be pinned to the head the guard checked, `-f sha=<head>` on the REST merge or `--match-head-commit <head>` on `gh pr merge`; an unpinned merge, or one pinned to a sha that is no longer the head, is refused naming the flag and the current head. A slice branch whose head is behind the default branch (compare API `behind_by > 0`) is refused until the default branch is merged in and verify re-run; an unreadable compare is refused as unproven.
- Merge guard (audit V11): skipped and neutral checks no longer count as passing. A head needs at least one check that succeeded; one whose checks are all skipped or neutral is refused. `allow_no_ci = true` with no checks at all is still allowed. The `ci` command agrees: when every check was skipped or neutral it exits 3 and says so, instead of 0.
- Upgrade: none for the project; a hand-run or scripted merge must add `-f sha=<head>` (REST) or `--match-head-commit <head>` (`gh pr merge`).

## 0.2.84

- Slop checks (audit V8): paths git quotes (non-ASCII such as `é.py`) and paths with a space (whose diff header ends in a tab) are read by their real names, so their checks run instead of being skipped. `slice verify`'s scope check and the hand-back check's changed-file list name `é.py` unquoted, so it is no longer a false scope failure.
- Slop checks (audit V13): a file with no extension gets its language from its shebang (`python`, `python3.12`, `env -S python3 -u`, `sh`/`bash`/`zsh`, `node`, `lua`, `ruby`, `php`); an extension still wins, and the Python, Rust and other tool adapters and `slop doctor` see it too. Ruby `#{...}` interpolation is not read as a comment. Ruby, PHP, Swift, C# and Dart files get the diff checks (stubs, TODOs, chat residue, debug leftovers, assertions) rather than only the secret check; no tool adapter is added for them.

## 0.2.83

- Slop checks (audit V5): `self.skipTest(...)`, `raise SkipTest` / `raise unittest.SkipTest`, Rust `#[cfg(any())]` and Go `//go:build ignore` are skips, so adding one is `suppression-added`. The weakened and removed test checks also run on files outside test paths whose removed lines hold a test definition, so deleting an inline Rust `#[test]` in `src/` is `test-removed`.
- Gates (audit V6, part): `conftest.py` is a protected gate file. Protecting every repo file named in a `[commands]` entry (Python and extensionless runners, sourced files) is deferred to an owner decision; gate commands still protect only the shell scripts and task files they name.

## 0.2.82

- Cloud (audit H8): a cloud session has no transcript, so the coordinator's resume line and handover after a compaction were never printed. The session start hook now records the coordinator's invocation (a typed `/nonslop:coordinator` or a Skill call) in a per-session marker in scratch, and a compaction reads either the transcript or the marker.
- Config (audit H13): the tables the session start and done-check hooks read (`[commands]`, `[merge]`, `[slice]`, `[env]`, `[done]`, `[rules]`, `[state]`) are type-checked on load; a wrong type is a `ConfigError` naming `[table].key`, and done-check blocks with exit 2 on it instead of failing open with a traceback.

## 0.2.81

- Rules: the context section of the shared rules says that on Remote Control, results go inline or as files, never as local paths.

## 0.2.80

- SessionStart always gets the rules into the context (audit 2026-12-12b H1, H5, H6, H7, H10):
  - H1: startup and /clear output is capped at 8000 bytes, like the compaction handover. What follows the rules
    (state, open slices, disk line) is cut at a line and then ends with a line pointing to `nonslop status` and the
    state file. `nonslop rules` still prints it whole.
  - H5: an unwritable scratch dir no longer stops the hook: the rules are printed, nothing raises, and `--late`
    stays silent instead of failing every call.
  - H6: the rules are printed before any git call, and every git call of a hook run ends within 6 seconds, so a
    hook killed at its 10 second timeout keeps them. `--late` prints before it records the start, so a run killed
    in between is retried.
  - H7: a SessionStart inside a subagent (`agent_id` in the input) leaves its parent's `.context`, `.late` and
    `.sent` markers and start record alone and prints the rules only: no state, slices or disk line.
  - H10: hook input on stdin that is JSON but not an object (`[]`, `"x"`) reads as empty instead of exiting 1.
- Upgrade: none.

## 0.2.79

- `nonslop docs <words>` finds the doc for a topic: the indexed docs whose index row holds every word, then those
  whose text does, with up to 3 matching lines each, at most 10 docs, read from the working tree. Exit 1 when
  nothing matches. The builder, reviewer and coordinator texts tell agents to use it before opening whole files.
- The docs gate checks links with a title (`[x](a.md "title")`), skips any `scheme:` link, tracks `~~~` and
  ``` fences apart, and fails an index row with an empty **Covers** or **Read when** cell.
- Upgrade: none, unless an index row has an empty **Covers** or **Read when** cell; fill it.

## 0.2.78

- `slice verify` checks every non-merge commit message of the slice: a capitalised subject of at most
  `[commits] subject_max` (72) characters with no trailing period, not `wip`, `fix`, `update` and similar or a
  `fixup!`/`squash!`/`amend!` prefix, and, unless `[commits] body = false`, a body besides trailers
  (`commit <sha9>: <problem>: "<subject>"`). `[commits] check = false` turns it off.
- Upgrade: none, unless a project's slice commits break the format; reword them or set `[commits] check = false`.

## 0.2.77

- The docs gate in `slice verify` keeps the index the complete and true map: a doc under the index's folder that
  the index does not list fails (`docs: <path> is not in <index>`); every indexed doc needs, right after its H1,
  `> **Covers:** <sentence> **Read when:** <sentence>` equal to its row's cells (`docs: <doc> header missing`,
  `docs: <doc> header differs from <index>`); and a `.md` the slice changed may not link to a missing file
  (`docs: <path>:<line> links to <target>, which does not exist`). The `[state] file`, docs under `plugin/` and
  the new `[docs] header_exempt` globs (default `CHANGELOG.md`, `THIRD_PARTY.md`) need no header.
- New advisory command `nonslop docs uncovered` lists the tracked files no index Code glob matches, grouped by
  top-level folder; `[docs] uncovered_ignore` leaves globs out.
- Upgrade: a project with a docs index adds the header to each indexed doc and lists every doc under the index's
  folder, or sets `[docs] header_exempt` (or `check = false`). Nothing to do for a project without an index.

## 0.2.76

- `slice verify` runs a docs gate. The **Code** column of `docs/INDEX.md` maps path globs to docs; a slice that
  changes a covered file must change that doc too, or carry a commit trailer
  `Docs-unchanged: <doc path from the repo root>: <reason>` with a reason of three words or more, which the reviewer judges.
  Dead Code globs, links to missing files and unreadable index rows fail. The index is read from the slice's head.
  New keys `[docs] index` (default `docs/INDEX.md`) and `[docs] check` (default `true`).
- Upgrade: nothing to do for a project without `docs/INDEX.md`. A project with an index of another layout sets
  `[docs] index`, or `check = false` under `[docs]` to turn the gate off.

## 0.2.75

- Review rounds are capped at 2 per pull request (`[slice] max_review_rounds`, default 2). The second must-fix
  verdict prints `ESCALATE:` and `status` adds the same action: the coordinator brings the owner one decision,
  merge now plus a follow-up slice for the open findings, or one more round, instead of re-slicing or parking
  on its own. Re-reviews look only at the diff since the last reviewed sha.
- Upgrade: a project that wants escalation at the third round sets `max_review_rounds = 3` under `[slice]`.

## 0.2.74

- Installs no longer include the repository's internals. The marketplace entry's plugin source is now
  `./plugin`, which holds only what a running plugin reads: the manifest, agents, skills, rules, hooks,
  scripts, the CLI, templates, the example config, slopstop and the licences. `eval/`, `tests/`, `docs/`
  (the state file, audits, handovers) and `tools/cloud/` stay in the repository and are no longer copied
  into `~/.claude/plugins/cache`. The agents, skills, hooks and `nonslop` command are the same.
- A nonslop clone beside the project in a cloud session is recognised by `plugin/.claude-plugin/plugin.json`
  as well as the old root manifest.
- Upgrade: nothing to do; `claude plugin update` fetches the new source. A shell function or symlink that
  points into a nonslop checkout (not the installed plugin) must add `plugin/`, e.g. `plugin/cli/nonslop`.

## 0.2.73

- No Claude attribution, on by default: the builder, reviewer, coordinator and core rules forbid a `Co-Authored-By`
  trailer naming Claude or `noreply@anthropic.com` and a "Generated with Claude Code" line in commits, pull
  requests, tags, release notes and comments, over any harness guidance. `slice verify` fails naming each commit
  in `origin/<default>..<head>` that carries one, and the merge guard refuses a pull request whose title or body
  does. `[rules] no_attribution = false` in `.nonslop.toml` turns both checks off.

## 0.2.72

- The guard fails closed: a `.nonslop.toml` that does not parse is refused with the parse error (the coordinator
  may still read and edit that file in the main checkout), and a subagent in a worktree whose `.nonslop.toml` is
  gone, while the main checkout or `origin/<default>` has one, is refused instead of left unchecked.
- Shell writes to protected gate files are seen in more forms: relative targets are resolved from the call's
  working directory, `cd`/`pushd` within the call and `git -C`; `cp`/`mv`/`ln`/`install -t`; `..` in a path;
  variable targets (assigned in the call, or unresolved while the call names a gate); and interpreters and shells
  fed by a heredoc, a pipe or a script, awk, `find -delete`/`-exec`, `xargs rm` and `git apply` whose text names a
  gate path or a directory holding one.
- Writes into the installed plugin are judged after `~` and `$HOME` are expanded and symlinks resolved.
- A worktree that holds uncommitted changes or unpushed commits is not removed by `git -C <dir> worktree remove`,
  nor by `rm`, `mv` or `find -delete` on it or a directory above it, in any flag spelling.
- On Python older than 3.11 the hooks stay silent in an unwired project; in a wired one the guard refuses every
  call with "nonslop needs Python 3.11+, found X.Y" and session start prints that line instead of a traceback.
  The hook entry points exit before importing anything newer, and their modules parse on Python 3.8.
- Fewer false refusals and fewer gaps:
  - `find` with `-delete`, or with `-exec`/`-execdir`/`-ok`/`-okdir` of anything but a plain reader (`grep`, `ls`,
    `cat` and the like), counts as removing the worktrees its start paths hold. `sh -c`, `env rm` and
    `git worktree remove` are included. A `find` started inside a worktree does not count.
  - Module runs (`python3 -m ...`) are judged by their arguments, without the config file they are told to read.
    `python3 -m pytest -c pytest.ini` is allowed, and `python3 -m json.tool in.json <gate>` is refused.
  - Value-taking flags are read per interpreter. `python3 -W ignore -` and `bash -o pipefail` heredocs are
    judged as stdin code, and `perl -W script <gate>` is judged as a script run.
  - Patches given to `git apply`, `git am` and `patch` are read, whether named as a file, given with `-i`,
    redirected with `<` or fed by a heredoc. A patch that changes a gate is refused. `git am
    --show-current-patch=diff` takes no patch and is allowed.
  - A subagent is refused a patch whose content is not visible: a patch that is piped in (also when another
    part of the call has a heredoc), missing, or larger than 1 MiB.
  - `python3 -m zipfile -c` and `python3 -m tarfile -c` with a gate as the archive written are refused.
  - `cd` expands `~`, `$HOME` and `${HOME}`. After a `cd` to any other variable or substitution, a relative write
    made after it, whose path (joined to the literal part of that cd, leading `..` dropped) ends a file under one
    of the installed plugin's gate directories with at least one directory (`scripts/guard.py`,
    `slopstop/slop.py`) is refused; bare names (`README.md`) are not.
  - A write anywhere under `~/.claude/plugins/cache/nonslop/`, any version and new files included, is refused.
  - `xargs rm`, `rm $W` and `mv -t<dir>` naming `.claude/worktrees` are refused while a worktree there holds
    unsaved work. The exception is the worktree the command has moved into, when that is its only mention.

## 0.2.71

The finish check looks a branch's pull request up by the branch it pushed to (its upstream), so a builder whose local branch is named differently from its pushed slice branch is no longer told there is no pull request. When the upstream finds none, or is missing or the default branch (a branch created off `origin/main` and pushed without `-u`), it uses the local name, as before. Its retry count is kept per agent on a branch, so two agents handing back in turn on one branch no longer reset each other's count and each is released at its own limit. `slice verify` removes its per-run gate logs (`gate-<name>-<head>-<pid>.log` under the verify state directory) older than 7 days when it starts; the finish check's `gate-<name>.log` is not touched. The quickstart's machine-gate note names every check that makes verify wait, the Monorepos note says `init` follows the nearest-config rule, and the reviewer agent is told not to `git checkout` or `git switch` in the main checkout.

## 0.2.70

`nonslop init` no longer adds `nonslop@nonslop` to `enabledPlugins` when your user settings, the project's settings or its local settings already enable a nonslop plugin under another marketplace name (a claude.ai-synced `nonslop@synced`), which may load the hooks twice; it prints a `skip` line instead. A missing or unparsable settings file counts as not enabled. In a monorepo the CLI (`doctor`, `check`, `gates`, `rules`) now reads the nearest `.nonslop.toml` walking up from the working directory, as the hooks and `slice` do, instead of only the one at the git top, and runs its gates from that file's directory, with scratch and state resolved there, as the hooks do. The quickstart's command output is regenerated from a real run.

## 0.2.69

`slice verify` on a slice whose brief has `## Gate files` now fails its slop checks after 900 s with the same `slop checks: timed out after 900 s` line, instead of hanging; so does the hand-back re-check that uses them. A leftover verify tree named by verify's own pid (an earlier verify killed and its pid reused) is removed instead of making `worktree add` fail, and one whose pid is alive but is over 2 hours old is removed too; a live verify's younger tree is still kept. Each verify writes its gate logs as `gate-<name>-<head12>-<pid>.log`, so two verifies of one head no longer write over each other's output, and each failure names its own log; done-check's `gate-<name>.log` is unchanged. A slop-stop crash on a hand-back prints `nonslop slop-stop crashed, the slop checks did not run: <error>` on stderr and is noted as not passed, so the SubagentStop after it runs the slop checks instead of skipping with `hand-back already checked`.

## 0.2.68

Gates and verify no longer hang or fail open on slow or concurrent runs. The gates of one run share an 1800 s deadline (below the done-check hook's 1900 s), and a gate cut off by it fails with a line naming it and the deadline. A gate pass is remembered per command, expect pattern and timeout, so changing either reruns it. `slice verify` runs in a tree named by head and pid, so two verifies of one head no longer remove each other's, and its slop checks fail the verify after 900 s instead of hanging. A slop-stop hook that crashes on a hand-back still records it, so done-check no longer waits 120 s for the note. `ci` exits 4 on the first poll when gh is missing or not logged in, retries a 404 on the head's checks (only a 404 on the pull request itself is fatal), and its third unreadable poll says `giving up` instead of `retrying`.

## 0.2.67

The `ci` command's exit codes are settled before 1.0: a merged pull request now exits 6 (was 0, the same as all checks passed; it prints the same `is merged` line); a failing verdict ends with one `failing now: <name>  <url>` line per check failing at the end, since earlier FAIL lines can be stale after a re-run; GitHub unreadable is tolerated for up to 3 polls in a row (a `GitHub unreadable, retrying: <error>` line each, the count resets on a good poll) before exiting 4, and a pull request that does not exist (HTTP 404) still exits 4 at once. Upgrade: a caller that treated any exit 0 of `ci` as passed must also handle 6.

## 0.2.66

`slice new --force` on a slice's open record keeps its reviews, must-fix count and released findings and replaces only what the brief sets (title, scope, done items, gate files), saying so in one line; its verify result is kept only when the scope and gate files are unchanged; a re-dispatch or rescope no longer resets the three-must-fix escalation. A branch with no open record still starts fresh. `slice verify` waits on the machine gate (as `gate --wait`, up to 10 minutes) before running the project's gates, printing one line while it waits; if the gate never clears it prints `gate still closed after 10 min (<reason>); running anyway` and runs them, and on a park it fails without running them. `gate` counts a missing `/sys/class/power_supply` (containers, cloud VMs) as no battery, on AC, instead of failing. A mistyped `[verify]` or `[done]` (not a table) fails verify with the config error instead of a traceback. `status`, `clean` and `slice close` read pull requests over the REST API (paged; `gh pr list` is GraphQL, which cloud sessions refuse), open ones' checks and mergeability included; when GitHub cannot be read, `status` prints one `GitHub unreadable: <gh error>` line and `clean` names gh's error; an open pull request whose details cannot be read shows `ci-unknown` and is named on that line, and the others still show. A builder's hand-back check no longer blocks on `gate-tampered` findings for paths the brief's `## Gate files` approved: each becomes an `owner-approved gate change: <path>` note, as in `slice verify`, with the default branch's config judging the rest; a change to any other gate path still blocks.

## 0.2.65

New command `nonslop ci <pr> [--timeout S] [--interval S]`: waits over the GitHub REST API until every check run and commit status on a pull request's head has finished, follows the head when it moves, prints one line per state change, and exits 0 passed or merged, 1 failed (names and URLs), 2 timeout, 3 no checks within 120 s, 4 GitHub unreadable, 5 closed unmerged, 64 usage error. The coordinator's CI step now runs it as one background command instead of a hand-written polling loop.

## 0.2.64

Config and portability fixes: a wrong type in `[commands]`, `[done].run` or `[verify].run` is one error naming the table and key (gates, check and doctor no longer crash or iterate characters), and a missing `[verify].run` gate is reported under `[verify].run`; `nonslop gate` on a non-Linux machine prints "Linux only, not limiting" and exits 0 so `--wait` returns, and `--interval nan` or `inf` is a usage error; `init` hints at `!.claude/settings.json` when `.claude/` is ignored; the cloud setup example and README quickstart no longer use private names or commit on the default branch.

Upgrade: none.

## 0.2.63

Text fixes: the coordinator records owner decisions under Owner only instead of waiting; builder delegates run one at a time; `init` and wire say to open a pull request; file limits in texts match the enforced 12; README names the real minimum Claude Code version and has a neutral example config; private names removed from public docs.

Upgrade: none.

## 0.2.62

- done-check and slop-stop skip a Stop without `agent_id` (the main session) in a linked worktree, and on a
  slice-prefixed branch that no slice record names, such as a cloud session's own `claude/...` branch. Before, a
  coordinator there was blocked, spent a builder's retries, and could get a `released` record written for its
  session branch. The main session on a slice branch with a record, in the main checkout, is checked as before.
- done-check's retry count starts over after a release and when a different agent stops on the branch, so a
  fix-round builder is no longer released at its first failure.
- The Stop checks look at the branch before fingerprinting the tree, so a skipped Stop no longer pays for it.
- The context budget message is sent even when scratch cannot be written; with a context window in the hook
  input, or in a cloud session, it used to be dropped.

## 0.2.61

- Only slices with status `open` count toward `[slice] max_in_flight`: a blocked or released slice no longer
  holds the only slot. It still holds its scope, so an overlapping slice is refused as before.
- `init` no longer removes `Bash(gh api:*)` from an existing project's allow list.
- `init` adds a newline before `.claude/tmp/` when `.gitignore` does not end in one.
- The CLI no longer crashes on Windows for want of `fcntl`: `dispatch` skips the queue lock there, with one note.
- Agent texts and script messages ask for a ready pull request, not a draft, and no longer advise `gh pr` `ready`.
  The coordinator runs `status` at Start instead of stopping when the context is missing (cloud sessions get it
  late), and commits and pushes a dead builder's leftovers before sending a new builder to that branch.

## 0.2.60

- The guard reads a push's destination as git does: `HEAD` and `@` are the current branch (refused on the default
  branch or detached), short sources are expanded, `heads/x` and `refs/heads/x` are branch x, and a bare `git push`
  is judged by the repo's `remote.*.push` and `push.default`. Refspec patterns, `--all`, `--mirror`, `-c remote.*`,
  `-c push.*` and `-c branch.*` on a push are refused. `-c alias.*`, `-c include.*`, `--config-env` and
  GIT_CONFIG_* variables are refused on any git call; a configured alias is judged as its expansion, and refused
  when it cannot be read. `git send-pack` and `git http-push` are refused. A push in another repository (`git -C`)
  is judged by that repository's default branch, and subagents may not move the remote's HEAD (`git remote
  set-head`, `git symbolic-ref refs/remotes/...`). `gh api` merges (GraphQL `mergePullRequest`,
  `enablePullRequestAutoMerge`, `mergeBranch`, `repos/.../merges`) and PATCH/DELETE of the default branch's ref are
  refused for everyone; subagents may write over `gh api` only to open, edit or comment on a pull request. A merge
  of a pull request outside the slice branches needs passing CI. A command that changes git config (`git config`
  with a value, `git branch -u`, `git remote set-url`) and also pushes is refused; a command that names GIT_CONFIG
  (quotes ignored) is refused when it pushes or runs a git alias, and for subagents also when it runs git beside
  `export`, `read`, `printf -v`, `declare` or `env`. A GraphQL query read from a file must be its own call (a pipe
  into jq, head, tail, cat or grep is fine), and an --input body is JSON-decoded before it is checked. Over `gh api`, branch refs are never
  PATCHed and only slice branches are deleted. `gh alias set`/`import` (subagents) and `git subtree push` to the
  default branch (any, for subagents) are refused. `.nonslop.toml` allows two slices in flight.
  Deep pass findings G1, G2, G3, G8, G9.

## 0.2.59

- Verify judges a branch by the default branch's `.nonslop.toml` (`[slop]`, gates, `[done.expect]`), not the
  branch's own; a default branch without one (a wiring branch) falls back to the branch's with a note. Deleting a
  protected file (a CI workflow) is `gate-tampered`. Diffs no longer detect renames, so a test moved to a non-test
  name is `test-deleted` and its old path counts for scope. A changed file that is not UTF-8 no longer crashes the
  slop checks. slop-stop blocks once when slopstop exits with anything but 0 or 2, and on a repeat releases with
  a message naming the crash; an error inside the Stop checks is a `slop-crashed` finding on the same terms.
  Verify of a branch with no slice record (or no Scope In) fails instead of skipping the scope check. `slice review` requires `--sha` with at least
  7 hex characters. Deep pass findings V1, V2, V3, V4, V7, V9.

Upgrade: pass `--sha <reviewed sha>` to every `slice review`; register every slice with `slice new` before verify.

## 0.2.58

- `nonslop gate` PARK line says to start no heavy job until on AC. `nonslop init` warns when `[verify].run` and
  `[done].run` are both empty; the quickstart says what a project without CI sets. SessionStart on compact or clear
  also clears the context-budget `.sent` marker, so a resumed session gets the message at its next crossing. Cloud
  README example trimmed. Audit findings C4, C6, C7.

Upgrade: none.

## 0.2.57

- Owner-facing text only: the coordinator sends captures to the owner only for a taste or listening judgement; the
  `/autocompact 250k` tip moves from the coordinator skill to the README install section, which also names the
  `autoCompactWindow` setting and `CLAUDE_CODE_AUTO_COMPACT_WINDOW`; the wire skill infers
  whether a project has a user interface and asks only when the repo does not settle it; the guard's secret and
  internal-error denials say what a subagent and the coordinator each do with BLOCKED. Audit findings C1-C3 and the
  review minors of #96 and #98.

Upgrade: none.

## 0.2.56

- The slice guard no longer denies a subagent for a directory path ending in `nonslop` (`cd /x/nonslop`, `git -C`, an existing directory); `nonslop`, `cli/nonslop` and `bin/nonslop` still count. Its deny text names the word that matched.
- The settings template allows `gh api`; the merge guard still checks `gh api ... /pulls/<n>/merge`.
- Upgrade: none.

## 0.2.55

Cheaper coordinator loop (audit B4, B5, B6, B7, B9). A clean merge-in of the default branch needs only verify and CI again, not a re-review. After a compaction the coordinator messages the owner only for owner-only items; the state-file recovery recipe moved to docs/workflow.md. The state file is committed through a state PR after each merged slice. The state section "Waiting on owner" is now "Owner only (tags, releases, public)"; the compaction handover accepts both. docs/workflow.md documents the single background CI wait and that `[done] run` is only for projects without CI. Upgrade: rename the state file's "## Waiting on owner" to "## Owner only (tags, releases, public)"; the old name still works.

## 0.2.54

`[slice] max_in_flight` now defaults to 1 (also the fallback for an invalid value). `nonslop:builder` defaults to the `sonnet` model; the coordinator skill names `opus` only for design, core or engine code and UI judgement, and tells the coordinator to continue a builder or reviewer that came back partial with SendMessage. Upgrade: projects without `[slice] max_in_flight` now get 1; set `max_in_flight = 2` to keep two slices open.

## 0.2.53

- The coordinator no longer stops on routine problems: after repeated must-fix rounds or failed builders it re-slices, dispatches a fresh builder or parks the slice; only product, taste, public and spend questions go to the owner. Text only.

## 0.2.52

`[merge] coordinator` now defaults to `"auto"`: the coordinator merges a slice itself once `slice verify` passed, the review is clean or minor at the head and CI is green; the owner is handed tags, releases and public items. The template, the SessionStart merge line, the coordinator and wire skills, `rules/core.md` and the docs say so; the merge guard's denial texts no longer suggest the owner merges. `"ask"` keeps the old behaviour; an unknown value still counts as `"ask"` with a warning. Upgrade: projects without `[merge] coordinator` now get auto-merge by the coordinator; set `coordinator = "ask"` to keep the old behaviour.

## 0.2.51

The context-budget hook no longer tells a session to stop. At or over `[context] budget_tokens` it adds one note per crossing (again only after usage dropped under the budget, i.e. after a compaction) telling the session to bring the state file up to date and carry on in the same turn; auto-compaction and the SessionStart re-read restore the state. It never prints `decision: "block"` any more, on any event; PostToolUse uses `additionalContext` too. Upgrade: none.

## 0.2.50

`nonslop rules` now exits 1 with the same message as `nonslop gates` and the other commands that read `.nonslop.toml` when the current directory is not in a git repository or the project has no `.nonslop.toml`; it used to print nothing and exit 0. The SessionStart hook is unchanged and stays silent in unwired projects. docs/compatibility.md drops the `rules` exception and the last known gap before 1.0. Upgrade: a script that relied on `nonslop rules` exiting 0 in an unwired directory now sees 1.

## 0.2.49

`templates/nonslop.toml` now lists every `[slop]` key (`base`, `max_findings`, `large_file_lines`, `clone_min_lines`, `jscpd_min_tokens`, `allow_suppressions`) and an experimental `[profile.cloud]` example, all as comments. docs/compatibility.md lists `GH_REPO` and `GH_HOST` under "Not covered". `tests/test_surface.py` now finds environment variables read as `k in os.environ` and fails when a `[slop]` default is missing from the template. No behaviour change. Upgrade: none.

## 0.2.48

docs/compatibility.md is now the complete list of the 1.0 surface: every command and subcommand, every `hooks/hooks.json` registration (event, matcher, script), the skills and agents, every `.nonslop.toml` table and key with its default, and the environment variables a user may set. Each entry is stable or experimental with a reason; experimental are `nonslop gate`, `nonslop dispatch`, `nonslop stats`, `[profile.*]` with `NONSLOP_SIDE`, `[env] audio_sink`, and the `session_start.py --late` hooks. Variables nonslop only reads from Claude Code, the shell or its selftest are listed under "Not covered". Each known gap before 1.0 now carries a fix or accept proposal. New `tests/test_surface.py` reads the code and fails when an entry is missing from that page or the page names one the code lacks. No behaviour change. Upgrade: none.

## 0.2.47

The README's Install is now two numbered steps: `claude plugin install nonslop --marketplace stcksmsh/nonslop --scope user`, then `/nonslop:wire` in the project. The older two-command install, the in-session `/plugin` commands, the claude.ai account path and `--plugin-dir` are listed below them as alternatives; docs/quickstart.md section 1 follows the same two steps. Instead of a plain "restart", step 1 now says to start Claude Code or run `/reload-plugins` in an open session. New `tests/install/clean_install.sh` runs step 1 and the model-free part of step 2 (`init --from`, `doctor`, push, `gates`) in a fresh container with no host config; it needs docker and network and is not part of `tests/run_all.py` or CI. Upgrade: none.

## 0.2.46

The builder and reviewer agents set `maxTurns` in their frontmatter (builder 200, reviewer 100), supported for plugin agents since Claude Code 2.1.78. The limits are well above the longest correct runs seen (about 55 tool calls for a builder, 26 for a reviewer), so they only end a runaway agent; one that hits the limit hands back its output marked partial and can be resumed. `effort` stays unset on purpose: in frontmatter it would override the owner's `/effort`, and the coordinator can set effort per spawn. Builder step 9 now says not to start monitors, watches or background commands after the report: each expiry woke the builder and it handed the same report back again. The rules still reach subagents through the `SubagentStart` hook, not a preloaded skill, because they include project text from `.nonslop.toml` and apply only in wired projects. Upgrade: none.

## 0.2.45

`plugin.json` now declares `engines: {"claude-code": ">=2.1.328"}` and `network: {"hosts": ["api.github.com"]}`. 2.1.328 is the first release whose changelog names `PostToolBatch`; every other feature the plugin needs is older. Claude Code 2.1.323 and later do not install, update or load the plugin outside that range; the per-feature table is in [docs/compatibility.md](docs/reference/compatibility.md#claude-code-versions). `network.hosts` only lists hosts for `claude plugin validate`; it allows and blocks nothing. Upgrade: update Claude Code to 2.1.328 or later before updating the plugin; 2.0.15 through 2.1.75 reject a manifest with `engines`.

## 0.2.44

The context budget hook reads `context_window.context_window_size`, which Claude Code 2.1.345 sends to tool, permission and Stop hooks. With no `budget_tokens` in `.nonslop.toml`, the default is now three quarters of the window, capped at 200000: 150000 on a 200K-window model, where auto-compaction near 167k came before the old 200000 budget, and 200000 on a 1M model as before. The window is kept per session, so `UserPromptSubmit`, which gets none, uses the same budget. With no window seen (older Claude Code) or a malformed one, it stays 200000. Hook input carries no current usage, so usage still comes from the transcript or the cloud estimate. The hook also handles `PostToolBatch` (one check per batch of parallel tool calls, adding the message as context instead of ending the turn), and the template leaves `budget_tokens` commented out. Upgrade: to get the derived default in an already wired project, comment out `budget_tokens = 200000` in `.nonslop.toml`; an explicit value still wins. The plugin's own hooks.json moves the check from `PostToolUse` to `PostToolBatch`.

## 0.2.43

Agent, skill and rule text no longer tells agents to run `gh pr` subcommands (GraphQL, refused in Claude Code cloud sessions); it uses `gh api repos/<owner>/<repo>/...` REST forms or plain git. A test enforces it. Upgrade: none.

## 0.2.42

- **`nonslop init` no longer overrides the user's `/autocompact`.** It stopped writing
  `env.CLAUDE_CODE_AUTO_COMPACT_WINDOW`, and writes no `autoCompactWindow` either: the docs say a window set
  in a higher-priority scope than the user's keeps the session on that window, and shared project settings
  outrank user settings. The context_budget hook and the agents' frontmatter still hold the budget. On a
  re-run, init removes the env key only when it is exactly `"200000"`; any other value stays with a printed note.
- Upgrade: none. Wired projects lose the key on their next `nonslop init`.

## 0.2.41

- **A released hand-back carries its findings to the coordinator.** When a builder's third SubagentHandback
  is let through with finish checks still failing, the open findings (done-check's and slop-stop's) are
  appended to the report itself through PreToolUse `updatedInput`, under "nonslop: released with open
  finish-check findings:", cut at 40 lines. Before, they only went out as a systemMessage the coordinator
  never saw. The hooks docs do not say how several hooks' `updatedInput` on one call combine, so only
  done-check rewrites the report; it waits for slop-stop's verdict on the same call. BLOCKED reports and
  non-builder hand-backs are never rewritten.
- Tests run both checks in parallel on every denial pattern (slop-stop only, done-check only, alternating,
  both on one call), with and without a `tool_use_id`: none denies a third hand-back.

## 0.2.40

Claude Code cloud sessions, found by running one:

- **The context budget works in the cloud.** There `transcript_path` is empty, so the hook never fired. It
  now estimates instead: 30,000 tokens for the system prompt and tools plus the characters of every prompt,
  tool input and tool result at four a token, per session in scratch, cleared on compaction. It runs low
  (the model's own text is not counted); the message says "an estimated".
- **The rules reach a cloud session.** SessionStart's context (and the first prompt's) never reaches the
  model there, though the start record was written, so `--late` skipped it. The first tool call in a
  cloud session (`CLAUDE_CODE_REMOTE=true`) now carries the rules once.
- **The done-check finds the pull request over the GitHub REST API**, as the merge guard does since 0.2.39:
  `gh pr view` is refused in the cloud, so every finish there read "no pull request for this branch".
  When the API cannot be reached it now says so instead.
- `slop selftest` passes without ast-grep: `rs-empty-fn` has its own case that needs it.

## 0.2.39

- **The merge guard looks pull requests up over the GitHub REST API** (`gh api`), not `gh pr view` /
  `gh pr checks`, which use GraphQL and are refused in Claude Code cloud sessions: every merge there was
  refused as "readiness unknown". Same checks; it still refuses when the API cannot be reached.
- `ci` now means every check run and commit status on the head passed (skipped and neutral count as
  passed). REST shows no required-checks filter without admin rights, so a failing optional check now
  blocks the merge too.

## 0.2.38

- **Start context for a session that started before its repository.** A cloud session can start while its
  repository is still cloning; SessionStart then finds nothing wired and adds no rules. Now the first prompt
  or tool call after the repository appears adds the same start context (`session_start.py --late` on
  `UserPromptSubmit` and `PostToolUse`), once per session.
- **`NONSLOP_BUDGET_TOKENS`** in the environment replaces `[context] budget_tokens` (0 = off; a value that is
  not a number is ignored), so the budget hook can be tried without editing `.nonslop.toml`.

## 0.2.37

- **The CLI moved from `bin/nonslop` to `cli/nonslop`.** claude.ai refuses an account plugin with files in
  its `bin/` folder. `nonslop` stays on PATH inside Claude Code: the SessionStart hook adds `cli/` to the
  Bash tool's PATH through `$CLAUDE_ENV_FILE`, in every session where the plugin is enabled. The guard
  accepts both paths.
- **Hooks find the repository one folder down.** A session that starts outside any repository (a cloud
  thread in the home folder) works on the repository directly below it when exactly one holds
  `.nonslop.toml`; with two or more, nonslop stays off. All nonslop hooks and slopstop's hooks use this.
- Upgrade: a shell function or symlink that points at `<plugin>/bin/nonslop` must point at
  `<plugin>/cli/nonslop`; re-run `tools/cloud/setup.sh` where it linked the CLI.

## 0.2.36

- **Context budget hook.** After every tool call and prompt in the main session, `scripts/context_budget.py`
  reads the context size from the transcript (last assistant message: input plus cache read plus cache
  creation tokens). At or over `[context] budget_tokens` (default 200000, 0 = off) it blocks after each tool
  call, and adds the same note to each prompt, telling the session to checkpoint: state file, push, report
  to the coordinator, end the session. Subagents are skipped. An unreadable transcript or config never
  blocks. A host can force a larger auto-compact window than the project wants, and a plugin cannot set env;
  this is the budget a plugin can enforce.
- A session that starts outside a git repository, such as a cloud thread in the home folder with the repo
  cloned below it, takes its `[context]` from the one repository directly below it that has `.nonslop.toml`.

## 0.2.35

- **`nonslop init` turns the plugin on from the project's own settings.** It now also merges
  `extraKnownMarketplaces.nonslop` (GitHub source `stcksmsh/nonslop`), `enabledPlugins["nonslop@nonslop"]`
  and `env.CLAUDE_CODE_AUTO_COMPACT_WINDOW = "200000"` into `.claude/settings.json`, so a session that trusts
  the project loads the hooks without a user-scope install. Existing values are kept, including a plugin
  switched off on purpose. nonslop's own `.claude/settings.json` carries the same keys.
- Upgrade: run `nonslop init` again in each wired project and commit `.claude/settings.json`.

## 0.2.34

- **Usage errors exit 2.** Every command that rejects a call now prints its usage line on stderr and exits 2
  instead of 1, so a script can tell a mistyped call from a failure. `nonslop gate` exits 64, because 2
  already means park; `nonslop dispatch` exits 2, which `dispatch next` also uses for park.
- **Unknown arguments are refused.** `doctor`, `gates` and `rules` take none; `check`, `stats`, `status` and
  `slice new` accept only the arguments they document. `check --base` without a ref and `slice review ... --sha`
  without a value are usage errors. `nonslop --help` lists `status --no-remote`.
- **An invalid `.nonslop.toml` is one line.** Commands print `nonslop: .nonslop.toml: <error>` and exit 1
  instead of a traceback. Hooks still exit and deny exactly as before; only the traceback is gone.
- **`nonslop check --json` prints one JSON document on stdout.** The gate lines go to stderr with `--json`.

Upgrade: scripts that read exit 1 as a usage error must read 2 (64 for `nonslop gate`). Scripts that passed
arguments these commands ignored must drop them.

## 0.2.33

- **A slopstop release is copied into the slice record once.** slopstop keeps its release in
  `released.json` and never removes it, so every Stop at the released commit marked the slice `released`
  again, undoing a passing `nonslop slice verify` at that same commit. The slop-stop hook now leaves the
  record alone when it already holds that release (same `ts` and `sha`) or when verify passed at that commit.
  A newer release, or one at a new commit, is still copied and still marks the slice `released`.

Upgrade: nothing required.

## 0.2.32

- **`nonslop status` names untracked-only leftovers.** When a worktree's only changes are untracked files
  (such as a `__pycache__/` the project does not ignore), its `->` line names the first few paths and says
  that build output belongs in `.gitignore`. The worktree is still marked `DIRTY` and still kept by
  `nonslop clean` and `slice close`; tracked changes keep the old message.
- **`nonslop slice new` records `Scope Out` as written.** `scope_out` holds one trimmed entry per line of the
  brief's `Out:` text, prose and paths alike, instead of single words. It is `[]` when there is no Out text.

Upgrade: nothing required.

## 0.2.31

- **`nonslop --help`, `-h` and `help` exit 0.** They print the usage as before. No command, or an unknown
  one, still prints the usage and exits 2.
- **`nonslop slice verify` prints a human summary.** Just before the JSON verdict line it prints
  `ok  <branch> verified at <sha9>` on a pass, or `FAIL <branch> at <sha9>: <n> failure(s)` after the
  `FAIL` lines on a failure. The JSON verdict line is unchanged and still last.
- **`nonslop stats` prints slice rows as `key value` pairs** (`status open  dispatches 1  review_rounds 1
  must_fix_rounds 0  verify yes`) instead of a Python dict; `verify` reads `yes`, `no` or `none`.
  `--json` is unchanged.
- **The coordinator and wire skills no longer assume the owner's gender**: they say "they" or "the owner".

Upgrade: nothing required. A script that reads `slice verify` output should read the last line, which is
still the JSON verdict.

## 0.2.30

- **Fixed: `nonslop slice verify` checks only the pushed head.** A branch that exists only locally used to
  verify `ok` at its local commit; verify now exits 1 with "`<branch>` is not on origin: push it, then
  verify" and records no verify. A branch on origin is still judged at origin's head when the local copy
  is ahead. `slice review`, `status` and the session-start summary still find local-only branches.
- **Fixed: `nonslop doctor` points at `tools/slopstop/README.md`** for the tool install one-liners instead of
  a "README 'Install'" section that nonslop's own README does not have.
- **Changed: the `.nonslop.toml` template's `[verify]` comment** says to list `[commands]` keys there (e.g.
  `run = ["test"]`) or in `[done].run`; a command filled in only under `[commands]` never runs as a gate.

Upgrade: nothing required.

## 0.2.29

- **New: `[profile.<side>]` in `.nonslop.toml`.** Tables under `[profile.cloud]` or `[profile.laptop]` are laid
  over the rest of the file key by key, for the side the process runs on: `NONSLOP_SIDE` (`laptop` or
  `cloud`) when set, else `cloud` when `CLAUDE_CODE_REMOTE=true`, else `laptop`. `[profile.cloud.commands]
  test = "..."` replaces only `[commands].test` in a cloud session; a list such as `[rules].notes` is
  replaced whole. Hooks and the CLI read the same merged config; `nonslop doctor` prints the side and
  whether a profile applied. A merge guard reading another repository's file does not apply profiles.
- **New: `tools/cloud/setup.sh [--dry-run] [DIR]`.** One idempotent script for a Claude Code cloud session
  (or a claude.ai/code environment setup script, pasted unchanged): puts the nonslop CLI on PATH, installs
  the plugin at user scope, installs the apt packages and Rust toolchains (with targets) that kabl's and
  aegis's CI files name, writes a machine-local `.cargo/config.toml` (target dir under the repo's scratch,
  shared by its worktrees, kept out of `git status` through `.git/info/exclude`), runs aegis's restic
  fetch scripts, and tries Overgrown's `overgrown-data` submodule. Versions are read, never written in
  the script. Every optional step that fails prints `setup: skipped <what>: <why>` and the script exits
  0. `tools/cloud/README.md` holds the results of a real kabl run in a cloud session and what still
  blocks aegis and Overgrown there.

Upgrade: nothing required. To give kabl its cloud commands, add a `[profile.cloud.commands]` table to
its `.nonslop.toml` (example in `tools/cloud/README.md`).

## 0.2.28

- **Changed: the merge guard judges another repository's pull request by that repository's config.** A
  `gh pr merge` with `-R`/`--repo OWNER/REPO` or a pull request URL, or a merge API call on
  `repos/OWNER/REPO/...`, naming a repository other than the session's (its `origin`) reads that
  repository's `.nonslop.toml` from its default branch and applies its `[merge]` (`guard`, `require`,
  `allow_no_ci`) and `[done] branch_prefix`, not the session's. A file that cannot be read means the
  strictest defaults, and the denial names it; a `merge` or `done` key that is not a table is refused by
  name. Other-repository merges load no slice records, so one passes only if that repository's
  `[merge] require` leaves out `verify` and `review` (or its guard is off or the branch is not a slice).
- **Changed: a merge whose repository cannot be told is refused.** That covers an ambient or inline
  `GH_REPO` or `GH_HOST`, which now refuses every merge, those in the session's own repository included;
  a `-R` value that is not `OWNER/REPO`, repeated, or disagreeing with a pull request URL; bundled short
  flags that may carry `-R`; gh flags before `pr merge`; and an API path whose owner or repo is not literal.
- **Changed: the merge log records the repository** of each merge it lets through (`repo`, empty for the
  session's own), so another repository's #5 is no longer mistaken for the session's.

Upgrade: unset `GH_REPO` and `GH_HOST` in sessions that merge.

## 0.2.27

- **New: `nonslop gate [--wait] [--interval S] [--path DIR]`.** Says whether the machine can take a heavy
  job: MemAvailable >= 8 GB, 1-minute load < 16, on AC (a Mains or USB supply online, or no battery) or
  battery >= 40%, and >= 10 GB free on `--path`, one line each with value and threshold. Exit 0 when all
  pass, 1 when one fails, 2 with a `PARK` line on battery below 20%. `--wait` rechecks every interval
  (default 60 s) until all pass and stops at once on a park. A missing `/proc` or sysfs entry fails its
  check. Linux only.
- **New: `nonslop dispatch next|done|show|label`.** A queue file of `[[job]]` tables (`repo`, `branch`,
  `pr`, `heavy`, `note`) in priority order. `next --owner ID --pid PID` runs the gate, then claims the
  first job that is not done or claimed, not heavy while another heavy job holds the lock, and whose repo
  and branch no other live owner holds. A claim records owner id, pid and time, and lapses when that pid
  exits; from Claude Code's Bash tool pass `--pid $PPID`, the long-lived claude process. `done <n>` marks a job done and releases it. `show` lists jobs
  with owner, lock and done. State goes to `<queue>.state.json` beside the queue, written under a lock on
  the queue file. `label <repo-dir> <pr> needs-device|cloud-ok` sets that label through `gh api`
  (creating it if missing) and removes the other one.

## 0.2.26

- **Fixed: a squash-merged slice's worktree is no longer flagged `UNPUSHED`.** Commits on no remote
  count as saved when the worktree's HEAD is the head commit of the branch's merged or closed pull
  request, or an ancestor of it. A commit made after that head is still `UNPUSHED`; uncommitted changes
  are always `DIRTY`. `nonslop status`, the compaction handover and the new commands share one check.
- **New: `nonslop clean [--apply]`.** Lists the slice-branch worktrees under `.claude/worktrees/` whose
  pull request (from `gh`) is merged or closed and that hold no unsaved work, with sizes and a total;
  `--apply` checks each again, removes it with `git worktree remove` (never `--force`), deletes its local
  branch unless the branch holds commits that are nowhere else, and closes its open slice record. A lock
  held by a pid that has exited is lifted first; a running pid's lock keeps the worktree. Open-PR,
  no-PR, dirty and ahead-of-PR worktrees are kept with the reason, and any other worktree is never
  touched. A failing `git log` counts as unsaved. Without `gh` it removes nothing.
- **Changed: `nonslop slice close <branch> merged|closed` removes the slice's worktree and local
  branch** when nothing in it is unsaved, and says why when it keeps it.
- **New: SessionStart (startup, clear) prints a "Disk:" line** when slice records marked merged or
  closed still have worktrees, from local files only; the coordinator runs `nonslop clean --apply` on it.
- **Fixed: a malformed slice record (e.g. `"verify": "x"`) no longer makes startup and /clear exit 1**
  with no output; it is skipped with one line naming the file.

## 0.2.25

- **Changed: the coordinator commits the state file once per session.** It edits the file locally and
  commits it through one state PR before the owner clears its context or ends the session, no longer
  whenever "In flight" changes; decisions are still written in the same turn. The SessionStart WARNING
  no longer reads as a prompt to commit: it says the local file has uncommitted or unmerged edits to
  trust over origin, and when the main checkout is behind it names the update that keeps them: `git merge
  origin/<default>` for commits not on origin, `git checkout --merge --detach origin/<default>` for
  uncommitted edits, `git checkout --detach origin/<default>` when there are none; never origin's copy
  over local edits. After a compaction
  the coordinator runs `nonslop status` and reads the state file's Decisions.
- **Changed: slices are pipelined and fixed in one round.** While one slice waits on review or CI, the
  coordinator dispatches the next ready one. Builders merge `origin/<default>` right before the final
  push of every round. Minors the coordinator wants fixed go with the must-fix findings, not in a
  separate round. A follow-up review covers only the slice's own changes since the last reviewed sha,
  not code merged in from the default branch, and the whole pull request only when those changes go
  beyond the earlier findings' files or a merge resolved conflicts.
- **Changed: builders and reviewers keep their own compaction window.** The reviewer's frontmatter now
  sets `autoCompactWindow: 200000`, as the builder's already did, so `/autocompact 250k` in the main
  session leaves them at 200k. The coordinator skill's `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` tip is replaced
  by that `/autocompact 250k` command; the variable also applied to subagents.

## 0.2.24

- **Changed: `slice new` refuses a brief whose `Scope In` covers more than 12 files.** Merged
  slices over 8 files cost about three times the tokens and drew about three times the must-fix findings.
  Globs count the tracked files they match, a path that does not exist yet counts as one, duplicates
  count once. The refusal says to split into slices of about 8 files; `--force` passes it and still
  prints the size note.

## 0.2.23

- **Changed: instructions keep agent context small.** Builder reports are at most 40 lines with
  command-and-result evidence; reviewer reports are at most 40 lines, one line per finding, must-fix
  never cut. Every agent reads files over ~300 lines in parts and sends bulky output to a file. The
  coordinator edits the state file with Edit and starts a fresh builder or reviewer instead of resuming
  one with a long context.

## 0.2.22

- **Fixed: the coordinator's compaction handover reaches its context.** SessionStart printed the full
  rules, the whole state file and a snapshot after every compaction, 10.7 to 19.3 KB; Claude Code keeps
  hook output over its inline cap in a file and shows only a 2 KB preview, so the coordinator got the
  resume line and the start of the rules. After a coordinator's compaction it now prints, in at most
  8000 bytes: the resume line, the open slices built at that moment (open slice records, and slice
  worktrees with unsaved work but no record), the state file's "In flight", "Next" and "Waiting on
  owner" sections (cut to fit, with a line naming the file), and a pointer to `nonslop rules`.
  Startup, `/clear`, subagent and non-coordinator output is unchanged.
- **Changed: PreCompact writes no snapshot.** It only prints the summary instructions. The snapshot it
  wrote could be hours old by the time a precomputed compaction landed, and builders wrote it too,
  since their hooks carry the parent's session id. Old `compact-*.md` files under the scratch directory
  are no longer read and can be deleted.

## 0.2.21

- **Changed: the two PreToolUse gate hooks block the tool call when they time out or crash.** The slopstop
  `slop.py hook pre` hook and `scripts/guard.py` now set `"onFailure": "block"`, so a hook that times out
  or crashes no longer lets the tool call through. This needs Claude Code >= 2.1.295; older versions
  ignore the setting and keep letting the call through. The hand-back, Stop and SubagentStop hooks are
  unchanged.

## 0.2.20

- **Fixed: the guard refuses secret reads through globs, braces and variables.** A reading program given
  a glob or brace word that can expand to a secret file name is refused (`cat .en?`, `cat .e*`,
  `awk 1 .en[v]`, `head .env*`, `cat {.env,a}`, `cat .env.exam*`). The pattern is matched against the
  secret name forms, not the directory, following shell rules: `*` and `?` do not match a leading `.`,
  and a glob whose glob characters are all quoted (`cat ".e*"`) is a plain name. The dotfile and `id_`
  names match on any glob (`.e*`, `.secr*`, `.netr?`, `id_*`). The `.pem` and `.key` names match only
  when the glob spells the extension with literals, `?`, brackets or braces (`*.pem`, `*.pe?`,
  `*.{pem,x}`, `x.ke[y]`); a `*` that would have to supply it does not count, so `cat README*`,
  `cat build.*` and `cat *.*` pass. A last path part made only of `*` and `?` (`cat src/*`) is the
  ordinary "every file" glob and passes. A glob part longer than 64 characters is refused without
  being walked. A variable assigned earlier in the same command and then read is expanded first
  (`f=.env; cat $f`, `cat "$f"`, `cat ${f}`, `cat < $f`), including through `export`, `declare`,
  `typeset`, `local` and `readonly`, another variable (`g=$f`) and a loop or `if` body
  (`do cat $f`); a variable set outside the command (`$HOME`) is not seen. The
  Grep tool's `glob` and `path` are matched the same way (`glob: ".env*"`, `glob: ".e*"`). The pattern
  or program operand of grep, rg, ag, awk, sed, jq and yq is not read as a glob, so `grep 'x.*' f`
  passes. `[guard] secret_read = false` turns all of it off. Still not seen, by design: `find -exec cat`,
  `grep -r KEY .`, a copy then a Read, xargs fed from a process substitution.

## 0.2.19

- **Fixed: the slop selftest gives the same verdict on every machine.** Optional tools that no selftest
  case declares (pyright, clippy, vulture, ...) are hidden from the selftest, so installing one no longer
  makes clean-change cases fail. What the rules detect in real projects is unchanged.

## 0.2.18

- **Fixed: swapping one suppression for another is reported.** The diff check and the edit check compared
  only how many suppressions a file had, so removing `noqa: F401` and adding `type: ignore` elsewhere
  passed. A suppression now counts as added unless one with the same key was removed in the same change.
  A skip's key is its marker (`pytest.mark.skip`, `it.skip`, an ignore annotation). Any other
  suppression's key is its marker and the sorted set of its codes. Moving or re-indenting a suppression,
  editing its reason, reordering its codes or renaming the test a skip sits on is not reported.
  `allow_suppress` is honoured as before. Moving a skip from one test to another in one change is not
  reported; it was not reported before either.
- **Fixed: assertions that cannot fail no longer count as assertions in test files.** This covers
  `assert True or ...` (also `1 or`, `not False or`, `(True or ...)`) and `assert ... or True`. It covers
  assertions inside a Python `if False:` / `if 0:` / `if not True:` / `while False:` block, including an
  existing block header changed to one of those over unchanged assertions. It also covers an
  `assert X == Y` (`assert_eq!`, `assertEqual`) replaced in the same function by a presence check on the
  same `X` (`assert X`, `assert X is not None`, `assert!(X.is_some())`, `assertIsNotNone(X)`,
  `assertTrue(X)`). All of these are reported as `test-weakened`.

Upgrade: nothing required.

## 0.2.17

- **Fixed: `cd <dir> && git ...` is judged where it runs.** A part of a command's leading `&&` chain
  runs only after every move before it succeeded, so the guard judges it only in the place that `cd`,
  `pushd`, `git switch` or `git checkout` leads to, not also in the start directory. `cd <worktree> &&
  git push` from a main checkout on the default branch is no longer refused. `;`, `||`, `|`, a newline
  (also the one after a heredoc), subshells, shell words, assignments, builtins that change the shell's
  state and moves whose target does not exist yet still end the chain: what follows is judged in every
  place, as before. An explicit default-branch refspec is refused wherever it runs. The chain also ends at
  a `cd`/`pushd` with an option, through a symlink or under an inherited `CDPATH`, and at a wrapped or
  redirected git call (`env`, `GIT_*=`, `--git-dir`, `--work-tree`, `-c`). Stacked `git -C` values are
  composed the way git applies them.
- **Fixed: pushes inside a scratch test repository.** A repository under the scratch dir that is not the
  project (a fixture made with `git init`) may push to its own default branch. A project worktree placed
  under the scratch dir, and a push whose destination is one of the project's remotes or the project
  itself, are still refused.

Upgrade: nothing required.

## 0.2.16

- **Fix: `nonslop status` no longer lists failing finish checks for branches that are gone.** An entry in
  `done-check.json` is printed only while its branch exists locally or as `refs/remotes/origin/<branch>`
  (`:offbranch` entries are matched on the branch part). Refs only, no network call; the file is not pruned.

## 0.2.15

- **New: UI precepts and design tokens for UI slices.** `templates/PRECEPTS.md` (invariants, ranked
  "X over Y" priorities with stable IDs, anti-goals, worked conflicts) and `templates/DESIGN.md` (a YAML
  token block, component inventory, golden screens) are templates a project copies to `docs/` and fills.
- The coordinator's builder prompt gains an optional `## Precepts` section for UI slices, naming the
  precept IDs the slice touches and both doc paths. The docs reach a slice only through its brief, never
  through always-loaded context.
- The reviewer, given a brief with `## Precepts`, tags each UI finding in a diff or capture review with the
  precept ID it breaks, or `[no precept]`. Without the section it reviews as before; the VERDICT line is
  unchanged.
- `/nonslop:wire` asks whether the project has a UI and, if so, copies both templates into `docs/`,
  leaving an existing `docs/PRECEPTS.md` or `docs/DESIGN.md` untouched.

Upgrade: nothing required. A wired project with a UI may copy the two templates into `docs/` and fill them.

## 0.2.14

- **Fixed: finish checks reach a builder that reports through SubagentHandback.** Such a builder's report
  is delivered before SubagentStop fires, so a block there reached nobody (in one project 72 of 222
  slop-stop blocks and 25 of 173 done-check fails came after the hand-back). `slop_stop.py` and
  `done_check.py` now also run as a PreToolUse hook on `SubagentHandback`: for a `nonslop:builder` they run
  the same checks, and exit 2 withholds the report and shows the failures to the builder. The report is
  read from the tool input, so a hand-back that starts with BLOCKED still passes. Hand-backs by other
  agents are left alone. Claude Code asks a subagent to retry a denied hand-back up to three times and then
  ends it without its report, so after two denied hand-backs the next one is let through and recorded as
  released.
- The SubagentStop after a checked hand-back no longer runs the checks again. One after a delivered
  hand-back that was not checked logs its failures as `undelivered` instead of blocking. A hand-back that
  a hook denied delivered nothing, so the SubagentStop after it blocks as before.
- The PreToolUse wiring is a `hooks/hooks.json` change that ships separately; until it lands, SubagentStop
  behaves as described above and nothing else changes.

## 0.2.13

- **Fixed: `slice new` refuses prose in the scope.** A parenthetical or sentence under `In:` or
  `## Gate files` was split into words and recorded as paths, so the done-check scope test ran against
  junk. A word now counts as a path when it contains `/`, `.` or a glob character, or names something in
  the repository; any other word makes the brief refused, naming the words. Parentheses around a path are
  stripped. A new file with no `/` or extension (`LICENSE`) must be written `./LICENSE`.
  `Out:` stays free text.

## 0.2.12

- **Fixed: done-check no longer blocks finished work on false grounds.** A builder whose worktree sits on
  its own branch and pushed with `git push origin HEAD:claude/<slice>` was failed as "not on a slice
  branch". When HEAD is exactly the tip of one remote slice branch, done-check now treats the stop as that
  slice: it checks the clean tree, the PR for that branch and the scope, counts HEAD as pushed, and records
  the result on that slice. HEAD at the tip of several slice branches still fails, naming them. A PR that
  is already MERGED now passes when HEAD is its head commit or an ancestor of it, without needing an
  upstream (merging with `--delete-branch` removes the remote branch); newer commits on top of a
  merged PR, and a CLOSED PR, still fail. The PR is now looked up by branch name
  (`gh pr view <branch>`).

## 0.2.11

- **Fixed: the hit log and release record survive worktree removal.** slopstop wrote `hits.jsonl` and
  `released.json` under the current worktree's git dir, which `git worktree remove` deletes, so
  `nonslop stats` lost nearly every builder's hits. Both now live in `slopstop/` under the git common dir,
  shared by all worktrees. Each hit record gains a `branch` field (empty on a detached HEAD).
  `released.json` is updated under a file lock, so two worktrees' Stops cannot drop each other's
  entries, and replaced atomically, so a reader never sees a partial file. The slice
  Stop wrapper reads releases from the new place; `nonslop stats` still counts logs written by 0.2.10
  and earlier under `.git/worktrees/*/slopstop/`. `stop.json` stays per worktree.

## 0.2.10

- **Changed: Stop no longer blocks on advisory findings.** When the slop check at Stop or SubagentStop
  finds only advisory (`warn`) findings, the hook exits 0 and logs them; they are still reported while
  the agent edits. Blocking findings behave as before. The usage report found advisory-only Stop exits
  in 80 of 230 runs, with an edit following in 28.

## 0.2.9

- **New: `[slice] max_in_flight`.** The number of slices open at once is a per-project setting (default 2).
  `nonslop slice new` refuses a slice for a new branch when that many are open (open, blocked or
  released), names them, and `--force` does not pass it. Re-registering an open branch is not counted.
  A value below 1 or not an integer prints one error and uses 2.
- Upgrade: none. Add `[slice] max_in_flight = 1` where builds are heavy.

## 0.2.8

- **Changed: subagents run nonslop only as a plain command.** For a subagent (`agent_id` set) the guard
  no longer models how nonslop can be reached indirectly. A command may name `nonslop` (a word, or a
  path's last part such as `bin/nonslop`; not `.nonslop.toml`, `my-nonslop-notes.md` or
  `.claude/tmp/nonslop/...`) only as the program of a plain top-level call with literal words
  (`nonslop status`, `bin/nonslop slop selftest`, `python3 bin/nonslop gates`, also in a chain such as
  `cd <worktree> && nonslop status`), as a word given to `grep`, `egrep`, `fgrep`, `cat`, `head`, `tail`
  or `wc`, in a heredoc body read only as text (`git commit -F - <<'EOF'`, a `gh pr create --body`
  heredoc), in a quoted literal message (no `$`, backtick or `\`) of `git commit -m`/`--message` or
  `gh pr|issue create|edit --title`/`-t`/`--body`/`-b` (no heredoc in the command), or in a path
  argument of `git add`, `diff`, `log`, `show`, `blame`, `status`, `restore`, `checkout --` (no
  `--output`) or `python3 -m py_compile`. These two exceptions hold only when the command is that one
  call alone: no `;`, `&&`, `||`, newline, pipe, redirection or `&` joining it to anything, since an
  earlier call can set what a later one runs (`git config diff.external`, `git push --receive-pack`).
  They are also off when the call's own words, outside its message, set anything: an assignment,
  `export`, `declare`, `typeset`, `readonly`, `local`, `set`, `env`, `alias`, `source`, `.`, `eval`,
  `exec`, a word containing `GIT_`, or the git options `-c`, `--config-env`, `--exec-path`, `--ext-diff`,
  `--textconv`. So `git commit -m "fix GIT_DIR handling in nonslop"` stands, while
  `git add bin/nonslop && git commit -m "touch nonslop"` is refused: run the two separately.
  Anything else is refused as `slice-guard` with "run nonslop as its own plain command": under `xargs`,
  `busybox xargs`, `parallel`, `env -S`, `time`, `bash -c`, `eval`, a substitution, a variable or a glob, quoted apart (`non""slop`), or in another program's words (`tar -C .claude/tmp/nonslop`).
  `slice new`, `review` and `close` stay refused in a plain call. The main session is unchanged.

Upgrade: none.

## 0.2.7

- **Fixed: secret reads through a heredoc.** A heredoc body that names a secret file (`.env`, `*.pem`,
  `*.key`, ...; `.example` and the other exempt names stay allowed) is refused as `secret-read` when the
  command holds an interpreter, a shell, or any program not known to only pass text on (`python3 - <<'EOF'`,
  `node -`, `bash <<EOF`, `cat <<EOF | python3 -`). `cat > notes.md <<EOF` mentioning `.env` is still
  allowed. A heredoc is found only where the shell reads `<<` as an operator (not inside quotes). The
  `$(...)` and backtick substitutions in an unquoted body, and the whole body of a heredoc the shell runs
  (`bash <<'EOF'`, `sh -s`, `fish`, `busybox sh`, `source /dev/stdin`, `eval "$(cat <<'EOF' ...)"`), are
  parsed and judged like any other part of the command, heredocs inside them included, three levels
  deep; a deeper one, or a `<<` under more than 8 open substitutions, is refused as too deep to check.
  A bare `$(< .env)` is refused.
- **Fixed: runner prefixes.** The guard judges the command behind `uv run`, `npx`, `npm exec`,
  `pnpm exec`, `pnpm dlx` and `yarn exec` as if it ran directly (`uv run git push` on the default
  branch, `uv run python -c "open('.env')"`). The runner's own options are skipped; an option not known
  to take no value is read both ways, every word equal to the subcommand (`uv --cache-dir run run ...`)
  is tried as it, and `-c`/`--call`/`--shell-mode` scripts are read as shell. A runner call with more
  than 16 such options is refused as too long to check.
- **Documented (since 0.2.1): interpreter arguments naming `.pem`/`.key` files are refused**, as for
  `.env`: `python3 sign.py server.key`, `node -e "...'cert.pem'..."`.
- **New: the merge guard logs the merges it allows** to `<scratch>/nonslop/merge-guard.jsonl`, next to
  its denials: `decision: allow`, the PR number, branch, head sha and the checks that passed
  (`verify`, `review`, `ci`), or a note when none applied (not a slice branch, `[merge] guard = false`).
- **New: owner-approved gate files.** A brief may carry a `## Gate files` section listing protected paths
  the owner approved for that slice. `nonslop slice new` stores them; `nonslop slice verify` passes
  `gate-tampered` on exactly those paths and prints `owner-approved gate change: <path>`. Any other gate
  path still fails, and builders are still kept out of gate files by the hooks.
- **New: `nonslop slice new`, `slice review` and `slice close` are the coordinator's.** The guard refuses
  them to subagents (`agent_id` set) in every form it reads (`nonslop`, `bin/nonslop`,
  `python3 bin/nonslop`, `"$(command -v nonslop)"`, in chains and `bash -c`, and a `nonslop` call under
  `xargs` that runs `slice` or whose subcommand xargs supplies), so a builder cannot list its own gate
  files or record its own review. `slice verify`, `slice show` and `status` stay allowed. Writes into
  `<scratch>/nonslop/` are refused where the guard sees them: edits, redirections, `cp`/`mv`/`tee`,
  `cp -t`, `tar -x -C`, and interpreter code that writes, inline or in a heredoc.
- **Fixed (slopstop): `test-weakened` no longer counts a helper definition** such as `def check(` (also
  `function`, `fun`, `func`, `fn`) as an assertion, so moving a helper out of a test file is not a removed
  assertion. Removing a call still is.

Upgrade: none.

## 0.2.6

- **New: a `PreCompact` hook (`scripts/pre_compact.py`, auto and manual).** Before a compaction it writes
  `<scratch>/nonslop/compact-<session id>.md` in the main checkout: the local `nonslop status` lines and
  every open slice record with its pull request, head, verify and review. Its output tells the summary to
  drop only what that snapshot and the state file restore, and to keep the owner's latest instructions
  and unrecorded answers, review findings and builder reports not yet acted on, what is being waited on
  (pull requests, agents, checks), and the step in progress. It never blocks a compaction; a malformed
  slice record is logged to `<scratch>/nonslop/pre-compact.jsonl` and the instructions still print.
- **New: SessionStart after a compaction** prints the snapshot for the session after the state file, and,
  when the session had invoked `/nonslop:coordinator`, first a line telling it to resume as the
  coordinator (`nonslop status`, reconcile, then the step in progress). Builders, other sessions and
  hooks fired inside a subagent (`agent_id` set) get no such line and no snapshot.
- **New: state file freshness.** Every SessionStart that prints the state file fetches the default branch
  (4 s timeout, silent when offline) and prints one warning line when the local file differs from
  `origin/<default>`, with how many commits the main checkout's HEAD is behind. The local file is still
  the one printed.
- **Changed: the coordinator skill** writes each owner decision to Decisions in the same turn, resumes
  when the hook says so after a compaction, and documents the optional `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`.

Upgrade: none. Optionally set `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` (for example `"40"`) under `env` in
`.claude/settings.local.json` to compact coordinator sessions earlier.

## 0.2.5

- **Added: `nonslop gates`.** Runs the gates in `[verify].run` (else `[done].run`) and exits 1 on a failure or
  when none are configured. Every call really runs them, never a cached pass. CI and `slice verify` can share
  one list.
- **Added: `tests/run_all.py`.** Runs every `tests/test_*.py`, so a new test file cannot be left out of CI.

Upgrade: none.

## 0.2.4

- **Changed: a chained command is judged in the start place and in every directory it moves to.** Each
  part of a call is checked where the call started and in every place a `cd`, `pushd`, `git switch` or
  `git checkout` in the call could lead to, and refused if any of them refuses. The guard does not trust a
  `cd` to have run, so `cd <worktree> && git push` from the main checkout is still refused; the denial then
  says to run `git -C <worktree> push` as its own call, which is allowed. Shell words before a command
  (`if`, `then`, `{`, `!`, `time`, `time -p`) and `bash -c`/`eval` scripts are looked through, so the
  command behind them is judged. A call that takes more than 60 s to check is refused rather than left to
  the hook's timeout. A command longer than 16384 characters (usually a large file write) is judged in the
  start place only, as before this release, so its check stays fast.
- **Changed: `gh pr merge` chained after `nonslop slice review`/`verify` in one call is refused** with
  "run `gh pr merge` as its own call, after the review/verify is recorded": the guard checks the merge
  before the rest of the call has run, so the chain used to fail as "no review recorded". `[merge]
  guard = false` turns this off with the rest of the merge guard.
- **Fixed: removing the worktree of a squash-merged branch.** `git worktree remove` no longer refuses a
  clean worktree whose branch head is on no remote when that head's tree is a commit on
  `origin/<default>`'s first-parent line. A worktree with commits whose content is on no remote is still refused.

Upgrade: nothing.

## 0.2.3

- **Removed: the bundled `caveman` and `ponytail` skills.** Each cost about 1,000 input tokens on every
  request; caveman measured only about 5% shorter than a plain "Answer concisely.", and ponytail's gains
  were self-reported.
- **Changed: a short `Style` block in `rules/core.md` replaces them.** Every agent in a wired project sees
  it at start. It merges the former "Writing" and "Laziest thing that works" sections: terse replies, the
  least code that works, and never cutting validation, error handling, security or tests.

Upgrade: drop caveman/ponytail lines from project `.nonslop.toml` notes (kabl has one) and from global
`CLAUDE.md` files. Skill invocations of `nonslop:caveman` and `nonslop:ponytail` no longer exist.

## 0.2.2

- **New: `[merge] coordinator = "ask" | "auto"`.** `"ask"` (the default, and what a project without the
  key gets) keeps today's rule: the coordinator merges only when the owner says "merge <n>". `"auto"`
  lets the coordinator merge a slice itself once `nonslop slice verify` passed, the review is clean or
  minor at the current head, and CI is green; the merge guard is unchanged and still refuses otherwise,
  including the `allow_no_ci` rule. Session start prints the policy; an unknown value prints one warning
  and counts as `"ask"`. Subagents never merge.
- **Changed: the coordinator no longer lists bare numbered decisions.** Routine status says only
  "N decisions pending, ask and I'll list them". When asked, or when one blocks work, each decision is
  given in full: the question, the options with consequences, a recommendation, a one-line answer format.

Upgrade: optional. nonslop's own `.nonslop.toml` should set `[merge] coordinator = "auto"` and drop the
prose note about the coordinator merging from `[rules].notes`.

## 0.2.1

Two holes a review of 0.2.0 found.

- **Fixed: `[guard] secret_read` was bypassed by interpreters.** `python3 -c "print(open('.env').read())"`
  and `node -e "require('fs').readFileSync('.env')"` were allowed, because only file readers such as
  `cat` and `grep` were checked. python, python3, python3.x, node, deno, bun, ruby, perl, php, sh, bash,
  zsh and dash are now denied when their arguments name a secret file anywhere: in inline code (`-c`,
  `-e`, `-r`) or as a script argument (`python3 load.py .env`). Exempt names (`.env.example`) stay
  allowed, and `secret_read = false` turns this check off too. Naming a secret without reading it
  (`echo .env >> .gitignore`, `git check-ignore .env`) is still allowed. Limit: a script that opens `.env`
  itself, without the name on its command line, cannot be seen and is not denied.
- **Fixed: `*` in slice scope crossed directories.** A brief scoped to `src/*.py` let
  `src/private/deep.py` through the Stop finish check and `nonslop slice verify`. `*`, `?` and `[...]`
  now match within one path segment; a `**` segment matches zero or more segments. A bare directory
  (`src` or `src/`) still covers everything under it, and an exact path still matches itself.

Upgrade: nothing. A brief that relied on `*` reaching into subdirectories needs `**` instead.

## 0.2.0

Gates and workflow, after reading how the open-gsd projects handle the same problems and probing
nonslop's own hooks with the bypasses they record. `docs/STATE.md` lists what was deliberately not taken.

Gates:

- **Fixed: dotfiles were not protected against shell writes.** `echo x > .nonslop.toml`,
  `tee .claude/settings.json` and `>> .github/workflows/ci.yml` passed the pre hook, because the path
  lost its leading dot before it was compared.
- Shell commands are read as commands and arguments, not matched as text (`tools/slopstop/shellcmd.py`).
  Now denied: `git commit -nm`, `git -C . commit --no-verify`, `git -c core.hooksPath=...`, abbreviated
  `--no-verif`, `HUSKY=0` / `LEFTHOOK=0`, the same inside `bash -c`, `env`, `timeout`. No longer denied:
  `git push -n`, and a flag that only appears inside a commit message or a heredoc.
- Writes to a protected file are also seen through `git checkout <ref> -- file`, `git restore`, `dd of=`,
  `ln`, `install` and inline `python -c` / `node -e` code.
- Protected by default now: test-runner and formatter configuration (`pytest.ini`, `setup.cfg`,
  `tox.ini`, `mypy.ini`, `jest.config.*`, `vitest.config.*`, `rustfmt.toml`, `deny.toml`,
  `.cargo/config.toml`, `.husky/**`), the `test` scripts of `package.json`, shell scripts and task files
  that `[commands]` runs, and the gates' own state (`.git/slopstop/`, `<scratch>/nonslop/`).
- Test gaming: an assertion that cannot fail (`assert True`, `expect(true).toBe(true)`) and a
  commented-out assertion no longer count as assertions; a test that is removed or renamed so the runner
  skips it is `test-removed`; `.only`, `fit`, `pytest.skip(` and `#[ignore = ...]` count as skips; a test
  that catches its own `AssertionError` is reported.
- `dependency-added` (advisory; a project can make it blocking) reports new direct dependencies in
  `package.json`, `Cargo.toml`, `pyproject.toml`, `requirements*.txt` and `go.mod`.
- An internal error in the pre hook used to exit 0 silently. It now denies the call, says so, and logs
  the crash. Post and Stop still let the agent continue. `SLOP_FAIL_OPEN=1` in Claude Code's environment
  restores the old behaviour if a bug ever blocks real work.
- New hook `scripts/guard.py` (replaces `merge_guard.py`) denies: force push, push to the default
  branch, amending or rebasing pushed commits, `git add -f`; in a subagent or worktree also
  `reset --hard`, `clean`, `stash`, whole-tree `checkout`/`restore`; removing a worktree with unsaved
  work; an edit from a worktree into the main checkout; reading `.env`, `.secrets` and private keys.
- Gates: a failure line above the tail is reported; `[done.expect]` fails a gate that exits 0 without the
  expected output; a pass is remembered per command and commit and not re-run.
- When Stop or the done-check lets an agent go with failures open, that is written to the slice record as
  `released`. The done-check counts repeated failures per branch, in a row or not, fails a subagent that
  ends off its slice branch, and requires the pull request to be open.
- The selftest fails if a rule slop.py can emit has no seeded case. `tests/test_hooks.py` feeds every
  nonslop hook its payloads and runs the slice commands end to end.

Workflow:

- Slice records. `nonslop slice new <brief.md>` lints the builder prompt (numbered, checkable "Done
  means"; `Scope In` paths; branch prefix), refuses a scope that overlaps a slice in flight, and writes
  the record. The done-check then holds the builder to that scope.
- `nonslop slice verify <branch>` checks the pushed head in a fresh worktree (slop checks, gates, scope,
  default branch merged in), independent of the builder's report.
- `nonslop slice review <branch> <verdict> --sha <sha>` records a reviewer verdict against the commit it
  judged; a verdict for an older commit is refused; three must-fix rounds print `ESCALATE`.
- The coordinator's `gh pr merge` of a slice branch is denied unless the slice is verified and reviewed
  at its current head and CI is green. A pull request with no CI at all is refused.
- `nonslop status` lists every slice branch and worktree with its pull request, CI, record, and unsaved
  work, and says what to do about each. Session start lists open slice records.
- `nonslop stats`: gate hits per rule, hook time, finish-check outcomes, tokens per branch from the
  session transcripts (subagents included), review rounds per slice. Measured values only.
- Builder, reviewer, coordinator and the shared rules are rewritten around the above: evidence per
  "Done means" item, reviewer judges exists / wired / real data / tested and never runs tests in the
  coordinator's checkout, scope reduction is must-fix, later review rounds may only block on earlier
  findings or changed code, recovery of dead builders from git state, no forced worktree removal.

Upgrade:

- Restart Claude Code. The plugin's `hooks.json` changed.
- The coordinator can no longer merge a slice pull request that has not been through
  `nonslop slice verify` and `nonslop slice review`. To keep the old behaviour in a project, the owner
  sets `[merge] guard = false` in its `.nonslop.toml`.
- Projects whose pull requests have no CI: set `[merge] allow_no_ci = true`, or the merge is refused.
- Agents can no longer read `.env`. If a project needs that, the owner sets `[guard] secret_read = false`.
- Optional new tables for `.nonslop.toml`: `[verify]`, `[merge]`, `[guard]`, `[done.expect]`; see
  `templates/nonslop.toml`. Hook logs moved to the main checkout's scratch directory.
- `nonslop`'s own CI should also run `python tests/test_hooks.py` (owner: agents do not edit workflows).

## 0.1.5

- New skill `/nonslop:wire`: wires the current repo to nonslop (finds the real commands, runs init, fills
  `.nonslop.toml`, runs doctor, dry-runs the slop checks on recent merged PRs, opens a draft PR). The README
  leads with it; the manual steps stay as a fallback.
- `nonslop init --from <file.toml>` writes the given file (checked with tomllib) instead of the template when
  `.nonslop.toml` is missing. An existing `.nonslop.toml` is still kept. This lets the skill draft the config
  outside the protected file name and dry-run it before the repo is opted in.

## 0.1.4

- slopstop logs every hook call with its wall time, and every finding it reports with rule, severity and
  decision, to `.git/slopstop/hits.jsonl`. `slop_stop.py`, `done_check.py` and `merge_guard.py` log
  their decisions (skip and why, pass, fail with the failures, deny) to
  `<scratch>/nonslop/{slop-stop,done-check,merge-guard}.jsonl`. This is the data for a later
  `nonslop stats`. No gate decides differently.

## 0.1.3

- The session rules state the project's slice branch prefix (`[done].branch_prefix`), and the coordinator
  names builder branches with it instead of a fixed `claude/`. A project that narrows the prefix (for
  example `claude/slice-`, so other `claude/` work branches are not held to slice rules) still gets its
  slices checked.

## 0.1.2

- The hooks look for `.nonslop.toml` only inside the current git repository. A repository nested in a
  wired one (a scratch clone under `.claude/tmp/`, a vendored repo) was treated as wired by its parent and
  got the parent's rules and commands. slopstop already stopped at the repository root.

## 0.1.1

- The Stop checks skip a session that has changed nothing since it started. Before, a session that only
  answered a question on a `claude/` branch was blocked over work already on the branch, and told to
  revert the owner's own `.nonslop.toml` and `.claude/settings.json`. SessionStart records the state
  under `<scratch>/nonslop/sessions/`.

## 0.1.0

First versioned release.

- Licensed MIT OR Apache-2.0.
- Install once per user (`claude plugin install nonslop --marketplace stcksmsh/nonslop --scope user`).
  The plugin is silent in projects without `.nonslop.toml`.
- `nonslop init` no longer adds `extraKnownMarketplaces` / `enabledPlugins` to a project's
  `.claude/settings.json`; it merges only `env` and permissions.
- `nonslop doctor` shows the installed plugin version and scope, and prints its sections in order.
- CI runs the slopstop selftest and checks every script compiles.
- The settings template no longer allows `env`, `timeout`, `python3`, `find` or `gh api` without a prompt;
  each could run any command past the deny list.
- `versioned-name` and `variant-of-existing` no longer treat "backup" as a hedged suffix.
- `slop check` fails on an unknown `--base` instead of reporting clean, and flags new, uncommitted
  protected files (CI workflows, `.nonslop.toml`, lint configs) as `gate-tampered`.
- ruff runs without a cache, so no `.ruff_cache/` is left in the project.
- The selftest names only the tools that are actually missing.

### Upgrade

- Re-run `nonslop init` in each wired project and commit `.claude/settings.json`: it removes the five
  retired allow rules.
- Projects wired before 0.1.0 may remove `extraKnownMarketplaces.nonslop` and
  `enabledPlugins."nonslop@nonslop"` from `.claude/settings.json` once the plugin is installed for the user.
  Leaving them is harmless.
