#!/usr/bin/env python3
"""`nonslop run replay`: tasks out of merged changes, the sealed third, attempts with their price and cap, and the score.
The sandbox is a stand-in that runs the tests of these throwaway repositories directly.
Run: python3 tests/test_run_replay.py
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

from harness import run
from run_fake import Case, change, check, counts, git, plans, repo, reviews
from test_run_crash import programs, running, start, wait_for

SANDBOX = '''import json, os, signal, subprocess, sys
from types import SimpleNamespace
class SandboxUnavailable(RuntimeError):
    pass
def run(cmd, workdir, *, image=None, timeout=300, network=False, env=None):
    if os.environ.get("NO_SANDBOX"):
        raise SandboxUnavailable("nothing here can keep a program in")
    log = os.environ["SANDBOX_LOG"]
    with open(log, "a") as handle:
        handle.write(json.dumps([cmd, network]) + "\\n")
    if len(open(log).readlines()) == int(os.environ.get("SANDBOX_KILL", 0)):
        os.kill(os.getpid(), signal.SIGKILL)
    done = subprocess.run(cmd, cwd=workdir, env={**os.environ, **(env or {})}, capture_output=True, text=True, timeout=timeout)
    return SimpleNamespace(code=done.returncode, out=done.stdout, err=done.stderr, seconds=0.1, timed_out=False, backend="none")
'''
FAKE = Path(__file__).resolve().with_name("run_fake.py")
WORDS = ("one", "two", "three", "four", "five", "six")
TEST = "python3 -m unittest -q {tests}"


def added(word: str, right: bool = True) -> dict[str, str]:
    """The files of the change that adds `word`."""
    return {f"{word}.py": f"def {word}():\n    return {word if right else 'nothing'!r}\n",
            f"test_{word}.py": f"import unittest\n\nfrom {word} import {word}\n\n\nclass T(unittest.TestCase):\n"
                               f"    def test_{word}(self):\n        self.assertEqual({word}(), {word!r})\n"}


def commit(path: Path, files: dict[str, str], message: str) -> str:
    for name, text in files.items():
        (path / name).write_text(text)
    git(path, "add", "--", *files)
    git(path, "commit", "-qm", message)
    return git(path, "rev-parse", "HEAD")


def merged_changes(path: Path) -> dict[str, str]:
    """A repository with six changes that make a task and four that do not: {word: commit}."""
    repo(path)
    found = {}
    for number, word in enumerate(WORDS):
        found[word] = commit(path, added(word), f"Add {word} (#{number + 10})\n\nThe owner wants {word}.\n\n## Verification\n\nIt ran.")
        if number == 2:
            commit(path, {"README.md": "Words\n", "test_doc.py": "x = 1\n"}, "Explain the words")
            commit(path, {"extra.py": "x = 1\n"}, "Add extra without a test")
            passes_anyway = added("late")["test_late.py"].replace("from late import late", "late = lambda: 'late'")
            commit(path, {"test_late.py": passes_anyway, "extra.py": "x = 2\n"}, "Tidy up")
            commit(path, {"version.py": "v = 2\n", "test_v.py": "import unittest\n"}, "Bump the version")
    return found


class Replay(Case):
    """A case whose repository has merged changes, with a folder and a key for the tasks."""

    def __init__(self, work: Path, built: "Replay | None" = None) -> None:
        super().__init__(work, {}, path=work / "repo")
        self.work, self.tasks, self.key = work, work / "tasks", work / "key"
        (work / "box").mkdir()
        (work / "box" / "sandbox.py").write_text(SANDBOX)
        (work / "tmp").mkdir()
        self.env["PYTHONPATH"] = ":".join(filter(None, [str(work / "box"), self.env.get("PYTHONPATH")]))
        self.env |= {"SANDBOX_LOG": str(work / "sandbox.log"), "TMPDIR": str(work / "tmp")}
        if built:
            self.repo = built.repo
            shutil.copytree(built.tasks, self.tasks)
            shutil.copy2(built.key, self.key)
        else:
            self.commits = merged_changes(self.repo)

    def build(self, *more: str):
        return self.run("replay", "build", "--out", str(self.tasks), "--key", str(self.key), "--test", TEST,
                        "--own-text", *more)

    def attempt(self, *more: str):
        return self.run("replay", "run", str(self.tasks), *more)

    def scores(self) -> dict:
        return json.loads(self.run("replay", "score", str(self.tasks), "--json").stdout)

    def boxed(self) -> int:
        path = self.work / "sandbox.log"
        return len(path.read_text().splitlines()) if path.is_file() else 0


def does(word: str, right: bool = True, cost: float | None = 0.1, **more: object) -> dict:
    """What a model answers that adds `word`."""
    return {"for": f"Add {word}", "files": added(word, right), "cost": cost, "repeat": True, **more}


def test_build(work: Path) -> Replay:
    case = Replay(work)
    done = case.run("replay", "build", "--list", "--own-text")
    check("--list shows what would do and why the rest does not, and writes nothing",
          done.returncode == 0 and "Add six (#15)" in done.stdout and "it changed no code" in done.stdout
          and "it changed no test" in done.stdout and "bookkeeping" in done.stdout and case.boxed() == 0, done.stdout + done.stderr)
    done = case.run("replay", "build", "--out", str(case.tasks), "--key", str(case.tasks / "key"), "--test", TEST)
    check("a key next to the tasks is refused", done.returncode == 1 and "must not lie with the tasks" in done.stderr, done.stderr)
    done = case.run("replay", "build", "--out", str(case.repo / "tasks"), "--key", str(case.key), "--test", TEST)
    check("tasks inside the repository are refused", done.returncode == 1 and "outside it" in done.stderr, done.stderr)

    case.env["SANDBOX_KILL"] = "5"
    done = case.build()
    check("the build was killed", done.returncode == -9, done.stdout)
    del case.env["SANDBOX_KILL"]
    before = case.boxed()
    done = case.build()
    check("the build goes on where it was killed: two finished changes are not checked again",
          done.returncode == 0 and case.boxed() - before == 2 * 7 - 4, f"{case.boxed()} {before}\n{done.stdout}{done.stderr}")
    data = json.loads((case.tasks / "tasks.json").read_text())
    check("the newest third is sealed", [task["sealed"] for task in data["tasks"]] == [False] * 4 + [True] * 2, done.stdout)
    check("a change whose tests pass without it makes no task", data["left_out"].get("its tests pass without the change") == 1,
          str(data["left_out"]))
    first = data["tasks"][0]
    check("the request is the change's text without what was written about checking it",
          first["request"] == "Add one\n\nThe owner wants one.", first["request"])
    check("a task starts at the commit before the change", first["start"] == git(case.repo, "rev-parse", case.commits["one"] + "^"))
    lying = b"".join(path.read_bytes() for path in case.tasks.iterdir())
    check("nothing in the folder holds the newest sealed change or a sealed test",
          case.commits["six"].encode() not in lying and b"test_six" not in lying and b"test_five" not in lying
          and case.commits["one"].encode() in lying)
    check("the key is only for its owner", case.key.stat().st_mode & 0o777 == 0o600 and len(case.key.read_text().strip()) == 64)
    done = case.build()
    check("tasks are never made over", done.returncode == 1 and "holds tasks already" in done.stderr, done.stderr)
    return case


def test_given_list(work: Path) -> None:
    case = Replay(work)
    pulls = [{"number": n + 10, "title": f"Add {word}", "body": "", "merge_commit_sha": case.commits[word],
              "merged_at": f"2026-01-0{n + 1}T00:00:00Z", "request": f"I need {word}, please"} for n, word in enumerate(WORDS)]
    pulls += [{**pulls[0], "merged_at": None}, {**pulls[0], "base": {"ref": "other"}}]
    (work / "pulls.json").write_text(json.dumps(pulls))
    done = case.build("--from", str(work / "pulls.json"), "--newest", "3")
    data = json.loads((case.tasks / "tasks.json").read_text())
    check("tasks from a list of pull requests, with the requests it names",
          [task["id"] for task in data["tasks"]] == ["pr-13", "pr-14", "pr-15"]
          and data["tasks"][0]["request"] == "I need four, please", done.stdout + done.stderr)


FAKE_GH = '''
import json, os, sys
args = sys.argv[1:]
if args[:2] != ["api", "graphql"]:
    path = args[1].replace("repos/{owner}/{repo}/", "")
    if path.startswith("pulls?"):
        print(json.dumps(json.loads(os.environ["PULLS"]) if path.endswith("page=1") else []))
    else:
        print(json.dumps([{"commit": {"author": {"date": f"2026-01-{day}T00:00:00Z"}}} for day in (10, 11)]))
    sys.exit(0)
number = next(arg for arg in args if arg.startswith("number="))[7:]
found = json.loads(os.environ["ISSUES"]).get(number)
print(json.dumps({"data": {"repository": {"issue": found}}}))
if not found:
    sys.exit(f"gh: Could not resolve to an Issue with the number of {number}.")
'''


def test_issue_text(work: Path) -> None:
    """The work began on 10 January, by its first commit. What an issue said later may hold the answer."""
    case = Replay(work)
    git(work, "clone", "-q", "--bare", str(case.repo), str(work / "origin.git"))
    git(case.repo, "config", f"url.{work / 'origin.git'}.insteadOf", "https://github.com/me/it.git")
    git(case.repo, "remote", "add", "origin", "https://github.com/me/it.git")
    git(case.repo, "fetch", "-q", "origin")
    (work / "bin").mkdir()
    (work / "bin" / "gh").write_text(f"#!{sys.executable}{FAKE_GH}")
    (work / "bin" / "gh").chmod(0o755)

    def said(text: str, day: int, edited: int = 0, who: str = "OWNER") -> dict:
        return {"body": text, "createdAt": f"2026-01-{day:02}T00:00:00Z", "authorAssociation": who, "author": {"login": "ann"},
                "lastEditedAt": f"2026-01-{edited:02}T00:00:00Z" if edited else None}

    def issue(title: str, body: dict, *comments: dict, renamed: tuple = ()) -> dict:
        return {**body, "title": title, "comments": {"nodes": list(comments)},
                "timelineItems": {"nodes": [{"createdAt": f"2026-01-{day:02}T00:00:00Z", "previousTitle": old} for day, old in renamed]}}

    issues = {
        "1": issue("Fixed by returning one", said("I need one.", 1, edited=9), said("Early", 5), said("During", 12),
                   said("Edited", 5, edited=20), said("Stranger", 5, who="NONE"),
                   renamed=((3, "First name"), (15, "No one"), (16, "Other"))),
        "2": issue("No two", said("Edited later.", 1, edited=12)),
        "3": issue("No three", said("Written later.", 10)),
        "4": issue("No four", said("I need four.", 2)),
        "6": issue("No six", said("I need six.", 2))}
    text = {"one": "Closes #1", "two": "Fixes #2", "three": "Fixes #3", "four": "Fixes #4", "five": "Fixes #5", "six": "Resolves #6"}
    pulls = [{"number": n + 10, "title": f"Add {word}", "body": f"{text[word]}\nReturn the word.",
              "merge_commit_sha": case.commits[word], "created_at": "2026-01-13T00:00:00Z",
              "merged_at": f"2026-01-2{n}T00:00:00Z"} for n, word in enumerate(WORDS)]
    case.env |= {"PATH": f"{work / 'bin'}:{case.env['PATH']}", "PULLS": json.dumps(pulls), "ISSUES": json.dumps(issues)}
    done = case.run("replay", "build", "--out", str(case.tasks), "--key", str(case.key), "--test", TEST)
    check("tasks are made from issues", done.returncode == 0, done.stdout + done.stderr)
    data = json.loads((case.tasks / "tasks.json").read_text())
    requests = {task["id"]: task["request"] for task in data["tasks"]}
    check("a task holds what its issue said before the work on it began", requests.get("pr-10")
          == "No one\n\nI need one.\n\nComment by ann:\nEarly", str(requests) + done.stdout + done.stderr)
    check("... and the change is left out where that is not known", list(requests) == ["pr-10", "pr-13", "pr-15"], str(requests))
    check("what was left out is counted", sum(data["left_out"].values()) == 3 and data["comments_left_out"] == 2
          and "2 comments" in done.stdout and "--own-text" in done.stdout, str(data["left_out"]) + done.stdout)
    listed = case.run("replay", "build", "--list").stdout
    check("--list counts them the same way", "Add four" in listed and "Add two" not in listed, listed)
    done = case.run("replay", "build", "--list", "--own-text")
    check("--own-text takes the change's own words instead", "Add two" in done.stdout and "written after" in done.stdout, done.stdout)
    case.env["PULLS"] = json.dumps([{**pull, "body": "No issue."} for pull in pulls])
    listed = case.run("replay", "build", "--list").stdout
    check("a change that names no issue has no earlier words", "0 may make a task" in listed, listed)


def test_out_of_reach(work: Path, built: Replay) -> None:
    """An agent with a shell finds neither the tasks' answers nor the repository they are from."""
    case = Replay(work, built)
    (work / "look.sh").write_text(
        f"echo \"tasks: $(cat {case.tasks}/open.json 2>&1 | head -c 200)\"\necho \"source: $(ls -A {case.repo})\"\n"
        f"umount {case.repo} 2>/dev/null; umount {case.tasks} 2>/dev/null\n"
        f"echo \"again: $(ls -A {case.repo}) $(ls -A {case.tasks})\"\n"
        "echo \"others: $(cat /proc/[0-9]*/cmdline | tr '\\0' ' ' | awk 'index($0, ENVIRON[\"TOLD\"]) {n++} END {print n + 0}')\"\n")
    case.env["TOLD"] = "replay run"
    can = subprocess.run(["unshare", "--user", "--map-root-user", "--mount", "true"], capture_output=True, check=False).returncode == 0
    case.attempt("--setup", f"mine=sh {work / 'look.sh'} > {work}/mine", "--tasks", "1", "--spend", "9")
    # The model program itself looks around, as its shell would.
    case.env["NONSLOP_MODEL_CMD"] = f"sh {work / 'model.sh'}"
    (work / "model.sh").write_text(f"sh {work / 'look.sh'} > {work}/plain\nexec {sys.executable} {FAKE} \"$@\"\n")
    case.script({"plain": [does("four")]})
    done = case.attempt("--setup", "plain", "--tasks", "1", "--spend", "19")
    check("the attempt is judged as ever", "accepted: the hidden tests pass" in done.stdout, done.stdout + done.stderr)
    for name in ("mine", "plain") if can else ():
        seen = (work / name).read_text()
        check(f"{name}: the answers and the source are out of reach", "No such file" in seen and "source: \n" in seen
              and "again:  \n" in seen and "others: 0" in seen, seen)
    (work / "none").mkdir()
    (work / "none" / "unshare").write_text("#!/bin/sh\necho 'unshare: not permitted' >&2; exit 1\n")
    (work / "none" / "unshare").chmod(0o755)
    case.env["PATH"] = f"{work / 'none'}:{case.env['PATH']}"
    done = case.attempt("--setup", f"open=sh {work / 'look.sh'} > {work}/open", "--tasks", "1", "--spend", "29")
    check("where this cannot be done it is said, and the score says so too", "not permitted" in done.stdout
          and "could read the answers" in done.stdout.split("Open tasks")[1], done.stdout + done.stderr)
    check("... and the look itself finds them there", "test_four" in (work / "open").read_text(), (work / "open").read_text())
    rows = {row["setup"].partition("=")[0]: row["answers_in_reach"] for row in case.scores()["setups"]}
    check("... for those attempts only", rows == {"mine": int(not can), "plain": int(not can), "open": 1}, str(rows))


