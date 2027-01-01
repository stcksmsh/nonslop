# Go port of the PreToolUse guard: plan

I read everything from `origin/main` (6aaed66, 0.2.129). The checkout at /home/user/nonslop is older, and its guard.py differs (3,438 lines, against 3,522 on main), so builders must branch from origin/main. The plan uses the new constraint: Linux only, one binary, direct exec, no selector.

**Main points**
- **Size:** 22 small PRs. That is 1 test seam, 18 port slices, 1 parity and speed proof, 1 switch, 1 deletion.
- **Amount to port:** about 4,500 Python lines. guard.py's reachable code is about 3,180 lines, and the code it uses in other modules is about 1,300.
- **The guard alone will not fix the delay.** From hooks.json, one Bash call starts 5 Python processes:
  - slop.py pre
  - guard.py
  - log_event.py
  - session_start.py `--late`
  - context_budget.py

  Read and Grep start 3. After the switch, 4 and 2 remain. If Claude Code runs matching hooks in parallel (not verified), Bash and Edit wait on slop.py pre until that is ported too. So build one multi-command binary, and port the small PostToolUse and PostToolBatch hooks and `slop hook pre` straight after the guard.
- **Correction to the brief:** tests/test_gate_behaviour.py is not black-box. It calls `guard.Guard(...).verdict()` and `slop.bash_verdict` in-process and never spawns the guard. `slop selftest` tests slop.py, not the guard; its commands are only useful here as corpus input.

## 1. Map of the guard

**Entry:** hooks.json → `python3 launch.py scripts/guard.py` → `guard.main()` (guard.py:3479). The hook has timeout 120 and `onFailure: block`. The matcher is `Edit|Write|MultiEdit|NotebookEdit|Bash|Read|Grep`.

**Input fields read**
- `cwd`, `session_id`, `agent_id` (non-empty means subagent), `tool_name`
- `tool_input.{file_path, notebook_path, path, glob, command, run_in_background}`

**Output**
- Allow: empty stdout, exit 0.
- Deny: `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"nonslop: <reason>"}}`, exit 0.
- Internal error in a wired project: stderr line, log record, then deny, unless `SLOP_FAIL_OPEN=1`.
- Unwired project: silent.
- Malformed `.nonslop.toml`: deny, except when the coordinator is repairing that file.

**Code it reaches in other modules** (computed by following references from `main`; an estimate)

| Module | Lines used | What |
|---|---|---|
| tools/slopstop/shellcmd.py | ~576 | lexer, parser, heredocs, runners, `git_call`, `options` |
| scripts/polling.py | ~239 | CI-wait detection |
| scripts/nonslop_config.py | ~228 | config, profile, git helpers, attribution |
| scripts/machine.py | ~96 | `heavy_kind`, `enforced`, `config_path` |
| tools/slopstop/slop.py | ~81 | `write_targets`, `hooks_path_reason`, `config_keys`, `CODE_WRITES`, `PY_ARGV`, `prints_lines` |
| scripts/slices.py | ~71 | `load`, `all_records`, `merge_blockers`, `review_holds`, `symlink_on_way` |
| scripts/log_event.py | 11 | `append` |

`launch.py` (102 lines) is not ported. It exists only for Python's compile cache and load failures. `slop.wired_child` is also needed but my trace missed it because it is a lazy import (nonslop_config.py, `wired_child`).

**Rule families in guard.py**

| Rule id | Where | ~Lines |
|---|---|---|
| secret-read | 285–995, 3182–3195, 3409–3470 | 780 |
| slice-guard (naming nonslop) | 1000–1356 | 357 |
| destructive-git | 1357–1419, 1545–1720, 2111–2634 | 700 |
| merge-guard, github-write | 1722–1764, 2635–2990 | 400 |
| path-guard, slice records, symlink-guard | 1420–1519, 1765–2110 | 445 |
| places, chains, dispatch | 3000–3408 | 400, mixed with the next row |
| heavy-build, ci-polling, attribution, stdin-wait, guard-timeout | 797–826, 3039–3120, 3205 | 120 |

