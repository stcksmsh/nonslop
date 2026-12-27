"""`nonslop undo` on a throwaway MySQL or MariaDB server with programs connected to it.
Run: python3 tests/test_undo_mysql.py. It uses the first mysqld or mariadbd, and the mysql client, on PATH; without
them it says NOT RUN and exits with 77, which is no pass. What the database holds is read with the mysql client, never with the code under test."""
import json
import os
import re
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

passed = failed = 0
ALONE = ("test_logins", "test_rows_between")    # with projects of their own
DIGITS = "CREATE TABLE digits(d int); INSERT INTO digits VALUES (0),(1),(2),(3),(4),(5),(6),(7),(8),(9);"
SCHEMA = r"""
CREATE TABLE people(id int AUTO_INCREMENT PRIMARY KEY, name varchar(100) NOT NULL UNIQUE, mood enum('sad','ok') DEFAULT 'ok',
  born date, raw varbinary(20), data json, score decimal(8,2), f float, d double, bits bit(5), at timestamp(3) NULL,
  years year, tags set('a','b'), upper_name varchar(100) GENERATED ALWAYS AS (upper(name)) STORED,
  low varchar(100) GENERATED ALWAYS AS (lower(name)) VIRTUAL, place point, KEY (born)) COMMENT 'all of them';
CREATE TABLE orders(id bigint UNSIGNED AUTO_INCREMENT PRIMARY KEY, person int NOT NULL, note text,
  CONSTRAINT to_person FOREIGN KEY (person) REFERENCES people(id) ON DELETE CASCADE, CHECK (note <> 'bad'));
CREATE TABLE `Odd ``n`` t`(`a b` text, `select` int);
CREATE TABLE logs(day date NOT NULL, line text) PARTITION BY RANGE (YEAR(day))
  (PARTITION p0 VALUES LESS THAN (2020), PARTITION p1 VALUES LESS THAN MAXVALUE);
CREATE TABLE changes(what varchar(20), n int);
CREATE TABLE only_made(b int DEFAULT 2, a int GENERATED ALWAYS AS (1) VIRTUAL) CHARACTER SET latin1;
CREATE TABLE west(t varchar(20)) CHARACTER SET latin1;
CREATE TRIGGER orders_in AFTER INSERT ON orders FOR EACH ROW INSERT INTO changes VALUES ('in', NEW.id);
DELIMITER ;;
CREATE TRIGGER orders_out BEFORE DELETE ON orders FOR EACH ROW BEGIN INSERT INTO changes VALUES ('out', OLD.id); END;;
CREATE PROCEDURE clear_it(IN most int) BEGIN DELETE FROM changes WHERE n < most; END;;
CREATE FUNCTION twice(a int) RETURNS int DETERMINISTIC RETURN a * 2;;
DELIMITER ;
CREATE VIEW b_rich AS SELECT id, name, 'ünï' AS word FROM people WHERE score > 10;
CREATE VIEW a_richer AS SELECT * FROM b_rich WHERE id > twice(50);
CREATE EVENT nightly ON SCHEDULE EVERY 1 DAY STARTS '2035-01-01 00:00:00' DO DELETE FROM changes;
INSERT INTO people(name, mood, born, raw, data, score, f, d, bits, at, years, tags, place)
  SELECT CONCAT('p', i), IF(i % 2, 'sad', NULL), DATE_ADD('2000-01-01', INTERVAL i DAY), UNHEX(LPAD(HEX(i), 8, '0')),
  JSON_OBJECT('i', i), i / 3, i / 7, i / 7e200, i % 32, '2020-01-01 01:02:03.456', 2000 + i % 90, 'a,b', POINT(i, 1.5)
  FROM (SELECT a.d + 10 * b.d + 100 * c.d + 1 AS i FROM digits a, digits b, digits c) n WHERE i <= 300 ORDER BY i;
INSERT INTO people(name) VALUES ('tab\there\nline \\N '' \0 \Z ünï 😀');
INSERT INTO orders(person, note) SELECT 1 + (a.d + b.d * 10 + c.d * 7) % 300, NULLIF(CONCAT('n', b.d), 'n5')
  FROM digits a, digits b, digits c, digits e WHERE e.d < 2;
INSERT INTO `Odd ``n`` t` VALUES ('x', 1), (NULL, NULL);
INSERT INTO logs VALUES ('2019-02-02', 'a'), ('2020-03-03', 'b');
INSERT INTO only_made(b) VALUES (4);
INSERT INTO west VALUES ('é');
"""


