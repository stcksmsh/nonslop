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
import time
from pathlib import Path

HEADER = b"SQLite format 3\0"
SIDES = ("-wal", "-shm", "-journal")
WAL_VERSION = 2
BUSY = 2.0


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
            return data
    conn = sqlite3.connect(uri(path, "ro"), uri=True, timeout=BUSY, isolation_level=None)
    try:
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        return conn.serialize()
    except sqlite3.OperationalError as error:
        raise Locked(str(error)) from error
    finally:
        conn.close()


def write_live(path: str, data_path: str) -> None:
    """Replaces the content of the database at `path` with the database file `data_path`, as one transaction that
    connected applications see on their next read."""
    source = sqlite3.connect(uri(data_path, "ro") + "&immutable=1", uri=True)
    target = sqlite3.connect(uri(path, "rw"), uri=True, timeout=BUSY, isolation_level=None)
    deadline = time.monotonic() + BUSY

    def give_up(status: int, _remaining: int, _total: int) -> None:
        # Python repeats the copy for as long as somebody holds the database, whatever the timeout says
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and time.monotonic() > deadline:
            raise Locked("database is locked")

    try:
        source.backup(target, progress=give_up)
        target.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlite3.OperationalError as error:
        raise Locked(str(error)) from error
    finally:
        target.close()
        source.close()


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
