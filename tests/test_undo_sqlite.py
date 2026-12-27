"""`nonslop undo` on SQLite databases that a running application holds open. Run: python3 tests/test_undo_sqlite.py"""
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from harness import run
from undo_lab import PY, Project

passed = failed = 0

# An application with one connection for its whole life: a line `add N` writes, `read` answers with what it sees.
APP = """
import json, sqlite3, sys
db = sqlite3.connect(sys.argv[1], timeout=20, isolation_level=None)
db.execute(f"PRAGMA journal_mode={sys.argv[2]}")
for line in sys.stdin:
    word, _, rest = line.strip().partition(" ")
    try:
        if word == "read":
            print(json.dumps([row[0] for row in db.execute("SELECT v FROM t ORDER BY v")]), flush=True)
        else:
            db.execute(rest)
            print("ok", flush=True)
    except sqlite3.Error as error:
        print(f"error {error}", flush=True)
"""


def check(name: str, condition: object, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{detail}")


class App:
    def __init__(self, path: Path, mode: str) -> None:
        self.process = subprocess.Popen([PY, "-c", APP, str(path), mode], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, text=True)

    def say(self, line: str) -> str:
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()
        return self.process.stdout.readline().strip()

    def values(self) -> list:
        answer = self.say("read")
        return json.loads(answer) if answer.startswith("[") else [answer]

    def close(self) -> None:
        self.process.stdin.close()
        self.process.wait(20)


def rows(path: Path, query: str = "SELECT v FROM t ORDER BY v") -> list:
    with sqlite3.connect(path) as db:
        found = [row[0] for row in db.execute(query)]
    db.close()
    return found


def test_live(work: Path, mode: str) -> None:
    with Project(work, f"live-{mode}") as p:
        path = p.root / "app.db"
        app = App(path, mode)
        app.say("sql CREATE TABLE t(v INTEGER PRIMARY KEY, body BLOB)")
        app.say("sql INSERT INTO t WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<500)"
                " SELECT i, randomblob(200) FROM n")
        p.write("a.txt", "one\n")
        step = p.step("sqlite() { python3 -c \"import sqlite3,sys; d=sqlite3.connect('app.db',timeout=9);"
                      " d.execute(sys.argv[1]); d.commit()\" \"$1\"; }; sqlite 'DELETE FROM t WHERE v>3';"
                      " sqlite 'CREATE TABLE extra(x)'; echo two > a.txt")
        check(f"{mode}: the application sees the agent's delete", app.values() == [1, 2, 3], app.values()[:5])
        done = p.undo(step)
        check(f"{mode}: a database a program has open stays unless asked for", app.values() == [1, 2, 3]
              and any(kept[0].endswith("app.db") and "--databases" in kept[1] for kept in done["kept"]), done["kept"])
        p.undo("redo")
        p.databases = True
        p.undo(step)
        check(f"{mode}: the application sees every row again, on the same connection",
              app.values() == list(range(1, 501)), app.values()[:5])
        check(f"{mode}: files and database went back together", p.read("a.txt") == "one\n")
        check(f"{mode}: the table the agent made is gone",
              rows(path, "SELECT name FROM sqlite_master WHERE type='table'") == ["t"])
        check(f"{mode}: the application can write", app.say("sql INSERT INTO t VALUES(9999, x'00')") == "ok")
        check(f"{mode}: the database is sound", rows(path, "PRAGMA integrity_check") == ["ok"])
        redone = p.undo("redo")
        check(f"{mode}: a redo brings the delete back, and keeps a copy with the later row", app.values() == [1, 2, 3]
              and any(9999 in rows(Path(copy["copy"])) for copy in redone["saved"]), redone["saved"])
        app.close()


def test_writer_at_work(work: Path) -> None:
    """An application that writes all the time while checkpoints and undos happen."""
    with Project(work, "busy") as p:
        p.databases = True
        path = p.root / "app.db"
        app = App(path, "WAL")
        app.say("sql CREATE TABLE t(v INTEGER PRIMARY KEY AUTOINCREMENT, body)")
        writer = subprocess.Popen([PY, "-c", "import sqlite3,sys,time\nd=sqlite3.connect(sys.argv[1],timeout=30)\n"
                                   "while True:\n d.execute('INSERT INTO t(body) VALUES(1)'); d.commit();"
                                   " time.sleep(.002)", str(path)])
        time.sleep(0.3)
        kept = len(app.values())
        step = p.step("python3 -c \"import sqlite3; d=sqlite3.connect('app.db',timeout=9); d.execute('DELETE FROM t');"
                      " d.commit()\"")
        done = p.undo(step)
        time.sleep(0.2)
        check("an undo under constant writes: rows are back", len(app.values()) >= kept, (kept, len(app.values())))
        check("the writer is still alive", writer.poll() is None)
        writer.kill()
        writer.wait()
        check("the database is sound afterwards", rows(path, "PRAGMA integrity_check") == ["ok"], done)
        app.close()


def test_deleted_file(work: Path) -> None:
    with Project(work, "gone") as p:
        path = p.root / "data" / "app.sqlite3"
        path.parent.mkdir()
        with sqlite3.connect(path) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE t(v)")
            db.executemany("INSERT INTO t VALUES(?)", [(n,) for n in range(50)])
        db.close()
        step = p.step("rm -r data")
        p.undo(step)
        check("a deleted database file is back", rows(path) == list(range(50)))
        step = p.step("echo garbage > data/app.sqlite3")
        p.undo(step)
        check("an overwritten database file is back", rows(path) == list(range(50)))


def test_locked(work: Path, mode: str) -> None:
    """A database somebody holds locked: the undo waits, then says so and changes nothing, then or later."""
    with Project(work, f"locked-{mode}") as p:
        p.databases = True
        path = p.root / "app.db"
        with sqlite3.connect(path) as db:
            db.execute(f"PRAGMA journal_mode={mode}")
            db.execute("CREATE TABLE t(v)")
            db.execute("INSERT INTO t VALUES(1)")
        p.write("a.txt", "one\n")
        step = p.step("python3 -c \"import sqlite3; d=sqlite3.connect('app.db'); d.execute('DELETE FROM t');"
                      " d.commit()\"; echo two > a.txt")
        holder = sqlite3.connect(path, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        holder.execute("INSERT INTO t VALUES(7)")
        started = time.monotonic()
        found = p.ask("undo", to=step)
        check(f"{mode}: a locked database: said in words, nothing changed", "app.db" in found.get("error", "")
              and p.read("a.txt") == "two\n", (found, time.monotonic() - started))
        check(f"{mode}: nobody is told that something could not be put back",
              "could not be put back" not in found.get("error", ""), found)
        holder.execute("COMMIT")
        holder.execute("INSERT INTO t VALUES(8)")
        check(f"{mode}: no half-done undo is left for the next start", not (p.store / "restore.json").exists())
        left = [name for name in p.picture() if ".nonslop-undo" in name]
        check(f"{mode}: and no working file in the project", not left, left)
        p.kill()
        p.ask("list")
        check(f"{mode}: rows committed after it are there after the next start", rows(path) == [7, 8], rows(path))
        holder.close()
        db.close()
        done = p.undo(step)
        check(f"{mode}: it works once the lock is gone", rows(path) == [1] and p.read("a.txt") == "one\n")
        check(f"{mode}: with the program's rows in a copy it names",
              any(rows(Path(copy["copy"])) == [7, 8] for copy in done["saved"]), done["saved"])


def body(work: Path) -> None:
    os.environ.pop("SQLITE_TMPDIR", None)
    test_live(work, "WAL")
    test_live(work, "DELETE")
    test_writer_at_work(work)
    test_deleted_file(work)
    test_locked(work, "WAL")
    test_locked(work, "DELETE")


if __name__ == "__main__":
    sys.exit(run("test-undo-sqlite-", body, lambda: (passed, failed)))
