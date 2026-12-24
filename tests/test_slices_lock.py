"""Slice records under two writers: no update is lost, a killed lock holder blocks nobody, a long one is
waited for only so long. Run: python3 tests/test_slices_lock.py
"""
import contextlib
import importlib
import io
import subprocess
import sys
import time
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
slices = importlib.import_module("slices")

BRANCH = "claude/x"
passed = failed = 0

# Each writer owns one key, so after its own write that key can only differ if the other writer put back
# an older record. The line on stdin starts both at once.
WRITER = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import slices
work, key, lost = Path(sys.argv[2]), sys.argv[3], 0
sys.stdin.readline()
for i in range(60):
    slices.touch({}, work, "claude/x", **{key: i})
    lost += slices.load({}, work, "claude/x").get(key) != i
print(lost)
"""

OTHER = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import slices
slices.touch({}, Path(sys.argv[2]), "claude/x", done_check={"ok": True}, status="released")
"""

HOLDER = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import slices
with slices.locked(slices.record_path({}, Path(sys.argv[2]), "claude/x")):
    print("held", flush=True)
    time.sleep(60)
"""


def check(name: str, ok: bool, detail: object = "") -> None:
    global passed, failed
    passed, failed = passed + ok, failed + (not ok)
    if not ok:
        print(f"FAIL {name}: {detail}")


def repo(path: Path) -> Path:
    """A repository of its own: without one the records resolve to the checkout the tests run in."""
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True, timeout=60)
    assert slices.record_path({}, path, BRANCH).is_relative_to(path)
    return path


def spawn(code: str, *args: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", code, str(PLUGIN / "scripts"), *args], text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)


def test_two_writers(work: Path) -> None:
    for round_ in range(5):
        tree = repo(work / f"round{round_}")
        writers = [spawn(WRITER, str(tree), key) for key in ("a", "b")]
        for writer in writers:
            writer.stdin.write("\n")
            writer.stdin.flush()
        lost = [writer.communicate(timeout=60)[0].strip() for writer in writers]
        record = slices.load({}, tree, BRANCH)
        check(f"round {round_}: nothing lost", lost == ["0", "0"] and (record.get("a"), record.get("b")) == (59, 59),
              (lost, record))
    check("the lock file is not taken for a record",
          [r["branch"] for _, r in slices.record_files({}, tree)] == [BRANCH], slices.record_files({}, tree))


def test_save_keeps_the_other_writers_fields(work: Path) -> None:
    slices.touch({}, work, BRANCH, verify={"ok": True}, gate_files=["a"])
    record = slices.load({}, work, BRANCH)
    subprocess.run([sys.executable, "-c", OTHER, str(PLUGIN / "scripts"), str(work)], check=True, timeout=60)
    record["reviews"] = [{"verdict": "clean"}]
    del record["gate_files"]
    slices.save({}, work, record)
    got = slices.load({}, work, BRANCH)
    check("save keeps what another process wrote since the load",
          got.get("done_check") == {"ok": True} and got.get("status") == "released", got)
    check("save writes what its caller changed and drops what it removed",
          got.get("reviews") == [{"verdict": "clean"}] and "gate_files" not in got and got.get("verify") == {"ok": True}, got)
    # `slice new` builds its record from the one it loaded and saves a different dict
    rescoped = {**got, "scope_in": ["src"]}
    del rescoped["verify"]
    slices.touch({}, work, BRANCH, slop_released={"sha": "1"})
    slices.save({}, work, rescoped)
    got = slices.load({}, work, BRANCH)
    check("a rebuilt record is saved the same way",
          got.get("scope_in") == ["src"] and "verify" not in got and got.get("slop_released") == {"sha": "1"}, got)


def test_killed_holder(work: Path) -> None:
    holder = spawn(HOLDER, str(work))
    check("the holder took the lock", holder.stdout.readline().strip() == "held")
    holder.kill()
    holder.communicate(timeout=60)
    said, start = io.StringIO(), time.monotonic()
    with contextlib.redirect_stderr(said):
        slices.touch({}, work, BRANCH, status="open")
    check("a killed holder blocks nobody", time.monotonic() - start < 2 and not said.getvalue(), said.getvalue())


def test_long_holder(work: Path) -> None:
    holder = spawn(HOLDER, str(work))
    held = holder.stdout.readline().strip() == "held"
    wait, slices.LOCK_WAIT_S = slices.LOCK_WAIT_S, 0.2
    said, start = io.StringIO(), time.monotonic()
    try:
        with contextlib.redirect_stderr(said):
            slices.touch({}, work, BRANCH, status="blocked")
    finally:
        slices.LOCK_WAIT_S = wait
        holder.kill()
        holder.communicate(timeout=60)
    took = time.monotonic() - start
    check("a long holder is waited for, then the record is written",
          held and 0.2 <= took < 2 and slices.load({}, work, BRANCH).get("status") == "blocked", took)
    check("and it says so on stderr", "stayed locked for 0.2 s" in said.getvalue(), said.getvalue())


def body(work: Path) -> None:
    test_two_writers(work / "two")
    for test in (test_save_keeps_the_other_writers_fields, test_killed_holder, test_long_holder):
        test(repo(work / test.__name__))


def main() -> int:
    return run("slices-lock-", body, lambda: (passed, failed))


if __name__ == "__main__":
    sys.exit(main())