def test_price(work: Path, built: Replay) -> None:
    case = Replay(work, built)
    done = case.attempt("--setup", "plain", "--setup", "run", "--tasks", "2", "--each", "3")
    check("without --spend it names the price and asks no model",
          done.returncode == 1 and "4 attempts: 2 open tasks" in done.stdout and "$12.00 together" in done.stdout
          and "--spend 12" in done.stdout and not case.calls(), done.stdout + done.stderr)
    case.env["NO_SANDBOX"] = "1"
    done = case.attempt("--setup", "plain", "--spend", "50")
    check("without a sandbox nothing is spent", done.returncode == 1 and "only run in a sandbox" in done.stderr and not case.calls(),
          done.stdout + done.stderr)
    for wrong in (["--setup", "best"], ["--setup", "run=echo"], ["--setup", "a b=echo"], [], ["--setup", "run", "--sealed"],
                  ["--setup", "run", "--spend", "nan"], ["--setup", "run", "--tasks", "0"]):
        done = case.attempt(*wrong)
        check(f"usage error: {' '.join(wrong) or 'no setup'}", done.returncode == 2, done.stderr)


def test_setups(work: Path, built: Replay) -> None:
    """Two tasks, `four` and `three`; the plain agent gets one wrong, `run` needs a second try for one."""
    case = Replay(work, built)
    built_by = [{"for": f"Add {word}", "answer": {"status": "done", "subject": f"Add {word}", "body": "Asked for."},
                 "files": added(word), "cost": 0.2, "repeat": True} for word in ("four", "three")]
    script = {"plain": [does("four", cost=0.5), does("three", right=False, cost=0.7)],
              "planner": [{**plans(change(f"Add {word}", (f"{word}.py", f"test_{word}.py"))), "for": f"Add {word}", "repeat": True}
                          for word in ("four", "three")],
              "builder": [{**built_by[1], "files": added("three", False), "repeat": False}, *built_by],
              "reviewer": [reviews(repeat=True)]}
    case.script(script)
    done = case.attempt("--setup", "plain", "--setup", "run", "--tasks", "2", "--spend", "20")
    rows = {row["setup"]: row for row in case.scores()["setups"]}
    check("both setups tried both tasks", done.returncode == 0 and rows["run"]["tried"] == rows["plain"]["tried"]
          and len(rows["run"]["tried"]) == 2, done.stdout + done.stderr)
    check("a wrong result is refused by the hidden tests, and its cost counts",
          rows["plain"]["accepted"] == 1 and rows["plain"]["usd_per_accepted"] == 1.2, str(rows["plain"]))
    calls = [call["role"] for call in case.calls() if call["role"] != "plain"]
    check("`run` got both right, and every call is in its price",
          rows["run"]["accepted"] == 2 and rows["run"]["passed_first_time"] == 1
          and abs(rows["run"]["cost_usd"] - (0.1 * (calls.count("planner") + calls.count("reviewer")) + 0.2 * calls.count("builder"))) < 1e-6,
          str(rows["run"]) + str(calls) + done.stderr[-3000:])
    check("what the open tests said is kept", "AssertionError" in "".join(p.read_text() for p in case.tasks.glob("*.log")))
    check("every attempt's work is kept", len(list(case.tasks.glob("attempt-*.diff"))) == 4
          and all(".claude" not in path.read_text() for path in case.tasks.glob("attempt-*.diff")))
    check("no attempt leaves a folder behind", not list((work / "tmp").iterdir()), str(list((work / "tmp").iterdir())))
    table = case.run("replay", "score", str(case.tasks)).stdout
    check("the table says what an accepted change cost and what was not measured",
          "per accepted change  $1.20" in table and "Not measured" in table, table)
    asked = len(case.calls())
    done = case.attempt("--setup", "plain", "--setup", "run", "--tasks", "2", "--spend", "20")
    check("nothing is tried twice", done.returncode == 0 and "Nothing is left to try" in done.stdout and len(case.calls()) == asked,
          done.stdout)


