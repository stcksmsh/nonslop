"""Run test_hooks.test_handback as its own file so run_all.py can run it in parallel, with the rule R29
cases: a BLOCKED hand-back says what the builder tried and what it needs, and hands the owner a command.

The test_handback cases live in test_hooks.py; this file gives them their own process.
"""
import importlib
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import test_hooks as t
from harness import PLUGIN, run
from test_hooks import CONFIG, check, test_handback

# done-check waits RELEASE_WAIT (120 s) for slop-stop's verdict on the same call. The cases that run done-check
# alone would sit it out on every call, so their process waits half a second (see test_hooks.test_handback).
QUICK_DONE_CHECK = f"""import functools, sys
sys.path.insert(0, {str(PLUGIN / "scripts")!r})
import done_check
done_check.released_by = functools.partial(done_check.released_by, wait=0.5)
sys.exit(done_check.main())"""


def test_self_fix(work: Path) -> None:
    """done-check refuses a BLOCKED SubagentHandback without `tried:`, `needs:` and, for an owner action, `run:`."""
    # A checkout of the test's own stands around the project, on a slice branch with a record: what a leak
    # would mark blocked. The real checkout is not read, since other sessions write to it while this runs.
    outer = work / "outer"
    project = outer / "self-fix"
    project.mkdir(parents=True)
    t.git(outer, "init", "-q", "-b", "claude/outer")
    t.git(outer, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init", "--allow-empty")
    config = project / ".nonslop.toml"
    config.write_text(CONFIG, encoding="utf-8")
    record = outer / ".claude" / "tmp" / "nonslop" / "slices" / "claude_outer.json"
    record.parent.mkdir(parents=True)
    record.write_text('{"branch": "claude/outer"}\n', encoding="utf-8")
    # Without a ceiling git finds the checkout around the project, and a BLOCKED hand-back would mark its
    # slice blocked.
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(outer)}
    before = record.read_bytes()

    def handback(message: str, n: int) -> tuple[int, str]:
        # Each call is its own agent, so earlier denials do not release a later one.
        payload = {"session_id": "sf", "cwd": str(project), "hook_event_name": "PreToolUse",
                   "tool_name": "SubagentHandback", "tool_input": {"message": message},
                   "tool_use_id": f"toolu_sf{n}", "agent_id": f"sf{n}", "agent_type": "nonslop:builder"}
        result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "done_check.py")], env=env,
                                input=json.dumps(payload), capture_output=True, text=True, check=False)
        return result.returncode, result.stderr

    full = "BLOCKED claude/x abc\n  tried: raised BASH_MAX_TIMEOUT_MS, retried twice\n  needs: decision\n"
    code, err = handback("BLOCKED\nopen: which format?", 1)
    check("R29: a bare BLOCKED hand-back is refused naming `tried:` and `needs:`",
          code == 2 and "`tried:`" in err and "`needs:`" in err and "not delivered" in err, (code, err))
    code, err = handback("BLOCKED\nneeds: decision\nopen: which format?", 2)
    check("R29: a BLOCKED hand-back without `tried:` is refused naming it",
          code == 2 and "`tried:`" in err and "`needs:` exactly" not in err, (code, err))
    code, err = handback("BLOCKED\ntried: reran the gate with a longer timeout\nopen: which format?", 3)
    check("R29: a BLOCKED hand-back without `needs:` is refused listing the allowed values",
          code == 2 and "`needs:` exactly one of decision, secret, spend, public, irreversible, physical, scope" in err
          and "`tried:` a line" not in err, (code, err))
    code, err = handback(full, 4)
    check("R29: an indented BLOCKED hand-back with `tried:` and `needs: decision` passes", code == 0, (code, err))
    code, err = handback(full.replace("decision", "scope"), 5)
    check("R29: `needs: scope` passes without `run:`", code == 0, (code, err))
    code, err = handback(full + "run: nonslop status\n", 6)
    check("R29: `run:` with `needs: decision` is allowed", code == 0, (code, err))
    code, err = handback("BLOCKED\nTRIED:\n- raised the timeout\nNeeds: Decision\n", 7)
    check("R29: field names match case-insensitively and `tried:` may be a list below", code == 0, (code, err))
    n = 10
    for need in ("secret", "spend", "public", "irreversible", "physical"):
        bare = full.replace("decision", need)
        code, err = handback(bare, n)
        check(f"R29: `needs: {need}` without `run:` is refused naming `run:`",
              code == 2 and "`run:`" in err and f"needs: {need}" in err, (code, err))
        code, err = handback(bare + "  run: gh secret set TOKEN --body \"$TOKEN\"\n", n + 1)
        check(f"R29: `needs: {need}` with a `run:` line passes", code == 0, (code, err))
        code, err = handback(bare + "run:\n```\n./setup.sh --login\n```\n", n + 2)
        check(f"R29: `needs: {need}` with a fenced `run:` block passes", code == 0, (code, err))
        n += 3
    for given in ("secret, spend", "later", ""):
        code, err = handback(full.replace("decision", given), n)
        check(f"R29: `needs: {given}` is refused listing the allowed values",
              code == 2 and "exactly one of decision, secret" in err, (code, err))
        n += 1
    code, err = handback(full + "needs: secret\n", n)
    check("R29: two `needs:` lines are refused", code == 2 and "exactly one of" in err, (code, err))
    code, err = handback("DONE 1 abc", n + 1)
    check("R29: a DONE report is not held to the BLOCKED fields", "rule R29" not in err and "Missing:" not in err,
          (code, err))

    config.write_text(CONFIG + "\n[rules]\nself_fix = false\n", encoding="utf-8")
    code, err = handback("BLOCKED\nopen: which format?", n + 2)
    check("R29: with `[rules] self_fix = false` a bare BLOCKED hand-back passes", code == 0, (code, err))
    config.write_text(CONFIG + "\n[rules]\nself_fix = 'no'\n", encoding="utf-8")
    code, err = handback("BLOCKED\nopen: which format?", n + 3)
    check("R29: a mistyped self_fix keeps the rule on", code == 2 and "`tried:`" in err, (code, err))
    check("a BLOCKED hand-back in the test's work dir leaves the surrounding checkout's slice record alone",
          record.read_bytes() == before, (record, before, record.read_bytes()))


