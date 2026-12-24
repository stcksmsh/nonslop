"""Slice records under two writers: no update is lost, a rescope leaves no old verify, a killed lock holder blocks nobody, a long one is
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
config = importlib.import_module("nonslop_config")
slice_2 = importlib.import_module("test_slice_cli_2")  # a wired repo, its worktrees, briefs and the CLI
read_json, write_json = config.read_json, config.write_json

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

# Says when it asks for the lock, so the test acts while it is held there; it waits longer than any test holds it.
AT_LOCK = """
import sys
sys.path.insert(0, sys.argv[1])
import slices, slice_cli
wait = slices._wait_for
def said(handle, path):
    print("at lock", flush=True)
    wait(handle, path)
slices._wait_for, slices.LOCK_WAIT_S = said, 60
sys.exit(slice_cli.cmd_slice(sys.argv[2:]))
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


def held_at_lock(repo_: Path, *args: str) -> subprocess.Popen:
    """A slice command in its own process, returned once it waits for the record's lock."""
    child = subprocess.Popen([sys.executable, "-c", AT_LOCK, str(PLUGIN / "scripts"), *args], cwd=repo_, text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    said = []
    for line in child.stdout:
        said.append(line)
        if line == "at lock\n":
            return child
    raise AssertionError("never reached the lock: " + "".join(said))


def finish(child: subprocess.Popen) -> str:
    return child.communicate(timeout=120)[0]


def test_two_reviews(work: Path) -> None:
    repo_ = slice_2.make_repo(work)
    tree = slice_2.worktree(repo_, "x")
    first = slice_2.commit(tree, "src/x.py", "A = 1\n")
    with slices.locked(slices.record_path({}, repo_, BRANCH)):
        one = held_at_lock(repo_, "review", BRANCH, "must-fix", "--sha", first)
        second = slice_2.commit(tree, "src/x.py", "A = 2\n")
        two = held_at_lock(repo_, "review", BRANCH, "must-fix", "--sha", second)
    said = finish(one) + finish(two)
    record = slices.load({}, repo_, BRANCH)
    check("two overlapping reviews keep both verdicts",
          sorted(r["sha"] for r in record.get("reviews", [])) == sorted([first, second]), (record, said))


def test_rescope_and_verify(work: Path) -> None:
    repo_ = slice_2.make_repo(work)
    tree = slice_2.worktree(repo_, "x")
    slice_2.commit(tree, "src/x.py", "A = 1\n")
    said = slice_2.cli(repo_, "slice", "new", str(slice_2.brief(repo_, "x", "src/x.py"))).stdout
    path = slices.record_path({}, repo_, BRANCH)
    wider = str(slice_2.brief(repo_, "x", "src/x.py, src/y.py"))
    with slices.locked(path):
        child = held_at_lock(repo_, "new", wider, "--force")
        write_json(path, {**read_json(path), "verify": {"ok": True}})
    said += finish(child)
    record = slices.load({}, repo_, BRANCH)
    check("a rescope drops a verify written after it read the record",
          record["scope_in"] == ["src/x.py", "src/y.py"] and "verify" not in record, (record, said))

    with slices.locked(path):
        child = held_at_lock(repo_, "verify", BRANCH)
        write_json(path, {**read_json(path), "scope_in": ["src/x.py"]})
    said = finish(child)
    record = slices.load({}, repo_, BRANCH)
    check("a verify of a slice rescoped while it ran is not recorded",
          child.returncode == 1 and "rescoped while verify ran" in said and "verify" not in record, (record, said))


def test_release_and_verify(work: Path) -> None:
    repo_ = slice_2.make_repo(work)
    tree = slice_2.worktree(repo_, "x")
    head = slice_2.commit(tree, "src/x.py", "A = 1\n")
    common = Path(config.git_out(["rev-parse", "--path-format=absolute", "--git-common-dir"], tree)[1])
    (common / "slopstop").mkdir(exist_ok=True)
    write_json(common / "slopstop" / "released.json", {BRANCH: {"ts": 1, "sha": head, "findings": []}})
    slices.touch({}, tree, BRANCH)
    real = slices.locked

    @contextlib.contextmanager
    def after_a_verify(path: Path):
        """Another writer had the lock first, and left a passing verify."""
        with real(path):
            write_json(path, {**read_json(path), "verify": {"sha": head, "ok": True}})
            yield

    slices.locked = after_a_verify
    try:
        importlib.import_module("slop_stop").note_release({}, tree, BRANCH)
    finally:
        slices.locked = real
    record = slices.load({}, tree, BRANCH)
    check("a release does not overrule a passing verify written meanwhile", record.get("status") == "open", record)


def test_missing_record(work: Path) -> None:
    verdict = {"ok": True, "failures": []}
    judged = {"branch": BRANCH, "scope_in": ["src/x.py"]}
    importlib.import_module("slice_cli").record_verify({}, work, judged, verdict)
    check("a verify of a slice whose record is gone writes no stub, and says so",
          not slices.record_path({}, work, BRANCH).exists() and "record is missing" in "".join(verdict["failures"]),
          (slices.load({}, work, BRANCH), verdict))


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
    test_two_reviews(work / "two-reviews")
    test_rescope_and_verify(work / "rescope-verify")
    test_release_and_verify(work / "release-verify")
    for test in (test_missing_record, test_killed_holder, test_long_holder):
        test(repo(work / test.__name__))


def main() -> int:
    return run("slices-lock-", body, lambda: (passed, failed))


if __name__ == "__main__":
    sys.exit(main())
