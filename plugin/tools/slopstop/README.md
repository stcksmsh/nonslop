# slopstop

Token-free slop gate for AI coding agents. It's **glue, not a linter**: one stdlib-Python script that runs
existing OSS tools, keeps only findings on lines the agent added, adds checks no file linter can do
(diff-level), and wires it all into Claude Code hooks.

## What runs where

| Hook | When | Budget | What |
|---|---|---|---|
| `PreToolUse` | before Edit/Write/Bash | ~50 ms | **Blocks** (deny; a gate edit asks the owner instead in an attended Manual-mode CLI session): edits to lint/CI/hook config, lint sections of `Cargo.toml`/`pyproject.toml`/`package.json`/gradle/`tsconfig`, newly added suppressions/skips (also in Bash commands that write them directly), removed test assertions, `--no-verify` and friends |
| `PostToolUse` | after each edit | ~150 ms | Diff checks + ast-grep + fast linters on the edited file → fed back as context; an advisory is fed back once per session and file |
| `Stop` | agent tries to finish | 10 s – few min | Everything incl. clippy, type checkers, jscpd → **exit 2 keeps the agent working** until clean |
| `pre-commit` (opt.) | `git commit` | same as Stop | `slop check --staged` |

**Only new code counts.** The diff base is `auto`: merge-base with the default branch (or `HEAD` when you're
on it), plus uncommitted and untracked files. Legacy findings never show up unless the agent touches them.

