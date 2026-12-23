"""done_check.py runs [done].run when a plain session (no slice, no coordinator) stops.

Run: python3 tests/test_plain_finish.py
"""
import contextlib
import importlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
nonslop_config = importlib.import_module("nonslop_config")
done_check = importlib.import_module("done_check")

CONFIG = """\
[commands]
test = "python3 check.py"

[done]
run = ["test"]

[env]
scratch = "scratch"
"""
FAILING = "raise SystemExit('boom')\n"
SLOW = "import time\ntime.sleep(60)\n"
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:400]}")


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd,
                   capture_output=True, check=True)


def repo(work: Path, name: str, config: str = CONFIG, gate: str = FAILING) -> Path:
    path = work / name
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    (path / ".nonslop.toml").write_text(config, encoding="utf-8")
    (path / ".gitignore").write_text("scratch/\n.claude/\n__pycache__/\n", encoding="utf-8")
    (path / "check.py").write_text(gate, encoding="utf-8")
    git(path, "add", ".nonslop.toml", ".gitignore", "check.py")
    git(path, "commit", "-qm", "base")
    return path


def start(path: Path, session: str) -> None:
    config, root = nonslop_config.load_config(path)
    nonslop_config.record_session_start(config, root, path, session)


def edit(path: Path) -> None:
    with (path / "note.txt").open("a", encoding="utf-8") as handle:
        handle.write("x\n")


def stop(path: Path, session: str, active: bool = False, message: str = "done") -> tuple[int, str, str]:
    payload = {"cwd": str(path), "session_id": session, "hook_event_name": "Stop", "stop_hook_active": active,
               "last_assistant_message": message}
    env = {key: value for key, value in os.environ.items() if key != "CLAUDE_CODE_REMOTE"}
    result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "done_check.py")], input=json.dumps(payload),
                            capture_output=True, text=True, check=False, env=env)
    return result.returncode, result.stdout, result.stderr


def logged(path: Path) -> list[dict]:
    log = path / "scratch" / "nonslop" / "done-check.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def test_blocks_once_then_passes(work: Path) -> None:
    for n, branch in enumerate(("main", "feature/x", "claude/x", "")):
        path = repo(work, f"b{n}")
        if branch and branch != "main":
            git(path, "checkout", "-q", "-b", branch)
        if not branch:
            git(path, "checkout", "-q", "--detach")
        start(path, "s")
        edit(path)
        code, _, err = stop(path, "s")
        where = branch or "a detached HEAD"
        check(f"a failing gate blocks a plain session on {where}",
              code == 2 and "gate 'test' failed" in err and "`python3 check.py`" in err and "full log:" in err
              and "Fix it if your change caused it" in err, (code, err))
        check(f"and asks for the full report again on {where}", "give your full final report again" in err, err)
        (path / "check.py").write_text("print('ok')\n", encoding="utf-8")
        code, out, err = stop(path, "s", active=True)
        check(f"and it passes once fixed on {where}", code == 0 and out == "" and logged(path)[-1]["decision"] == "pass",
              (code, out, err))
        check(f"no slice record and no retry state on {where}",
              not (path / "scratch" / "nonslop" / "slices").exists()
              and not (path / "scratch" / "nonslop" / "done-check.json").exists())


def test_coordinator(work: Path) -> None:
    path = repo(work, "coord")
    start(path, "s")
    (path / "scratch" / "nonslop" / "sessions" / "s.coord").write_text("", encoding="utf-8")
    edit(path)
    code, out, _ = stop(path, "s")
    check("a coordinator session is never blocked", code == 0 and out == "", (code, out))


def test_unchanged(work: Path) -> None:
    path = repo(work, "same")
    start(path, "s")
    code, _, _ = stop(path, "s")
    check("an unchanged session is never blocked", code == 0 and logged(path)[-1]["reason"].endswith("unchanged"),
          (code, logged(path)))
    (path / "sub").mkdir()
    code, _, _ = stop(path / "sub", "s")
    check("nor is one that only moved into a subfolder", code == 0, code)
    edit(path)
    code, _, _ = stop(path, "other")
    check("a session with no start record is not judged", code == 0, code)


def test_repeat(work: Path) -> None:
    path = repo(work, "repeat")
    start(path, "s")
    edit(path)
    first = stop(path, "s")[0]
    code, out, _ = stop(path, "s", active=True)
    check("the stop after a block names the failing gate and lets go",
          (first, code) == (2, 0) and "`test`" in out and "systemMessage" in out, (first, code, out))
    runs = len(logged(path))
    code, out, _ = stop(path, "s")
    check("the same tree again runs nothing and says nothing",
          code == 0 and out == "" and logged(path)[runs]["decision"] == "skip", (code, out))
    edit(path)
    code, out, _ = stop(path, "s")
    check("the same failing gate never blocks twice, and is named", code == 0 and "`test`" in out, (code, out))
    start(path, "t")
    edit(path)
    check("another session in the checkout has its own state", stop(path, "t")[0] == 2)


