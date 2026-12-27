"""Postgres: a consistent copy of one database while applications use it, and the way back in one transaction.

The copy is taken in one read-only transaction, so it is the state at the moment that began. Rows come over the wire
protocol, definitions from pg_dump, which has to be installed here or in the container the server runs in. The way
back changes only the tables that differ when the definitions are the same, and builds everything anew when they are
not. Applications stay connected and see the old state until the change commits.
"""
from __future__ import annotations

import base64
import glob
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import time
from collections.abc import Iterable, Iterator

from undo_store import Entry, Store
from undo_wire import Address, Grip, Pieces, Saved, ServerError, Stream, find_program, tally

LOCK_WAIT = "3s"
ENABLED = {"A": "ALWAYS ", "R": "REPLICA "}     # how a trigger or rule was on; without a word for the usual way
DUMP_WAIT = 60
NO_DATABASE = "3D000"
LOCK_TIMEOUT = "55P03"
GONE_MEANWHILE = ("42P01", "3F000")     # a table or schema dropped between the list and the lock
NAME = "nonslop undo"
CLASS = "'pg_class'::regclass"
NAMESPACE = "'pg_namespace'::regclass"
WRITERS = " AND l.mode<>'AccessShareLock'"
USERS = "n.nspname !~ '^pg_' AND n.nspname<>'information_schema'"
CATALOGS = ("pg_class", "pg_attribute", "pg_attrdef", "pg_constraint", "pg_index", "pg_type", "pg_enum", "pg_proc",
            "pg_trigger", "pg_rewrite", "pg_namespace", "pg_policy", "pg_extension", "pg_default_acl", "pg_description",
            "pg_inherits", "pg_event_trigger", "pg_publication", "pg_publication_rel", "pg_sequence", "pg_operator",
            "pg_opclass", "pg_cast", "pg_collation", "pg_ts_config", "pg_ts_dict", "pg_foreign_server",
            "pg_foreign_table", "pg_statistic_ext", "pg_range", "pg_language", "pg_aggregate", "pg_conversion")
# Changes with every definition that is made, altered or dropped.
CATALOG = " UNION ALL ".join(
    f"SELECT '{name}', count(*)::text, sum(xmin::text::bigint)::text FROM pg_catalog.{name}" for name in CATALOGS)
# How values are written, so that the same row is the same text every time.
AS_SAVED = ("SET LOCAL extra_float_digits=3; SET LOCAL datestyle='ISO'; SET LOCAL intervalstyle='postgres';"
            " SET LOCAL bytea_output='hex'; SET LOCAL row_security=off; SET LOCAL search_path=''")
DUMP_FOLDERS = ("/usr/lib/postgresql/*/bin", "/usr/pgsql-*/bin", "/opt/homebrew/opt/postgresql*/bin",
                "/usr/local/opt/postgresql*/bin", "/Applications/Postgres.app/Contents/Versions/*/bin",
                r"C:\Program Files\PostgreSQL\*\bin")


def ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def full(schema: str, name: str) -> str:
    return f"{ident(schema)}.{ident(name)}"


def no_extension(catalog: str, oid: str) -> str:
    """Objects of an extension come with the extension."""
    return f"NOT EXISTS(SELECT 1 FROM pg_depend x WHERE x.classid={catalog} AND x.objid={oid} AND x.deptype='e')"