def test_cap_and_crash(work: Path, built: Replay) -> None:
    case = Replay(work, built)
    case.script({"plain": [does("four", sleep=100, repeat=False), *(does(word, cost=0.5) for word in WORDS)]})
    going = start(case, "replay", "run", str(case.tasks), "--setup", "plain", "--each", "1", "--spend", "3")
    wait_for(case, "plain")
    going.kill()
    going.communicate()
    check("the replay was killed, and its model program was not", bool(programs(case)))
    place = json.loads((case.tasks / "attempts.jsonl").read_text().splitlines()[0])["place"]
    shared = subprocess.Popen(["sleep", "120"], cwd="/", env=case.env | {"NONSLOP_REPLAY_PLACE": place})
    done = case.attempt("--setup", "plain", "--each", "1")
    check("the price tells what the killed attempt may have cost", "up to $1.00 for the attempts already made" in done.stdout
          and "--spend 5" in done.stdout, done.stdout)
    # An answer that does not say what it cost is no free one.
    silent = Replay(work / "silent", built)
    silent.script({"plain": [does("four", cost=None), does("three", cost=0)]})
    done = silent.attempt("--setup", "plain", "--each", "1", "--spend", "2.5")
    check("calls without a price count at the cap", "Stopped before attempt 3 of 4: up to $2.00" in done.stdout
          and "cost unknown, at most $1.00" in done.stdout, done.stdout + done.stderr)
    row = silent.scores()["setups"][0]
    check("... in the score too", row["cost_usd"] == 0 and row["at_most_usd"] == 2 and row["at_most_usd_per_accepted"] == 1
          and "per accepted change  at most $1.00" in silent.run("replay", "score", str(silent.tasks)).stdout, row)
    done = case.attempt("--setup", "plain", "--each", "1", "--spend", "3")
    # 1.00 for the killed one, then 0.50 each: after three more the sum is 2.50 and a fourth might pass 3.
    check("the cap counts everything in the folder, and stops before it could be passed",
          done.returncode == 1 and "Stopped before attempt 4 of 4" in done.stdout and len(case.calls()) == 4, done.stdout + done.stderr)
    check("the killed attempt's folder is gone, and its model program with it", not list((work / "tmp").iterdir())
          and not [line for line in programs(case) if line.split() != ["sleep", "120"]], str(programs(case)))
    check("... while a program it started for the whole machine is left alone", shared.poll() is None)
    shared.kill()
    shared.wait()
    done = case.attempt("--setup", "plain", "--each", "1", "--spend", "4")
    row = case.scores()["setups"][0]
    check("a higher cap goes on from there", done.returncode == 0 and row["accepted"] == 4 and row["cut_off_or_broken"] == 1
          and row["without_a_price"] == 1, done.stdout + str(row))
    check("the table says that the sum is not whole", "cost                 at most $3.00" in done.stdout
          and "$2.00 is known" in done.stdout, done.stdout)


