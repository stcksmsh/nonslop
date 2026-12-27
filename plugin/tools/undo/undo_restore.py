"""Puts files back, all or none.

Before anything moves, a journal says what every path was and will be. What is replaced or deleted goes to a stage
folder on the same disk, so taking everything back is a matter of renames. A failure takes everything back at once;
after a crash or a power cut the next start of the undo process does it from the journal.
"""
from __future__ import annotations

import contextlib
import errno
import json
import os
import shutil
import sqlite3
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass

import undo_sqlite
from undo_store import Entry, Store, StoreError
from undo_tree import STAGE, xattrs

JOURNAL = "restore.json"
FILES = "flq"
WRITE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0)


class RestoreError(Exception):
    """The undo did not happen. The text says why."""


@dataclass
class Move:
    """What happens to one path."""
    path: str
    now: Entry | None
    then: Entry | None
    slot: int
    stage: str      # the stage folder on this path's disk

    @property
    def aside(self) -> str:
        """Where the present file waits, in case the undo fails."""
        return os.path.join(self.stage, f"old{self.slot}")

    @property
    def fresh(self) -> str:
        return os.path.join(self.stage, f"new{self.slot}")

    @property
    def only_meta(self) -> bool:
        a, b = self.now, self.then
        return a is not None and b is not None and a.kind == b.kind and (
            a.kind == "d" or (a.kind in "fq" and (a.content, a.size) == (b.content, b.size) and not a.flaw))

    @property
    def was_dir(self) -> bool:
        return self.now is not None and self.now.kind == "d"

    @property
    def was_file(self) -> bool:
        return self.now is not None and self.now.kind != "d"

    @property
    def gets_dir(self) -> bool:
        return self.then is not None and self.then.kind == "d"

    @property
    def gets_file(self) -> bool:
        return self.then is not None and self.then.kind in FILES


def depth(move: Move) -> int:
    return move.path.count(os.sep)


def own(path: str, entry: Entry) -> None:
    """Owner and group, where the system lets us set them."""
    if not hasattr(os, "chown"):
        return
    info = os.lstat(path)
    if (info.st_uid, info.st_gid) != (entry.uid, entry.gid):
        try:
            os.chown(path, entry.uid, entry.gid, follow_symlinks=False)
        except PermissionError:
            pass  # only an administrator can give files away; the content still comes back


def set_xattrs(path: str, entry: Entry) -> None:
    if not hasattr(os, "listxattr") or xattrs(path, True) == entry.xattr:
        return
    wanted = dict(line.split(b"\0", 1) for line in entry.xattr.split(b"\n") if line)
    try:
        for name in os.listxattr(path):
            if os.fsencode(name) not in wanted:
                os.removexattr(path, name)
        for name, value in wanted.items():
            os.setxattr(path, os.fsdecode(name), bytes.fromhex(value.decode("ascii")))
    except OSError:
        pass  # some attributes belong to the system


def dress(path: str, entry: Entry) -> None:
    """Everything about a file or folder but its content."""
    own(path, entry)
    if entry.kind == "l":
        return
    set_xattrs(path, entry)
    if stat.S_IMODE(os.lstat(path).st_mode) != entry.mode:
        os.chmod(path, entry.mode)
    if entry.kind != "d":
        os.utime(path, ns=(entry.mtime, entry.mtime))


def explain(error: BaseException) -> str:
    if isinstance(error, OSError):
        if error.errno in (errno.ENOSPC, errno.EDQUOT):
            return "the disk is full"
        if error.filename:
            return f"{error.strerror}: {error.filename}"
    return str(error) or type(error).__name__


