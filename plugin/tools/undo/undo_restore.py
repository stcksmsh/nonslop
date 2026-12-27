"""Puts files back, all or none.

Every write and delete of an undo goes through this file, and through two rules. What is at a path is only taken away
when it is, at that moment, what the ledger has saved as its present content; anything else stays. And nothing is
written over a path that is not empty: the old file is set aside first.

Before anything moves, a journal says what every path was and will be. What is taken away waits in a stage folder on
the same disk. After a failure everything goes back from there at once; after a crash or a power cut the next start of
the undo process does it from the journal. By then a person may have worked on: their version stays where it is and
the earlier one becomes a copy, which the message names.
"""
from __future__ import annotations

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
BLOCK = 1 << 20
PROBLEMS = (OSError, sqlite3.Error, undo_sqlite.Locked, StoreError)
WRITE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0)


class RestoreError(Exception):
    """The undo did not happen. The text says why."""


class Changed(RestoreError):
    """Somebody else wrote to a path at the same time."""

    def __init__(self, path: str) -> None:
        super().__init__(f"{path} changed while the undo was running")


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
    def gone(self) -> str:
        """Where a file the undo wrote goes when it is taken back."""
        return os.path.join(self.stage, f"gone{self.slot}")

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


def look_of(path: str, entry: Entry | None) -> tuple:
    """Changes when the file is written to. A database has its -wal and -journal files as part of it."""
    looks = []
    for side in ("", *undo_sqlite.SIDES) if entry is not None and entry.kind == "q" else ("",):
        try:
            info = os.lstat(path + side)
        except FileNotFoundError:
            continue
        looks.append((side, info.st_size, info.st_mtime_ns))
    return tuple(looks)


def holds(store: Store, path: str, entry: Entry) -> bool:
    """Whether the path has this content now, to the byte."""
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    if stat.S_ISDIR(info.st_mode):
        return entry.kind == "d"
    if stat.S_ISLNK(info.st_mode):
        return entry.kind == "l" and os.readlink(path) == os.fsdecode(entry.content)
    if not stat.S_ISREG(info.st_mode) or entry.kind not in "fq" or entry.flaw:
        return False
    if entry.kind == "q":
        return undo_sqlite.is_database(path) and undo_sqlite.alike(undo_sqlite.image(path), store.read(entry))
    if info.st_size != entry.size:
        return False
    with open(path, "rb") as handle:
        for piece in store.pieces(entry.content):
            if handle.read(len(piece)) != piece:
                return False
        return not handle.read(1)


def place(source: str, path: str) -> None:
    """Moves a file to a path only if nothing is there: a file somebody just wrote is not replaced."""
    try:
        os.link(source, path, follow_symlinks=False)
    except FileExistsError:
        raise Changed(path) from None
    except (OSError, NotImplementedError):      # a disk without hard links
        if os.path.lexists(path):
            raise Changed(path) from None
        os.rename(source, path)
    else:
        os.unlink(source)


def swap(path: str, entry: Entry, aside: str, fresh: str | None) -> None:
    """Sets the file at `path`, which was found to be `entry`, aside and puts `fresh` there."""
    before = look_of(path, entry)
    os.rename(path, aside)
    for side in undo_sqlite.SIDES if entry.kind == "q" else ():
        if os.path.lexists(path + side):
            os.rename(path + side, aside + side)
    if look_of(aside, entry) != before:
        bring(aside, path)
        raise Changed(path)
    if fresh is not None:
        place(fresh, path)


def bring(aside: str, path: str) -> None:
    """The way back of a file that was set aside, with the other files of a database."""
    place(aside, path)
    for side in undo_sqlite.SIDES:
        if os.path.lexists(aside + side):
            place(aside + side, path + side)


