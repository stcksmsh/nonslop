"""The Postgres and MySQL databases of a project: finds them, copies them when they changed, and puts them back.

Only servers on this machine are touched. Addresses come from `[undo] databases`, from the environment and from the
project's own `.env` files; passwords are used to connect and are never kept or shown.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
from collections.abc import Iterable, Iterator
from urllib.parse import parse_qs, unquote, urlsplit

import undo_mysql
import undo_pg
from undo_restore import explain
from undo_store import Entry, Store, StoreError
from undo_tree import Tree
from undo_wire import Address, Grip, Saved, ServerError

PREFIX = "db:"
KINDS = {"postgres": "p", "postgresql": "p", "pgsql": "p", "mysql": "m", "mariadb": "m"}
SERVERS = {"p": undo_pg.Postgres, "m": undo_mysql.MySQL}
PORTS = {"p": 5432, "m": 3306}
ENV_FILES = (".env", ".env.local", ".env.development", ".env.development.local")
HOOK_WAIT = 3.0         # how long a hook waits for a copy; it goes on in the background from the same moment
LAST_COPY_WAIT = 5.0    # and for the one before, which has to end first


def is_server_path(path: str) -> bool:
    return path.startswith(PREFIX)


def server_name(path: str) -> str:
    """`db:postgres://me@localhost:5432/app` as a file name."""
    return re.sub(r"[^\w.@-]+", "_", path.removeprefix(PREFIX)).strip("_")


# where the databases are

def parse_url(url: str) -> Address | None:
    try:
        parts = urlsplit(url.strip())
        kind = KINDS.get(parts.scheme.split("+")[0].lower())
        database = unquote(parts.path.lstrip("/"))
        if kind is None or not database:
            return None
        query = parse_qs(parts.query)
        # As the drivers read it: a host in the query wins over the one before the path.
        host = (query.get("hostaddr") or query.get("host") or query.get("unix_socket")
                or [unquote(parts.hostname or "") or "localhost"])[0]
        return Address(kind, host, parts.port or PORTS[kind], unquote(parts.username or default_user(kind)), database,
                       unquote(parts.password or ""))
    except ValueError:
        return None


def default_user(kind: str) -> str:
    return "root" if kind == "m" else os.environ.get("USER") or os.environ.get("USERNAME") or "postgres"


def read_env(path: str) -> dict[str, str]:
    values = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                found = re.match(r"\s*(?:export\s+)?([A-Za-z_]\w*)\s*=\s*(.*?)\s*$", line)
                if found:
                    quoted = re.match(r"""(["'])(.*)\1""", found[2])
                    values[found[1]] = quoted[2] if quoted else re.sub(r"\s+#.*$", "", found[2])
    except OSError:
        return {}
    return values


def named_apart(values: dict[str, str]) -> Iterator[Address]:
    """Addresses given as single variables: PGHOST and its family, or DB_CONNECTION, DB_HOST and theirs."""
    if values.get("PGDATABASE"):
        yield Address("p", values.get("PGHOST") or "localhost", number(values.get("PGPORT"), 5432),
                      values.get("PGUSER") or default_user("p"), values["PGDATABASE"], values.get("PGPASSWORD", ""))
    kind = KINDS.get(values.get("DB_CONNECTION", "").lower())
    if kind and values.get("DB_DATABASE"):
        yield Address(kind, values.get("DB_HOST") or "localhost", number(values.get("DB_PORT"), PORTS[kind]),
                      values.get("DB_USERNAME") or default_user(kind), values["DB_DATABASE"],
                      values.get("DB_PASSWORD", ""))


def number(text: str | None, default: int) -> int:
    return int(text) if text and text.isdigit() else default


def from_pgpass(address: Address) -> Address:
    """The password from ~/.pgpass, the way psql finds it."""
    if address.kind != "p" or address.password:
        return address
    path = os.environ.get("PGPASSFILE") or os.path.expanduser("~/.pgpass")
    host = "localhost" if address.host.startswith("/") else address.host
    wanted = (host, str(address.port), address.database, address.user)
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                parts = [re.sub(r"\\(.)", r"\1", part) for part in re.split(r"(?<!\\):", line.rstrip("\n"), maxsplit=4)]
                if len(parts) == 5 and all(p in ("*", w) for p, w in zip(parts, wanted, strict=False)):
                    return Address(address.kind, address.host, address.port, address.user, address.database, parts[4])
    except OSError:
        return address
    return address


def find_addresses(root: str, setting: bool | list[str]) -> tuple[list[Address], list[str]]:
    """The local databases of the project, and the ones left alone because they are elsewhere."""
    if setting is False:
        return [], []
    given: list[Address] = []
    if isinstance(setting, list):
        given = [address for url in setting if (address := parse_url(os.path.expandvars(url)))]
    else:
        for values in (*(read_env(os.path.join(root, name)) for name in ENV_FILES), dict(os.environ)):
            given += [address for value in values.values() if "://" in value and (address := parse_url(value))]
            given += named_apart(values)
    found: dict[str, Address] = {}
    elsewhere = set()
    for address in given:
        if address.local:
            found.setdefault(address.path, from_pgpass(address))
        else:
            elsewhere.add(address.path.removeprefix(PREFIX))
    return list(found.values()), sorted(elsewhere)


# one database

class Copying(threading.Thread):
    """Reads one snapshot to its end while the hook and the application go on."""

    def __init__(self, snapshot, store: Store) -> None:
        super().__init__(daemon=True)
        self.snapshot, self.store = snapshot, store
        self.content, self.size = b"", 0
        self.error = ""
        self.placeholder = 0    # the entry that history already names, when the copy took longer than the hook waits

    def run(self) -> None:
        try:
            self.content, self.size = self.snapshot.copy(self.store)
        except (ServerError, StoreError, OSError) as error:
            self.error = explain(error)
        finally:
            self.snapshot.close()


class Database:
    def __init__(self, address: Address, store: Store, tree: Tree, limit: int) -> None:
        self.address, self.path = address, address.path
        self.server = SERVERS[address.kind](address)
        self.store, self.tree, self.limit = store, tree, limit
        self.seen: str | None = None    # the server's own mark of the state that was read last
        self.copying: Copying | None = None
        self.trouble = ""
        self.away = False   # its server does not answer

    def entry(self, content: bytes = b"", size: int = 0, flaw: str = "") -> Entry:
        self.store.begin()
        return self.store.add_entry(self.address.kind, 0, 0, 0, size, time.time_ns(), content=content, flaw=flaw)

    def flawed(self, flaw: str) -> list[tuple[str, Entry | None]]:
        """Says once that the state of this moment is not known."""
        old = self.tree.current(self.path)
        return [] if old is not None and old.flaw == flaw else [(self.path, self.entry(flaw=flaw))]

    def look(self, wait: bool) -> list[tuple[str, Entry | None]]:
        """What is new since the last look, with the state it has at this moment."""
        self.settle(None if wait else LAST_COPY_WAIT)
        version = self.server.version()
        self.away = False
        old = self.tree.current(self.path)
        if version is None:
            self.seen = None
            return [(self.path, None)] if old is not None else []
        if version == self.seen and old is not None:
            return []
        if self.copying:
            return [(self.path, self.entry(flaw="copying"))]
        self.trouble = ""
        size = self.server.bytes()
        if size > self.limit:
            self.seen = version
            self.trouble = f"not covered: {size / 1e6:.0f} MB is more than database_mb ({self.limit / 1e6:.0f})"
            return self.flawed("big")
        job = self.copying = Copying(self.server.snapshot(), self.store)
        self.seen = version
        job.start()
        done = self.settle(None if wait else HOOK_WAIT)
        if done:
            return self.fresh(done)
        if self.copying:
            waiting = self.entry(flaw="copying")
            job.placeholder = waiting.id
            return [(self.path, waiting)]
        return self.flawed("unreadable")

    def fresh(self, entry: Entry) -> list[tuple[str, Entry | None]]:
        old = self.tree.current(self.path)
        if old is not None and not old.flaw and Saved(self.store, old).alike(Saved(self.store, entry)):
            return []
        return [(self.path, entry)]

    def settle(self, timeout: float | None) -> Entry | None:
        """Takes the result of a copy that has ended; waits for it at most `timeout` seconds."""
        job = self.copying
        if job is None:
            return None
        job.join(timeout)
        if job.is_alive():
            return None
        self.copying = None
        if job.error:
            self.trouble, self.seen = job.error, None
        entry = None if job.error else self.entry(job.content, job.size)
        if job.placeholder:
            self.tree.complete(self.path, job.placeholder, entry or self.entry(flaw="unreadable"))
            return None
        return entry

    def image(self, grip: Grip) -> Entry | None:
        """The state now, copied while the caller keeps writers out."""
        if self.server.version() is None:
            return None
        snapshot = self.server.snapshot(grip)
        try:
            return self.entry(*snapshot.copy(self.store))
        finally:
            snapshot.close()


# all of them

class Databases:
    def __init__(self, store: Store, tree: Tree, root: str, config: dict) -> None:
        self.store, self.tree, self.root, self.config = store, tree, root, config
        self.known: dict[str, Database] = {}
        self.elsewhere: list[str] = []
        self.read_from: list | None = None

    def discover(self) -> None:
        """Reads the addresses again whenever one of the files that name them changed."""
        stamps = []
        for name in ENV_FILES:
            try:
                info = os.stat(os.path.join(self.root, name))
                stamps.append((info.st_mtime_ns, info.st_size, info.st_ino))
            except OSError:
                stamps.append(None)
        if stamps == self.read_from:
            return
        self.read_from = stamps
        addresses, self.elsewhere = find_addresses(self.root, self.config["databases"])
        for address in addresses:
            known = self.known.get(address.path)
            if known is None or known.address.password != address.password:
                self.known[address.path] = Database(address, self.store, self.tree,
                                                    int(self.config["database_mb"] * 1e6))

    def look(self, wait: bool = False) -> list[tuple[str, Entry | None]]:
        self.discover()
        found = []
        for database in self.known.values():
            try:
                found += database.look(wait)
            except ServerError as error:  # not running, or no way in: what was known of it stays
                database.trouble, database.seen = str(error), None
                database.away = error.code == "connect"
                if not database.away and self.tree.current(database.path) is not None:
                    found += database.flawed("unreadable")
        return found

    def busy(self) -> bool:
        return any(database.copying is not None and database.copying.is_alive() for database in self.known.values())

    def warnings(self) -> list[str]:
        """What a person should know before a step, not after it."""
        found = []
        for database in self.known.values():
            # An address in a file whose server does not run is no news, unless there was something to cover before.
            if not database.away or self.tree.current(database.path) is not None:
                remarks = ([database.trouble] if database.trouble else []) + database.server.remarks()
                found += [f"undo: the database {database.address.database}: {remark}" for remark in remarks]
        return found

    def status(self) -> list[dict]:
        found = []
        for database in self.known.values():
            entry = self.tree.current(database.path)
            found.append({"path": database.path, "label": database.server.label, "name": database.address.database,
                          "covered": entry is not None and not entry.flaw, "size": entry.size if entry else 0,
                          "trouble": database.trouble, "remarks": database.server.remarks()})
        return found + [{"path": PREFIX + name, "label": "", "name": name, "covered": False, "size": 0, "remarks": [],
                         "trouble": "not covered: the server is not on this machine"} for name in self.elsewhere]

    def export(self, entry: Entry, target: str) -> str:
        """Writes a saved state as an SQL file that the server's own client can load; returns its name."""
        os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
        with open(target + ".sql", "wb") as handle:
            SERVERS[entry.kind].write_sql(Saved(self.store, entry), handle)
        return target + ".sql"

    def hold(self, paths: Iterable[str], force: bool) -> Change:
        return Change(self, sorted(paths), force)

    def put_back(self, plan: list[list], folder: str, committed: bool) -> list[str]:
        """After a crash in the middle of an undo: the databases it was changing go back to before it."""
        self.discover()
        notes = []
        for path, now_id, then_id in plan:
            now, then = self.store.entry(now_id), self.store.entry(then_id)
            if committed or now is None:
                notes.append(self.bring_back(path, now, then, folder))
            elif then is None and path in self.known:
                try:  # without a commit the server has dropped the change itself, but for the closed door
                    self.known[path].server.reopen()
                except ServerError as error:
                    notes.append(f"{server_name(path)} may not let programs in: {error}")
        return [note for note in notes if note]

    def bring_back(self, path: str, was: Entry | None, done: Entry | None, folder: str) -> str:
        """Takes a change back that others could already see. What they wrote since is in no copy, so then the database
        stays as it is, and the state it had is written to a file. Returns what a person has to know, if anything."""
        name = server_name(path)
        try:
            if path not in self.known:
                raise ServerError("the project no longer names it")
            self.known[path].server.reopen()
            with self.hold([path], False) as change:
                fresh = change.images[path]
                if self.equal(fresh, was):
                    return ""
                if self.all_saved(path, fresh, was, done):
                    change.prepare([(path, fresh, was)])
                    change.commit()
                    return ""
            note = f"{name} was written to since and stays as it is"
        except (ServerError, OSError, StoreError) as error:
            note = f"{name} could not be put back: {explain(error)}"
        if was is None:
            return note
        try:
            return f"{note}; its state from before the undo is in {self.export(was, os.path.join(folder, name))}"
        except (OSError, StoreError) as error:
            return f"{note}; its state from before the undo could not be written to a file: {explain(error)}"

    def all_saved(self, path: str, fresh: Entry | None, *known: Entry | None) -> bool:
        """Whether nothing in `fresh` is missing from the states that are kept anyway."""
        if fresh is None:
            return True
        name = self.known[path].address.database
        kept = set().union(*(Saved(self.store, entry).parts(name) for entry in known if entry is not None))
        return Saved(self.store, fresh).parts(name) <= kept

    def equal(self, a: Entry | None, b: Entry | None) -> bool:
        if a is None or b is None:
            return a is b
        return not a.flaw and not b.flaw and Saved(self.store, a).alike(Saved(self.store, b), counters=False)

    def close(self) -> None:
        for database in self.known.values():
            database.settle(LAST_COPY_WAIT)
            database.server.close()


class Change:
    """Holds some databases still, changes them all, and commits or takes everything back."""

    def __init__(self, databases: Databases, paths: list[str], force: bool) -> None:
        self.databases, self.paths, self.force = databases, paths, force
        self.grips: dict[str, Grip] = {}
        self.images: dict[str, Entry | None] = {}   # the state under the grip
        self.failed: list[str] = []
        self.plan: list[tuple[str, Entry | None, Entry | None]] = []

    def __enter__(self) -> Change:
        try:
            for path in self.paths:
                database = self.databases.known.get(path)
                if database is None:
                    raise ServerError(f"the project no longer names {path.removeprefix(PREFIX)}; add it to"
                                      " `databases` under [undo] in .nonslop.toml")
                with naming(path):
                    grip = self.grips[path] = database.server.grip(self.databases.store, self.force)
                    self.images[path] = database.image(grip)
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_error: object) -> None:
        self.close()

    def close(self) -> None:
        for path, grip in self.grips.items():
            try:
                grip.revert()   # nothing to take back after a commit
            except ServerError as error:
                self.failed.append(f"{path.removeprefix(PREFIX)}: {explain(error)}")
            self.databases.known[path].seen = None  # what the undo wrote is read again, not taken for granted

    def news(self) -> list[tuple[str, Entry | None]]:
        """What programs wrote between the plan and the moment they were kept out."""
        current = self.databases.tree.current
        return [(path, image) for path, image in self.images.items()
                if not self.databases.equal(image, current(path))]

    def prepare(self, moves: list[tuple[str, Entry | None, Entry | None]]) -> None:
        self.plan = moves
        for path, now, then in moves:
            with naming(path):
                self.grips[path].prepare(now, then)

    def commit(self) -> None:
        for path, _, _ in self.plan:
            with naming(path):
                self.grips[path].commit()

    def results(self) -> dict[str, Entry | None]:
        """What each database holds after the commit: not quite the state asked for when a sequence stays ahead."""
        return {path: self.grips[path].result or then for path, _, then in self.plan}

    def revert(self, folder: str) -> None:
        """Goes through all of them even when one fails: the files still have to go back after it."""
        self.close()
        for path, now, then in self.plan:
            grip = self.grips[path]
            if grip.visible:
                note = self.databases.bring_back(path, now, grip.result or then, folder)
                self.failed += [note] if note else []

    @property
    def notes(self) -> list[str]:
        return [note for grip in self.grips.values() for note in grip.notes]


@contextlib.contextmanager
def naming(path: str) -> Iterator[None]:
    try:
        yield
    except ServerError as error:
        raise ServerError(f"database {path.rsplit('/', 1)[-1]}: {error}", error.code) from error


def plan_text(moves: Iterable[tuple[str, Entry | None, Entry | None]]) -> str:
    """The form of a plan that survives a crash, for `put_back`."""
    return json.dumps([[path, now.id if now else 0, then.id if then else 0] for path, now, then in moves])
