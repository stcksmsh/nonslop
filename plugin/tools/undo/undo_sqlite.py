"""SQLite databases, copied and put back while applications have them open.

A database is one unit: the main file with its -wal, -shm and -journal files. `image` gives the whole committed
content as the bytes of one database file. Writers are not stopped in WAL mode; in rollback mode they wait while the
copy is read, as they do for any reader.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

HEADER = b"SQLite format 3\0"
SIDES = ("-wal", "-shm", "-journal")
WAL_VERSION = 2
BUSY = 2.0
# Counters SQLite moves with every write, also one that changes nothing: change counter, schema cookie, version mark.
COUNTERS = ((24, 28), (40, 44), (92, 100))


class Locked(Exception):
    """An application holds the database and did not let go in time."""


def is_database(path: str) -> bool:
    try:
        with open(path, "rb") as handle:
            return handle.read(16) == HEADER
    except OSError:
        return False


def main_file(path: str) -> str | None:
    """The database a -wal, -shm or -journal file belongs to."""
    for side in SIDES:
        if path.endswith(side) and is_database(path[:-len(side)]):
            return path[:-len(side)]
    return None


def signature(path: str, info: os.stat_result) -> int:
    """Changes whenever the database may have: it covers the -wal and -journal files too."""
    parts = [info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    for side in ("-wal", "-journal"):
        try:
            other = os.lstat(path + side)
            parts += [other.st_size, other.st_mtime_ns, other.st_ctime_ns]
        except OSError:
            parts.append(0)
    return hash(tuple(parts)) & 0x3FFFFFFFFFFFFFFF


def uri(path: str, mode: str) -> str:
    return Path(path).absolute().as_uri() + f"?mode={mode}"


def plain(data: bytes) -> bytes:
    """The image without its counters, so that equal content is equal bytes."""
    head = bytearray(data[:100])
    for start, end in COUNTERS:
        head[start:end] = bytes(end - start)
    return bytes(head) + data[100:]


def alike(a: bytes, b: bytes) -> bool:
    """The same content, whatever the journal mode (bytes 18 and 19): a database in use keeps the mode it has."""
    return len(a) == len(b) and a[:18] == b[:18] and a[20:] == b[20:]


def at_rest(path: str) -> bytes | None:
    """The bytes of a WAL-mode database nobody has open (it has no -wal file), None when it is in use or changes."""
    before = os.stat(path)
    if any(os.path.exists(path + side) for side in SIDES):
        return None
    data = Path(path).read_bytes()
    after = os.stat(path)
    still = (before.st_mtime_ns, before.st_size, before.st_ino) == (after.st_mtime_ns, after.st_size, after.st_ino)
    return data if still and not os.path.exists(path + "-wal") else None


def image(path: str) -> bytes:
    """The committed content. Raises Locked, or sqlite3.DatabaseError when it is not a usable database."""
    with open(path, "rb") as handle:
        head = handle.read(20)
    if head[18:19] == bytes([WAL_VERSION]):
        # Opening one that is at rest would create its -wal and -shm files in the project.
        data = at_rest(path)
        if data is not None:
            return plain(data)
    conn = sqlite3.connect(uri(path, "ro"), uri=True, timeout=BUSY, isolation_level=None)
    try:
        return serialized(conn)
    finally:
        conn.close()


def serialized(conn: sqlite3.Connection) -> bytes:
    try:
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        return plain(conn.serialize())
    except sqlite3.OperationalError as error:
        raise Locked(str(error)) from error


def source_of(data: bytes) -> sqlite3.Connection:
    """The image as a database in memory, of at least two pages: a copy of a single page cannot be paused."""
    source = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    source.deserialize(data[:18] + b"\1\1" + data[20:])     # one in WAL mode cannot be opened in memory
    if source.execute("PRAGMA page_count").fetchone()[0] < 2:
        source.execute("CREATE TABLE undo_page(x)")
        source.execute("DROP TABLE undo_page")
    return source


def written(data: bytes) -> bytes:
    """What `image` gives after a Grip has put `data` in place, except for the journal mode."""
    source = source_of(data)
    try:
        return plain(source.serialize())
    finally:
        source.close()


class Grip:
    """Keeps writers out of a database from the moment its present content is read until `data` has replaced it, as one
    transaction that connected applications see on their next read. Without `commit` nothing is changed.

    While it is held, nothing in this process may open the file by itself: closing it would drop SQLite's locks."""

    def __init__(self, path: str, data: bytes) -> None:
        self.path = path
        self.source = source_of(data)
        self.expected = plain(self.source.serialize())
        self.reader = self.target = None
        self.held, self.answered = threading.Event(), threading.Event()
        self.go = self.done = False
        self.error: Exception | None = None
        self.deadline = time.monotonic() + BUSY
        self.thread = threading.Thread(target=self.copy, daemon=True)
        try:
            self.target = sqlite3.connect(uri(path, "rw"), uri=True, timeout=BUSY, isolation_level=None,
                                          check_same_thread=False)
            if self.wal():
                self.reader = sqlite3.connect(uri(path, "ro"), uri=True, timeout=BUSY, isolation_level=None)
                self.thread.start()
                self.held.wait()
                if self.error is not None:
                    raise self.error
            self.now = serialized(self.reader or self.target)
        except BaseException:
            self.close()
            raise

    def wal(self) -> bool:
        """In WAL mode only a transaction keeps writers out. In the other modes the connection can keep its lock."""
        try:
            if self.target.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
                return True
            self.target.execute("PRAGMA locking_mode = EXCLUSIVE").fetchone()
            self.target.execute("BEGIN EXCLUSIVE")
            self.target.execute("COMMIT")
            return False
        except sqlite3.OperationalError as error:
            raise Locked(str(error)) from error

    def copy(self) -> None:
        """Runs in its own thread: SQLite's copy takes the write lock with its first page and is paused there."""
        try:
            self.source.backup(self.target, pages=1, progress=self.pause)
            self.done = True
        except (sqlite3.Error, Locked) as error:
            self.error = error if isinstance(error, Locked) else Locked(str(error))
        finally:
            self.held.set()

    def pause(self, status: int, _remaining: int, _total: int) -> None:
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            # Python repeats the copy for as long as somebody holds the database, whatever the timeout says
            if time.monotonic() > self.deadline:
                raise Locked("database is locked")
        elif not self.held.is_set():
            self.held.set()
            self.answered.wait()
            if not self.go:
                raise Locked("given up")
            self.deadline = time.monotonic() + BUSY

    def commit(self) -> None:
        self.go = True
        self.answered.set()
        if self.reader is None:
            self.held.set()
            self.thread.start()
        self.thread.join()
        if not self.done:
            raise self.error or Locked("the copy did not end")
        if not alike(serialized(self.reader or self.target), self.expected):
            raise Locked("a program wrote to it at once")

    def close(self) -> None:
        self.answered.set()
        if self.thread.ident is not None:
            self.thread.join()
        for conn in (self.reader, self.target, self.source):
            if conn is not None:
                conn.close()


