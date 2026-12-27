"""Tests that `nonslop keep` never passes a break off as fine, and that a replay stays inside its limits."""
import os
import subprocess
import sys
import time
from pathlib import Path

import test_keep
from harness import run
from test_keep import change, check, git, ids, keep, yes
from test_keep import project as folder_with
from test_keep_hook import DIFFERENCE, PROGRAM, SUM, edit, hook, project, silent

SERVER = """import http.server, os, time
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        kind = open("kind").read()
        if kind == "slow":
            for _ in range(60):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.5)
        elif kind == "large":
            while True:
                self.wfile.write(b"x" * 1000000)
        elif kind == "deep":
            self.wfile.write(b"[" * 200000)
        self.wfile.write(b"ok")
    def log_message(self, *_):
        pass
http.server.HTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
"""


# -- breaks that must be told


def test_without_git(work: Path) -> None:
    outside = work / "outside"
    (outside / ".nonslop" / "keep").mkdir(parents=True)
    (outside / "calc.py").write_text(PROGRAM)
    first = work / "first"
    first.mkdir()
    git(first, "init", "-q")
    (first / "calc.py").write_text(PROGRAM)
    around = project(work, "around", recorded=False)
    (around / ".gitignore").write_text("ignored\n")
    ignored = around / "ignored"
    (ignored / ".nonslop" / "keep").mkdir(parents=True)
    (ignored / "calc.py").write_text(PROGRAM)
    os.environ["GIT_CEILING_DIRECTORIES"] = str(work)  # tests run below a repository
    for kind, folder in (("no git", outside), ("no commit", first), ("a folder that git ignores", ignored)):
        code, said = keep(folder, "add", "--", "python3 calc.py add 1 2")
        check(f"with {kind}, a check is recorded", code == 0, said)
        hook(folder, "prompt", prompt="x")
        check(f"with {kind}, a stop without a change is silent", silent(hook(folder, "stop")))
        edit(folder, SUM, DIFFERENCE)
        done = hook(folder, "stop")
        check(f"with {kind}, a break sends the agent back", done.returncode == 2 and "- 3" in done.stderr, done)
    del os.environ["GIT_CEILING_DIRECTORIES"]


def test_a_break_that_returns(work: Path) -> None:
    folder = project(work, "returns")
    hook(folder, "prompt", prompt="one")
    edit(folder, SUM, DIFFERENCE)
    codes = [hook(folder, "stop").returncode for _ in range(2)]
    check("the agent is sent back, then let go", codes == [2, 0], codes)
    hook(folder, "prompt", prompt="two")
    (folder / "calc.py").write_text(PROGRAM)
    check("the repair is silent", silent(hook(folder, "stop")))
    hook(folder, "prompt", prompt="three")
    edit(folder, SUM, DIFFERENCE)
    done = hook(folder, "stop")
    check("breaking it again sends the agent back again", done.returncode == 2 and "- 3" in done.stderr, done)

    hook(folder, "stop")
    (folder / "calc.py").write_text(PROGRAM)
    check("a repair in the same turn is silent", silent(hook(folder, "stop")))
    edit(folder, SUM, DIFFERENCE)
    done = hook(folder, "stop")
    check("breaking it once more in that turn sends the agent back", done.returncode == 2 and "- 3" in done.stderr, done)

    hook(folder, "stop")
    (folder / "calc.py").write_text(PROGRAM)  # by the user, between two turns
    hook(folder, "prompt", prompt="four")
    edit(folder, SUM, DIFFERENCE)
    done = hook(folder, "stop")
    check("also when it was the user who repaired it", done.returncode == 2 and "- 3" in done.stderr, done)


def test_a_turn_that_was_broken_off(work: Path) -> None:
    prompts = {"continue": "continue", "a notice": "<task-notification>done</task-notification>",
               "a system notice": "<system-reminder>note</system-reminder>"}
    for number, (what, prompt) in enumerate(prompts.items()):
        folder = project(work, f"broken-off-{number}")
        hook(folder, "prompt", prompt="one")
        edit(folder, SUM, DIFFERENCE)
        for _ in range(2):  # no Stop hook ran: the user pressed Esc, or the notice came in the middle of the turn
            hook(folder, "prompt", prompt=prompt)
        done = hook(folder, "stop")
        check(f"{what}: a break from before it sends the agent back", done.returncode == 2 and "- 3" in done.stderr, done)
    folder = project(work, "broken-off-new")
    edit(folder, SUM, DIFFERENCE)
    said = []
    for prompt in ("one", "two", "three"):
        hook(folder, "prompt", prompt=prompt)
        said.append(hook(folder, "stop").stdout)
    check("a session that starts on a broken project says so at every stop",
          all("1 recorded behaviour changed" in one for one in said), said)


