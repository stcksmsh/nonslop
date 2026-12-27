"""What the Postgres and MySQL clients share: where a database is, how its errors look, reading from its socket, and
the form in which its content is kept.

A saved database is one entry. Its first piece is a manifest (JSON); the others are what the manifest points to by
position: `[first, last]` in the list of pieces.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import struct
import subprocess
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from zlib import crc32

from undo_restore import RestoreError
from undo_store import CHUNK, Entry, Store, StoreError, pack, unpack

CONNECT_WAIT = 2.0
TUNNEL = "tunnel"
ANSWER_WAIT = 120.0
# Rows are cut into pieces where a row's checksum says so, not at fixed sizes: one changed row then changes one piece,
# and the rest of the table is not stored again.
PIECE_MIN = 32 << 10
PIECE_MARK = 0x3FF
# Programs that make a server on another computer look as if it ran here.
TUNNELS = re.compile(r"(auto)?ssh$|plink|kubectl|cloud[-_]sql|session-manag|socat|stunnel|chisel|cloudflared|tsh$|teleport"
                     r"|boundary|flyctl|fly$|railway|heroku|pscale", re.IGNORECASE)
BEHIND: dict[str, str] = {}     # listening socket -> the program that has it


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
        return self.host.startswith("/") or this_computer(self.host)


def this_computer(host: str) -> bool:
    """Whether a host is this computer itself. A name decides nothing: 127.db.example.com is somebody's server."""
    host = host.strip("[]").rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    address = getattr(address, "ipv4_mapped", None) or address
    return address.is_loopback or address.is_unspecified


def listening(port: int) -> str:
    """The inode of the socket that listens on this port, on Linux."""
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table, encoding="ascii") as handle:
                for line in handle:
                    parts = line.split()
                    if parts[3] == "0A" and parts[1].endswith(f":{port:04X}"):
                        return parts[9]
        except (OSError, IndexError):
            continue
    return ""


def listener(port: int) -> str:
    """The program behind a port, when it is one of this user's; those of others cannot be looked into."""
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["lsof", "-nP", "-Fc", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True,
                                 timeout=5, check=False).stdout
        except (OSError, subprocess.SubprocessError):
            return ""
        return next((line[1:] for line in out.splitlines() if line.startswith("c")), "")
    inode = listening(port)
    if not inode:
        return ""
    if inode not in BEHIND:
        BEHIND[inode] = ""
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                if any(os.readlink(f"/proc/{pid}/fd/{fd}") == f"socket:[{inode}]" for fd in os.listdir(f"/proc/{pid}/fd")):
                    with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as handle:
                        BEHIND[inode] = handle.read().strip()
                    break
            except OSError:
                continue
    return BEHIND[inode]


class ServerError(RestoreError):
    """What the server, or the way to it, said. `code` is the server's own error code, or `connect`."""

    def __init__(self, text: str, code: str = "") -> None:
        super().__init__(text)
        self.code = code


class Stream:
    """A connected socket with a read buffer."""

    def __init__(self, address: Address, socket_file: str) -> None:
        behind = "" if address.host.startswith("/") else listener(address.port)
        if TUNNELS.match(behind):
            raise ServerError(f"port {address.port} is a way to another computer ({behind}), so this database is left"
                              " alone", TUNNEL)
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


def tally(batches: Iterable[list[bytes]]) -> list[int]:
    """Count and checksum of rows, the same as `Pieces.add_rows` gives them."""
    count = total = 0
    for rows in batches:
        count += len(rows)
        total += sum(map(crc32, rows))
    return [count, total]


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

    def alike(self, other: Saved, counters: bool = True) -> bool:
        """Equal but for the order of the rows, which putting rows back can change. Without `counters` the numbers that
        new rows will get do not matter: they never go back, and a program can take one without writing a row."""
        def essence(saved: Saved) -> list:
            left_out = ("tables", "texts") if counters else ("tables", "texts", "sequences")
            rest = {key: value for key, value in saved.manifest.items() if key not in left_out}
            tables = [{key: value for key, value in table.items() if key != "place" and (counters or key != "next")}
                      for table in saved.manifest["tables"]]
            return [rest, saved.texts(), tables]
        return essence(self) == essence(other)

    def parts(self, database: str) -> set[str]:
        """What somebody would miss if it were gone: the rows of each table that has some, and each definition."""
        tables = self.manifest["tables"]
        found = {json.dumps([table.get("schema"), table["name"], table["check"]]) for table in tables if table["check"][0]}
        found |= {json.dumps(item, sort_keys=True).replace(f"`{database}`.", "") for item in [
            *self.manifest.get("shape", ()), *self.manifest.get("objects", ()),
            *([table["name"], table["sql"]] for table in tables if "sql" in table)]}
        return found | {repr(self.key(place)) for place in self.manifest["texts"] if "CREATE " in self.text(place)}

    def changed(self, **values: object) -> bytes:
        """The content of an entry that is this one but for some facts in its manifest."""
        pieces = Pieces(self.store)
        pieces.ids = list(self.ids)
        return pieces.close({**self.manifest, **values})


class Grip:
    """Keeps writers away from one database while an undo runs. What `prepare` does stays invisible until `commit`."""

    def __init__(self) -> None:
        self.notes: list[str] = []
        self.result: Entry | None = None    # what the database holds once this is committed
        self.visible = False                # others can see something of the change

    def prepare(self, now: Entry | None, then: Entry | None) -> None:
        raise NotImplementedError

    def commit(self) -> None:
        raise NotImplementedError

    def revert(self) -> None:
        """Drops what is not committed and lets go. What `visible` says is out already is not touched here: programs may
        have written since."""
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
