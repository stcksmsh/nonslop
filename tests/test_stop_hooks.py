"""Stop-time slice checks (done_check.py, slop_stop.py) judge the right session and the right round.

A Stop payload without agent_id comes from the main session: it is not a builder, so a cloud session's own
`claude/...` branch and a builder's worktree it cd'd into are not its slice. Retry counts start over after a
release and for a new agent on the branch. Run: python3 tests/test_stop_hooks.py
"""
import importlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, run
sys.path.insert(0, str(PLUGIN / "scripts"))
nonslop_config = importlib.import_module("nonslop_config")
slices = importlib.import_module("slices")
done_check = importlib.import_module("done_check")
slop_stop = importlib.import_module("slop_stop")
verify = importlib.import_module("test_verify_trust").nonslop  # past the host's machine gate

CONFIG = """\
[commands]
test = "python3 check.py"

[done]
branch_prefix = "claude/"
require = ["clean_tree", "pushed"]
run = ["test"]
stop_retries = 1

[env]
scratch = ".claude/tmp"
"""
passed = failed = 0
AGAIN = "give your full final report again"  # a block must not leave the user with a note about the finding only


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:400]}")


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"git {' '.join(args)}: {result.stderr}"
    return result.stdout.strip()


def make_repo(work: Path) -> Path:
    origin, repo = work / "origin.git", work / "repo"
    git(work, "init", "-q", "--bare", "-b", "main", str(origin))
    git(work, "clone", "-q", str(origin), str(repo))
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    (repo / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    (repo / ".gitignore").write_text(".claude/tmp/\n.claude/worktrees/\n", encoding="utf-8")
    (repo / "check.py").write_text("print('3 passed')\n", encoding="utf-8")
    git(repo, "add", ".nonslop.toml", ".gitignore", "check.py")
    git(repo, "commit", "-qm", "base")
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "remote", "set-head", "origin", "main")
    return repo


def stop(script: str, cwd: Path, session: str, agent: str = "") -> tuple[int, str]:
    payload = {"cwd": str(cwd), "session_id": session, "hook_event_name": "Stop" if not agent else "SubagentStop",
               "stop_hook_active": False, "last_assistant_message": "DONE 1 abc"}
    if agent:
        payload["agent_id"] = agent
    result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / script)], input=json.dumps(payload),
                            capture_output=True, text=True, check=False, env={**os.environ, "SLOP_ALL": "0"})
    return result.returncode, result.stderr


def last_log(state: Path, event: str) -> dict:
    return json.loads((state / f"{event}.jsonl").read_text(encoding="utf-8").splitlines()[-1])


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def worktree(repo: Path, name: str) -> Path:
    """A builder's worktree on claude/<name> with a slice record and an uncommitted file, so every check fails."""
    tree = repo / ".claude" / "worktrees" / name
    git(repo, "worktree", "add", "-q", "-b", f"claude/{name}", str(tree), "origin/main")
    slices.touch({}, tree, f"claude/{name}", status="open")
    (tree / "open.txt").write_text("unsaved\n", encoding="utf-8")
    return tree


def test_session_branch(repo: Path, state: Path) -> None:
    """H2: a cloud session's own `claude/...` branch, which no slice record names."""
    git(repo, "checkout", "-q", "-b", "claude/session-x")
    (repo / "notes.txt").write_text("coordinator notes\n", encoding="utf-8")
    codes = [stop("done_check.py", repo, f"c{n}")[0] for n in range(3)]
    check("done-check skips the main session's Stop on a claude/ branch with no slice record",
          codes == [0, 0, 0] and last_log(state, "done-check").get("reason") == "no slice record for this branch",
          (codes, last_log(state, "done-check")))
    check("done-check writes no slice record for that branch",
          not slices.record_path({}, repo, "claude/session-x").exists() and "claude/session-x" not in read(state / "done-check.json"),
          slices.load({}, repo, "claude/session-x"))
    code, err = stop("slop_stop.py", repo, "c9")
    check("slop-stop skips it too, and writes no record",
          code == 0 and last_log(state, "slop-stop").get("reason") == "no slice record for this branch"
          and not slices.record_path({}, repo, "claude/session-x").exists(), (code, err, last_log(state, "slop-stop")))

    # Kept as it was: the main session on a slice branch it built by hand, in the main checkout, is checked.
    slices.touch({}, repo, "claude/session-x", status="open")
    code, err = stop("done_check.py", repo, "c10")
    check("done-check still checks the main session on a claude/ branch that has a slice record",
          code == 2 and "uncommitted" in err, (code, err))
    slices.record_path({}, repo, "claude/session-x").unlink()
    (state / "done-check.json").unlink(missing_ok=True)
    (repo / "notes.txt").unlink()
    git(repo, "checkout", "-q", "main")


