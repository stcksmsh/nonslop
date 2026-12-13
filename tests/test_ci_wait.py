"""`nonslop ci`: waits on a pull request's check runs and commit statuses through a fake `gh` that serves
canned REST answers in sequence, on a fake clock (one CLI run sleeps for real, 5 s). Also checks the
classification matches its twin, guard.py's `Guard.ci_problem`. Run: python3 tests/test_ci_wait.py"""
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
ci_wait = importlib.import_module("ci_wait")
guard = importlib.import_module("guard")

A, B = "a" * 40, "b" * 40
BASE = "repos/{owner}/{repo}"
# Serves plan[path][n] on the n-th call for that path (the last answer repeats); query strings are ignored.
FAKE_GH = """\
import json, os, sys
from pathlib import Path
state = Path(os.environ["FAKE_GH_DIR"])
path = sys.argv[2].split("?")[0]
with open(state / "calls.log", "a", encoding="utf-8") as log:
    log.write(path + "\\n")
answers = json.loads((state / "plan.json").read_text())[path]
seen = sum(1 for line in (state / "calls.log").read_text().splitlines() if line == path) - 1
answer = answers[min(seen, len(answers) - 1)]
if "err" in answer:
    sys.stderr.write(answer["err"] + "\\n")
    sys.exit(1)
print(json.dumps(answer["json"]))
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


def pull(sha: str = A, state: str = "open", merged: bool = False) -> dict:
    return {"json": {"number": 7, "state": state, "merged_at": "2026-12-13T00:00:00Z" if merged else None,
                     "head": {"ref": "claude/x", "sha": sha}}}


def runs(*items: tuple) -> dict:
    """(id, name, status, conclusion) per check run."""
    return {"json": {"check_runs": [{"id": i, "name": n, "status": s, "conclusion": c, "details_url": f"https://ci/{n}"}
                                    for i, n, s, c in items]}}


def statuses(*items: tuple) -> dict:
    return {"json": {"statuses": [{"context": c, "state": s, "target_url": f"https://legacy/{c}"} for c, s in items]}}


class Fake:
    def __init__(self, work: Path) -> None:
        self.dir = work / "gh"
        bin_dir = work / "bin"
        self.dir.mkdir()
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(f"#!{sys.executable}\n" + FAKE_GH, encoding="utf-8")
        (bin_dir / "gh").chmod(0o755)
        os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
        os.environ["FAKE_GH_DIR"] = str(self.dir)

    def plan(self, pulls: list, by_head: dict[str, tuple[list, list]]) -> None:
        plan = {f"{BASE}/pulls/7": pulls}
        for sha, (check_runs, legacy) in by_head.items():
            plan[f"{BASE}/commits/{sha}/check-runs"] = check_runs
            plan[f"{BASE}/commits/{sha}/status"] = legacy
        (self.dir / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        (self.dir / "calls.log").unlink(missing_ok=True)

    def calls(self) -> list[str]:
        return (self.dir / "calls.log").read_text().splitlines()


def call(*args: str) -> tuple[int | str | None, str, str, float]:
    """cmd_ci on a fake clock that sleeps by moving time forward; returns (code, stdout, stderr, seconds)."""
    now = [0.0]
    ci_wait.clock, ci_wait.sleep = (lambda: now[0]), (lambda s: now.__setitem__(0, now[0] + s))
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = ci_wait.cmd_ci(list(args))
        except SystemExit as stop:
            code = stop.code
    return code, out.getvalue(), err.getvalue(), now[0]


PENDING_TWO = runs((1, "build", "in_progress", None), (2, "lint", "queued", None))
PASSED_TWO = runs((1, "build", "completed", "success"), (2, "lint", "completed", "success"))


def cli_cases(fake: Fake) -> None:
    fake.plan([pull()], {A: ([PENDING_TWO, PASSED_TWO], [statuses(("legacy", "pending")), statuses(("legacy", "success"))])})
    done = subprocess.run([sys.executable, str(PLUGIN / "cli" / "nonslop"), "ci", "7", "--interval", "5"],
                          capture_output=True, text=True, timeout=120, check=False)
    lines = done.stdout.splitlines()
    check("cli: pending then success for two check runs and one status exits 0, each check printed once",
          done.returncode == 0 and all(sum(line.split()[1:2] == [n] for line in lines) == 1 for n in ("build", "lint", "legacy"))
          and all(line.startswith(("pass", "nonslop ci:")) for line in lines), (done.returncode, done.stdout, done.stderr))
    check("cli: one line per state change, not per poll",
          len(lines) == 6 and lines[1] == "nonslop ci: 3 still running", lines)

    fake.plan([pull()], {A: ([runs((1, "build", "completed", "success"), (2, "lint", "completed", "failure"))],
                             [statuses(("legacy", "error"))])})
    done = subprocess.run([sys.executable, str(PLUGIN / "cli" / "nonslop"), "ci", "7"],
                          capture_output=True, text=True, timeout=60, check=False)
    check("cli: a failing run exits 1 with its name and URL, a failing status with its target URL",
          done.returncode == 1 and "FAIL  lint  https://ci/lint" in done.stdout
          and "FAIL  legacy  https://legacy/legacy" in done.stdout and "2 of 3 checks failed" in done.stdout,
          (done.returncode, done.stdout))


def wait_cases(fake: Fake) -> None:
    lint = (2, "lint", "in_progress", None)
    fake.plan([pull()], {A: ([runs((1, "build", "completed", "failure"), lint), runs((1, "build", "queued", None), lint),
                              PASSED_TWO], [statuses()])})
    code, out, _, _ = call("7")
    check("re-run: failure -> queued -> success while another check runs ends on the final state",
          code == 0 and "FAIL  build" in out and out.rstrip().endswith("all 2 checks passed"), (code, out))

    fake.plan([pull()], {A: ([PENDING_TWO], [statuses(("legacy", "success"))])})
    code, out, _, seconds = call("7", "--timeout", "60", "--interval", "5")
    check("timeout exits 2 and lists what is still running", code == 2 and seconds >= 60
          and out.endswith("still running:\n  build\n  lint\n") and "pass  legacy" in out, (code, out, seconds))

    fake.plan([pull()], {A: ([runs()], [statuses()])})
    code, out, _, seconds = call("7")
    check("no checks past the grace exits 3", code == 3 and seconds >= ci_wait.GRACE and "no checks ran" in out,
          (code, out, seconds))

    fake.plan([pull()], {A: ([runs((1, "build", "completed", "skipped"), (2, "lint", "completed", "neutral"))], [statuses()])})
    code, out, _, _ = call("7")
    check("every check skipped or neutral exits 3, saying so and not that no checks ran",
          code == 3 and "all 2 checks were skipped or neutral; none passed" in out and "no checks ran" not in out
          and "skip  build" in out, (code, out))
    fake.plan([pull()], {A: ([runs((1, "build", "completed", "success"), (2, "lint", "completed", "skipped"))], [statuses()])})
    check("success plus skipped still exits 0", call("7")[0] == 0)

    fake.plan([pull(merged=True, state="closed")], {})
    check("merged pull request exits 6", call("7")[:2] == (6, "nonslop ci: #7 is merged\n"), call("7"))
    fake.plan([pull(merged=True, state="closed")], {A: ([runs((1, "build", "completed", "failure"))], [statuses()])})
    check("merged while checks fail is still 6", call("7")[0] == 6)
    fake.plan([pull()], {A: ([PASSED_TWO], [statuses()])})
    check("a passed pull request still exits 0", call("7")[0] == 0)

    rerun = runs((1, "build", "completed", "failure"), (2, "lint", "completed", "failure"), (3, "docs", "in_progress", None))
    fixed = runs((1, "build", "completed", "success"), (2, "lint", "completed", "failure"), (3, "docs", "completed", "success"))
    fake.plan([pull()], {A: ([rerun, fixed], [statuses()])})
    code, out, _, _ = call("7")
    lines = out.splitlines()
    check("a check that failed then passed on re-run is not named in the final failing lines",
          code == 1 and "FAIL  build" in out and lines[-2] == "nonslop ci: #7 at aaaaaaaaa: 1 of 3 checks failed"
          and lines[-1] == "  failing now: lint  https://ci/lint" and out.count("failing now") == 1, (code, out))

    big_runs = [{"json": {"check_runs": [{"id": i, "name": f"r{i}", "status": "completed",
                                          "conclusion": "failure" if i == 149 else "success"}
                                         for i in range(lo, hi)]}} for lo, hi in ((0, 100), (100, 150))]
    big_status = [{"json": {"statuses": [{"context": f"s{i}", "state": "success"} for i in range(lo, hi)]}}
                  for lo, hi in ((0, 100), (100, 120))]
    fake.plan([pull()], {A: (big_runs, big_status)})
    code, out, _, _ = call("7")
    check("150 check runs and 120 statuses are read across pages and all judged",
          code == 1 and "1 of 270 checks failed" in out and "failing now: r149" in out
          and fake.calls().count(f"{BASE}/commits/{A}/check-runs") == 2
          and fake.calls().count(f"{BASE}/commits/{A}/status") == 2, (code, out[-300:], fake.calls()))
    fake.plan([pull(state="closed")], {})
    check("closed unmerged pull request exits 5", call("7")[:2] == (5, "nonslop ci: #7 is closed without merging\n"))

    fake.plan([pull(A), pull(B)], {A: ([PENDING_TWO], [statuses()]), B: ([PASSED_TWO], [statuses()])})
    code, out, _, _ = call("7")
    check("head moving mid-wait switches to the new head and says so once",
          code == 0 and out.count("head moved to bbbbbbbbb") == 1 and "checks passed" in out
          and f"{BASE}/commits/{B}/check-runs" in fake.calls(), (code, out))


def failure_cases(fake: Fake) -> None:
    fake.plan([{"err": "gh: Not Found (HTTP 404)"}], {})
    code, _, err, _ = call("7")
    check("a pull request that does not exist exits 4 with gh's message, without retrying a 404",
          code == 4 and "HTTP 404" in err and len(fake.calls()) == 1, (code, err, fake.calls()))

    bad = {"err": "gh: Bad Gateway (HTTP 502)"}
    fake.plan([bad], {})
    code, out, err, _ = call("7")
    check("three unreadable polls in a row exit 4 with two retry lines and one giving-up line",
          code == 4 and "HTTP 502" in err and out.count("GitHub unreadable, retrying: gh: Bad Gateway") == 2
          and out.count("GitHub unreadable, giving up: gh: Bad Gateway") == 1
          and out.rstrip().endswith("giving up: gh: Bad Gateway (HTTP 502)")
          and len(fake.calls()) == 3, (code, out, err, fake.calls()))

    gone = {"err": "gh: No commit found for SHA (HTTP 404)"}
    fake.plan([pull()], {A: ([gone, PASSED_TWO], [statuses()])})
    code, out, _, _ = call("7")
    check("a 404 on the head's check runs is a failed poll, retried, not fatal",
          code == 0 and out.count("retrying: gh: No commit found") == 1 and "all 2 checks passed" in out, (code, out))

    for message in ("gh: Bad credentials (HTTP 401)", "To get started with GitHub CLI, please run:  gh auth login"):
        fake.plan([{"err": message}], {})
        code, out, err, _ = call("7")
        check(f"an authentication error exits 4 on the first poll: {message[:30]}",
              code == 4 and message in err and "retrying" not in out and len(fake.calls()) == 1,
              (code, out, err, fake.calls()))

    path = os.environ["PATH"]
    empty = fake.dir.parent / "empty-bin"
    empty.mkdir()
    os.environ["PATH"] = str(empty)
    try:
        code, out, err, _ = call("7")
    finally:
        os.environ["PATH"] = path
    check("gh not installed exits 4 on the first poll", code == 4 and "gh is not installed" in err and "retrying" not in out,
          (code, out, err))

    fake.plan([bad, bad, pull()], {A: ([PASSED_TWO], [statuses()])})
    code, out, _, _ = call("7")
    check("two failed polls then a good one reach the real verdict",
          code == 0 and out.count("retrying") == 2 and out.rstrip().endswith("all 2 checks passed"), (code, out))

    fake.plan([bad, pull(), bad, bad, pull()], {A: ([PENDING_TWO, PASSED_TWO], [statuses()])})
    code, out, _, _ = call("7")
    check("a good poll resets the failure count", code == 0 and out.count("retrying") == 3, (code, out))

    fake.plan([bad], {})
    code, out, _, seconds = call("7", "--timeout", "5", "--interval", "5")
    check("a timeout while retrying exits 2", code == 2 and seconds >= 5 and "timed out" in out, (code, out, seconds))

    for args in (["7", "--interval", "4"], ["7", "--interval", "nan"], ["7", "--timeout", "inf"], ["x"], [], ["7", "--wat"]):
        check(f"usage error exits 64: {args}", call(*args)[0] == 64)

    fake.plan([pull()], {A: ([PENDING_TWO], [statuses()])})

    def interrupt(_: float) -> None:
        raise KeyboardInterrupt
    now = [0.0]
    ci_wait.clock, ci_wait.sleep = (lambda: now[0]), interrupt
    with contextlib.redirect_stdout(io.StringIO()):
        code = ci_wait.cmd_ci(["7"])
    check("Ctrl-C exits 130 without a traceback", code == 130)


def verdict_of_wait(runs_: list, statuses_: list) -> str:
    checks = ci_wait.classify(runs_, statuses_)
    states = {state for _, _, state, _ in checks}
    return ("none" if not checks else "fail" if "fail" in states else "pending" if "pending" in states
            else "pass" if "pass" in states else "skipped")


def verdict_of_guard(runs_: list, statuses_: list) -> str:
    class Pages:
        def pages(self, _path: str, key: str) -> list:
            return runs_ if key == "check_runs" else statuses_
    problem = guard.Guard.ci_problem(Pages(), A, {}, BASE)
    return ("pass" if problem is None else "fail" if problem.startswith("CI is failing") else
            "pending" if "still running" in problem else "none" if problem.startswith("no CI checks") else
            "skipped" if "skipped or neutral" in problem else problem)


def twin_cases() -> None:
    run_kinds = [("queued", None), ("in_progress", None), ("completed", "success"), ("completed", "neutral"),
                 ("completed", "skipped"), ("completed", "failure"), ("completed", "cancelled"),
                 ("completed", "timed_out"), ("completed", "action_required"), ("completed", None)]
    status_kinds = ["success", "pending", "failure", "error", None]
    fixtures = [([], [])]
    fixtures += [([{"name": "r", "status": s, "conclusion": c}], []) for s, c in run_kinds]
    fixtures += [([], [{"context": "s", "state": s}]) for s in status_kinds]
    fixtures += [([{"name": "r", "status": s, "conclusion": c}], [{"context": "s", "state": t}])
                 for s, c in run_kinds for t in status_kinds]
    fixtures += [(["not a dict"], [{"context": "s", "state": "success"}])]
    differ = [(f, verdict_of_wait(*f), verdict_of_guard(*f)) for f in fixtures
              if verdict_of_wait(*f) != verdict_of_guard(*f)]
    check(f"ci_wait.classify and guard's ci_problem agree on {len(fixtures)} fixtures", not differ, differ)


def body(work: Path) -> None:
    real = ci_wait.clock, ci_wait.sleep, os.environ.get("PATH", "")
    try:
        fake = Fake(work)
        cli_cases(fake)
        wait_cases(fake)
        failure_cases(fake)
        twin_cases()
    finally:
        ci_wait.clock, ci_wait.sleep, os.environ["PATH"] = real
        os.environ.pop("FAKE_GH_DIR", None)


def totals() -> tuple[int, int]:
    return passed, failed


sys.exit(run("ci-wait-", body, totals))
