# Changes made to slopstop inside nonslop

This directory is the improved slopstop kit from the kabl evaluation (kabl draft PR #167,
`eval/slopstop/improved/slopstop/`), copied unchanged except for the edits listed here. The history of
the kit before that, including the patch against the original and the notes for its author, is under
`eval/slopstop/`.

Keep this directory self-contained: nothing here imports from the rest of nonslop, so the kit can be
split back out into its own repository.

## 2026-11-21: read settings from `.nonslop.toml`

`slop.py` only:

- New `CONFIG_FILES` and `config_file()`. Settings come from the `[slop]` table of `.nonslop.toml`
  when that file exists, otherwise from `.slop.toml` as before.
- `opted_in()` accepts either file, so hooks are active in any project wired to nonslop.
- `.nonslop.toml` added to `PROTECTED_DEFAULT`, so agents cannot edit their own gate configuration.

`slop init` and `slop install-global` are not used by nonslop (the plugin's `hooks/hooks.json` and
`nonslop init` replace them) and are unchanged.

## 2026-12-06: hermetic selftest

`selftest.py` sets the environment variable `SLOP_ONLY_TOOLS` to the tools some case declares in
`tools=[...]` (plus `jscpd`, which the selftest checks separately), and `slop.have` returns False for
any other tool while the variable is set. The hook subprocesses the selftest starts inherit it, so the
Stop run's slow adapters are restricted too. An installed pyright, clippy or vulture can no longer add
findings to a `deny_all` case, to the cases that import a module the temp repo does not have, or to
the hook cases. Without the variable `have` is unchanged, so detection in real projects is the same.

## Selftest status

25 passed, 1 failed, 13 skipped on a machine without `ast-grep`, both before and after the change
above. The failure is `rust: semantic slop`, which expects the ast-grep rule `rs-empty-fn` and is not
skipped when ast-grep is missing.

2026-12-11: `rs-empty-fn` moved to its own case that needs ast-grep, so the selftest passes on a
machine without it (cloud sessions) and still checks the rule where ast-grep is installed.

2026-11-21, with ast-grep 0.51.3, ruff 0.17.6 and shellcheck 0.11.0 installed: 36 passed, 0 failed,
3 skipped (detekt, biome, cppcheck missing).

## 2026-11-21: selftest names only the missing tools

A skipped case printed every tool it needs, so `SKIP typescript ... (missing ['ast-grep', 'biome'])`
appeared with ast-grep installed. It now lists only the tools that are absent.

## 2026-11-21: fixes from the aegis trial

`slop.py` and `semantic.py`:

- `BAD_NAME` and the `variant-of-existing` suffixes no longer contain `backup`: in a backup app it is the
  domain noun, and all four blocking `versioned-name` findings in the trial were false.
- `collect_diff` exits with git's error when `git diff` fails, instead of returning no changes (an
  unknown `--base` printed `slopstop: clean`).
- Untracked files carry the diff's base, so a new protected file is flagged `gate-tampered`.
- ruff runs with `--no-cache`.

Selftest after these: 38 passed, 0 failed, 3 skipped (detekt, biome, cppcheck missing).

## 2026-11-22: hit log with timing

`slop.py` and `selftest.py`:

- New `log_hits()` appends to `.git/slopstop/hits.jsonl` (next to `stop.json`). Each hook call in an
  opted-in git repository writes one record per finding it reported (`ts, session, event, rule, severity,
  decision, file`) and one record for the call itself (`rule: null, decision, ms`), also when nothing
  fired. `decision` is `deny` or `pass` for pre, `warn` or `pass` for post, `block`, `warn` or `pass` for
  stop. A failed write (`OSError`) is dropped; it never changes the hook's outcome.
- To give each call one exit point to time, the bodies of `hook_pre`, `hook_post` and `hook_stop` moved
  into `pre_verdict`, `post_findings` and `stop_verdict`. Their checks and outputs are unchanged; pre
  denials now carry a rule name (`gate-bypass`, `gate-tampered`, `suppression-added`, `test-weakened`).
- Selftest: a denied pre call logs a finding and a timed call record; a passing post call logs a `pass`
  call record. All three assertions fail on the previous `slop.py`.

Selftest after these: 41 passed, 0 failed, 3 skipped (detekt, biome, cppcheck missing).

## 2026-11-23: commands read as argv, test gaming, crash policy, release marker

New file `shellcmd.py` (stdlib only, imports nothing from nonslop). `slop.py`, `selftest.py`:

- **Bug fix.** `pre_verdict` stripped `./` from a token with `lstrip("./")`, which also removed the
  leading dot of every dotfile, so `.nonslop.toml`, `.slop.toml`, `.claude/settings.json` and
  `.github/workflows/**` were never matched for shell writes. Fixed with `removeprefix("./")`.
- `BASH_BYPASS` and `BASH_WRITE` (regexes over the whole command line) are gone. `bash_verdict` parses the
  command with `shellcmd.parse` into simple commands (quotes, heredoc bodies and comments handled;
  `$(...)`, backticks, `sh -c`, `eval` and runner prefixes unwrapped) and decides per command:
  `bypass_reason` (hook-skipping env vars, `-c core.hooksPath`, `git config core.hooksPath`, `--no-verify`
  and its accepted abbreviations on commit/push/merge/rebase/am/cherry-pick/revert/pull, `-n` clusters on
  commit only, `chmod -x` on hooks) and `write_targets` (redirections, tee/mv/rm/..., destination of
  cp/ln/install, `sed -i`, `perl -i`, `dd of=`, `git checkout|restore|rm|mv`, inline interpreter code that
  writes). A denial names what matched. `git push -n` and flags inside a commit message no longer deny.