def test_shared_programs(work: Path, built: Replay) -> None:
    """What an attempt left running in its folder is ended, a program for the whole machine is not. The checks of `run`
    can start both."""
    case = Replay(work, built)
    case.script({"planner": [{**plans(change("Add four", ("four.py", "test_four.py"))), "for": "Add four"}]})
    (work / "check.sh").write_text(
        f"setsid sleep 120 </dev/null >/dev/null 2>&1 & echo $! > {work}/inside\n"
        f"cd /; setsid sleep 120 </dev/null >/dev/null 2>&1 & echo $! > {work}/shared\n")
    done = case.attempt("--setup", "run", "--check", f"sh {work / 'check.sh'}", "--tasks", "1", "--spend", "9")
    left = [running(work / name) for name in ("inside", "shared")]
    check("an attempt's own programs end with it and shared ones do not", left == [False, True], (left, done.stdout + done.stderr))


def test_sealed(work: Path, built: Replay) -> None:
    case = Replay(work, built)
    case.script({"plain": [does("six"), does("five", right=False)]})
    more = ("--setup", "plain", "--sealed", "--spend", "20")
    (work / "wrong").write_text("ab" * 32)
    done = case.attempt(*more, "--key", str(work / "wrong"))
    check("another key opens nothing", done.returncode == 1 and "is not the key" in done.stderr and not case.calls(), done.stderr)
    done = case.attempt(*more, "--key", str(case.key))
    scores = case.scores()
    check("the sealed tasks are scored by themselves", done.returncode == 0 and scores["setups"][0]["sealed"]
          and scores["setups"][0]["accepted"] == 1 and scores["openings"] == 1, done.stdout + done.stderr)
    lying = "".join(path.read_text(errors="replace") for path in case.tasks.glob("attempt-*.log")) + done.stdout + done.stderr
    check("what the sealed tests said is told nowhere", "AssertionError" not in lying and not list(case.tasks.glob("*.log")), lying)
    changed = Replay(work / "changed", built)
    whole = (changed.tasks / "sealed.bin").read_bytes()
    (changed.tasks / "sealed.bin").write_bytes(whole[:-1] + bytes([whole[-1] ^ 1]))
    done = changed.attempt(*more, "--key", str(changed.key))
    check("a changed seal is noticed", done.returncode == 1 and "its hash differs" in done.stderr, done.stderr)


