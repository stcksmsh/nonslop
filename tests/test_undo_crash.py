"""`nonslop undo` when things break: killed in the middle, full disks, paths that cannot be written. An undo that does
not succeed leaves everything as it was, and a checkpoint that fails never stops the tool call.
Run: python3 tests/test_undo_crash.py"""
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
from pathlib import Path

from harness import run
from undo_lab import PY, Project, differences
import undo_steps

passed = failed = 0
FILES = 1500
KILLS = 14


def check(name: str, condition: object, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{detail}")


def many(work: Path, name: str, config: str = "") -> Project:
    p = Project(work, name, config)
    for number in range(FILES):
        p.write(f"d{number % 30}/f{number}", f"{number}\n" * 20)
    p.sh("git add . && git commit -qm first")
    return p


def undo_and_kill(p: Project, step: object, delay: float) -> bool:
    """Starts the undo and kills the undo process after `delay`; True when the undo had been answered before."""
    pid, answers = p.pid(), []

    def ask() -> None:
        try:
            answers.append(p.ask("undo", to=step))
        except (OSError, ValueError, p.gone):
            pass  # the process was killed under it, as intended

    asking = threading.Thread(target=ask)
    asking.start()
    time.sleep(delay)
    os.kill(pid, signal.SIGKILL)
    p.wait_gone(pid)
    asking.join()
    return bool(answers)


def test_kill_in_restore(work: Path) -> None:
    """At whatever moment the process dies, the project is as before the undo or as after it, never in between."""
    with many(work, "kill-restore") as p:
        old = p.picture()
        p.step("rm -r d1 d2; for f in d3/* d4/* d5/*; do echo changed > $f; done; mkdir new; touch new/{1..400};"
               " git add -A . ; git commit -qm second; git gc -q")
        new = p.picture()
        # How long one takes, so that the kills are spread over all of it.
        started = time.monotonic()
        p.undo("last")
        took = time.monotonic() - started
        p.undo("redo")
        cut_off = landed = 0
        for number in range(KILLS):
            undo_and_kill(p, "last", took * (number + 0.5) / KILLS)
            p.hook("start", {"source": "startup"})
            p.ask("status")     # the new process has cleaned up when it answers
            now = p.picture()
            if now == new:
                cut_off += 1
            elif now == old:
                landed += 1
                p.undo("redo")
            else:
                check(f"kill -9 at {took * number / KILLS * 1000:.0f} ms", False,
                      f"against before:\n{differences(new, now)}\nagainst after:\n{differences(old, now)}")
                return
        check(f"kill -9 at {KILLS} moments of a restore: whole each time", cut_off + landed == KILLS)
        check(f"and some were really cut off ({cut_off})", cut_off > 0, (cut_off, landed))
        left = [path for path in new if "nonslop-undo-stage" in path]
        check("nothing is left lying around", not left and not list(p.root.glob(".nonslop-undo-stage*")), left)
        p.undo("last")
        check("the undo still works after that", p.picture() == old, differences(old, p.picture()))
        check("git is whole", p.sh("git fsck 2>&1 | grep -iE 'missing|broken|error'", ok=False) == "")


def test_kill_in_checkpoint(work: Path) -> None:
    with many(work, "kill-checkpoint") as p:
        old = p.picture()
        first = p.step("rm -r d1")
        after = p.picture()
        for number in range(6):
            p.write("noise", os.urandom(30_000_000))
            pid = p.pid()
            timer = threading.Timer(0.01 + number * 0.02, os.kill, (pid, signal.SIGKILL))
            timer.start()
            answer = p.before(f"echo {number}")["answer"]
            timer.join()
            check(f"kill -9 in a checkpoint, {number}: the tool call goes on", "permissionDecision" not in
                  json.dumps(answer), answer)
        (p.root / "noise").unlink()
        p.hook("stop", {"hook_event_name": "Stop"})
        check("the project was not touched", p.picture() == after, differences(after, p.picture()))
        p.undo(first)
        now = p.picture()
        # The test wrote `noise` as a person would, and deleted it while a call was open: so the undo brings it back.
        now.pop("noise", None)
        check("an earlier step can still be undone", now == old, differences(old, now))


def test_restart(work: Path) -> None:
    """The computer went down in the middle of a command: nothing of it runs on, and later edits are not its own."""
    with Project(work, "restart") as p:
        p.write("a.txt", "1\n")
        p.step("true")
        p.before("make")
        p.write("a.txt", "half\n")
        store = p.store
        p.kill()
        with sqlite3.connect(store / "ledger.db") as db:    # as if begun ten seconds before the computer started
            db.execute("UPDATE steps SET started=? WHERE state='open'", (undo_steps.machine_started() - 10,))
        db.close()
        steps = p.ask("list", all=True)["steps"]
        check("a command from before a restart is over", steps[-1]["state"] == "stopped", steps)
        p.write("mine.txt", "a person's\n")
        p.undo(steps[-1]["id"])
        check("its half-done work cannot be told from a person's, so it stays, like a later edit",
              (p.read("a.txt"), p.read("mine.txt")) == ("half\n", "a person's\n"), p.picture())
        done = p.undo(steps[-1]["id"], everything=True)
        check("asked for everything, it goes back with a copy", p.read("a.txt") == "1\n"
              and any(Path(copy["copy"]).read_text() == "half\n" for copy in done["saved"]), done)


def test_busy_edges(work: Path) -> None:
    with many(work, "edges") as p:
        step = p.step("echo x > d1/f1; rm d2/f2; git add d2; echo y > d3/f3")
        lock = p.write(".git/index.lock", "")
        before = p.picture()
        found = p.ask("undo", to=step)
        check("a running git command stops the undo", "index.lock" in found.get("error", ""), found)
        check("and nothing changed", p.picture() == before, differences(before, p.picture()))
        lock.unlink()
        p.undo(step)
        check("then it works", p.read("d1/f1") == "1\n" * 20)


def test_broken_store(work: Path) -> None:
    """A ledger that cannot be read: the session goes on, and the person hears it at every step."""
    with many(work, "broken") as p:
        p.step("echo x > d1/f1")
        p.close()
        for name in ("ledger.db", "ledger.db-wal"):
            path = p.store / name
            if path.exists():
                path.write_bytes(b"not a database at all" * 500)
        answers = [p.before("echo x")["answer"] for _ in range(2)]
        check("a broken ledger does not stop the tool call", "permissionDecision" not in json.dumps(answers), answers)
        check("and it is said each time", [("systemMessage" in answer) for answer in answers] == [True, True], answers)
        found = p.cli("list")
        check("the command line says it too, in words", found.returncode == 1 and "Traceback" not in found.stderr,
              found.stderr)


def test_no_process(work: Path) -> None:
    """Something else answers where the undo process should be, or never answers."""
    with many(work, "mute") as p:
        p.step("true")
        p.close()
        address = str(p.store / "sock")
        if len(address) > 100:
            os.chdir(p.store)
            address = "sock"
        with socket.socket(socket.AF_UNIX) as mute:
            mute.bind(address)
            mute.listen()
            os.chdir("/")
            started = time.monotonic()
            answer = p.before("echo x")["answer"]
            first = time.monotonic() - started
            started = time.monotonic()
            p.before("echo y")
            second = time.monotonic() - started
        check("a process that hangs is given up", first < 15 and "permissionDecision" not in json.dumps(answer),
              (first, answer))
        check("and the next call does not wait that long again", second < 3, second)


def inside_small_disks(work: Path) -> None:
    """Runs in a mount namespace of its own, with disks of a few megabytes."""
    small = work / "small"
    small.mkdir()
    subprocess.run(["mount", "-t", "tmpfs", "-o", "size=12m", "tmpfs", str(small)], check=True)
    # the disk of the project fills up in the middle of a restore
    with Project(work, "small/p") as p:
        p.home = work / "roomy-home"
        p.env["NONSLOP_UNDO_HOME"] = str(p.home)
        for number in range(6):
            p.write(f"f{number}", os.urandom(1_000_000))
        step = p.step("rm f*; echo x > note")
        filler = small / "filler"
        filler.write_bytes(bytes(8_500_000))
        before = p.picture()
        found = p.ask("undo", to=step)
        check("disk full in a restore: it is said", "error" in found and "disk is too full" in found["error"], found)
        check("disk full in a restore: nothing changed", p.picture() == before, differences(before, p.picture()))
        filler.unlink()
        p.undo(step)
        check("disk full in a restore: works once there is room", len(list(p.root.glob("f?"))) == 6)
    # one path that cannot be moved, found out only half way: a file with another one mounted over it
    with Project(work, "stuck") as p:
        for number in range(40):
            p.write(f"f{number}", "old\n")
        step = p.step("for f in f*; do echo new > $f; done; mkdir extra")
        pinned = p.root / "f20"
        subprocess.run(["mount", "--bind", str(pinned), str(pinned)], check=True)
        before = p.picture()
        found = p.ask("undo", to=step)
        check("a path that cannot be replaced: it is said which", "f20" in found.get("error", ""), found)
        check("a path that cannot be replaced: nothing changed", p.picture() == before,
              differences(before, p.picture()))
        subprocess.run(["umount", str(pinned)], check=True)
        p.undo(step)
        check("a path that cannot be replaced: works afterwards", p.read("f20") == "old\n")
    # the disk of the store fills up in a checkpoint
    with Project(work, "roomy") as p:
        p.home = small / "home"
        p.env["NONSLOP_UNDO_HOME"] = str(p.home)
        p.write("a.txt", "one\n")
        first = p.step("echo two > a.txt")
        p.write("large", os.urandom(20_000_000))
        answers = [p.before("echo x")["answer"] for _ in range(3)]
        check("disk full in a checkpoint: the tool call goes on", "permissionDecision" not in json.dumps(answers),
              answers)
        check("disk full in a checkpoint: it is said each time", all("systemMessage" in answer for answer in answers),
              answers)
        (p.root / "large").unlink()
        p.hook("stop", {"hook_event_name": "Stop"})
        before = p.picture()
        found = p.ask("undo", to=first)
        check("disk full in a checkpoint: earlier steps still work, or nothing changes",
              p.read("a.txt") == "one\n" or ("error" in found and p.picture() == before), found)


def test_full_disk(work: Path) -> None:
    space = ["unshare", "--mount"] if os.geteuid() == 0 else ["unshare", "--map-root-user", "--mount"]
    if not shutil.which("unshare") or subprocess.run([*space, "true"], capture_output=True, check=False).returncode:
        print("note  full disks were not tried: this machine does not allow a mount namespace")
        return
    done = subprocess.run([*space, PY, __file__, "--small-disks", str(work)], capture_output=True, text=True,
                          check=False)
    print(done.stdout, end="")
    check("full disks", done.returncode == 0, done.stderr)


def body(work: Path) -> None:
    chosen = sys.argv[1:]
    for name, test in list(globals().items()):
        if name.startswith("test_") and (not chosen or name in chosen):
            test(work)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--small-disks"]:
        inside_small_disks(Path(sys.argv[2]))
        sys.exit(1 if failed else 0)
    sys.exit(run("test-undo-crash-", body, lambda: (passed, failed)))
