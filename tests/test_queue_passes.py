"""A recorded pass counts only when it is genuine and still true, and the signing key reaches nothing that is started.
Run: python3 tests/test_queue_passes.py
"""
import copy
import gzip
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

from harness import PLUGIN, run
from queuelab import CLEAN, KEY, KEY_NAME, check, commit, git, make_repo, totals, write

import passes
import testpick

PY = sys.executable
CLI = str(PLUGIN / "tools" / "queue" / "queue_cli.py")
UNIT = "t/test_a.py"
# Says what key it can see, by any name, in itself and in a program it starts. Leaves a new file each time: a test
# that adds to an old one uses a file that changes, and is never recorded.
SPY = f"""import os, subprocess, time
key = '-'.join(['test', 'key', 'for', 'throwaway', 'repositories', 'only'])
seen = [name for name, value in os.environ.items() if key in value or name == {KEY_NAME!r}]
seen += [line for line in subprocess.run(['env'], capture_output=True, text=True).stdout.splitlines() if key in line]
spied = os.environ['SPIED']
open(f'{{spied}}/{{time.time_ns()}}', 'x').write(f'{{len(seen)}} ')
"""
FILES = {"a.txt": "1", UNIT: "assert open('a.txt').read()\n" + SPY, "t/test_b.py": "print('b')\n"}
TESTS = ("--tests", "t/test_*.py", "--run", f"{PY} {{test}}")