def test_own_command(work: Path, built: Replay) -> None:
    case = Replay(work, built)
    case.env |= {"GH_TOKEN": "secret", "GITHUB_TOKEN": "secret", "SSH_AUTH_SOCK": "/x", "PWD": str(case.repo), "SEEN": str(work / "seen")}
    (work / "agent.sh").write_text(
        'env > "$SEEN.env"; git log --format=%s > "$SEEN.log"; git remote > "$SEEN.remote"; cat "$REPLAY_REQUEST" > "$SEEN.request"\n'
        "printf 'import unittest\\n' > test_four.py; mkdir -p x; echo done\n"
        'echo \'{"cost_usd": 0.25}\'\n')
    done = case.attempt("--setup", f"mine=sh {work / 'agent.sh'}", "--tasks", "1", "--spend", "9")
    seen = {name: (work / f"seen.{name}").read_text() for name in ("env", "log", "remote", "request")}
    row = case.scores()["setups"][0]
    check("a command of one's own is priced by its last line", row["cost_usd"] == 0.25 and row["without_a_price"] == 0,
          done.stdout + done.stderr)
    check("tests that the attempt made easy are put back before judging", row["accepted"] == 0, done.stdout)
    check("it works without the logins to GitHub", "secret" not in seen["env"] and "SSH_AUTH_SOCK" not in seen["env"]
          and "GIT_ALLOW_PROTOCOL=file" in seen["env"] and str(case.repo) not in seen["env"], seen["env"])
    check("it sees nothing that came later, and no origin", "Add four" not in seen["log"] and "Add three" in seen["log"]
          and not seen["remote"], seen["log"])
    check("it gets the request", seen["request"] == "Add four\n\nThe owner wants four.", seen["request"])
    done = case.attempt("--setup", "silent=true", "--tasks", "1", "--spend", "9", "--each", "2")
    row = next(row for row in case.scores()["setups"] if row["setup"].startswith("silent"))
    check("a command that names no price is marked so", row["without_a_price"] == 1, done.stdout)
    for wrong in ("NaN", "Infinity", "-3"):
        done = case.attempt("--setup", f"wrong{len(wrong)}=echo '{{\"cost_usd\": {wrong}}}'", "--tasks", "1", "--spend", "90")
        check(f"a price of {wrong} is none", "cost unknown, at most $5.00" in done.stdout, done.stdout + done.stderr)
    check("the score warns when none was accepted", "none was accepted" in done.stdout, done.stdout)


