"""The watched folders: keeps what every path is now, and its content, in step with the disk.

`sync` looks only at the paths the watcher named, so its cost follows what changed and not the size of the project.
`cut` closes an interval: everything that differs from the last cut becomes one point in the history.
"""
from __future__ import annotations

import os
import sqlite3
import stat
import time
from collections import deque
from collections.abc import Callable
from fnmatch import fnmatch

import undo_git
import undo_sqlite
from undo_store import CHUNK, Entry, Store, pack
from undo_watch import MARK

STAGE = ".nonslop-undo-stage-"
# Folders a tool can rebuild: the first to be left out when a limit is reached.
REBUILDABLE = {"node_modules", ".venv", "venv", "target", "dist", "build", "__pycache__", ".cache", ".tox", ".gradle",
               ".next", ".mypy_cache", ".pytest_cache", ".ruff_cache", "Pods", "DerivedData"}
# A file changed this shortly before it was read may change again within the same clock tick.
RACY_NS = 20_000_000
READ_FLAGS = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
              | getattr(os, "O_CLOEXEC", 0))

Known = tuple[Entry, int, int]  # the entry, the inode and the change time it was read at (0: read again next time)


def xattrs(path: str, follow: bool) -> bytes:
    if not hasattr(os, "listxattr"):
        return b""
    try:
        names = os.listxattr(path, follow_symlinks=follow)
        if not names:
            return b""
        parts = []
        for name in sorted(names):
            value = os.getxattr(path, name, follow_symlinks=follow)
            parts.append(os.fsencode(name) + b"\0" + value.hex().encode("ascii"))
        return b"\n".join(parts)
    except OSError:
        return b""


def rebuildable(path: str) -> bool:
    return undo_git.MARKER not in path and not REBUILDABLE.isdisjoint(path.split(os.sep))


JUNCTION = 0xA0000003       # Windows: a folder that stands for another one; DirEntry.is_junction needs Python 3.12