**State read**
- Files:
  - `.nonslop.toml` (also `origin/<default>:.nonslop.toml`), `machine.toml`
  - slice records under `<scratch>/nonslop/`, commit message files, `.pem`/`.key` contents
  - directory walks for symlinks (cap 200,000 entries) and for secrets (cap 2,000)
  - the plugin's own file tree
- Env: `HOME`, `CDPATH`, `GH_REPO`, `GH_HOST`, `SLOP_FAIL_OPEN`, `NONSLOP_SIDE`, `CLAUDE_CODE_REMOTE`, XDG variables.
- Writes: `guard.jsonl` and `merge-guard.jsonl`.

**Subprocesses: only `git` and `gh`**
- `git_out`: 20 s timeout. `Guard.run`: 40 s. `judged`: 5 s limit.
- `Guard.__init__` always runs two: `rev-parse --show-toplevel` and `rev-parse --git-common-dir`.
- `gh api` runs for merges only: pull, repo, compare, check-runs, status, and the other repo's config.
- Total budget is 60 s (`CHECK_BUDGET`), then deny `guard-timeout`.

## 2. Tests

**Black-box: spawns guard.py with JSON on stdin**

Counts are my static estimate of spawns (loops over literal lists multiplied out). One check often spawns two or three times, so these are not check counts. I did not run the tests, because they write files, and CI logs do not print totals.

| File | Spawns |
|---|---|
| test_hooks_guard (includes `test_hooks.test_guard`) | ~1,100 |
| test_polling | ~230 |
| test_guard_push | ~150 |
| test_hooks_chains | ~120 |
| test_hooks | ~86 or more |
| test_guard_stdin | ~81 |
| test_attribution | ~19 |
| test_hooks_chain_limits | ~8 |
| test_guard_writes | 57 call sites, many in loops; not resolved |
| test_guard_false_refusals | loops not resolved |
| test_pr_base, test_review_carries | ~12 and ~2 merge calls |
| test_config_seen | 1 |
| test_launch | through hooks.json |

Roughly 1,900 or more spawns over 14 files.

**In-process: imports Python**
- Verdict-only, convertible: `test_gate_behaviour.guard_hit`, `test_shell_reader.judge` (~310 calls).
- Internals, which need Go unit tests instead:

| File | What it touches |
|---|---|
| test_hooks:393,397,1522 | `glob_secret`, `Guard` |
| test_hooks_guard:173,188 | `pattern_files`, patched `scandir` |
| test_gate_behaviour:142,241–318 | `SH.parse`, `SH.options`, `gh_api_parts`, `merged_pr` |
| test_shell_reader:81 | `OutOfTime` |
| test_polling:204–237 | patched `polling.reason` |
| test_ci_wait:266 | `ci_problem` twin |

**The seam: one env var, `NONSLOP_GUARD`**
- `harness.guard_command(plugin=PLUGIN)` returns `[python, plugin/scripts/guard.py]`, or the named binary.
- It replaces the hard-coded spawns in 8 files: test_attribution, test_config_seen, test_guard_push, test_guard_writes, test_hooks, test_hooks_guard, test_polling, test_pr_base. All other spawning files go through these.
- test_guard_writes passes a copied plugin. The Go binary must therefore take its plugin root from `CLAUDE_PLUGIN_ROOT`, falling back to its own location.

**Differential mode: `NONSLOP_GUARD_DIFF=<binary>`**
1. The harness runs Python, and that result is what the test asserts on.
2. It immediately runs Go on the same stdin, cwd and env, while the repo is in the same state. Replaying a file of cases afterwards would not work, because most cases depend on git state.
3. It compares parsed stdout: allow or deny, and the full reason text.
4. It takes the rule id from the last line Python added to `guard.jsonl` or `merge-guard.jsonl`, then removes the line Go added, because test_hooks:620 and 722 read the log.