def test_stop_hook_active(work: Path) -> None:
    path = repo(work, "active")
    start(path, "s")
    edit(path)
    code, out, _ = stop(path, "s", active=True)
    check("never blocked when stop_hook_active is set, and the gate is named", code == 0 and "`test`" in out,
          (code, out))


def test_time_limit(work: Path) -> None:
    path = repo(work, "slow", gate=SLOW)
    start(path, "s")
    edit(path)

    def judge() -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = done_check.check({"cwd": str(path), "session_id": "s", "last_assistant_message": "done"}, None)
        return code, out.getvalue()

    limit, done_check.PLAIN_BUDGET_S = done_check.PLAIN_BUDGET_S, 1
    try:
        code, out = judge()
        check("a gate over the time limit never blocks, and the user is told",
              code == 0 and "gate 'test' cut off" in out and "deadline of 1 s" in out, (code, out))
        edit(path)
        code, out = judge()
        check("and it is not started again in the session",
              code == 0 and out == "" and logged(path)[-1]["ms"] < 900, (code, out, logged(path)[-1]))
    finally:
        done_check.PLAIN_BUDGET_S = limit


def test_could_not_start(work: Path) -> None:
    path = repo(work, "missing", CONFIG.replace("python3 check.py", "no-such-tool-xyz"))
    start(path, "s")
    edit(path)
    code, out, _ = stop(path, "s")
    check("a gate that cannot start never blocks", code == 0 and "could not be run" in out, (code, out))


def test_opt_out_and_nothing_to_do(work: Path) -> None:
    for name, what, config in (
            ("off", "[done] plain = false", CONFIG.replace('run = ["test"]', 'run = ["test"]\nplain = false')),
            ("norun", "no [done].run", CONFIG.replace('run = ["test"]', "run = []")),
            ("typed", "a mistyped [done].run", CONFIG.replace('run = ["test"]', 'run = "test"'))):
        path = repo(work, name, config)
        start(path, "s")
        edit(path)
        code, out, err = stop(path, "s")
        check(f"{what} never blocks", code == 0 and out == "", (code, out, err))
    path = repo(work, "blocked-report")
    start(path, "s")
    edit(path)
    check("a BLOCKED message lets it stop", stop(path, "s", message="BLOCKED: which?")[0] == 0)


