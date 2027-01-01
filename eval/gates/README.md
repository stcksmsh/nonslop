# Planted bugs in the gates

> **Covers:** `eval/gates/`: 23 bugs planted in the gate code, which of them the tests catch, and a replay of commands the gates refused. **Read when:** you change or quote these numbers, or write tests for the guard, shell reader, slice records or finish checks.

The gate code (guard, shell reader, slice records, finish checks) decides what an agent may do. `visible/` holds 23 patches, each planting one bug in that code. `run.py` first runs every test file and the slop selftest on the unchanged tree; a file that fails or times out there is skipped for every patch, so it cannot count. It then applies each patch in a disposable worktree and runs the remaining files until one fails, runs that file once more, and counts the catch only when a check that failed the first time fails again. The tests print a check's name and its detail on one line with nothing to tell them apart, so what is compared is the failure line with paths, commit ids and numbers blanked. A failure whose detail holds other changing text therefore counts as a different one, and the patch is reported `flaky` rather than caught.

A second, held-out set lives on the branch `claude/gate-mutants-heldout`, for a later measurement. **Whoever writes tests against the visible set must not fetch or read it.**

## Results

Run on 2026-12-31 against commit `756ef282f3659ef461e3f028f539fb5994203750` with `--jobs 3`: **17 caught, 6 missed, 0 flaky, 0 unfinished**. No test file failed or timed out on the unchanged tree. Per patch: [visible-result.json](visible-result.json). This run was made before the runner compared checks: it counted a catch when the same file failed again. Its `commit` field was added by hand afterwards.

Wall time was 2 h 25 min on a 4-CPU cloud container that other work also used: 113 min, then a deliberate Ctrl-C after 22 patches, then 32 min resumed with `--out` for the last one. The self-check ran beside the resumed part.

| Gate file | Planted | Caught | Missed |
|---|---|---|---|
| `plugin/scripts/guard.py` | 7 | 6 | 1 |
| `plugin/scripts/done_check.py` | 3 | 3 | 0 |
| `plugin/scripts/slices.py` | 3 | 3 | 0 |
| `plugin/scripts/slice_cli.py` | 1 | 1 | 0 |
| `plugin/scripts/gates.py` | 1 | 0 | 1 |
| `plugin/tools/slopstop/shellcmd.py` | 5 | 2 | 3 |
| `plugin/tools/slopstop/slop.py` | 3 | 2 | 1 |
| Total | 23 | 17 | 6 |

The six that no test caught:

| Patch | Planted fault |
|---|---|
| `03-hash-inside-word` | the shell reader takes a `#` inside a word as the start of a comment |
| `06-hooks-path-case` | `core.hooksPath` is matched only in lower case |
| `08-api-path-escaped` | an API path is no longer percent-decoded before it is judged |
| `12-gate-pass-reused-on-dirty-tree` | a tree with uncommitted changes is no longer treated as dirty when gate passes are reused |
| `13-tab-heredoc-end` | a tab-indented end line no longer closes a `<<-` heredoc |
| `21-attached-value-eats-next` | an option with its value attached also consumes the next argument |

2026-12-31: the six were missed on `756ef28`, and [tests/test_gate_behaviour.py](../../tests/test_gate_behaviour.py) was written against their behaviour. Run again on those six alone, on commit `b0e1c430c736c8475cb0cf7760e2ebbc734f18a9` with `--jobs 3`, that file caught all six: [after-tests-result.json](after-tests-result.json). Wall time was 32 min on a 4-CPU cloud container. The other 17 were not run again, so there is no new total for the 23, and the tests were written with these patches in view. The measurement on the held-out set is still to come.

"Caught" means that at least one test file failed with the fault planted. The run stops at the first one, so it does not say which other files would fail, or that the failing check was written for that fault. "Missed" means that every test file and the selftest passed. These are 23 hand-made faults, not a coverage measure of the gate code.

## How to run

```sh
python3 eval/gates/run.py eval/gates/visible --jobs 3 --out .claude/tmp/visible-result.json
python3 eval/gates/run.py --selfcheck --jobs 3
```

The patches are applied to `--rev` (default `origin/main`). A patch that does not apply stops the run with exit code 1. Stop a run with Ctrl-C and repeat the command to resume it from `--out`; the file records the commit, and resuming against another one is refused, so pass the recorded commit as `--rev` if `origin/main` has moved. `--only 03,13` runs some patches. `--selfcheck` runs an empty patch (must be missed), a syntax error in `guard.py` (must be caught), a patch against a line that does not exist (must be refused), a stand-in test file that fails a different check on the repeat (must be flaky) and leaves a process in a session of its own (must be killed) and a resume of another commit's results (must be refused); the empty patch runs the whole suite.

As root, `tests/test_launch.py` fails two read-only-folder checks, and a failing file never counts as a catch. The run above dropped that privilege first, by putting `setpriv --bounding-set -dac_override,-dac_read_search` before the command.

## refusals/

`refusals/` records a replay of real tool calls through the two PreToolUse hooks, measured on `fdd1f12` (0.2.124). In one agent's reading, raw input deleted: 81 transcripts with 5611 Bash calls held 226 refusals, of which 192 were false, 23 doubtful and 11 correct; 6528 distinct calls were replayed and 231 refused. [report.md](refusals/report.md) lists the causes, and `guard-names.md` and `slop-false-refusals.md` are briefs for fixing them. The scripts do not run as committed: their input and some modules they import are not here.