def test_coordinator_in_worktree(repo: Path, state: Path) -> None:
    """H3: a coordinator whose cwd is a builder's worktree."""
    tree = worktree(repo, "w")
    code, err = stop("done_check.py", tree, "b", agent="b1")
    check("the builder's own Stop in its worktree is still checked", code == 2 and "uncommitted" in err, (code, err))
    check("and its block asks for the full report again", AGAIN in err, err)
    counts, record = read(state / "done-check.json"), read(slices.record_path({}, tree, "claude/w"))
    for n in range(3):
        code, err = stop("done_check.py", tree, f"coord{n}")
        check(f"done-check skips the main session's Stop in a builder's worktree ({n + 1})",
              code == 0 and last_log(state, "done-check").get("reason") == "a builder's worktree", (code, err))
    check("the builder's retry count and slice record are unchanged",
          read(state / "done-check.json") == counts and read(slices.record_path({}, tree, "claude/w")) == record,
          (read(state / "done-check.json"), read(slices.record_path({}, tree, "claude/w"))))
    code, err = stop("slop_stop.py", tree, "coord9")
    check("slop-stop skips the main session's Stop in a builder's worktree",
          code == 0 and last_log(state, "slop-stop").get("reason") == "a builder's worktree", (code, err))
    check("the slice record is still unchanged after slop-stop", read(slices.record_path({}, tree, "claude/w")) == record)
    code, _ = stop("done_check.py", tree, "b", agent="b1")
    check("the builder's next failing Stop is its release, as before", code == 0
          and slices.load({}, tree, "claude/w").get("status") == "released", code)


def test_retries_after_release(repo: Path) -> None:
    """H4: a fix-round builder on a released branch starts at retry 0."""
    tree = worktree(repo, "r")
    first, _ = stop("done_check.py", tree, "r", agent="b1")
    second, _ = stop("done_check.py", tree, "r", agent="b1")
    check("a failing builder is released at the retry limit", (first, second) == (2, 0)
          and slices.load({}, tree, "claude/r").get("status") == "released", (first, second))
    code, err = stop("done_check.py", tree, "r", agent="b1")
    check("after a release the next failing Stop on the branch is retry 1, not a release", code == 2, (code, err))

    tree = worktree(repo, "n")
    first, _ = stop("done_check.py", tree, "n", agent="b1")
    code, err = stop("done_check.py", tree, "n", agent="b2")
    check("a new builder on the branch starts its own count", (first, code) == (2, 2), (first, code, err))
    code, _ = stop("done_check.py", tree, "n", agent="b2")
    check("and is released at its own retry limit", code == 0, code)