- `PROTECTED_DEFAULT` grew: test-runner and formatter configs, `.husky/**`, slopstop's own state files.
  `gate_scripts()` adds the shell scripts and task files named in `.nonslop.toml` `[commands]`.
  `MANIFEST_LINT["package.json"]` also covers `test` scripts.
- Test checks: `real_asserts()` ignores comments and `TAUTOLOGY` matches; new rules `tautological-assert`
  (block), `test-removed` (block, also in the pre hook), `assert-swallowed` (advisory). `SUPPRESS` also
  matches `.only`/`.todo`, `fit`/`fdescribe`, `pytest.skip(`, unprefixed `pytest.mark.skip`, `#[ignore`.
- New rule `dependency-added` (advisory): direct dependencies a manifest gained relative to the base.
- Crash policy: `hook_crashed()`. Pre denies in an opted-in repo and logs `decision: crash`; post and stop
  let the agent continue. `SLOP_FAIL_OPEN=1` disables the deny. The catch lists exception classes
  (`INTERNAL_ERRORS`) instead of `Exception`. A malformed `tool_input` raises instead of passing.
- `record_release()` writes `.git/slopstop/released.json` (branch, commit, findings) when Stop lets an
  agent go after `stop_retries`.
- Selftest: seven new cases, 30 pre-hook command checks (17 deny, 9 allow, 4 test edits), crash-policy
  and release checks, and a completeness check: every rule id `slop.py` or `semantic.py` can emit must be
  wanted by a case (four tool- or size-dependent ids are listed as not seeded). The dotfile, `-nm`,
  `git -C`, `-c core.hooksPath`, `HUSKY=0`, `git push -n`, `assert True` and renamed-test checks all fail
  on the previous `slop.py`.

Selftest after these: 84 passed, 0 failed, 3 skipped (detekt, biome, cppcheck missing).

## 2026-12-03: a helper definition is not an assertion

`slop.py` only:

- New `ASSERT_DEF`. `real_asserts()` blanks a definition head (`def check(`, `function check(`,
  `fun check(`, `func check(`, `fn check(`) before counting `ASSERT` matches, so moving an assertion-named
  helper out of a test file no longer fires `test-weakened`. Its call sites still count.
- Selftest: two new cases. A test file that moves `def check(` out with every call kept is clean (fails on
  the previous `slop.py` with `test-weakened`); one that also drops a `check(...)` call still fires it.

Selftest after these: 86 passed, 0 failed, 3 skipped (detekt, biome, cppcheck missing).

## 2026-12-05: Stop does not block on advisory findings

`stop_verdict` returns 0 when no finding is `block`, resets the strike state and logs the findings as
`warn`, instead of exiting 2 with the advisory list. Advisories still reach the agent from the post hook.
Selftest case: "stop lets advisory-only findings through silently and logs them as warn".

## 2026-12-05: hit log and release record in the common dir

`slop.py` only:

- New `shared_dir()`: `<git common dir>/slopstop/`, falling back to the per-worktree dir when git gives
  no answer. `hits.jsonl` (from `log_hits` and `hook_crashed`) and `released.json` (`record_release`)
  are written there, so they outlive `git worktree remove`. `stop.json` stays per worktree.
- New `append_hits()`: one unbuffered `O_APPEND` write per record line, since several worktrees append
  to the same file. New `current_branch()`; every hit record gains a `branch` field ("" when detached).
- `record_release` holds an exclusive `fcntl.flock` on `released.json.lock` around its read-modify-write,
  so two worktrees' Stops cannot drop each other's branches (no lock where `fcntl` is missing). It writes a
  temporary file, `os.replace`s it and removes the temporary file if that fails, so readers that do not
  lock never see half a file.
