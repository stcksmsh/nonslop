#!/usr/bin/env python3
"""`nonslop run` ended the hard way: `kill -9` at points spread over a whole run, in the middle of a model call and
of the checks, and a second process on the same run. Whatever the moment, a resume ends with the same branch.
Run: python3 tests/test_run_crash.py [every]     `every` kills at every single point (many minutes)
"""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from run_fake import GOOD, PROGRAM, Case, builds, check, git, plans, reviews, run_tests

BRANCH = "nonslop/add-a-shout-function"
POINTS = 12
# Every write to the run's files and every program started is a point; the process dies just before point KILL_AT.
KILLED = """import itertools, os, signal, subprocess, sys
points, at = itertools.count(1), int(os.environ.get("KILL_AT", "0"))
def deadly(call):
    def counted(*args, **kw):
        point = next(points)
        if point == at:
            os.kill(os.getpid(), signal.SIGKILL)
        if not at and os.environ.get("KILL_LOG"):
            open(os.environ["KILL_LOG"], "a").write(f"{point} {call.__qualname__} {args[1:2]}\\n")
        return call(*args, **kw)
    return counted
subprocess.Popen.__init__ = deadly(subprocess.Popen.__init__)
""" + PROGRAM.replace("import run_cli\n", """import run_cli
import run_state
run_state.Run.save = deadly(run_state.Run.save)
run_state.Run._append = deadly(run_state.Run._append)
""")


def script() -> dict:
    return {"planner": [{**plans(), "repeat": True}], "builder": [builds(repeat=True)], "reviewer": [reviews(repeat=True)]}


def whole(case: Case) -> str:
    """What is wrong with the end state, or ""."""
    trees = git(case.repo, "worktree", "list").splitlines()
    wrong = [text for text, bad in (
        ("a worktree is left", len(trees) != 1),
        ("the branch does not hold the change", git(case.repo, "show", f"{BRANCH}:greet.py") + "\n" != GOOD["greet.py"]),
        ("not one commit", git(case.repo, "rev-list", "--count", f"main..{BRANCH}") != "1"),
        ("another branch", git(case.repo, "branch", "--format=%(refname:short)").split() != ["main", BRANCH]),
        ("the owner's checkout changed", git(case.repo, "status", "--porcelain") != ""),
        ("a stage was paid for more than twice", any(len(case.calls(role)) > 2 for role in ("planner", "builder", "reviewer"))),
    ) if bad]
    return ", ".join(wrong)


