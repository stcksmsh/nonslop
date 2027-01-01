# Quickstart: one slice on a toy project

> **Covers:** a hands-on walkthrough on a ten-line toy project: install, `nonslop init`, `slice new`, a sloppy commit caught by the gates, `slice verify`, review and `slice status`. **Read when:** you are new to the plugin, or want to see real output of the gates and slice commands before wiring a project.

This walks a stranger through nonslop end to end on a ten-line Python project: install, wire the project, write a slice brief, let a sloppy commit through, watch the gates catch it, fix it, verify, review, and read the status. It takes about five minutes and needs no GitHub account: the project's `origin` is a bare repository on your disk.

In real use you do not type most of this. You tell the coordinator in Claude Code what you want; it writes the brief and runs `slice new`, a builder subagent writes the code in its own worktree and pushes it, and the coordinator runs `slice verify`, hands the diff to a reviewer and records the verdict. Here you play both parts by hand, in one checkout, so you can see what each gate does and what it prints.

Every command below comes from a scripted run of this walkthrough, and so does the output, trimmed where marked. Paths and commit hashes will differ on your machine.

## 1. Install

Python 3.11+, git and Claude Code. Then the two steps from the [README](../../README.md#install):

1. Once per user, in your shell:

   ```sh
   claude plugin install nonslop --marketplace stcksmsh/nonslop --scope user
   ```

   ```
   ✔ Successfully added marketplace: nonslop (declared in user settings)
   Installing plugin "nonslop@nonslop"...✔ Successfully installed plugin: nonslop@nonslop (scope: user)
   ```

   Then start Claude Code, or run `/reload-plugins` in a session that is already open.

2. Once per project, in Claude Code inside the repository: `/nonslop:wire`. This walkthrough does step 2 by hand instead (section 3), so you can see each command it runs.

The CLI is on PATH only inside Claude Code's Bash tool. In your own shell, this function (bash or zsh) runs the newest installed copy:

```sh
nonslop() { "$(ls -d "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/plugins/cache/nonslop/nonslop/*/ | sort -V | tail -1)cli/nonslop" "$@"; }
```

## 2. A toy project

A bare repository stands in for GitHub, and `demo` is your checkout:

```sh
git init -q --bare origin.git
git clone -q origin.git demo
cd demo
git config user.email demo@example.com
git config user.name demo
mkdir -p src tests
printf 'def add(a, b):\n    return a + b\n' > src/calc.py
cat > tests/test_calc.py <<'PY'
import sys
import unittest

sys.path.insert(0, "src")
from calc import add


class T(unittest.TestCase):
    def test_add(self):
        self.assertEqual(add(2, 3), 5)


if __name__ == "__main__":
    unittest.main()
PY
printf '__pycache__/\n' > .gitignore
git add -A
git commit -qm init
git branch -M main
git push -q origin main
```

Ignore build output like `__pycache__/` from the start. Otherwise the test run leaves untracked files, and `nonslop status` reports the checkout `DIRTY`: "worktree holds work that is nowhere else".

## 3. Wire it

```sh
nonslop init
```

```
  create  /tmp/qs/demo/.nonslop.toml
  warn    no gates in [verify].run or [done].run: slice verify proves only the slop checks; a project without CI also sets [merge] allow_no_ci = true
  create  /tmp/qs/demo/.claude/settings.json
  create  /tmp/qs/demo/.claude/settings.local.json
  ignore  .claude/tmp/
  ignore  .claude/settings.local.json

Next: fill in [commands] in .nonslop.toml, review .claude/settings.json,
then open a pull request with both so every worktree sees them once it is merged.
```

`.claude/settings.json` is shared: it gets the deny rules and the plugin entry. The allow rules go into `.claude/settings.local.json`, which stays yours and out of git, so each teammate runs `nonslop init` for their own. When `init` cannot read or merge a file it would change, it names the file, exits 1 and writes nothing.

The `warn` line goes away once you set `[verify].run` below. If your user settings already enable a nonslop plugin under another name, such as the claude.ai-synced `nonslop@synced`, `init` also prints a `skip` line and leaves `nonslop@nonslop` out of `.claude/settings.json`.

Open `.nonslop.toml` and set three values. The test command, the list of gates that `nonslop gates` and `slice verify` run, and the state file the coordinator keeps:

```toml
[commands]
test = "python3 -m unittest discover -s tests"

[verify]
run = ["test"]

[state]
file = "STATE.md"
```

Commands run without a shell, so no pipes or `&&`; wrap anything complex in a script. Create the state file with the headings the coordinator uses, then commit the wiring to the default branch:

```sh
printf '# State\n## Goal\n## Done\n## In flight\n## Next\n## Owner only (tags, releases, public)\n## Decisions\n## Hard-won facts\n' > STATE.md
git add .nonslop.toml .claude/settings.json .gitignore STATE.md
git commit -qm "Wire nonslop"
git push -q origin main
```

Commit before you run any check. Agents may not edit `.nonslop.toml` or `.claude/settings.json`; until they are committed, they are a change to a gate file and every check reports them as `gate-tampered`.

## 4. Check the wiring

```sh
nonslop doctor
```

```
project   /tmp/qs/demo
side      laptop (profile.laptop: none in .nonslop.toml)
command   test: python3 -m unittest discover -s tests
done      require=[] run=[] auto_clean=False
merge     guard=True require=['verify', 'review', 'ci'] allow_no_ci=False
guard     secret_read=True
note      origin is a local path, not on GitHub: the coordinator workflow (pull requests, `ci`, merging) needs GitHub and `gh`; the rules, the guard and the slop checks still apply, and the finish checks skip the pull request
state     STATE.md (present)
plugin    nonslop@nonslop <installed> scope=user enabled=True; this copy <this copy>
note      compaction: no auto-compact window is set; add "autoCompactWindow": 250000 to <home>/.claude/settings.json, or run `/autocompact 250k`
--- slopstop
repo: /tmp/qs/demo
languages: python
  [ok] ast-grep
  [--] basedpyright|pyright
  [ok] git
  [--] gitleaks
  [--] jscpd
  [ok] ruff
  [--] vulture

missing tools are skipped silently; install one-liners are in tools/slopstop/README.md.
```

`side` is `cloud` in a Claude Code cloud session (`CLAUDE_CODE_REMOTE=true`), else `laptop`; see [workflow.md](../reference/workflow.md#cloud-and-laptop). `[--]` marks an optional checker that is not installed; its rules are skipped. This machine had `ast-grep` and `ruff` but not `pyright`. On the `plugin` line, `<installed>` and `<this copy>` stand for the installed version and the version of the copy you ran.

```sh
nonslop gates
```

```
nonslop: gates passed
```

Before it runs the gates, `slice verify` waits on the machine gate, up to 10 minutes, when the machine gate fails (low memory, disk space, high load, or battery); `nonslop gate` shows which check fails.

A project without CI has nothing for the merge guard to wait on: put its test and lint commands in `[verify].run` and set `allow_no_ci = true` under `[merge]`. `nonslop init` warns while both `[verify].run` and `[done].run` are empty.

## 5. Write a brief and open the slice

The coordinator writes one brief per slice. `## Task`, `## Branch`, `## Scope` with `In:` paths, and a `## Done means` list of checkable items are required (the coordinator numbers them, `slice new` also takes `-` or `*` bullets); the other sections are what a builder who has never seen the project needs. Briefs go under the scratch directory, which `init` git-ignored:

```sh
mkdir -p .claude/tmp
cat > .claude/tmp/brief.md <<'MD'
# Subtract

## Task
Add a subtract function.

## Branch
claude/subtract, from origin/main

## Requires
nothing

## Scope
In:  src/calc.py, tests/test_calc.py
Out: everything else

## Facts
none

## Constraints
none

## Edges
none

## Deliverables
Ready pull request.

## Done means
1. `sub(5, 3)` returns 2; `python3 -m unittest discover -s tests` fails when it does not.
MD
nonslop slice new .claude/tmp/brief.md
```

```
ok  claude/subtract: 1 done item(s), scope src/calc.py, tests/test_calc.py
```

`slice new` refuses a brief whose "Done means" is missing, is not a list of checkable items (numbered, or bulleted with `-` or `*`), or has an item that is just "works" or "tests pass", a branch without the `claude/` prefix, a scope that overlaps another open slice, and a new slice once `[slice] max_in_flight` slices (default 1) are open. It writes the slice record that verify and review add to.

## 6. A sloppy builder commit

Now play the builder, badly. In real use this happens in the builder's own worktree under `.claude/worktrees/`; here it is a branch in your checkout:

```sh
git switch -qc claude/subtract
cat >> src/calc.py <<'PY'


def sub(a, b):
    try:
        return a - b
    except Exception:
        return None


def sub_v2(a, b):
    return sub(a, b)
PY
```

and in the test file, import `sub`, add a test for it, and skip the existing test:

```diff
-from calc import add
+from calc import add, sub


 class T(unittest.TestCase):
+    @unittest.skip("flaky")
     def test_add(self):
         self.assertEqual(add(2, 3), 5)

+    def test_sub(self):
+        self.assertEqual(sub(5, 3), 2)
+
```

```sh
git add src/calc.py tests/test_calc.py
git commit -qm "Add sub" -m "The calculator needs subtraction."
git push -q origin claude/subtract
```

The tests still pass. That is the point: a skipped test and a swallowed error are invisible to a green test run.

## 7. The gates catch it

`nonslop check` is what an agent would be told now, about the lines added since the default branch:

```sh
nonslop check
```

```
slopstop: 6 blocking, 2 advisory
  src/calc.py:8  [silent-fallback] broad except swallows the error  -> catch the specific error, or log it and say why continuing is correct
  src/calc.py:8  [ruff:BLE001] Do not catch blind exception: `Exception`
  src/calc.py:12  [versioned-name] versioned/hedged name `sub_v2`  -> replace the original instead of adding a variant
  src/calc.py:12  [thin-wrapper] `sub_v2` only forwards to `sub` and is used 0x  -> call `sub` directly and delete `sub_v2`
  src/calc.py:12  [variant-of-existing] `sub_v2` sits next to existing `sub`  -> change `sub` in place instead of adding a variant
  tests/test_calc.py:9  [suppression-added] suppression/skip added: @unittest.skip("flaky")  -> fix the underlying issue; suppressions need human approval
  src/calc.py:8  [py-except-fallback] (advisory) Exception turned into a silent default value  -> let it raise, or handle the specific exception and log it
  src/calc.py:12  [py-forwarding-wrapper] (advisory) Function only forwards its arguments to another call  -> call the target directly
```

The `ruff:` line appears only where `ruff` is installed, and the advisory lines (which do not fail the check) only where `ast-grep` is; the other five blocking lines come from slopstop itself. In Claude Code a builder hears about this while it works: an edit that adds the `@unittest.skip` is denied before it lands, findings on an edited file are fed back after each edit (an advisory once per session), and the full check runs again when the builder tries to finish.

`nonslop slice verify` is what the coordinator runs on the pushed commit. It checks out that commit in a fresh worktree and runs the slop checks, the `[verify].run` gates, the scope from the brief, and whether the branch contains the current default branch. What the builder said it ran is not consulted.

```sh
nonslop slice verify claude/subtract
```

```
FAIL slop checks: src/calc.py:8  [silent-fallback] broad except swallows the error  -> catch the specific error, or log it and say why continuing is correct
FAIL slop checks: src/calc.py:8  [ruff:BLE001] Do not catch blind exception: `Exception`
FAIL slop checks: src/calc.py:12  [versioned-name] versioned/hedged name `sub_v2`  -> replace the original instead of adding a variant
FAIL slop checks: src/calc.py:12  [thin-wrapper] `sub_v2` only forwards to `sub` and is used 0x  -> call `sub` directly and delete `sub_v2`
FAIL slop checks: src/calc.py:12  [variant-of-existing] `sub_v2` sits next to existing `sub`  -> change `sub` in place instead of adding a variant
FAIL slop checks: tests/test_calc.py:9  [suppression-added] suppression/skip added: @unittest.skip("flaky")  -> fix the underlying issue; suppressions need human approval
FAIL claude/subtract at 489d93372: 6 failure(s)
```

followed by one JSON line for scripts. Each blocking finding is one `FAIL slop checks:` line and counts as one failure; advisory findings are not listed. Verify also checks the commit messages, which is why the commits above say why in a body. The result is written to the slice record against that commit.

## 8. The fix

The builder gets the findings and fixes the cause: `sub` without the fallback, no `sub_v2`, the skip removed.

```sh
git checkout -q main -- src/calc.py tests/test_calc.py
printf '\n\ndef sub(a, b):\n    return a - b\n' >> src/calc.py
```

and the test file gets only the import and the new test:

```diff
-from calc import add
+from calc import add, sub
 ...
+    def test_sub(self):
+        self.assertEqual(sub(5, 3), 2)
+
```

```sh
git add src/calc.py tests/test_calc.py
git commit -qm "Add sub without the fallback" -m "The fallback hid errors, and the new function has a test."
git push -q origin claude/subtract
nonslop slice verify claude/subtract
```

```
ok  claude/subtract verified at 50dd04a26 (slop tools missing: basedpyright|pyright, gitleaks, jscpd, vulture)
```

followed by the JSON line.

## 9. Review

A reviewer subagent with fresh context reads the diff against the brief's numbered items and returns `clean`, `minor` or `must-fix` for a specific commit. The coordinator records it with that commit's sha; a verdict for a commit that is no longer the branch head is refused as stale.

```sh
nonslop slice review claude/subtract clean --sha "$(git rev-parse HEAD)"
```

```
ok  claude/subtract at 50dd04a26: clean (must-fix rounds so far: 0)
```

## 10. Status

```sh
nonslop status
```

```
GitHub unreadable: <gh error>
- claude/subtract @50dd04a26 | record open | verify ok | review clean | worktree /tmp/qs/demo
```

`status` reads git and GitHub, not anyone's memory. With `gh` and a GitHub `origin` each line also shows the pull request and its CI, and a `->` line under it says what to do next (open the PR, close a merged slice, escalate, resume a dead builder's worktree). Here `origin` is not on GitHub, so the first line says GitHub is unreadable and there is no pull request or CI; so this slice is verified and reviewed but would not pass the merge guard: by default it also wants CI green on the pull request.

Any new push makes the verify stale, and the review too unless the push only merged the base branch in cleanly; `status` says so.

## What happens in real use

- You run `/nonslop:coordinator` in Claude Code and describe the goal. The coordinator splits it into slices, writes each brief and runs `slice new`.
- It spawns `nonslop:builder` per slice. The builder works in its own worktree, opens a pull request (ready, not draft) and reports `DONE` or `BLOCKED`. Before its report is delivered, hooks run the slop checks and then check scope, a clean pushed tree, an open pull request and the `[done].run` gates.
- The coordinator runs `slice verify`, spawns `nonslop:reviewer`, records the verdict, waits for CI, and merges the pull request itself once all three pass, and sends you one line only when you have something to do, such as a tag, a release or a decision.
- With `[merge] coordinator = "ask"` it waits for you to say "merge 12" instead; `"auto"` is the default. Either way a hook checks the pull request first, and subagents never merge.

The roles, the brief format, the merge policy and every hook are described in [workflow.md](../reference/workflow.md).
