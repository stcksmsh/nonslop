"""Tests for `nonslop keep`: what it records from requests and from running programs, what it shows when they change,
and how a change is accepted or a behaviour retired. Small throwaway projects, no network, no model."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
import types
from pathlib import Path
from typing import Any
from unittest import mock

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "tools" / "keep"))
from keep_cli import cmd_keep  # noqa: E402
from keep_marks import judge, settle  # noqa: E402
from keep_requests import read_request  # noqa: E402
from keep_store import dump  # noqa: E402

passed, failed = 0, 0

TODO = '''import json, sys, pathlib
STORE = pathlib.Path("tasks.json")
tasks = json.loads(STORE.read_text()) if STORE.exists() else []
command, *rest = sys.argv[1:] or ["list"]
if command == "add":
    tasks.append({"text": rest[0], "done": False})
    STORE.write_text(json.dumps(tasks))
    print(len(tasks))
elif command == "done":
    if int(rest[0]) > len(tasks):
        sys.exit("no such task")
    tasks[int(rest[0]) - 1]["done"] = True
    STORE.write_text(json.dumps(tasks))
elif command == "list":
    for number, task in enumerate(tasks, 1):
        print(f"{number}. [{'x' if task['done'] else ' '}] {task['text']}")
'''
SPEC = """# Tasks

```
$ python3 todo.py add "buy milk"
1
$ python3 todo.py list
1. [ ] buy milk
```