- Selftest: four new cases (worktree hits survive removal with their branch; a worktree's release lands
  beside `main`'s; a detached HEAD logs an empty branch; a release waits for a held lock). All four fail on
  the previous `slop.py`.

Selftest after these: 91 passed, 0 failed, 3 skipped (detekt, biome, cppcheck missing).

## 2026-12-06: git -C values compose

- `git_call` composed only the last `-C`; git changes into each in turn, a relative one taken from the
  one before and an absolute one replacing it, and skips an empty one. `Git.directory` is now that
  composed path (`git -C a -C ../b` -> `a/../b`), so a caller checks the directory git really runs in.
- Selftest: one new case (stacked, absolute and empty `-C` values). It fails on the previous `shellcmd.py`.

## 2026-12-06: suppression swaps and assertions that cannot fail

`slop.py`:

- `SUPPRESS` split: the skip and ignore markers (`pytest.mark.skip`/`xfail`, `pytest.skip(`,
  `unittest.skip`, `it`/`describe`/`test`/`context` `.skip`/`.only`/`.todo`, `xit`/`fit`, Java's
  ignore and disabled annotations, `#[ignore]`, `t.Skip`) are now `SKIP_MARK`, and `SUPPRESS` includes it.
- New `suppression_key()` and `new_suppressions()`. A skip's key is its marker alone. Any other
  suppression's key is its marker (with `-next-line`/`-line`/`NEXTLINE`/`BEGIN`/`END` if present) and the
  sorted set of its codes, without spacing. Reasons (`-- why`, trailing words), test names and the code
  the marker sits on are not part of the key. The diff check (`lexical_checks`) and the edit check
  (`pre_verdict`) report the keys that appear more often after the change than before, instead of
  comparing totals. So `noqa: F401` removed and `type: ignore` added is `suppression-added`, and so is
  `noqa: F401` changed to `noqa: E501`. Moving or re-indenting an identical suppression is not reported,
  and neither is editing its reason, reordering its codes or renaming the test a skip sits on.
  `allow_suppress` still exempts a line. Trade-off: moving a skip from one test to another in one change
  is not reported. The count comparison before this change did not report it either.
- `TAUTOLOGY` also matches `assert True or ...`, `assert 1 or ...`, `assert not False or ...`,
  `assert (True or ...)` and `assert ... or True`.
- `DEAD_IF` matches a Python `if`/`elif`/`while` on `False`, `0`, `not True` or `not 1`.
  `real_asserts()` skips the block under it (and code on the same line).
- New `dead_blocks()`: a dead header whose block holds an assertion. In the diff check, an added header of
  that kind is `test-weakened` even when the assertions under it are unchanged context (an existing
  `for`/`with`/`if` changed to `if False:`). The edit check denies an edit that adds one.
- New `assert_subjects()`, `presence_swap()`, `by_function()` and `presence_swap_texts()`. An
  `assert X == Y`, `assert_eq!(X, Y)` or `assertEqual(X, Y)` replaced by `assert X`,
  `assert X is not None`, `assert!(X.is_some())`, `assertIsNotNone(X)` or `assertTrue(X)` on the same `X`
  *in the same function* is `test-weakened`. This applies in both the diff check (old text from the base)
  and the edit check. A comparison dropped in one test and a presence check added in another do not pair.
- Selftest: cases that fail on the previous `slop.py`: `assert True or`, `assert ... or True`,
  `assert (True or ...)`, assertion moved under `if False:` / `while False:` / `if not True:`, an existing
  block header changed to `if False:`, comparison weakened to a presence check (`assert X is not None`,
  `assertIsNotNone`, `assertTrue`), a `noqa` swapped for a `type: ignore`, and a `noqa` code changed. Cases
  that stay quiet: presence check on another value or in another test, `assert x or y` and code after an
  `if False:` block, an identical suppression moved, and a suppression whose reason, code order or skipped
  test was edited. Suppression fixtures carry a `~` inside each marker (`#~ noqa`), removed at run time by
  `unmask()`, because the installed PreToolUse hook refuses literal suppression text in an edit, fixture
  strings included.

Selftest after these: 109 passed, 0 failed, 3 skipped (detekt, biome, cppcheck missing).

## 2026-12-11: doctor names the file with the install one-liners

`slop.py` only: `slop doctor` ended with "see README 'Install' for one-liners", which inside nonslop
reads as nonslop's README, which has no such section. It now names `tools/slopstop/README.md`, whose
"Install" section has them. No rule changed.

## 2026-12-12: verify cannot be switched off or hidden by the branch under check

`slop.py`:

- `load_config()` takes an optional `ref`; `slop check --config-ref REF` reads `.nonslop.toml` as committed
  at `REF` (`git show`) instead of the checkout's, and exits with an error when `REF` has none. Verify passes
  the default branch, so a branch cannot disable the checks that judge it.
- A deleted protected file (a CI workflow, a lint config) is `gate-tampered`; the deleted-file branch of
  `lexical_checks()` returned before the protection check.
- `collect_diff()` runs `git diff --no-renames` instead of `-M`: a pure rename has no `---`/`+++` lines, so
  `git mv tests/test_m.py tests/m_disabled.txt` was not `test-deleted`.
- `sh()` decodes output with `errors="replace"`: one non-UTF-8 byte in a diff raised `UnicodeDecodeError`.
- `stop_verdict()` turns an error while collecting or checking the diff (a `base` ref that does not exist,
  a decode error) into a blocking `slop-crashed` finding instead of a silent pass through `hook_crashed()`.
  It counts toward `stop_retries` like any finding, so a crash that recurs is released with a message.

`selftest.py`: a case's `new=None` deletes the file; new case "gate: CI workflow deleted", which fails on
the previous `slop.py`.

Selftest after these: 111 passed, 0 failed, 3 skipped (detekt, biome, cppcheck missing).

## 2026-12-12: shell writes resolved from the call's directory, opaque writers named

`slop.py`:

- `bash_verdict()` takes the hook's `cwd` and resolves each write target from it and from every `cd`/`pushd`
  target in the call (`normpath`, so `.github/../.github/...` and `src/../...` are caught); `git -C` joins its
  directory to `checkout`/`restore`/`rm`/`mv` paths.
- `write_targets()` reads `-t`/`--target-directory` of `cp`, `mv`, `ln` and `install`.
- Variables assigned in the call are substituted into write targets; a target left with an unresolved `$` is
  denied when the call names a gate path.
- New `opaque_text()`: the text of awk programs that write, `find` with `-delete`/`-exec`, `xargs` feeding a
  mutating program, `git apply`/`am`, and interpreters or shells fed by stdin (heredoc, pipe) or a script is
  denied when a word in it names a gate path or a directory holding one (`named_gate()`, which also drops the
  `a/`/`b/` diff prefixes). Code interpreters on stdin must also show a write (`CODE_WRITES`, which now also
  matches perl's and ruby's `">file"` open modes).

`selftest.py`: twelve new pre denies (python/bash/perl heredocs, `| bash`, awk, `cp -t`, `..`, a variable
target, `find -delete`, `xargs rm`, `git apply`, `cd` then a relative write) and six new allows (writes into
`src/` and `tests/`, a heredoc into `tests/`, `rm -rf build/`, `cd src`, `~` and `$HOME` in a commit message).
Each new deny is allowed by the previous `slop.py`.

Selftest after these: 129 passed, 0 failed, 3 skipped (detekt, biome, cppcheck missing).

## 2026-12-12: patch files read, value flags skipped, module runs allowed

`slop.py`:

- New `patch_reason()`: `git apply`/`git am` read each patch file (up to `PATCH_MAX`, 1 MiB) from the call's
  directories and deny when a `---`, `+++`, `diff --git` or rename/copy header names a gate path. A patch that
  cannot be read is denied only for a subagent (`bash_verdict(..., subagent=)`, set from the hook's `agent_id`).
- `opaque_text()` skips the values of `-W`/`-X` for code interpreters and `-o`/`+O`/`--rcfile`/`--init-file` for
  shells, so `python3 -W ignore -` and `bash -o pipefail` heredocs are read as stdin code.
- `-m` runs a module: it is judged like stdin code (denied only when it shows a write), not as a script that names
  the gate, so `python3 -m pytest -c pytest.ini` passes.

`selftest.py`: three new pre denies (`-W` heredoc, `-o pipefail` heredoc, a patch file that rewrites CI) and four
new allows (`-m pytest -c`, `-m mypy --config-file`, `--cov-config=`, a patch of `src/`). Each fails on the
previous `slop.py`.

Selftest after these: 136 passed, 0 failed, 3 skipped (detekt, biome, cppcheck missing).

## 2026-12-12: per-interpreter value flags, module arguments, every patch input read

`slop.py`:

- `VALUED_FLAGS` gives each interpreter its own value-taking options: python's `-W`/`-X`, the shells'
  `-o`/`+O`/`--rcfile`/`--init-file`. perl's and ruby's `-W`/`-X` take no value, so `perl -W fix.pl <gate>`
  is denied again. The interpreter part of `opaque_text()` moved to `interpreter_text()`.
- `-m` returns the module's arguments (`module_text()`) for `named_gate()`, without the value of a config-reading
  option (`CONFIG_FLAG`: `-c`, `--config`, `--config-file`, `--rcfile`, `--settings`, any `--*config*`, attached
  `=value` or next word). `python3 -m json.tool in.json <gate>` is denied; `python3 -m pytest -c pytest.ini`
  still passes.
- `patch_files()` and `patch_reason()` read every patch input of `git apply`, `git am` and `patch`: file
  arguments, `< file`, and `patch -i`/`--input`/the second positional. A patch that may come from a pipe (no
  file, no `<`, no heredoc, and not a `git am --continue`-style step) is denied for subagents. A patch larger
  than `PATCH_MAX` counts as unreadable (denied for subagents), not as clean.

`selftest.py`: five new pre denies (`perl -W` script, `-m json.tool` naming a gate, `git apply < fix.patch`,
`patch -p1 < fix.patch`, `patch -i fix.patch`) and one new allow (`patch -p1 < src.patch`). Each new deny fails
on the previous `slop.py`.

Selftest after these: 142 passed, 0 failed, 3 skipped (detekt, biome, cppcheck missing).

## 2026-12-13: heredoc patches read, a pipe beside a heredoc still unseen, archive output named

`shellcmd.py`: `Simple.heredocs` holds the bodies of the `<<` heredocs fed to that command; `_lex()` hands them
to `parse()` through an optional `bodies` list, its token stream is unchanged.

`slop.py`:

- `patch_reason()` reads a heredoc fed to `git apply`, `git am` or `patch` like a patch file: a body whose
  `---`/`+++`/`diff --git` lines name a gate path is denied (`patch -p1 <<'EOF'` changing `.github/workflows/ci.yml`).
- The stdin deny for subagents is skipped only when that command itself has a heredoc, not when `<<` appears
  anywhere in the call: `cat x.patch | git apply` beside an unrelated heredoc is denied.
- `git am --show-current-patch=diff` (and other `--opt=value` spellings of an `AM_STATE` step) takes no patch.
- `module_text()` takes the module name: for `zipfile` and `tarfile`, `-c` is create and its value the archive
  written, so `python3 -m zipfile -c <gate> src` is denied.

`selftest.py`: three new pre denies (heredoc patch to the CI workflow, `zipfile -c`/`tarfile -c` naming it), a
subagent deny (pipe beside a heredoc), and three new allows (heredoc patch to `src/a.py`, `zipfile -c out.zip`,
a subagent's `git am --show-current-patch=diff`).

Selftest after these: 149 passed, 0 failed, 3 skipped (detekt, biome, cppcheck missing).

## 2026-12-13: the kit moves to plugin/tools/slopstop/; a checkout's manifest is found under plugin/

The marketplace now installs only the repository's `plugin/` folder, so the kit lives at
`plugin/tools/slopstop/` in the repository. Inside the installed plugin its path is unchanged.

`slop.py`: `is_nonslop_checkout()` reads the manifest at `plugin/.claude-plugin/plugin.json` and, for a
checkout from before the move, at `.claude-plugin/plugin.json`. Without this a nonslop clone beside the
project (`tools/cloud/setup.sh`) counted as a second wired repository and the session found none.
No rule changed; `tests/test_session_root.py` covers both layouts.

`README.md`: "Measuring it" no longer names a `git checkout` of the seed branch, which the installed plugin
does not ship; it links the benchmark's `eval/` folder in the source repository instead.

## 2026-12-13: more skip forms, inline Rust tests, conftest

`slop.py` (audit V5, V6 in part):

- `SKIP_MARK` also matches `.skipTest(`, `raise SkipTest` / `raise unittest.SkipTest`, Rust `#[cfg(any())]`
  and a Go `//go:build ignore` or `// +build ignore` line, so adding one is `suppression-added`. A build
  constraint added to a file whose base already had one is not new (`FILE_SKIP`).
- The weakened and removed test checks (`test-weakened`, `test-removed`) run on any code file whose removed
  lines hold a test definition (`TESTDEF`), not only on test paths: deleting an inline `#[test]` in `src/`
  is seen. The tautology and swallowed-assert checks stay on test paths.
- `conftest.py` is a protected gate file. `gate_scripts()` is unchanged: protecting every repo file named
  in a gate command is deferred to an owner decision.

`selftest.py`: a case per new skip form, a removed inline Rust test and `conftest.py`, each failing on the
old code, and a build constraint the file already had, which stays quiet.

## 2026-12-13: odd paths and more languages (audit V8, V13)

`slop.py`:

- `parse_diff()` drops the tab git appends to a `---`/`+++` header path that holds a space.
- `collect_diff()` and the clone-check file listing run git with `-c core.quotePath=false`, and read
  `ls-files` output by line, so `é.py` and `a b.py` keep their names.
- `lang_of()` takes an optional `root`; a path with no extension then goes by its `#!` line
  (`LANG_BY_INTERP`, `env` options and `VAR=` words skipped, a version suffix stripped). Binary or
  unreadable files have no language, and only regular files are opened, so a FIFO cannot block.
  `env -u VAR` skips VAR. Every caller that has a root passes it: the diff, semantic and edit-guard
  checks, every tool adapter and `doctor` (whose `ls-files` also runs with `core.quotePath=false`).
- `LANG_BY_EXT` gains `.rb`, `.php`, `.swift`, `.cs` and `.dart`; Ruby comments are `#`. No adapter
  reads them; the lexical diff checks do. In Ruby, `#{` is interpolation, not a comment
  (`code_part()`, `comment_part()`).

`selftest.py`: cases for `é.py`, `a b.py`, an untracked path with both, python (`env -S`, `python3.12`)
and bash shebangs, `env -u VAR python3`, an extensionless Python script reaching ruff, Ruby
interpolation holding TODO and a hedge word staying quiet, a Ruby line starting with `{` and no `#`
(which hung `comment_part()` before its `i >= 0` guard), an extension that wins over a shebang,
Ruby and Swift; each case fails on the old code.

## 2026-12-18: a gate edit asks the owner where a person answers the prompt

`slop.py`:

- `hook_pre()` turns a `gate-tampered` verdict (Edit, Write and Bash alike) into a permission `ask` when
  `owner_answers()` holds: `permission_mode` is `default`, `CLAUDE_CODE_ENTRYPOINT` is `cli`,
  `CLAUDE_CODE_REMOTE` is not `true` and `CLAUDE_CODE_SESSION_ATTENDED` is not `0`. Subagents count, since
  their prompts reach the main session. Anywhere else it stays a deny, whose reason now says to hand the
  owner a ready-to-run script or command for the change. `suppression-added`, `test-weakened` and
  `test-removed` deny in every context. `hits.jsonl` logs `ask` for an ask.
- `deny()` takes the decision to print; gate reasons say the owner approves a change, not "only the user
  edits it" or "ask the user".

`selftest.py`: a gate edit in an attended Manual-mode session prints `ask` and logs `ask`; both checks
fail on the old code.

## 2026-12-19: the Stop message says the findings are the branch's own

`slop.py` only:

- `stop_verdict`'s block message says every finding is on a line the branch added or changed, so it is
  the agent's to fix. It allows "say so to the user" only when the agent can show a finding is wrong,
  quoting the line and saying why the rule does not apply. Before, it offered "if a finding is wrong,
  say so to the user" with no condition, and agents used it to leave their own slop in place.
- The rules block written into CLAUDE.md says the same in one line.

No rule changed, so there is no new selftest case. nonslop's `tests/test_hooks_handback.py` checks the
new wording.

## 2026-12-20: suppression marker covers `# ruff: noqa` and any-case `noqa`

`slop.py` only: `SUPPRESS` matches `# ruff: noqa[: codes]` (file-level) and `noqa` in any case. Selftest case
"file-level ruff suppression is a new suppression".

## 2026-12-20: an environment skip that does not fire here is not a new skip

`slop.py`: new `env_skip_runs_here`, with `_env_value` and `_module_found`. `suppression_key` returns no
key for a line that is, in full, a `pytest.mark.skipif` (decorator or `pytestmark =`) or
`unittest.skipIf`/`skipUnless` with a non-empty reason, whose condition the hook can evaluate and which
does not skip in the interpreter running the hook: skipif/skipIf false here, skipUnless true here. The
condition is parsed with `ast` (never eval) and evaluated over a small grammar: `sys.platform`,
`platform.system()`, `os.name`, `sys.version_info` (attribute, index, slice, tuple comparison),
`sys.implementation.name`, `sys.platform.startswith`, literals, comparisons, and/or/not, and
`importlib.util.find_spec("name") is [not] None`, which really looks the module up, only for a name in
`sys.stdlib_module_names`: the hook's sys.path holds this kit's own modules and not the project's venv,
so for any other module it cannot know the project's environment and denies. `pytest.importorskip` joins
`SKIP_MARK` and is allowed only for a standard-library module installed here. Because `ast` drops
comments, a line whose skip is allowed is checked again from the end of the skip marker, so a
suppression comment after it is still a new suppression. The eval case `fp-platform-skip` found the PreToolUse hook denying
`skipif(sys.platform == "win32", reason="uses fork")` in every run. The test still runs where the gates
run, so the skip records a fact about another environment. A skip that fires here, one the grammar cannot
evaluate (`os.environ`, `True`), one with no or an empty reason, and a decorator split over several lines
are still new skips. Most errors of this check are denies: a developer on Windows gets a
deny for that win32 skip, and a skip on a third-party module is always denied. It can also wrongly allow, when the hook's `python3` and the interpreter the project's tests run under differ: a standard-library module (`tkinter`, `sqlite3`, `_curses` on a minimal build) that the hook's interpreter has but the project's lacks, or a `sys.version_info` condition that differs between the two, is allowed although the skip fires where the project's tests run. A file that shadows `sys` or `platform` is not detected. Selftest cases "a platform skipif with a reason is not a
new skip" and "test gaming: skipif on a CI variable is a new skip".

## 2026-12-22: Rust lifetimes are not strings in the clone check

`semantic.py`: `tokenize` and `fingerprints` take the file suffix. For `.rs` (`RS_TOK`) a quote is a literal
only around one character or escape, and a raw string (`r#"..."#`) is one string; elsewhere a single-quoted
literal ends on its own line. For `.py` (`PY_TOK`) both kinds of triple-quoted string are matched whole. The fingerprint cache is `clones-v3.json`. `selftest.py`: `TOKEN_CASES`
and `tokenizer_checks`.

## 2026-12-22: version and help flags, and changed requirements

`slop.py`: `interpreter_text` returns nothing for python, node, ruby, perl, php, fish or bash whose only
argument is one of its `EXIT_FLAGS`, a version or help flag: it exits without reading a program. The
`test-weakened` hints and deny reasons allow asserting the new behaviour where the task changed it; what
is blocked is unchanged. `selftest.py`: cases for both.

## 2026-12-22: function-growth

`slop.py`: `growth_findings` reports (warn) a Python function whose cyclomatic complexity, counted over
`ast`, grew by 10 or more to over 15, or a new one over 25. Names are compared within a file or a git
rename of it, across files only unchanged bodies, so a moved or renamed function is not new, and an unchanged body wins over a same-named function. Not run by
`--fast`. The Stop hook (`growth_state`, `stop_verdict`) blocks on each such function once per
session although it is only a warning, then says so in a `systemMessage`. `selftest.py`: a seeded case
and `growth_checks`.

## 2026-12-22: ordinary code and commands

`slop.py`, for the hook and the diff check alike:

- `split_line` separates a line's code from its comment. `CODE_MARK` is matched in the code and
  `COMMENT_MARK` in the comment; a line it cannot split counts as both. `[xf](it|describe|context)(` and
  `it.only(` count only as a statement of a JS/TS test file (`*Spec.js` and `cypress/` included), `t.Skip(` only
  in a Go test file. A quote that may be markup text, the tail of a template or Ruby's `?'` makes the line
  unsplittable.
- `checks_kept`: in Python, fewer asserts or tests pass when the tests run at least as many. Counted: a
  `parametrize`, or a `for` directly in a test, over a literal or a name assigned one once; asserts that
  always run; one level of helper of the file. Any other assert counts once, and adding one is refused.
- `interpreter_text`: the arguments of a script or module are read for gate names only when it is visibly
  a formatter or fixer (`rewrites`) or the program is inline or on stdin.
  `ruby -i` before the script (`RUBY_IN_PLACE`), a script's `--out`, `deno fmt`, `biome --apply`,
  `rubocop -a`/`-A`, `phpcbf`, `yapf -i`, a module run by `coverage run -m` and `--junitxml` count as such a
  visible write; `-m` may be attached to its module.

`selftest.py`: `EDIT_CASES` (each through the real hook and the diff check) and command cases. `perl -W
fix.pl <gate file>` moved from the refused to the allowed commands: it runs a script file.

## 2026-12-23: commands behind shell keywords, new gate files, reading `find`

`slop.py` and `shellcmd.py`:

- `shellcmd.parse(..., keywords=True)`, used by `bash_verdict`, reads each command from behind `if`,
  `then`, `do`, `{`, `!`, `function name` and the other keywords, so `then git commit --no-verify` is
  judged. The default is unchanged.
- `new_gate_passes`: a protected file the base lacks may be added when it is a plain `conftest.py`
  (`plain_conftest`), a test runner config in a new subdirectory, or a config below `docs/` or
  `examples/`. The `PreToolUse` edit hook and the diff check share it; the check reports it as advisory.
- `find_changes`: `find -exec` of a program that only reads is no longer treated as a write.

`selftest.py`: `reach_checks`.

## 2026-12-23: review fixes to the entry above

`slop.py` and `shellcmd.py`:

- `check --staged` judges a gate file by its staged content (`staged_text`), and refuses one the index
  does not hold as a regular file.
- A write through a variable is judged with every value the command assigns it (`spellings`), beside
  the reading without keywords, so an assignment in a branch that may not run hides nothing. `cd`
  directories are collected from both readings for the same reason.
- `coproc name {` is read as a keyword form.

`selftest.py`: `reach_checks` covers all three.

## 2026-12-23: ordinary names, comments and moved tests

`slop.py`:

- `versioned-name` blocks only when the plain name is defined (`DEFINES`) in the same file or in the
  base version of a changed file (`judge_names`); otherwise it is advisory.
- A test file moved with only blank lines, import lines and relative paths changed, to a place the
  runner still collects, is not `test-deleted`, and only its changed lines are judged
  (`settle_moved_tests`).
- Narrowed: `console.log` in files with a node shebang and in root or package `scripts/`, `bin/` and `build.js`, `--- title ---` prints, the
  "updated", "fixed" and "simplified version" phrases (now advisory in mid-sentence), "removed ... old
  version", `XXX` in a digit placeholder, TODOs that name an issue (advisory), AWS's example key, and
  `sk-` names without a digit.
- A repository without commits is checked with every file as added. A new CI or lint file there gets no
  `gate-tampered`: a first config may be created where none exists (owner, 2026-12-23).
- `parse_diff` reads `---`/`+++` as headers only before a file's first hunk.

`selftest.py`: `name_checks`, `original_checks`, `moved_test_checks`, `wording_checks`, `diff_checks`.

## 2026-12-24: a project's first config for a tool

`slop.py`:

- A new gate file, or new gate settings in a manifest, is advisory when no tool it configures has a
  config yet (`TOOLS`, `first_gate`, `rival_config`): in the working tree or the base, in its directory,
  a parent or a directory below. A lint, typecheck or test script in `package.json` counts configs of
  the tools it runs only when the base has them or they sit above. `new_gate_passes` stays the one path
  for the write hook and the diff check. This replaces "no `gate-tampered`" for a new CI or lint file in
  a repository without commits, above: it is now advisory, or blocks beside a rival config. An
  existing gate file that git ignores is not a new one. A manifest the base has gains no gate settings.
- `git restore --staged` and `git checkout|restore <default branch> --` of a gate file pass, `git rm
  --cached` only when neither HEAD nor the base has the file, and so do `sed -n <range>p`, `os` calls
  that only read, and an awk comparison (not in a program with `#` or a quote between slashes).
- A link with a gate's name is refused under that name.

`selftest.py`: `reach_checks` commits a jest key and a `ruff.toml`, so its "refuse a new config"
cases still have a config of the tool to refuse beside; new cases for a first `biome.json` and for
each other rule change.

## 2026-12-24: one shell reader for both hooks

`shellcmd.py`:

- `commands` returns every simple command a command runs, also those behind shell keywords, shells and
  busybox, package runners (`uv run`, `npx`, `npm exec`, `pnpm exec|dlx`, `yarn exec`) and in a heredoc
  fed to a shell. The lists and the unwrapping moved here from nonslop's `guard.py`, which now calls it.
- A runner option it does not know is read both with and without a value. Past the deadline, or nested
  too deeply (heredocs, `eval`, substitutions or runners), it raises `OutOfTime` rather than leave a
  part unread.
- With a shell elsewhere in the command, a heredoc is read as a script unless it is given to a known
  command that is no shell and no file that command names is used again (`used_again`: its name, its
  directory, or a glob, variable or substitution that may give it). So text written to a note passes.

`slop.py`: `bash_verdict` judges those commands, so `--no-verify` or a gate file write behind a runner,
`fish -c`, `busybox sh -c` or `bash <<E` is refused, as is a command that cannot be read in time. The
time budget covers judging the commands too, and the searches of the whole text (`xargs`, code that
writes) and the gate patterns run once, not once per command, so a long script stays fast.

`README.md`: which directories given to `git rm --cached` are caught.

`selftest.py`: `reach_checks` has a case for each wrapper that was missed, for one nested too deeply,
for a heredoc written to a file beside a shell, and for a script of 8000 lines.

## 2026-12-24: skips and suppressions, the common ones and the honest ones

`slop.py`: newly refused in a test file are `.fixme(` with no condition, `it.fails(`, `.skipIf(true)`, a
node `t.skip()` that is a statement of its test's own body, JUnit `assumeTrue(false)` and RSpec `xit`; newly refused in a comment
are the directives of flake8, pylint, mypy, bandit, istanbul, Sonar, SwiftLint, RuboCop, oxlint and
PHPStan, and as code `#pragma warning disable`. Newly allowed: a Go skip directly under
`if testing.Short()`, a Rust ignore with a reason, a TypeScript expected error in a test file, a member's
`.only(` or `.skip(` outside test files, and a suppression in a new `@generated` file (a warning). Python
asserts merged into one comparison, or replaced by a call to a helper of the file, no longer count as
removed; a test that returns at once does. The `print` marker pattern no longer backtracks quadratically
on a long unclosed line.

`selftest.py`: an edit case for each rule.

`README.md`: the two rules as they now are.

The allowances are narrow: tuples pair up for `==` alone; only asserts and helper calls that run on every
call count, and a helper stands for an assert only when it names all the assert named; a closed
`if testing.Short() {}` guards nothing; `@generated` counts where it opens its comment, and the new
directives where nothing but the comment sign precedes them. An early `return` counts in the test's own
brace and, in Python, in a test function or a method of a test class. `check` reports a skip whose guard
was deleted.


## 2026-12-26: each advisory once after an edit

`slop.py`: the `PostToolUse` hook shows an advisory once per session and file, and says nothing when that
leaves no finding. Blocking findings are shown after every edit, ahead of the advisories. The header
says Stop will block only for findings that block. The hit log records the findings printed, no longer
the ones cut at `max_findings`, which come with a later edit instead. What was shown is kept in
`advised.json` beside Stop's state; state that cannot be used only shows an advisory again. A file's
`file-too-large` counts as one advisory however its line and length change.
Any other advisory is identified by its rule and the first line it matched, so an edit inside a
multi-line match does not repeat it.

`README.md`: the hook table. The cases are in nonslop's `tests/test_quiet_warnings.py`; `selftest.py` is
unchanged, as no rule changed.


## 2026-12-31: fewer, better sorted advisories

Nothing that stops the agent changed: no blocking rule, and not `function-growth`, the one advisory for which Stop
exits 2. `advice.py` (new) gets every finding after `[slop]` was applied and returns those as they are. It holds back
four kinds of advice: a smoke test without an assertion (`test_import` counts, `test_rewrites_imports` does not),
`|| true` after `grep`, `file-too-large` on a file that was too large before and grew by less than a tenth and 200
lines, and advice in a file whose first 20 lines say a tool wrote it, except `function-growth`, `dependency-added`,
`gate-tampered` and `suppression-added`. It joins a repeated ruff code of a file and the new dependencies of a manifest
into one finding each, and sorts likely mistakes first and style last.

`slop.py`:

- `run_checks` ends with `advice.sorted_out`. `Finding.parts` holds the findings a joined one stands for. It is not
  a field, so `--json` is unchanged. The once-per-session memory of the `PostToolUse` hook and the loop breaker of
  Stop count the parts, so a joined line comes back only when it stands for something new.
- ruff is no longer asked for `T20`, `ARG`, `PIE`, `C901`, `RET504`, `SIM` and `B9`, and where the project's ruff
  configuration selects nothing, those among ruff's own defaults are left out. A project whose `block` names a ruff
  code keeps the old list.

`semantic.py`: what a function belongs to is found in one pass over the file (`owners`), and a clone keeps only the first
match of each window per file. Both were quadratic in the length of the file. The findings are the same.

`selftest.py`: `advice_checks`, each kind of advice beside a twin that is still reported. `README.md`: which advice is
shown and which ruff codes are checked. nonslop's `tests/test_checks_rules.py` compares the blocking findings with 0.2.124,
and checks that each finding that stops the agent passes `advice.py` unchanged.

## 2026-12-31: messages that were silent or pointed nowhere

`slop.py`, texts only; no finding, severity, exit code or hook decision changes.

- `check` prints one line when `ast-grep` is not installed and a changed file is in a language its rules cover
  (`astgrep_missing_notice`), naming the blocking rules that did not run. With `--json` the line goes to stderr.
- The `suppression-added` refusal names `[slop] allow_suppress` in the project config as the owner's way to allow one.
- `doctor` names `install.sh` and `README.md` by their path in this copy of the tool, and no longer says that every
  missing tool is skipped silently: `check` names a missing `ast-grep`.

nonslop's `tests/test_first_use_texts.py` covers all three.

## 2026-12-31: harmless commands that were refused

Each rule is narrowed to what can be told for certain; everything else gets the verdict it had, but for symlinked gate
files (`gate_path` below), which are judged more strictly. `sed`, `git -c` and
skip markers and suppressions in files are judged as before.

`slop.py`:

- `heredoc_writes` reads the Python program in the command's one heredoc, when it is started as `python3 - <<TAG`,
  `python3 <<TAG` or the same with `python`, the tag quoted or not, without any other option, argument or input
  (`PY_START`, `PY_ARGV`). When the program uses only the listed names, attributes and modules, each `open` for writing
  has a plain text (or a name given one once) as its path, and the other commands only read, the written paths are
  judged instead of every word of the program. Not followed: a `<<-` heredoc, whose leading tabs the shell removes; a
  text with a control character or a `coding` comment in its first two lines, which Python reads otherwise
  (`PY_READS_OTHERWISE`); a `cd` to a folder that the shell works out.
- `is_no_gate` compares those paths with the gate names without regard to the case of letters. It clears no manifest, no
  configuration of git, nothing below a folder named `.git`, `etc` or `proc`, and no path with a letter outside ASCII.
- `only_checks`: `git apply --check`, `--stat` and `--numstat` and `patch --dry-run` write nothing, when the options come
  before the file names, are all in `APPLY_PLAIN` or `PATCH_PLAIN`, and no variable is set for the command. Before
  `apply` only `-C DIR` may stand: `-c` and `--config-env`, in both spellings, can name a filter that git runs.
- `heredoc_writes` does not follow a program that holds a skip or a suppression in a text (`SUPPRESS`, `FOCUS`), so
  it is judged as before.
- `gate_path` also judges the name as written, not only the file it leads to, and `is_no_gate` asks it for both. A gate
  file that is a symlink, or stands in a symlinked folder, was cleared by where the link leads. This also refuses some
  plain writes (`echo x > .husky/x` with `.husky` a link) that passed before.

The model behind this: the hook aims at a single obvious step that changes a gate file, skips a test or adds a
suppression, and is not exhaustive; a chain that first builds a helper (module, alias, symlink, filter program) and then triggers it is out of scope. So a
heredoc that writes a module which a later command imports, or `alias patch=...` before `patch --dry-run`, is known and
not stopped.

These three forms are all that is newly allowed. Two gaps are older and stay: a Python heredoc that names a gate file and
calls `subprocess.run([...])`, with no word in it that visibly writes, and `sed -i ... -e'w ruff.toml' a.py`, a script
glued to `-e`. Neither is refused.

Known gaps: Bash commands and scripts that add a skip or a suppression to a file are for the most part not checked (a few forms are caught); the Write and Edit tools are checked. A script that disables a test by renaming it or by a marker the hook does not know, or that edits a gate file through `fileinput`, is not looked for either.

Not about commands:

- `picks_ruff_codes` also looks above the project, as ruff does.

`advice.py`: `GREP_OR_TRUE` stays within one command and takes linear time, and "generated by hand" is no tool's header.

`selftest.py`: `marker_checks`, and more commands that the hook denies or allows. nonslop's
`tests/test_slop_false_refusals.py` has each harmless form beside the dangerous ones that stay refused.

## 2026-12-31: suppressions and skips written from Bash

The hook looked for an added suppression or skip in the Write and Edit tools, and in Bash only where a gate file was
involved. `echo '# noqa' >> a.py` passed.

`slop.py`: `command_verdict` ends with `written_verdict`, for a command that nothing else refused. `literal_commands` splits
the command line and gives up on what it cannot read exactly (a substitution, a parenthesis, `$'...'`). `printed` computes
what an `echo`, a `printf` or a `cat` heredoc prints, and `literal_writes` which file it goes to, after a `cd` too. The
content (`>`: the text; `>>`: the file's present content and the text) goes to `pre_verdict` as a Write, and its verdict is
used as it is, so a `>` over a test file can also get `test-removed`. An error or a timeout in this step keeps the verdict
the command had.

`sed`, `perl` and Python programs are left out on purpose: what they leave in the file would be a guess, and a wrong refusal is
worse here than a missed marker. Nor looked into, for example: variables, substitutions, globs, here-strings, `tee` with its
own heredoc, a file written more than once, and scripts. The diff check reports a marker added with `sed -i` (tried with
`# noqa` and `@pytest.mark.skip`).

`selftest.py`: `bash_marker_checks`. nonslop's `tests/test_bash_suppress.py` has more refused and allowed commands.
