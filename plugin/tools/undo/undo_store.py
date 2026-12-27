"""The undo ledger: file contents, the state of every watched path, and what changed when.

`ledger.db` holds the tables, `data/*.seg` the contents in pieces of at most 1 MiB, each kept once and found by its
SHA-256. The current state of a path is in `files`. A point is a moment; `changes` says what each path was before and
after it, so the state at an older point is the current one with the later changes taken back.
Everything is readable by the owner only: contents include files such as .env.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import struct
import threading
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

CHUNK = 1 << 20
SEGMENT = 64 << 20
ABSENT = 0

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS chunks(id INTEGER PRIMARY KEY, hash BLOB NOT NULL UNIQUE, seg INTEGER NOT NULL,
    off INTEGER NOT NULL, len INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS entries(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, mode INTEGER NOT NULL,
    uid INTEGER NOT NULL, gid INTEGER NOT NULL, size INTEGER NOT NULL, mtime INTEGER NOT NULL, link TEXT NOT NULL,
    xattr BLOB NOT NULL, content BLOB NOT NULL, flaw TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS files(path BLOB PRIMARY KEY, entry INTEGER NOT NULL, ino INTEGER NOT NULL,
    ctime INTEGER NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS points(id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS changes(point INTEGER NOT NULL, path BLOB NOT NULL, old INTEGER NOT NULL,
    new INTEGER NOT NULL, who TEXT NOT NULL, PRIMARY KEY(point, path)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS steps(id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL, lane TEXT NOT NULL,
    tool TEXT NOT NULL, use_id TEXT NOT NULL, summary TEXT NOT NULL, target TEXT NOT NULL, started REAL NOT NULL,
    ended REAL, before INTEGER NOT NULL, after INTEGER, state TEXT NOT NULL, note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS holds(id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, key TEXT NOT NULL,
    request TEXT NOT NULL, reason TEXT NOT NULL, state TEXT NOT NULL, decided REAL);
"""


class StoreError(Exception):
    """The store cannot be read or written; the text says why in plain words."""


class Entry(NamedTuple):
    """What one path is: kind f file, d directory, l symlink, q SQLite database, p Postgres, m MySQL."""
    id: int
    kind: str
    mode: int
    uid: int
    gid: int
    size: int
    mtime: int
    link: str       # `dev:ino` of a file with more than one name, else empty
    xattr: bytes
    content: bytes  # packed chunk ids, or the target of a symlink
    flaw: str       # why the content is not here: big, unreadable, waiting; empty when it is

    def same(self, other: Entry | None) -> bool:
        """Equal in everything but times and the number of names."""
        return other is not None and self[1:5] == other[1:5] and self.xattr == other.xattr \
            and self.content == other.content and self.flaw == other.flaw \
            and (self.kind not in "fq" or self.size == other.size) and (not self.flaw or self.mtime == other.mtime)


class Step(NamedTuple):
    id: int
    session: str
    lane: str
    tool: str
    use_id: str
    summary: str
    target: str
    started: float
    ended: float | None
    before: int
    after: int | None
    state: str      # open, done, stopped (never reported back), background
    note: str


class Change(NamedTuple):
    point: int
    path: str
    old: int
    new: int
    who: str


def pack(ids: Iterable[int]) -> bytes:
    ids = list(ids)
    return struct.pack(f"<{len(ids)}q", *ids)


def unpack(content: bytes) -> tuple[int, ...]:
    return struct.unpack(f"<{len(content) // 8}q", content)