A `PENDING` table in the harness lists what is not ported, by rule and optional reason pattern.
- Go denies where Python allows: always a failure.
- Python denies with a pending rule: counted and printed.
- Anything else that differs: failure.

Each slice deletes its `PENDING` entries, which makes them strict. No extra code goes into the binary for this.

**Corpus:** `tests/guard_corpus.py` runs both guards over commands in one fixed repo, as main session and as subagent, with a fake offline `gh` on PATH. Sources:
- string literals from the tests
- the selftest commands
- mutations (quotes, `;`, `&&`, heredoc, `bash -c`)
- optionally, a local JSONL of real transcript commands given by path, never committed because it can hold secrets

**Allowed text differences** (fixed and listed in the harness): TOML parser messages inside a ConfigError, and Python exception names in "internal error".

## 3. Layout

```
go.mod                 module github.com/stcksmsh/nonslop, pinned toolchain go1.27.5
cmd/nonslop-hook/      main.go: switch on os.Args[1] ("guard"; later "slop-pre", "late", ...)
internal/hook/         stdin JSON, deny JSON, panic -> crash deny, JSONL log
internal/config/       .nonslop.toml, profile, start dir, wired_elsewhere, state dir
internal/pypath/       Python path, glob and fnmatch semantics (section 5)
internal/gitx/         git and gh with timeouts, lazy top/main roots
internal/shell/        port of shellcmd.py, imports nothing of ours; slop will reuse it
internal/secret/ internal/machine/ internal/polling/ internal/slices/
internal/guard/        places, rules, verdict order
plugin/hooks/nonslop-hook    the committed linux/amd64 binary, added only by the switch slice
```

- **Binary location: `plugin/hooks/`, not `plugin/bin/`.** `bin/` is on the Bash tool's PATH. `hooks` is already in `PLUGIN_GATE_DIRS` (guard.py:1619), so the guard's gate-file suffix rule covers it; `bin` is not in that list.
- **The binary must be committed**, because a marketplace install has no build step. Expect a few MB per release (not measured; the plugin is 1.2 MB today). Commit it only when a shipped version changes, never in port slices.
- **Build:** `CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -buildvcs=false -ldflags='-s -w -buildid='`. CI rebuilds and compares bytes.
- **One dependency:** a TOML parser, since Go's stdlib has none. I suggest `github.com/BurntSushi/toml`, pinned and vendored, with its licence in THIRD_PARTY.md. Version and licence not checked.

**Speed rules from the first slice**
- No package-level `regexp.MustCompile`; compile on first use.
- Nothing imports `net/http`.
- Work out the worktree and main roots only when a rule asks. Python runs both git calls even for Read, where no rule uses them.
- Use string scans where a regex is trivial.

## 4. Slices

All port slices share these:
- **D1:** `go vet ./... && go test ./...` passes, with table tests for the ported functions.
- **D2:** `NONSLOP_GUARD_DIFF=<bin> python3 tests/<named file>.py` ends with 0 mismatches, and the named `PENDING` entry is gone. To prove it bites, break one Go rule and show that the same command fails.
- **Scope:** usually 3–6 files: the Go package, its test, `internal/guard`, `tests/harness.py`.
- No shipped file changes, so no version bump until slice 21.