def test_no_tree_state(repo: Path) -> None:
    """H11: a main-session Stop that is skipped on the branch does not fingerprint the tree first."""
    config, root = nonslop_config.load_config(repo)
    calls = []
    real = nonslop_config.tree_state

    def counting(cwd: Path) -> str:
        calls.append(cwd)
        return real(cwd)

    for branch in ("main", "claude/session-y"):
        if branch != "main":
            git(repo, "checkout", "-q", "-b", branch)
        session = f"ts-{branch.replace('/', '-')}"
        nonslop_config.record_session_start(config, root, repo, session)
        payload = {"cwd": str(repo), "session_id": session, "last_assistant_message": "DONE 1 abc"}
        nonslop_config.tree_state = counting
        try:
            calls.clear()
            code = done_check.check(payload, None)
            logged = last_log(nonslop_config.state_dir({}, repo), "done-check")
            check(f"done-check runs no gate for an unchanged plain session on {branch}",
                  code == 0 and logged.get("reason") == "plain session: unchanged", (code, logged))
            code = slop_stop.check(payload, False, config, root, [])
            logged = last_log(nonslop_config.state_dir({}, repo), "slop-stop")
            check(f"slop-stop runs no check for an unchanged plain session on {branch}",
                  code == 0 and logged.get("reason") == "plain session: unchanged", (code, logged))
            marker = nonslop_config.session_file(config, root, session, ".coord")
            marker.write_text("", encoding="utf-8")
            calls.clear()
            code = slop_stop.check(payload, False, config, root, [])
            check(f"slop-stop skips a coordinator on {branch} without calling tree_state",
                  code == 0 and calls == [], (code, calls))
        finally:
            nonslop_config.tree_state = real
    git(repo, "checkout", "-q", "main")


def branchy(score: int) -> str:
    """A function of cyclomatic complexity `score`."""
    # one `or` chain, not a row of ifs, which the clone check would report as copies of each other
    return "def one(x=0):\n    return " + " or ".join(f"x == {i}" for i in range(score)) + "\n"


# slop_stop.py with a line on slopstop's stderr ahead of its block, as a failing tool prints one
NOISY = """import sys
sys.path.insert(0, sys.argv[1])
import slop_stop
real = slop_stop.slop_command
slop_stop.slop_command = lambda *a: [sys.executable, "-c", "import subprocess, sys\\n"
    "print('slop: clone check failed: x', file=sys.stderr, flush=True)\\nsys.exit(subprocess.call(%r))" % real(*a)]
sys.exit(slop_stop.main())
"""


def slop_stop_output(cwd: Path, agent: str, active: bool, call: str = "", noisy: bool = False) -> tuple[int, str, str]:
    """`call` makes it the PreToolUse check of that SubagentHandback, else the SubagentStop."""
    payload = {"cwd": str(cwd), "session_id": agent, "hook_event_name": "SubagentStop", "agent_id": agent,
               "stop_hook_active": active, "last_assistant_message": "DONE 1 abc"}
    if call:
        payload.update(hook_event_name="PreToolUse", tool_name="SubagentHandback", tool_use_id=call,
                       agent_type="nonslop:builder", tool_input={"message": "DONE 1 abc"})
    scripts = PLUGIN / "scripts"
    command = ["-c", NOISY, str(scripts)] if noisy else [str(scripts / "slop_stop.py")]
    result = subprocess.run([sys.executable, *command], input=json.dumps(payload), capture_output=True, text=True,
                            check=False)
    return result.returncode, result.stdout, result.stderr