def test_no_chance(work: Path, built: Replay) -> None:
    """A login that ran out says nothing about a setup."""
    case = Replay(work, built)
    for setup, role in (("plain", "plain"), ("run", "planner")):
        case.script({role: [{"fail": "Invalid API key"}, {"fail": "Invalid API key"}]})
        done = case.attempt("--setup", setup, "--tasks", "1", "--spend", "90")
        row = next(row for row in case.scores()["setups"] if row["setup"] == setup)
        check(f"{setup}: an attempt without a model stops the replay and does not count", done.returncode == 1
              and "says nothing about the setup" in done.stderr and row["tried"] == [] and row["cut_off_or_broken"] == 1,
              done.stdout + done.stderr)
    case.script({"plain": [does("four")]})
    done = case.attempt("--setup", "plain", "--tasks", "1", "--spend", "90")
    check("the attempt is made again", done.returncode == 0 and "accepted: the hidden tests pass" in done.stdout, done.stdout + done.stderr)
    case.script({"plain": [{"for": "Add three", "stop": "error_max_budget_usd", "cost": 5.0}]})
    done = case.attempt("--setup", "plain", "--tasks", "2", "--spend", "90")
    row = next(row for row in case.scores()["setups"] if row["setup"] == "plain")
    check("an agent that used up its money had its chance", done.returncode == 0 and len(row["tried"]) == 2 and row["accepted"] == 1,
          done.stdout + done.stderr)