| # | Title and what it ports | Paths | Specific done-means | Risk |
|---|---|---|---|---|
| 1 | Tests can name the guard command | tests/harness.py and the 8 files above (9) | `NONSLOP_GUARD=/bin/true python3 tests/test_guard_push.py` fails; `python3 tests/run_all.py` passes; no `"guard.py")]` spawn is left outside harness.py (grep) | low |
| 2 | Go guard answers in unwired and broken projects: stdin, config, profile, `start_dir`, `wired_elsewhere`, log, crash deny, diff mode, CI Go step | go.mod, go.sum, cmd/, internal/hook, internal/config, harness.py, ci.yml, .nonslop.toml (~10; vendored files extra) | malformed, missing and unwired cases in test_guard_writes match; a forced panic gives a deny; CI fails on a broken Go test | medium: TOML, config types |
| 3 | Read and Grep of secret files: `is_secret`, `names_secret`, braces, `glob_secret`, PEM | internal/secret, pypath | Read/Grep part of test_hooks_guard; Go cases for test_hooks:393,397 | high: glob matching |
| 4 | Edit-tool path guard: `path_reason`, plugin suffixes, linked worktrees | internal/gitx, pypath, guard | Edit cases of test_hooks and test_guard_writes | medium: realpath |
| 5 | Shell reader, with stdin-wait: `_lex`, `parse`, unwrap, `git_call`, `options` | internal/shell, guard | test_guard_stdin has 0 pending; tokens equal Python's on a generated corpus | high: everything rests on it |
| 6 | Heredocs, runners and fed scripts (`commands()`), with attribution and timeout | internal/shell, guard | test_attribution commit cases; nesting and deadline cases | high |
| 7 | heavy-build | internal/machine, guard | test_machine guard cases; `enforce = false` allows | low |
| 8 | ci-polling (fails open) | internal/polling, guard | test_polling has 0 pending; a forced error allows the call | medium |
| 9 | Secret reads by readers and recursive search: 543–720, 3435 | internal/secret, guard | reader and grep/rg/ag cases of test_hooks_guard | medium |
| 10 | Secret reads in code, heredocs and variables: assigned, substituted, quoted globs, interpreter, `without_code_keys`, revisions | internal/secret, guard | `secret-read` removed from `PENDING`; test_guard_false_refusals secret half | high |
| 11 | Where each part runs (places, chained, walk, hint) and shell writes | internal/guard | test_hooks_chains; write half of test_guard_writes | high: order and doubt rules |
| 12 | Removals: worktrees with unsaved work, slice records | internal/guard, internal/slices | removal cases of test_guard_writes | medium |
| 13 | symlink-guard, including the 200,000-entry walk | internal/guard | link cases, with the cap case at test_hooks_guard:666 | medium |
| 14 | Destructive local git: reset, clean, stash, add, aliases, hooksPath, GIT_CONFIG | internal/guard | `test_hooks_path_one_step`; test_shell_reader destructive cases | medium |
| 15 | History rewrites | internal/guard | amend, rebase, filter-branch and pull cases | high: git state |
| 16 | Pushes and branch loss | internal/guard | test_guard_push non-merge cases; `destructive-git` removed from `PENDING` | high |
| 17 | slice-guard: naming nonslop | internal/guard | `slice-guard` removed; test_guard_false_refusals has 0 pending | high: lookarounds, counting |
| 18 | `gh api` and GraphQL | internal/guard | `github-write` removed; encoded-path tests | medium |
| 19 | Merge readiness: pull, pin, base, CI, records | internal/guard, internal/slices, gitx | test_pr_base, test_review_carries, test_attribution merge cases; `PENDING` is empty | medium |
| 20 | Parity and speed proof: corpus runner, latency script, in-process verdict tests go through the seam | tests/guard_corpus.py, tools/hook_latency.py, harness, test_gate_behaviour, test_shell_reader, ci.yml | see below | medium |
| 21 | **Switch** to the binary | see below | see below | high |
| 22 | Delete guard.py | see below | see below | medium |

**Slice 20 done means**
1. `NONSLOP_GUARD=<bin> python3 tests/run_all.py` passes.
2. The corpus (at least 5,000 distinct cases) has 0 mismatches, and the command exits 1 on one.
3. Latency is reported as in section 6.

The Python-only unit checks and the Python-loading checks in test_guard_writes:415–470 are skipped when the binary is in use. Each skip must name its Go test.

**Slice 21, switch**

