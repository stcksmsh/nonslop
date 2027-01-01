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
    check("a file with many failed checks and a crash gets 15 lines, counting the rest and naming the error",
          len(ours) == 15 and lines[-len(ours):] == ours and ours[0].endswith("case 0")
          and any("more failed checks" in line for line in ours) and ours[-1].endswith("ValueError: late"), ours)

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