def test_function_growth(work: Path) -> None:
    """A slice session stops once on a function grown far, and `slice verify` does not fail on it."""
    work = work / "growth"
    work.mkdir()
    repo = make_repo(work)
    (repo / "ruff.toml").write_text("line-length = 80\n", encoding="utf-8")
    git(repo, "add", "ruff.toml")
    git(repo, "commit", "-qm", "Configure ruff")
    git(repo, "push", "-q", "origin", "main")
    # `gated`: an approved gate change beside it must not swallow the one block
    cases = (("grow", [], []), ("gated", ["ruff.toml"], ["ruff.toml"]), ("back", [], []),
             ("gated-back", ["ruff.toml"], ["ruff.toml"]), ("noisy-back", [], []), ("blocked-back", ["ruff.toml"], []))
    for name, changed, gates in cases:
        branch = f"claude/{name}"
        tree = repo / ".claude" / "worktrees" / name
        git(repo, "worktree", "add", "-q", "-b", branch, str(tree), "origin/main")
        files = ["app.py", *changed]
        slices.touch({}, tree, branch, status="open", scope_in=files, gate_files=gates)
        (tree / "app.py").write_text(branchy(30), encoding="utf-8")
        for gate in changed:
            (tree / gate).write_text("line-length = 100\n", encoding="utf-8")
        git(tree, "add", *files)
        git(tree, "commit", "-qm", "Add a function", "-m", "The test needs one far too complex.")
        git(tree, "push", "-q", "-u", "origin", branch)

        if name == "blocked-back":
            code, out, err = slop_stop_output(tree, name, active=False, call="call-1")
            denials = nonslop_config.handback_denials({}, tree, name)
            check("a blocker beside the warning still denies the hand-back",
                  code == 2 and "[gate-tampered]" in err and denials == 1, (code, out, err, denials))
            continue
        if name.endswith("back"):
            state = nonslop_config._handback_file({}, tree, "slop-stop", name)
            for call in ("call-1", "call-2"):
                code, out, err = slop_stop_output(tree, name, active=False, call=call, noisy=name == "noisy-back")
                released = nonslop_config.read_json(state).get("last", {}).get("released")
                check(f"a warning alone passes a hand-back with nothing released ({name}, {call})",
                      code == 0 and released == "" and "function-growth" not in err and "report" not in out,
                      (code, out, err, released))
            denials = nonslop_config.handback_denials({}, tree, name)
            check(f"and spends no denial ({name})", denials == 0, denials)
            check(f"an approved gate change keeps its note ({name})",
                  not gates or "owner-approved gate change: ruff.toml" in
                  slop_stop_output(tree, name, active=False, call="call-3")[1])
            continue

        code, out, err = slop_stop_output(tree, name, active=False)
        check(f"a slice session ({name}) blocks on a far too complex function",
              code == 2 and "[function-growth]" in err and "new with complexity 30" in err, (code, out, err))
        check(f"and asks for the full report again ({name})", AGAIN in err, err)
        check(f"and shows nothing to revert ({name})", "revert" not in err and "gate-tampered" not in err, err)
        code, out, err = slop_stop_output(tree, name, active=True)
        check(f"and then lets go with a note ({name})",
              code == 0 and ("owner-approved" if gates else "new with complexity 30") in out, (code, out, err))
        code, out, err = slop_stop_output(tree, name, active=False)
        check(f"and does not block on it again ({name})", code == 0 and err == "", (code, out, err))

        result = verify(repo, "slice", "verify", branch)
        check(f"slice verify does not fail on it ({name})", result.returncode == 0, (result.stdout, result.stderr))