class Restore:
    def __init__(self, store: Store, stage_for: Callable[[str], str], stamp: str, step: int, saved: str,
                 seen: Callable[[str], int], grips: dict[str, undo_sqlite.Grip]) -> None:
        self.store = store
        self.step = step                # the undo's own number: once the ledger has it as done, nothing goes back
        self.stage_for = stage_for      # path -> an existing folder on the same disk that the undo leaves in place
        self.stamp = stamp
        self.saved = saved              # where copies go of what somebody wrote at the same time
        self.seen = seen                # path -> the change time of the version that the ledger has
        self.grips = grips              # SQLite files a program has open: their content is replaced in place
        self.state = ""
        self.moves: list[Move] = []
        self.live: list[Move] = []
        self.stages: set[str] = set()
        self.opened: dict[str, int] = {}    # read-only folders that are writable for a moment
        self.leaders: dict[str, str] = {}   # hard links: the first name written
        self.linked: dict[str, str] = {}    # hard links: a name that stays as it is
        self.looks: dict[int, tuple] = {}
        self.journal = os.path.join(store.directory, JOURNAL)

    def run(self, moves: Iterable[tuple[str, Entry | None, Entry | None]], linked: dict[tuple[str, bytes], str],
            finish: Callable[[], None]) -> None:
        """Applies all moves, then `finish`, which commits databases. After an error the caller calls `take_back`, after
        success `sweep` once the ledger has the result."""
        for slot, (path, now, then) in enumerate(moves):
            stage = os.path.join(self.stage_for(path), STAGE + self.stamp)
            move = Move(path, now, then, slot, stage)
            if now is not None and now.flaw and not move.only_meta:
                raise RestoreError(f"{path} has no saved copy, so the undo must not touch it")
            (self.live if path in self.grips else self.moves).append(move)
            self.stages.add(stage)
        self.linked = linked
        self.check_space()
        self.write_journal("staging")
        for stage in self.stages:
            os.mkdir(stage, 0o700)
        for move in self.moves:     # the slow part, while nothing has moved yet
            if move.gets_file and not move.only_meta:
                self.write(move.fresh, move.then)
        self.opened = self.closed_dirs()
        self.write_journal("moving")
        self.apply()
        self.write_journal("databases")
        for move in self.live:
            self.grips[move.path].commit()
        finish()
        for grip in self.grips.values():
            grip.close()

    def check_space(self) -> None:
        need: dict[str, int] = {}
        for move in self.moves:
            if move.then is not None and move.then.kind in "fq" and not move.only_meta:
                need[move.stage] = need.get(move.stage, 0) + move.then.size
        for stage, size in need.items():
            free = shutil.disk_usage(os.path.dirname(stage)).free
            if size > free:
                raise RestoreError(f"the disk is too full: {size / 1e6:.0f} MB needed, {free / 1e6:.0f} MB free")

    def closed_dirs(self) -> dict[str, int]:
        found = {}
        for parent in {os.path.dirname(move.path) for move in self.moves if not move.only_meta}:
            if os.path.isdir(parent) and not os.access(parent, os.W_OK | os.X_OK):
                found[parent] = stat.S_IMODE(os.stat(parent).st_mode)
        return found

    def write_journal(self, state: str) -> None:
        rows = [[os.fsencode(m.path).hex(), m.now.id if m.now else 0, m.then.id if m.then else 0, m.slot,
                 os.fsencode(m.stage).hex(), m.path in self.grips] for m in (*self.moves, *self.live)]
        opened = [[os.fsencode(path).hex(), mode] for path, mode in self.opened.items()]
        temp = self.journal + ".part"
        with open(temp, "w", encoding="ascii") as handle:   # json.dump is slow
            handle.write(json.dumps({"step": self.step, "state": state, "moves": rows, "opened": opened}))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, self.journal)
        self.state = state

    # forward

    def write(self, target: str, entry: Entry) -> None:
        """Always into the stage folder."""
        if entry.kind == "l":
            os.symlink(os.fsdecode(entry.content), target)
            dress(target, entry)
            return
        leader = entry.link and (self.leaders.get(entry.link) or self.linked.get((entry.link, entry.content)))
        if leader:
            os.link(leader, target)
            info = os.lstat(target)
            if (info.st_size, info.st_mtime_ns) == (entry.size, entry.mtime):
                return
            os.unlink(target)   # the other name was written to: this one becomes a file of its own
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

    def apply(self) -> None:
        for path, mode in self.opened.items():
            os.chmod(path, mode | 0o700)
        files = [move for move in self.moves if not move.only_meta]
        for move in files:
            if move.was_file:
                self.check(move)
                swap(move.path, move.now, move.aside, move.fresh if move.gets_file else None)
                self.looks[move.slot] = look_of(move.aside, move.now)
        for move in sorted(files, key=depth, reverse=True):
            if move.was_dir:
                self.remove_dir(move)
        for move in sorted(files, key=depth):
            if move.gets_dir and not os.path.isdir(move.path):
                os.mkdir(move.path, 0o700)
        for move in files:
            if move.gets_file and not move.was_file:
                place(move.fresh, move.path)
        for move in self.moves:
            if move.only_meta and not move.gets_dir:
                self.check(move)
                dress(move.path, move.then)
        close_dirs(self.opened)
        for move in sorted(self.moves, key=depth, reverse=True):
            if move.gets_dir:
                dress(move.path, move.then)

    def check(self, move: Move) -> None:
        """Raises unless the ledger has what is at the path at this moment."""
        info = os.lstat(move.path)
        if move.now.kind == "f" and (info.st_size, info.st_mtime_ns, info.st_ctime_ns) == (
                move.now.size, move.now.mtime, self.seen(move.path)):
            return
        mode = move.now.kind == "l" or stat.S_IMODE(info.st_mode) == move.now.mode
        if not mode or not (move.now.flaw or holds(self.store, move.path, move.now)):
            raise Changed(move.path)

    def remove_dir(self, move: Move) -> None:
        try:
            os.rmdir(move.path)
        except OSError as error:    # files the undo does not cover keep the folder
            if move.then is not None or error.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                raise

    # backward

    def take_back(self) -> list[str]:
        """Everything as it was before. Returns what a person must know: what could not go back, and where it is."""
        for grip in self.grips.values():
            grip.close()
        return take_back(self.store, self.state, self.moves, self.live, self.opened, self.saved)

    def sweep(self) -> list[str]:
        """Deletes what was set aside, unless a program wrote to it in the meantime. The journal goes last: until then a
        crash leaves enough to do this again."""
        notes = []
        for move in self.moves:
            if move.slot in self.looks and look_of(move.aside, move.now) != self.looks[move.slot]:
                notes.append(written_since(move, self.saved))
        clear(self.store, self.stages)
        return notes