- `done N` marks a task. An unknown number is an error.
"""


def check(name: str, condition: object, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"PASS  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}  {detail}")


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def keep(folder: Path, *argv: str, stdin: str = "", agent: bool = False, terminal: bool | None = None,
         **env: str) -> tuple[int, str]:
    """The command as a person types it in `folder`, or as an agent runs it. At a terminal, `stdin` is what is typed when
    it asks; without the parameter there is one when neither an agent nor a pipe is given."""
    kind = Terminal if (not agent and not stdin if terminal is None else terminal) else io.StringIO
    said = kind()
    surroundings = {name: item for name, item in os.environ.items() if name not in ("CLAUDECODE", "NONSLOP_KEEP_WHERE")}
    surroundings |= env | ({"CLAUDECODE": "1"} if agent else {})
    with (mock.patch.dict(os.environ, surroundings, clear=True), contextlib.chdir(folder),
          contextlib.redirect_stdout(said), contextlib.redirect_stderr(said),
          mock.patch.object(sys, "stdin", kind(stdin))):
        code = cmd_keep(list(argv))
    return code, said.getvalue()


def yes(folder: Path, *argv: str, **env: str) -> tuple[int, str]:
    """The same with a yes to the question whether what is shown may run."""
    return keep(folder, *argv, stdin="y\n", terminal=True, **env)


def data(folder: Path, *argv: str, **more: Any) -> dict:
    return json.loads(yes(folder, *argv, "--json", **more)[1].split("[y/N] ")[-1])


def git(folder: Path, *argv: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *argv], cwd=folder, check=False,
                          capture_output=True, text=True).stdout


def project(work: Path, name: str, **files: str) -> Path:
    """A git repository with `files`; `__` in a name stands for a dot."""
    folder = work / name
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    for file, text in files.items():
        (folder / file.replace("__", ".")).write_text(text)
    commit(folder, "start")
    return folder


def commit(folder: Path, message: str) -> None:
    names = [name for name in git(folder, "ls-files", "-mo", "--exclude-standard", "-z").split("\0") if name]
    git(folder, "add", "--", *names)
    git(folder, "commit", "-qm", message)


def change(folder: Path, name: str, old: str, new: str) -> None:
    text = (folder / name).read_text()
    if text.count(old) != 1:
        raise ValueError(f"{old!r} stands {text.count(old)} times in {name}")
    (folder / name).write_text(text.replace(old, new))


def ids(folder: Path) -> list[str]:
    return sorted(path.stem for path in (folder / ".nonslop/keep/checks").glob("*.toml"))


def record_of(folder: Path, name: str) -> dict:
    return tomllib.loads((folder / f".nonslop/keep/checks/{name}.toml").read_text())


# -- a person's first use


def test_first_use(work: Path) -> None:
    folder = project(work, "first", todo__py=TODO, README__md=SPEC)
    code, said = keep(folder, "check")
    check("without a record, check says how to start", code == 2 and "keep learn README.md" in said, said)
    code, said = yes(folder, "learn")
    check("learn finds the README and records its example", code == 0 and "recorded 1 behaviour" in said, said)
    check("learn lists the rules that no example shows", "An unknown number is an error" in said, said)
    code, said = keep(folder, "check")
    check("a check with nothing changed is one line", code == 0 and said.count("\n") == 1 and "unchanged" in said, said)
    check("strict fails while a rule has no check", keep(folder, "check", "--strict")[0] == 1)
    missing = [one["id"] for one in data(folder, "list", "--open")["requirements"]]
    code, said = keep(folder, "add", "--proves", missing[-1], "--expect-exit", "1", "--contains", "no such",
                      "--", "python3", "todo.py", "done", "9")
    check("add ties a check to a rule", code == 0 and "exit 1" in said, said)
    keep(folder, "add", "--proves", missing[0], "--step", "python3 todo.py add a", "--step", "python3 todo.py done 1",
         "--", "python3 todo.py list")
    check("strict passes once every rule has a check", keep(folder, "check", "--strict")[0] == 0,
          keep(folder, "check", "--strict"))
    check("the user's own files are left alone", not (folder / "tasks.json").exists())

    change(folder, "todo.py", '{number}. [', '{number}) [')
    code, said = keep(folder, "check")
    check("a break fails the check", code == 1, said)
    check("one change in two checks is shown once", said.count("- 1. [") == 1 and "the same change in" in said, said)
    check("the difference shows both sides", "- 1. [" in said and "+ 1) [" in said, said)
    check("it says how to accept and to retire", "keep accept" in said and "keep retire" in said, said)
    check("the fix makes it quiet again", (change(folder, "todo.py", '{number}) [', '{number}. ['),
                                         keep(folder, "check")[0])[1] == 0)


def test_errors(work: Path) -> None:
    folder = project(work, "errors", todo__py=TODO)
    for argv, words in ((["learn"], "name a file"), (["learn", "nope.md"], "cannot be read"), (["add"], "name one thing"),
                        (["frobnicate"], ""), ([], ""), (["accept", "x"], "nothing is recorded"),
                        (["add", "--request", "tasks"], "a method and a path"),
                        (["add", "--proves", "spec#1", "--", "python3 todo.py"], "no requirement is called")):
        code, said = keep(folder, *argv)
        check(f"`keep {' '.join(argv)}` is a usage error in words", code == 2 and words in said and "Traceback" not in said, said)
    code, said = keep(folder, "add", "--", "python3 nothere.py")
    check("a command that crashes or cannot run is not recorded", code == 1 and "not recorded" in said and not ids(folder), said)
    code, said = keep(folder, "add", "--expect-out", "seven", "--", "python3 todo.py add x")
    check("a wrong expectation is not recorded, and shows what came", code == 1 and "- seven" in said and "+ 1" in said, said)
    code, said = keep(folder, "add", "--json", "--proves", "x#1", "--", "ls")
    check("errors are JSON with --json", code == 2 and "error" in json.loads(said), said)
    (folder / ".nonslop/keep").mkdir(parents=True, exist_ok=True)
    (folder / ".nonslop/keep/keep.toml").write_text("sevre = 'x'\n")
    code, said = keep(folder, "list")
    check("a mistyped setting is named with the known ones", code == 2 and "`sevre` is no setting" in said and "serve" in said, said)


# -- a request that changes


def test_requests(work: Path) -> None:
    folder = project(work, "requests", todo__py=TODO, one__md=SPEC)
    yes(folder, "learn", "one.md")
    [name] = ids(folder)
    (folder / "two.md").write_text(SPEC.replace("1. [ ] buy milk", "1) buy milk").replace("- `done N`", "- Now `done N`"))
    code, said = yes(folder, "learn", "two.md")
    check("a later request with another result changes the check", "changes a recorded behaviour" in said, said)
    check("and the old example is replaced, not lost", "replaced" in (folder / ".nonslop/keep/requests/one.toml").read_text())
    code, said = keep(folder, "check")
    check("an example that is not met yet is no break", code == 0 and "not met yet" in said, said)
    change(folder, "todo.py", '''{number}. [{'x' if task['done'] else ' '}] ''', "{number}) ")
    code, said = yes(folder, "learn")
    check("the new behaviour is recorded once it is there", "recorded 1 behaviour" in said and record_of(
        folder, name)["step"][-1]["out"].strip() == "1) buy milk", said)
    check("and the wanted change was never shown as a break", keep(folder, "check")[0] == 0)
    code, said = yes(folder, "learn", "two.md")
    check("learning the same file again changes nothing", "known already" in said and len(ids(folder)) == 1, said)
    (folder / "two.md").write_text("# Tasks\n\n- `done N` marks a task. An unknown number is an error.\n")
    code, said = yes(folder, "learn", "two.md")
    check("what a request no longer says is retired and listed", "no longer in it" in said, said)


def test_reader(work: Path) -> None:
    def calls(text: str) -> list[str]:
        return [step.get("run") or step.get("request") or step["python"]
                for one in read_request(text, work).examples for step in one.step]

    for text, wanted in (
            ("```sh\npython3 a.py x\n```\n\nOutput:\n\n```\n7\n```", ["python3 a.py x"]),
            ("`a.py --twice 4` prints `8`.", ["a.py --twice 4"]),
            ("```\ncurl -X POST localhost:8000/a -d '{\"b\": 1}'\n```", []),
            ("```sh\ncurl -X POST localhost:8000/a -d '{\"b\": 1}'\n```", ["POST /a"]),
            ("`GET /ping` returns 200.", ["GET /ping"]),
            ("`DELETE /items/ID` removes an item and answers 204.", []),
            ("`GET /items/7` answers with the item; an unknown one gives 404.", []),
            ("`GET /items/7` returns the item or 404.", []),
            ("```\nGET /items/{id}\n200\n```", []),
            (">>> 1 + 1\n2", ["1 + 1"]),
            ("```sh\npip install thing\nsudo rm -r /\ncurl https://example.com/x\n```", []),
            ("```sh\na.py <name>\n```", [])):
        check(f"reads {text[:46]!r}", calls(text) == wanted, calls(text))
    found = read_request("```\n$ a.py x\nboom\n(exit code 3)\n```", work).examples[0].step[0]["shown"]
    check("an exit code below the output is read", found == {"exit": 3, "out": "boom"}, found)
    found = read_request("Given `in.csv`:\n\n```\na,b\n```\n\n```\n$ a.py in.csv\n1\n```", work).examples[0].files
    check("a file shown before an example is given to it", found == {"in.csv": "a,b\n"}, found)
    for text, wanted in (
            ("GET /a\n200\n[]", {"request": "GET /a", "shown": {"status": 200, "reply": "[]"}}),
            ("GET /a\n404 Not Found", {"request": "GET /a", "shown": {"status": 404}}),
            ("POST /a\n{\"b\": 1}\n400\n{\"c\": 2}", {"request": "POST /a", "body": '{"b": 1}',
                                                   "shown": {"status": 400, "reply": '{"c": 2}'}}),
            ("POST /a\n{\n  \"b\":\n  200\n}", {"request": "POST /a", "body": '{\n  "b":\n  200\n}'})):
        found = read_request(f"```\n{text}\n```", work).examples[0].step[0]
        check(f"the answer below {text.splitlines()[:2]} is not sent as a body", found == wanted, found)


# -- output that changes from run to run


def test_noise(work: Path) -> None:
    # the last two kinds take turns, counted outside the project: chance would fail this test now and then
    folder = project(work, "noise", p__py=f"TURNS = {str(work / 'turns')!r}\n" + '''import datetime, os, random, sys, tempfile, time, uuid
kind = sys.argv[1]
with open(TURNS, "a") as turns:
    turns.write("x")
    turn = turns.tell()
if kind == "log":
    print(datetime.datetime.now().isoformat(), "started", uuid.uuid4(), "in", tempfile.mkdtemp(), "pid", os.getpid())
    print("took %.6f s" % random.random())
    print("rows: 3")
elif kind == "set":
    print("\\n".join({"pear", "fig", "apple", "plum", "lime"}))
elif kind == "coin":
    print(["heads", "tails", "edge"][turn % 3])
elif kind == "rare":
    print("late" if turn % 2 else "ok")
''')
    for kind in ("log", "set", "coin"):
        code, said = keep(folder, "add", "--", "python3", "p.py", kind)
        check(f"a program with changing output ({kind}) is recorded", code == 0, said)
    codes = [keep(folder, "check")[0] for _ in range(6)]
    check("six more runs of it show no difference", codes == [0] * 6, codes)
    change(folder, "p.py", "rows: 3", "rows: 4")
    code, said = keep(folder, "check")
    check("a real change beside the changing parts is seen", code == 1 and "+ rows: 4" in said and "started" not in said, said)
    change(folder, "p.py", "rows: 4", "rows: 3")
    change(folder, "p.py", '"lime"}', '"lemon"}')
    code, said = keep(folder, "check")
    check("a change in a list without order is seen", code == 1 and "+ lemon" in said and "- lime" in said, said)
    change(folder, "p.py", '"lemon"}', '"lime"}')

    # recorded while it was steady by chance: the replay runs a difference again before it is shown
    [name] = [one for one in ids(folder) if one.startswith("p-coin")]
    path = folder / f".nonslop/keep/checks/{name}.toml"
    text = path.read_text().replace("coin", "rare")
    path.unlink()
    path.with_name("p-rare.toml").write_text(text.split("[[step]]")[0] + "[[step]]\nrun = 'python3 p.py rare'\nexit = 0\n"
                                             'out = """\nok\n"""\n')
    keep(folder, "check", "p-rare", "--trust", terminal=True, stdin="y\n")  # as it was written by hand
    tries = [keep(folder, "check", "p-rare") for _ in range(4)]
    check("a flaky one is named unsteady, and not as a break", any("unsteady" in said for _, said in tries), tries)
    code, said = keep(folder, "accept", "p-rare", "--unsteady")
    check("accept --unsteady masks it", code == 0 and [keep(folder, "check")[0] for _ in range(4)] == [0] * 4, said)


def test_marks() -> None:
    def seen(out: str) -> dict:
        return {"steps": [{"exit": 0, "out": out, "err": ""}], "wrote": {}, "files": {}}

    def recorded(*outs: str) -> dict:
        steps, wrote, why = settle([{"run": "x"}], [seen(out) for out in outs])
        return {"step": steps, "wrote": wrote, "why": why}

    one = recorded("id 7f3a2b1c-9f3e-4a55-8b77-0f3f5a1b2c3d at 2026-01-02T03:04:05\n",
                   "id 0f3f5a1b-1111-4a55-8b77-7f3a2b1c2c3d at 2026-01-02T03:04:06\n")
    check("ids and times that changed are masked", not judge(one, seen("id 11111111-2222-4333-8444-555555555555 at 2027-05-06T07:08:09\n")), one)
    check("but the words around them still count", judge(one, seen("ID 11111111-2222-4333-8444-555555555555 at 2027-05-06T07:08:09\n")))
    one = recorded("price 12\n", "price 12\n")
    check("a number that did not change is kept", judge(one, seen("price 13\n")))
    for text in ("a\n", "", "no line end", "tab\there \\ and \"quotes\" and '''\n", "\x1b[31mred\x1b[0m\r\n", " lead\n\n\n"):
        table = {"step": [{"run": "x", "out": text}]}
        check(f"the record holds {text!r} exactly", tomllib.loads(dump(table)) == table, dump(table))


# -- files


def test_files(work: Path) -> None:
    folder = project(work, "files", todo__py=TODO, __gitignore="*.tmp\n")
    (folder / "tasks.json").write_text(json.dumps([{"text": "private", "done": False}]))
    keep(folder, "add", "--", "python3 todo.py add tea")
    [name] = ids(folder)
    held = record_of(folder, name)
    check("a check starts without the user's own data", held["step"][0]["out"].strip() == "1", held)
    check("the file it wrote is recorded", "tasks.json" in held["wrote"] and "private" not in str(held), held)
    check("the user's data is as it was", "private" in (folder / "tasks.json").read_text())
    change(folder, "todo.py", '"done": False}', '"done": False, "high": False}')
    check("one more field in a JSON file is no break", keep(folder, "check")[0] == 0, keep(folder, "check"))
    change(folder, "todo.py", '"done": False, "high": False}', '"open": True}')
    check("a field that is gone is one", keep(folder, "check")[0] == 1)
    change(folder, "todo.py", '"open": True}', '"done": False}')
    change(folder, "todo.py", '"tasks.json"', '"todo.json"')
    code, said = keep(folder, "check")
    check("a file with another name is one", code == 1 and "todo.json" in said and "tasks.json" in said, said)


# -- HTTP


SERVER = '''import json, os, uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
ITEMS = []
class Handler(BaseHTTPRequestHandler):
    def answer(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        self.answer(200, ITEMS) if self.path == "/items" else self.answer(404, {"error": "not found"})
    def do_POST(self):
        item = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        ITEMS.append({"id": str(uuid.uuid4()), "name": item["name"]})
        self.answer(201, ITEMS[-1])
    def log_message(self, *args): pass
HTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
'''


def test_http(work: Path) -> None:
    folder = project(work, "http", server__py=SERVER)
    code, said = keep(folder, "add", "--request", "GET /items")
    check("without a server the error says how to name one", code != 0 and "--serve" in said, said)
    code, said = keep(folder, "add", "--serve", "python3 server.py", "--step", 'POST /items {"name": "tea"}',
                      "--request", "GET /items")
    check("an HTTP call is recorded", code == 0 and "tea" in said, said)
    keep(folder, "add", "--request", "GET /nope")
    check("replays start from an empty server, with ids masked", [keep(folder, "check")[0] for _ in range(2)] == [0, 0])
    change(folder, "server.py", '"name": item["name"]', '"title": item["name"]')
    code, said = keep(folder, "check")
    check("a renamed field is shown", code == 1 and "title" in said and "name" in said, said)
    change(folder, "server.py", '"title": item["name"]', '"name": item["name"]')
    change(folder, "server.py", "self.answer(404,", "self.answer(400,")
    code, said = keep(folder, "check")
    check("a changed status is shown", "- 404" in said and "+ 400" in said, said)
    (folder / "server.py").write_text("import nothing_here\n" + SERVER)
    code, said = keep(folder, "check")
    check("a server that no longer starts is one break, with its error",
          code == 1 and "nothing_here" in said and "\n2. " not in said, said)


# -- functions, other languages


def test_functions(work: Path) -> None:
    folder = project(work, "functions", tools__py='''import os
def join(words: list, sep: str = "-") -> str:
    return sep.join(words)
def double(number: int) -> int:
    return number * 2
def wipe(path: str) -> None:
    os.remove(path)
def _hidden(x: int): return x
''', test_tools__py='from tools import join\nassert join(["a", "b"]) == "a-b"\n')
    code, said = yes(folder, "learn", "--functions", "tools.py")
    check("functions are recorded from calls in the project and from made-up values", "recorded 3 functions" in said, said)
    check("every call with made-up values is shown before it runs", "python: wipe(path='a b')" in said.split("[y/N]")[0], said)
    change(folder, "tools.py", "number * 2", "number * 3")
    code, said = keep(folder, "check")
    check("another result is shown", code == 1 and "tools.double" in said, said)
    change(folder, "tools.py", "number * 3", "number * 2")
    keep(folder, "add", "--python", "from tools import double", "--python", "double(21)")
    check("a line at a Python prompt is recorded", any(
        record_of(folder, name)["step"][-1].get("out", "").strip() == "42" for name in ids(folder)))


def test_languages(work: Path) -> None:
    folder = project(work, "shell", greet__sh='#!/bin/sh\n[ -n "$1" ] || { echo "who?" >&2; exit 2; }\necho "hello $1"\n')
    (folder / "greet.sh").chmod(0o755)
    keep(folder, "add", "--", "./greet.sh", "you two")
    code, said = keep(folder, "add", "--", "./greet.sh")
    check("a failing command is recorded only when the exit code is stated", code == 1 and "--expect-exit 2" in said, said)
    keep(folder, "add", "--expect-exit", "2", "--", "./greet.sh")
    change(folder, "greet.sh", "exit 2", "exit 3")
    code, said = keep(folder, "check")
    check("a shell program's exit code is kept", code == 1 and "- 2" in said and "+ 3" in said, said)
    if shutil.which("node"):
        folder = project(work, "node", cli__js='console.log(process.argv.slice(2).join("+"))\n',
                         package__json='{"name": "adder", "bin": "cli.js"}')
        code, said = keep(folder, "add", "--", "adder 1 2")
        check("a package's own command runs from its files", code == 0 and "1+2" in said, said)


# -- accept and retire


def test_accept(work: Path) -> None:
    folder = project(work, "accept", todo__py=TODO, one__md=SPEC)
    yes(folder, "learn", "one.md")
    keep(folder, "add", "--expect-exit", "1", "--", "python3 todo.py done 3")
    [listing, done] = sorted(ids(folder), key=lambda name: "done" in name)
    change(folder, "todo.py", '{number}. [', '{number}: [')
    said = keep(folder, "check")[1]
    check("one change can be settled with the line as it is shown", f"keep accept {listing} --because" in said
          and f"keep retire {listing} --because" in said, said)
    code, said = keep(folder, "accept", listing, "--because", "I felt like it", agent=True)
    check("an agent's own words accept nothing", code == 2 and "no request says" in said, said)
    code, said = keep(folder, "accept", listing, "--because", "1. [ ] buy milk", agent=True)
    check("nor do the words that asked for the old behaviour", code == 2 and "asks for the recorded behaviour" in said, said)
    code, said = keep(folder, "accept", listing, "--old-was-wrong", "it was ugly", agent=True)
    check("nor can an agent call wrong what a request asked for", code == 2 and "Quote the words" in said, said)
    code, said = keep(folder, "accept", "all", "--because", "x", agent=True)
    check("`all` is not for agents", code == 2, said)
    keep(folder, "learn", "-", "--name", "colon", stdin="Put a colon after the number, not a dot.\n")
    code, said = keep(folder, "accept", listing, "--because", "Put a colon after the number", agent=True)
    entry = record_of(folder, listing)["changed"][-1]
    check("a quoted request does, and the record says which", code == 0 and entry["request"] == "colon#1", (said, entry))
    check("then it is quiet", keep(folder, "check")[0] == 0)
    code, said = keep(folder, "accept", listing, "--because", "again")
    check("accepting what did not change is refused", code == 1 and "already gives" in said, said)

    change(folder, "todo.py", '"no such task"', '"there is no task 3"')
    before = record_of(folder, done)
    for more in ([], ["--exit-only"], ["--contains", "no task"]):
        code, said = keep(folder, "add", *more, "--expect-exit", "1", "--", "python3 todo.py done 3")
        check(f"recording a changed call again is no way round accept {' '.join(more)}",
              code == 1 and "recorded with another result" in said and record_of(folder, done) == before, said)
    code, said = keep(folder, "accept", done, "--old-was-wrong", "it did not name the number", agent=True)
    check("a seen behaviour that was a bug is replaced with a reason", code == 0, said)
    change(folder, "todo.py", '        sys.exit("there is no task 3")', "        raise RuntimeError")
    code, said = keep(folder, "accept", done, "--because", "crashing is fine")
    check("a crash cannot be accepted, not even by a person", code == 1 and "crashes" in said, said)
    code, said = keep(folder, "retire", done, "--because", "numbers go away")
    check("retire ends it", code == 0 and keep(folder, "check")[0] == 0, said)
    check("and the file still says why", record_of(folder, done)["retired"]["because"] == "numbers go away")
    check("a retired one stays out of the list unless asked for", "numbers" not in keep(folder, "list")[1]
          and done in keep(folder, "list", "--retired")[1])
    code, said = keep(folder, "retire", "one#2", "--because", "nobody needs it")
    check("a requirement can be retired too", code == 0, said)


def test_bugs(work: Path) -> None:
    folder = project(work, "bugs", todo__py=TODO.replace('sys.exit("no such task")', "raise IndexError"))
    change(folder, "todo.py", "raise IndexError", 'sys.exit("no such task")')
    commit(folder, "Fix the crash of done with an unknown number")
    code, said = keep(folder, "learn", "--bugs")
    check("fixed bugs are read from the history", "1 fixed bug found" in said and "without a check" in said, said)
    code, said = keep(folder, "add", "--bug", "Fix the crash of done with an unknown number", "--before", "HEAD~1", "--expect-exit", "1", "--",
                      "python3 todo.py done 9")
    check("a check that fails before the fix is tied to the bug", code == 0 and keep(folder, "check", "--strict")[0] == 0, said)
    code, said = keep(folder, "add", "--bug", "another", "--before", "HEAD~1", "--", "python3 todo.py list")
    check("one that does not show the bug is refused", code == 2 and "does not show the bug" in said, said)
    change(folder, "todo.py", 'sys.exit("no such task")', "raise IndexError")
    code, said = keep(folder, "check")
    check("the bug is caught when it comes back", code == 1 and "IndexError" in said, said)


def test_batch_and_session(work: Path) -> None:
    folder = project(work, "batch", todo__py=TODO)
    items = [{"run": "python3 todo.py done 9", "exit": 1, "contains": "no such"},
             {"step": [{"run": "python3 todo.py list"}], "files": {"tasks.json": '[{"text": "given", "done": true}]'}},
             {"run": "python3 todo.py list", "surprise": 1}]
    code, said = keep(folder, "add", "--batch", "-", stdin=json.dumps(items))
    check("a batch names what it cannot use, and what waits for a yes",
          code == 1 and len(ids(folder)) == 2 and "`surprise` is not known" in said and said.count("not run yet") == 2, said)
    code, said = yes(folder, "check", "--trust")
    check("after the yes it is recorded", code == 0 and any("[x] given" in str(record_of(folder, name)) for name in ids(folder)), said)
    change(folder, "todo.py", '"no such task"', '"no such task, sorry"')
    check("`contains` keeps only that part", keep(folder, "check")[0] == 0, keep(folder, "check"))

    calls = ["cd x && python3 todo.py add seen", "python3 todo.py list | head -3", "python3 todo.py add y > out.txt",
             "rm -r todo.py", "python3 -c 'print(1)'", "python3 todo.py add /etc/passwd"]
    path = folder / "session.jsonl"
    path.write_text("\n".join(json.dumps({"message": {"content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": call}}]}}) for call in calls))
    found = data(folder, "learn", "--session", str(path))["session"]
    check("a session gives the plain calls of the program, nothing else",
          sorted(one["id"].rsplit("-", 1)[0] for one in found) == ["todo-add-passwd", "todo-add-seen", "todo-add-y-out-txt", "todo-list"], found)


# -- a record from elsewhere


def test_strangers(work: Path) -> None:
    folder = project(work, "ours", todo__py=TODO)
    keep(folder, "add", "--", "python3 todo.py add x")
    commit(folder, "record")
    git(work, "clone", "-q", str(folder), "theirs")
    theirs = work / "theirs"
    mark = work / "ran"
    [name] = ids(theirs)
    change(theirs, f".nonslop/keep/checks/{name}.toml", 'run = "python3', f'run = "touch {mark}; python3')
    commit(theirs, "changed by somebody")
    boxed: list[list[str]] = []

    def sandboxed(command: list[str], top: Path, **_: object) -> types.SimpleNamespace:
        boxed.append(command)
        done = subprocess.run(command, cwd=top, capture_output=True, text=True, check=False)
        return types.SimpleNamespace(code=done.returncode, out=done.stdout, err=done.stderr, timed_out=False)

    class Unavailable(Exception):
        pass

    def none(*_: object, **__: object) -> None:
        raise Unavailable("no sandbox on this machine")

    with mock.patch.dict(sys.modules, sandbox=types.SimpleNamespace(run=none, SandboxUnavailable=Unavailable)):
        code, said = keep(theirs, "check")
        check("a check from elsewhere does not run here without the sandbox",
              not mark.exists() and "never let in on this machine" in said and code == 3, said)
        check("strict does not pass over it", keep(theirs, "check", "--strict")[0] == 1)
    with mock.patch.dict(sys.modules, sandbox=types.SimpleNamespace(run=sandboxed, SandboxUnavailable=Unavailable)):
        code, said = keep(theirs, "check")
        check("with one it runs there", len(boxed) == 1 and "1 behaviour unchanged" in said, (boxed, said))
        code, said = keep(folder, "check", NONSLOP_KEEP_WHERE="sandbox")
        check("NONSLOP_KEEP_WHERE=sandbox runs one's own checks there too", len(boxed) == 2 and code == 0, said)
    mark.unlink(missing_ok=True)
    code, said = keep(theirs, "check", "--trust", terminal=True, stdin="y\n")
    check("--trust runs it here", code == 0 and mark.exists(), said)
    for kind, name in (("relative", "../../escape"), ("absolute", work / "escape")):
        (theirs / ".nonslop/keep/checks/out.toml").write_text(
            f'title = "x"\nfrom = "observed"\n[files]\n"{name}" = "x"\n[[step]]\nrun = "true"\n')
        code, said = keep(theirs, "check", "--trust", terminal=True, stdin="y\n")
        check(f"a check cannot place files outside its copy by {kind} path",
              "not inside the project" in said and not (work / "escape").exists(), said)


def test_given_file_over_a_link(work: Path) -> None:
    folder = project(work, "link", show__py="print(open('data.txt').read())\n")
    outside = work / "outside.txt"
    outside.write_text("mine")
    (folder / "data.txt").symlink_to(outside)
    (work / "given.txt").write_text("given")
    code, said = keep(folder, "add", "--file", f"data.txt={work / 'given.txt'}", "--", "python3 show.py")
    check("a given file replaces a link and leaves what it leads to alone",
          code == 0 and "given" in said and outside.read_text() == "mine", said)
    code, said = keep(folder, "add", "--", "python3 show.py")
    check("the link is back for the next check", code == 0 and "mine" in said, said)


def test_merges(work: Path) -> None:
    folder = project(work, "merge", todo__py=TODO, one__md=SPEC)
    yes(folder, "learn", "one.md")
    [name] = ids(folder)
    commit(folder, "record")
    git(folder, "switch", "-qc", "other")
    keep(folder, "add", "--expect-exit", "1", "--", "python3 todo.py done 8")
    commit(folder, "one more check")
    git(folder, "switch", "-q", "main")
    keep(folder, "add", "--expect-exit", "1", "--", "python3 todo.py done 9")
    commit(folder, "another check")
    said = git(folder, "merge", "other", "-m", "merge")
    check("checks added on two branches merge without a conflict", "CONFLICT" not in said and len(ids(folder)) == 3, said)
    check("and the merged record passes", keep(folder, "check")[0] == 0)

    git(folder, "switch", "-qc", "left")
    change(folder, "todo.py", '{number}. [', '{number}: [')
    keep(folder, "accept", name, "--because", "left")
    commit(folder, "left")
    git(folder, "switch", "-q", "main")
    git(folder, "switch", "-qc", "right")
    change(folder, "todo.py", '{number}. [', '{number}) [')
    keep(folder, "accept", name, "--because", "right")
    commit(folder, "right")
    said = git(folder, "merge", "left", "-m", "merge")
    check("the same check changed on both sides is a conflict", "CONFLICT" in said, said)
    git(folder, "checkout", "--theirs", "todo.py")
    code, said = keep(folder, "check")
    check("the record is still read, and the conflict named", "merge conflict in" in said and code == 0, said)
    code, said = keep(folder, "accept", name)
    held = (folder / f".nonslop/keep/checks/{name}.toml").read_text()
    check("accept keeps the side that the program follows", code == 0 and "<<<<" not in held and "1: [ ] buy milk" in held, (said, held))
    check("with the reasons of both sides", "left" in held and "right" in held, held)
    (folder / f".nonslop/keep/checks/{name}.toml").write_text("title = 'cut off\n")
    code, said = keep(folder, "check")
    check("a file that cannot be read fails the check by name", code == 1 and name in said and "cannot be read" in said, said)


def test_examples_met_on_another_branch(work: Path) -> None:
    folder = project(work, "branches", one__md=SPEC)
    yes(folder, "learn", "one.md")
    commit(folder, "the request")
    git(folder, "switch", "-qc", "first")
    (folder / "todo.py").write_text(TODO)
    keep(folder, "check")
    commit(folder, "the program")
    git(folder, "switch", "-q", "main")
    git(folder, "switch", "-qc", "unrelated")
    code, said = keep(folder, "check")
    check("an example met on a branch that is not merged is no break here",
          code == 0 and "recorded behaviour changed" not in said, said)
    git(folder, "switch", "-q", "main")
    git(folder, "merge", "first")
    git(folder, "switch", "-qc", "second")
    change(folder, "todo.py", "{number}. [", "{number}: [")
    code, said = keep(folder, "check")
    check("one met on a merged branch is", code == 1 and "1 recorded behaviour changed" in said, said)


# -- a project that is broken or slow


def test_broken_projects(work: Path) -> None:
    folder = project(work, "build", make__sh="cp source.txt built.txt\n", source__txt="one\n", __gitignore="built.txt\n")
    code, said = keep(folder, "add", "--build", "sh make.sh", "--", "cat built.txt")
    check("a project that needs a build is built first", code == 0 and "| one" in said, said)
    change(folder, "make.sh", "cp source.txt built.txt", "echo no rule >&2; exit 1")
    code, said = keep(folder, "check")
    check("a failed build is said once", code == 1 and "does not build" in said and "no rule" in said and "accept" not in said, said)

    folder = project(work, "syntax", todo__py=TODO)
    for command in ("add a", "list", "add b"):
        keep(folder, "add", "--", f"python3 todo.py {command}")
    (folder / "todo.py").write_text(TODO + "\n)\n")
    code, said = keep(folder, "check")
    check("a program that no longer starts is one break", code == 1 and "SyntaxError" in said and "\n2. " not in said, said)


def test_slow(work: Path) -> None:
    folder = project(work, "slow", p__py="import sys, time\ntime.sleep(float(sys.argv[1]))\nprint('awake')\n")
    (folder / ".nonslop/keep").mkdir(parents=True)
    (folder / ".nonslop/keep/keep.toml").write_text("step_timeout = 1\n")
    started = time.monotonic()
    code, said = keep(folder, "add", "--", "python3 p.py 60")
    check("a command that hangs is stopped and not recorded",
          code == 1 and "did not end in time" in said and time.monotonic() - started < 20, (time.monotonic() - started, said))
    keep(folder, "add", "--", "python3 p.py 0")
    change(folder, "p.py", "float(sys.argv[1])", "60")
    started = time.monotonic()
    code, said = keep(folder, "check")
    check("one that hangs since a change is a break", code == 1 and time.monotonic() - started < 20, said)


def test_model(work: Path) -> None:
    folder = project(work, "model", todo__py=TODO, one__md=SPEC)
    yes(folder, "learn", "one.md")
    before = ids(folder)
    rules = [one["id"] for one in data(folder, "list", "--open")["requirements"]]
    asked: list[str] = []

    def ask(prompt: str, **_: object) -> types.SimpleNamespace:
        asked.append(prompt)
        return types.SimpleNamespace(cost_usd=0.01, data={"checks": [
            {"proves": [rules[-1]], "step": [{"run": "python3 todo.py done 9", "exit": 1, "contains": "no such task"}]},
            {"proves": [rules[0]], "step": [{"run": "python3 todo.py list", "contains": "[y]"}]},
            {"proves": [rules[0]], "step": [{"run": f"python3 todo.py list; touch {mark}"}]},
            {"proves": [rules[0]], "step": [{"run": "python3 todo.py list; exit 7"}]}]})

    mark = work / "ran-by-model"
    with mock.patch.dict(sys.modules, model=types.SimpleNamespace(ask=ask)):
        code, said = keep(folder, "learn", "--with-model", terminal=True, stdin="n\n")
        check("what the model wrote is shown first, and does not run after a no",
              f"touch {mark}" in said.split("[y/N]")[0] and "4 checks not run" in said and not mark.exists(), said)
        for name in ids(folder):
            if name not in before:
                (folder / f".nonslop/keep/checks/{name}.toml").unlink()
        code, said = yes(folder, "learn", "--with-model")
    check("the model is asked for the rules without a check", rules[-1] in asked[0] and code == 0, asked)
    check("a check the program passes is recorded", "wrote 2 checks that the program passes" in said, said)
    check("one it fails is shown as a possible bug", "may be a bug" in said and "[y]" in said, said)
    check("and one that fails", "exit code 7" in said and mark.exists(), said)


def body(work: Path) -> None:
    os.environ["XDG_STATE_HOME"] = str(work / "state")  # not the real one
    for test in (test_first_use, test_errors, test_requests, test_reader, test_noise, test_files, test_http, test_functions,
                 test_languages, test_accept, test_bugs, test_batch_and_session, test_strangers,
                 test_given_file_over_a_link, test_merges,
                 test_examples_met_on_another_branch, test_broken_projects, test_slow, test_model):
        test(work)
    test_marks()


if __name__ == "__main__":
    sys.exit(run("keep-", body, lambda: (passed, failed)))