def test_handback_worktree(work: Path) -> None:
    """A cloud builder's hand-back is judged in the worktree its report names, not in the session's clone."""
    base = work / "hbw"
    base.mkdir()
    repo = t.make_repo(base)
    (repo / ".nonslop.toml").write_text(CONFIG.replace('["clean_tree", "pushed"]', '["clean_tree", "pushed", "pr"]'),
                                        encoding="utf-8")
    t.git(repo, "commit", "-qam", "require a PR")
    t.git(repo, "push", "-q")
    # a github.com URL, so the pull request check runs; git still talks to the bare repository
    t.git(repo, "remote", "set-url", "origin", "https://github.com/o/r.git")
    t.git(repo, "config", f"url.{base / 'origin.git'}.insteadOf", "https://github.com/o/r.git")
    bin_dir = base / "fake-bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(f"#!{sys.executable}\n" + t.FAKE_GH_PR, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    pr_file = base / "pr.json"
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_PR": str(pr_file)}
    # A worktree the builder made itself, outside .claude/worktrees; the session's clone stays on main.
    tree = base / "builder-tree"
    t.git(repo, "worktree", "add", "-q", "-b", "claude/x", str(tree), "origin/main")
    (tree / "src" / "x.py").write_text("X = 1\n", encoding="utf-8")
    t.git(tree, "add", "src/x.py")
    t.git(tree, "commit", "-qm", "x")
    t.git(tree, "push", "-q", "-u", "origin", "claude/x")
    head = t.git(tree, "rev-parse", "HEAD")
    pr_file.write_text(json.dumps({"number": 1, "state": "OPEN", "headRefOid": head}), encoding="utf-8")
    config = t.nonslop_config.load_config(repo)[0]

    def handback(message: str, agent: str, cwd: Path = repo, n: int = 0) -> tuple[int, str, str]:
        payload = {"session_id": "hbw", "cwd": str(cwd), "hook_event_name": "PreToolUse",
                   "tool_name": "SubagentHandback", "tool_input": {"message": message},
                   "tool_use_id": f"toolu_{agent}{n}", "agent_id": agent, "agent_type": "nonslop:builder"}
        result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "done_check.py")],
                                input=json.dumps(payload), capture_output=True, text=True, check=False, env=env)
        return result.returncode, result.stdout, result.stderr

    def turn_ends(agent: str, message: str) -> int:
        payload = {"session_id": "hbw", "cwd": str(repo), "hook_event_name": "SubagentStop", "agent_id": agent,
                   "agent_type": "nonslop:builder", "last_assistant_message": message}
        return subprocess.run([sys.executable, str(PLUGIN / "scripts" / "done_check.py")], input=json.dumps(payload),
                              capture_output=True, text=True, check=False, env=env).returncode

    done = f"DONE 1 {head[:7]}\nbranch: claude/x\ndone: 1 -> test\n"
    code, _, err = handback(done, "w1")
    record = t.slices.load(config, repo, "claude/x")
    check("done-check judges the worktree a DONE report names when cwd is the clone on main",
          code == 0 and record.get("done_check", {}).get("sha") == head, (code, err, record))
    code, _, err = handback(done, "w8")
    check("another agent naming a branch an agent in its turn handed back from the clone is not redirected",
          code == 2 and "handed back by another builder (w1)" in err and "not on a slice branch" in err, (code, err))
    check("the branch is free once its agent's turn ends", turn_ends("w1", done) == 0
          and handback(done, "w8")[0] == 0 and turn_ends("w8", done) == 0)

    holds_file = t.nonslop_config.state_dir(config, repo) / "handback-branches.json"

    def held_by(agent: str, session: str, age: float) -> None:
        holds_file.write_text(json.dumps({"claude/x": {"agent": agent, "session": session,
                                                       "ts": time.time() - age}}), encoding="utf-8")

    held_by("ghost", "other-session", 0)
    code, _, err = handback(done, "w11")
    check("a hold from another session is stale and does not refuse the next builder", code == 0, (code, err))
    turn_ends("w11", done)
    held_by("ghost", "hbw", 3 * 3600)
    code, _, err = handback(done, "w12")
    check("a hold older than two hours is stale and does not refuse the next builder", code == 0, (code, err))
    turn_ends("w12", done)
    held_by("ghost", "hbw", 60)
    code, _, err = handback(done, "w13")
    check("a fresh hold by another agent in the same session still refuses",
          code == 2 and "another builder (ghost)" in err, (code, err))
    holds_file.write_text("{}", encoding="utf-8")

    # A release must not drop a claim made while it runs: the claim waits on the lock instead.
    done_check = importlib.import_module("done_check")
    holds_file.write_text(json.dumps({"claude/old": {"agent": "old", "session": "hbw", "ts": time.time()}}),
                          encoding="utf-8")
    claim = [sys.executable, "-c", "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
             "import done_check; done_check.claim_branch(Path(sys.argv[2]), 'claude/y', 'new', 'hbw')",
             str(PLUGIN / "scripts"), str(repo)]
    original, seen = done_check.write_json, []

    def slow_write(path: Path, data: object) -> None:
        running = subprocess.Popen(claim)
        time.sleep(1)
        seen.extend([running.poll(), running])
        original(path, data)

    done_check.write_json = slow_write
    try:
        done_check.release_branches(config, repo, "old")
    finally:
        done_check.write_json = original
    seen[1].wait(timeout=30)
    holds = json.loads(holds_file.read_text(encoding="utf-8"))
    check("a claim made during a release waits for its lock and is kept",
          seen[0] is None and "claude/y" in holds and "claude/old" not in holds, (seen[:1], holds))
    holds_file.write_text("{}", encoding="utf-8")
    code, _, err = handback(done, "w2", cwd=tree)
    check("done-check judges cwd when it already is the named branch's worktree", code == 0, (code, err))

    blocked = f"BLOCKED claude/x {head[:7]}\ntried: reran the gate\nneeds: decision\nopen: which format?\n"
    (tree / "half.txt").write_text("unsaved\n", encoding="utf-8")
    code, _, err = handback(blocked, "w3")
    record = t.slices.load(config, repo, "claude/x")
    check("a BLOCKED report naming a branch is recorded against that branch's worktree",
          code == 0 and record.get("status") == "blocked"
          and record.get("blocked", {}).get("worktree") == str(tree) and record["blocked"].get("uncommitted"),
          (code, err, record))
    (tree / "half.txt").unlink()
    turn_ends("w3", blocked)

    # A builder's own slice worktree is judged as it is, whatever branch its report names.
    sibling = base / "sibling-tree"
    t.git(repo, "worktree", "add", "-q", "-b", "claude/a", str(sibling), "origin/main")
    (sibling / "half.txt").write_text("unsaved\n", encoding="utf-8")
    before = t.slices.load(config, repo, "claude/x")
    code, _, err = handback(done, "w9", cwd=sibling)
    check("a slice worktree on claude/a naming claude/x is judged as claude/a",
          code == 2 and "uncommitted" in err and t.slices.load(config, repo, "claude/x") == before, (code, err))
    code, _, err = handback(blocked, "w10", cwd=sibling)
    check("a BLOCKED report naming a sibling branch from a slice worktree leaves the sibling's record alone",
          code == 0 and t.slices.load(config, repo, "claude/x") == before
          and t.slices.load(config, repo, "claude/a").get("blocked", {}).get("worktree") == str(sibling),
          (code, err))
    (sibling / "half.txt").unlink()

    code, _, err = handback("DONE 1 abc\nbranch: claude/none\n", "w4")
    check("a report naming a branch with no worktree judges cwd and says no worktree was found",
          code == 2 and "not on a slice branch" in err and "no worktree was found for `claude/none`" in err,
          (code, err))
    code, _, err = handback("BLOCKED claude/none abc\nopen: which format?\n", "w5")
    check("a malformed BLOCKED report naming a branch with no worktree says no worktree was found",
          code == 2 and "`tried:`" in err and "no worktree was found for `claude/none`" in err, (code, err))

    # The release after HANDBACK_DENIALS denied hand-backs of a malformed BLOCKED report tells the coordinator.
    runs = [handback("BLOCKED claude/x abc\nopen: which format?\n", "w6", n=n) for n in range(3)]
    delivered = json.loads(runs[2][1] or "{}").get("hookSpecificOutput", {}).get("updatedInput", {}).get("message", "")
    check("the third malformed BLOCKED hand-back of one agent is let through",
          [r[0] for r in runs] == [2, 2, 0], [r[0] for r in runs])
    check("a released malformed BLOCKED report carries a line naming the missing R29 fields",
          delivered.startswith("BLOCKED claude/x abc\nopen: which format?\n\nnonslop: released")
          and "- done-check: BLOCKED report let through without the rule R29 fields" in delivered
          and "`tried:`" in delivered and "`needs:`" in delivered, delivered)
    turn_ends("w6", "BLOCKED claude/x abc")

    (tree / "half.txt").write_text("unsaved\n", encoding="utf-8")
    code, _, err = handback(done, "w7")
    check("the slice-failure refusal names the `tried:` and `needs:` lines a BLOCKED report needs",
          code == 2 and "uncommitted" in err and "`tried:`" in err and "`needs:`" in err, (code, err))
    (tree / "half.txt").unlink()