def test_what_did_not_run(work: Path) -> None:
    folder = folder_with(work, "not-run", app__py="print('a')\n")
    code, said = keep(folder, "check")
    check("with an empty record `check` is no pass", code == 2, (code, said))
    keep(folder, "add", "--", "python3 app.py", agent=True)
    code, said = keep(folder, "check")
    check("when nothing ran it is not one either", code == 3 and "not run" in said, (code, said))
    said = []
    for prompt in ("one", "two", "three"):
        hook(folder, "prompt", prompt=prompt)
        said.append(hook(folder, "stop").stdout)
    check("each stop says how many did not run, in one line", all("1 of 1 check not run" in one for one in said), said)
    keep(folder, "add", "--", "python3 app.py two")
    code, said = keep(folder, "check")
    check("when some did not run the exit code says so", code == 4, (code, said))
    change(folder, "app.py", "'a'", "'b'")
    code, said = keep(folder, "check")
    check("a break counts for more", code == 1, (code, said))
    change(folder, "app.py", "'b'", "'a'")
    yes(folder, "check", "--trust")
    code, said = keep(folder, "check")
    check("when all ran it is 0", code == 0 and silent(hook(folder, "stop")), (code, said))


def test_a_build_that_fails(work: Path) -> None:
    folder = folder_with(work, "builds", src="a\n")
    build = "if grep -q broken src; then echo broken at $(date +%s%N); false; else cp src out; fi"
    code, said = keep(folder, "add", "--build", build, "--", "cat out")
    check("a check behind a build is recorded", code == 0, said)
    hook(folder, "prompt", prompt="one")
    (folder / "src").write_text("broken\n")
    codes = [hook(folder, "stop").returncode for _ in range(2)]
    check("a build that fails sends the agent back, once", codes == [2, 0], codes)
    hook(folder, "prompt", prompt="two")
    with (folder / "src").open("a") as handle:
        handle.write("broken\n")
    done = hook(folder, "stop")
    check("in the next turn the user hears that nothing was checked",
          done.returncode == 0 and "still does not build" in done.stdout, done)
    done = hook(folder, "stop")
    check("and at every stop while that is so", "still does not build" in done.stdout, done)
    hook(folder, "prompt", prompt="four")
    (folder / "src").write_text("a\n")
    done = hook(folder, "stop")
    check("once it builds it is silent", silent(done), done)
    hook(folder, "prompt", prompt="five")
    (folder / "src").write_text("broken\n")
    check("and a later failure sends back again", hook(folder, "stop").returncode == 2)


def learned(work: Path, name: str, prompt: str) -> Path:
    folder = folder_with(work, name, app__py="print('total 6')\n", spec__md="```\n$ python3 app.py\ntotal 6\n```\n")
    yes(folder, "learn", "spec.md")
    test_keep.commit(folder, "record")
    hook(folder, "prompt", prompt=prompt)
    change(folder, "app.py", "total 6", "total 999")
    return folder


def recorded(folder: Path, name: str) -> str:
    return (folder / f".nonslop/keep/checks/{name}.toml").read_text()


def test_a_text_the_agent_wrote(work: Path) -> None:
    changed = "```\n$ python3 app.py\ntotal 999\n```\n"
    folder = learned(work, "vouched", "tidy the code")
    (folder / "notes.md").write_text(changed)
    [name] = ids(folder)
    said = keep(folder, "learn", "notes.md", agent=True)[1]
    check("an agent's own text changes no recorded result", "total 6" in recorded(folder, name), said)
    check("and the agent is told what to do instead", "not changed" in said and f"accept {name}" in said, said)
    done = hook(folder, "stop")
    check("so the break is still told", done.returncode == 2 and "- total 6" in done.stderr, done)
    said = keep(folder, "learn", "-", agent=True, stdin=changed)[1]
    check("nor does a text it types", "total 6" in recorded(folder, name), said)
    (folder / "spec.md").write_text(changed)
    said = keep(folder, "learn", "spec.md", agent=True)[1]
    check("nor a request that it edited", "total 6" in recorded(folder, name), said)

    folder = learned(work, "named", "the numbers in notes.md are the new ones")
    (folder / "notes.md").write_text(changed)
    [name] = ids(folder)
    said = keep(folder, "learn", "notes.md", agent=True)[1]
    check("a text written after the user named it counts for nothing", "total 6" in recorded(folder, name), said)
    hook(folder, "prompt", prompt="yes, notes.md is right as it is")
    said = keep(folder, "learn", "notes.md", agent=True)[1]
    check("one that the user named as it is changes the record", "total 999" in recorded(folder, name), said)
    done = hook(folder, "stop")
    check("and the user is told", done.returncode == 0 and "another result is expected" in done.stdout, done)

    folder = learned(work, "person", "tidy the code")
    (folder / "notes.md").write_text(changed)
    [name] = ids(folder)
    keep(folder, "learn", "notes.md")
    check("a person's own learn needs no quote", "total 999" in recorded(folder, name))


