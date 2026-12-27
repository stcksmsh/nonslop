"""Decides, path by path, what an undo puts back and what it leaves alone.

The state before the chosen step is the starting point; then every change made since by a person (or by another
session) is played again on top of it. So the agent's changes drop out and the person's stay. Where both touched the
same lines the person's version stays in place and the older one is saved as a copy.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field

import undo_git
from undo_store import Change, Entry, Store
from undo_tree import Tree

FLAWS = {
    "big": "it is larger than the size limit",
    "unreadable": "it could not be read",
    "waiting": "it had not been copied yet when it changed",
    "copying": "it was still being copied when it changed",
    "limit": "the store was full",
    "locked": "an application held the database locked",
}
MERGE_LIMIT = 4 << 20
LOOSE = re.compile(r"/([0-9a-f]{2})/([0-9a-f]{38}|[0-9a-f]{62})$")
PACK = re.compile(r"/pack/pack-([0-9a-f]{40}|[0-9a-f]{64})\.")
UNITS = "qpm"  # databases: one unit, never merged


@dataclass
class Action:
    path: str
    now: Entry | None
    then: Entry | None
    merged: bool = False


@dataclass
class Copy:
    """A version that will not be in place afterwards and is written to the folder of saved copies."""
    path: str
    entry: Entry
    label: str


@dataclass
class Plan:
    point: int
    actions: list[Action] = field(default_factory=list)
    kept: list[tuple[str, str]] = field(default_factory=list)      # path, why it stays as it is
    copies: list[Copy] = field(default_factory=list)
    trouble: list[tuple[str, str]] = field(default_factory=list)   # path, why it cannot be put back


Role = Callable[[Change], str]


class Planner:
    def __init__(self, store: Store, tree: Tree, point: int, role: Role, everything: bool = False) -> None:
        self.store, self.tree, self.role, self.everything = store, tree, role, everything
        self.plan = Plan(point)
        self.rows: dict[str, list[Change]] = {}
        for change in store.changes_after(point):
            self.rows.setdefault(change.path, []).append(change)
        self.finals: dict[str, Entry | None] = {}
        self.index_seen: dict[int, bytes] = {}
        self.touched: dict[str, bool] = {}
        self.lost: dict[str, dict[str, Entry]] = {}     # object folder -> what is gone from it

    def make(self, only: list[str]) -> Plan:
        for path, rows in self.rows.items():
            if only and not any(path == top or path.startswith(top + os.sep) for top in only):
                continue
            self.decide(path, rows)
        self.keep_refs()
        for folder, gone in self.lost.items():
            self.finals.update(self.needed(folder, gone))
        self.settle_shapes()
        for path, final in self.finals.items():
            self.act(path, final)
        self.plan.actions.sort(key=lambda action: action.path)
        self.plan.kept.sort()
        self.plan.trouble.sort()
        return self.plan

    # one path

    def then(self, path: str) -> Entry | None:
        """What the path was at the chosen point."""
        rows = self.rows.get(path)
        return self.store.entry(rows[0].old) if rows else self.tree.current(path)

    def decide(self, path: str, rows: list[Change]) -> None:
        roles = [self.role(change) for change in rows]
        now, then = self.tree.current(path), self.store.entry(rows[0].old)
        if not any(role in ("ours", "unsure") for role in roles):
            if "background" in roles and now is None and then is not None:
                self.back(path, then, now)  # what a background command may have deleted: this loses nothing
            elif self.everything:
                self.back(path, then, now)
            elif "background" in roles and now is not None and not now.same(then) and undo_git.split(path) is None:
                self.plan.kept.append((path, "changed while the step ran, perhaps not by it; it stays"))
            return
        if self.everything:
            self.back(path, then, now)
            return
        unit = (then or now or self.store.entry(rows[-1].old) or self.store.entry(rows[-1].new))
        outside = [change for change, role in zip(rows, roles, strict=True) if role in ("outside", "other", "background")]
        outside = [change for change in outside if self.differs(path, change)]
        if unit is not None and unit.kind in UNITS:
            self.decide_unit(path, then, now, outside, "unsure" in roles)
            return
        git = undo_git.split(path)
        if git is not None:
            self.decide_git(path, git[1], then, now, outside)
            return
        if not outside:
            if "unsure" in roles and now is not None and now.kind in "fl" and not now.same(then):
                self.copy(path, now, "now")
            self.finals[path] = then
            return
        self.finals[path] = self.replay(path, then, now, outside)

    def differs(self, path: str, change: Change) -> bool:
        old, new = self.store.entry(change.old), self.store.entry(change.new)
        if old is None or new is None:
            return old is not new
        if old.same(new):
            return False
        if undo_git.is_index(path) and old.kind == new.kind == "f" and not old.flaw and not new.flaw:
            return self.index_content(old) != self.index_content(new)  # `git status` rewrites it without a change
        return True

    def back(self, path: str, then: Entry | None, now: Entry | None) -> None:
        git = undo_git.split(path)
        if git is not None and undo_git.is_object(git[1]):
            self.decide_git(path, git[1], then, now, [])
            return
        if now is not None and now.kind != "d" and not now.same(then):
            self.copy(path, now, "now")
        self.finals[path] = then

    def copy(self, path: str, entry: Entry, label: str) -> None:
        if not entry.flaw and undo_git.split(path) is None:
            self.plan.copies.append(Copy(path, entry, label))

    def replay(self, path: str, then: Entry | None, now: Entry | None, outside: list[Change]) -> Entry | None:
        state = then
        for change in outside:
            old, new = self.store.entry(change.old), self.store.entry(change.new)
            if new is None:
                state = None if state is None or state.same(old) else state
            elif state is None and old is None or state is not None and state.same(old):
                state = new
            elif new.kind == "d":
                state = new
            else:
                merged = self.merge(state, old, new)
                if merged is None:
                    if state is not None and not state.flaw and state.kind != "d":
                        self.copy(path, state, "before")
                        self.plan.kept.append((path, "changed since on the same lines; your version stays"))
                    else:
                        self.plan.kept.append((path, "created or changed since; it stays"))
                    state = new
                else:
                    self.copy(path, now or new, "now")
                    self.plan.kept.append((path, "your changes since the step stay in it; only the agent's go"))
                    state = merged
        if state is not None and now is not None and state.same(now) and not any(p == path for p, _ in self.plan.kept):
            self.plan.kept.append((path, "changed since; it stays"))
        return state

    def merge(self, mine: Entry | None, base: Entry | None, theirs: Entry) -> Entry | None:
        """`theirs` with the difference between `base` and `mine` applied, None when that is not clean."""
        parts = (mine, base, theirs)
        if any(e is None or e.kind != "f" or e.flaw or e.size > MERGE_LIMIT for e in parts):
            return None
        texts = [self.store.read(entry) for entry in parts]
        if any(b"\0" in text for text in texts):
            return None
        with tempfile.TemporaryDirectory(dir=self.store.directory, prefix="merge-") as folder:
            names = []
            for name, text in zip(("mine", "base", "theirs"), texts, strict=True):
                names.append(os.path.join(folder, name))
                with open(names[-1], "wb") as handle:
                    handle.write(text)
            try:
                result = subprocess.run(["git", "merge-file", "-p", *names], cwd=folder, capture_output=True, timeout=20,
                                        check=False)
            except (OSError, subprocess.TimeoutExpired):
                return None
        if result.returncode != 0:
            return None
        return self.store.add_entry("f", theirs.mode, theirs.uid, theirs.gid, len(result.stdout), theirs.mtime,
                                    xattr=theirs.xattr, content=self.store.put(result.stdout))

    # databases

    def decide_unit(self, path: str, then: Entry | None, now: Entry | None, outside: list[Change], unsure: bool) -> None:
        if now is not None and not now.same(then) and (outside or unsure):
            self.copy(path, now, "now")
            self.plan.kept.append((path, "goes back as a whole; what was written to it since is in a copy"))
        self.finals[path] = then

    # git's own files

    def decide_git(self, path: str, rel: str, then: Entry | None, now: Entry | None, outside: list[Change]) -> None:
        if undo_git.is_object(rel):
            # Objects are only put back, never deleted: a later commit of a person may need one, and one that nothing
            # leads to is harmless.
            if then is not None and now is None:
                at = rel.index("objects")
                self.lost.setdefault(path[:len(path) - len(rel) + at] + "objects", {})[path] = then
            return
        if not outside:
            self.finals[path] = then
            return
        last = self.store.entry(outside[-1].new)
        self.finals[path] = last if last is None or not last.same(now) else now
        if rel.startswith(("refs/heads/", "refs/tags/")) or rel in ("HEAD", "index", "refs/stash"):
            what = rel.removeprefix("refs/heads/").removeprefix("refs/tags/")
            self.plan.kept.append((path, f"git: `{what}` was changed since by you; it stays where it is"))

    def needed(self, folder: str, gone: dict[str, Entry]) -> dict[str, Entry]:
        """What of the lost files of an object folder must come back. Git packs its objects now and then by itself, in
        the background; then thousands of files are gone and nothing is lost."""
        holds: dict[str, list[str]] = {}
        for path, entry in gone.items():
            if found := LOOSE.search(path):
                holds[path] = [found[1] + found[2]]
            elif (found := PACK.search(path)) and path.endswith(".idx") and entry.kind == "f" and not entry.flaw:
                holds[path] = undo_git.ids_in_pack(self.store.read(entry), len(found[1]) // 2)
        missing = undo_git.missing(os.path.dirname(folder), [name for names in holds.values() for name in names])
        if missing is None:
            return gone
        back = {}
        for path, entry in gone.items():
            pack = PACK.search(path)
            names = holds.get(path[:pack.end()] + "idx" if pack else path)
            derived = "/info/commit-graph" in path or path.endswith("/info/packs") or "/multi-pack-index" in path
            if entry.kind != "d" and not derived and (not names or not missing.isdisjoint(names)):
                back[path] = entry
        for path in list(back):
            while (path := os.path.dirname(path)) in gone:
                back[path] = gone[path]
        return back

    def git_touched(self, git_dir: str) -> bool:
        """Whether somebody else used this repository since the chosen point."""
        if git_dir not in self.touched:
            self.touched[git_dir] = any(
                self.role(change) in ("outside", "other", "background") and self.differs(path, change)
                for path, rows in self.rows.items() if path.startswith(git_dir + os.sep) for change in rows)
        return self.touched[git_dir]

    def index_content(self, entry: Entry) -> bytes:
        if entry.id not in self.index_seen:
            self.index_seen[entry.id] = undo_git.index_listing(self.store.read(entry))
        return self.index_seen[entry.id]

    def keep_refs(self) -> None:
        """Where a person packed or changed refs since, a branch the agent deleted can be missing from the files that
        stay. It is written as a file of its own."""
        changed = {git[0] for path in self.rows if (git := undo_git.split(path)) and self.git_touched(git[0])
                   and git[1] == "packed-refs"}
        for git_dir in changed:
            before = self.refs(git_dir, self.then)
            after = self.refs(git_dir, lambda path: self.finals.get(path, self.tree.current(path)))
            for name in sorted(before.keys() - after.keys()):
                path = os.path.join(git_dir, *name.split("/"))
                data = before[name] + b"\n"
                self.finals[path] = self.store.add_entry("f", 0o644, self.own("getuid"), self.own("getgid"), len(data),
                                                         0, content=self.store.put(data))

    @staticmethod
    def own(name: str) -> int:
        return getattr(os, name)() if hasattr(os, name) else 0

    def refs(self, git_dir: str, state: Callable[[str], Entry | None]) -> dict[str, bytes]:
        found: dict[str, bytes] = {}
        packed = state(os.path.join(git_dir, "packed-refs"))
        if packed is not None and not packed.flaw:
            for line in self.store.read(packed).splitlines():
                if line[:1] not in (b"#", b"^") and b" " in line:
                    sha, name = line.split(b" ", 1)
                    found[os.fsdecode(name)] = sha
        top = os.path.join(git_dir, "refs") + os.sep
        for path in {*self.tree.files, *self.rows, *self.finals}:
            if path.startswith(top):
                entry = state(path)
                if entry is not None and entry.kind == "f" and not entry.flaw:
                    found["refs/" + path[len(top):].replace(os.sep, "/")] = self.store.read(entry).strip()
        return found

    # files where folders are, and the other way round

    def final(self, path: str) -> Entry | None:
        return self.finals[path] if path in self.finals else self.tree.current(path)

    def settle_shapes(self) -> None:
        settled: set[str] = set()       # folders with only folders above them
        for path, then in list(self.finals.items()):
            now = self.tree.current(path)
            if then is None or then.kind in "pm":
                continue
            if now is not None and now.kind == "d" and then.kind != "d" and self.has_stayers(path):
                self.copy(path, then, "before")
                self.plan.kept.append((path, "is a folder now with files of yours in it; it stays"))
                self.finals[path] = now
                settled.clear()
                continue
            parent = os.path.dirname(path)
            above_it = []
            while parent not in settled and parent not in self.tree.roots and os.path.dirname(parent) != parent:
                above_it.append(parent)
                above = self.final(parent)
                if above is not None and above.kind != "d":
                    if then.kind != "d":
                        self.copy(path, then, "before")
                    self.plan.kept.append((parent, "is a file of yours now where a folder was; it stays"))
                    self.finals[path] = now
                    settled.clear()
                    break
                parent = os.path.dirname(parent)
            else:
                settled.update(above_it)

    def has_stayers(self, directory: str) -> bool:
        stack = [directory]
        while stack:
            top = stack.pop()
            for name in self.tree.names.get(top, ()):
                path = os.path.join(top, name)
                final = self.final(path)
                if final is not None and final.kind != "d":
                    return True
                stack.append(path)
        return False

    def act(self, path: str, final: Entry | None) -> None:
        now = self.tree.current(path)
        if final is None and now is None:
            return
        if final is not None and final.flaw and not final.same(now):
            self.plan.trouble.append((path, FLAWS.get(final.flaw, final.flaw)))
            return
        if final is not None and final.same(now) and (final.mtime == now.mtime or final.kind in "dlqpm"):
            return
        self.plan.actions.append(Action(path, now, final))