def cli(repo: Path, *args: str, key: str | None = KEY, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run([PY, CLI, *args], cwd=repo, capture_output=True, text=True, check=False,
                          env={**CLEAN, **({} if key is None else {KEY_NAME: key}), **env})


def store(folder: Path, key: str = KEY) -> passes.Store:
    os.environ[KEY_NAME] = key
    made = passes.Store(folder)
    del os.environ[KEY_NAME]
    return made


class Bench:
    """A repository with one recorded pass of UNIT, and what test choice makes of any record put in its place."""

    def __init__(self, work: Path) -> None:
        self.work, self.repo = work, make_repo(work / "records", FILES)
        (work / "spied").mkdir()
        os.environ["SPIED"] = str(work / "spied")
        os.environ[KEY_NAME] = KEY
        self.mine, why = passes.open_store(work / "store")
        assert not why, why
        self.settings = testpick.Settings(tests=["t/test_*.py"], run=f"{PY} {{test}}", select="only", reuse=True)
        self.report = testpick.Runner(self.repo, self.settings, self.mine, ".claude/tmp").run()
        self.good = self.mine.load(UNIT)[0]
        self.path = self.mine.path(UNIT)
        self.kept = self.path.read_bytes()

    def verdict(self, of: passes.Store | None = None) -> str:
        runner = testpick.Runner(self.repo, self.settings, of or self.mine, ".claude/tmp")
        plan = {one.unit: one for one, _ in runner.plan(False)[0]}
        return "skip" if plan[UNIT].predicted else plan[UNIT].why

    def planted(self, record: object) -> str:
        self.path.write_bytes(passes.pack([record]))
        return self.verdict()


def forged(bench: Bench) -> None:
    good, mine, planted = bench.good, bench.mine, bench.planted
    check("a passing run is recorded and counts", bench.report.ok and bench.verdict() == "skip", bench.report.unrecorded)
    edits = {"its tree": {"tree": "0" * 40}, "a fact": {"facts": {**good["facts"], "f:a.txt": "0"}}, "no facts": {"facts": {}},
             "its date": {"when": time.time()}, "its test": {"unit": "t/test_b.py"}, "its command": {"command": "true"},
             "its doubts": {"doubts": {"x": "y"}}, "its version": {"version": 0}, "a new field": {"extra": 1}}
    for what, edit in edits.items():
        found = planted({**good, **edit})
        check(f"a record with {what} edited does not count", found == "no recorded pass", found)
    for what, sig in {"no signature": None, "an empty signature": "", "a list for a signature": [], "another": "0" * 64}.items():
        found = planted({**good, "sig": sig})
        check(f"a record with {what} does not count", found == "no recorded pass", found)
    unsigned = {name: value for name, value in good.items() if name != "sig"}
    check("a record without the field does not count", planted(unsigned) == "no recorded pass")
    check("a record signed with another key does not count",
          planted(store(bench.work / "other", KEY[::-1]).sign(unsigned)) == "no recorded pass")
    check("a genuine record of another test does not count under this name",
          planted(mine.sign({**good, "unit": "t/test_b.py"})) == "no recorded pass")
    for what, data in {"broken": b"\x1f\x8b broken", "empty": b"", "not JSON": gzip.compress(b"{"),
                       "not a list": gzip.compress(b"{}"), "a list of numbers": gzip.compress(b"[1, null]"),
                       "very deep": gzip.compress(b"[" * 100_000)}.items():
        bench.path.write_bytes(data)
        check(f"a record file that is {what} counts for nothing", bench.verdict() == "no recorded pass", bench.verdict())
    for name in ("full", "always"):
        note = mine.folder / f"{name}.json"
        note.write_text(json.dumps({"version": passes.VERSION, "note": name, "value": time.time(), "sig": "0" * 64}))
        check(f"a forged `{name}` note counts for nothing", mine.note(name) is None)
    genuine = mine.sign({"version": passes.VERSION, "note": "other", "value": time.time()})
    (mine.folder / "full.json").write_text(json.dumps(genuine))
    check("a genuine note under another name counts for nothing", mine.note("full") is None)
    mine.note("full", {})
    bench.path.write_bytes(bench.kept)


def stale(bench: Bench) -> None:
    good = bench.good
    for what, edit, word in (
            ("an old", {"when": time.time() - 366 * 86400}, "days old"), ("a future", {"when": time.time() + 9999}, "future"),
            ("another machine's", {"system": {**good["system"], "kernel": "0.1"}}, "kernel"),
            ("another command's", {"command": "make"}, "command changed"),
            ("another environment's", {"env": {**good["env"], "HOME": "x"}}, "HOME"),
            ("a doubtful", {"doubts": {"network": "connected to x"}}, "connected to x"),
            ("a too slow", {"seconds": 1e6}, "time limit")):
        why = bench.planted(bench.mine.sign({**good, **edit}))
        check(f"{what} pass does not count, and says why", word in why, why)
    bench.path.write_bytes(bench.kept)
    check("the untouched record still counts", bench.verdict() == "skip", bench.verdict())
    write(bench.repo, {"a.txt": "2"})
    check("after a change to what it read it does not", bench.verdict() == "a.txt changed", bench.verdict())
    write(bench.repo, {"a.txt": "1"})
    check("and with the change taken back it does again", bench.verdict() == "skip", bench.verdict())


def shared(bench: Bench) -> None:
    work, repo, mine, good = bench.work, bench.repo, bench.mine, bench.good
    file = work / "passes.gz"
    passes.export_file(mine, file)
    theirs, other = store(work / "theirs"), store(work / "other", KEY[::-1])
    check("exported passes are taken by whoever has the key", passes.import_file(theirs, file) == (2, 0)
          and bench.verdict(theirs) == "skip", bench.verdict(theirs))
    check("and refused by a machine with another key", passes.import_file(other, file) == (0, 2) and not other.all())
    false = copy.deepcopy(good)
    false["facts"]["f:a.txt"] = "0"
    file.write_bytes(passes.pack([false, good]))
    check("of a mixed file only the genuine records are taken", passes.import_file(store(work / "fresh"), file) == (1, 1))
    hub = work / "hub.git"
    subprocess.run(["git", "init", "-q", "--bare", str(hub)], check=True, env=CLEAN)
    count = passes.push_ref(mine, repo, str(hub))
    first = git(hub, "rev-parse", passes.REF)
    passes.push_ref(mine, repo, str(hub))
    check("pushing the same passes twice makes one commit", count == 2 and git(hub, "rev-parse", passes.REF) == first, count)
    pulled = store(work / "pulled")
    found = passes.pull_ref(pulled, repo, str(hub))[:2]
    check("passes pulled from a git reference count", found == (2, 0) and bench.verdict(pulled) == "skip", found)
    check("pulling with another key takes nothing", passes.pull_ref(other, repo, str(hub))[:2] == (0, 2))
    pulled.add([mine.sign({**good, "when": good["when"] + 60, "tree": "1" * 40, "facts": {**good["facts"], "f:zz": "-"}})])
    passes.push_ref(pulled, repo, str(hub))
    check("a second push builds on the first", git(hub, "rev-list", "--count", passes.REF) == "2"
          and git(hub, "rev-parse", f"{passes.REF}~1") == first)


def the_key(work: Path) -> None:
    repo = make_repo(work / "key", {**FILES, "spy.py": SPY})
    git(repo, "config", "user.name", "a")  # `run` makes a commit, and a machine need not have an identity
    git(repo, "config", "user.email", "a@b.c")
    spied = work / "key-spied"
    spied.mkdir()
    commit(repo, {"b.txt": "b"})
    git(repo, "checkout", "-q", "-b", "two")
    commit(repo, {"c.txt": "c"})
    git(repo, "checkout", "-q", "main")
    env, said, counts = {"SPIED": str(spied), "NONSLOP_WATCH_BACKEND": "python"}, [], []
    for words in (("test", *TESTS, "--jobs", "2"), ("test", *TESTS, "--full"), ("test", *TESTS, "--plan", "--json"),
                  ("add", "two"), ("run", "--cmd", f"{PY} spy.py && {PY} spy.py"), ("passes",),
                  ("replay", *TESTS, "--last", "2", "--sample", "1"), ("passes", "export", str(work / "out.gz"))):
        done = cli(repo, *words, **env)
        said.append(f"{words[0]} {done.returncode}\n{done.stdout}{done.stderr}")
        counts.append(len(list(spied.iterdir())))
    grew = [after - before for before, after in zip([0, *counts], counts, strict=False)]
    everything = "\n".join(said)
    check("tests, the queue's own checks and the replay started commands",
          grew[0] == grew[1] == 1 and grew[4] == 2 and grew[6] >= 1, (grew, everything))
    check("and none of them could see the key", {path.read_text() for path in spied.iterdir()} == {"0 "})
    check("the merge queue's check passed", "ready: two" in everything, everything)
    check("the key is in no output", KEY not in everything, everything)
    written = [path for path in [*repo.rglob("*"), work / "out.gz"] if path.is_file() and not path.is_symlink()]
    holds = [str(path) for path in written if KEY.encode() in
             (gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes())]
    check("nor in any file that was written", written and not holds, holds)
    for word, key in (("not set", None), ("empty", ""), ("shorter than 32", "short-one"), ("empty", " " * 40)):
        done = cli(repo, "test", *TESTS, key=key, **env)
        told = done.stdout + done.stderr
        lines = [line for line in told.splitlines() if KEY_NAME in line]
        check(f"key {word}: everything runs, and one line says so and how to set it", done.returncode == 0 and len(lines) == 1
              and word in lines[0] and "everything runs" in lines[0] and "To set it" in lines[0] and "skip " not in told, told)
        check(f"key {word}: its value is not repeated", not (key or "").strip() or key not in told, told)
    done = cli(repo, "passes", key=None)
    check("without a key, listing passes gives the same help", done.returncode == 1 and "To set it" in done.stderr, done.stderr)
    done = cli(repo, "passes", "import", "nowhere.gz")
    check("a file that is not there is named plainly", done.returncode == 1 and "there is no nowhere.gz" in done.stderr, done.stderr)


# Looks for the key where a test should not find it: in the programs that lead to it, by every way /proc offers.
# Backwards in the file, so that no command line or file it looks at holds the key because of the test itself.
READER = f"key = {KEY[::-1].encode()!r}[::-1]" + """
import os, sys
pid, found = os.getppid(), []
for pid in filter(str.isdigit, os.listdir('/proc')):
    for name in ('environ', 'cmdline'):
        try:
            found += [(pid, name)] if key in open(f'/proc/{pid}/{name}', 'rb').read() else []
        except OSError:
            pass
try:
    open(f'/proc/{os.getppid()}/mem', 'rb')
    found.append('mem')
except OSError:
    pass
sys.exit(str(found) if found else 0)
"""


def out_of_reach(work: Path) -> None:
    repo = make_repo(work / "reach", {"t/test_reader.py": READER, "t/test_plain.py": "print(1)\n"})
    for kind in ("strace", "python"):
        done = cli(repo, "test", *TESTS, "--full", NONSLOP_WATCH_BACKEND=kind)
        check(f"{kind}: a test finds the key in no process and not in this one's memory", done.returncode == 0
              and "2 passed" in done.stdout, done.stdout + done.stderr)
    check("and the passes made that way are recorded", "test_plain.py" in cli(repo, "passes").stdout)
    folder = work / "holder"
    folder.mkdir()
    # The shell that starts it holds the key too, as with an `export` in a profile
    held = subprocess.run(["sh", "-c", f"{PY} {CLI} test {' '.join(map(shlex.quote, TESTS))}; true"], cwd=repo, text=True,
                          capture_output=True, check=False, env={**CLEAN, KEY_NAME: KEY})
    told = held.stdout + held.stderr
    check("with the key in the shell that started it, nothing is counted and that shell is named",
          "is not used, because a test could read it from process" in told and "(sh)" in told and "skip " not in told, told)
    for name, value in (("GITHUB_EVENT_NAME", "pull_request"), ("GITHUB_EVENT_NAME", "pull_request_target"),
                        ("CI_MERGE_REQUEST_IID", "7"), ("TRAVIS_PULL_REQUEST", "7")):
        done = cli(repo, "test", *TESTS, **{name: value})
        check(f"in the CI run of a pull request ({name}) no pass counts and none is made", "tests a pull request" in done.stderr
              + done.stdout and "2 passed, 0 failed" in done.stdout, done.stdout + done.stderr)
    done = cli(repo, "test", *TESTS, "--select", "only", GITHUB_EVENT_NAME="push", TRAVIS_PULL_REQUEST="false")
    check("in the CI run of a push they do", "tests a pull request" not in done.stdout + done.stderr, done.stdout + done.stderr)


def failures(work: Path) -> None:
    once = "import os\nif not os.path.exists('state/marker'):\n    os.makedirs('state')\n    open('state/marker', 'x')\n    raise SystemExit('first')\n"
    repo = make_repo(work / "once", {".gitignore": ".claude/\nstate/\n", "t/test_once.py": once, "t/test_b.py": "print(1)\n"})
    done = cli(repo, "test", *TESTS)
    check("a test that fails once is a failure, and is not tried again", done.returncode == 1 and "1 failed" in done.stdout,
          done.stdout + done.stderr)
    check("and is not recorded", "test_once" not in cli(repo, "passes").stdout)


def whole_runs(work: Path) -> None:
    repo = make_repo(work / "full", {"t/test_a.py": "print(1)\n", "t/test_b.py": "print(1)\n",
                                    ".nonslop.toml": '[queue]\nselect = "only"\nreuse = true\n'})
    first, again = (cli(repo, "test", *TESTS) for _ in "ab")
    check("after a full run the same code runs nothing", "2 passed" in first.stdout and "0 passed" in again.stdout,
          first.stdout + again.stdout)
    write(repo, {".nonslop.toml": '[queue]\nselect = "only"\nreuse = true\nfull_every_h = 0\n'})
    due = [cli(repo, "test", *TESTS).stdout for _ in "ab"]
    check("a scheduled full run leaves out no test, not even one that passed on this very code",
          all("2 passed" in text and "scheduled" in text for text in due), due)


LONG = """import os, subprocess, time
child = subprocess.Popen(['sleep', '300'])
open(os.environ['PIDS'], 'w').write(f"{os.getpid()} {child.pid}")
time.sleep(300)
"""


def interrupted(work: Path) -> None:
    repo, note = make_repo(work / "stop", {"t/test_long.py": LONG}), work / "pids"
    for kind in ("strace", "python"):
        env = {**CLEAN, KEY_NAME: KEY, "NONSLOP_WATCH_BACKEND": kind, "PIDS": str(note)}
        started = subprocess.Popen([PY, CLI, "test", *TESTS], cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, env=env, start_new_session=True)
        wait_until(lambda: note.exists() and len(note.read_text().split()) == 2)
        started.send_signal(signal.SIGINT)
        out, _ = started.communicate(timeout=60)
        pids = [int(word) for word in note.read_text().split()]
        note.unlink()
        stopped = wait_until(lambda pids=pids: not any(map(alive, pids)))
        check(f"{kind}: an interrupted run stops its tests and what they started", started.returncode == 130 and stopped,
              (started.returncode, out))
        check(f"{kind}: and says so without a traceback", "Traceback" not in out and "interrupted" in out, out)


def wait_until(ready: object) -> bool:
    for _ in range(300):
        if ready():
            return True
        time.sleep(0.1)
    return False


def alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] not in "ZX"
    except OSError:
        return False


def body(work: Path) -> None:
    bench = Bench(work)
    forged(bench)
    stale(bench)
    shared(bench)
    the_key(work)
    failures(work)
    whole_runs(work)
    if sys.platform.startswith("linux"):
        out_of_reach(work)
        interrupted(work)


if __name__ == "__main__":
    sys.exit(run("queue-passes-", body, totals))