def test_slop_stop_worktree(work: Path) -> None:
    """slop-stop judges the worktree a cloud hand-back's report names, as done-check does."""
    base = work / "sst"
    base.mkdir()
    repo = t.make_repo(base)
    (repo / "ruff.toml").write_text("line-length = 80\n", encoding="utf-8")
    t.git(repo, "add", "ruff.toml")
    t.git(repo, "commit", "-qm", "Configure ruff")
    t.git(repo, "push", "-q", "origin", "main")
    tree = base / "builder-tree"
    t.git(repo, "worktree", "add", "-q", "-b", "claude/x", str(tree), "origin/main")
    (tree / "pyproject.toml").write_text('[tool.ruff.lint]\nignore = ["E501"]\n', encoding="utf-8")
    t.git(tree, "add", "pyproject.toml")
    t.git(tree, "commit", "-qm", "weaken lint")
    t.git(tree, "push", "-q", "-u", "origin", "claude/x")
    config = t.nonslop_config.load_config(repo)[0]
    env = {**os.environ, "SLOP_ALL": "1"}

    def slop_stop(message: str, agent: str, event: str = "SubagentHandback") -> tuple[int, str]:
        payload = {"session_id": "sst", "cwd": str(repo), "agent_id": agent, "agent_type": t.nonslop_config.BUILDER,
                   "tool_use_id": f"toolu_{agent}"}
        if event == "SubagentHandback":
            payload |= {"hook_event_name": "PreToolUse", "tool_name": event, "tool_input": {"message": message}}
        else:
            payload |= {"hook_event_name": event, "last_assistant_message": message}
        result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "slop_stop.py")], input=json.dumps(payload),
                                capture_output=True, text=True, check=False, env=env)
        return result.returncode, result.stderr

    done = "DONE 1 abc\nbranch: claude/x\n"
    code, err = slop_stop(done, "s1")
    check("slop-stop judges the worktree a report names when cwd is the clone on main",
          code == 2 and "slopstop" in err, (code, err))
    check("slop-stop says the findings are this branch's own and allows 'say so to the user' only with evidence",
          "in this branch's own change" in err and "it is yours to fix before finishing" in err
          and "Only if you can show a finding is wrong (quote the line" in err, err)
    holds_file = t.nonslop_config.state_dir(config, repo) / "handback-branches.json"
    holds_file.write_text("{}", encoding="utf-8")
    check("slop-stop at SubagentStop reads the report from the last message",
          slop_stop(done, "s2", "SubagentStop")[0] == 2)
    holds_file.write_text("{}", encoding="utf-8")
    holds_file.write_text(json.dumps({"claude/x": {"agent": "ghost", "session": "sst", "ts": time.time()}}),
                          encoding="utf-8")
    code, err = slop_stop(done, "s3")
    check("slop-stop does not judge a worktree whose branch another agent holds", code == 0, (code, err))
    holds_file.write_text("{}", encoding="utf-8")
    code, err = slop_stop("DONE 1 abc\nbranch: claude/none\n", "s4")
    check("slop-stop does not judge a report naming a branch with no worktree", code == 0, (code, err))
    code, err = slop_stop("DONE 1 abc\n", "s5")
    check("slop-stop does not judge a report naming no branch", code == 0, (code, err))


