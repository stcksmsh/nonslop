"""`nonslop undo` on a throwaway Postgres server with programs connected to it, driven with psql.
Run: python3 tests/test_undo_postgres.py. Without Postgres on this machine it says NOT RUN and exits with 77, which is no pass."""
import glob
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from harness import run
from undo_lab import Project, differences, not_run

import undo_databases
import undo_store
import undo_wire

passed = failed = 0
# These have projects of their own.
ALONE = ("test_no_way_in", "test_ordinary_user", "test_rules", "test_read_back", "test_rows_between")
SCHEMA = r"""
CREATE EXTENSION IF NOT EXISTS plpgsql;
CREATE TYPE mood AS ENUM ('sad', 'ok');
CREATE TABLE people(id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text NOT NULL UNIQUE, mood mood DEFAULT 'ok',
  born date, tags text[], raw bytea, data jsonb, score numeric(8,2), upper_name text GENERATED ALWAYS AS (upper(name)) STORED);
CREATE TABLE orders(id bigserial PRIMARY KEY, person int NOT NULL REFERENCES people ON DELETE CASCADE, note text,
  at timestamptz DEFAULT '2020-01-01 00:00:00+00', CHECK (id > 0));
CREATE TABLE "Odd ""n"" t"("a b" text, "select" int);
CREATE TABLE empty_one();
CREATE TABLE logs(day date NOT NULL, line text) PARTITION BY RANGE (day);
CREATE TABLE logs_2020 PARTITION OF logs FOR VALUES FROM ('2020-01-01') TO ('2021-01-01');
CREATE TABLE changes(what text, n int);
CREATE FUNCTION note_change() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
  INSERT INTO changes VALUES (TG_OP, 1); RETURN COALESCE(NEW, OLD); END $$;
CREATE TRIGGER orders_changed AFTER INSERT OR DELETE ON orders FOR EACH ROW EXECUTE FUNCTION note_change();
CREATE VIEW rich AS SELECT * FROM people WHERE score > 10;
CREATE MATERIALIZED VIEW counts AS SELECT mood, count(*) FROM people GROUP BY mood;
CREATE INDEX people_born ON people(born) WHERE born IS NOT NULL;
CREATE SCHEMA side; CREATE TABLE side.t(x float8); CREATE SEQUENCE side.counter START 7;
COMMENT ON TABLE people IS 'all of them';
INSERT INTO people(name, mood, born, tags, raw, data, score) SELECT 'p' || i, CASE WHEN i % 2 = 0 THEN 'sad' END::mood,
  date '2000-01-01' + i, ARRAY['x', NULL, 'q"\' || i], decode(lpad(to_hex(i), 8, '0'), 'hex'), jsonb_build_object('i', i),
  i / 3.0 FROM generate_series(1, 300) i;
INSERT INTO people(name) VALUES (E'tab\there\nline \\N \\. ünï');
INSERT INTO orders(person, note) SELECT 1 + i % 300, NULLIF('n' || i, 'n5') FROM generate_series(1, 2000) i;
INSERT INTO "Odd ""n"" t" VALUES ('x', 1), (NULL, NULL);
INSERT INTO empty_one DEFAULT VALUES;
INSERT INTO logs VALUES ('2020-02-02', 'a'), ('2020-03-03', 'b');
INSERT INTO side.t VALUES ('NaN'), ('Infinity'), (0.1), (1e300);
SELECT nextval('side.counter');
REFRESH MATERIALIZED VIEW counts;
"""


