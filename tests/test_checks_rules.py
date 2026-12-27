"""Which ruff codes the slop checks report under a project's own ruff settings, and how often."""
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "tools" / "slopstop"))
import advice
import semantic
import slop

passed = failed = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name}\n     {detail}")


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).write_text(text)


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=root, check=True, capture_output=True)


def found(root: Path, committed: dict[str, str], edited: dict[str, str]) -> list:
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    write(root, committed)
    git(root, "add", ".")
    git(root, "commit", "-qm", "base")
    write(root, edited)
    return slop.run_checks(root, slop.collect_diff(root, "base", "HEAD"), slop.load_config(root), fast=True)


def lines_run(call: Callable[[], object]) -> int:
    """How many lines of the checks `call` runs."""
    n = 0

    def on(frame, event: str, _arg):
        nonlocal n
        if not frame.f_code.co_filename.startswith(str(slop.KIT)):
            return None
        n += event == "line"
        return on
    before = sys.gettrace()
    sys.settrace(on)
    try:
        call()
    finally:
        sys.settrace(before)
    return n


def chars_searched(call: Callable[[], object]) -> int:
    """How many characters `call` gives to `re.search`."""
    n, search = 0, re.search

    def counting(pattern, text, *flags):
        nonlocal n
        n += len(text)
        return search(pattern, text, *flags)
    re.search = counting
    try:
        call()
    finally:
        re.search = search
    return n


def functions(n: int, code: str) -> str:
    return "".join(f'def part{i}(rows):\n    """Sort rows by weight {i}."""\n{code}\n\n' for i in range(n))


def growth(work: Path) -> None:
    """Twice the input may take about twice the work, counted and not timed."""
    def documented(n: int):
        lines = functions(n, "    return rows").splitlines()
        return lambda: semantic.semantic_checks("a.py", "python", dict(enumerate(lines, 1)), lines,
                                                lambda *_: 0, lambda *_: [], {})

    def alike(n: int):
        root = work / f"alike{n}"
        root.mkdir()
        text = functions(n, "    for r in rows:\n        if r.ok:\n            total = r.a + r.b\n        else:\n"
                            "            total = r.c\n        send(total, r)\n    return total")
        write(root, {"a.py": text})
        added = {"a.py": set(range(1, text.count("\n") + 1))}
        return lambda: semantic.clone_checks(root, added, ["a.py"], {}, root / "cache")

    def swallowing(n: int):
        lines = functions(n, "    try:\n        rows.close()\n    except OSError:\n        pass").splitlines()
        place = advice.Place("a.py", "python", lines, {}, 0, True, 0)
        return lambda: [advice.swallow_is_cleanup(place, i) for i, line in enumerate(lines, 1) if "except" in line]

    for name, count, case, n in (
            ("functions with a docstring", lines_run, documented, 200),
            ("functions that are alike", lines_run, alike, 60),
            ("handlers that swallow an error", lines_run, swallowing, 100),
            ("quotes in one Rust line", chars_searched, lambda n: lambda: slop.split_line("'\"" * n, "rust"), 2000)):
        one, two = count(case(n)), count(case(2 * n))
        check(f"twice the {name} take about twice the work", 0 < two < 2.5 * one, f"{one}, then {two}")


def body(work: Path) -> None:
    growth(work)
    if not shutil.which("ruff"):
        print("SKIP ruff is not installed")
        return
    old = 'from typing import List\n\n\ndef first(rows: List[int]):\n    """Give the first."""\n    return rows[0]\n'
    new = old + "\n\ndef last(rows: List[int]):\n    return rows[-1]\n"
    own = {"ruff.toml": '[lint]\nselect = ["D103", "UP006"]\n'}
    rules = {f.rule for f in found(work / "loose", {**own, "a.py": old}, {"a.py": new})}
    check("a code its files already break is reported when ruff can fix it", "ruff:UP006" in rules, rules)
    check("a code the project selects and keeps to is reported", "ruff:D103" in rules, rules)
    old = "def show(rows):\n    print(rows)\n"
    rules = {f.rule for f in found(work / "by_hand", {"ruff.toml": '[lint]\nselect = ["T201"]\n', "a.py": old},
                                   {"a.py": old + "\n\n" + old.replace("show", "tell")})}
    check("a code its files already break is not reported when people must fix it", "ruff:T201" not in rules, rules)

    side = "<<<<<<< HEAD\nx = 1\n=======\nx = 2\n>>>>>>> theirs\n"
    rules = {f.rule for f in found(work / "conflict", {"a.py": "y = 0\n" + side}, {"a.py": "y = 0\n" + side + side})}
    check("a merge conflict left in is reported, also where the file had one", "ruff:invalid-syntax" in rules, rules)

    many = "import os\n\n" + "".join(f"P{i} = os.path.join('a', 'b{i}')\n" for i in range(4))
    joins = [f for f in found(work / "many", {"ruff.toml": '[lint]\nselect = ["PTH118"]\n'}, {"b.py": many})
             if f.rule == "ruff:PTH118"]
    check("one advisory for a code repeated in a file", len(joins) == 1 and len(joins[0].also) == 3, joins)
    check("it says how many there are", bool(joins) and "3 more in this file" in joins[0].msg, joins)

    fixable = "import typing\n\n" + "".join(f"A{i}: typing.List[int] = []\n" for i in range(4))
    lists = [f for f in found(work / "fixable", {"ruff.toml": '[lint]\nselect = ["UP006"]\n'}, {"c.py": fixable})
             if f.rule == "ruff:UP006"]
    check("it gives the command that fixes them all",
          len(lists) == 1 and "ruff check --select UP006 --fix c.py" in lists[0].hint, lists)

    mixed = "import typing\nimport os\n\nA: typing.List[str] = [os.sep]\nB: typing.Dict[str, str] = {}\n"
    both = [f for f in found(work / "mixed", {"ruff.toml": '[lint]\nselect = ["UP006", "I001"]\n'}, {"c.py": mixed})
            if f.tool == "ruff"]
    check("style codes that ruff can fix are one advisory for a file",
          len(both) == 1 and "--fix c.py" in both[0].hint and "I001" in both[0].hint and "UP006" in both[0].hint, both)

    taste = "from typing import List\n\n\ndef show(rows: List[int]):\n    print(rows)\n    print(rows is 'a')\n"
    rules = {f.rule for f in found(work / "taste", {"d.py": ""}, {"d.py": taste})}
    check("without ruff settings, prints and style codes are not reported, mistakes are",
          "ruff:F632" in rules and not rules & {"ruff:T201", "ruff:UP006", "ruff:UP035"}, rules)
    rules = {f.rule for f in found(work / "raised", {"d.py": "", ".slop.toml": '[slop]\nblock = ["ruff:T201"]\n'}, {"d.py": taste})}
    check("a project that blocks on a ruff code keeps every code it had", {"ruff:T201", "ruff:F632"} <= rules, rules)
    kept = {f.rule for f in found(work / "prefix", {"d.py": "", ".slop.toml": '[slop]\nblock = ["ru*"]\n'}, {"d.py": taste}) if f.sev == "block"}
    check("so does one that blocks on the start of their names", {"ruff:T201", "ruff:F632"} <= kept, kept)


if __name__ == "__main__":
    sys.exit(run("checks-rules-", body, lambda: (passed, failed)))