def check(name: str, condition: object, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{detail}")


class Server:
    """Never runs as root: under root it gets a user namespace in which it is somebody else."""

    def __init__(self, work: Path, program: str) -> None:
        self.data, self.maria = work / "data", "maria" in os.path.basename(os.path.realpath(program))
        base = Path(os.path.realpath(program)).parent.parent
        share = next(path for path in (base / "share/mysql", base / "share/mariadb", base / "share") if path.exists())
        as_user = ["unshare", "-U", "--map-user=1000", "--map-group=1000"] if os.geteuid() == 0 else []
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.env = {**os.environ, "MYSQL_PWD": "s3cret"}
        self.socket = work / "my.sock"
        words = [*as_user, program, "--no-defaults", f"--datadir={self.data}", f"--basedir={base}",
                 f"--lc-messages-dir={share}", f"--character-sets-dir={share / 'charsets'}",
                 f"--plugin-dir={base / 'lib/mysql/plugin'}", f"--tmpdir={work}"]
        self.log = (work / "my.log").open("wb")
        if self.maria:
            (self.data / "mysql").mkdir(parents=True)
            files = ["mysql_system_tables.sql", "mysql_performance_tables.sql", "mysql_system_tables_data.sql"]
            text = b"use mysql;\n" + b"\n".join((share / name).read_bytes() for name in files)
            subprocess.run([*words, "--bootstrap", "--skip-grant-tables"], input=text, check=True, stdout=self.log,
                           stderr=self.log)
        else:
            subprocess.run([*words, "--initialize-insecure"], check=True, stdout=self.log, stderr=self.log)
        # Statements the server runs itself: the two servers name and admit their first user in different ways.
        first = work / "first.sql"
        first.write_text("CREATE USER boss@'%' IDENTIFIED BY 's3cret';\n"
                         "GRANT ALL ON *.* TO boss@'%' WITH GRANT OPTION;\n")
        self.process = subprocess.Popen(
            [*words, f"--socket={self.socket}", f"--port={self.port}", "--bind-address=127.0.0.1",
             "--innodb-flush-log-at-trx-commit=0", f"--init-file={first}", "--secure-file-priv=",
             *([] if self.maria else ["--mysqlx=OFF"])], stdout=self.log, stderr=self.log)
        for _ in range(600):
            if self.process.poll() is not None:
                break
            if self.sql("SELECT 1", "", ok=False) == "1":
                return
            time.sleep(0.1)
        raise RuntimeError((work / "my.log").read_text(errors="replace")[-3000:])

    def client(self, database: str, user: str = "boss") -> list[str]:
        return ["mysql", "--no-defaults", "-NBn", "--binary-as-hex", "--default-character-set=utf8mb4", "-h", "127.0.0.1",
                "-P", str(self.port), "-u", user, *([database] if database else [])]

    def sql(self, text: str, database: str = "app", ok: bool = True) -> str:
        done = subprocess.run(self.client(database), input=text, text=True, capture_output=True, env=self.env, check=False)
        if ok and done.returncode:
            raise RuntimeError(done.stderr)
        return done.stdout.strip()

    def url(self, database: str = "app", user: str = "boss", password: str = "$TEST_DB_PASSWORD") -> str:
        return f"mysql://{user}:{password}@127.0.0.1:{self.port}/{database}"

    def picture(self, database: str = "app") -> dict[str, list[str]]:
        """Every definition and every row, as the mysql client shows them."""
        kinds = {"TABLE": ("TABLES", "TABLE", " AND TABLE_TYPE<>'VIEW'"), "VIEW": ("VIEWS", "TABLE", ""),
                 "TRIGGER": ("TRIGGERS", "TRIGGER", ""), "EVENT": ("EVENTS", "EVENT", ""),
                 "PROCEDURE": ("ROUTINES", "ROUTINE", " AND ROUTINE_TYPE='PROCEDURE'"),
                 "FUNCTION": ("ROUTINES", "ROUTINE", " AND ROUTINE_TYPE='FUNCTION'")}
        asked = ["SELECT '=== database'", f"SHOW CREATE DATABASE `{database}`"]
        for kind, (view, word, more) in kinds.items():
            names = self.sql(f"SELECT {word}_NAME FROM information_schema.{view} WHERE {word}_SCHEMA='{database}'{more}")
            for name in sorted(filter(None, names.split("\n"))):
                quoted = "`" + name.replace("`", "``") + "`"
                asked += [f"SELECT '=== {kind} {name}'", f"SHOW CREATE {kind} {quoted}"]
                if kind == "TABLE":
                    asked += [f"SELECT '=== rows of {name}'", f"SELECT * FROM {quoted}"]
        found: dict[str, list[str]] = {}
        for line in self.sql(";\n".join(asked), database).split("\n"):
            if line.startswith("=== "):
                name, rows = line, []
                found[name] = rows
            else:  # the last column of a trigger is the time at which it was made
                rows.append(line.rpartition("\t")[0] if name.startswith("=== TRIGGER")
                            else re.sub(r"( ENGINE=\w+) AUTO_INCREMENT=\d+", r"\1", line))
        return {name: sorted(rows) for name, rows in found.items()}

    def numbers(self, database: str = "app") -> dict[str, int]:
        """The next number of each table. An undo may leave them further on than they were, never less far."""
        names = self.sql("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_TYPE='BASE TABLE'"
                         f" AND TABLE_SCHEMA='{database}'").split("\n")
        found = {}
        for name in filter(None, names):
            quoted = "`" + name.replace("`", "``") + "`"
            count = re.search(r" ENGINE=\w+ AUTO_INCREMENT=(\d+)", self.sql(f"SHOW CREATE TABLE {quoted}", database))
            found[name] = int(count[1]) if count else 0
        return found

    def close(self) -> None:
        self.process.send_signal(signal.SIGTERM)
        self.process.wait(60)
        self.log.close()


class Client:
    """A program with one connection for its whole life."""

    def __init__(self, server: Server) -> None:
        self.process = subprocess.Popen([*server.client("app"), "--force"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True, env=server.env)

    def say(self, text: str) -> str:
        self.process.stdin.write(f"{text};\nSELECT '=done=';\n")
        self.process.stdin.flush()
        lines = []
        while (line := self.process.stdout.readline()) and line != "=done=\n":
            lines.append(line.rstrip("\n"))
        return "\n".join(lines)

    def close(self) -> None:
        self.process.stdin.close()
        self.process.wait(20)


def agent(server: Server, text: str, database: str = "app", user: str = "boss") -> str:
    """The shell command with which the agent changes the database."""
    quoted = text.replace("'", "'\\''")
    return f"export MYSQL_PWD=$TEST_DB_PASSWORD; echo '{quoted}' | {' '.join(server.client(database, user))}"


def same(name: str, old: dict, new: dict) -> None:
    check(name, old == new, "\n".join(f"{key[:200]}\n   was {str(old.get(key))[:1500]}\n   is  {str(new.get(key))[:1500]}"
                                      for key in {**old, **new} if old.get(key) != new.get(key)))


def test_rows_and_definitions(server: Server, p: Project) -> None:
    client = Client(server)
    connection = client.say("SELECT CONNECTION_ID()")
    client.say("PREPARE mine FROM 'SELECT count(*) FROM orders'")
    p.write("a.txt", "one\n")
    changes = {
        "rows without triggers": "UPDATE logs SET line='z'; DELETE FROM changes",
        "rows deleted": "DELETE FROM people WHERE id<200",
        "rows updated": "UPDATE people SET name=CONCAT(name, '!'), raw=NULL, f=f+1, bits=1, place=NULL",
        "everything truncated": "SET foreign_key_checks=0; TRUNCATE people; TRUNCATE orders; TRUNCATE logs",
        "the next number moved": "ALTER TABLE people AUTO_INCREMENT=9000",
        "a table dropped": "SET foreign_key_checks=0; DROP TABLE people",
        "a column added and one dropped": "ALTER TABLE orders ADD extra int DEFAULT 4; ALTER TABLE people DROP tags",
        "things created": "CREATE TABLE more AS SELECT * FROM orders; CREATE VIEW v2 AS SELECT 1",
        "objects dropped": "DROP VIEW b_rich; DROP TRIGGER orders_out; DROP PROCEDURE clear_it; DROP FUNCTION twice;"
                           " DROP EVENT nightly",
        "another character set": "ALTER DATABASE app CHARACTER SET latin1; ALTER TABLE west CONVERT TO CHARACTER SET utf8mb4",
    }
    for name, text in changes.items():
        old, numbers = server.picture(), server.numbers()
        step = p.step(f"echo two > a.txt; {agent(server, text)}")
        new, moved = server.picture(), server.numbers()
        if old == new and numbers == moved:
            check(f"{name}: the change happened", False)
            continue
        p.undo(step)
        same(f"{name}: undone", old, server.picture())
        there = server.numbers()
        behind = {key: (last, moved.get(key), there[key]) for key, last in numbers.items()
                  if there[key] < max(last, moved.get(key, 0))}
        check(f"{name}: no table hands out a number twice", not behind, behind)
        check(f"{name}: the file went back with it", p.read("a.txt") == "one\n")
        p.undo("redo")
        same(f"{name}: and redone", new, server.picture())
        p.undo("last")
        same(f"{name}: and undone once more", old, server.picture())
    check("the client kept its connection", client.say("SELECT CONNECTION_ID()") == connection)
    check("its prepared statement still works", client.say("EXECUTE mine") == "2000", client.say("EXECUTE mine"))
    said = client.say("INSERT INTO people(name) VALUES('new'); SELECT LAST_INSERT_ID() - MAX(id) FROM people WHERE name<>'new'")
    check("and it can write", said.isdigit() and int(said) > 0, said)
    client.close()


def test_later_writes(server: Server, p: Project) -> None:
    """What programs wrote after the step goes back too, so a copy of it is kept and named."""
    step = p.step(agent(server, "DELETE FROM orders"))
    server.sql("INSERT INTO people(name) VALUES('a person came later')")
    done = p.undo(step)
    copies = [copy["copy"] for copy in done.get("saved", [])
              if b"a person came later" in Path(copy["copy"]).read_bytes()]
    check("later rows are kept in a copy", copies, str(done)[:800])
    check("the rows of the step are back", server.sql("SELECT count(*) FROM orders") == "2000")
    if copies:
        server.sql("CREATE DATABASE other", "")
        with open(copies[0], "rb") as handle:
            loaded = subprocess.run(server.client("other"), env=server.env, stdin=handle, capture_output=True, check=False)
        check("and the mysql client can load that copy", loaded.returncode == 0 and server.sql(
            "SELECT count(*) FROM people WHERE name='a person came later'", "other") == "1", loaded.stderr[:500])
        server.sql("DROP DATABASE other", "")


def test_failed_undo(server: Server, p: Project) -> None:
    """An undo that cannot go through leaves rows and the numbers of new rows alone."""
    server.sql("CREATE TABLE f(id int AUTO_INCREMENT PRIMARY KEY, v text); INSERT INTO f(v) VALUES('a'), ('b')")
    held = p.root / "local.db"
    with closing(sqlite3.connect(held)) as db:
        db.executescript("CREATE TABLE s(v); INSERT INTO s VALUES('old')")
    p.step("true")
    code = 'import sqlite3; c=sqlite3.connect("local.db"); c.execute("UPDATE s SET v=1"); c.commit()'
    step = p.step(agent(server, "UPDATE f SET v='agent' WHERE id=1") + f"; {sys.executable} -c '{code}'")
    server.sql("INSERT INTO f(v) VALUES('user')")
    old = server.numbers(), server.picture()
    with closing(sqlite3.connect(held, isolation_level=None)) as app:
        app.execute("BEGIN IMMEDIATE")
        app.execute("INSERT INTO s VALUES('pending')")
        found = p.ask("undo", to=step)
        app.execute("ROLLBACK")
    check("an undo that a locked file stops says so", "error" in found, found)
    check("it leaves the database as it was", (server.numbers(), server.picture()) == old)
    done = p.undo(step)
    check("the next try puts the rows back", server.sql("SELECT GROUP_CONCAT(v ORDER BY id) FROM f") == "a,b")
    copies = [Path(copy["copy"]).read_bytes() for copy in done.get("saved", [])]
    check("and the row of the program is in a copy it names", any(b"(3,'user')" in copy for copy in copies), done)
    server.sql("INSERT INTO f(v) VALUES('later')")
    check("a new row gets a number that no row ever had", server.sql("SELECT max(id) FROM f") == "4")


def test_rows_between(server: Server, work: Path) -> None:
    """What a program writes after the undo's commit is in no copy, so taking the undo back must not remove it."""
    server.sql("CREATE DATABASE between_", "")
    server.sql("CREATE TABLE t(v varchar(20)); CREATE TABLE u(a int); INSERT INTO t VALUES('old')", "between_")
    store = undo_store.Store(str(work / "between"))
    known: dict = {}
    databases = undo_databases.Databases(store, SimpleNamespace(current=known.get), str(work), {
        "databases": [server.url("between_")], "database_mb": 100})
    databases.discover()
    path = next(iter(databases.known))
    with databases.hold([path], False) as change:
        then = change.images[path]
    copies = str(work / "copies")
    for kind, text in {"rows": "UPDATE t SET v='agent'", "definitions": "UPDATE t SET v='agent'; DROP TABLE u"}.items():
        server.sql(text, "between_")
        with databases.hold([path], False) as change:
            now = known[path] = change.images[path]
        with databases.hold([path], False) as change:
            change.grips[path].refill = lambda *_names, **_more: None   # stands for a server that keeps something else
            try:
                change.prepare([(path, now, then)])
                change.commit()
                said = ""
            except undo_databases.ServerError as error:
                said = str(error)
        check(f"{kind}: rows that did not come back as they were stop the undo", "did not take the rows" in said, said)
        check(f"{kind}: and the rows are as they were", server.sql("SELECT v FROM t", "between_") == "agent")
        for later in (False, True):
            with databases.hold([path], False) as change:
                change.prepare([(path, now, then)])
                change.commit()
                change.grips[path].close()  # programs are let in, and something after that fails
                check(f"{kind}: the undo is visible", server.sql("SELECT v FROM t", "between_") == "old")
                if later:
                    server.sql("INSERT INTO t VALUES('customer')", "between_")
                change.revert(copies)
            rows = server.sql("SELECT GROUP_CONCAT(v ORDER BY v) FROM t", "between_")
            if later:
                named = [word for word in " ".join(change.failed).split() if word.endswith(".sql")]
                check(f"{kind}: rows written since the commit stay", rows == "customer,old", (rows, change.failed))
                check(f"{kind}: and the state from before is in a file it names", named and "agent" in Path(
                    named[0]).read_text(encoding="utf-8"), change.failed)
            else:
                check(f"{kind}: without such rows it goes back", rows == "agent" and not change.failed,
                      (rows, change.failed))
        found = databases.put_back(json.loads(undo_databases.plan_text([(path, now, then)])), copies, True)
        check(f"{kind}: after a crash too, rows written since stay and are named", len(found) == 1
              and "customer" in server.sql("SELECT * FROM t", "between_"), found)
        server.sql("DELETE FROM t WHERE v='customer'", "between_")
    databases.close()
    store.close()


def test_somebody_in_a_transaction(server: Server, p: Project) -> None:
    client = Client(server)
    p.write("a.txt", "one\n")
    step = p.step(f"echo two > a.txt; {agent(server, 'DELETE FROM changes')}")
    client.say("BEGIN; UPDATE people SET score=0 WHERE id=1")
    started = time.monotonic()
    found = p.ask("undo", to=step)
    took = time.monotonic() - started
    check("a program in the middle of a transaction stops the undo, in words", "transaction" in found.get("error", ""), found)
    check("within 15 seconds", took < 15, took)
    check("and nothing changed", p.read("a.txt") == "two\n" and server.sql("SELECT count(*) FROM changes") == "0")
    client.say("COMMIT")
    check("the program could commit", client.say("SELECT score FROM people WHERE id=1") == "0.00")
    p.undo(step)
    check("then the undo works", p.read("a.txt") == "one\n" and server.sql("SELECT count(*) FROM changes") != "0")
    client.close()


def test_constant_writes(server: Server, p: Project) -> None:
    server.sql("CREATE TABLE ticks(n bigint AUTO_INCREMENT PRIMARY KEY, a int, b int)")
    client, stop, answers = Client(server), threading.Event(), []

    def write() -> None:
        while not stop.is_set():
            answers.append(client.say("INSERT INTO ticks(a, b) VALUES(1, 1)"))

    writing = threading.Thread(target=write)
    writing.start()
    try:
        for text in ("DELETE FROM ticks", "DELETE FROM ticks; DROP VIEW a_richer", "DELETE FROM ticks"):
            before = int(server.sql("SELECT count(*) FROM ticks"))
            step = p.step(agent(server, text))
            p.undo(step)
            rows, seen = server.sql("SELECT count(*) FROM ticks"), server.sql("SELECT count(*) FROM a_richer")
            check("under constant writes: rows and view are back", int(rows) >= before and int(seen),
                  f"{before} rows before, {rows} now; the view shows {seen}")
    finally:
        stop.set()
        writing.join()
        client.close()
    check(f"none of the program's {len(answers)} writes failed", not any(answers), [a for a in answers if a][:3])


def test_kill(server: Server, p: Project) -> None:
    """kill -9 of the undo process while it changes files and database."""
    server.sql("CREATE TABLE big AS SELECT a.id * 1000 + b.id AS i, REPEAT('x', 200) AS v FROM people a, people b"
               " WHERE a.id <= 200 AND b.id <= 300")
    for number in range(300):
        p.write(f"d/f{number}", f"{number}\n")
    old = (server.picture(), p.picture())
    p.step(f"rm -r d; {agent(server, 'UPDATE big SET v=NULL; DROP TABLE orders')}")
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
    step = p.step(agent(server, "DROP DATABASE app", ""))
    gone = "SELECT count(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='app'"
    check("the database is gone", server.sql(gone, "") == "0")
    p.undo(step)
    same("a dropped database is back", old, server.picture())
    p.undo("redo")
    check("a redo drops it again", server.sql(gone, "") == "0")
    p.undo("last")
    same("and an undo brings it back again", old, server.picture())


def test_logins(server: Server, work: Path) -> None:
    """Each login method of the server, also for a user the server has not seen since it started."""
    methods = {"first": "BY 's3cret'", "native": "VIA mysql_native_password USING PASSWORD('s3cret')" if server.maria
               else "WITH mysql_native_password BY 's3cret'"}
    server.sql("CREATE DATABASE small; CREATE TABLE small.t(a int); INSERT INTO small.t VALUES (1)", "")
    for user, method in methods.items():
        server.sql(f"CREATE USER {user}@'%' IDENTIFIED {method}; GRANT ALL ON small.* TO {user}@'%'", "")
        with Project(work, user, f'[undo]\ndatabases = ["{server.url("small", user)}"]\n') as p:
            p.databases = True
            old = server.picture("small")
            step = p.step(agent(server, "DELETE FROM t; CREATE TABLE u(b int)", "small"))
            p.undo(step)
            same(f"login {user}, a user with rights on one database only", old, server.picture("small"))
    with Project(work, "wrong", f'[undo]\ndatabases = ["{server.url(password="wrong")}"]\n') as p:
        p.write("a.txt", "one\n")
        step = p.step("echo two > a.txt")
        said = p.cli("status")
        check("a wrong password is said, without the password", "password" in said.stdout.lower()
              and "wrong@" not in said.stdout + said.stderr, said.stdout)
        p.undo(step)
        check("files are still covered", p.read("a.txt") == "one\n")


def body(work: Path) -> None:
    os.environ["TEST_DB_PASSWORD"] = "s3cret"
    program = shutil.which("mysqld") or shutil.which("mariadbd")
    if program is None or shutil.which("mysql") is None:
        not_run("neither a MySQL nor a MariaDB server with the mysql client is on PATH")
    print(subprocess.run([program, "--version"], capture_output=True, text=True, check=True).stdout.strip())
    server = Server(work, program)
    chosen = sys.argv[1:]
    try:
        server.sql("CREATE DATABASE app CHARACTER SET utf8mb4", "")
        server.sql(DIGITS + SCHEMA)
        with Project(work, "live", f'[undo]\ndatabases = ["{server.url()}"]\n') as p:
            p.databases = True
            for name, test in list(globals().items()):
                if name.startswith("test_") and name not in ALONE and (not chosen or name in chosen):
                    test(server, p)
        for name in ALONE:
            if not chosen or name in chosen:
                globals()[name](server, work)
    finally:
        server.close()


if __name__ == "__main__":
    sys.exit(run("test-undo-mysql-", body, lambda: (passed, failed)))