def test_worktree_owner(work: Path) -> None:
    """A cloud hand-back is redirected only to a worktree its own agent made, as the Bash hook recorded it."""
    base = work / "own"
    base.mkdir()
    repo = t.make_repo(base)
    (repo / "ruff.toml").write_text("line-length = 80\n", encoding="utf-8")
    t.git(repo, "add", "ruff.toml")
    t.git(repo, "commit", "-qm", "Configure ruff")
    t.git(repo, "push", "-q", "origin", "main")
    config = t.nonslop_config.load_config(repo)[0]
    owners_file = t.nonslop_config.state_dir(config, repo) / "worktree-owners.json"

    def bash_hook(command: str, agent: str, tool_input: object = None) -> int:
        payload = {"session_id": "own", "cwd": str(repo), "hook_event_name": "PostToolUse", "tool_name": "Bash",
                   "tool_input": {"command": command} if tool_input is None else tool_input, "tool_response": {}}
        if agent:
            payload["agent_id"] = agent
        return subprocess.run([sys.executable, str(PLUGIN / "scripts" / "log_event.py"), "worktree-owner"],
                              input=json.dumps(payload), capture_output=True, text=True, check=False).returncode

    def makers() -> dict:
        owners = json.loads(owners_file.read_text(encoding="utf-8")) if owners_file.exists() else {}
        return {branch: record.get("agent") for branch, record in owners.items()}

    def run_as(agent: str, command: list[str]) -> None:
        """Run a git command, failing or not, in the clone, then the Bash hook on it as `agent`."""
        subprocess.run(command, cwd=repo, capture_output=True, check=False)
        bash_hook(shlex.join(command), agent)

    tree = base / "builder tree"
    add = "cd repo && git worktree add -b claude/x '../builder tree' origin/main"
    t.git(repo, "worktree", "add", "-q", "-b", "claude/x", str(tree), "origin/main")
    check("a worktree the main session adds is not recorded", bash_hook(add, "") == 0 and makers() == {}, makers())
    check("a subagent's `git worktree add` records it as the worktree's maker",
          bash_hook(add, "A") == 0 and makers() == {"claude/x": "A"}, makers())
    bash_hook("git worktree list", "B")
    check("a Bash command that adds no worktree records nothing", makers() == {"claude/x": "A"}, makers())
    check("a tool_input that is no object is ignored without an error",
          bash_hook("", "B", tool_input="git worktree add ../x claude/x") == 0 and makers() == {"claude/x": "A"}
          and not (owners_file.parent / "worktree-owner.jsonl").exists(), makers())

    # A worktree made by hand an hour ago, with no record: its stamp is too old for any later command to claim it.
    hand = base / "hand tree"
    t.git(repo, "worktree", "add", "-q", "-b", "claude/h", str(hand), "origin/main")
    old = time.time() - 3600
    os.utime(Path(t.git(hand, "rev-parse", "--absolute-git-dir")) / "commondir", (old, old))
    for target, path, expected in (("claude/x", tree, "A"), ("claude/h", hand, None)):
        kind = "a recorded" if expected else "an unrecorded"
        tag = target.removeprefix("claude/")
        run_as("B", ["git", "worktree", "add", str(base / f"b-{tag}"), target])
        check(f"a failed add naming the branch of {kind} worktree does not make B its maker",
              makers().get(target) == expected, makers())
        t.git(repo, "branch", f"claude/y-{tag}", "origin/main")
        run_as("B", ["git", "worktree", "add", str(path), f"claude/y-{tag}"])
        check(f"a failed add at the path of {kind} worktree does not make B its maker",
              makers().get(target) == expected and f"claude/y-{tag}" not in makers(), makers())
        run_as("B", ["git", "worktree", "add", "-b", f"claude/z-{tag}", str(base / f"z-{tag}"), target])
        check(f"a new worktree started from the branch of {kind} worktree records B for the new branch only",
              makers().get(target) == expected and makers().get(f"claude/z-{tag}") == "B", makers())
        bash_hook(f"echo git worktree add ../x {target}", "B")
        check(f"an echo of an add naming the branch of {kind} worktree does not make B its maker",
              makers().get(target) == expected, makers())

    # A recorded worktree moved keeps its stamp, so its record still holds and a later failed add takes nothing.
    t.git(repo, "worktree", "add", "-q", "-b", "claude/m", str(base / "m"), "origin/main")
    bash_hook(f"git worktree add -b claude/m {base / 'm'} origin/main", "A")
    moved = base / "m moved"
    t.git(repo, "worktree", "move", str(base / "m"), str(moved))
    run_as("B", ["git", "worktree", "add", str(moved), "claude/x"])
    done_check = importlib.import_module("done_check")
    check("a moved worktree keeps its maker, and a failed add at its new path does not take it over",
          makers().get("claude/m") == "A" and done_check.worktree_maker(repo, "claude/m", moved, "own") == "A",
          makers())

    (tree / "pyproject.toml").write_text('[tool.ruff.lint]\nignore = ["E501"]\n', encoding="utf-8")
    t.git(tree, "add", "pyproject.toml")
    t.git(tree, "commit", "-qm", "weaken lint")
    t.git(tree, "push", "-q", "-u", "origin", "claude/x")
    head = t.git(tree, "rev-parse", "HEAD")
    done = f"DONE 1 {head[:7]}\nbranch: claude/x\ndone: 1 -> test\n"

    def hook(script: str, agent: str, session: str = "own", n: int = 0) -> tuple[int, str]:
        payload = {"session_id": session, "cwd": str(repo), "hook_event_name": "PreToolUse",
                   "tool_name": "SubagentHandback", "tool_input": {"message": done},
                   "tool_use_id": f"toolu_{agent}{script}{n}", "agent_id": agent, "agent_type": "nonslop:builder"}
        command = ["-c", QUICK_DONE_CHECK] if script == "done_check.py" else [str(PLUGIN / "scripts" / script)]
        result = subprocess.run([sys.executable, *command], input=json.dumps(payload),
                                capture_output=True, text=True, check=False, env={**os.environ, "SLOP_ALL": "1"})
        return result.returncode, result.stderr

    code, err = hook("done_check.py", "B")
    check("done-check judges cwd when another agent made the worktree the report names",
          code == 2 and "made by another builder (A)" in err and "not on a slice branch" in err, (code, err))
    code, err = hook("slop_stop.py", "B")
    check("slop-stop judges cwd when another agent made the worktree the report names", code == 0, (code, err))
    code, err = hook("slop_stop.py", "A")
    check("slop-stop judges the worktree its own agent made", code == 2 and "slopstop" in err, (code, err))
    runs = [hook("done_check.py", "A", n=n) for n in range(2)]
    record = t.slices.load(config, repo, "claude/x")
    check("done-check judges the worktree its own agent made, at each hand-back",
          [r[0] for r in runs] == [0, 0] and record.get("done_check", {}).get("sha") == head, (runs, record))
    # Fresh agents: one already refused HANDBACK_DENIALS - 1 times is soon let through whatever the reason.
    runs = [hook("done_check.py", agent, session="other") for agent in ("D", "E")]
    check("a record from another session counts as none: the first hand-back holds the branch",
          [r[0] for r in runs] == [0, 2] and "handed back by another builder (D)" in runs[1][1], runs)

    t.git(repo, "worktree", "remove", "--force", str(tree))
    t.git(repo, "worktree", "add", "-q", str(tree), "claude/x")
    runs = [hook("done_check.py", agent) for agent in ("F", "G")]
    check("a recorded worktree removed and added again by hand drops the record: the hold applies",
          [r[0] for r in runs] == [0, 2] and "handed back by another builder (F)" in runs[1][1], runs)
    t.git(repo, "worktree", "remove", "--force", str(tree))
    run_as("C", ["git", "worktree", "add", "-q", str(tree), "claude/x"])
    check("a worktree added again by another agent is recorded for the latest maker",
          makers().get("claude/x") == "C", makers())
    code, err = hook("done_check.py", "A", n=2)
    check("the earlier maker is refused once another agent added the worktree again",
          code == 2 and "made by another builder (C)" in err, (code, err))
    check("the latest maker's hand-back is judged in the worktree", hook("done_check.py", "C")[0] == 0)


