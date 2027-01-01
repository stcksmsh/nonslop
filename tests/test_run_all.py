"""run_all.py ends its output with each failed file's failed checks, or the error that stopped it.
Run: python3 tests/test_run_all.py"""
import subprocess
import sys
from pathlib import Path

from harness import ROOT, run

RUN_ALL = (ROOT / "tests" / "run_all.py").read_text(encoding="utf-8")
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{str(detail)[:1500]}")


def run_all(work: Path, name: str, **files: str) -> tuple[int, list[str]]:
    """The exit code and output lines of a copy of run_all.py over `files`, with a time limit of 5 s per file."""
    tests = work / name / "tests"
    tests.mkdir(parents=True)
    (tests / "run_all.py").write_text(RUN_ALL.replace("TIMEOUT = 600", "TIMEOUT = 5"), encoding="utf-8")
    for stem, source in files.items():
        (tests / f"{stem}.py").write_text(source, encoding="utf-8")
    result = subprocess.run([sys.executable, str(tests / "run_all.py")], capture_output=True, text=True,
                            timeout=120, check=False)
    return result.returncode, result.stdout.splitlines()


# More lines after the failed check than gates shows of a tail, as the other files' output would be.
FAILING = ("import sys\nprint('pass  first thing')\nprint('FAIL  the broken thing')\n"
           "print('detail\\n' * 500)\nsys.exit(1)\n")
CRASHING = "print('pass  first thing', flush=True)\nraise KeyError('boom')\n"
HANGING = "import time\nprint('pass  first thing', flush=True)\ntime.sleep(60)\n"
PASSING = "print('pass  fine')\nprint('detail\\n' * 50)\n"
KILLED = ("import os, signal\nprint('pass  first thing')\nprint('FAIL  the broken thing', flush=True)\n"
          "os.kill(os.getpid(), signal.SIGKILL)\n")
GIVING_UP = "import sys\nprint('FAIL  the broken thing')\nsys.exit('gave up on the rest')\n"
LONG_ERROR = "raise ValueError('what went wrong\\nand a long story\\nabout it')\n"
BARE = "print('pass  first thing')\nprint('pass ')\nprint('ok ')\nraise KeyError('boom')\n"
CHILD = ("import subprocess, sys\nsubprocess.run([sys.executable, '-c', 'raise OSError(1)'])\n"
         "sys.exit('own reason')\n")
GROUP = "raise ExceptionGroup('both broke', [ValueError(1)])\n"
MANY = "".join(f"print('FAIL  case {number}')\n" for number in range(20)) + "raise SystemExit(1)\n"


def body(work: Path) -> None:
    code, lines = run_all(work, "check", test_a=FAILING, test_b=PASSING)
    check("a failing check is named, with its file, in the last line",
          code == 1 and lines[-1] == "FAIL  test_a.py: the broken thing", (code, lines[-5:]))

    code, lines = run_all(work, "crash", test_a=CRASHING, test_b=PASSING)
    tail = lines[-3:]
    check("a crash ends the output with the last passed check, the line it stopped at and its error",
          code == 1 and all(line.startswith("FAIL  test_a.py: ") for line in tail)
          and "first thing" in tail[0] and "test_a.py\", line 2" in tail[1] and "KeyError: 'boom'" in tail[2],
          (code, lines[-5:]))

    code, lines = run_all(work, "hang", test_a=HANGING, test_b=PASSING)
    check("a file stopped at the time limit ends the output saying so",
          code == 1 and lines[-1] == "FAIL  test_a.py: run_all: test_a.py timed out after 5 s", (code, lines[-5:]))

    many = "".join(f"print('FAIL  case {number}')\n" for number in range(40)) + "raise ValueError('late')\n"
    code, lines = run_all(work, "two", test_a=FAILING, test_b=PASSING, test_c=many)
    ours = [line for line in lines if line.startswith("FAIL  test_c.py: ")]
    check("two failed files are each in the closing summary",
          code == 1 and "FAIL  test_a.py: the broken thing" in lines[-16:], (code, lines[-20:]))
    detail = ours[:-1]  # the last is the file's own line after the details of all files
    check("a file with many failed checks and a crash gets 15 lines, counting the rest and naming the error",
          len(detail) == 15 and lines[-17:-2] == detail and detail[0].endswith("case 0")
          and any("more failed checks" in line for line in detail) and detail[-1].endswith("ValueError: late")
          and lines[-1] == ours[-1] == "FAIL  test_c.py: case 0", ours)

    code, lines = run_all(work, "killed", test_a=KILLED)
    check("a file killed after a failed check says which signal killed it",
          code == 1 and "FAIL  test_a.py: the broken thing" in lines
          and lines[-1] == "FAIL  test_a.py: killed by signal 9", (code, lines))

    code, lines = run_all(work, "gave-up", test_a=GIVING_UP)
    check("a file that leaves with a message after a failed check shows it",
          code == 1 and lines[-2:] == ["FAIL  test_a.py: the broken thing", "FAIL  test_a.py: gave up on the rest"],
          (code, lines))

    code, lines = run_all(work, "long-error", test_a=LONG_ERROR)
    check("a message of several lines is named by the exception, not by its last line",
          code == 1 and lines[-1] == "FAIL  test_a.py: ValueError: what went wrong", (code, lines[-8:]))

    code, lines = run_all(work, "child", test_a=CHILD)
    check("a child's traceback is not taken for the file's own reason",
          code == 1 and lines[-1] == "FAIL  test_a.py: own reason", (code, lines[-8:]))

    code, lines = run_all(work, "group", test_a=GROUP)
    check("an ExceptionGroup is named, not shown as a line of its frame",
          code == 1 and lines[-1] == "FAIL  test_a.py: ExceptionGroup: both broke (1 sub-exception)", (code, lines[-8:]))

    code, lines = run_all(work, "bare", test_a=BARE)
    check("a bare pass or ok line does not lose the summary",
          code == 1 and "FAIL  test_a.py: last passed check: first thing" in lines
          and lines[-1] == "FAIL  test_a.py: KeyError: 'boom'", (code, lines[-8:]))

    code, lines = run_all(work, "excerpt", test_a=MANY, test_b=MANY, test_c=CRASHING, test_d=MANY)
    tail = lines[-12:]
    check("each of several failed files is named with its first failure within the last 12 lines",
          code == 1 and all(line in tail for line in
                            ("FAIL  test_a.py: case 0", "FAIL  test_b.py: case 0", "FAIL  test_d.py: case 0",
                             "FAIL  test_c.py: KeyError: 'boom'")), (code, tail))

    code, lines = run_all(work, "silent", test_a="import sys\nsys.exit(3)\n")
    check("a file that fails without a word says it had no output",
          code == 1 and lines[-1] == "FAIL  test_a.py: no output", (code, lines))

    code, lines = run_all(work, "fine", test_a=PASSING)
    check("when every file passes there is no summary",
          code == 0 and lines[-1] == "pass  test_a.py" and not any(line.startswith("FAIL") for line in lines),
          (code, lines[-3:]))


def totals() -> tuple[int, int]:
    return passed, failed


sys.exit(run("run-all-", body, totals))