def check(name: str, condition: object, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{detail}")


def binaries() -> Path | None:
    places = [os.path.dirname(found) for found in [shutil.which("initdb")] if found]
    places += sorted(glob.glob("/usr/lib/postgresql/*/bin") + glob.glob("/opt/homebrew/opt/postgresql*/bin"),
                     reverse=True)
    return next((Path(place) for place in places if os.path.exists(os.path.join(place, "initdb"))), None)


class Server:
    """Never runs as root: under root it gets a user namespace in which it is somebody else."""

    def __init__(self, work: Path, bin_dir: Path) -> None:
        self.bin, self.data = bin_dir, work / "pg"
        self.data.mkdir()
        self.as_user = ["unshare", "-U", "--map-user=1000", "--map-group=1000"] if os.geteuid() == 0 else []
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.env = {**os.environ, "PGCONNECT_TIMEOUT": "10", "LC_ALL": "C.UTF-8", "PGPASSWORD": "s3cret"}
        (work / "password").write_text("s3cret")
        subprocess.run([*self.as_user, str(self.bin / "initdb"), "-D", str(self.data), "-U", "boss", "-A",
                        "scram-sha-256", f"--pwfile={work / 'password'}", "-E", "UTF8", "--no-sync"], check=True,
                       capture_output=True, env=self.env)
        self.log = (work / "pg.log").open("wb")
        self.process = subprocess.Popen(
            [*self.as_user, str(self.bin / "postgres"), "-D", str(self.data), "-p", str(self.port), "-c",
             "listen_addresses=127.0.0.1", "-c", "unix_socket_directories=", "-c", "fsync=off"],
            stdout=self.log, stderr=self.log, env=self.env)
        for _ in range(200):
            if self.sql("SELECT 1", "postgres", ok=False) == "1":
                break
            time.sleep(0.05)

    def psql(self, database: str) -> list[str]:
        return [str(self.bin / "psql"), "-XqAt", "-h", "127.0.0.1", "-p", str(self.port), "-U", "boss", "-d", database]

    def sql(self, text: str, database: str = "app", ok: bool = True) -> str:
        done = subprocess.run([*self.psql(database), "-v", "ON_ERROR_STOP=1"], input=text, text=True,
                              capture_output=True, env=self.env, check=False)
        if ok and done.returncode:
            raise RuntimeError(done.stderr)
        return done.stdout.strip()

    def url(self, database: str = "app", password: str = "$TEST_DB_PASSWORD") -> str:
        return f"postgres://boss:{password}@127.0.0.1:{self.port}/{database}"

    def picture(self, database: str = "app") -> dict[str, list[str]]:
        """Everything pg_dump sees. The order of rows on disk means nothing, so lines are sorted within a table."""
        done = subprocess.run([str(self.bin / "pg_dump"), "-h", "127.0.0.1", "-p", str(self.port), "-U", "boss",
                               database], capture_output=True, text=True, env=self.env, check=True)
        found, name, rows = {}, "", []
        for line in done.stdout.split("\n"):
            if line.startswith(("\\restrict", "\\unrestrict")):
                continue
            if line.startswith("COPY "):
                name, rows = line, []
            elif name and line == "\\.":
                found[name], name = sorted(rows), ""
            elif name:
                rows.append(line)
            elif "pg_catalog.setval(" not in line:
                found.setdefault("definitions", []).append(line)
        return found

    def numbers(self, database: str = "app") -> dict[str, int]:
        """How far each sequence is. An undo may leave them further on than they were, never less far."""
        rows = self.sql("SELECT schemaname||'.'||sequencename, coalesce(last_value, start_value - 1)"
                        " FROM pg_sequences", database).split("\n")
        return {name: int(last) for name, last in (row.split("|") for row in rows if row)}

    def close(self) -> None:
        self.process.send_signal(signal.SIGINT)
        self.process.wait(30)
        self.log.close()


class Client:
    """A program with one connection for its whole life."""

    def __init__(self, server: Server, database: str = "app") -> None:
        self.process = subprocess.Popen([*server.psql(database)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True, env=server.env)

    def say(self, text: str) -> str:
        self.process.stdin.write(f"{text};\n\\echo =done=\n")
        self.process.stdin.flush()
        lines = []
        while (line := self.process.stdout.readline()) and line != "=done=\n":
            lines.append(line.rstrip("\n"))
        return "\n".join(lines)

    def close(self) -> None:
        self.process.stdin.close()
        self.process.wait(20)


def agent(server: Server, text: str, database: str = "app") -> str:
    """The shell command with which the agent changes the database."""
    quoted = text.replace("'", "'\\''")
    return f"export PGPASSWORD=$TEST_DB_PASSWORD; echo '{quoted}' | {' '.join(server.psql(database))}"


def same(name: str, old: dict, new: dict) -> None:
    check(name, old == new, "\n".join(f"{key[:200]}\n   was {str(old.get(key))[:1500]}\n   is  {str(new.get(key))[:1500]}"
                                      for key in {**old, **new} if old.get(key) != new.get(key)))


def test_rows_and_definitions(server: Server, p: Project) -> None:
    client = Client(server)
    backend = client.say("SELECT pg_backend_pid()")
    client.say("PREPARE mine AS SELECT count(*) FROM orders")
    p.write("a.txt", "one\n")
    changes = {
        "rows deleted": "DELETE FROM people WHERE id<200",
        "rows updated": "UPDATE people SET name=name || '!', raw=NULL; UPDATE side.t SET x=1",
        "everything truncated": "TRUNCATE people, orders, logs RESTART IDENTITY CASCADE",
        "a sequence moved": "SELECT nextval('side.counter'), setval('orders_id_seq', 1)",
        "a table dropped": "DROP TABLE people CASCADE",
        "a column added and one dropped": "ALTER TABLE orders ADD extra int DEFAULT 4; ALTER TABLE people DROP tags",
        "things created": "CREATE TABLE more AS SELECT * FROM orders; CREATE VIEW v2 AS SELECT 1; CREATE SCHEMA s3;"
                          " CREATE TABLE s3.t(a int)",
        "schemas dropped": "DROP SCHEMA side CASCADE; DROP SCHEMA public CASCADE; CREATE SCHEMA public",
        "a function replaced": "CREATE OR REPLACE FUNCTION note_change() RETURNS trigger LANGUAGE plpgsql AS"
                               " $$BEGIN RETURN NULL; END$$; ALTER TYPE mood ADD VALUE 'great'",
        "a trigger off": "ALTER TABLE orders DISABLE TRIGGER orders_changed",
    }
    for name, text in changes.items():
        old, numbers = server.picture(), server.numbers()
        step = p.step(f"echo two > a.txt; {agent(server, text)}")
        new = server.picture()
        if old == new and numbers == server.numbers():
            check(f"{name}: the change happened", False)
            continue
        p.undo(step)
        same(f"{name}: undone", old, server.picture())
        check(f"{name}: the file went back with it", p.read("a.txt") == "one\n")
        there = server.numbers()
        behind = {key: (last, there.get(key)) for key, last in numbers.items() if there.get(key, 0) < last}
        check(f"{name}: no sequence is less far than it was", not behind, behind)
        p.undo("redo")
        same(f"{name}: and redone", new, server.picture())
        p.undo("last")
        same(f"{name}: and undone once more", old, server.picture())
    check("the client kept its connection", client.say("SELECT pg_backend_pid()") == backend)
    check("its prepared statement still works", client.say("EXECUTE mine") == "2000", client.say("EXECUTE mine"))
    number = client.say("INSERT INTO people(name) VALUES('new') RETURNING id")
    check("and it can write, with a number that no row had", number.isdigit() and int(number) >= 302, number)
    client.close()


def test_later_writes(server: Server, p: Project) -> None:
    """What programs wrote after the step goes back too, so a copy of it is kept and named."""
    step = p.step(agent(server, "DELETE FROM orders"))
    server.sql("INSERT INTO people(name) VALUES('a person came later')")
    seen = p.ask("preview", to=step)
    done = p.undo(step)
    text = str(done)
    copies = [copy["copy"] for copy in done.get("saved", []) if copy["label"] == "now"]
    check("later rows are kept in a copy", any("a person came later" in Path(copy).read_text(encoding="utf-8")
                                               for copy in copies), (seen, text[:800]))
    check("the rows of the step are back", server.sql("SELECT count(*) FROM orders") == "2000")
    if copies:
        server.sql("CREATE DATABASE other", "postgres")
        loaded = subprocess.run([*server.psql("other"), "-v", "ON_ERROR_STOP=1", "-f", copies[0]], env=server.env,
                                capture_output=True, text=True, check=False)
        check("and psql can load that copy", loaded.returncode == 0 and server.sql(
            "SELECT count(*) FROM people WHERE name='a person came later'", "other") == "1",
            (loaded.stderr[:500], done["saved"]))
        server.sql("DROP DATABASE other", "postgres")


def test_somebody_in_a_transaction(server: Server, p: Project) -> None:
    client = Client(server)
    p.write("a.txt", "one\n")
    step = p.step(f"echo two > a.txt; {agent(server, 'DELETE FROM changes')}")
    client.say("BEGIN; UPDATE people SET score=0 WHERE id=1")
    started = time.monotonic()
    found = p.ask("undo", to=step)
    took = time.monotonic() - started
    check("a program in the middle of a transaction stops the undo, in words", "error" in found, found)
    check("within 15 seconds", took < 15, took)
    check("and nothing changed", p.read("a.txt") == "two\n" and server.sql("SELECT count(*) FROM changes") == "0")
    client.say("COMMIT")
    check("the program could commit", client.say("SELECT score FROM people WHERE id=1") == "0.00")
    p.undo(step)
    check("then the undo works", p.read("a.txt") == "one\n" and server.sql("SELECT count(*) FROM changes") != "0")
    client.close()


def test_constant_writes(server: Server, p: Project) -> None:
    server.sql("CREATE TABLE ticks(n bigserial PRIMARY KEY, a int, b int)")
    client, stop, answers = Client(server), threading.Event(), []

    def write() -> None:
        while not stop.is_set():
            answers.append(client.say("INSERT INTO ticks(a, b) VALUES(1, 1)"))

    writing = threading.Thread(target=write)
    writing.start()
    try:
        for _ in range(5):
            before = int(server.sql("SELECT count(*) FROM ticks"))
            step = p.step(agent(server, "DELETE FROM ticks; DROP VIEW rich"))
            p.undo(step)
            check("under constant writes: rows and view are back",
                  int(server.sql("SELECT count(*) FROM ticks")) >= before and server.sql("SELECT 1 FROM rich LIMIT 1"))
    finally:
        stop.set()
        writing.join()
        client.close()
    check(f"none of the program's {len(answers)} writes failed", not any(answers), [a for a in answers if a][:3])


def test_kill(server: Server, p: Project) -> None:
    """kill -9 of the undo process while it changes files and database."""
    server.sql("CREATE TABLE big AS SELECT i, repeat('x', 200) AS v FROM generate_series(1, 60000) i")
    for number in range(300):
        p.write(f"d/f{number}", f"{number}\n")
    old = (server.picture(), p.picture())
    p.step(f"rm -r d; {agent(server, 'UPDATE big SET v=NULL; DROP TABLE orders CASCADE')}")
    new = (server.picture(), p.picture())
    started = time.monotonic()
    p.undo("last")
    took = time.monotonic() - started
    p.undo("redo")
    kinds = []
    for number in range(8):
        pid = p.pid()
        timer = threading.Timer(took * (number + 0.5) / 8, os.kill, (pid, signal.SIGKILL))
        timer.start()
        try:
            p.ask("undo", to="last")
        except (OSError, ValueError, p.gone):
            pass  # killed under it, as intended
        timer.join()
        p.wait_gone(pid)
        p.hook("start", {"source": "startup"})
        p.ask("status")
        now = (server.picture(), p.picture())
        if now == old:
            kinds.append("undone")
            p.undo("redo")
        elif now == new:
            kinds.append("as before")
        else:
            check(f"kill -9 after {took * (number + 0.5) / 8:.2f} s", False, differences(new[1], now[1])[:600]
                  + f"\ndatabase as before: {now[0] == new[0]}, undone: {now[0] == old[0]}")
            return
    check(f"kill -9 at 8 moments: files and database whole and together ({kinds.count('as before')} cut off)", True)
    p.undo("last")
    check("the undo works after that", (server.picture(), p.picture()) == old)


def test_dropped_database(server: Server, p: Project) -> None:
    old = server.picture()
    step = p.step(agent(server, "DROP DATABASE app WITH (FORCE)", "postgres"))
    check("the database is gone", server.sql("SELECT 1 FROM pg_database WHERE datname='app'", "postgres") == "")
    p.undo(step)
    same("a dropped database is back", old, server.picture())
    p.undo("redo")
    check("a redo drops it again", server.sql("SELECT 1 FROM pg_database WHERE datname='app'", "postgres") == "")
    p.undo("last")
    same("and an undo brings it back again", old, server.picture())


def test_failed_undo(server: Server, p: Project) -> None:
    """An undo that cannot go through leaves the numbers of new rows alone: they do not roll back with the rest."""
    server.sql("CREATE TABLE t(id serial PRIMARY KEY, v text); INSERT INTO t(v) VALUES('a'), ('b')")
    held = p.root / "local.db"
    with closing(sqlite3.connect(held)) as db:
        db.executescript("CREATE TABLE s(v); INSERT INTO s VALUES('old')")
    p.step("true")
    code = 'import sqlite3; c=sqlite3.connect("local.db"); c.execute("UPDATE s SET v=1"); c.commit()'
    step = p.step(agent(server, "UPDATE t SET v='agent' WHERE id=1") + f"; {sys.executable} -c '{code}'")
    for _ in range(20):
        server.sql("INSERT INTO t(v) VALUES('user')")
    old = server.numbers()
    with closing(sqlite3.connect(held, isolation_level=None)) as app:
        app.execute("BEGIN IMMEDIATE")
        app.execute("INSERT INTO s VALUES('pending')")
        found = p.ask("undo", to=step)
        app.execute("ROLLBACK")
    check("an undo that a locked file stops says so", "error" in found, found)
    check("it leaves the sequences where they were", server.numbers() == old, (old, server.numbers()))
    server.sql("INSERT INTO t(v) VALUES('next')")
    done = p.undo(step)
    check("the next try puts the rows back", server.sql("SELECT string_agg(v, ',' ORDER BY id) FROM t") == "a,b")
    copies = [Path(copy["copy"]).read_text(encoding="utf-8", errors="replace") for copy in done.get("saved", [])]
    check("and the rows of the program are in a copy it names", any("23\tnext" in copy for copy in copies), done)
    server.sql("INSERT INTO t(v) VALUES('later')")
    check("a new row gets a number that no row ever had", server.sql("SELECT max(id) FROM t") == "24",
          server.sql("SELECT * FROM t"))


def test_rules(server: Server, work: Path) -> None:
    """A rule on the table must not decide what an undo writes."""
    server.sql("CREATE ROLE ruled LOGIN PASSWORD 's3cret'", "postgres")
    server.sql("CREATE DATABASE ruled OWNER ruled", "postgres")
    server.sql("SET SESSION AUTHORIZATION ruled; CREATE TABLE u(id int, v text); INSERT INTO u VALUES(1, 'a'), (2, 'b');"
               " CREATE RULE keep AS ON DELETE TO u DO INSTEAD NOTHING;"
               " CREATE FUNCTION odd() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN RETURN NULL; END$$;"
               " CREATE TABLE w(id int); CREATE TRIGGER no_insert BEFORE INSERT ON w FOR EACH ROW EXECUTE FUNCTION odd()",
               "ruled")
    for user in ("ruled", "boss"):
        url = server.url("ruled").replace("boss", user)
        with Project(work, f"ruled-{user}", f'[undo]\ndatabases = ["{url}"]\n') as p:
            p.databases = True
            old = server.picture("ruled")
            step = p.step(agent(server, "UPDATE u SET v='x'; INSERT INTO u VALUES(3, 'c')", "ruled"))
            check(f"a rule against deletes, as {user}: changed", old != server.picture("ruled"))
            found = p.ask("undo", to=step)
            same(f"a rule against deletes, as {user}: undone all the same ({found.get('error', 'no error')})", old,
                 server.picture("ruled"))


def test_read_back(server: Server, work: Path) -> None:
    """When the database would not hold the saved rows after all, the undo is taken back and says so."""
    server.sql("CREATE DATABASE lossy", "postgres")
    server.sql("CREATE TABLE t(v numeric(6,3)); INSERT INTO t VALUES(1.234)", "lossy")
    with Project(work, "lossy", f'[undo]\ndatabases = ["{server.url("lossy")}"]\n') as p:
        p.databases = True
        p.step("true")
        step = p.step(agent(server, "DELETE FROM t", "lossy"))
        # A catalog change behind every definition's back stands for whatever makes a server store something else.
        server.sql("SET allow_system_table_mods=on; UPDATE pg_attribute SET atttypmod=(6<<16)+1+4"
                   " WHERE attrelid='t'::regclass AND attname='v'", "lossy")
        found = p.ask("undo", to=step)
        rows = server.sql("SELECT v FROM t", "lossy")
        check("a row comes back exactly, or the undo says it cannot and changes nothing",
              rows == ("" if "error" in found else "1.234"), (found, rows))


def test_rows_between(server: Server, work: Path) -> None:
    """What a program writes after the undo's commit is in no copy, so taking the undo back must not remove it."""
    server.sql("CREATE DATABASE between_", "postgres")
    server.sql("CREATE TABLE t(v text); INSERT INTO t VALUES('old')", "between_")
    store = undo_store.Store(str(work / "between"))
    known: dict = {}
    databases = undo_databases.Databases(store, SimpleNamespace(current=known.get), str(work), {
        "databases": [server.url("between_")], "database_mb": 100})
    databases.discover()
    path = next(iter(databases.known))
    with databases.hold([path], False) as change:
        then = change.images[path]
    server.sql("UPDATE t SET v='agent'", "between_")
    with databases.hold([path], False) as change:
        now = known[path] = change.images[path]
    copies = str(work / "copies")
    with databases.hold([path], False) as change:
        change.grips[path].load = lambda _saved, _table: None    # stands for a server that keeps something else
        try:
            change.prepare([(path, now, then)])
            said = ""
        except undo_wire.ServerError as error:
            said = str(error)
    check("rows that did not come back as they were stop the undo", "did not take the rows" in said, said)
    check("which leaves everything as it was", server.sql("SELECT v FROM t", "between_") == "agent")
    for later in (False, True):
        with databases.hold([path], False) as change:
            change.prepare([(path, now, then)])
            change.commit()
            check("the undo is visible", server.sql("SELECT v FROM t", "between_") == "old")
            if later:
                server.sql("INSERT INTO t VALUES('customer')", "between_")
            change.revert(copies)
        rows = server.sql("SELECT string_agg(v, ',' ORDER BY v) FROM t", "between_")
        if later:
            named = [word for word in " ".join(change.failed).split() if word.endswith(".sql")]
            check("rows written since the commit stay", rows == "customer,old", (rows, change.failed))
            check("and the state from before is in a file it names", named and "agent" in Path(named[0]).read_text(
                encoding="utf-8"), change.failed)
        else:
            check("without such rows it goes back", rows == "agent" and not change.failed, (rows, change.failed))
    server.sql("ALTER DATABASE between_ ALLOW_CONNECTIONS false", "postgres")
    found = databases.put_back([[path, now.id, 0]], copies, False)
    check("a crash before the end of a database leaves it open", not found and server.sql(
        "SELECT count(*) FROM t", "between_") == "2", found)
    found = databases.put_back(json.loads(undo_databases.plan_text([(path, now, then)])), copies, True)
    check("after a crash too, rows written since stay and are named", len(found) == 1 and "customer" in server.sql(
        "SELECT * FROM t", "between_"), found)
    databases.close()
    store.close()


def test_no_way_in(server: Server, work: Path) -> None:
    with Project(work, "wrong", f'[undo]\ndatabases = ["{server.url(password="wrong")}"]\n') as p:
        p.write("a.txt", "one\n")
        step = p.step("echo two > a.txt")
        said = p.cli("status")
        check("a wrong password is said, without the password", "password" in said.stdout.lower()
              and "wrong@" not in said.stdout + said.stderr, said.stdout)
        p.undo(step)
        check("files are still covered", p.read("a.txt") == "one\n")
    with Project(work, "small", f'[undo]\ndatabases = ["{server.url()}"]\ndatabase_mb = 1\n') as p:
        p.step("true")
        said = p.cli("status").stdout
        check("a database over the limit is reported", "database_mb" in said, said)


def test_ordinary_user(server: Server, work: Path) -> None:
    """The owner of a database who is not an administrator: triggers and foreign keys cannot just be switched off."""
    server.sql("CREATE ROLE plain LOGIN PASSWORD 's3cret'", "postgres")
    server.sql("CREATE DATABASE plain OWNER plain", "postgres")
    server.sql("SET SESSION AUTHORIZATION plain; CREATE TABLE a(id int PRIMARY KEY); CREATE TABLE n(t text);"
               " CREATE TABLE b(a int CONSTRAINT to_a REFERENCES a ON DELETE CASCADE DEFERRABLE);"
               " COMMENT ON CONSTRAINT to_a ON b IS 'why';"
               " CREATE FUNCTION f() RETURNS trigger LANGUAGE plpgsql AS"
               " $$BEGIN INSERT INTO public.n VALUES('fired'); RETURN NULL; END$$;"
               " CREATE TRIGGER fires AFTER INSERT OR DELETE ON a FOR EACH STATEMENT EXECUTE FUNCTION f();"
               " INSERT INTO a SELECT generate_series(1, 50); INSERT INTO b SELECT id FROM a", "plain")
    url = server.url("plain").replace("boss", "plain")
    with Project(work, "plain", f'[undo]\ndatabases = ["{url}"]\n') as p:
        p.databases = True
        for name, text in {"rows": "DELETE FROM a WHERE id>3; DELETE FROM n",
                           "tables": "DROP TABLE a CASCADE; ALTER TABLE b ADD x int; CREATE SCHEMA z"}.items():
            old = server.picture("plain")
            step = p.step(agent(server, f"SET SESSION AUTHORIZATION plain; {text}", "plain"))
            check(f"an ordinary user, {name}: changed", old != server.picture("plain"))
            done = p.undo(step)
            same(f"an ordinary user, {name}: undone", old, server.picture("plain"))
            check(f"an ordinary user, {name}: without remarks", not done.get("notes"), done)


def test_secrets(server: Server, p: Project) -> None:
    found = [path for path in p.home.rglob("*") if path.is_file() and b"s3cret" in path.read_bytes()]
    check("the address with its password is not in the store", not found, found)


def body(work: Path) -> None:
    os.environ["TEST_DB_PASSWORD"] = "s3cret"
    bin_dir = binaries()
    if bin_dir is None:
        not_run("no Postgres server programs were found")
    server = Server(work, bin_dir)
    chosen = sys.argv[1:]
    try:
        server.sql("CREATE DATABASE app", "postgres")
        server.sql(SCHEMA)
        with Project(work, "live", f'[undo]\ndatabases = ["{server.url()}"]\n') as p:
            p.databases = True
            for name, test in list(globals().items()):
                if name.startswith("test_") and name not in ALONE and (
                        not chosen or name in chosen):
                    test(server, p)
        for name in ALONE:
            if not chosen or name in chosen:
                globals()[name](server, work)
    finally:
        server.close()


if __name__ == "__main__":
    sys.exit(run("test-undo-postgres-", body, lambda: (passed, failed)))