def test_full_report(work: Path) -> None:
    """The block texts of done-check that no other test reaches: a failing gate with a scope, and a bad config."""
    work = work / "again"
    work.mkdir()
    repo = make_repo(work)
    tree = repo / ".claude" / "worktrees" / "g"
    git(repo, "worktree", "add", "-q", "-b", "claude/g", str(tree), "origin/main")
    slices.touch({}, tree, "claude/g", status="open", scope_in=["check.py"])
    (tree / "check.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
    git(tree, "add", "check.py")
    git(tree, "commit", "-qm", "Break the gate")
    git(tree, "push", "-q", "-u", "origin", "claude/g")
    code, err = stop("done_check.py", tree, "g", agent="b1")
    check("a gate failure in scope asks for the full report again",
          code == 2 and "is in your scope" in err and AGAIN in err, (code, err))
    (tree / ".nonslop.toml").write_text("[done\n", encoding="utf-8")
    code, err = stop("done_check.py", tree, "g", agent="b2")
    check("a config nobody can read asks for it too", code == 2 and "is invalid" in err and AGAIN in err, (code, err))


def test_missing_base(work: Path) -> None:
    """A default branch that is neither main nor master, with no origin/HEAD, leaves nothing to compare with."""
    work = work / "base"
    work.mkdir()
    origin, repo = work / "origin.git", work / "repo"
    git(work, "init", "-q", "--bare", "-b", "develop", str(origin))
    git(work, "clone", "-q", str(origin), str(repo))
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    git(repo, "checkout", "-q", "-b", "develop")
    (repo / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    (repo / ".gitignore").write_text(".claude/tmp/\n.claude/worktrees/\n", encoding="utf-8")
    (repo / "check.py").write_text("print('3 passed')\n", encoding="utf-8")
    git(repo, "add", ".nonslop.toml", ".gitignore", "check.py")
    git(repo, "commit", "-qm", "base")
    git(repo, "push", "-q", "-u", "origin", "develop")
    tree = repo / ".claude" / "worktrees" / "b"
    git(repo, "worktree", "add", "-q", "-b", "claude/b", str(tree), "origin/develop")
    slices.touch({}, tree, "claude/b", status="open", scope_in=["app.py"], base="develop")
    (tree / "stray.py").write_text("X = 1\n", encoding="utf-8")
    git(tree, "add", "stray.py")
    git(tree, "commit", "-qm", "Add a stray file", "-m", "It is outside the scope.")
    git(tree, "push", "-q", "-u", "origin", "claude/b")
    fix = "git remote set-head origin -a"

    result = verify(repo, "slice", "verify", "claude/b")
    check("slice verify names the missing base and the fix, and does not pass",
          result.returncode != 0 and "origin/main" in result.stderr and fix in result.stderr
          and "ok  claude/b" not in result.stdout, (result.returncode, result.stdout, result.stderr))
    slices.touch({}, tree, "claude/b", base="")
    code, err = stop("done_check.py", tree, "m", agent="b1")
    check("done-check does the same at Stop", code == 2 and "origin/main" in err and fix in err, (code, err))
    code, err = stop("done_check.py", tree, "m", agent="b1")
    check("and lets go at the retry limit like any other finding",
          code == 0 and slices.load({}, tree, "claude/b").get("status") == "released", (code, err))

    git(repo, "remote", "set-head", "origin", "-a")
    code, err = stop("done_check.py", tree, "m2", agent="b2")
    check("with origin/HEAD on develop the scope is checked and no base is missed",
          code == 2 and "stray.py" in err and fix not in err, (code, err))
    git(repo, "remote", "remove", "origin")
    code, err = stop("done_check.py", tree, "m3", agent="b3")
    check("a repository with no remote is told nothing about a base", fix not in err, (code, err))


def test_old_python(repo: Path, work: Path) -> None:
    """Without tomllib (Python < 3.11) a wired project's Stop hooks say which Python is needed and let go."""
    stub = work / "stub"
    stub.mkdir()
    (stub / "tomllib.py").write_text("raise ImportError('No module named tomllib')\n", encoding="utf-8")
    plain = work / "plain"
    plain.mkdir()
    git(plain, "init", "-q")
    interpreters = [("without tomllib", sys.executable, {"PYTHONPATH": str(stub)})]
    if old := shutil.which("python3.10"):
        interpreters.append(("on python3.10", old, {}))
    else:
        print("skip the real Python 3.10 case: no python3.10 on PATH")
    for label, python, env in interpreters:
        for script in ("done_check.py", "slop_stop.py"):
            for event in ("Stop", "SubagentStop"):
                for cwd in (repo, plain):
                    payload = {"cwd": str(cwd), "session_id": "old", "hook_event_name": event,
                               "stop_hook_active": False}
                    result = subprocess.run([python, str(PLUGIN / "scripts" / script)], input=json.dumps(payload),
                                            capture_output=True, text=True, check=False, env={**os.environ, **env})
                    seen = (result.returncode, result.stdout, result.stderr[-300:])
                    if cwd == plain:
                        check(f"{script} {event} {label} is silent in an unwired project",
                              seen == (0, "", ""), seen)
                        continue
                    lines = result.stdout.splitlines()
                    check(f"{script} {event} {label} prints one line naming Python 3.11 and lets go",
                          result.returncode == 0 and not result.stderr and len(lines) == 1
                          and "nonslop needs Python 3.11+, found" in json.loads(lines[0])["systemMessage"], seen)


def run_tests(work: Path) -> None:
    test_function_growth(work)
    test_full_report(work)
    test_missing_base(work)
    repo = make_repo(work)
    state = nonslop_config.state_dir({}, repo)
    test_session_branch(repo, state)
    test_coordinator_in_worktree(repo, state)
    test_retries_after_release(repo)
    test_no_tree_state(repo)
    test_old_python(repo, work)


def main() -> int:
    return run("test-stop-hooks-", run_tests, lambda: (passed, failed))


if __name__ == "__main__":
    sys.exit(main())
