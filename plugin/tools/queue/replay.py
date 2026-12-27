"""What test choice would have done to changes that are merged already.

look() counts, without running anything, how many tests each past change could have left out. It goes by what each
test uses today, which is not always what it used then. sample() is the check on that: for a few changes it records
the tests just before the change, runs every test just after it, and compares each result with what was predicted.
"""

from __future__ import annotations

import copy
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

import passes
import testpick
from nonslop_config import git_out


class ReplayError(Exception):
    pass


@dataclass
class Past:
    """One merged change."""
    sha: str
    parent: str
    title: str
    tests: int = 0
    skipped: list[str] = field(default_factory=list)
    why: dict[str, str] = field(default_factory=dict)  # test that runs -> the reason


@dataclass
class Checked:
    """One merged change whose tests were really run."""
    sha: str
    title: str
    tests: int
    predicted: int                                    # how many would have been left out
    wrong: list[str] = field(default_factory=list)    # of those, the ones that failed
    failed: list[str] = field(default_factory=list)   # the ones that failed and would have run
    seconds: float = 0
    saved: float = 0                                  # the time of the ones left out


def matcher(pattern: str) -> re.Pattern:
    parts = re.split(r"(\*\*/|\*\*|\*|\?)", pattern)
    marks = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    return re.compile("".join(marks.get(part) or re.escape(part) for part in parts))


def files_at(root: Path, sha: str) -> dict[str, str]:
    """Every file and folder of a commit, with its mode and content id; for a folder only that it is there."""
    out = passes.git(["ls-tree", "-r", "-t", "-z", sha], root)[1]
    found = {}
    for entry in out.decode(errors="surrogateescape").split("\0"):
        if entry:
            what, name = entry.split("\t", 1)
            found[name] = "folder" if " tree " in what else what
    return found


def history(root: Path, last: int) -> list[Past]:
    """The newest `last` commits of the current branch that have their parent in this clone, newest first. A merged
    pull request is one such commit, squashed or not."""
    code, out = git_out(["log", "--first-parent", f"-{last}", "--format=%H %P%x09%s"], root)
    if code != 0:
        raise ReplayError("there is no history to go over")
    found = []
    for line in out.splitlines():
        shas, title = line.split("\t", 1)
        sha, *parents = shas.split()  # git shows a commit at the edge of a shallow clone without its parents
        if parents:
            found.append(Past(sha, parents[0], title))
    return found


def reason(record: dict, before: dict[str, str], after: dict[str, str]) -> str:
    """Why a test with this record would run after the change between two commits, or ""."""
    if record["doubts"]:
        return next(iter(record["doubts"].values()))
    if record["git"]:
        return "it reads the repository's git state"
    changed = {name for name in {*before, *after} if before.get(name) != after.get(name)}
    renamed = {name for name in changed if (name in before) != (name in after)}
    for fact in record["facts"]:
        kind, name = fact[0], fact[2:]
        if kind == "f" and name in changed:
            return name
        if kind == "g" and any(matcher(name).fullmatch(path) for path in changed):
            return f"files matching {name}"
        if kind in "ld" and any((path.rpartition("/")[0] or ".") == name for path in (renamed if kind == "l" else changed)):
            return f"the list of files in {name}/"
    return ""


def look(root: Path, settings: testpick.Settings, store: passes.Store, last: int) -> list[Past]:
    records: dict[str, dict] = {}
    for record in store.all():
        if record["unit"] not in records or record["when"] > records[record["unit"]]["when"]:
            records[record["unit"]] = record
    if not records:
        raise ReplayError("no test has a recorded pass yet: run every test once with `nonslop queue test`, then replay")
    patterns = [matcher(pattern) for pattern in settings.tests]
    changes = history(root, last)
    for change in changes:
        before, after = files_at(root, change.parent), files_at(root, change.sha)
        for unit in sorted(name for name, what in after.items() if what != "folder"
                           and any(pattern.fullmatch(name) for pattern in patterns)):
            change.tests += 1
            why = reason(records[unit], before, after) if unit in records else "it has no recorded pass"
            if why:
                change.why[unit] = why
            else:
                change.skipped.append(unit)
    return changes


def reasons(changes: list[Past]) -> list[tuple[str, int]]:
    return Counter(why for change in changes for why in change.why.values()).most_common()


def sample(root: Path, settings: testpick.Settings, store: passes.Store, folder: Path, trees: Path, scratch: str,
           count: int, minutes: float, say: Callable[[str], None]) -> list[Checked]:
    """Goes over the newest `count` changes, oldest of them first, and starts none after `minutes`."""
    settings, started = replace(settings, select="only", reuse=True), time.monotonic()
    mine = copy.copy(store)  # the same key; runs of old code must not count as this checkout's scheduled full run
    mine.folder = folder / "replay-passes"
    tree = trees / f"replay-{time.time_ns()}"
    out: list[Checked] = []
    at = ""
    try:
        for change in reversed(history(root, count)):
            if time.monotonic() - started > minutes * 60:
                say(f"stopped after {minutes:g} minutes: {len(out)} of {count} changes were run")
                break
            if at != change.parent:
                move(root, tree, change.parent, bool(at))
                say(f"{change.parent[:9]}: recording the tests before the first change")
                testpick.Runner(tree, settings, mine, scratch).run(full=True)
            move(root, tree, change.sha, True)
            at = change.sha
            say(f"{change.sha[:9]}: running every test after `{change.title}`")
            report = testpick.Runner(tree, settings, mine, scratch).run(full=True)
            left = [one for one in report.results if one.predicted]
            out.append(Checked(change.sha, change.title, len(report.results), len(left),
                               [one.unit for one in left if one.result == "fail"],
                               [one.unit for one in report.results if one.result == "fail" and not one.predicted],
                               sum(one.seconds for one in report.results), sum(one.seconds for one in left)))
    finally:
        git_out(["worktree", "remove", "--force", str(tree)], root, 120)
    return out


def move(root: Path, tree: Path, sha: str, there: bool) -> None:
    tree.parent.mkdir(parents=True, exist_ok=True)
    args, cwd = (["checkout", "-q", "--detach", sha], tree) if there else \
        (["worktree", "add", "-q", "--detach", str(tree), sha], root)
    if git_out(args, cwd, 600)[0] != 0:
        raise ReplayError(f"cannot check out {sha[:9]} in a worktree of its own")