class Restore:
    def __init__(self, store: Store, stage_for: Callable[[str], str], stamp: str, step: int) -> None:
        self.store = store
        self.step = step                # the undo's own number: once the ledger has it as done, nothing goes back
        self.started = False
        self.stage_for = stage_for      # path -> an existing folder on the same disk that the undo leaves in place
        self.stamp = stamp
        self.moves: list[Move] = []
        self.live: list[Move] = []      # SQLite files a program has open: their content is replaced in place
        self.notes: list[str] = []
        self.stages: set[str] = set()
        self.opened: dict[str, int] = {}    # read-only folders made writable for a moment
        self.leaders: dict[str, str] = {}   # hard links: the first name written
        self.linked: dict[str, str] = {}    # hard links: a name that stays as it is
        self.journal = os.path.join(store.directory, JOURNAL)

    def run(self, moves: Iterable[tuple[str, Entry | None, Entry | None]], linked: dict[tuple[str, bytes], str],
            finish: Callable[[], None]) -> None:
        """Applies all moves, then `finish`, which commits databases. After an error the caller calls `take_back`, after
        success `sweep` once the ledger has the result."""
        for slot, (path, now, then) in enumerate(moves):
            stage = os.path.join(self.stage_for(path), STAGE + self.stamp)
            self.moves.append(Move(path, now, then, slot, stage))
            self.stages.add(stage)
        self.linked = linked
        self.check_space()
        self.find_open_databases()
        self.write_journal("files")
        self.started = True
        for stage in self.stages:
            os.mkdir(stage, 0o700)
        self.apply()
        self.write_journal("databases")
        finish()

    def check_space(self) -> None:
        need: dict[str, int] = {}
        for move in self.moves:
            if move.then is not None and move.then.kind in "fq" and not move.only_meta:
                need[move.stage] = need.get(move.stage, 0) + move.then.size
        for stage, size in need.items():
            free = shutil.disk_usage(os.path.dirname(stage)).free
            if size > free:
                raise RestoreError(f"the disk is too full: {size / 1e6:.0f} MB needed, {free / 1e6:.0f} MB free")

    def find_open_databases(self) -> None:
        candidates = [m for m in self.moves if any(e is not None and e.kind == "q" for e in (m.now, m.then))]
        if not candidates:
            return
        paths = {move.path + side for move in candidates for side in ("", *undo_sqlite.SIDES)}
        users = undo_sqlite.openers(paths)
        for move in candidates:
            who = None if users is None else users.get(move.path, []) + users.get(move.path + "-wal", [])
            orphans = [] if users is None else users.get(move.path + " (deleted)", [])
            both = move.now is not None and move.then is not None and move.now.kind == move.then.kind == "q"
            if both and not move.only_meta and not move.now.flaw and (who is None or who):
                self.live.append(move)
            elif who and not move.only_meta:
                self.notes.append(f"{', '.join(sorted(set(who)))} has {move.path} open and may need a restart")
            if orphans:
                self.notes.append(f"{', '.join(sorted(set(orphans)))} still has the deleted {move.path} open:"
                                  " restart it so that it sees the restored one")

    # the journal

    def write_journal(self, state: str) -> None:
        live = {move.slot for move in self.live}
        rows = [[os.fsencode(m.path).hex(), m.now.id if m.now else 0, m.then.id if m.then else 0, m.slot,
                 os.fsencode(m.stage).hex(), m.slot in live] for m in self.moves]
        temp = self.journal + ".part"
        with open(temp, "w", encoding="ascii") as handle:
            handle.write(json.dumps({"step": self.step, "state": state, "moves": rows}))    # json.dump is slow
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, self.journal)

    # forward

    def apply(self) -> None:
        live = {move.slot for move in self.live}
        moves = [move for move in self.moves if move.slot not in live]
        files = [move for move in moves if not move.only_meta]
        for move in files:  # the slow part first, while nothing has moved yet
            if move.was_file and move.gets_file:
                self.write(move.fresh, move.then)
        for move in files:
            if move.was_file:
                self.replace(move)
        for move in sorted(files, key=depth, reverse=True):
            if move.was_dir:
                self.remove_dir(move)
        for move in sorted(files, key=depth):
            if move.gets_dir and not os.path.isdir(move.path):
                self.writable(move.path)
                os.mkdir(move.path, 0o700)
        for move in files:
            if move.gets_file and not move.was_file:
                self.writable(move.path)
                self.write(move.path, move.then)
        for move in self.live:
            self.write_database(move, move.then)
        for move in moves:
            if move.only_meta and not move.gets_dir:
                dress(move.path, move.then)
        self.close_dirs()
        for move in sorted(moves, key=depth, reverse=True):
            if move.gets_dir:
                dress(move.path, move.then)

    def write(self, target: str, entry: Entry) -> None:
        if entry.kind == "l":
            os.symlink(os.fsdecode(entry.content), target)
            dress(target, entry)
            return
        leader = self.leaders.get(entry.link) or self.linked.get(entry.link) if entry.link else None
        if leader:
            os.link(leader, target)
            return
        fd = os.open(target, WRITE_FLAGS, 0o600)
        try:
            for piece in self.store.pieces(entry.content):
                view = memoryview(piece)
                while view:
                    view = view[os.write(fd, view):]
        finally:
            os.close(fd)
        dress(target, entry)
        if entry.link:
            self.leaders[entry.link] = target

    def writable(self, path: str) -> None:
        """Makes sure the folder of `path` can be changed; its mode comes back at the end."""
        parent = os.path.dirname(path)
        if parent in self.opened or os.access(parent, os.W_OK | os.X_OK):
            return
        try:
            mode = stat.S_IMODE(os.lstat(parent).st_mode)
            os.chmod(parent, mode | 0o700)
            self.opened[parent] = mode
        except OSError:
            return  # the operation itself then says what is wrong

    def close_dirs(self) -> None:
        for path, mode in self.opened.items():
            if os.path.isdir(path):
                os.chmod(path, mode)
        self.opened.clear()

    def replace(self, move: Move) -> None:
        """Takes the present file aside and puts the new one there in the same instant."""
        self.writable(move.path)
        info = os.lstat(move.path)
        if move.now.kind == "f" and (info.st_size, info.st_mtime_ns) != (move.now.size, move.now.mtime):
            raise RestoreError(f"{move.path} changed while the undo was running")
        if move.gets_file:
            try:
                os.link(move.path, move.aside, follow_symlinks=False)
            except (OSError, NotImplementedError):
                os.rename(move.path, move.aside)
            os.replace(move.fresh, move.path)
            if self.leaders.get(move.then.link) == move.fresh:
                self.leaders[move.then.link] = move.path
        else:
            os.rename(move.path, move.aside)
        if "q" in (move.now.kind, move.then.kind if move.then else ""):
            for side in undo_sqlite.SIDES:
                if os.path.lexists(move.path + side):
                    os.rename(move.path + side, move.aside + side)

    def remove_dir(self, move: Move) -> None:
        self.writable(move.path)
        try:
            os.rmdir(move.path)
        except OSError as error:
            if move.then is not None or error.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                raise
            self.notes.append(f"{move.path} stays: there are files in it that the undo does not cover")

    def write_database(self, move: Move, entry: Entry) -> None:
        temp = move.fresh + ".db"
        with open(temp, "wb") as handle:
            for piece in self.store.pieces(entry.content):
                handle.write(piece)
        undo_sqlite.write_live(move.path, temp)
        os.unlink(temp)

    # backward

    def take_back(self) -> None:
        """Everything as it was before. Does nothing when nothing was touched yet."""
        if not self.started:
            return
        self.close_dirs()
        trouble = put_all_back(self.store, self.moves, self.live, None)
        if trouble:
            raise RestoreError("the undo failed and these could not be put back: " + "; ".join(trouble)
                               + f". What was there is in {', '.join(sorted(self.stages))}")
        self.sweep()

    def sweep(self) -> None:
        """Deletes what was set aside. The journal goes last: until then a crash leaves enough to do this again."""
        for stage in self.stages:
            remove_stage(stage)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.journal)