class Connection:
    def __init__(self, address: Address, database: str) -> None:
        self.stream = Stream(address, f"{address.host}/.s.PGSQL.{address.port}")
        try:
            self.greet(address, database)
        except BaseException:
            self.close()
            raise

    def greet(self, address: Address, database: str) -> None:
        fields = {"user": address.user, "database": database, "application_name": NAME, "client_encoding": "UTF8"}
        body = struct.pack(">I", 196608) + b"".join(f"{k}\0{v}\0".encode() for k, v in fields.items()) + b"\0"
        self.stream.send(struct.pack(">I", len(body) + 4) + body)
        scram = Scram(address.password)
        while True:
            kind, body = self.message()
            if kind == b"E":
                raise self.error(body)
            if kind == b"Z":
                return
            if kind == b"R":
                self.log_in(address, scram, struct.unpack_from(">I", body)[0], body[4:])

    def log_in(self, address: Address, scram: Scram, method: int, rest: bytes) -> None:
        if method == 3:
            self.send(b"p", address.password.encode() + b"\0")
        elif method == 5:
            inner = hashlib.md5(address.password.encode() + address.user.encode()).hexdigest().encode("ascii")
            self.send(b"p", b"md5" + hashlib.md5(inner + rest[:4]).hexdigest().encode("ascii") + b"\0")
        elif method == 10:
            first = scram.first()
            self.send(b"p", b"SCRAM-SHA-256\0" + struct.pack(">I", len(first)) + first)
        elif method == 11:
            self.send(b"p", scram.answer(rest))
        elif method == 12:
            scram.check(rest)
        elif method != 0:
            raise ServerError("the server asks for a kind of login that undo does not know", "28000")

    def send(self, kind: bytes, body: bytes) -> None:
        self.stream.send(kind + struct.pack(">I", len(body) + 4) + body)

    def message(self) -> tuple[bytes, bytes]:
        head = self.stream.take(5)
        return head[:1], self.stream.take(struct.unpack(">I", head[1:])[0] - 4)

    @staticmethod
    def error(body: bytes) -> ServerError:
        parts = {part[:1]: part[1:].decode("utf-8", "replace") for part in body.split(b"\0") if part}
        detail = f" ({parts[b'D']})" if b"D" in parts else ""
        return ServerError(parts.get(b"M", "error") + detail, parts.get(b"C", ""))

    def run(self, sql: str) -> list[tuple[str | None, ...]]:
        """Runs one or more statements; returns the rows of all of them as text."""
        self.send(b"Q", sql.encode("utf-8", "surrogateescape") + b"\0")
        rows, trouble = [], None
        while True:
            kind, body = self.message()
            if kind == b"D":
                rows.append(self.row(body))
            elif kind == b"E":
                trouble = self.error(body)
            elif kind == b"Z":
                if trouble:
                    raise trouble
                return rows

    @staticmethod
    def row(body: bytes) -> tuple[str | None, ...]:
        count, at = struct.unpack_from(">H", body)[0], 2
        values: list[str | None] = []
        for _ in range(count):
            size = struct.unpack_from(">i", body, at)[0]
            at += 4
            if size < 0:
                values.append(None)
                continue
            values.append(body[at:at + size].decode("utf-8", "surrogateescape"))
            at += size
        return tuple(values)

    def copy_out(self, sql: str) -> Iterator[list[bytes]]:
        """The rows of a COPY TO STDOUT in batches."""
        self.send(b"Q", sql.encode("utf-8", "surrogateescape") + b"\0")
        stream, trouble = self.stream, None
        while True:
            data, at = bytes(stream.buffer[stream.at:]), 0
            end, rows, done = len(data), [], False
            while end - at >= 5:
                size = int.from_bytes(data[at + 1:at + 5], "big") + 1
                if end - at < size:
                    break
                kind = data[at]
                if kind == 100:     # d, a row
                    rows.append(data[at + 5:at + size])
                elif kind == 69:    # E, an error
                    trouble = self.error(data[at + 5:at + size])
                elif kind == 90:    # Z, the end
                    done = True
                at += size
            stream.at += at
            if rows:
                yield rows
            if done:
                if trouble:
                    raise trouble
                return
            stream.more()

    def copy_in(self, sql: str, blocks: Iterable[bytes]) -> None:
        self.send(b"Q", sql.encode("utf-8", "surrogateescape") + b"\0")
        trouble = None
        while True:
            kind, body = self.message()
            if kind == b"G":
                for block in blocks:
                    self.send(b"d", block)
                self.send(b"c", b"")
            elif kind == b"E":
                trouble = self.error(body)
            elif kind == b"Z":
                if trouble:
                    raise trouble
                return

    def close(self) -> None:
        self.stream.close()


class Scram:
    """The client side of SCRAM-SHA-256."""

    def __init__(self, password: str) -> None:
        self.password = password.encode()
        self.nonce = base64.b64encode(secrets.token_bytes(18)).decode("ascii")
        self.signature = b""

    def first(self) -> bytes:
        return f"n,,n=,r={self.nonce}".encode("ascii")

    def answer(self, challenge: bytes) -> bytes:
        text = challenge.decode("ascii")
        parts = dict(part.split("=", 1) for part in text.split(","))
        if not parts["r"].startswith(self.nonce):
            raise ServerError("the server's login answer does not fit", "28000")
        salted = hashlib.pbkdf2_hmac("sha256", self.password, base64.b64decode(parts["s"]), int(parts["i"]))
        key = hmac.digest(salted, b"Client Key", "sha256")
        last = f"c=biws,r={parts['r']}"
        signed = f"n=,r={self.nonce},{text},{last}".encode("ascii")
        sign = hmac.digest(hashlib.sha256(key).digest(), signed, "sha256")
        proof = base64.b64encode(bytes(a ^ b for a, b in zip(key, sign, strict=True))).decode("ascii")
        self.signature = hmac.digest(hmac.digest(salted, b"Server Key", "sha256"), signed, "sha256")
        return f"{last},p={proof}".encode("ascii")

    def check(self, final: bytes) -> None:
        if not hmac.compare_digest(base64.b64decode(final.decode("ascii").removeprefix("v=")), self.signature):
            raise ServerError("the server could not prove who it is", "28000")


