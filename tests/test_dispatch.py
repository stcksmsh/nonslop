"""`nonslop dispatch`: queue order, the heavy lock, one owner per branch, stale pids, done, the gate's
park and fail, show, and `label` against a stub gh. Run: python3 tests/test_dispatch.py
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
dispatch = importlib.import_module("dispatch")
gate = importlib.import_module("gate")

QUEUE = """\
[[job]]
repo = "kabl"
branch = "claude/a"
heavy = true
note = "kabl build"

[[job]]
repo = "aegis"
pr = 7
branch = "claude/b"
heavy = true
note = "aegis build"

[[job]]
repo = "overgrown"
branch = "claude/c"
heavy = false
note = "docs"

[[job]]
repo = "./kabl"
branch = "claude/a"
heavy = false
note = "kabl again, same branch"
"""
FAKE_GH = """\
import json, os, sys
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps([os.getcwd(), *sys.argv[1:]]) + "\\n")
args = sys.argv[1:]
if "-X" not in args and args[1].endswith("/labels/" + os.environ.get("FAKE_GH_MISSING", "-")):
    sys.stderr.write("gh: Not Found (HTTP 404)\\n")
    sys.exit(1)
if "DELETE" in args and os.environ.get("FAKE_GH_UNLABELED"):
    sys.stderr.write("gh: Label does not exist (HTTP 404)\\n")
    sys.exit(1)
if "POST" in args and os.environ.get("FAKE_GH_FAIL_POST"):
    sys.stderr.write("gh: Forbidden (HTTP 403)\\n")
    sys.exit(1)