def test_late_is_said_each_time(work: Path) -> None:
    folder = project(work, "late", settings="budget = 2\n")
    edit(folder, "import random, sys, time\n", "import random, sys, time\ntime.sleep(30)\n")
    for turn in ("one", "two"):
        hook(folder, "prompt", prompt=turn)
        edit(folder, "import random", f"# {turn}\nimport random")
        stops = [hook(folder, "stop") for _ in range(2)]
        said = "".join(done.stdout for done in stops)
        check(f"turn {turn}: what was not reached is said", "not reached in time" in said, stops)


# -- limits


def test_replies(work: Path) -> None:
    folder = folder_with(work, "replies", server__py=SERVER, kind="ok")
    code, said = keep(folder, "add", "--serve", "exec python3 server.py", "--request", "GET /")
    check("a server's reply is recorded", code == 0, said)
    with (folder / ".nonslop/keep/keep.toml").open("a") as handle:
        handle.write("budget = 3\n")
    for kind in ("slow", "large", "deep"):
        hook(folder, "prompt", prompt=kind)
        (folder / "kind").write_text(kind)
        started = time.monotonic()
        done = hook(folder, "stop")
        took = time.monotonic() - started
        said = done.stdout + done.stderr
        check(f"a reply that is too {kind} is told, inside the budget",
              took < 9 and "Traceback" not in said and "was not checked" not in said and
              ("not reached in time" in said if kind == "slow" else done.returncode == 2), (took, done))


def read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:  # ended meanwhile
        return b""


def test_what_was_started_is_stopped(work: Path) -> None:
    folder = folder_with(work, "daemon", app__py="import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', "
                         "'import time; time.sleep(47.313)'], start_new_session=True, stdout=subprocess.DEVNULL, "
                         "stderr=subprocess.DEVNULL)\nprint('ok')\n")
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(86)"], start_new_session=True) as other:
        code, said = keep(folder, "add", "--", "python3 app.py")
        time.sleep(0.3)
        left = [entry.parent.name for entry in Path("/proc").glob("[0-9]*/cmdline") if b"47.313" in read(entry)]
        if sys.platform == "linux":
            check("a child in a session of its own is stopped", code == 0 and not left, (said, left))
        check("a process that the replay did not start goes on", other.poll() is None)
        other.kill()


def test_one_bad_file(work: Path) -> None:
    cases = (("no title", "title = ", "titel = "), ("steps that are text", "[[step]]", "step = 'x'\n[other]"),
             ("text for an exit code", "exit = 0", "exit = 'zero'"), ("a line that is no TOML", "title", "= = title"))
    for number, (what, old, new) in enumerate(cases):
        folder = project(work, f"bad-{number}")
        hook(folder, "prompt", prompt="x")
        [bad] = [name for name in ids(folder) if "sub" in name]
        path = folder / f".nonslop/keep/checks/{bad}.toml"
        text = path.read_text()
        path.write_text(text.replace(old, new, 1))
        check(f"{what}: the file is changed", path.read_text() != text, text)
        code, said = keep(folder, "check")
        check(f"{what}: it is named, and the others run", code == 1 and bad in said and "1 behaviour unchanged" in said, said)
        edit(folder, SUM, DIFFERENCE)
        done = hook(folder, "stop")
        check(f"{what}: a break beside it is told", done.returncode == 2 and "- 3" in done.stderr, done)


def body(work: Path) -> None:
    os.environ["XDG_STATE_HOME"] = str(work / "state")  # not the real one
    for test in (test_without_git, test_a_break_that_returns, test_a_turn_that_was_broken_off,
                 test_what_did_not_run, test_a_build_that_fails, test_a_text_the_agent_wrote,
                 test_late_is_said_each_time, test_replies, test_what_was_started_is_stopped, test_one_bad_file):
        test(work)


if __name__ == "__main__":
    sys.exit(run("keep-stop-", body, lambda: (test_keep.passed, test_keep.failed)))
