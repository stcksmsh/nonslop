"""MySQL and MariaDB: a consistent copy of one database while applications use it, and the way back.

The copy is taken in one read-only transaction over the wire protocol, so no client program is needed. While an undo
runs, LOCK TABLES keeps writers and readers out. When only rows differ, everything happens in one transaction. MySQL
commits each change of a definition by itself, so tables that were dropped or altered are made anew after that, one
after the other; if one of those steps fails, the state from before the undo is put back from its saved copy, unless
a program has written something since: then the database stays as it is and that copy is named.
"""
from __future__ import annotations

import base64
import hashlib
import re
import secrets
import struct
import time
from collections.abc import Iterable, Iterator

from undo_store import Entry, Store
from undo_wire import Address, Grip, Pieces, Saved, ServerError, Stream, tally

LOCK_WAIT = 3
CAPABILITIES = 0x1 | 0x200 | 0x2000 | 0x8000 | 0x80000  # long passwords, protocol 4.1, transactions, auth plugins
UTF8MB4 = 45
PACKET = 0xFFFFFF
STATEMENT = 4 << 20
NO_DATABASE = "1049"
LOCK_TIMEOUT = "1205"
CHANGED_MEANWHILE = ("1412", "1146", "1051")    # a table altered or dropped between the list and the first read
NOTHING_TO_SHOW = ("1146", "1054", "1305", "1356")  # a view reads a table, column or function that is not there
SETTINGS = ("SET NAMES utf8mb4", "SET SESSION sql_mode='NO_AUTO_VALUE_ON_ZERO,STRICT_ALL_TABLES,ALLOW_INVALID_DATES'",
            "SET SESSION time_zone='+00:00'", "SET SESSION foreign_key_checks=0",
            "SET SESSION wait_timeout=28800", f"SET SESSION lock_wait_timeout={LOCK_WAIT}",
            f"SET SESSION innodb_lock_wait_timeout={LOCK_WAIT}")
NUMBERS = ("tinyint", "smallint", "mediumint", "int", "bigint", "decimal", "double", "year", "float")
BYTES = ("binary", "varbinary", "tinyblob", "blob", "mediumblob", "longblob", "bit", "vector", "geometry", "point",
         "linestring", "polygon", "multipoint", "multilinestring", "multipolygon", "geometrycollection",
         "geomcollection")
# Everything InnoDB commits moves the end of its log. The name of that number differs between servers; the last one,
# a count of writes to the log, exists in all of them.
LOG_MARKS = ("Innodb_redo_log_current_lsn", "Innodb_lsn_current", "Innodb_log_write_requests")
# MariaDB and old MySQL keep routines, triggers and events outside InnoDB, so statements that make or drop things are counted too.
DEFINING = re.compile(r"Com_(create|drop|alter|rename)_(?!temporary)")
COUNTER = re.compile(r"^(\) ENGINE=\S+) AUTO_INCREMENT=(\d+)", re.MULTILINE)
KINDS = ("FUNCTION", "PROCEDURE", "TRIGGER", "EVENT", "VIEW")   # in the order in which they can be made
EMPTY: dict = {"tables": [], "objects": []}


def ident(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def quote(value: bytes) -> bytes:
    """A string literal without raw line ends: a line end always separates two rows."""
    for raw, escaped in ((b"\\", b"\\\\"), (b"'", b"\\'"), (b"\0", b"\\0"), (b"\n", b"\\n"), (b"\r", b"\\r"),
                         (b"\x1a", b"\\Z")):
        value = value.replace(raw, escaped)
    return b"'" + value + b"'"


def literal(text: str) -> str:
    return quote(text.encode()).decode()


def number(data: bytes, at: int) -> tuple[int | None, int]:
    """A length-encoded number; None is NULL."""
    first = data[at]
    if first < 0xFB:
        return first, at + 1
    if first == 0xFB:
        return None, at + 1
    width = {0xFC: 2, 0xFD: 3, 0xFE: 8}[first]
    return int.from_bytes(data[at + 1:at + 1 + width], "little"), at + 1 + width


def mix(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b, strict=True))