def test_done_check_fix_first(work: Path) -> None:
    """With a slice scope on record, the failing gate is named with the scope and the builder is told a cause
    inside it is its own to fix, even an old one; BLOCKED is only for a cause outside it. The message does not
    read the gate logs: `lint` fails without naming any file. Without a scope the old message stays."""
    base = work / "ff"
    base.mkdir()
    repo = t.make_repo(base)
    (repo / ".gitignore").write_text(".claude/tmp/\n.claude/worktrees/\n__pycache__/\n", encoding="utf-8")
    (repo / ".nonslop.toml").write_text(
        CONFIG.replace('test = "python3 check.py"',
                       'test = "python3 tests/test_calc.py"\nlint = "python3 -c \'raise SystemExit(3)\'"')
        .replace('run = ["test"]', 'run = ["lint", "test"]').replace('test = "[1-9][0-9]* passed"', ""),
        encoding="utf-8")
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_calc.py").write_text('import sys\nsys.path[:0] = ["src"]\nimport calc\n'
                                                 'assert calc.add(2, 3) == 5\nprint("1 passed")\n', encoding="utf-8")
    t.git(repo, "add", ".gitignore", ".nonslop.toml", "src/calc.py", "tests/test_calc.py")
    t.git(repo, "commit", "-qm", "calc")
    t.git(repo, "push", "-q")
    config = t.nonslop_config.load_config(repo)[0]

    def slice_tree(name: str, record: dict) -> Path:
        tree = repo / ".claude" / "worktrees" / name
        t.git(repo, "worktree", "add", "-q", "-b", f"claude/{name}", str(tree), "origin/main")
        (tree / "src" / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        t.git(tree, "commit", "-qam", name)
        t.git(tree, "push", "-q", "-u", "origin", f"claude/{name}")
        t.slices.save(config, repo, {"branch": f"claude/{name}", "status": "open", "done": [], "reviews": [],
                                     "created": 0, **record})
        return tree

    def stop(tree: Path, agent: str, tool_use: str = "") -> tuple[int, str]:
        payload = {"cwd": str(tree), "session_id": f"ff-{agent}", "agent_id": agent, "agent_type": "nonslop:builder"}
        if tool_use:
            payload.update(hook_event_name="PreToolUse", tool_name="SubagentHandback", tool_use_id=tool_use,
                           tool_input={"message": "DONE 1 abc"})
        else:
            payload.update(hook_event_name="SubagentStop", last_assistant_message="DONE 1 abc")
        code, _, err = t.hook("done_check.py", payload)
        return code, err

    own = slice_tree("calc", {"scope_in": ["src/", "tests/"]})
    rule = ("fails. If its cause is in your scope (src/, tests/), fix it, even if it failed before your change. "
            "Report BLOCKED only if the cause is outside that scope, and name the file.")
    code, err = stop(own, "ff1")
    check("done-check names the failing gate with the slice's scope and says a cause inside it is the builder's "
          "to fix, even an old one", code == 2 and f"Gate `lint` {rule}" in err
          and "If you cannot resolve this" not in err, err)
    code, err = stop(own, "ff2", "toolu_ff2")
    check("a hand-back held on a failing gate with a scope on record is told to fix an in-scope cause and to name "
          "the file in a BLOCKED report", code == 2 and f"Gate `lint` {rule}" in err and "not delivered" in err
          and "if the cause is outside your scope, hand back a report that starts with BLOCKED, naming the file" in err
          and "`tried:`" in err and "`needs:`" in err, err)
    bare = slice_tree("bare", {})
    code, err = stop(bare, "ff3")
    check("done-check without a scope on record keeps the old message",
          code == 2 and "If you cannot resolve this, end with a report that starts with BLOCKED." in err
          and "Gate `" not in err, err)

    done_check = importlib.import_module("done_check")
    logs = base / "logs"
    logs.mkdir()
    scope = ["src/", "tests/"]
    failed = [t.gates.run_gate(name, "python3 -c 'raise SystemExit(3)'", repo, logs, 30) for name in ("lint", "test")]
    advice = done_check.fix_first(failed, scope)
    check("two failing gates are both named, with the scope instruction once",
          "`lint`" in advice and "`test`" in advice and advice.count("Report BLOCKED only if") == 1, (failed, advice))
    stalled = {"could not start": t.gates.run_gate("build", "no-such-tool-nonslop", repo, logs, 30),
               "timed out": t.gates.run_gate("build", "python3 -c 'import time; time.sleep(5)'", repo, logs, 1)}
    for kind, failure in stalled.items():
        check(f"a gate that {kind} alone is not told BLOCKED is only for a cause outside the scope",
              f"' {kind}" in failure and not done_check.fix_first([failure], scope), failure)
        mixed = done_check.fix_first(failed[:1] + [failure], scope)
        check(f"next to a failed gate, a gate that {kind} is named with the old wording and the failed one keeps "
              "the fix-in-scope sentence",
              "Gate `lint` fails. If its cause is in your scope" in mixed and mixed.count("Report BLOCKED only if") == 1
              and "Gate `build` did not run to the end. If you cannot resolve this, end with a report that starts "
              "with BLOCKED." in mixed and "`build` fail" not in mixed, mixed)

def run_tests(work: Path):
    test_handback(work)
    test_self_fix(work)
    test_handback_worktree(work)
    test_slop_stop_worktree(work)
    test_worktree_owner(work)
    test_done_check_fix_first(work)


def main():
    return run("test-hooks-handback-", run_tests, lambda: (t.passed, t.failed))


if __name__ == "__main__":
    sys.exit(main())
