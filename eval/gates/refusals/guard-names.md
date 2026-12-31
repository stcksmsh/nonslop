# The guard stops refusing harmless commands that only mention a name

## Task
A replay of 6,528 real commands found 226 refusals, 192 of them false (3.4 % of Bash calls). Four causes sit in the guard: the product's name anywhere in a subagent's command (111), a secret-like word such as `self.key` in heredoc text (24), `rm`/`mv` of a variable assigned in the same command (7, plus 3 with a glob beside any symlink), and a main-checkout path that only appears in heredoc text (4). The owner: "remove false positives". Fix these causes so the harmless forms run, while everything that is refused for a real reason stays refused.

## Branch
claude/guard-names, from origin/main

## Requires
#232 merged (1ac7d78).

## Scope
In:  plugin/scripts/guard.py, tests/test_guard_false_refusals.py, tests/test_hooks_guard.py, tests/test_guard_writes.py, tests/test_guard_stdin.py, docs/reference/workflow.md, docs/INDEX.md, plugin/.claude-plugin/plugin.json, CHANGELOG.md
Out: plugin/tools/slopstop/** (the other half of the false refusals, a later slice), tests of other areas. Another session works on README.md, plugin/cli/nonslop, init.py and doctor.py texts.

## Facts
- 2026-12-31: the full findings, with a minimal input, code location, proposed fix and the dangerous neighbour for each cause, are in /home/user/nonslop/.claude/tmp/main/refusals/report.md. Its verdicts are one agent's reading and its proposed fixes are untested. Lines are for origin/main 1ac7d78.
- None of the 113 name refusals held a `slice new/review/close` call. The rule exists so that a subagent cannot record its own verdict, register, close or merge. Find in the code exactly which calls it protects before changing it.
- guard.py is 3438 lines: read with grep and offsets.
- On a root cloud container tests/test_launch.py fails two read-only-folder checks unless run under `setpriv --bounding-set -dac_override,-dac_read_search`. That is known. Another agent uses the machine for test runs: run single test files while working and the whole suite once at the end.
- plugin.json is 0.2.125; another branch may bump it too.

## Constraints
- Prefer the simplest rule that removes most of a cause over several special cases. For the name: a command that nowhere holds a word for one of the protected calls may have nothing to protect. A command that does hold one keeps the present strict reading.
- Never judge by a list of dangerous Python functions where a missed one lets a protected call through.
- Where the code cannot tell, the verdict is the one from before.
- The guard may not get slower: measure the median of 25 runs of guard.py on `git status` and on a 200-line heredoc before and after.
- No new option or configuration.

## Edges
- The protected call spelled through `timeout 9`, `env X=1`, `bash -c`, `sh <<E`, a python heredoc with subprocess or os.system, a path ending in the name, a variable holding the verb, a line continuation, quotes inside a word (`sl''ice`), a word put together or decoded in the program: refused exactly as today.
- `.env`, key files and credentials read by a heredoc's open(), pathlib or a shell command: refused as today.
- `W=.claude/worktrees/x; rm -r $W` with unsaved work, and `rm -rf .venv/lib64/*` through a link out of the project: refused as today. A variable assigned twice, conditionally or from a substitution: verdict as before.
- A heredoc that writes into the main checkout from a worktree: refused as today.

## Deliverables
PR, ready, not draft, with the table of causes: false refusals before and after, on the minimal inputs of the report.

## Done means
1. Every minimal harmless input of the report for these causes is allowed; `python3 tests/test_guard_false_refusals.py` fails on origin/main's guard.py for each.
2. Every dangerous neighbour in the report and in Edges is refused, each a case in the same test file that passes both on origin/main's guard.py and on the new one. One that origin/main already lets through is reported, not hidden.
3. The guard is not slower (the two medians, before and after, in the PR body).
4. Version, changelog and docs/reference/workflow.md say what the guard now does.