def remove_stage(stage: str) -> None:
    """Only ever removes a folder this module made."""
    if os.path.basename(stage).startswith(STAGE):
        shutil.rmtree(stage, ignore_errors=True)


def put_all_back(store: Store, moves: list[Move], live: list[Move], saved: str | None) -> list[str]:
    """The state before the undo, from wherever it stopped; doing it twice does no harm. Returns what failed.
    `saved` is a folder for files somebody wrote after a crash; within one run there are none."""
    trouble: list[str] = []
    slots = {move.slot for move in live}
    moves = [move for move in moves if move.slot not in slots]
    down, up = sorted(moves, key=depth), sorted(moves, key=depth, reverse=True)

    def attempt(what: Callable[[Move], None], some: list[Move]) -> None:
        for move in some:
            try:
                what(move)
            except (OSError, sqlite3.Error, undo_sqlite.Locked, StoreError) as error:
                trouble.append(f"{move.path} ({explain(error)})")

    def back_live(move: Move) -> None:
        temp = move.fresh + ".back"
        with open(temp, "wb") as handle:
            for piece in store.pieces(move.now.content):
                handle.write(piece)
        undo_sqlite.write_live(move.path, temp)

    attempt(lambda move: drop_written(move, saved), moves)
    attempt(drop_dir, up)
    attempt(remake_dir, down)
    attempt(lambda move: return_file(move, saved), moves)
    attempt(back_live, live)
    attempt(redress, up)
    return trouble