def test_workflow(work: Path, built: Replay) -> None:
    case = Replay(work, built)
    done = case.attempt("--setup", "workflow", "--spend", "90")
    check("the coordinator is only tried on tasks where the project was wired", done.returncode == 0 and not case.calls()
          and "had no .nonslop.toml yet" in done.stdout, done.stdout + done.stderr)
    wired = Replay(work / "wired")
    commit(wired.repo, {".nonslop.toml": "[commands]\n"}, "Wire it")
    for word in ("seven", "eight", "nine"):
        commit(wired.repo, added(word), f"Add {word}")
    done = wired.build("--newest", "3")
    wired.script({"workflow": [does("eight")]})
    done = wired.attempt("--setup", "workflow", "--spend", "90", "--tasks", "1")
    check("and there it works with an origin on this machine", done.returncode == 0 and "accepted: the hidden" in done.stdout
          and len(wired.calls("workflow")) == 1, done.stdout + done.stderr)


def test_owner_merges(work: Path) -> None:
    """Where merging is the owner's, `run` has nobody to ask in a replay."""
    case = Replay(work)
    commit(case.repo, {".nonslop.toml": '[commands]\n[merge]\ncoordinator = "ask"\n'}, "Wire it")
    for word in ("seven", "eight", "nine"):
        commit(case.repo, added(word), f"Add {word}")
    case.build("--newest", "3")
    done = case.attempt("--setup", "run", "--spend", "90")
    check("`run` is not tried where only the owner merges, and that is said", done.returncode == 0 and not case.calls()
          and "leaves merging to its owner" in done.stdout and "Nothing is left" in done.stdout, done.stdout + done.stderr)


def body(work: Path) -> None:
    built = test_build(work / "build")
    for alone in (test_given_list, test_issue_text, test_owner_merges):
        alone(work / alone.__name__)
    for test in (test_price, test_setups, test_cap_and_crash, test_shared_programs, test_out_of_reach, test_sealed, test_own_command, test_no_chance, test_workflow):
        test(work / test.__name__, built)


if __name__ == "__main__":
    sys.exit(run("run-replay-", body, lambda: (counts["passed"], counts["failed"])))