def close_dirs(opened: dict[str, int]) -> None:
    for path, mode in opened.items():
        if os.path.isdir(path):
            os.chmod(path, mode)


def remove_stage(stage: str) -> None:
    """Only ever removes a folder this module made."""
    if os.path.basename(stage).startswith(STAGE):
        shutil.rmtree(stage, ignore_errors=True)


def clear(store: Store, stages: Iterable[str]) -> None:
    for stage in stages:
        remove_stage(stage)
    try:
        os.unlink(os.path.join(store.directory, JOURNAL))
    except FileNotFoundError:
        pass


def copy_name(saved: str, path: str) -> str:
    """A free name for a copy of `path`, in folders only this user can read."""
    target = os.path.join(saved, "from-the-undo", os.path.splitdrive(path)[1].lstrip(os.sep))
    os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
    name, number = target, 1
    while os.path.lexists(name):
        number += 1
        name = f"{target}.{number}"
    return name


def save_aside(move: Move, saved: str) -> str:
    target = copy_name(saved, move.path)
    for side in ("", *undo_sqlite.SIDES):
        if os.path.lexists(move.aside + side):
            shutil.copy2(move.aside + side, target + side, follow_symlinks=False)
    return target


def written_since(move: Move, saved: str) -> str:
    return (f"a program still had {move.path} open and wrote to the version that the undo took away;"
            f" that version is saved as {save_aside(move, saved)}")


def take_back(store: Store, state: str, moves: list[Move], live: list[Move], opened: dict[str, int],
              saved: str) -> list[str]:
    """The state before the undo, from wherever it stopped; doing it twice does no harm. What is not as the undo left it
    is somebody's work since: it stays, and the version from before the undo becomes a copy."""
    notes: list[str] = []
    unsafe = []

    def attempt(what: Callable[[Move], None], some: list[Move]) -> None:
        for move in some:
            try:
                what(move)
            except (RestoreError, *PROBLEMS) as error:
                try:
                    if os.path.lexists(move.aside):
                        notes.append(f"{move.path} did not go back to before the undo ({explain(error)}); what it held"
                                     f" then is saved as {save_aside(move, saved)}")
                        os.rename(move.aside, move.aside + ".saved")
                    elif move.was_dir or move.was_file:
                        notes.append(f"{move.path} may not be as it was before the undo ({explain(error)})")
                except OSError as second:
                    unsafe.append(f"{move.path}: what it held before the undo is only in {move.aside}"
                                  f" ({explain(second)})")

    if state in ("moving", "databases"):
        for path, mode in opened.items():
            if os.path.isdir(path):
                os.chmod(path, mode | 0o700)
        down, up = sorted(moves, key=depth), sorted(moves, key=depth, reverse=True)
        attempt(lambda move: drop_written(store, move), moves)
        attempt(drop_dir, up)
        attempt(remake_dir, down)
        attempt(lambda move: return_file(store, move), moves)
        close_dirs(opened)
        attempt(lambda move: redress(store, move), up)
    if state == "databases":
        for move in live:
            note = return_database(store, move, saved)
            if note:
                notes.append(note)
    if unsafe:      # the journal stays, so the next start tries again
        return notes + unsafe
    clear(store, {move.stage for move in (*moves, *live)})
    return notes


