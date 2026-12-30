"""Decides, path by path, what an undo puts back and what it leaves alone.

The state before the chosen step is the starting point; then every change that is not surely the agent's is played again
on top of it. So the agent's changes drop out and the person's stay. Where both touched the same lines the person's
version stays in place and the older one is saved as a copy.

Two rules hold for every path. What has no saved content is never replaced or deleted (`keep_unsaved`). And every version
that may be a person's and is not in place afterwards becomes a copy (`keep_versions`).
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
    "torn": "a program was writing to it all the time",
    "left": "not all it holds was recorded",
    "limit": "the store was full",
    "locked": "an application held the database locked",
}
MERGE_LIMIT = 4 << 20
LOOSE = re.compile(r"/([0-9a-f]{2})/([0-9a-f]{38}|[0-9a-f]{62})$")
PACK = re.compile(r"/pack/pack-([0-9a-f]{40}|[0-9a-f]{64})\.")
# What this repository knows of others. The others do not go back, so neither does this.
REMOTE = re.compile(r"(modules/.+?/|worktrees/[^/]+/)?((logs/)?refs/remotes/|FETCH_HEAD$)")
# Git's own files whose replaced version is worth a copy; the others follow from these and the objects.
GIT_TEXT = re.compile(r"(modules/.+?/)?(refs/|config|hooks/|info/|logs/refs/stash$)")
UNITS = "qpm"           # databases: one unit, never merged
AGENT = ("ours", "sure", "back")
PERHAPS = ("unsure", "background")


@dataclass
class Action:
    path: str
    now: Entry | None
    then: Entry | None


@dataclass
class Copy:
    """A version that will not be in place afterwards and is written to the folder of saved copies."""
    path: str
    entry: Entry
    label: str
    maybe: bool = False     # written while a command of the agent ran: most likely by it


@dataclass
class Plan:
    point: int
    actions: list[Action] = field(default_factory=list)
    kept: list[tuple[str, str]] = field(default_factory=list)      # path, why it stays as it is
    copies: list[Copy] = field(default_factory=list)
    trouble: list[tuple[str, str]] = field(default_factory=list)   # path, why it cannot be put back
    notes: list[str] = field(default_factory=list)


@dataclass
class Rules:
    """What the request allows, and whose a change is."""
    role: Callable[[Change], tuple[str, int]]   # sure, back, ours, unsure, background, other or outside; the step it names
    unused: Callable[[str], bool]               # a SQLite file that no program has open
    everything: bool = False
    databases: bool = False


Found = list[tuple[Change, str, int]]


class Planner:
    def __init__(self, store: Store, tree: Tree, point: int, rules: Rules) -> None:
        self.store, self.tree, self.rules = store, tree, rules
        self.plan = Plan(point)
        self.rows: dict[str, list[Change]] = {}
        for change in store.changes_after(point):
            self.rows.setdefault(change.path, []).append(change)
        self.finals: dict[str, Entry | None] = {}
        self.only: list[str] = []
        self.copied: dict[tuple[str, str, bytes], Copy] = {}
        self.index_seen: dict[int, bytes] = {}
        self.touched: dict[str, bool] = {}
        self.lost: dict[str, dict[str, Entry]] = {}     # object folder -> what is gone from it

    def make(self, only: list[str]) -> Plan:
        self.only = only
        for path, rows in self.rows.items():
            if only and not any(path == top or path.startswith(top + os.sep) for top in only):
                continue
            self.decide(path, rows)
        self.settle_refs()
        for folder, gone in self.lost.items():
            self.finals.update(self.needed(folder, gone))
        self.keep_unsaved()
        self.settle_shapes()
        for path, final in self.finals.items():
            self.act(path, final)
        self.plan.actions.sort(key=lambda action: action.path)
        self.plan.kept = sorted(dict.fromkeys(self.plan.kept))
        self.plan.trouble.sort()
        return self.plan

    # one path

    def then(self, path: str) -> Entry | None:
        """What the path was at the chosen point."""
        rows = self.rows.get(path)
        return self.store.entry(rows[0].old) if rows else self.tree.current(path)

    def decide(self, path: str, rows: list[Change]) -> None:
        now, then = self.tree.current(path), self.store.entry(rows[0].old)
        git = undo_git.split(path)
        if git is not None and undo_git.is_object(git[1]):
            # Objects are only put back, never deleted: a later commit of a person may need one, and one that nothing
            # leads to is harmless.
            if then is not None and now is None:
                at = git[1].index("objects")
                self.lost.setdefault(path[:len(path) - len(git[1]) + at] + "objects", {})[path] = then
            return
        if git is not None and REMOTE.match(git[1]):
            self.decide_remote(path, git[1], then, now)
            return
        found = [(change, *self.rules.role(change)) for change in rows]
        stay = [item for item in found if item[1] not in AGENT and self.differs(path, item[0])]
        unit = then or now or self.store.entry(rows[-1].old) or self.store.entry(rows[-1].new)
        if unit is not None and unit.kind in UNITS:
            if not self.unit_goes(path, unit.kind, then, now, stay, all(role in ("sure", "back") for _, role, _ in found)):
                return
            final = then
        elif self.rules.everything or not stay:
            final = then
        elif git is not None:
            final = self.keep_git(path, git[1], now, stay[-1])
        elif all(role not in AGENT for _, role, _ in found):
            if not (now is None and then is not None and stay[-1][1] in PERHAPS):
                if now is not None and not now.same(then) and stay[-1][1] != "outside":
                    self.keep(path, self.whose(stay[-1]) + "; it stays")
                return
            final = then    # what a command may have deleted comes back: that loses nothing
        else:
            final = self.replay(path, then, now, stay)
        self.finals[path] = final
        self.keep_versions(path, found, final)

    def keep(self, path: str, why: str) -> None:
        self.plan.kept.append((path, why))

    @staticmethod
    def whose(item: tuple[Change, str, int]) -> str:
        _, role, step = item
        return {"other": f"changed by step {step}, which this undo leaves alone",
                "background": f"changed while step {step} ran, perhaps not by it",
                "unsure": f"changed while step {step} ran, which never reported its end, so it may be yours"
                          " (--everything takes it back)"}.get(role, "changed since by you")

    def differs(self, path: str, change: Change) -> bool:
        old, new = self.store.entry(change.old), self.store.entry(change.new)
        if old is None or new is None:
            return old is not new
        if old.same(new):
            return False
        if undo_git.is_index(path) and old.kind == new.kind == "f" and not old.flaw and not new.flaw:
            return self.index_content(old) != self.index_content(new)  # `git status` rewrites it without a change
        return True

    def copy(self, path: str, entry: Entry, label: str, maybe: bool = False) -> None:
        if entry.flaw or entry.kind == "d":
            return
        known = self.copied.get((path, entry.kind, entry.content))
        if known is None:
            self.copied[path, entry.kind, entry.content] = known = Copy(path, entry, label, maybe)
            self.plan.copies.append(known)
        known.maybe = known.maybe and maybe

    def keep_versions(self, path: str, found: Found, final: Entry | None) -> None:
        """Copies of the versions that may be a person's and will not be in place. A draft that the same person replaced
        is not one of them."""
        git = undo_git.split(path)
        for place, (change, role, _) in enumerate(found, 1):
            entry = self.store.entry(change.new)
            if entry is None or role == "sure" or entry.same(final):
                continue
            label = "now" if place == len(found) else "earlier"
            if role == "back":      # an earlier undo or redo put it there, and it can be a person's from the start
                if git is None and entry.kind not in UNITS:
                    self.copy(path, entry, label, maybe=True)
                continue
            if role == "ours":
                if git is None or label == "now" and GIT_TEXT.match(git[1]):
                    # What a program writes to a database goes back with it, whoever's it is.
                    self.copy(path, entry, label, maybe=entry.kind not in UNITS
                              or entry.kind == "q" and self.rules.unused(path))
            elif label == "now" or role in PERHAPS or found[place][1] != role:
                self.copy(path, entry, label)

    def replay(self, path: str, then: Entry | None, now: Entry | None, stay: Found) -> Entry | None:
        state, why = then, ""
        for item in stay:
            old, new = self.store.entry(item[0].old), self.store.entry(item[0].new)
            if new is None:
                if item[1] not in PERHAPS:  # what a command may have deleted comes back
                    state = None if state is None or state.same(old) else state
            elif state is None and old is None or state is not None and state.same(old):
                state = new
            elif new.kind == "d":
                state = new
            else:
                merged = self.merge(state, old, new)
                if merged is not None:
                    why = "your changes since the step stay in it; only the agent's go"
                    state = merged
                    continue
                why = self.whose(item) + "; it stays"
                if state is not None and not state.flaw and state.kind != "d":
                    self.copy(path, state, "before")
                    why += ", and the version from before the step is in a copy"
                state = new
        if state is not None and now is not None and state.same(now) and state.kind != "d":
            why = why or self.whose(stay[-1]) + "; it stays"
        if why:
            self.keep(path, why)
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

    def unit_goes(self, path: str, kind: str, then: Entry | None, now: Entry | None, stay: Found, sure: bool) -> bool:
        """A database goes back as a whole, with whatever anybody wrote to it. So it needs the person's word unless
        nobody else can have written to it."""
        if now is None or now.same(then) or sure or self.rules.everything or self.rules.databases:
            return True
        if path in self.only or kind == "q" and not stay and self.rules.unused(path):
            return True
        what = "programs have this database open or wrote to it" if kind == "q" else "other programs may use this database"
        self.keep(path, f"{what}, and it can only go back as a whole, with what they wrote since; --databases does that"
                        " after saving a copy")
        return False

    # git's own files

    def decide_remote(self, path: str, rel: str, then: Entry | None, now: Entry | None) -> None:
        """Stays as it is, or comes back if it was deleted."""
        if now is None and then is not None and "FETCH_HEAD" not in rel:
            self.finals[path] = then
        if "logs/refs/remotes/" in rel and now is not None and now.kind == "f" and not now.flaw:
            before = self.store.read(then) if then is not None and then.kind == "f" and not then.flaw else b""
            if b"update by push" in self.store.read(now)[len(before):]:
                name = rel.partition("logs/refs/remotes/")[2]
                self.plan.notes.append(f"what was pushed to {name} stays on the server: an undo cannot take back a push")

    def keep_git(self, path: str, rel: str, now: Entry | None, last: tuple[Change, str, int]) -> Entry | None:
        if rel.startswith(("refs/heads/", "refs/tags/")) or rel in ("HEAD", "index", "refs/stash"):
            what = rel.removeprefix("refs/heads/").removeprefix("refs/tags/")
            self.keep(path, f"git: `{what}` was {self.whose(last)}; it stays where it is")
        final = self.store.entry(last[0].new)
        return now if final is not None and final.same(now) else final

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
                self.rules.role(change)[0] not in AGENT and self.differs(path, change)
                for path, rows in self.rows.items() if path.startswith(git_dir + os.sep) for change in rows)
        return self.touched[git_dir]

    def index_content(self, entry: Entry) -> bytes:
        if entry.id not in self.index_seen:
            self.index_seen[entry.id] = undo_git.index_listing(self.store.read(entry))
        return self.index_seen[entry.id]

    def settle_refs(self) -> None:
        """A ref is a file of its own or a line in `packed-refs`, and an undo of one of them can lose or rewind what
        should stay: a branch the agent deleted before a person packed the refs, and every ref of a remote. Those are
        written as files of their own, which count more than the line."""
        packed = {git[0] for path in self.rows if (git := undo_git.split(path)) and git[1] == "packed-refs"}
        remote = {git[0] for path in self.rows if (git := undo_git.split(path)) and REMOTE.match(git[1])}
        for git_dir in packed | remote:
            if not any(path.startswith(git_dir + os.sep) for path in self.finals):
                continue
            before, now = self.refs(git_dir, self.then), self.refs(git_dir, self.tree.current)
            after = self.refs(git_dir, self.final)
            wanted = {}
            if git_dir in packed and self.git_touched(git_dir):
                wanted = {name: before[name] for name in before.keys() - after.keys()}
            wanted.update((name, value) for name, value in {**before, **now}.items() if name.startswith("refs/remotes/"))
            for name, value in sorted(wanted.items()):
                if after.get(name) != value:
                    self.write_ref(os.path.join(git_dir, *name.split("/")), value + b"\n")

    def write_ref(self, path: str, data: bytes) -> None:
        own = self.own("getuid"), self.own("getgid")
        self.finals[path] = self.store.add_entry("f", 0o644, *own, len(data), 0, content=self.store.put(data))
        while self.final(path := os.path.dirname(path)) is None:
            self.finals[path] = self.store.add_entry("d", 0o755, *own, 0, 0)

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

    # all paths together

    def final(self, path: str) -> Entry | None:
        return self.finals[path] if path in self.finals else self.tree.current(path)

    def keep_unsaved(self) -> None:
        for path, final in self.finals.items():
            now = self.tree.current(path)
            if now is not None and now.flaw and not now.same(final) and (now.kind != "d" or final is None):
                self.keep(path, f"what it holds now cannot be saved first ({FLAWS.get(now.flaw, now.flaw)}), so it stays")
                self.finals[path] = now

    def settle_shapes(self) -> None:
        """Files where folders are, and the other way round."""
        settled: set[str] = set()       # folders with only folders above them
        for path, then in list(self.finals.items()):
            now = self.tree.current(path)
            if then is None or then.kind in "pm":
                continue
            if now is not None and now.kind == "d" and then.kind != "d" and self.has_stayers(path):
                self.copy(path, then, "before")
                self.keep(path, "is a folder now with files of yours in it; it stays")
                self.finals[path] = now
                settled.clear()
                continue
            parent = os.path.dirname(path)
            above_it = []
            while parent not in settled and parent not in self.tree.roots and os.path.dirname(parent) != parent:
                above_it.append(parent)
                above = self.final(parent)
                if above is not None and above.kind != "d":
                    self.copy(path, then, "before")
                    self.keep(parent, "is a file of yours now where a folder was; it stays")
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
        if final is None and (now is None or now.kind == "d" and self.has_stayers(path)):
            return
        if final is not None and now is not None and final.kind == now.kind == "d":
            if final[2:5] != now[2:5]:
                self.plan.actions.append(Action(path, now, final))
            return
        if final is not None and final.flaw and not final.same(now):
            self.plan.trouble.append((path, FLAWS.get(final.flaw, final.flaw)))
            return
        if final is not None and final.same(now) and (final.mtime == now.mtime or final.kind in "dlqpm"):
            return
        self.plan.actions.append(Action(path, now, final))
