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

## Selftest status

25 passed, 1 failed, 13 skipped on a machine without `ast-grep`, both before and after the change
above. The failure is `rust: semantic slop`, which expects the ast-grep rule `rs-empty-fn` and is not
skipped when ast-grep is missing.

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

- New `suppression_key()` and `new_suppressions()`. A suppression's key is its marker and codes without
  spacing (an attribute or annotation stops at its first `)`). The diff check (`lexical_checks`) and the
  edit check (`pre_verdict`) report the suppressions whose key appears more often after the change than
  before, instead of comparing totals, so `noqa: F401` removed and `type: ignore` added is
  `suppression-added`; a moved or re-indented identical suppression is not. `allow_suppress` still exempts
  a line.
- `TAUTOLOGY` also matches `assert True or ...`, `assert 1 or ...` and `assert not False or ...`.
- `real_asserts()` skips the block under a Python `if False:` / `if 0:` (and code on the same line).
- New `assert_subjects()` and `presence_swap()`: an `assert X == Y`, `assert_eq!(X, Y)` or
  `assertEqual(X, Y)` replaced in the same change by `assert X`, `assert X is not None` or
  `assert!(X.is_some())` on the same `X` is `test-weakened`, in both the diff and the edit check.
- Selftest: three new cases that fail on the previous `slop.py` (`assert True or`, assertion moved under
  `if False:`, comparison weakened to a presence check) and two that stay quiet (presence check on another
  value; `assert x or y` and code after an `if False:` block).
- Selftest: a `noqa: F401` swapped for a `type: ignore` is `suppression-added` (fails on the previous
  `slop.py`); an identical suppression moved to another line is quiet. Their fixtures build the marker
  with `chr(35)` (`NOQA`, `TYPE_IGNORE`) because the installed PreToolUse hook refuses literal
  suppression text in an edit, fixture strings included.

Selftest after these: 99 passed, 0 failed, 3 skipped (detekt, biome, cppcheck missing).