def names_of(pid: str) -> str:
    try:
        return Path(f"/proc/{pid}/comm").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return "process"


def openers(paths: set[str]) -> dict[str, list[str]] | None:
    """Which programs have each path open, also when the file was deleted since; None when this system cannot say.
    Programs of other users are not visible."""
    if sys.platform.startswith("linux"):
        found: dict[str, list[str]] = {}
        for pid in filter(str.isdigit, os.listdir("/proc")):
            if int(pid) == os.getpid():
                continue
            try:
                links = {os.readlink(f"/proc/{pid}/fd/{fd}") for fd in os.listdir(f"/proc/{pid}/fd")}
            except OSError:
                continue
            for link in links:
                path = link.removesuffix(" (deleted)")
                if path in paths:
                    found.setdefault(link, []).append(f"{names_of(pid)} ({pid})")
        return found
    if sys.platform == "darwin":
        there = [path for path in paths if os.path.exists(path)]
        if not there:
            return {}
        try:
            out = subprocess.run(["lsof", "-Fpcn", "--", *there], capture_output=True, text=True, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None
        found, who, pid = {}, "", ""
        for line in out.stdout.splitlines():
            if line[:1] == "p":
                pid = line[1:]
            elif line[:1] == "c":
                who = f"{line[1:]} ({pid})"
            elif line[:1] == "n" and line[1:] in paths and pid != str(os.getpid()):
                found.setdefault(line[1:], []).append(who)
        return found
    return None


def users(paths: list[str]) -> tuple[dict[str, list[str]] | None, dict[str, list[str]]]:
    """The programs that have each database open, or None when this system cannot say; and those that still have a
    deleted file open which had the same name."""
    found = openers({path + side for path in paths for side in ("", *SIDES)})
    if found is None:
        return None, {}
    here = {path: sorted({who for side in ("", *SIDES) for who in found.get(path + side, [])}) for path in paths}
    return here, {path: sorted(set(found.get(path + " (deleted)", []))) for path in paths}
