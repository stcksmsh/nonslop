"""What the Postgres and MySQL clients share: where a database is, how its errors look, reading from its socket, and
the form in which its content is kept.

A saved database is one entry. Its first piece is a manifest (JSON); the others are what the manifest points to by
position: `[first, last]` in the list of pieces.
"""
from __future__ import annotations

import json
import os
import socket
import struct
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from zlib import crc32

from undo_restore import RestoreError
from undo_store import CHUNK, Entry, Store, StoreError, pack, unpack

CONNECT_WAIT = 2.0
ANSWER_WAIT = 120.0
# Rows are cut into pieces where a row's checksum says so, not at fixed sizes: one changed row then changes one piece,
# and the rest of the table is not stored again.
PIECE_MIN = 32 << 10
PIECE_MARK = 0x3FF


@dataclass(frozen=True)
class Address:
    kind: str       # p Postgres, m MySQL or MariaDB
    host: str       # a name, an address, or the folder (Postgres) or file (MySQL) of a local socket
    port: int
    user: str
    database: str
    password: str = field(default="", repr=False, compare=False)

    @property
    def path(self) -> str:
        """The name under which the ledger knows it; never holds the password."""
        scheme = "postgres" if self.kind == "p" else "mysql"
        return f"db:{scheme}://{self.user}@{self.host}:{self.port}/{self.database}"

    @property
    def local(self) -> bool:
        return self.host.startswith(("/", "127.")) or self.host in ("localhost", "::1", "0.0.0.0")


class ServerError(RestoreError):
    """What the server, or the way to it, said. `code` is the server's own error code, or `connect`."""

    def __init__(self, text: str, code: str = "") -> None:
        super().__init__(text)
        self.code = code


class Stream:
    """A connected socket with a read buffer."""

    def __init__(self, address: Address, socket_file: str) -> None:
        try:
            if address.host.startswith("/"):
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.settimeout(CONNECT_WAIT)
                self.sock.connect(socket_file)
            else:
                self.sock = socket.create_connection((address.host, address.port), CONNECT_WAIT)
                self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except (OSError, AttributeError) as error:
            raise ServerError(f"cannot connect: {error}", "connect") from error
        self.sock.settimeout(ANSWER_WAIT)
        self.buffer = bytearray()
        self.at = 0

    def more(self) -> None:
        if self.at:
            del self.buffer[:self.at]
            self.at = 0
        try:
            data = self.sock.recv(1 << 18)
        except OSError as error:
            raise ServerError(f"connection lost: {error}", "connect") from error
        if not data:
            raise ServerError("the server closed the connection", "connect")
        self.buffer += data

    def take(self, size: int) -> bytes:
        while len(self.buffer) - self.at < size:
            self.more()
        data = bytes(self.buffer[self.at:self.at + size])
        self.at += size
        return data

    def send(self, data: bytes) -> None:
        try:
            self.sock.sendall(data)
        except OSError as error:
            raise ServerError(f"connection lost: {error}", "connect") from error

    def close(self) -> None:
        self.sock.close()


class Pieces:
    """Collects the pieces of one saved database. Runs in a thread of its own next to the keeper's."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.ids: list[int] = []
        self.size = 0
        self.generation = store.generation

    def keep(self, data: bytes) -> None:
        with self.store.lock:
            self.store.begin()  # a piece's place may only be committed after its bytes are flushed, which commit does
            self.ids.append(self.store.put_chunk(data))
        self.size += len(data)

    def add(self, data: bytes) -> list[int]:
        """Keeps one text; returns its place for the manifest."""
        first = len(self.ids)
        for at in range(0, len(data), CHUNK):
            self.keep(data[at:at + CHUNK])
        return [first, len(self.ids)]

    def add_rows(self, batches: Iterable[list[bytes]]) -> tuple[list[int], list[int]]:
        """Keeps the rows of one table; returns their place, and count and checksum, which do not depend on order."""
        first, count, total = len(self.ids), 0, 0
        waiting: list[bytes] = []
        size = 0
        for rows in batches:
            count += len(rows)
            for row in rows:
                check = crc32(row)
                total += check
                waiting.append(row)
                size += len(row)
                if size >= CHUNK or (size >= PIECE_MIN and not check & PIECE_MARK):
                    self.add(b"".join(waiting))
                    waiting, size = [], 0
        if waiting:
            self.add(b"".join(waiting))
        return [first, len(self.ids)], [count, total]

    def close(self, manifest: dict) -> bytes:
        data = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        if self.generation != self.store.generation:
            raise StoreError("a write to the store failed while the database was being copied")
        body, self.ids = self.ids, []
        self.add(struct.pack("<I", len(data)) + data)  # its length says how many pieces are the manifest's own
        return pack([*self.ids, *body])


class Saved:
    """Reads a saved database back."""

    def __init__(self, store: Store, entry: Entry) -> None:
        self.store = store
        ids = unpack(entry.content)
        data, used = store.chunk(ids[0]), 1
        length = struct.unpack_from("<I", data)[0] + 4
        while len(data) < length:
            data += store.chunk(ids[used])
            used += 1
        self.manifest: dict = json.loads(data[4:length])
        self.ids = ids[used:]

    def blocks(self, place: list[int] | None) -> Iterator[bytes]:
        for chunk_id in self.key(place):
            yield self.store.chunk(chunk_id)

    def text(self, place: list[int] | None) -> str:
        return b"".join(self.blocks(place)).decode("utf-8", "surrogateescape")

    def key(self, place: list[int] | None) -> tuple[int, ...]:
        """Equal for equal content, because every piece is stored once."""
        return tuple(self.ids[place[0]:place[1]]) if place else ()

    def texts(self) -> list[tuple[int, ...]]:
        return [self.key(place) for place in self.manifest["texts"]]

    def alike(self, other: Saved) -> bool:
        """Equal but for the order of the rows, which putting rows back can change."""
        def essence(saved: Saved) -> list:
            rest = {key: value for key, value in saved.manifest.items() if key not in ("tables", "texts")}
            tables = [{key: value for key, value in table.items() if key != "place"}
                      for table in saved.manifest["tables"]]
            return [rest, saved.texts(), tables]
        return essence(self) == essence(other)


class Grip:
    """Keeps writers away from one database while an undo runs. What `prepare` does stays invisible until `commit`."""

    def __init__(self) -> None:
        self.notes: list[str] = []

    def prepare(self, now: Entry | None, then: Entry | None) -> None:
        raise NotImplementedError

    def commit(self) -> None:
        raise NotImplementedError

    def revert(self) -> None:
        """Back to before, also after `commit`. Doing it twice does no harm."""
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


def find_program(name: str, folders: Iterable[str] = ()) -> str:
    for folder in [*os.environ.get("PATH", "").split(os.pathsep), *folders]:
        for suffix in ("", ".exe"):
            path = os.path.join(folder, name + suffix)
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
    return ""