"""
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:600]}")


def call(*args: str) -> tuple[int | str | None, str]:
    code, out, _ = call_err(*args)
    return code, out


def call_err(*args: str) -> tuple[int | str | None, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = dispatch.cmd_dispatch(list(args))
        except SystemExit as stop:
            code = stop.code
    return code, out.getvalue(), err.getvalue()


def dead_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def body(work: Path) -> None:
    real = gate.evaluate, os.environ.get("PATH", "")
    try:
        cases(work)
    finally:
        gate.evaluate, os.environ["PATH"] = real


def cases(work: Path) -> None:
    gate_code = [0]
    gate.evaluate = lambda _path: gate_code[0]
    queue = work / "queue.toml"
    queue.write_text(QUEUE, encoding="utf-8")
    state_file = work / "queue.state.json"
    live, other_live = str(os.getpid()), str(os.getppid())

    code, out, err = call_err("next", str(queue), "--owner", "w1")
    check("next without --pid is a usage error (2) and claims nothing", code == 2 and "--pid PID" in err
          and out == "" and not state_file.exists(), (code, out, err))

    code, out = call("next", str(queue), "--owner", "w1", "--pid", live)
    check("next claims the first job in file order", code == 0 and out.startswith(f"job 1: {work / 'kabl'} claude/a heavy"), out)
    state = json.loads(state_file.read_text(encoding="utf-8"))
    check("state sits beside the queue with owner, pid, time and the heavy lock",
          state["jobs"]["1"]["owner"]["id"] == "w1" and state["jobs"]["1"]["owner"]["pid"] == int(live)
          and isinstance(state["jobs"]["1"]["owner"]["time"], int) and state["heavy"]["job"] == 1, state)

    code, out = call("next", str(queue), "--owner", "w2", "--pid", other_live)
    check("heavy lock held: next skips heavy job 2 and gives job 3", code == 0 and out.startswith("job 3:"), out)

    code, out = call("next", str(queue), "--owner", "w3", "--pid", other_live)
    check("another live owner holds kabl claude/a: job 4 refused, nothing claimable",
          code == 1 and "none claimable" in out, out)

    code, out = call("next", str(queue), "--owner", "w1", "--pid", live)
    check("the owner holding the branch may claim its second job on it", code == 0 and out.startswith("job 4:"), out)

    code, out = call("done", str(queue), "1")
    check("done marks job 1", code == 0 and out.startswith("done job 1:"), out)
    state = json.loads(state_file.read_text(encoding="utf-8"))
    check("done releases the claim and the heavy lock", state["jobs"]["1"]["done"] is True
          and state["jobs"]["1"]["owner"] is None and state["heavy"] is None, state)

    code, out = call("next", str(queue), "--owner", "w2", "--pid", other_live)
    check("freed heavy lock goes to job 2", code == 0 and out.startswith("job 2:") and "pr #7" in out, out)

    code, out = call("show", str(queue))
    lines = out.splitlines()
    check("show prints a header and one row per job", len(lines) == 5 and lines[0].split()[:8] ==
          ["#", "repo", "branch", "pr", "heavy", "owner", "lock", "done"], out)
    check("show: job 1 done, job 2 holds the lock with its owner",
          lines[1].split()[:8] == ["1", "kabl", "claude/a", "-", "yes", "-", "-", "yes"] and f"w2 pid {other_live}" in lines[2] and " held " in lines[2], out)

    # Job 2's owner dies: its claim and the heavy lock are stale.
    state = json.loads(state_file.read_text(encoding="utf-8"))
    gone = dead_pid()
    state["jobs"]["2"]["owner"]["pid"] = state["heavy"]["pid"] = gone
    state_file.write_text(json.dumps(state), encoding="utf-8")
    code, out = call("show", str(queue))
    check("show marks a dead owner and a stale lock", "(dead)" in out and " stale " in out, out)
    code, out = call("next", str(queue), "--owner", "w5", "--pid", live)
    check("a dead pid's claim and heavy lock are released and job 2 is claimed again",
          code == 0 and out.startswith("job 2:"), out)
    state = json.loads(state_file.read_text(encoding="utf-8"))
    check("the new claim and lock belong to the new owner",
          state["jobs"]["2"]["owner"]["id"] == "w5" and state["heavy"]["pid"] == int(live), state)

    for number in ("2", "3", "4"):
        call("done", str(queue), number)
    code, out = call("next", str(queue), "--owner", "w1", "--pid", live)
    check("all done: next says so and exits 1", code == 1 and "every job is done" in out, out)

    gate_code[0] = 2
    code, out = call("next", str(queue), "--owner", "w1", "--pid", live)
    check("gate park: next exits 2", code == 2, out)
    gate_code[0] = 1
    fresh = work / "fresh.toml"
    fresh.write_text(QUEUE, encoding="utf-8")
    code, out = call("next", str(fresh), "--owner", "w1", "--pid", live)
    check("gate failing: next claims nothing", code == 1 and "gate failed" in out
          and not (work / "fresh.state.json").exists(), out)
    gate_code[0] = 0

    fresh.write_text(QUEUE.replace('repo = "kabl"', 'repo = "aegis2"', 1), encoding="utf-8")
    (work / "fresh.state.json").write_text(json.dumps({"jobs": {"1": {"repo": "kabl", "branch": "claude/a"}}}), encoding="utf-8")
    code, out = call("next", str(fresh), "--owner", "w1", "--pid", live)
    check("a state that no longer matches the queue is refused", "does not match the queue" in str(code), code)

    code, _ = call("done", str(queue), "9")
    check("refused: done 9", isinstance(code, str), code)
    for args in (["done", str(queue), "0"], ["next", str(queue)],
                 ["next", str(queue), "--owner", "w", "--pid", "x"], ["label", str(work), "7", "other"]):
        code, _ = call(*args)
        check(f"usage error: {' '.join(args[:1] + args[2:])}", code == 2, code)
    bad = work / "bad.toml"
    bad.write_text('[[job]]\nrepo = "r"\nbranch = "b"\nheavy = "yes"\n', encoding="utf-8")
    code, _ = call("show", str(bad))
    check("a non-boolean heavy is refused", "`heavy` must be true or false" in str(code), code)

    label_cases(work)


def label_cases(work: Path) -> None:
    bin_dir, repo, log = work / "bin", work / "repo", work / "gh.log"
    bin_dir.mkdir()
    repo.mkdir()
    (bin_dir / "gh").write_text(f"#!{sys.executable}\n" + FAKE_GH, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
    os.environ["FAKE_GH_LOG"] = str(log)

    def calls() -> list[list[str]]:
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        log.unlink(missing_ok=True)
        return [json.loads(line) for line in lines]

    code, out = call("label", str(repo), "12", "needs-device")
    made = calls()
    check("label: existing label is added and the other removed, in the repo dir",
          code == 0 and [c[1:] for c in made] == [
              ["api", "repos/{owner}/{repo}/labels/needs-device"],
              ["api", "-X", "POST", "repos/{owner}/{repo}/issues/12/labels", "-f", "labels[]=needs-device"],
              ["api", "-X", "DELETE", "repos/{owner}/{repo}/issues/12/labels/cloud-ok"]]
          and all(c[0] == str(repo) for c in made), made)

    os.environ["FAKE_GH_MISSING"], os.environ["FAKE_GH_UNLABELED"] = "cloud-ok", "1"
    code, out = call("label", str(repo), "12", "cloud-ok")
    made = calls()
    check("label: a missing label is created first; the other label being absent is fine",
          code == 0 and made[1][1:6] == ["api", "-X", "POST", "repos/{owner}/{repo}/labels", "-f"]
          and "name=cloud-ok" in made[1] and len(made) == 4 and "cloud-ok set, needs-device removed" in out, made)

    os.environ["FAKE_GH_FAIL_POST"] = "1"
    code, out = call("label", str(repo), "12", "cloud-ok")
    check("label: a gh failure is reported and exits non-zero", "HTTP 403" in str(code), code)
    for key in ("FAKE_GH_MISSING", "FAKE_GH_UNLABELED", "FAKE_GH_FAIL_POST", "FAKE_GH_LOG"):
        os.environ.pop(key)


def totals() -> tuple[int, int]:
    return passed, failed


sys.exit(run("dispatch-", body, totals))