class Tree:
    def __init__(self, store: Store, watcher, roots: list[str], max_file: int, max_files: int, limit: int,
                 exclude: list[str], hidden: list[str]) -> None:
        self.store = store
        self.watcher = watcher
        self.roots: list[str] = []
        self.max_file, self.max_files, self.limit = max_file, max_files, limit
        self.exclude = exclude
        self.hidden = hidden            # folders of the tool itself
        self.files: dict[str, Known] = {}
        self.names: dict[str, set[str]] = {}
        self.pending: dict[str, Entry | None] = {}  # changed since the last cut: what it was then
        self.unsaved: set[str] = set()
        self.waiting: dict[str, int] = {}           # path -> entry whose content is still to be read
        self.noticed: set[str] | None = None        # None: everything has to be looked at
        self.left_out: set[str] = set()
        self.closed: set[str] = set()   # those of them that are not looked into any more
        self.loose: set[str] = set()    # single files outside the folders that an edit tool wrote to
        self.deadline = float("inf")
        self.stored = 0
        self.load()
        for root in roots:
            self.add_root(root)
        self.loose = {path for path in self.files if not path.startswith("db:") and not self.covers(path)}

    # what is known

    def load(self) -> None:
        self.files = self.store.load_files()
        self.names = {}
        self.waiting = {}
        for path, (entry, _, _) in self.files.items():
            self.names.setdefault(os.path.dirname(path), set()).add(os.path.basename(path))
            if entry.flaw == "waiting":
                self.waiting[path] = entry.id
        self.pending, self.unsaved, self.noticed = {}, set(), None
        self.stored = sum(self.store.segments().values())

    def current(self, path: str) -> Entry | None:
        known = self.files.get(path)
        return known[0] if known else None

    def add_root(self, root: str) -> bool:
        """Starts watching a folder; False when it is covered already."""
        if self.covers(root):
            return False
        self.roots.append(root)
        self.watcher.add_root(root)
        if self.noticed is not None:
            self.noticed.add(root)
        return True

    def covers(self, path: str) -> bool:
        return any(path == top or path.startswith(top + os.sep) for top in self.roots)

    def skipped(self, path: str, name: str) -> bool:
        if name.startswith((STAGE, MARK)) or path in self.hidden:
            return True
        # What git is still writing: a pack it makes in the background grows for seconds and would be read each time.
        if (name.endswith(".lock") or name.startswith(("tmp_", ".tmp-")) and f"{os.sep}objects{os.sep}" in path) \
                and undo_git.MARKER in path:
            return True
        for pattern in self.exclude:
            if fnmatch(name, pattern) or any(fnmatch(path, os.path.join(root, pattern)) for root in self.roots):
                return True
        return False

    # changes in memory

    def note(self, path: str, entry: Entry | None, ino: int = 0, ctime: int = 0) -> None:
        known = self.files.get(path)
        old = known[0] if known else None
        if path not in self.pending:
            self.pending[path] = old
        self.unsaved.add(path)
        if entry is None:
            if known:
                del self.files[path]
                siblings = self.names.get(os.path.dirname(path))
                if siblings:
                    siblings.discard(os.path.basename(path))
            self.waiting.pop(path, None)
            return
        self.files[path] = (entry, ino, ctime)
        if known is None:
            self.names.setdefault(os.path.dirname(path), set()).add(os.path.basename(path))
        if entry.flaw == "waiting":
            self.waiting[path] = entry.id
        else:
            self.waiting.pop(path, None)

    def gone(self, path: str) -> None:
        stack = [path]
        while stack:
            top = stack.pop()
            for name in self.names.pop(top, ()):
                stack.append(os.path.join(top, name))
            if top in self.files:
                self.note(top, None)

    # looking at the disk

    def look(self, path: str) -> None:
        name = os.path.basename(path)
        if self.skipped(path, name) or any(path.startswith(top + os.sep) for top in (*self.hidden, *self.closed)):
            return
        try:
            info = os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            self.gone(path)
            return
        except OSError:
            return
        if stat.S_ISDIR(info.st_mode):
            known = self.files.get(path)
            fresh = known is None or known[0].kind != "d" or (known[1] != info.st_ino and 0 not in (known[1], info.st_ino))
            self.record_dir(path, info)
            if fresh or (self.watcher.per_directory and not self.watcher.has(path)):
                self.scan(path)
        else:
            self.record(path, info)

    def scan(self, top: str) -> None:
        stack = deque([top])
        files, per_directory = self.files, self.watcher.per_directory
        try:
            device = os.lstat(top).st_dev
        except OSError:
            return
        while stack:
            directory = stack.pop()
            if directory in self.closed:
                continue
            if len(files) > self.max_files and (rebuildable(directory) or len(files) > 2 * self.max_files) \
                    and not self.names.get(directory):
                self.leave_out(directory)
                continue
            if per_directory and not self.watcher.has(directory):
                self.watcher.add(directory)
            try:
                items = list(os.scandir(directory))
            except (FileNotFoundError, NotADirectoryError):
                self.gone(directory)
                continue
            except OSError:
                if self.names.get(directory):
                    self.left_out.add(directory)
                else:
                    self.leave_out(directory)
                continue
            self.left_out.discard(directory)
            seen = set()
            for item in items:
                name, path = item.name, item.path
                if self.skipped(path, name):
                    continue
                try:
                    info = item.stat(follow_symlinks=False)
                except OSError:
                    continue
                seen.add(name)
                known = files.get(path)
                if stat.S_ISDIR(info.st_mode):
                    self.record_dir(path, info)
                    if getattr(info, "st_reparse_tag", 0) == JUNCTION or info.st_dev not in (0, device):
                        self.leave_out(path)    # another disk or a mount: a restore could not move files there
                    elif name in REBUILDABLE:
                        stack.appendleft(path)  # last, so that the limit takes these and not what cannot be rebuilt
                    else:
                        stack.append(path)
                elif known is None or known[2] != info.st_ctime_ns or known[0].size != info.st_size \
                        or known[0].mtime != info.st_mtime_ns:
                    self.record(path, info)
            for name in self.names.get(directory, set()) - seen:
                self.gone(os.path.join(directory, name))

    def leave_out(self, directory: str) -> None:
        """For as long as this process runs: files that came into view later would look as if they had been made then,
        and an undo would delete them. The mark on the folder tells later that it held more than is known."""
        self.left_out.add(directory)
        self.closed.add(directory)
        try:
            self.record_dir(directory, os.lstat(directory))
        except OSError:
            self.gone(directory)

    def record_dir(self, path: str, info: os.stat_result) -> None:
        known = self.files.get(path)
        mode = stat.S_IMODE(info.st_mode)
        flaw = "left" if path in self.closed else ""
        if known and known[0].kind == "d" and known[0].flaw == flaw \
                and known[0][2:5] == (mode, info.st_uid, info.st_gid):
            if known[1] != info.st_ino:
                self.files[path] = (known[0], info.st_ino, 0)
                self.unsaved.add(path)
            return
        if known and known[0].kind != "d":
            self.gone(path)
        self.note(path, self.store.add_entry("d", mode, info.st_uid, info.st_gid, 0, 0, flaw=flaw), info.st_ino)

    def record(self, path: str, info: os.stat_result) -> None:
        """Takes in a file or symlink when it differs from what is known."""
        known = self.files.get(path)
        regular = stat.S_ISREG(info.st_mode)
        if not regular and not stat.S_ISLNK(info.st_mode):
            self.gone(path)  # sockets, pipes and devices cannot be brought back
            return
        if known and known[0].kind == "d":
            self.gone(path)
            known = None
        if regular and (base := undo_sqlite.main_file(path)) is not None:
            self.gone(path)  # part of the database next to it
            self.look(base)
            return
        if known and known[0].kind == "q" and known[2] == undo_sqlite.signature(path, info):
            return
        if known and known[0].kind != "q" and not known[0].flaw \
                and (known[2], known[0].size, known[0].mtime) == (info.st_ctime_ns, info.st_size, info.st_mtime_ns) \
                and (known[1] == info.st_ino or 0 in (known[1], info.st_ino)):
            return
        if regular and time.monotonic() > self.deadline:
            self.note(path, self.make(path, info, flaw="waiting"), info.st_ino, info.st_ctime_ns)
            return
        entry, info, clean = self.capture(path, info, known[0] if known else None)
        if entry is None:
            self.gone(path)
            return
        ctime = undo_sqlite.signature(path, info) if entry.kind == "q" else info.st_ctime_ns
        self.note(path, entry, info.st_ino, ctime if clean else 0)

    def make(self, path: str, info: os.stat_result, kind: str = "f", content: bytes = b"", flaw: str = "",
             size: int | None = None) -> Entry:
        link = f"{info.st_dev}:{info.st_ino}" if info.st_nlink > 1 and kind == "f" else ""
        return self.store.add_entry(kind, stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid,
                                    info.st_size if size is None else size, info.st_mtime_ns, link,
                                    xattrs(path, kind != "l"), content, flaw)

    def capture(self, path: str, info: os.stat_result, old: Entry | None) -> tuple[Entry | None, os.stat_result, bool]:
        """Reads the path into the store: (entry, the stat that belongs to it, whether it was still during the read).
        The entry is None when the path went away."""
        if stat.S_ISLNK(info.st_mode):
            try:
                return self.make(path, info, "l", os.fsencode(os.readlink(path))), info, True
            except OSError:
                return None, info, True
        if info.st_size > self.max_file:
            return self.make(path, info, flaw="big"), info, True
        if self.stored > self.limit and rebuildable(path):
            return self.make(path, info, flaw="limit"), info, True
        for _ in range(3):
            started = time.time_ns()
            try:
                fd = os.open(path, READ_FLAGS)
            except (FileNotFoundError, NotADirectoryError):
                return None, info, True
            except OSError:
                kept = old is not None and old.content and (old.size, old.mtime) == (info.st_size, info.st_mtime_ns)
                if kept:  # only its permissions changed
                    return self.make(path, info, old.kind, old.content, size=old.size), info, True
                return self.make(path, info, flaw="unreadable"), info, False
            try:
                info = os.fstat(fd)
                first = os.read(fd, CHUNK)
                if first[:16] == undo_sqlite.HEADER:
                    found = self.capture_database(path, info)
                    if found is not None:
                        return found
                ids, size, data = [], 0, first
                while data:
                    ids.append(self.store.put_chunk(data))
                    size += len(data)
                    data = os.read(fd, CHUNK)
                after = os.fstat(fd)
            except OSError as error:
                if error.errno in (28, 122):  # ENOSPC, EDQUOT: the store's own disk
                    raise
                return self.make(path, info, flaw="unreadable"), info, False
            finally:
                os.close(fd)
            self.stored += size
            still = (after.st_size, after.st_mtime_ns, after.st_ctime_ns) == (info.st_size, info.st_mtime_ns,
                                                                             info.st_ctime_ns)
            if still and size == info.st_size:
                return self.make(path, after, content=pack(ids), size=size), after, info.st_ctime_ns < started - RACY_NS
        return self.make(path, after, flaw="torn"), after, False    # half of one version and half of another

    def capture_database(self, path: str, info: os.stat_result) -> tuple[Entry, os.stat_result, bool] | None:
        """None when it only looks like a database: then it is a plain file."""
        try:
            sign = undo_sqlite.signature(path, info)
            data = undo_sqlite.image(path)
        except undo_sqlite.Locked:
            return self.make(path, info, "q", flaw="locked"), info, False
        except (sqlite3.Error, OSError):
            return None
        for side in undo_sqlite.SIDES:
            self.gone(path + side)
        after = os.stat(path)
        self.stored += len(data)
        return (self.make(path, after, "q", self.store.put(data), size=len(data)), after,
                sign == undo_sqlite.signature(path, after) and after.st_ctime_ns < time.time_ns() - RACY_NS)

    # keeping up

    def collect(self) -> bool:
        """Takes the watcher's notices; True when there was something."""
        found = self.watcher.drain()
        if found is None:
            self.noticed = None
            return True
        if self.noticed is not None:
            self.noticed |= found
        return bool(found)

    def sync(self, budget: float = float("inf"), full: bool = False) -> None:
        """Brings the index up to date. Contents that do not fit in `budget` seconds are read later."""
        self.collect()
        self.deadline = time.monotonic() + budget
        self.store.begin()
        noticed, self.noticed = self.noticed, set()
        if noticed is None or full:
            for root in list(self.roots):
                self.look_root(root)
        else:
            for path in sorted(noticed):
                self.look(path)
            for root in self.roots:
                if root not in self.files:
                    self.look_root(root)
        for path in list(self.loose):
            self.look(path)
        self.fill(self.deadline)

    def look_root(self, root: str) -> None:
        try:
            info = os.lstat(root)
        except (FileNotFoundError, NotADirectoryError):
            self.gone(root)
            return
        except OSError:
            return
        if stat.S_ISDIR(info.st_mode):
            self.record_dir(root, info)
            self.scan(root)
        else:
            self.record(root, info)

    def fill(self, deadline: float) -> None:
        """Reads contents that were put off, the ones that cannot be rebuilt first."""
        if not self.waiting:
            return
        for path in sorted(self.waiting, key=lambda p: (rebuildable(p), self.files[p][0].size)):
            if time.monotonic() > deadline:
                return
            entry_id = self.waiting.pop(path)
            old = self.files[path][0]
            try:
                info = os.lstat(path)
            except OSError:
                self.gone(path)
                continue
            if (info.st_size, info.st_mtime_ns) != (old.size, old.mtime):
                self.record(path, info)
                continue
            entry, info, clean = self.capture(path, info, None)
            if entry is None:
                self.gone(path)
                continue
            ctime = undo_sqlite.signature(path, info) if entry.kind == "q" else info.st_ctime_ns
            if (info.st_size, info.st_mtime_ns) == (old.size, old.mtime):
                self.files[path] = (self.store.finish(entry_id, entry), info.st_ino, ctime if clean else 0)
                self.unsaved.add(path)
            else:
                self.note(path, entry, info.st_ino, ctime if clean else 0)

    def accept(self) -> None:
        """Takes the present state as it is, as the starting point of the history."""
        self.pending.clear()

    def complete(self, path: str, entry_id: int, entry: Entry) -> None:
        """Gives an entry that history already names the content it stands for."""
        self.store.begin()
        finished = self.store.finish(entry_id, entry)
        known = self.files.get(path)
        if known is not None and known[0].id == entry_id:
            self.files[path] = (finished, 0, 0)
            self.unsaved.add(path)

    def cut(self, who: Callable[[str, Entry | None, Entry | None], str],
            closing: Callable[[int], None] | None = None) -> int:
        """Ends the interval since the last cut; returns the newest point. `closing` writes to the ledger in the same
        transaction."""
        rows = []
        for path, old in self.pending.items():
            new = self.current(path)
            if old is new or (old is not None and self.alike(path, old, new)):
                continue
            rows.append((path, old.id if old else 0, new.id if new else 0, who(path, old, new)))
        self.store.begin()
        self.store.save_files([(path, *self.files.get(path, (None, 0, 0))) for path in self.unsaved])
        point = self.store.add_point(rows) if rows else self.store.last_point()
        if closing is not None:
            closing(point)
        self.store.commit()
        self.pending, self.unsaved = {}, set()
        return point

    def alike(self, path: str, old: Entry, new: Entry | None) -> bool:
        """Whether nothing but times changed, in the file or in what a git index notes about files."""
        if old.same(new):
            return True
        return new is not None and undo_git.is_index(path) and old[1:5] == new[1:5] and not old.flaw and not new.flaw \
            and undo_git.index_listing(self.store.read(old)) == undo_git.index_listing(self.store.read(new))

    def save(self) -> None:
        """Keeps contents read so far. The paths themselves are written by the next cut, which compares with them."""
        self.store.commit()

    def abandon(self) -> None:
        """After a failed write: back to what the ledger last had; the next sync looks at everything."""
        self.store.rollback()
        self.load()