def drop_written(move: Move, saved: str | None) -> None:
    """Removes what the undo wrote at a path that was empty or a folder before."""
    if not move.gets_file or move.was_file:
        return
    try:
        info = os.lstat(move.path)
    except (FileNotFoundError, NotADirectoryError):
        return
    if stat.S_ISDIR(info.st_mode):
        return
    save_newer(move, info, saved)
    os.unlink(move.path)


def save_newer(move: Move, info: os.stat_result, saved: str | None) -> None:
    """Keeps a copy of a file that is not the one the undo wrote."""
    if saved is None or not stat.S_ISREG(info.st_mode) or (move.gets_file and info.st_mtime_ns == move.then.mtime):
        return
    os.makedirs(saved, mode=0o700, exist_ok=True)
    shutil.copy2(move.path, os.path.join(saved, f"{move.slot}-{os.path.basename(move.path)}"))


def drop_dir(move: Move) -> None:
    if move.gets_dir and not move.was_dir:
        try:
            os.rmdir(move.path)
        except (FileNotFoundError, NotADirectoryError):
            return
        except OSError:
            if move.now is not None:
                raise  # the file that was here cannot come back


def remake_dir(move: Move) -> None:
    if move.was_dir and not os.path.isdir(move.path):
        os.mkdir(move.path, 0o700)


def return_file(move: Move, saved: str | None) -> None:
    if not move.was_file:
        return
    if os.path.lexists(move.aside) and os.path.lexists(move.path):
        info = os.lstat(move.path)
        if not os.path.samestat(info, os.lstat(move.aside)):
            save_newer(move, info, saved)
    for side in ("", *undo_sqlite.SIDES):
        if os.path.lexists(move.aside + side):
            os.replace(move.aside + side, move.path + side)


def redress(move: Move) -> None:
    if move.was_dir or move.only_meta:
        dress(move.path, move.now)


def recover(store: Store, saved: str) -> tuple[str, list[str]] | None:
    """After a crash in the middle of an undo: everything goes back to before it. Returns the state the undo had
    reached and what could not be put back; None when there was no unfinished undo."""
    journal = os.path.join(store.directory, JOURNAL)
    try:
        with open(journal, encoding="ascii") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return None
    step = store.step(data["step"])
    if step is not None and step.state == "done":  # it was complete; only the cleaning up was not
        for stage in {os.fsdecode(bytes.fromhex(row[4])) for row in data["moves"]}:
            remove_stage(stage)
        os.unlink(journal)
        return "done", []
    moves, live = [], []
    for path, now, then, slot, stage, is_live in data["moves"]:
        move = Move(os.fsdecode(bytes.fromhex(path)), store.entry(now), store.entry(then), slot,
                    os.fsdecode(bytes.fromhex(stage)))
        moves.append(move)
        if is_live:
            live.append(move)
    stages = {move.stage for move in moves}
    if any(os.path.isdir(stage) for stage in stages):  # else it stopped before anything moved
        trouble = put_all_back(store, moves, live, saved)
        if trouble:
            return data["state"], trouble
        for stage in stages:
            remove_stage(stage)
    os.unlink(journal)
    return data["state"], []