Scope:
- plugin/hooks/hooks.json, plugin/hooks/nonslop-hook
- tests/test_plugin_layout.py (its regex demands `python3 "..."`), test_launch.py, test_hooks.py (line 1720 searches hooks.json for guard.py)
- plugin.json version, CHANGELOG.md, docs/reference/workflow.md, docs/reference/compatibility.md, ci.yml

The entry becomes:
```json
{"type":"command","command":"${CLAUDE_PLUGIN_ROOT}/hooks/nonslop-hook","args":["guard"],"timeout":120,"onFailure":"block"}
```
Done means:
1. test_launch runs the exact `command` and `args` without a shell and gets a deny for a force push.
2. CI's rebuild equals the committed file (`cmp`), and git records it as mode 100755.
3. In a real Claude Code session with this plugin, a forbidden call is refused and an allowed one runs.
4. The p95 latency target is met.

Before merging, also test by hand what happens when the binary is missing or not executable. I expect `onFailure: block` to refuse every matching call, in unwired projects too (not verified). Rollback is reverting this one PR.

**Slice 22, delete**
- Delete `plugin/scripts/guard.py` and its Python unit checks, and drop diff mode.
- Keep shellcmd.py, polling.py (if anything else uses it), slices.py, machine.py and nonslop_config.py: slop.py and the CLI still import most of them.
- test_ci_wait's twin check must compare against a shared fixture file instead of `Guard.ci_problem`.
- Done when `git grep -n "import guard\|guard\.py" -- plugin tests` is empty and all gates pass.

**Dependencies:** 1→2→3→4, 5→6. Slices 7, 8, 9, 10 and 11 can run after 6, two at a time. Slices 12–16 need 11. Slice 19 needs 18. Nothing is stacked: each starts from merged main.

**While this runs, freeze guard rule changes.** Any change to guard.py must land in both languages.

**Project rules to update in slice 2:** the `.nonslop.toml` note "Scripts are stdlib-only Python 3.11+", the same line in CONTRIBUTING.md, and a Go gate in `[verify].run`.

## 5. Hard to port faithfully

**Regex** (99 `re` calls in guard.py, 40 of them `fullmatch`)

| Feature Go lacks or changes | Count and examples |
|---|---|
| Lookahead | guard.py 9 lines: 108, 115, 128, 199, 201, 268, 1339, 2379, 2605; shellcmd.py:58; machine.py:93; polling.py:21, 31, 183 |
| Lookbehind | guard.py 5 lines: 115, 128, 199, 201, 219; shellcmd.py:58; machine.py:93; polling.py:31 |
| Backreference | none in guard.py; shellcmd.py:227 and 408, `(['"]?)...\1` |
| Possessive `*+` | guard.py:134 |
| `\w \d \s \b` are Unicode in Python, ASCII in Go | 39 lines in guard.py |
| `$` also matches before a final newline in Python | use `\z` or `\n?\z` deliberately; attribution uses MULTILINE |
| IGNORECASE Unicode folding | guard.py:140, 142, 217 |

Write the lookaround patterns as small hand scanners. Do not add a backtracking regex library: it is slower and another dependency. I counted only guard-reachable files; slices.py has more lookarounds, but in brief parsing the guard does not use.

**shlex**
- `shlex.shlex(posix=False, punctuation_chars=True)` with `whitespace_split` at guard.py:892 is the worst one. Port that state machine exactly.
- `shlex.split`: guard.py:2177, shellcmd.py:407.
- `quote`/`join`: guard.py:2173, 3050, 3249, 3294, 3362.

**Inline code:** there is no `ast` parsing in the guard, which is good. It uses string scanning: `string_spans` (974), `CODE_NAME`, `CODE_KEY`. Portable, but order-sensitive.