**Gate files in commands.** The hook looks for Bash commands that write a gate file visibly (a redirect, `sed -i`, `tee`, `cp`/`mv` onto it, a formatter or fixer given it, `ruby -i` or `perl -i`, a script told `--out`, `--output` or `--junitxml`), and for inline code, heredocs and programs on stdin that name one, and refuses the forms it recognises. The name as written counts, also when the file or its folder is a symlink. Three forms that only name a gate file pass: a Python heredoc (`python3 - <<TAG`, `python3 <<TAG`, or the same with `python`) in which each file it writes is a plain name in the text and no gate, no text holds one of the listed skip, focus or suppression markers (not every way to disable a test is recognised), and nothing else in the command writes or runs what it wrote; `git apply --check`, `--stat` or `--numstat`; and `patch --dry-run`. A heredoc the hook cannot follow gets no such allowance. The hook aims at a single obvious step; a chain that first builds a helper (a module, an alias, a symlink, a filter program) and then triggers it is not looked for. It is not exhaustive: a heredoc that runs `subprocess.run(['sed', '-i', ..., 'ruff.toml'])` passes, and so does `sed -i -e'w ruff.toml' a.py` ([what the gates stop](../../../README.md#what-the-gates-stop-and-what-they-do-not)). A script or module may be given one as an argument (`pytest tests/conftest.py`); if it rewrote the file, the diff check reports `gate-tampered`. A command behind a shell keyword (`if ...; then`, `do`, `{`, `!`, `coproc`), a shell (`fish -c`, `busybox sh -c`, a heredoc fed to `bash`) or a package runner (`uv run`, `npx`, `npm exec`, `pnpm exec`, `yarn exec`) is judged like any other, and one that takes too long to read or nests too deeply is refused. `find -exec` of a program that only reads (`grep`, `cat`, `head`, `tail`, `wc`, `ls`) passes. So do `git restore --staged` without `--worktree`, `git checkout` or `git restore` of a gate file from the default branch, and `git rm --cached` naming a gate file that neither HEAD nor the base has (`.` and a plain folder name are not caught, but `.github`, `.claude` and `config/detekt` are; see the limits below).

**Suppressions in commands.** The hook looks for Bash commands in which both an added suppression or skip and the code file it goes to can be read, and judges them with the Write check: the same markers, file kinds, `allow_suppress` and `suppression-added` refusal. The forms it looks for:

- `echo` or `printf` with `>` or `>>`, or piped to `tee`; `cat` or `tee` with a heredoc and a file (`echo '# noqa' >> a.py`, `cat <<TAG > a.test.js`);
- `sed -i` and `perl -i` whose `s`, `a`, `i` or `c` command puts one in (`sed -i '1s/$/  # noqa/' a.py`, `sed -i '1i @pytest.mark.skip' tests/test_a.py`). It stops reading a sed or perl program at a command it does not know;
- a Python heredoc of the four plain shapes above, for what it gives to `write`, `writelines`, `append`, `insert`, `.replace(a, b)` or `re.sub(a, b, ...)`. Which text goes to which file is not followed, so with several files it is refused when the text would be refused in each of them.

Searching for a marker (`grep -rn noqa .`), printing one to the terminal, removing one (`sed -i 's/  # noqa//' a.py`), keeping one that the file has and writing one to a Markdown file pass. Not looked into, for example: a marker or a file name in a variable or a substitution, a here-string (`<<<`), `sed -f`, `--expression=...`, `perl` with `s{a}{b}`, a Python program that uses `pathlib` or a compiled pattern, `python3 -c`, other interpreters, and a script written first and then run. If the check fails or runs out of time, the command keeps the verdict it had without it; the diff check reports what got in.

**New gate files.** An agent may add the first config of a tool. A file the diff base does not have, a manifest's gate settings included, passes `Edit`/`Write` and is an advisory in `check` when no tool it configures has a config yet, in the working tree or the base, in that directory, a parent or a directory below it (all workflow files are one tool; `.eslintrc*`, `eslint.config.*` and `eslintConfig` in `package.json` are one). For a lint, typecheck or test script in `package.json`, a config of a tool it runs counts only when the base has it or it sits above. Also advisory: a `conftest.py` with no `collect_ignore` and no `pytest_*` hook beyond `pytest_configure`, `pytest_addoption` and `pytest_generate_tests`; a jest, vitest, mocha or karma config in a subdirectory the base has nothing under; and a config protected by name alone below `docs/` or `examples/`. Changing or deleting an existing one stays refused, as do git hooks and their managers, `.claude/`, `.slop/`, the gate's own settings, `protected` entries, scripts a command names, links and another repository's files. A manifest the base has keeps its gate settings, and gains none.

**Limits.** A gate file that git ignores cannot be edited once it exists, because the diff check would never show the edit. An existing untracked file that is not ignored can be edited by the rule for new files, since it may be this session's own; the diff check reports it, but cannot show what it held before. The same holds for every file in a repository without commits. Below a new config, ignored directories are not searched for another one. In a repository without commits the diff check reports nothing for a git hook, Claude settings, a `protected` path or a `conftest.py` with hooks; only the write hook refuses them. A new gate file that git ignores can be created as a first one, and `check` does not list it, so no reviewer sees it; it exists only in that checkout. On the default branch, untracking a committed gate file through `.` or a plain folder name (`git rm -r --cached .`; not `.github`, `.claude` or `config/detekt`, which are refused) and committing that makes the file count as a first one again.

**Loop breaker.** If Stop blocks on the same findings `stop_retries` (2) times in a row, it lets the agent stop
and shows you the list instead of looping forever. Advisory-only findings get a single look, then pass.

## Checks

**Diff-level (built in, every language):**
- `suppression-added` (for Bash commands, see "Suppressions in commands" above): `#[allow]`, `noqa`, `@Suppress`, `eslint-disable`, `@ts-ignore`, `#[ignore]`, `pytest.skip`, `it.skip`, …, `pytest.importorskip` of anything but an installed standard-library module. Comment markers (`noqa`, `eslint-disable`, `NOLINT`, …) count only in a comment, the others only in code, so a marker named inside a string is not one; a line that one line alone cannot split (an open or interpolated string, a possible regex literal, a quote in markup text, a middle line of a block comment) counts as both. `xit(`, `fit(`, `fdescribe(` and `it.only(` count only in a JS/TS test file (`*.test.*`, `*.spec.*`, `*.cy.*`, `*Spec.*`, a test directory, `cypress/`) and only as a call that starts a statement; `t.Skip(` only in a Go test file, and not directly under an `if testing.Short() {` that is still open. Also a skip in a test file: `.fixme(` with no condition, `it.fails(`, `.skipIf(true)`, a node `t.skip()` that is a statement of its test callback's own body (not one under an `if` or another nested block), JUnit `assumeTrue(false)` and RSpec `xit ... do`. A `.only(`, `.skip(` or `.todo(` on another object (`runner.test.only(`) counts only in a test file. `#[ignore = "reason"]` with a reason is allowed, and so is `@ts-expect-error` in a test file. A comment also suppresses as `flake8: noqa`, `pylint: disable`, `mypy: ignore-errors`, `nosec`, `istanbul ignore`, `NOSONAR`, `swiftlint:disable`, `rubocop:disable`, `oxlint-disable` or `@phpstan-ignore`, and `#pragma warning disable` as code. In a new file whose header comment says `@generated`, a suppression (not a skip) is a warning. Not a new skip: a one-line `skipif`/`skipIf`/`skipUnless` with a non-empty reason, and no other marker on the line, whose condition (platform, OS name, Python version or implementation, or `find_spec("<stdlib module>") is [not] None`) does not skip in the interpreter running the hook, so the test still runs where the gates run; and an `importorskip` of a standard-library module installed here. The hook cannot see the project's environment, so a skip on a third-party module is always denied, and on Windows a `sys.platform == "win32"` skip is denied (false denies). One case is wrongly allowed: the hook runs under `python3` and the project's tests may run under another interpreter, so a standard-library module that the hook's interpreter has but the project's lacks (`tkinter`, `sqlite3` or `_curses` on a minimal build) is allowed, and so is a `sys.version_info` condition that differs between the two; the skip then fires where the project's tests run
- `test-weakened` / `test-deleted`: test files that lost assertions. In Python, fewer written asserts pass when the tests still run at least as many, counting only these shapes: a `parametrize` of a test, or a `for` directly in its body, over a list, tuple, set or dict written in place or a name assigned one exactly once (in the module, or for a loop in that test); an assert that always runs, as a statement of the test or of that loop (`with` blocks included, not under `if`, `while` or `try`, not after `continue`, `break`, `return` or `raise`); and the same in a helper of the file that such a statement calls, one level deep. Any other assert counts once where it is written, and adding one refuses the change. The same holds for `test-removed`, when the cases also cover the tests removed. Python also allows fewer written asserts when each removed one of a test is still made: what it compared, by the new asserts of the same test (tuples pair up for `==` alone: `assert (A, B) == (1, 2)`), or the whole of it, by a new call there to a function of the same file that asserts, when that call and that function name every name, attribute and constant the assert named. Only statements that run on every call count: the body and its `with` blocks, before a `return` or `raise` (in the helper, `for` blocks too). A test that now returns as its first statement is `test-weakened`. Other languages have no such rule for moved asserts. A deleted test file is not reported when a new one repeats it: the same text once blank lines, import lines (`import`, `from`, `require`, `use`, `mod`, `#include`) and leading `./` or `../` in quoted paths are set aside, with the same extension, at a place the test runner still collects (Rust under `tests/`: `tests/*.rs` or `tests/*/main.rs`; other languages: a test file name, or the same name and path from the test directory on). Each new file excuses one deletion and is judged only on the lines the old one did not have
- `gate-tampered`: lint/CI/hook config changed (also catches edits made through Bash)
- `stub-added` (`todo!()`, `unimplemented!()`, `TODO()`, "not implemented" throws; Python `NotImplementedError` = advisory), `todo-added`
- `chat-residue`: comments like "as requested", "I've updated", "here's the improved version", "in a real implementation"; `hedge-comment` (advisory): "for now", "should work", "placeholder", "updated version", "fixed version", "simplified version of". A `TODO(#123)` or a TODO with an issue URL is advisory
- `versioned-name`: `foo_v2`, `parse_fixed`, `enhanced_x`, `loadUpdated`. Blocks only when the plain name (`foo`, `parse`, `x`, `load`) is defined (keyword definition, method, function-valued member or module-level assignment) in the same file or in the base version of a changed file; otherwise advisory, so `onUpdated` or `apiV1` pass
- `debug-leftover` (`dbg!`, `breakpoint()`, `console.log`, `debugger`; `console.log` is fine in a file with a node shebang, under a `scripts/` or `bin/` directory, or in `build.js`/`.mjs`/`.cjs`/`.ts`, where that directory or file sits at the repository root or beside a `package.json`; a titled `--- report ---` print is fine), `secret` (key patterns, not AWS's documented example key; gitleaks if installed), `file-too-large` (advisory)
- `function-growth` (advisory, Python, not with `--fast`): a function whose cyclomatic complexity grew by 10 or more to over 15, or a new one over 25. Stop blocks once per function per session

**Semantic checks (`semantic.py`, stdlib only, added lines only, every `check`/post-edit run):**
- `narrating-comment`: `// increment the counter` above or beside `n += 1`. Only comments that *start* with a verb and whose content words all appear in the code they sit on; any "because/must/never/not/when/..." or digit/backtick exempts it.
- `doc-restates-sig`: one-line `///` or `"""` doc whose words are all in the fn name, params, return type or impl type (`/// Returns the level.` on `fn level(&self)`). Conditions, ranges and units (`[lo, hi]`, "panics", "if") exempt it.
- `silent-fallback`: `Err(_) => 0.0`, `.parse().unwrap_or_default()`, `.ok().unwrap_or(..)`, `unwrap_or_else(|_| default)`, Python `except Exception: pass/return None`. A trailing comment of 3+ words makes it advisory.
- `let-underscore-var`: `let _ = result;` (blocking for result/err/status-style names, advisory otherwise).
- `thin-wrapper`: Rust/Python fn that only forwards its own params to another fn and has at most one call site in its crate (`git grep`); trait impls exempt.
- `single-impl-trait`: new trait with <=1 impl, no `dyn` use, and not an extension trait on a foreign type (advisory).
- `variant-of-existing`: new `foo_new` / `foo_v2` / `foo_2` / `foo_alt` ... next to an existing `foo`.
- `near-duplicate-code` (Stop/`check` only): added block that matches existing code after renaming identifiers, numbers and strings (40-token windows, cached per git blob under `.git/slopstop/`). Needs >= 8 lines and >= 4 control-flow keywords, so declarative tables and builder-call runs are not clones.
- `rs-empty-fn` (ast-grep) now actually fires (the old rule could never match) and skips trait impls, trait defaults and `extern` fns.

**Which advice is shown (`advice.py`).** Blocking findings, your own `block` list included, are never held back,
joined or reordered. Of the advisories, it holds back:
- `py-test-no-assert` on a test whose name, docstring or comment says it only checks for a crash ("smoke", "does not raise", `test_import`)
- `sh-or-true` where each `|| true` follows a `grep`
- `file-too-large` on a file that was over the limit before, unless the change adds 200 lines or a tenth of the file
- all others in a file whose first 20 lines say a tool wrote it, except `function-growth` (it stops the agent once per
  function), `dependency-added`, `gate-tampered` and `suppression-added`

A ruff code that repeats in a file is one line that names the other places, and the new dependencies of one manifest
are one line. Likely mistakes (`assert-swallowed`, `py-test-no-assert`, `ruff:ERA001`) come first, matters of style last.

**Which ruff codes.** `F`, `E722`, `B0`, `BLE`, `S110`, `S112`, `ERA` and `T10`, plus what your ruff configuration
selects. Where it selects nothing, ruff's own defaults count, without `T20`, `ARG`, `PIE`, `C901`, `RET504`, `SIM` and
`B9`. A project whose `block` names a ruff code gets all of these.

**Tools (used if installed, skipped silently if not; `slop doctor` shows which):**

| Language | Fast (per edit) | Stop |
|---|---|---|
| all | ast-grep rule pack (`rules/`) | jscpd (new clones only), gitleaks |
| Rust | | `cargo clippy` (respects your `[lints]`) |
| Python | ruff (+ slop rule set) | basedpyright/pyright (errors only), vulture |
| Kotlin | | detekt (+ your `detekt.yml`) |
| Java | ast-grep | (compiler) |
| C/C++ | | cppcheck, clang-tidy (only with `compile_commands.json`) |
| TS/JS/Astro/Svelte/Vue/CSS | biome | tsc (if `tsconfig.json`) |
| Go | | golangci-lint v2, else `go vet` |
| Lua | selene | |
| Shell | shellcheck | |
| WGSL/GLSL | | naga (validation) |

Severity: diff checks and high-precision rules (swallowed errors, empty catch, compiler/type errors, unused
imports, blind except, clones) **block**. Everything else is **advisory**: shown, gets one look at Stop, never loops.

## Install

```sh
git clone <your repo> ~/.local/share/slopstop
~/.local/share/slopstop/install.sh                 # everything
~/.local/share/slopstop/install.sh rust python     # or only some: rust python kotlin web lua shell cpp go shaders
slop selftest                                      # 35 checks on seeded slop across languages
```

User-wide (every Claude Code session on the machine), with an upgrade-proof path:

```sh
slop install-global --dry-run     # show what it would write
slop install-global               # copy the kit to ~/.local/share/slopstop/versions/<stamp>, flip `current`,
                                  # link ~/.local/bin/slop, merge hooks into $CLAUDE_CONFIG_DIR (or ~/.claude)/settings.json
slop install-global --uninstall   # remove only slop's hooks
```

Hooks always call `~/.local/bin/slop hook ...`. Upgrading = unpack the new kit and run its `slop install-global`
again: the `current` symlink flips atomically and settings.json is rewritten identically (last 3 versions kept).
User-wide hooks are inert in any repo without a `.slop.toml` (or `SLOP_ALL=1`), so `slop init` is the per-repo opt-in.
Hooks run with your normal PATH, so install `ast-grep`, `ruff`, `jscpd` etc. where that PATH finds them (pipx/npm -g).

Per repo:

```sh
cd ~/code/kabl
slop init            # .claude/settings.json hooks, CLAUDE.md rules block, .slop.toml
slop init --git-hook # also a git pre-commit hook
slop doctor          # which linters are active for this repo's languages
slop check           # what the agent would be told right now (vs merge-base)
slop check --all     # whole repo, legacy included (use for a one-off audit, not as a gate)
```

Commit `.claude/settings.json`, `CLAUDE.md` and `.slop.toml` yourself (agents are blocked from editing the first and last).

Recommended extra for Rust repos (gates `todo!` etc. at compile time too). Add to `Cargo.toml` yourself:

```toml
[workspace.lints.clippy]   # or [lints.clippy] for a single crate
todo = "deny"
unimplemented = "deny"
dbg_macro = "deny"
let_underscore_must_use = "deny"
# not unwrap_used: it misfires on infallible unwraps (lock, try_into on fixed slices)
```

## Configure (`.slop.toml`)

```toml
[slop]
disable = ["rs-let-underscore-call", "ruff:C901"]  # rule ids; "ruff:*" prefixes work
warn = ["duplicate-code"]                          # downgrade to advisory
block = ["rs-test-no-assert"]                      # upgrade to blocking
exclude = ["assets/**"]                            # extends built-in excludes (target, node_modules, ...)
protected = ["docs/api-contract.md"]               # extra files agents may not edit
allow_suppressions = false
allow_suppress = ["clippy::too_many_arguments"]    # substrings of suppressions that stay allowed
clone_min_lines = 8                                # near-duplicate-code: min lines of an added block
stop_retries = 2
jscpd_min_tokens = 50
base = "auto"                                      # or "HEAD" / a ref
```

Project-specific ast-grep rules: put an `sgconfig.yml` + rules under `.slop/` in the repo; they run alongside the kit's.

## Measuring it

The benchmark lives in the source repository, not in the installed plugin: see
[eval/](https://github.com/stcksmsh/nonslop/tree/main/eval).

## Known gaps / untested

- **Tested here** (selftest or output-format probes): ast-grep, ruff, basedpyright, clippy, detekt, biome, cppcheck, selene, shellcheck, jscpd, `go vet` format.
- **Wired but untested** (no network access to them during development): gitleaks (`gitleaks dir` flags),
  golangci-lint v2 JSON flags, naga, clang-tidy with a real compile DB, tsc. If one misbehaves it fails soft
  (logged, skipped), never blocks the agent.
- Semantic checks are heuristics for Rust and Python (comments/docs/fallbacks also run on other `//`/`#` languages;
  wrappers, traits and variants are Rust/Python only). Narration that paraphrases the code with different
  names (`// add v to the total` beside `acc += v`) is missed.
- `near-duplicate-code` needs structurally identical code; a copy that was restructured is not found.
- Not detected: docstrings on non-Rust/Python languages, thin wrappers in Kotlin/TS, single-impl interfaces outside Rust.
- Hooks use `cwd` from the hook input, so they work inside agent git worktrees.