class Dumper:
    """Finds the pg_dump that fits the server and runs it."""

    def __init__(self, address: Address) -> None:
        self.address = address
        self.command: list[str] | None = None

    def find(self, server: int) -> list[str]:
        if self.command is None:
            self.command = self.installed(server // 10000) or self.in_container()
        return self.command

    def installed(self, major: int) -> list[str]:
        """One of the server's own version comes first, then the next newer one: an older one refuses the server."""
        found = {}
        folders = [folder for pattern in DUMP_FOLDERS for folder in glob.glob(pattern)]
        for program in {find_program("pg_dump"), *(find_in(folder) for folder in folders)} - {""}:
            try:
                out = subprocess.run([program, "--version"], capture_output=True, text=True, timeout=10, check=True)
            except (OSError, subprocess.SubprocessError):
                continue
            version = re.search(r"\) (\d+)", out.stdout)
            if version and int(version[1]) >= major:
                found[int(version[1])] = program
        if not found:
            return []
        address = self.address
        return [found[min(found)], "-h", address.host, "-p", str(address.port), "-U", address.user, "-w"]

    def in_container(self) -> list[str]:
        """The server's own pg_dump, when it runs in a container that has our port."""
        docker = shutil.which("docker") or shutil.which("podman")
        if not docker or self.address.host.startswith("/"):
            return []
        try:
            out = subprocess.run([docker, "ps", "--filter", f"publish={self.address.port}", "--format", "{{.ID}}"],
                                 capture_output=True, text=True, timeout=10, check=True).stdout.split()
        except (OSError, subprocess.SubprocessError):
            return []
        return [docker, "exec", "-e", "PGPASSWORD", out[0], "pg_dump", "-U", self.address.user, "-w"] if out else []

    def start(self, server: int, section: str, snapshot: str) -> subprocess.Popen | None:
        command = self.find(server)
        if not command:
            return None
        return subprocess.Popen([*command, "--schema-only", f"--section={section}", f"--snapshot={snapshot}",
                                 "--encoding=UTF8", "--lock-wait-timeout=5000", self.address.database],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env={**os.environ, "PGPASSWORD": self.address.password, "LC_ALL": "C"})


def find_in(folder: str) -> str:
    return next((path for name in ("pg_dump", "pg_dump.exe") if os.path.isfile(path := os.path.join(folder, name))), "")


def clean_dump(data: bytes) -> bytes:
    r"""Without the lines that differ from run to run (`\restrict`), that only a newer server knows (timeouts), or that
    need an administrator though they change nothing (comments on extensions)."""
    return re.sub(rb"(?m)^(\\(un)?restrict .*|SET \w+_timeout = 0;|COMMENT ON EXTENSION .*;)\n", b"", data)


# pg_dump leaves out what is as initdb made it, so a rebuilt `public` would keep the owner and rights it has now.
PUBLIC = ("SELECT json_build_object('owner',pg_get_userbyid(nspowner),'comment',obj_description(oid,'pg_namespace'),"
          "'rights',(SELECT json_agg(ARRAY[CASE grantee WHEN 0 THEN '' ELSE pg_get_userbyid(grantee) END,"
          "privilege_type,is_grantable::text]) FROM aclexplode(nspacl)))::text FROM pg_namespace WHERE nspname='public'")


class Snapshot:
    """One read-only transaction that sees the database as it was when this object was made."""

    def __init__(self, server: Postgres) -> None:
        self.server = server
        self.db = Connection(server.address, server.address.database)
        try:
            try:
                self.begin()
            except ServerError as error:
                if error.code not in GONE_MEANWHILE:
                    raise
                self.db.run("ROLLBACK")
                self.begin()
        except BaseException:
            self.db.close()
            raise

    def begin(self) -> None:
        run = self.db.run
        run("BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        run(f"SET LOCAL lock_timeout='{LOCK_WAIT}'; SET LOCAL statement_timeout=0;"
            f" SET LOCAL idle_in_transaction_session_timeout=0; {AS_SAVED}")
        columns = "FROM pg_attribute a WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped"
        self.tables = run(
            f"SELECT n.nspname, c.relname, (SELECT json_agg(a.attname ORDER BY a.attnum) {columns} AND a.attgenerated=''),"
            f" (SELECT json_agg(ARRAY[a.attname, format_type(a.atttypid,a.atttypmod)] ORDER BY a.attnum) {columns})"
            f" FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.relkind='r' AND c.relpersistence<>'t'"
            f" AND {USERS} AND {no_extension(CLASS, 'c.oid')} ORDER BY 1,2")
        if self.tables:  # so that a DROP or ALTER that comes next waits until the copy is made
            run("LOCK TABLE " + ", ".join("ONLY " + full(s, t) for s, t, *_ in self.tables) + " IN ACCESS SHARE MODE")
        names = run("SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace"
                    f" WHERE c.relkind='S' AND c.relpersistence<>'t' AND {USERS} ORDER BY 1,2")
        # Sequences are not part of a transaction's view, so they are read right away.
        self.sequences = run(positions(names)) if names else []
        self.facts = run(
            "SELECT current_setting('server_version_num'), pg_export_snapshot(),"
            " (SELECT json_agg(extname ORDER BY extname) FROM pg_extension),"
            " (SELECT count(*) FROM pg_largeobject_metadata),"
            " jsonb_build_object('owner',pg_get_userbyid(d.datdba),'encoding',pg_encoding_to_char(d.encoding),"
            " 'collate',d.datcollate,'ctype',d.datctype,'provider',to_jsonb(d)->>'datlocprovider',"
            " 'locale',coalesce(to_jsonb(d)->>'datlocale',to_jsonb(d)->>'daticulocale')), (" + PUBLIC + ")"
            " FROM pg_database d WHERE datname=current_database()")[0]
        self.views = run("SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace"
                         f" WHERE c.relkind='m' AND c.relispopulated AND {USERS} ORDER BY c.oid")
        self.catalog = run(CATALOG)

    def copy(self, store: Store) -> tuple[bytes, int]:
        """Keeps everything; returns the content of the entry and its size."""
        pieces, server = Pieces(store), self.server
        dumps: list[subprocess.Popen | None] = []
        if server.definitions is None or server.definitions[0] != self.catalog:
            server.definitions = None
            dumps = [server.dumper.start(int(self.facts[0] or 0), part, self.facts[1] or "")
                     for part in ("pre-data", "post-data")]
        tables = []
        try:
            for schema, name, columns, _ in self.tables:
                names = ", ".join(map(ident, json.loads(columns))) if columns else ""
                rows = self.db.copy_out(f"COPY {columns_of(schema, name, names)} TO STDOUT")
                place, check = pieces.add_rows(rows)
                tables.append({"schema": schema, "name": name, "columns": names, "place": place, "check": check})
            if dumps and all(dumps):
                server.definitions = self.finish_dumps(dumps)
        finally:
            for dump in filter(None, dumps):
                if dump.poll() is None:
                    dump.kill()
                    dump.communicate()
        texts = [pieces.add(text) for text in server.definitions[1:]] if server.definitions else []
        server.large_objects = int(self.facts[3] or 0)
        return pieces.close({
            "tables": tables, "texts": texts, "sequences": self.sequences, "views": self.views,
            "public": json.loads(self.facts[5] or "null"), "extensions": json.loads(self.facts[2] or "[]"),
            "made": json.loads(self.facts[4] or "{}"),
            "shape": [[s, t, json.loads(shape or "[]")] for s, t, _, shape in self.tables],
        }), pieces.size

    def finish_dumps(self, dumps: list) -> tuple | None:
        texts = []
        for dump in dumps:
            try:
                out, trouble = dump.communicate(timeout=DUMP_WAIT)
            except subprocess.TimeoutExpired:
                self.server.dump_trouble = "it took too long"
                return None
            if dump.returncode:
                self.server.dump_trouble = trouble.decode("utf-8", "replace").strip()[-300:]
                return None
            texts.append(clean_dump(out))
        self.server.dump_trouble = ""
        return (self.catalog, *texts)

    def close(self) -> None:
        self.db.close()


class Postgres:
    label = "Postgres"

    def __init__(self, address: Address) -> None:
        self.address = address
        self.dumper = Dumper(address)
        self.dump_trouble = ""
        self.definitions: tuple | None = None   # (state of the catalogs, definitions before the rows, those after)
        self.large_objects = 0
        # The connection that watches stays open, so it goes to another database: nobody can drop one in use.
        self.desk: Connection | None = None
        self.desk_at = "postgres"

    def ask(self, sql: str) -> list[tuple[str | None, ...]]:
        """A question to the server that does not need the database itself to be there."""
        for last in (False, True):
            fresh = self.desk is None
            try:
                desk = self.desk or self.open_desk()
                return desk.run(sql)
            except ServerError as error:
                if error.code != "connect" or fresh or last:
                    raise
                self.close()  # the server was restarted since
            finally:
                if self.desk_at != "postgres":
                    self.close()
        raise ServerError("cannot connect", "connect")

    def open_desk(self) -> Connection:
        try:
            self.desk = Connection(self.address, self.desk_at)
        except ServerError as error:
            if error.code != NO_DATABASE or self.desk_at != "postgres":
                raise
            self.desk_at = self.address.database  # then a short visit there each time
            self.desk = Connection(self.address, self.desk_at)
        return self.desk

    def version(self) -> str | None:
        """Changes when anything in the server was committed; None when the database does not exist."""
        try:
            at, since, oid = self.ask("SELECT txid_current_snapshot()::text, pg_postmaster_start_time()::text,"
                                      f" (SELECT oid FROM pg_database WHERE datname={literal(self.address.database)})")[0]
        except ServerError as error:
            if error.code == NO_DATABASE:
                return None
            raise
        return None if oid is None else f"{at} {since} {oid}"

    def bytes(self) -> int:
        return int(self.ask(f"SELECT pg_database_size({literal(self.address.database)})")[0][0] or 0)

    def snapshot(self, _grip: Grip | None = None) -> Snapshot:
        return Snapshot(self)

    def remarks(self) -> list[str]:
        found = []
        if self.dumper.command == []:
            found.append("pg_dump was not found: rows can be brought back, a dropped or altered table cannot")
        elif self.dump_trouble:
            found.append(f"pg_dump failed, so a dropped or altered table cannot be brought back: {self.dump_trouble}")
        if self.large_objects:
            found.append(f"{self.large_objects} large objects are not covered")
        return found

    def close(self) -> None:
        if self.desk is not None:
            self.desk.close()
            self.desk = None

    def reopen(self) -> None:
        """Lets programs in again when an undo that was going to drop the database did not come to it."""
        name = self.address.database
        if self.ask(f"SELECT 1 FROM pg_database WHERE NOT datallowconn AND datname={literal(name)}"):
            self.ask(f"ALTER DATABASE {ident(name)} ALLOW_CONNECTIONS true")

    def grip(self, store: Store, force: bool) -> PostgresGrip:
        return PostgresGrip(self, store, force)

    @staticmethod
    def write_sql(saved: Saved, handle) -> None:
        """A file that psql can load into an empty database."""
        manifest = saved.manifest
        before, behind = manifest["texts"] or (None, None)
        handle.writelines(saved.blocks(before))
        for table in manifest["tables"]:
            target = columns_of(table["schema"], table["name"], table["columns"])
            handle.write(f"\nCOPY {target} FROM stdin;\n".encode())
            handle.writelines(saved.blocks(table["place"]))
            handle.write(b"\\.\n")
        handle.write(b"\n" + set_sequences(manifest["sequences"]).encode() + b"\n")
        handle.writelines(saved.blocks(behind))


def columns_of(schema: str, name: str, columns: str) -> str:
    """A table for COPY. One without columns of its own still has rows, which COPY takes only without a list."""
    return f"{full(schema, name)} ({columns})" if columns else full(schema, name)


def positions(names: Iterable[tuple]) -> str:
    return " UNION ALL ".join(f"SELECT {literal(schema)}, {literal(name)}, last_value::text, is_called::text"
                              f" FROM {full(schema, name)}" for schema, name in names) + " ORDER BY 1,2"


def set_sequences(rows: Iterable[Iterable]) -> str:
    return "\n".join(f"SELECT pg_catalog.setval({literal(full(schema, name))}, {last}, {called});"
                     for schema, name, last, called in rows)


def ahead(one: list, other: list, step: int) -> bool:
    """Whether a sequence at `one` has given out more numbers than at `other`."""
    sign = 1 if step > 0 else -1
    return (sign * int(one[2]), one[3] == "true") > (sign * int(other[2]), other[3] == "true")


def create_database(name: str, made: dict) -> str:
    text = (f"CREATE DATABASE {ident(name)} TEMPLATE template0 ENCODING {literal(made['encoding'])}"
            f" LC_COLLATE {literal(made['collate'])} LC_CTYPE {literal(made['ctype'])} OWNER {ident(made['owner'])}")
    provider = {"i": ("icu", "ICU_LOCALE"), "b": ("builtin", "BUILTIN_LOCALE")}.get(made.get("provider") or "")
    if provider and made.get("locale"):
        text += f" LOCALE_PROVIDER {provider[0]} {provider[1]} {literal(made['locale'])}"
    return text


class PostgresGrip(Grip):
    def __init__(self, server: Postgres, store: Store, force: bool) -> None:
        super().__init__()
        self.server, self.store, self.force = server, store, force
        self.name = server.address.database
        self.db: Connection | None = None
        self.then: Entry | None = None
        self.closed = False     # to new connections, because the database is about to go
        if server.version() is None:
            return
        try:
            self.lock()
        except BaseException:
            self.close()
            raise

    def lock(self) -> None:
        """No program can write from here on; reading goes on."""
        for last in (False, True):
            self.db = Connection(self.server.address, self.name)
            self.db.run("BEGIN")
            self.db.run(f"SET LOCAL lock_timeout='{LOCK_WAIT}'; SET LOCAL statement_timeout=0;"
                        " SET LOCAL client_min_messages=error; SET LOCAL check_function_bodies=off;"
                        " SET LOCAL idle_in_transaction_session_timeout=0; SET LOCAL search_path=''")
            try:
                self.lock_all("EXCLUSIVE")
                return
            except ServerError as error:
                if error.code != LOCK_TIMEOUT:
                    raise
                if last or not self.force:
                    raise ServerError(self.blockers(WRITERS)) from error
                self.db.close()
                self.end_holders(WRITERS)

    def lock_all(self, mode: str) -> None:
        tables = self.db.run("SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace"
                             f" WHERE c.relkind='r' AND c.relpersistence<>'t' AND {USERS} ORDER BY 1,2")
        if tables:
            self.db.run("LOCK TABLE " + ", ".join("ONLY " + full(s, t) for s, t in tables) + f" IN {mode} MODE")

    def holders(self, what: str, modes: str) -> str:
        return (f"SELECT DISTINCT {what} FROM pg_locks l JOIN pg_stat_activity a USING (pid) WHERE l.granted"
                f" AND l.relation>=16384 AND l.database=(SELECT oid FROM pg_database WHERE datname={literal(self.name)})"
                f" AND application_name<>'{NAME}'{modes}")

    def end_holders(self, modes: str) -> None:
        self.server.ask(f"SELECT pg_terminate_backend(pid) FROM ({self.holders('pid', modes)}) x")

    def blockers(self, modes: str) -> str:
        what = "pid, coalesce(nullif(application_name,''),'a program'), coalesce(state,'busy')"
        rows = self.server.ask(self.holders(what, modes))
        who = ", ".join(f"{name} (process {pid}, {state})" for pid, name, state in rows) or "another program"
        return (f"{who} is in the middle of a transaction on the database {self.name}."
                " End it, or use --force to close its connection")

    def prepare(self, now: Entry | None, then: Entry | None) -> None:
        self.then = then
        if then is None:
            self.check_unused()
            return
        saved = Saved(self.store, then)
        manifest = saved.manifest
        if now is None:
            if not manifest["texts"]:
                raise ServerError(f"the database {self.name} is gone, and there was no pg_dump to save its definitions")
            self.server.ask(create_database(self.name, manifest["made"]))
            self.visible = True
            self.lock()
            if self.db.run(f"SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE {USERS} LIMIT 1"):
                raise ServerError(f"another program is filling a new database {self.name}")
        old = Saved(self.store, now) if now is not None else None
        if old is not None and old.manifest["shape"] == manifest["shape"] and old.texts() == saved.texts():
            self.replace_rows(old, saved)
        elif manifest["texts"] and (old is None or old.manifest["texts"]):
            self.rebuild(old, saved)
        else:
            raise ServerError(f"tables of {self.name} were added, dropped or altered since, and there was no pg_dump to"
                              " save their definitions")
        rows = [list(row) for row in self.sequences()]
        self.result = then if rows == manifest["sequences"] else self.store.add_entry(
            then.kind, 0, 0, 0, then.size, time.time_ns(), content=saved.changed(sequences=rows))

    def check_unused(self) -> None:
        """Nobody can come in from here on, so that nothing is written between the copy and the end of the database."""
        self.server.ask(f"ALTER DATABASE {ident(self.name)} ALLOW_CONNECTIONS false")
        self.closed = True
        rows = self.server.ask("SELECT pid, coalesce(nullif(application_name,''),'a program') FROM pg_stat_activity"
                               f" WHERE datname={literal(self.name)} AND application_name<>'{NAME}'")
        if rows and not self.force:
            who = ", ".join(f"{name} (process {pid})" for pid, name in rows)
            raise ServerError(f"the undo removes the database {self.name}, but {who} is connected to it."
                              " Close that, or use --force to end the connection")
        if rows:
            self.server.ask("SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                            f" WHERE datname={literal(self.name)} AND application_name<>'{NAME}'")
        self.close()

    # the numbers that new rows get

    def sequences(self) -> list[tuple[str | None, ...]]:
        names = self.db.run("SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace"
                            f" WHERE c.relkind='S' AND c.relpersistence<>'t' AND {USERS} ORDER BY 1,2")
        return self.db.run(positions(names)) if names else []

    def hold_sequences(self, wanted: Iterable[tuple[str, str]] | None = None) -> dict[tuple, tuple[list, int]]:
        """Where these sequences are and how they step. Until the commit nobody gets a number from them: an ALTER that
        changes nothing takes the lock for that, which there is no other way to take."""
        steps = {(schema, name): (int(step), cycle == "true") for schema, name, step, cycle in self.db.run(
            "SELECT n.nspname, c.relname, s.seqincrement::text, s.seqcycle::text FROM pg_sequence s"
            " JOIN pg_class c ON c.oid=s.seqrelid JOIN pg_namespace n ON n.oid=c.relnamespace"
            f" WHERE c.relpersistence<>'t' AND {USERS}")}
        # One that goes round has no "further on", so its place is never changed.
        chosen = {key: step for key, (step, cycle) in steps.items() if not cycle and (wanted is None or key in wanted)}
        if chosen:
            self.db.run("; ".join(f"ALTER SEQUENCE {full(*key)} INCREMENT BY {step}" for key, step in chosen.items()))
        return {(row[0], row[1]): (list(row), chosen[row[0], row[1]])
                for row in self.sequences() if (row[0], row[1]) in chosen}

    def move_on(self, saved: Saved) -> None:
        """Sequences only ever go forward: a number that a program has in hand, or in a row, is not given out twice. The
        move stays when the rest is rolled back, which then only skips numbers."""
        goals = {(row[0], row[1]): row for row in saved.manifest["sequences"]}
        behind = [key for key, row in ((row[:2], row) for row in self.sequences())
                  if key in goals and list(row) != goals[key]]
        if behind:
            rows = [goals[key] for key, (now, step) in self.hold_sequences(behind).items() if ahead(goals[key], now, step)]
            if rows:
                self.db.run(set_sequences(rows))

    # the same tables, other rows

    def replace_rows(self, old: Saved, saved: Saved) -> None:
        run, manifest = self.db.run, saved.manifest
        before = {(table["schema"], table["name"]): table["check"] for table in old.manifest["tables"]}
        changed = [table for table in manifest["tables"] if before.get((table["schema"], table["name"])) != table["check"]]
        if changed:
            later = self.quiet(changed)
            run("SET LOCAL row_security=off")   # rows that a policy hides would stay behind without a word
            for table in changed:
                run(f"DELETE FROM ONLY {full(table['schema'], table['name'])}")
            for table in changed:
                self.load(saved, table)
            for statement in later:
                run(statement)
            self.compare(changed)
            run("SET LOCAL row_security=on")
            self.refresh_views(manifest)
        self.move_on(saved)

    def compare(self, tables: list[dict]) -> None:
        """Reads back what was written: something in the database itself may have had a hand in it."""
        self.db.run(AS_SAVED)
        for table in tables:
            there = tally(self.db.copy_out(f"COPY {columns_of(table['schema'], table['name'], table['columns'])} TO STDOUT"))
            if there != table["check"]:
                raise ServerError(f"the table {table['schema']}.{table['name']} did not take the rows it had: it would hold"
                                  f" {there[0]} rows, and {table['check'][0]} were saved, or other values in them")

    def quiet(self, tables: list[dict]) -> list[str]:
        """Turns triggers, rules and foreign keys off for these tables; returns the statements that turn them on again."""
        run = self.db.run
        names = ", ".join(f"{literal(full(table['schema'], table['name']))}::regclass" for table in tables)
        later: list[str] = []
        if run("SELECT 1 FROM pg_roles WHERE rolname=current_user AND rolsuper"):
            run("SET LOCAL session_replication_role=replica")  # leaves only triggers marked ALWAYS and REPLICA
            modes = "'A','R'"
        else:
            modes = "'A','O','R'"
            for table, name, text, comment in run(
                    "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid), obj_description(oid,'pg_constraint')"
                    f" FROM pg_constraint WHERE contype='f' AND conparentid=0 AND (conrelid IN ({names})"
                    f" OR confrelid IN ({names}))"):
                run(f"ALTER TABLE {table} DROP CONSTRAINT {ident(name)}")
                later.append(f"ALTER TABLE {table} ADD CONSTRAINT {ident(name)} {text}")
                if comment:
                    later.append(f"COMMENT ON CONSTRAINT {ident(name)} ON {table} IS {literal(comment)}")
        for table, name, mode in run("SELECT tgrelid::regclass::text, tgname, tgenabled FROM pg_trigger"
                                     f" WHERE NOT tgisinternal AND tgenabled IN ({modes}) AND tgrelid IN ({names})"):
            run(f"ALTER TABLE {table} DISABLE TRIGGER {ident(name)}")
            later.append(f"ALTER TABLE {table} ENABLE {ENABLED.get(mode or '', '')}TRIGGER {ident(name)}")
        for table, name, mode in run("SELECT ev_class::regclass::text, rulename, ev_enabled FROM pg_rewrite"
                                     f" WHERE rulename<>'_RETURN' AND ev_enabled IN ({modes}) AND ev_class IN ({names})"):
            run(f"ALTER TABLE {table} DISABLE RULE {ident(name)}")
            later.append(f"ALTER TABLE {table} ENABLE {ENABLED.get(mode or '', '')}RULE {ident(name)}")
        return later

    def load(self, saved: Saved, table: dict) -> None:
        if table["place"][0] != table["place"][1]:
            self.db.copy_in(f"COPY {columns_of(table['schema'], table['name'], table['columns'])} FROM STDIN",
                            saved.blocks(table["place"]))

    def refresh_views(self, manifest: dict) -> None:
        for schema, name in manifest["views"]:
            self.db.run("SAVEPOINT view")
            try:
                self.db.run(f"REFRESH MATERIALIZED VIEW {full(schema, name)}")
            except ServerError as error:
                self.db.run("ROLLBACK TO view")
                self.notes.append(f"the view {schema}.{name} could not be filled again: {error}")

    # other tables

    def check_saved(self) -> None:
        """What is dropped next must be in the copy: nothing new since, and no rows that belong to an extension."""
        known = self.server.definitions
        if known is None or self.db.run(CATALOG) != known[0]:
            raise ServerError(f"a program is changing the tables of {self.name} at this moment")
        for name, tables, conditions in self.db.run(
                "SELECT extname, (SELECT json_agg(oid::regclass::text) FROM unnest(extconfig) oid), to_json(extcondition)"
                " FROM pg_extension WHERE extconfig IS NOT NULL"):
            for table, condition in zip(json.loads(tables or "[]"), json.loads(conditions or "[]"), strict=False):
                if self.db.run(f"SELECT 1 FROM {table} {condition} LIMIT 1"):
                    raise ServerError(f"the extension {name} keeps rows of its own in {table}, which are not in the copy")

    def rebuild(self, old: Saved | None, saved: Saved) -> None:
        run, manifest = self.db.run, saved.manifest
        before, behind = manifest["texts"]
        if self.force:
            self.end_holders("")
        try:
            self.lock_all("ACCESS EXCLUSIVE")
        except ServerError as error:
            if error.code == LOCK_TIMEOUT:
                raise ServerError(self.blockers("")) from error
            raise
        numbers = {}
        if old is not None:
            self.check_saved()
            numbers = self.hold_sequences()
        self.empty(manifest)
        self.set_public(manifest["public"])
        run(saved.text(before) + "\nSET LOCAL search_path=''; SET LOCAL row_security=off")
        for table in manifest["tables"]:
            self.load(saved, table)
        rows = []
        for row in manifest["sequences"]:
            now, step = numbers.get((row[0], row[1]), (row, 1))
            rows.append(now if ahead(now, row, step) else row)
        if rows:
            run(set_sequences(rows))
        run(saved.text(behind) + "\nSET LOCAL search_path=''")
        self.compare(manifest["tables"])
        self.set_public(manifest["public"])
        self.refresh_views(manifest)

    def empty(self, manifest: dict) -> None:
        """Drops everything a user made. The schema `public` itself stays: it may belong to the administrator."""
        run = self.db.run
        for catalog, column, word in (("pg_event_trigger", "evtname", "EVENT TRIGGER"),
                                      ("pg_publication", "pubname", "PUBLICATION"), ("pg_foreign_server", "srvname", "SERVER")):
            for (name,) in run(f"SELECT {column} FROM {catalog}"):
                run(f"DROP {word} IF EXISTS {ident(name)} CASCADE")
        keep = ", ".join(map(literal, ["plpgsql", *manifest["extensions"]]))
        for (name,) in run(f"SELECT extname FROM pg_extension WHERE extname NOT IN ({keep})"):
            run(f"DROP EXTENSION IF EXISTS {ident(name)} CASCADE")
        for (name,) in run(f"SELECT nspname FROM pg_namespace n WHERE {USERS} AND nspname<>'public'"
                           f" AND {no_extension(NAMESPACE, 'n.oid')}"):
            run(f"DROP SCHEMA IF EXISTS {ident(name)} CASCADE")
        public = f"d.refclassid={NAMESPACE} AND d.refobjid=to_regnamespace('public')"
        for kind, name in run("SELECT o.type, o.identity FROM pg_depend d, pg_identify_object(d.classid, d.objid, 0) o"
                              f" WHERE {public} AND d.deptype='n' AND d.classid<>'pg_default_acl'::regclass"
                              f" AND {no_extension('d.classid', 'd.objid')}"):
            word = {"composite type": "TYPE", "statistics object": "STATISTICS"}.get(kind or "", (kind or "").upper())
            run(f"DROP {word} IF EXISTS {name} CASCADE")
        for role, what, grantee in run(
                "SELECT quote_ident(pg_get_userbyid(d.defaclrole)), CASE d.defaclobjtype WHEN 'r' THEN 'TABLES' WHEN 'S'"
                " THEN 'SEQUENCES' WHEN 'f' THEN 'FUNCTIONS' ELSE 'TYPES' END, CASE a.grantee WHEN 0 THEN 'PUBLIC'"
                " ELSE quote_ident(pg_get_userbyid(a.grantee)) END FROM pg_default_acl d, aclexplode(d.defaclacl) a"
                " WHERE d.defaclnamespace=to_regnamespace('public') GROUP BY 1,2,3"):
            run(f"ALTER DEFAULT PRIVILEGES FOR ROLE {role} IN SCHEMA public REVOKE ALL ON {what} FROM {grantee}")

    def set_public(self, wanted: dict | None) -> None:
        """The schema `public` with the owner, comment and rights it had, or without it."""
        def now() -> dict | None:
            rows = self.db.run(PUBLIC)
            return json.loads(rows[0][0] or "null") if rows else None

        if now() == wanted:
            return
        if wanted is None:
            self.db.run("DROP SCHEMA public CASCADE")
            return
        if now() is None:
            self.db.run("CREATE SCHEMA public")
        rights = [("PUBLIC" if not who else ident(who), what, " WITH GRANT OPTION" if grantable == "true" else "")
                  for who, what, grantable in wanted["rights"] or
                  [(wanted["owner"], "CREATE", "false"), (wanted["owner"], "USAGE", "false")]]
        others = {"PUBLIC" if not who else ident(who) for who, _, _ in (now() or {})["rights"] or ()}
        self.db.run("SAVEPOINT public")
        try:
            self.db.run("; ".join([
                *(f"REVOKE ALL ON SCHEMA public FROM {who}" for who in sorted(others)),
                f"ALTER SCHEMA public OWNER TO {ident(wanted['owner'])}",
                f"COMMENT ON SCHEMA public IS {literal(wanted['comment']) if wanted['comment'] is not None else 'NULL'}",
                *(f"GRANT {what} ON SCHEMA public TO {who}{more}" for who, what, more in rights)]))
        except ServerError as error:
            self.db.run("ROLLBACK TO public")
            self.notes.append(f"the owner and rights of the schema public stay as they are: {error}")

    def commit(self) -> None:
        self.visible = True     # an answer that gets lost can mean either
        if self.then is None:
            self.server.ask(f"DROP DATABASE IF EXISTS {ident(self.name)}")
            self.closed = False
            return
        self.db.run("COMMIT")
        self.close()

    def revert(self) -> None:
        self.close()
        if self.closed:
            self.closed = False
            self.server.reopen()

    def close(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None