**Paths: about 50 lines, and the most dangerous part.** Go's `filepath.Join` removes `..` lexically and does not restart at an absolute second part; Python does neither.
- `filepath.EvalSymlinks` fails on missing files; `os.path.realpath` does not.
- `filepath.Glob` matches dotfiles (Python's `glob` does not).
- `filepath.Match` differs from `fnmatch` on `/` and `[!x]`.

Hence `internal/pypath`, with its own tests. Forbid raw `filepath.Join`, `Clean` and `Glob` in the rule packages.

**Strings and JSON**
- Lengths count characters, not bytes: `MAX_TRACKED`, `[:300]`, `[:200]`, `[:1_000_000]`.
- `splitlines`, `split()` and `isdigit` are Unicode-aware.
- Decode hook JSON to a map, not a struct: Go matches struct keys case-insensitively. Go also replaces lone surrogates.

**Behaviour carried by Python itself**
- A wrongly typed config value (`env = "x"`) raises and so denies. Go must deny too, never use a default.
- `repr(simple)` is used as a map key at 3249–3345 and excludes `heredocs` and `prefix`. Build an explicit key.
- `Expanded` is a `str` subclass that marks substituted words. In Go it must be a struct `{Text, Expanded}` from slice 5 on; adding it later touches everything.
- Regex time limits disappear in Go, but the deadline checks must stay.

## 6. Latency

**Baseline I measured here** (4-core Xeon 2.1 GHz VM, n=25, older checkout with warm .pyc files, straight exec; noisy). My numbers are higher than the brief's ~80 ms; re-measure on the owner's machine.

| Call | p50 ms | p95 ms |
|---|---|---|
| Guard: Read, wired | 131 | 180 |
| Guard: Bash `ls` | 113 | 164 |
| Guard: unwired Read | 98 | 103 |
| `python3 -c pass` | 25 | 34 |
| one `git rev-parse` | 1.9 | 7.5 |
| `/bin/true` (floor of the method) | 1.5 | 5.5 |

So bare interpreter start is about 25 ms of this. Most of the rest is probably importing modules, since the unwired call already costs 98. Go removes both.

**Targets (my estimate, no binary built):**
- Read, Grep and unwired calls: p50 about 2–3 ms.
- Bash calls with no git rule: about 3 ms, or 5–7 ms when both root lookups are needed.
- Calls that run `gh` stay bound by the network.

If the git calls still show after slice 20, read `.git` and `commondir` directly in Go. Do that as its own slice, because it replaces git's own rules.

**Method:** `python3 tools/hook_latency.py --old "<python command>" --new "<binary> guard" -n 200`
- Use `time.perf_counter()` around a direct spawn without a shell, alternating old and new, after 10 warm-up runs.
- Cases: unwired Read, wired Read, Edit, Bash `ls`, Bash `git status && git diff | head`, `git commit -m x`, a 16 KB command, a deny.
- Report p50, p95, max and git spawns per case, plus the `/bin/true` floor, CPU and commit.
- Gate in slice 21: p95 of allowed Read and Bash `ls` at most 10 ms on the owner's machine. In CI, check only that Go is at least 5 times faster, because CI timing is noisy.
- Also time a whole tool call in a real session before and after. That is the number the owner feels, and the remaining Python hooks will dominate it.

## Not verified
- That exec-form `args` and `onFailure` behave as described with a missing binary; whether hooks run in parallel; whether `CLAUDE_PLUGIN_ROOT` is set in the hook's environment.
- Go binary size and start time (read-only task, so I built nothing).
- Exact runtime check counts. Slice 1 should print them.
- That amd64 is the only architecture needed. This container is x86_64. With `onFailure: block` a machine of another architecture would probably have every matching call refused. Confirm before slice 21.


### Critical Files for Implementation
- /home/user/nonslop/plugin/scripts/guard.py
- /home/user/nonslop/plugin/tools/slopstop/shellcmd.py
- /home/user/nonslop/plugin/scripts/nonslop_config.py
- /home/user/nonslop/tests/harness.py
- /home/user/nonslop/plugin/hooks/hooks.json