def test_kill_anywhere(work: Path) -> None:
    case = Case(work / "count", script())
    case.program.write_text(KILLED)
    case.env["KILL_LOG"] = str(work / "points.txt")
    out = case.run("add a shout function")
    points = (work / "points.txt").read_text().splitlines()
    check("the run that is counted succeeds", out.returncode == 0 and len(points) > 30, out.stdout + out.stderr)
    step = 1 if sys.argv[1:] == ["every"] else max(1, len(points) // POINTS)
    for at in range(2, len(points) + 1, step):
        case = Case(work / f"at-{at}", script())
        case.program.write_text(KILLED)
        case.env["KILL_AT"] = str(at)
        first = case.run("add a shout function")
        del case.env["KILL_AT"]
        started = bool(list(case.repo.glob(".claude/**/state.json")))
        second = case.run("--resume") if started else case.run("add a shout function")
        ready = second.returncode == 0 or "no run to go on with" in second.stderr  # killed after the last write
        check(f"killed before point {at} of {len(points)} ({points[at - 1].split(' ', 1)[1][:70]})",
              first.returncode == -signal.SIGKILL and ready and not whole(case),
              f"{first.returncode} {second.returncode} {whole(case)}\n{first.stdout}\n----\n{second.stdout}{second.stderr}")


def start(case: Case, *args: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, str(case.program), *args], cwd=case.repo, env=case.env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def wait_for(case: Case, role: str) -> None:
    until = time.monotonic() + 60
    while not case.calls(role) and time.monotonic() < until:
        time.sleep(0.1)


def test_kill_during_model_call(work: Path) -> None:
    for role in ("planner", "builder", "reviewer"):
        answers = script()
        slow = {**answers[role][0], "sleep": 60}
        del slow["repeat"]
        case = Case(work / role, {**answers, role: [slow, *answers[role]]})
        going = start(case, "add a shout function")
        wait_for(case, role)
        check(f"the {role} is at work", len(case.calls(role)) == 1)
        going.send_signal(signal.SIGKILL)
        going.communicate()
        out = case.run("--resume")
        check(f"killed while the {role} was at work, the run goes on", out.returncode == 0 and not whole(case),
              whole(case) + out.stdout + out.stderr)
        check("... and says that a call's cost is not known", "before saying what it cost" in out.stdout
              and "at most $" in out.stdout, out.stdout)


def test_only_its_own(work: Path) -> None:
    """The same request in the same second gives a run in another repository the same id."""
    case = Case(work, script())
    case.run("add a shout function", "--budget", "0.05")
    folder = next(case.repo.glob(".claude/**/state.json")).parent
    others = [subprocess.Popen(["sleep", "60"], env={**os.environ, "NONSLOP_RUN": mark})
              for mark in (str(folder), folder.name, str(work / "elsewhere" / folder.name))]
    out = case.run("--resume", "--budget", "5")
    ended = [other.poll() is not None for other in others]
    for other in others:
        other.kill()
        other.wait()
    check("a resume ends the programs its own run left behind and no others", ended == [True, False, False]
          and out.returncode == 0 and "ended 1 model program" in out.stdout, (ended, out.stdout + out.stderr))


def running(pid_file: Path) -> bool:
    """Whether the program whose number is in the file still runs, and end it."""
    pid = int(pid_file.read_text())
    try:
        lives = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except FileNotFoundError:
        return False
    if lives:
        os.kill(pid, signal.SIGKILL)
    return lives


def test_shared_programs(work: Path) -> None:
    """A check may start a program for the whole machine, as gpg and gradle do. It is not the run's to end."""
    pid = work / "daemon.pid"
    answers = script()
    case = Case(work, {**answers, "reviewer": [{**reviews(), "kill": True}, *answers["reviewer"]]})
    (work / "check.sh").write_text(f"[ -s {pid} ] || {{ setsid sleep 120 </dev/null >/dev/null 2>&1 & echo $! > {pid}; }}\n")
    first = case.run("--check", f"sh {work / 'check.sh'}", "add a shout function")
    out = case.run("--resume")
    check("a program that a check left for the whole machine outlives the run and its resume",
          first.returncode == -signal.SIGKILL and out.returncode == 0 and running(pid), out.stdout + out.stderr)


def programs(case: Case) -> list[str]:
    """The model programs of this case that are running."""
    mark, found = f"FAKE_MODEL={case.model}".encode(), []
    for folder in Path("/proc").glob("[0-9]*"):
        try:
            if mark in (folder / "environ").read_bytes().split(b"\0"):
                found.append((folder / "cmdline").read_text().replace("\0", " "))
        except OSError:
            continue
    return found


def test_interrupt(work: Path) -> None:
    answers = script()
    case = Case(work, {**answers, "builder": [{**builds(), "sleep": 60}, *answers["builder"]]})
    going = start(case, "add a shout function")
    wait_for(case, "builder")
    second = case.run("--resume")
    check("a second process on the same run is refused", second.returncode == 1 and "worked on by another process" in second.stderr,
          second.stdout + second.stderr)
    status = case.run("--status")
    check("--status shows it as running", "running" in status.stdout, status.stdout)
    during = programs(case)
    going.send_signal(signal.SIGINT)
    _, err = going.communicate(timeout=30)
    check("Ctrl-C ends it with the command to go on", going.returncode == 130 and "To go on:" in err and "Traceback" not in err,
          (going.returncode, err))
    check("... and leaves no program running", during and not programs(case), (during, programs(case)))
    out = case.run("--resume")
    check("... and the run goes on", out.returncode == 0 and not whole(case), whole(case) + out.stdout + out.stderr)


if __name__ == "__main__":
    os.environ.pop("KILL_AT", None)
    sys.exit(run_tests("run-crash-", globals()))
