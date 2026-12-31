"""Changing which advice the slop checks show changes no blocking finding, and a long file costs linear time."""
import importlib
import io
import json
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from harness import PLUGIN, ROOT, run

KIT = PLUGIN / "tools" / "slopstop"
sys.path.insert(0, str(KIT))
advice = importlib.import_module("advice")
selftest = importlib.import_module("selftest")
semantic = importlib.import_module("semantic")
slop = importlib.import_module("slop")

# The release whose blocking findings 0.2.125 has to repeat. Later releases may change a blocking rule.
BEFORE = "0.2.124"

passed = failed = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name}\n     {detail}")


def repository(root: Path, committed: dict[str, str | None], edited: dict[str, str | None]) -> Path:
    """A repository that committed `committed` and holds `edited`; None means the file is not there."""
    root.mkdir()
    selftest.git(root, "init", "-q", "-b", "main")
    for files in (committed, edited):
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if text is not None:
                path.write_text(text)
            elif path.exists():
                path.unlink()
        if files is committed:
            selftest.git(root, "add", ".")
            selftest.git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
    return root


def seeded(work: Path) -> Path:
    """Every case of the selftest, and what its case table leaves out: a copied function and a deleted test."""
    copied = selftest.DUP_BASE
    before = {c["path"]: c["base"] for c in selftest.CASES}
    after = {c["path"]: c["new"] for c in selftest.CASES}
    test = "def test_add():\n    assert add(1, 2) == 3\n"
    return repository(work / "seeded", {**before, "lib/stats.py": copied, "tests/test_gone.py": test},
                      {**after, "lib/stats2.py": copied, "lib/stats3.py": copied.replace("compute_stats", "stats_v2"),
                       "tests/test_gone.py": None})


def findings(kit: Path, root: Path) -> list[dict]:
    r = subprocess.run([sys.executable, str(kit / "slop.py"), "check", "--json", "--base", "HEAD"], cwd=root,
                       capture_output=True, text=True, check=False)  # exit code 1 means it found something
    return json.loads(r.stdout)


def blocking(found: list[dict]) -> list[tuple]:
    return sorted((f["rule"], f["file"], f["line"], f["msg"]) for f in found if f["sev"] == "block")


def kit_before(work: Path) -> Path | None:
    """The checks of `BEFORE`, or None where origin/main is not that release (or a shallow clone does not have it)."""
    shown = subprocess.run(["git", "show", "origin/main:plugin/.claude-plugin/plugin.json"], cwd=ROOT, capture_output=True,
                           check=False)
    if shown.returncode or json.loads(shown.stdout)["version"] != BEFORE:
        return None
    tar = subprocess.run(["git", "archive", "origin/main", "plugin/tools/slopstop"], cwd=ROOT, check=True, capture_output=True)
    with tarfile.open(fileobj=io.BytesIO(tar.stdout)) as kit:
        kit.extractall(work / "before", filter="data")
    return work / "before" / "plugin" / "tools" / "slopstop"


def same_blocking(work: Path) -> None:
    root = seeded(work)
    new = findings(KIT, root)
    check("a finding in --json has the fields it had",
          {tuple(f) for f in new} == {("rule", "file", "line", "msg", "sev", "tool", "hint")}, new[0])
    check("the same change gives the same findings in the same order", findings(KIT, root) == new)

    given = []
    sort = advice.sorted_out

    def spy(found: list, *rest) -> list:
        given.extend(f for f in found if f.sev == "block")
        return sort(found, *rest)
    with mock.patch.object(advice, "sorted_out", spy):
        out = slop.run_checks(root, slop.collect_diff(root, "base", "HEAD"), slop.load_config(root), fast=False)
    check("sorting the advice passes each blocking finding on as it was",
          len(given) > 50 and [f for f in out if f.sev == "block"] == given, len(given))

    old_kit = kit_before(work)
    if not old_kit:
        print(f"SKIP comparing with {BEFORE}: origin/main is not that release here")
        return
    old = findings(old_kit, root)
    check(f"every blocking finding of {BEFORE} is there, and no other", blocking(old) == blocking(new),
          set(blocking(old)) ^ set(blocking(new)))
    wanted = set().union(*(c["want"] for c in selftest.CASES)) - {f["rule"] for f in old if f["sev"] == "warn"}
    got = {f["rule"] for f in new if f["sev"] == "block"}
    unseen = {r for r in wanted - got if ":" not in r}
    check("the comparison covers each blocking rule the selftest seeds", not unseen - tool_rules() and "test-deleted" in got,
          unseen)


def tool_rules() -> set[str]:
    """What only a missing tool reports."""
    return set().union(*(c["want"] for c in selftest.CASES
                         if any(not any(map(slop.have, t.split("|"))) for t in c["tools"])))


def lines_run(call: Callable[[], object]) -> int:
    """How many lines of the checks `call` runs."""
    n = 0

    def on(frame, event: str, _arg):
        nonlocal n
        if not frame.f_code.co_filename.startswith(str(KIT)):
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


def functions(n: int, code: str) -> str:
    return "".join(f'def part{i}(rows):\n    """Sort rows by weight {i}."""\n{code}\n\n' for i in range(n))


def linear(work: Path) -> None:
    """Twice the input may take about twice the work. Where the work is in Python it is counted, not timed."""
    def documented(n: int) -> int:
        lines = functions(n, "    return rows").splitlines()
        return lines_run(lambda: semantic.semantic_checks("a.py", "python", dict(enumerate(lines, 1)), lines,
                                                          lambda *_: 0, lambda *_: [], {}))

    def alike(n: int) -> int:
        root = work / f"alike{n}"
        root.mkdir()
        text = functions(n, "    for r in rows:\n        if r.ok:\n            total = r.a + r.b\n        else:\n"
                            "            total = r.c\n        send(total, r)\n    return total")
        (root / "a.py").write_text(text)
        added = {"a.py": set(range(1, text.count("\n") + 1))}
        return lines_run(lambda: semantic.clone_checks(root, added, ["a.py"], {}, root / "cache"))

    def one_line_added(n: int) -> float:
        """Processor time, which other programs change little, of the full check of a JavaScript file."""
        text = "".join(f"function part{i}(rows) {{\n  const kept{i} = rows.filter((r) => r.age < {i} && r.name !== 'x{i}');\n"
                       f"  return kept{i}.map((r) => r.id + {i});\n}}\n" for i in range(n // 4))
        root = repository(work / f"js{n}", {"big.js": text},
                          {"big.js": text.replace("  return kept7.", "  rows.sort();\n  return kept7.", 1)})
        times = []
        for _ in range(3):
            start = time.process_time()
            slop.run_checks(root, slop.collect_diff(root, "base", "HEAD"), slop.load_config(root), fast=False)
            times.append(time.process_time() - start)
        return min(times)

    for name, cost, n in (("functions with a docstring", documented, 200), ("functions that are alike", alike, 60),
                          ("lines of JavaScript around one added line", one_line_added, 12000)):
        one, two = cost(n), cost(2 * n)
        check(f"twice the {name} take about twice the work", 0 < two < 2.8 * one, f"{one}, then {two}")


def body(work: Path) -> None:
    same_blocking(work)
    linear(work)


if __name__ == "__main__":
    sys.exit(run("checks-rules-", body, lambda: (passed, failed)))