def test_no_commits(work: Path) -> None:
    path = work / "empty"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    (path / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    (path / ".gitignore").write_text("scratch/\n", encoding="utf-8")
    (path / "check.py").write_text(FAILING, encoding="utf-8")
    start(path, "s")
    edit(path)
    code, _, err = stop(path, "s")
    check("a repository with no commits is judged without a crash", code == 2 and "Traceback" not in err, (code, err))


def test_worktrees(work: Path) -> None:
    path = repo(work, "trees")
    tree = path / ".claude" / "worktrees" / "w"
    git(path, "worktree", "add", "-q", "-b", "feature/w", str(tree))
    start(path, "moved")
    edit(tree)
    check("a session that moved into a worktree is skipped", stop(tree, "moved")[0] == 0)
    start(tree, "moved")  # a compaction there records a second start
    edit(tree)
    check("also after a start was recorded there", stop(tree, "moved")[0] == 0)
    start(tree, "born")
    edit(tree)
    code, _, err = stop(tree, "born")
    check("a session started in a linked worktree is judged", code == 2, (code, err))


def changed(work: Path, name: str, config: str = CONFIG, gate: str = FAILING) -> Path:
    path = repo(work, name, config, gate)
    start(path, "s")
    edit(path)
    return path


def test_missing_heavy_executable(work: Path) -> None:
    path = changed(work, "heavy", CONFIG.replace("python3 check.py", "/nonexistent/cargo test"))
    code, out, err = stop(path, "s")
    check("a heavy build with no executable is told, not blocking",
          code == 0 and "could not be run" in out and "/nonexistent/cargo" in out, (code, out, err))


def test_reverted_and_same_tree(work: Path) -> None:
    path = changed(work, "revert")
    stop(path, "s")
    (path / "note.txt").unlink()
    code, out, _ = stop(path, "s", active=True)
    check("after a revert to the start state nothing is said", code == 0 and out == "", (code, out))
    edit(path)
    code, out, _ = stop(path, "s")
    check("and the failure is forgotten on the next stop", "last run" not in out, (code, out))
    path = changed(work, "same-tree")
    stop(path, "s")
    code, out, _ = stop(path, "s", active=True)
    check("on the same tree it does not claim the gate fails now",
          code == 0 and "failed when last run" in out and "still" not in out, (code, out))


def test_unjudgeable_values(work: Path) -> None:
    passing = "print('ok')\n"
    for name, config, gate, says in (
            ("expect-number", CONFIG + "[done.expect]\ntest = 5\n", passing, "[done.expect].test must be"),
            ("expect-table", CONFIG.replace('run = ["test"]', 'run = ["test"]\nexpect = "ok"'), passing,
             "[done.expect] must be a table"),
            ("blank", CONFIG.replace("python3 check.py", " "), passing, "[commands].test is empty"),
            ("quote", CONFIG.replace('"python3 check.py"', "'''python3 \"x'''"), passing, "No closing quotation"),
            ("zero", CONFIG.replace('run = ["test"]', 'run = ["test"]\ngate_timeout_s = 0'), passing,
             "gate_timeout_s must be a number above 0"),
            ("string", CONFIG.replace('run = ["test"]', 'run = ["test"]\ngate_timeout_s = "9"'), passing,
             "gate_timeout_s must be a number above 0"),
            ("pattern", CONFIG + '[done.expect]\ntest = "("\n', passing, "is not a valid pattern"),
            ("repeat-count", CONFIG + '[done.expect]\ntest = "a{99999999999}"\n', passing, "repetition number"),
            ("expires", CONFIG.replace('run = ["test"]', 'run = ["test"]\ngate_timeout_s = 1'), SLOW,
             "timed out after 1 s")):
        path = changed(work, name, config, gate)
        code, out, err = stop(path, "s")
        check(f"{name}: no block, no traceback, and the user is told why",
              code == 0 and says in out and "not run to the end" not in out and "Traceback" not in err, (code, out, err))
        edit(path)
        code, out, err = stop(path, "s")
        check(f"{name}: told only once", code == 0 and out == "" and err == "", (code, out, err))
    path = changed(work, "float", CONFIG.replace('run = ["test"]', 'run = ["test"]\ngate_timeout_s = 600.0'))
    check("a fractional gate_timeout_s keeps the check on", stop(path, "s")[0] == 2)
    path = changed(work, "bad-pattern-fails", CONFIG + '[done.expect]\ntest = "("\n')
    check("a failing gate with an invalid pattern still blocks", stop(path, "s")[0] == 2)


def test_started_in_subfolder(work: Path) -> None:
    path = repo(work, "sub-start")
    (path / "sub").mkdir()
    edit(path)
    config, root = nonslop_config.load_config(path)
    nonslop_config.record_session_start(config, root, path / "sub", "s")
    code, _, err = stop(path, "s")
    check("a session started in a subfolder that changed nothing is not blocked", code == 0, (code, err))


def test_unusable_scratch(work: Path) -> None:
    for branch in ("main", "claude/x"):
        path = repo(work, f"scratch-{len(branch)}")
        if branch != "main":
            git(path, "checkout", "-q", "-b", branch)
        (path / "scratch").write_text("", encoding="utf-8")
        code, _, err = stop(path, "s")
        check(f"a scratch that is a file gives no traceback on {branch}", code == 0 and "Traceback" not in err,
              (code, err))


def test_shell_syntax(work: Path) -> None:
    config = CONFIG.replace('run = ["test"]', 'run = ["chained", "test"]').replace(
        "[commands]", '[commands]\nchained = "python3 check.py && python3 check.py"')
    path = changed(work, "chained", config)
    code, _, err = stop(path, "s")
    check("beside a command with shell syntax the other gates still run",
          code == 2 and "gate 'test' failed" in err and "[commands].chained" not in err, (code, err))
    code, out, err = stop(path, "s", active=True)
    check("and the user is told which command is refused and why, without a block",
          code == 0 and "[commands].chained holds `&&`" in out and "without a shell" in out, (code, out, err))
    edit(path)
    code, out, err = stop(path, "s")
    check("only once", code == 0 and "[commands].chained" not in out + err, (code, out, err))
    path = changed(work, "chained-slop", config, "print('ok')\n")
    (path / "bad.py").write_text("import os  # noqa\n", encoding="utf-8")
    payload = {"cwd": str(path), "session_id": "s", "hook_event_name": "Stop", "last_assistant_message": "done"}
    result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "slop_stop.py")], input=json.dumps(payload),
                            capture_output=True, text=True, check=False)
    check("and the slop check still runs", result.returncode == 2 and "bad.py" in result.stderr,
          (result.returncode, result.stdout, result.stderr))


def run_tests(work: Path) -> None:
    test_shell_syntax(work)
    test_missing_heavy_executable(work)
    test_reverted_and_same_tree(work)
    test_unjudgeable_values(work)
    test_started_in_subfolder(work)
    test_unusable_scratch(work)
    test_blocks_once_then_passes(work)
    test_coordinator(work)
    test_unchanged(work)
    test_repeat(work)
    test_stop_hook_active(work)
    test_time_limit(work)
    test_could_not_start(work)
    test_opt_out_and_nothing_to_do(work)
    test_no_commits(work)
    test_worktrees(work)


def main() -> int:
    return run("test-plain-finish-", run_tests, lambda: (passed, failed))


if __name__ == "__main__":
    sys.exit(main())