def seal(password: bytes, nonce: bytes, pem: bytes) -> bytes:
    """The password for a server that has not seen it yet, encrypted with the server's RSA key (OAEP, SHA-1)."""
    der = base64.b64decode(b"".join(line for line in pem.splitlines() if not line.startswith(b"-----")))
    numbers = []
    at = der.index(b"\x03\x82") + 5     # the bit string that holds the modulus and the exponent
    at += 4                             # its SEQUENCE header
    while len(numbers) < 2:
        size, at = der[at + 1], at + 2
        if size & 0x80:
            size, at = int.from_bytes(der[at:at + (size & 0x7F)], "big"), at + (size & 0x7F)
        numbers.append(int.from_bytes(der[at:at + size], "big"))
        at += size
    modulus, exponent = numbers
    length = (modulus.bit_length() + 7) // 8

    def mask(start: bytes, size: int) -> bytes:
        blocks = (hashlib.sha1(start + count.to_bytes(4, "big"), usedforsecurity=False).digest()
                  for count in range(size // 20 + 1))
        return b"".join(blocks)[:size]

    clear = bytes(char ^ nonce[index % len(nonce)] for index, char in enumerate(password + b"\0"))
    empty = hashlib.sha1(b"", usedforsecurity=False).digest()
    block = empty + bytes(length - len(clear) - 42) + b"\x01" + clear
    seed = secrets.token_bytes(20)
    block = mix(block, mask(seed, len(block)))
    seed = mix(seed, mask(block, 20))
    return pow(int.from_bytes(b"\0" + seed + block, "big"), exponent, modulus).to_bytes(length, "big")


class Connection:
    def __init__(self, address: Address, database: str = "") -> None:
        self.stream = Stream(address, address.host)
        self.order = 0
        try:
            self.log_in(address)
            for setting in SETTINGS:
                self.run(setting)
            if database:
                self.run(f"USE {ident(database)}")
        except BaseException:
            self.close()
            raise

    def packet(self) -> bytes:
        data = b""
        while True:
            head = self.stream.take(4)
            size, self.order = int.from_bytes(head[:3], "little"), (head[3] + 1) & 0xFF
            data += self.stream.take(size)
            if size < PACKET:
                return data

    def send(self, data: bytes) -> None:
        for at in range(0, len(data) + 1, PACKET):
            part = data[at:at + PACKET]
            self.stream.send(len(part).to_bytes(3, "little") + bytes([self.order]) + part)
            self.order = (self.order + 1) & 0xFF

    @staticmethod
    def error(body: bytes) -> ServerError:
        code = struct.unpack_from("<H", body, 1)[0]
        return ServerError(body[9 if body[3:4] == b"#" else 3:].decode("utf-8", "replace"), str(code))

    def log_in(self, address: Address) -> None:
        hello = self.packet()
        if hello[:1] == b"\xff":
            raise self.error(hello)
        at = hello.index(b"\0", 1) + 5
        nonce = hello[at:at + 8]
        rest = at + 8 + 1 + 2 + 1 + 2 + 2 + 1 + 10
        nonce = (nonce + hello[rest:rest + 12])[:20]
        plugin = hello[rest + 13:].split(b"\0")[0] or b"mysql_native_password"
        reply = self.prove(plugin, address.password.encode(), nonce)
        self.send(struct.pack("<IIB23x", CAPABILITIES, 1 << 30, UTF8MB4) + address.user.encode() + b"\0"
                  + bytes([len(reply)]) + reply + plugin + b"\0")
        while True:
            body = self.packet()
            if body[:1] == b"\xff":
                raise self.error(body)
            if body[:1] == b"\0":
                return
            if body[:1] == b"\xfe":
                plugin, _, nonce = body[1:].partition(b"\0")
                nonce = nonce[:20]
                self.send(self.prove(plugin, address.password.encode(), nonce))
            elif body == b"\x01\x04":   # the server wants the password itself
                if address.host.startswith("/"):
                    self.send(address.password.encode() + b"\0")
                else:
                    self.send(b"\x02")
                    self.send(seal(address.password.encode(), nonce, self.packet()[1:]))

    @staticmethod
    def prove(plugin: bytes, password: bytes, nonce: bytes) -> bytes:
        if plugin in (b"auth_socket", b"unix_socket") or not password:
            return b""
        if plugin == b"mysql_native_password":
            def digest(data: bytes) -> bytes:
                return hashlib.sha1(data, usedforsecurity=False).digest()
            return mix(digest(password), digest(nonce + digest(digest(password))))
        if plugin == b"caching_sha2_password":
            once = hashlib.sha256(password).digest()
            return mix(once, hashlib.sha256(hashlib.sha256(once).digest() + nonce).digest())
        raise ServerError(f"the login method {plugin.decode('ascii', 'replace')} is not supported")

    def ask(self, sql: str | bytes) -> int:
        """Sends a statement; returns how many columns its answer has."""
        self.order = 0
        self.send(b"\x03" + (sql.encode("utf-8", "surrogateescape") if isinstance(sql, str) else sql))
        body = self.packet()
        if body[:1] == b"\xff":
            raise self.error(body)
        count = number(body, 0)[0] or 0
        for _ in range(count + 1 if count else 0):  # what the columns are is known already
            self.packet()
        return count

    def rows(self, sql: str) -> Iterator[list[bytes | None]]:
        count = self.ask(sql)
        while count:
            body = self.packet()
            if body[:1] == b"\xff":
                raise self.error(body)
            if body[:1] == b"\xfe" and len(body) < 9:
                return
            row, at = [], 0
            for _ in range(count):
                size, at = number(body, at)
                row.append(None if size is None else body[at:at + size])
                at += size or 0
            yield row

    def run(self, sql: str | bytes) -> list[tuple[str, ...]]:
        if isinstance(sql, bytes):
            self.ask(sql)
            return []
        return [tuple("" if value is None else value.decode("utf-8", "surrogateescape") for value in row)
                for row in self.rows(sql)]

    def close(self) -> None:
        self.stream.close()


# reading

def definitions(db: Connection, name: str) -> dict:
    """Everything of the database but the rows. Reads what is there now, also inside a transaction."""
    schema = literal(name)
    made = db.run("SELECT DEFAULT_CHARACTER_SET_NAME, DEFAULT_COLLATION_NAME FROM information_schema.SCHEMATA"
                  f" WHERE SCHEMA_NAME={schema}")
    if not made:
        raise ServerError(f"Unknown database '{name}'", NO_DATABASE)
    found: dict = {"made": list(made[0]), "tables": [], "objects": [], "texts": []}
    listed = db.run("SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES"
                    f" WHERE TABLE_SCHEMA={schema} ORDER BY TABLE_NAME")
    objects = [("VIEW", table) for table, kind in listed if kind == "VIEW"]
    for table, kind in listed:
        if kind in ("BASE TABLE", "SYSTEM VERSIONED"):
            sql = db.run(f"SHOW CREATE TABLE {ident(table)}")[0][1]
            count = COUNTER.search(sql)
            following = int(count[2]) if count else int(" AUTO_INCREMENT" in sql)
            found["tables"].append({"name": table, "sql": COUNTER.sub(r"\1", sql), "next": following,
                                    "columns": columns(db, schema, table)})
    objects += [(kind, routine) for kind, routine in db.run(
        f"SELECT ROUTINE_TYPE, ROUTINE_NAME FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA={schema}")
        if kind in KINDS]
    objects += [("TRIGGER", row[0]) for row in db.run(
        f"SELECT TRIGGER_NAME FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA={schema} ORDER BY"
        " EVENT_OBJECT_TABLE, ACTION_TIMING, EVENT_MANIPULATION, ACTION_ORDER")]
    objects += [("EVENT", row[0]) for row in db.run(
        f"SELECT EVENT_NAME FROM information_schema.EVENTS WHERE EVENT_SCHEMA={schema} ORDER BY 1")]
    for kind, item in objects:
        row = db.run(f"SHOW CREATE {kind} {ident(item)}")[0]
        # VIEW: name, sql, charset, collation. EVENT: name, mode, zone, sql, ... The others: name, mode, sql, ...
        sql = row[{"VIEW": 1, "EVENT": 3}.get(kind, 2)]
        if not sql:
            raise ServerError(f"this user may not read the definition of the {kind.lower()} {item}")
        charset, collation = row[-2:] if kind == "VIEW" else row[-3:-1] if kind != "TRIGGER" else row[3:5]
        base = "" if kind == "VIEW" else row[5] if kind == "TRIGGER" else row[-1]
        found["objects"].append({"kind": kind, "name": item, "sql": sql, "charset": charset, "collation": collation,
                                 "base": base,
                                 "mode": row[1] if kind != "VIEW" else "", "zone": row[2] if kind == "EVENT" else ""})
    views = [item for item in found["objects"] if item["kind"] == "VIEW"]
    uses = {view["name"]: {other["name"] for other in views if other is not view and ident(other["name"]) in view["sql"]}
            for view in views}

    def depth(name: str, above: tuple[str, ...] = ()) -> int:
        """How many views deep a view stands on others; a column with a view's name can look like a circle."""
        return 0 if name in above else max((1 + depth(other, (*above, name)) for other in uses[name]), default=0)

    found["objects"].sort(key=lambda each: (KINDS.index(each["kind"]),
                                            depth(each["name"]) if each["kind"] == "VIEW" else 0))
    return found


def columns(db: Connection, schema: str, table: str) -> list[list[str]]:
    """The columns that hold data, and how each is written: as a number, as bytes or as text."""
    rows = db.run("SELECT COLUMN_NAME, DATA_TYPE FROM information_schema.COLUMNS WHERE COALESCE(GENERATION_EXPRESSION,'')=''"
                  f" AND TABLE_SCHEMA={schema} AND TABLE_NAME={literal(table)} ORDER BY ORDINAL_POSITION")
    return [[name, kind if kind == "float" else "number" if kind in NUMBERS else "bytes" if kind in BYTES else "text"]
            for name, kind in rows]


def read_rows(db: Connection, table: dict) -> Iterator[list[bytes]]:
    """The rows as they stand in an INSERT, one per line."""
    # A FLOAT is shown with six digits; as a DOUBLE it is shown with all it has.
    wanted = ", ".join(f"{ident(name)}+0e0" if kind == "float" else ident(name) for name, kind in table["columns"])
    kinds = [kind for _, kind in table["columns"]]
    batch, size = [], 0
    for row in db.rows(f"SELECT {wanted or '1'} FROM {ident(table['name'])}"):
        values = [b"NULL" if value is None else quote(value) if kind == "text" else b"_binary" + quote(value)
                  if kind == "bytes" else value for value, kind in zip(row, kinds, strict=False)]
        batch.append(b"(" + b",".join(values) + b")\n")
        size += len(batch[-1])
        if size > 1 << 18:
            yield batch
            batch, size = [], 0
    yield batch


class Snapshot:
    """One moment of the database. Made under a grip, it reads on the connection that holds the locks."""

    def __init__(self, server: MySQL, grip: MySQLGrip | None) -> None:
        self.server, self.own = server, grip is None
        if grip is not None:
            self.db = grip.db
            self.manifest = definitions(grip.side, server.name)
            return
        for attempt in range(5):
            self.db = Connection(server.address, server.name)
            try:
                self.db.run("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                self.db.run("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                self.manifest = definitions(self.db, server.name)
                for table in self.manifest["tables"]:  # from its first use on nobody can alter or drop it
                    self.db.run(f"SELECT 1 FROM {ident(table['name'])} LIMIT 0")
                if makes(definitions(self.db, server.name)) == makes(self.manifest):
                    return
            except ServerError as error:
                if error.code not in CHANGED_MEANWHILE or attempt == 4:
                    self.close()
                    raise
            self.close()
        raise ServerError("tables are being altered all the time; no moment could be read")

    def copy(self, store: Store) -> tuple[bytes, int]:
        pieces = Pieces(store)
        for table in self.manifest["tables"]:
            table["place"], table["check"] = pieces.add_rows(read_rows(self.db, table))
        return pieces.close(self.manifest), pieces.size

    def close(self) -> None:
        if self.own:
            self.db.close()


class MySQL:
    label = "MySQL"

    def __init__(self, address: Address) -> None:
        self.address, self.name = address, address.database
        self.desk: Connection | None = None
        self.loose: list[str] = []      # tables that no transaction covers
        self.last = ""                  # the marks at the last look, when the database was there
        self.old_style = False

    def ask(self, sql: str) -> list[tuple[str, ...]]:
        for last in (False, True):
            fresh = self.desk is None
            try:
                self.desk = self.desk or Connection(self.address)
                return self.desk.run(sql)
            except ServerError as error:
                self.close()
                if error.code != "connect" or fresh or last:
                    raise
        raise ServerError("cannot connect", "connect")

    def version(self) -> str | None:
        """Changes when anything in the server was committed; None when the database does not exist."""
        if self.desk is None:
            self.last, release = "", self.ask("SELECT VERSION()")[0][0]
            self.old_style = "maria" in release.lower() or int(release.partition(".")[0]) < 8
        also = " OR Variable_name REGEXP '^Com_(create|drop|alter|rename)_'" if self.old_style else ""
        marks = dict(self.ask("SHOW GLOBAL STATUS WHERE Variable_name IN ("
                              + ", ".join(map(literal, LOG_MARKS)) + ")" + also))
        mark = repr((next((marks.pop(name) for name in LOG_MARKS if name in marks), ""), sorted(
            each for each in marks.items() if DEFINING.match(each[0]))))
        if mark == self.last and not self.loose:
            return mark
        self.last = ""
        if not self.ask(f"SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME={literal(self.name)}"):
            return None
        rows = self.ask("SELECT TABLE_NAME, ENGINE, UPDATE_TIME, CREATE_TIME FROM information_schema.TABLES WHERE"
                        f" TABLE_SCHEMA={literal(self.name)} AND TABLE_TYPE<>'VIEW' AND ENGINE<>'InnoDB' ORDER BY 1")
        self.loose, self.last = [row[0] for row in rows], mark
        return mark + repr(rows) if rows else mark

    def bytes(self) -> int:
        return int(float(self.ask("SELECT COALESCE(SUM(DATA_LENGTH),0) FROM information_schema.TABLES"
                                  f" WHERE TABLE_SCHEMA={literal(self.name)}")[0][0]))

    def snapshot(self, grip: MySQLGrip | None = None) -> Snapshot:
        return Snapshot(self, grip)

    def remarks(self) -> list[str]:
        if not self.loose:
            return []
        return [f"{', '.join(self.loose[:5])}: not InnoDB, so the copy may mix two moments when a program writes"]

    def close(self) -> None:
        if self.desk is not None:
            self.desk.close()
            self.desk = None

    def reopen(self) -> None:
        """Nothing to do: the locks that keep programs out end with the connection that holds them."""

    def grip(self, store: Store, force: bool) -> MySQLGrip:
        return MySQLGrip(self, store, force)

    @staticmethod
    def write_sql(saved: Saved, handle) -> None:
        """A file that the mysql client can load into an empty database."""
        handle.write("\n".join(f"{setting};" for setting in SETTINGS[:4]).encode() + b"\n")
        for table in saved.manifest["tables"]:
            handle.write(b"\n" + table["sql"].encode("utf-8", "surrogateescape") + b";\n")
            for statement in inserts(saved, table, STATEMENT):
                handle.write(statement + b";\n")
            if table["next"] > 1:
                handle.write(f"ALTER TABLE {ident(table['name'])} AUTO_INCREMENT={table['next']};\n".encode())
        for item in saved.manifest["objects"]:
            handle.write(f"\nDELIMITER ;;\n{item['sql']};;\nDELIMITER ;\n".encode("utf-8", "surrogateescape"))


def inserts(saved: Saved, table: dict, most: int) -> Iterator[bytes]:
    names = ", ".join(ident(name) for name, _ in table["columns"])
    head = f"INSERT INTO {ident(table['name'])} ({names}) VALUES\n".encode("utf-8", "surrogateescape")

    def statement(rows: bytes) -> bytes:
        return head + rows.rstrip(b"\n").replace(b"\n", b",\n")

    waiting = bytearray()
    for block in saved.blocks(table["place"]):  # a block can end in the middle of a long row
        waiting += block
        if len(waiting) >= most // 2:
            end = waiting.rfind(b"\n") + 1
            if end:
                yield from map(statement, portions(bytes(waiting[:end]), most - len(head) - 1024))
                del waiting[:end]
    if waiting:
        yield from map(statement, portions(bytes(waiting), most - len(head) - 1024))


def portions(rows: bytes, most: int) -> Iterable[bytes]:
    """Rows in amounts the server accepts in one statement, which counts the comma it gains per row."""
    if len(rows) + rows.count(b"\n") <= most:
        return [rows]
    middle = rows.rfind(b"\n", 0, len(rows) // 2) + 1 or rows.find(b"\n") + 1
    if middle >= len(rows):
        return [rows]  # one long row; the server says so if it is too long
    return [*portions(rows[:middle], most), *portions(rows[middle:], most)]


# writing

class MySQLGrip(Grip):
    def __init__(self, server: MySQL, store: Store, force: bool) -> None:
        super().__init__()
        self.server, self.store, self.force, self.name = server, store, force, server.name
        self.db: Connection | None = None
        # Under LOCK TABLES a connection reaches nothing but these tables; views and routines need another one.
        self.side: Connection | None = None
        self.now: Entry | None = None
        self.then: Entry | None = None
        self.rows_only = self.locked = False
        if server.version() is None:
            return
        try:
            self.lock()
        except BaseException:
            self.close()
            raise

    def lock(self) -> None:
        """No other program can read or write from here on; they wait."""
        for last in (False, True):
            self.db = self.db or Connection(self.server.address, self.name)
            self.side = self.side or Connection(self.server.address, self.name)
            self.db.run("SET autocommit=0")
            tables = self.db.run("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_TYPE<>'VIEW' AND"
                                 f" TABLE_SCHEMA={literal(self.name)} ORDER BY 1")
            try:
                if tables:
                    self.db.run("LOCK TABLES " + ", ".join(f"{ident(row[0])} WRITE" for row in tables))
                self.locked = True
                return
            except ServerError as error:
                if error.code != LOCK_TIMEOUT:
                    raise
                holders = self.holders()
                if last or not self.force:
                    raise ServerError(self.blockers(holders)) from error
                for number_, _ in holders:
                    self.end(number_)

    def holders(self) -> list[tuple[str, ...]]:
        try:
            return self.server.ask("SELECT p.ID, p.USER FROM information_schema.INNODB_TRX t JOIN"
                                   " information_schema.PROCESSLIST p ON p.ID=t.trx_mysql_thread_id"
                                   f" WHERE p.DB={literal(self.name)}")
        except ServerError:  # an ordinary user may not see this
            return []

    def end(self, connection: str) -> None:
        try:
            self.server.ask(f"KILL {int(connection)}")
        except ServerError as error:
            self.notes.append(f"connection {connection} could not be closed: {error}")

    def blockers(self, holders: list[tuple[str, ...]]) -> str:
        who = ", ".join(f"connection {number_} (user {user})" for number_, user in holders) or "a program"
        return (f"{who} is in the middle of a transaction on the database {self.name}."
                " End it, or use --force to close its connection")

    def prepare(self, now: Entry | None, then: Entry | None) -> None:
        self.now, self.then = now, then
        if now is None or then is None:
            return
        saved = Saved(self.store, then)
        old, new = Saved(self.store, now).manifest, saved.manifest
        tables = self.ahead(old, new)
        if tables != new["tables"]:
            self.result = self.store.add_entry(then.kind, 0, 0, 0, then.size, time.time_ns(),
                                               content=saved.changed(tables=tables))
        fired = {re.search(r"\bON\s+(`(?:[^`]|``)+`|\S+)", item["sql"])[1].strip("`") for item in old["objects"]
                 if item["kind"] == "TRIGGER"}
        changed = self.changed()
        self.rows_only = [shape(t) for t in old["tables"]] == [shape(t) for t in new["tables"]] \
            and old["objects"] == new["objects"] and old["made"] == new["made"] \
            and not changed & (fired | set(self.server.loose))
        if self.rows_only:
            self.refill(saved, changed)
            self.compare(saved, changed)

    @staticmethod
    def ahead(old: dict, new: dict) -> list[dict]:
        """The tables of `new`, none of which hands out a number again that it has handed out by now."""
        reached = {table["name"]: table["next"] for table in old["tables"]}
        return [{**table, "next": max(table["next"], reached.get(table["name"], 0)) if table["next"] else 0}
                for table in new["tables"]]

    def changed(self) -> set[str]:
        """The tables whose rows differ between the two states."""
        old, new = (Saved(self.store, entry).manifest["tables"] for entry in (self.now, self.then))
        before = {table["name"]: table["check"] for table in old}
        return {table["name"] for table in new if before.get(table["name"]) != table["check"]} \
            | before.keys() - {table["name"] for table in new}

    def refill(self, saved: Saved, names: set[str], empty: bool = False) -> None:
        most = min(STATEMENT, int(self.db.run("SELECT @@max_allowed_packet")[0][0]))
        for table in saved.manifest["tables"]:
            if table["name"] in names:
                if not empty:
                    self.db.run(f"DELETE FROM {ident(table['name'])}")
                for statement in inserts(saved, table, most):
                    self.db.run(statement)

    def compare(self, saved: Saved, names: set[str]) -> None:
        """Reads back what was written: something in the database itself may have had a hand in it."""
        for table in saved.manifest["tables"]:
            if table["name"] in names and tally(read_rows(self.db, table)) != list(table["check"]):
                raise ServerError(f"the table {table['name']} did not take the rows as they were saved")

    def count_on(self, names: set[str]) -> None:
        """The numbers that new rows get. This commits, so it comes last, and it only ever goes up."""
        reached = {} if self.now is None else {
            table["name"]: table["next"] for table in Saved(self.store, self.now).manifest["tables"]}
        for table in Saved(self.store, self.result or self.then).manifest["tables"]:
            name = table["name"]
            if table["next"] and (name in names or table["next"] > reached.get(name, 0)):
                self.db.run(f"ALTER TABLE {ident(name)} AUTO_INCREMENT={table['next']}")

    def commit(self) -> None:
        self.visible = True     # each statement from here on may be seen, also when a later one fails
        if self.rows_only:
            self.db.run("COMMIT")
            self.count_on(set())
        elif self.then is None:
            self.remove()
        else:
            self.bring(self.then)

    def revert(self) -> None:
        self.close()    # the server rolls back what this connection did not commit

    def present(self) -> dict:
        """The definitions now, which have to be the ones of the copy: what came after it is saved nowhere."""
        found = definitions(self.side, self.name)
        if outline(found, self.name) != outline(Saved(self.store, self.now).manifest if self.now else EMPTY, self.name):
            raise ServerError("a program is altering this database at this moment")
        return found

    def remove(self) -> None:
        """Drops the database piece by piece: all that is dropped is known, and what is not known stops it."""
        if self.now is None:
            return
        present = self.present()
        for item in present["objects"]:
            (self.db if item["kind"] == "TRIGGER" else self.side).run(f"DROP {item['kind']} {ident(item['name'])}")
        for table in present["tables"]:
            self.db.run(f"DROP TABLE {ident(table['name'])}")
        self.db.run("UNLOCK TABLES")
        self.locked = False
        left = definitions(self.side, self.name)
        if left["tables"] or left["objects"]:
            raise ServerError("a program has just made something new in it, so it was not dropped")
        self.close()
        self.server.ask(f"DROP DATABASE {ident(self.name)}")

    def bring(self, entry: Entry) -> None:
        """Makes the database what `entry` holds. Everything it drops or empties is in the copy of now."""
        saved = Saved(self.store, entry)
        goal = saved.manifest
        if self.now is None:
            charset, collation = goal["made"]
            self.server.ask(f"CREATE DATABASE {ident(self.name)} CHARACTER SET {charset} COLLATE {collation}")
        if not self.locked:
            self.lock()
        present = self.present()
        kept = {table["name"] for table in present["tables"] for other in goal["tables"] if shape(table) == shape(other)}
        wanted = [plain(item, self.name) for item in goal["objects"]]
        same = [plain(item, self.name) for item in present["objects"] if plain(item, self.name) in wanted]
        # A trigger would fire while rows are put back, and it goes with its table.
        same = [item for item in same if item["kind"] != "TRIGGER"]
        for item in present["objects"]:
            if plain(item, self.name) not in same:
                there = self.db if item["kind"] == "TRIGGER" else self.side
                there.run(f"DROP {item['kind']} IF EXISTS {ident(item['name'])}")
        for table in present["tables"]:
            if table["name"] not in kept:
                self.db.run(f"DROP TABLE {ident(table['name'])}")
        changed = self.changed() & kept if self.now is not None else set()
        self.refill(saved, changed)
        self.compare(saved, changed)
        self.db.run("COMMIT")
        self.db.run("UNLOCK TABLES")    # with locks held no table can be made
        self.locked = False
        if present["made"] != goal["made"]:
            self.db.run(f"ALTER DATABASE {ident(self.name)} CHARACTER SET {goal['made'][0]} COLLATE {goal['made'][1]}")
        missing = {table["name"] for table in goal["tables"]} - kept
        for table in goal["tables"]:
            if table["name"] in missing:
                self.db.run(table["sql"])
        self.lock()
        self.refill(saved, missing, empty=True)
        self.compare(saved, missing)
        self.db.run("COMMIT")
        self.count_on(changed | missing)
        self.db.run("UNLOCK TABLES")
        self.locked = False
        self.make([item for item in goal["objects"] if plain(item, self.name) not in same], goal["made"][1])

    def make(self, items: list[dict], collation: str) -> None:
        """Views can use each other, so what fails for now is tried again after the others."""
        now = collation
        while items:
            left, trouble = [], None
            for item in items:
                self.db.run(f"SET NAMES {item['charset']} COLLATE {item['collation']}")
                self.db.run(f"SET SESSION sql_mode={literal(item['mode'])}")
                if item["zone"]:
                    self.db.run(f"SET SESSION time_zone={literal(item['zone'])}")
                if item["base"] not in ("", now):  # a routine remembers what the database had when it was made
                    now = item["base"]
                    self.db.run(f"ALTER DATABASE {ident(self.name)} COLLATE {now}")
                try:
                    self.db.run(item["sql"].encode({"latin1": "cp1252"}.get(item["charset"], "utf-8"), "surrogateescape"))
                except ServerError as error:
                    left.append(item)
                    trouble = error
                finally:
                    for setting in SETTINGS[:3]:
                        self.db.run(setting)
            if trouble is not None and len(left) == len(items):
                if trouble.code not in NOTHING_TO_SHOW or any(item["kind"] != "VIEW" for item in left):
                    raise trouble
                # Everything else is in place, so what these views read was missing then too.
                self.notes += [f"the view {item['name']} did not work at that time and was not made again: {trouble}"
                               for item in left]
                break
            items = left
        if now != collation:
            self.db.run(f"ALTER DATABASE {ident(self.name)} COLLATE {collation}")

    def close(self) -> None:
        for connection in (self.db, self.side):
            if connection is not None:
                connection.close()
        self.db, self.side, self.locked = None, None, False


def makes(manifest: dict) -> dict:
    """The definitions alone: the next number of a table moves with every row a program adds."""
    return {**manifest, "tables": [shape(table) for table in manifest["tables"]]}


def outline(manifest: dict, name: str) -> dict:
    """The tables and objects of a database, in a form that two looks at the same ones share."""
    return {"tables": [shape(table) for table in manifest["tables"]],
            "objects": [plain(item, name) for item in manifest["objects"]]}


def plain(item: dict, name: str) -> dict:
    """MariaDB writes a view in longer words while a table it reads is missing."""
    return {**item, "sql": item["sql"].replace(ident(name) + ".", "")} if item["kind"] == "VIEW" else item


def shape(table: dict) -> tuple[str, str]:
    return table["name"], table["sql"]