def drop_written(store: Store, move: Move) -> None:
    """Takes away what the undo wrote at a path that was empty or a folder before."""
    if not move.gets_file or move.was_file or not os.path.lexists(move.path):
        return
    if os.path.lexists(move.fresh) and not os.path.samestat(os.lstat(move.fresh), os.lstat(move.path)):
        return  # the undo did not get as far as this path
    if holds(store, move.path, move.then):
        swap(move.path, move.then, move.gone, None)


def drop_dir(move: Move) -> None:
    if move.gets_dir and not move.was_dir:
        try:
            os.rmdir(move.path)
        except (FileNotFoundError, NotADirectoryError):
            return
        except OSError as error:
            if error.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                raise


def remake_dir(move: Move) -> None:
    if move.was_dir and not os.path.isdir(move.path):
        os.mkdir(move.path, 0o700)


def return_file(store: Store, move: Move) -> None:
    if not move.was_file or not os.path.lexists(move.aside):
        return
    if not os.path.lexists(move.path):
        bring(move.aside, move.path)
    elif move.gets_file and holds(store, move.path, move.then):
        swap(move.path, move.then, move.gone, None)
        bring(move.aside, move.path)
    else:
        raise RestoreError("somebody wrote to it since, and that version stays")


def redress(store: Store, move: Move) -> None:
    if move.was_dir and os.path.isdir(move.path) or move.only_meta and (
            os.path.lexists(move.path) and (move.now.flaw or holds(store, move.path, move.now))):
        dress(move.path, move.now)


def return_database(store: Store, move: Move, saved: str) -> str:
    """Puts the content from before the undo back if the undo's is still there. Returns what to tell the person."""
    data = store.read(move.now)
    try:
        grip = undo_sqlite.Grip(move.path, data)
        try:
            if undo_sqlite.alike(grip.now, data):
                return ""
            if undo_sqlite.alike(grip.now, undo_sqlite.written(store.read(move.then))):
                grip.commit()
                return ""
            reason = "a program wrote to it since, and its rows stay"
        finally:
            grip.close()
    except PROBLEMS as error:
        reason = explain(error)
    target = copy_name(saved, move.path)
    with open(target, "wb") as handle:
        handle.write(data)
    return (f"the database {move.path} may hold what the undo wrote ({reason}); its content from before the undo is saved"
            f" as {target}")


def recover(store: Store, saved: str) -> tuple[str, list[str]] | None:
    """After a crash in the middle of an undo: everything goes back to before it. Returns the state the undo had
    reached and what a person must know; None when there was no unfinished undo."""
    journal = os.path.join(store.directory, JOURNAL)
    try:
        with open(journal, encoding="ascii") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return None
    moves, live = [], []
    for path, now, then, slot, stage, is_live in data["moves"]:
        move = Move(os.fsdecode(bytes.fromhex(path)), store.entry(now), store.entry(then), slot,
                    os.fsdecode(bytes.fromhex(stage)))
        (live if is_live else moves).append(move)
    step = store.step(data["step"])
    if step is not None and step.state == "done":  # it was complete; only the cleaning up was not
        notes = [written_since(move, saved) for move in moves
                 if os.path.lexists(move.aside) and not holds(store, move.aside, move.now)]
        clear(store, {move.stage for move in moves})
        return "done", notes
    opened = {os.fsdecode(bytes.fromhex(path)): mode for path, mode in data["opened"]}
    return data["state"], take_back(store, data["state"], moves, live, opened, saved)