class Store:
    """One writer process. Background threads may add contents, so every method that touches the tables locks."""

    def __init__(self, directory: str, writable: bool = True) -> None:
        self.directory = directory
        self.data = os.path.join(directory, "data")
        self.lock = threading.RLock()
        self.entries: dict[int, Entry] = {}
        self.segment = 0
        self.writer = -1               # the open segment's file descriptor
        self.offset = 0
        self.waiting: list[bytes] = []  # pieces of the open segment that are not written yet
        self.waiting_size = 0
        self.readers: dict[int, int] = {}
        self.unsynced: set[int] = set()     # segments a power cut could still take
        self.generation = 0                 # goes up when ids handed out before may be gone
        os.makedirs(self.data, mode=0o700, exist_ok=True)
        path = os.path.join(directory, "ledger.db")
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=10)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA cache_size=-65536")
        if writable:
            self.db.executescript(SCHEMA)
            if os.name != "nt":
                os.chmod(path, 0o600)

    # transactions

    def begin(self) -> None:
        with self.lock:
            if not self.db.in_transaction:
                self.db.execute("BEGIN")

    def commit(self) -> None:
        with self.lock:
            self.flush()
            if self.db.in_transaction:
                self.db.execute("COMMIT")

    def commit_to_disk(self) -> None:
        """As commit, and all of it survives a power cut: an undo is about to rely on it."""
        with self.lock:
            self.flush()
            for number in self.unsynced:
                if os.path.exists(self.segment_path(number)):
                    fd = os.open(self.segment_path(number), os.O_RDWR | getattr(os, "O_BINARY", 0))
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
            self.unsynced = {self.segment} if self.writer >= 0 else set()
            self.commit()
            self.db.execute("PRAGMA synchronous=FULL")
            self.begin()
            self.set("synced", str(time.time()))    # syncs the log, and with it every commit before
            self.commit()
            self.db.execute("PRAGMA synchronous=NORMAL")

    def rollback(self) -> None:
        """After a failed write. The open segment may end in half a piece, so a new one is started."""
        with self.lock:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            self.drop_writer()
            self.entries.clear()
            self.generation += 1

    def drop_writer(self) -> None:
        self.waiting, self.waiting_size = [], 0
        if self.writer >= 0:
            os.close(self.writer)
            self.writer = -1

    # contents

    def segment_path(self, number: int) -> str:
        return os.path.join(self.data, f"{number:06d}.seg")

    def next_segment(self) -> None:
        self.flush()
        self.drop_writer()
        numbers = [int(name[:-4]) for name in os.listdir(self.data) if name.endswith(".seg")]
        self.segment = max(numbers, default=0) + 1
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        self.writer = os.open(self.segment_path(self.segment), flags, 0o600)
        self.unsynced.add(self.segment)
        self.offset = 0

    def flush(self) -> None:
        if self.waiting:
            view = memoryview(b"".join(self.waiting))
            self.waiting, self.waiting_size = [], 0
            while view:
                view = view[os.write(self.writer, view):]

    def append(self, data: bytes) -> tuple[int, int]:
        """Adds one piece to the open segment; returns where it stands."""
        if self.writer < 0 or self.offset >= SEGMENT:
            self.next_segment()
        place = (self.segment, self.offset)
        self.waiting.append(data)
        self.waiting_size += len(data)
        self.offset += len(data)
        if self.waiting_size >= 4 * CHUNK:
            self.flush()
        return place

    def put_chunk(self, data: bytes) -> int:
        digest = hashlib.sha256(data).digest()
        with self.lock:
            row = self.db.execute("SELECT id FROM chunks WHERE hash=?", (digest,)).fetchone()
            if row:
                return row[0]
            return self.db.execute("INSERT INTO chunks(hash,seg,off,len) VALUES(?,?,?,?)",
                                   (digest, *self.append(data), len(data))).lastrowid

    def put(self, data: bytes) -> bytes:
        """Keeps `data`; returns the packed chunk ids that lead back to it."""
        view = memoryview(data)
        return pack(self.put_chunk(bytes(view[i:i + CHUNK])) for i in range(0, len(data), CHUNK))

    def chunk(self, chunk_id: int) -> bytes:
        with self.lock:
            self.flush()
            row = self.db.execute("SELECT hash,seg,off,len FROM chunks WHERE id=?", (chunk_id,)).fetchone()
            if row is None:
                raise StoreError(f"piece {chunk_id} of a saved file is missing from the store")
            digest, segment, offset, length = row
            fd = self.readers.get(segment)
            if fd is None:
                try:
                    fd = os.open(self.segment_path(segment), os.O_RDONLY | getattr(os, "O_BINARY", 0))
                except OSError as error:
                    raise StoreError(f"cannot read the store: {error}") from error
                self.readers[segment] = fd
            if hasattr(os, "pread"):
                data = os.pread(fd, length, offset)
            else:
                os.lseek(fd, offset, os.SEEK_SET)
                data = os.read(fd, length)
        if len(data) != length or hashlib.sha256(data).digest() != digest:
            raise StoreError(f"piece {chunk_id} of a saved file is damaged in the store")
        return data

    def pieces(self, content: bytes) -> Iterator[bytes]:
        for chunk_id in unpack(content):
            yield self.chunk(chunk_id)

    def read(self, entry: Entry) -> bytes:
        return b"".join(self.pieces(entry.content))

    # entries

    def add_entry(self, kind: str, mode: int, uid: int, gid: int, size: int, mtime: int, link: str = "",
                  xattr: bytes = b"", content: bytes = b"", flaw: str = "") -> Entry:
        with self.lock:
            fields = (kind, mode, uid, gid, size, mtime, link, xattr, content, flaw)
            cursor = self.db.execute("INSERT INTO entries(kind,mode,uid,gid,size,mtime,link,xattr,content,flaw)"
                                     " VALUES(?,?,?,?,?,?,?,?,?,?)", fields)
            entry = Entry(cursor.lastrowid, *fields)
            self.entries[entry.id] = entry
            return entry

    def finish(self, entry_id: int, entry: Entry) -> Entry:
        """Completes an entry whose content was still to be read: history that names it now leads to the content."""
        with self.lock:
            self.db.execute("UPDATE entries SET kind=?,size=?,mtime=?,content=?,flaw=? WHERE id=?",
                            (entry.kind, entry.size, entry.mtime, entry.content, entry.flaw, entry_id))
            found = self.entries[entry_id] = entry._replace(id=entry_id)
            return found

    def entry(self, entry_id: int) -> Entry | None:
        if entry_id == ABSENT:
            return None
        with self.lock:
            found = self.entries.get(entry_id)
            if found is None:
                row = self.db.execute("SELECT * FROM entries WHERE id=?", (entry_id,)).fetchone()
                if row is None:
                    raise StoreError(f"entry {entry_id} is missing from the ledger")
                found = Entry(*row)
            return found

    # the current state

    def load_files(self) -> dict[str, tuple[Entry, int, int]]:
        with self.lock:
            rows = self.db.execute("SELECT f.path,f.ino,f.ctime,e.* FROM files f JOIN entries e ON e.id=f.entry")
            found = {}
            for path, ino, ctime, *fields in rows:
                entry = Entry(*fields)
                self.entries[entry.id] = entry
                found[os.fsdecode(path)] = (entry, ino, ctime)
            return found

    def save_files(self, rows: list[tuple[str, Entry | None, int, int]]) -> None:
        with self.lock:
            self.db.executemany("DELETE FROM files WHERE path=?",
                                [(os.fsencode(path),) for path, entry, _, _ in rows if entry is None])
            self.db.executemany("INSERT OR REPLACE INTO files VALUES(?,?,?,?)",
                                [(os.fsencode(path), entry.id, ino, ctime)
                                 for path, entry, ino, ctime in rows if entry is not None])

    # history

    def last_point(self) -> int:
        row = self.db.execute("SELECT seq FROM sqlite_sequence WHERE name='points'").fetchone()
        return row[0] if row else 0

    def add_point(self, changes: list[tuple[str, int, int, str]]) -> int:
        with self.lock:
            point = self.db.execute("INSERT INTO points(at) VALUES(?)", (time.time(),)).lastrowid
            self.db.executemany("INSERT INTO changes VALUES(?,?,?,?,?)",
                                [(point, os.fsencode(path), old, new, who) for path, old, new, who in changes])
            return point

    def changes_after(self, point: int, until: int | None = None) -> list[Change]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM changes WHERE point>? AND point<=? ORDER BY point",
                                   (point, until if until is not None else 1 << 62)).fetchall()
        return [Change(p, os.fsdecode(path), old, new, who) for p, path, old, new, who in rows]

    def add_step(self, session: str, lane: str, tool: str, use_id: str, summary: str, target: str, before: int,
                 state: str = "open") -> int:
        with self.lock:
            return self.db.execute(
                "INSERT INTO steps(session,lane,tool,use_id,summary,target,started,before,state)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (session, lane, tool, use_id, summary, target, time.time(), before, state)).lastrowid

    def close_step(self, step_id: int, after: int, state: str) -> None:
        with self.lock:
            self.db.execute("UPDATE steps SET ended=?,after=?,state=? WHERE id=?", (time.time(), after, state, step_id))

    def note_step(self, step_id: int, note: str) -> None:
        with self.lock:
            self.db.execute("UPDATE steps SET note=CASE WHEN note='' THEN ? ELSE note||'; '||? END WHERE id=?",
                            (note, note, step_id))

    def steps(self, where: str = "1", args: tuple = ()) -> list[Step]:
        with self.lock:
            return [Step(*row) for row in self.db.execute(f"SELECT * FROM steps WHERE {where} ORDER BY id", args)]

    def step(self, step_id: int) -> Step | None:
        found = self.steps("id=?", (step_id,))
        return found[0] if found else None

    # settings

    def get(self, key: str, default: str = "") -> str:
        with self.lock:
            row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set(self, key: str, value: str) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, value))

    # size and cleanup

    def size(self) -> int:
        with self.lock:
            self.flush()
        total = 0
        for folder in (self.directory, self.data):
            for item in os.scandir(folder):
                try:
                    if item.is_file(follow_symlinks=False):
                        total += item.stat(follow_symlinks=False).st_size
                except FileNotFoundError:
                    continue
        return total

    def forget_until(self, point: int) -> int:
        """Drops the steps that start before `point`, and the history only they need; returns how many went."""
        with self.lock:
            dropped = self.db.execute("DELETE FROM steps WHERE before<? AND state<>'open'", (point,)).rowcount
            self.db.execute("DELETE FROM changes WHERE point<=?", (point,))
            self.db.execute("DELETE FROM points WHERE id<=?", (point,))
            return dropped

    def sweep(self) -> int:
        """Removes entries and contents that nothing leads to; returns the bytes that are free inside segments."""
        with self.lock:
            self.db.execute("DELETE FROM entries WHERE id NOT IN (SELECT entry FROM files"
                            " UNION SELECT old FROM changes UNION SELECT new FROM changes)")
            used: set[int] = set()
            for (content,) in self.db.execute("SELECT content FROM entries WHERE kind<>'l'"):
                used.update(unpack(content))
            gone = [(row[0],) for row in self.db.execute("SELECT id FROM chunks") if row[0] not in used]
            self.db.executemany("DELETE FROM chunks WHERE id=?", gone)
            self.entries.clear()
            live = dict(self.db.execute("SELECT seg,SUM(len) FROM chunks GROUP BY seg").fetchall())
        return sum(max(0, size - live.get(number, 0)) for number, size in self.segments().items())

    def segments(self) -> dict[int, int]:
        with self.lock:
            self.flush()
        return {int(item.name[:-4]): item.stat().st_size for item in os.scandir(self.data) if item.name.endswith(".seg")}

    def compact_one(self, share: float = 0.5) -> bool:
        """Rewrites the segment with the most waste when at least `share` of it is waste; False when none is."""
        with self.lock:
            live = dict(self.db.execute("SELECT seg,SUM(len) FROM chunks GROUP BY seg").fetchall())
            sizes = self.segments()
            waste = {n: size - live.get(n, 0) for n, size in sizes.items() if size}
            number = max(waste, key=lambda n: waste[n] / sizes[n], default=None)
            if number is None or waste[number] < share * sizes[number]:
                return False
            rows = self.db.execute("SELECT id FROM chunks WHERE seg=? ORDER BY off", (number,)).fetchall()
            if self.writer < 0 or number == self.segment or self.offset + live.get(number, 0) > SEGMENT:
                self.next_segment()  # so that the one fsync below covers every piece moved
            self.begin()
            for (chunk_id,) in rows:
                self.db.execute("UPDATE chunks SET seg=?,off=? WHERE id=?",
                                (*self.append(self.chunk(chunk_id)), chunk_id))
            self.flush()
            if rows:
                os.fsync(self.writer)  # the old copy goes next: the new one must survive a power cut
            self.commit()
            self.db.execute("PRAGMA wal_checkpoint(FULL)")
            fd = self.readers.pop(number, None)
            if fd is not None:
                os.close(fd)
            Path(self.segment_path(number)).unlink(missing_ok=True)
            return True

    def shrink(self) -> None:
        with self.lock:
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def close(self) -> None:
        with self.lock:
            self.commit()
            self.drop_writer()
            for fd in self.readers.values():
                os.close(fd)
            self.readers.clear()
            self.db.close()
