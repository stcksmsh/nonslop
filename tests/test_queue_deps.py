"""Test choice must never leave out a test that could have failed. Each case plants one dependency, changes it, and
checks that its test would run, while a test that uses none of it stays left out.
Run: python3 tests/test_queue_deps.py
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from multiprocessing import shared_memory
from pathlib import Path

from harness import run
from queuelab import KEY, KEY_NAME, check, git, make_repo, totals, write

import depwatch
import passes
import testpick

GO = "import glob, os, socket, subprocess, sys\nsys.path.insert(0, os.getcwd())\n"
SAY = "subprocess.run({}, check=True, stdout=subprocess.DEVNULL)\n"


@dataclass
class Case:
    what: str
    body: str                                          # the planted test
    change: dict[str, str | None] = field(default_factory=dict)  # file -> new text, None deletes it
    do: Callable[["Lab"], None] | None = None          # or any other change, and
    undo: Callable[["Lab"], None] | None = None        # how to take it back
    others: bool = True                                # whether a test that does not use it stays left out
    blind: bool = False                                # the Python hooks alone cannot follow it, so it always runs


@dataclass
class Lab:
    repo: Path
    home: Path
    made: list[Path] = field(default_factory=list)


def setting(value: str) -> Callable[[Lab], None]:
    return lambda lab: git(lab.repo, "config", "demo.planted", value) and None


def personal(value: str) -> Callable[[Lab], None]:
    return lambda lab: write(lab.home, {".gitconfig": f"[demo]\n\tuser = {value}\n"})


def variable(value: str) -> Callable[[Lab], None]:
    return lambda _: os.environ.update(NONSLOPLAB_PLANTED=value)


def outside(value: str) -> Callable[[Lab], None]:
    return lambda lab: write(lab.home, {".toolrc": value})


def executable(mode: int) -> Callable[[Lab], None]:
    return lambda lab: (lab.repo / "tool.sh").chmod(mode)


def in_git(name: str, text: str) -> Callable[[Lab], None]:
    """Makes a file in .git; restore() takes away what was made this way."""
    def do(lab: Lab) -> None:
        write(lab.repo, {f".git/{name}": text})
        lab.made.append(lab.repo / ".git" / name)
    return do


CASES = {
    "subprocess": Case("a file read by a program it starts", SAY.format("['cat', 'data/a.txt']"), {"data/a.txt": "2"},
                       blind=True),
    "shell": Case("a file read by a shell it starts", "assert os.system('cat data/a.txt > /dev/null') == 0\n",
                  {"data/a.txt": "2"}, blind=True),
    "python_child": Case("a module imported by a Python process it starts",
                         SAY.format("[sys.executable, '-c', 'import helper']"), {"helper.py": "Y = 1\n"}),
    "import": Case("a module it imports", "import helper\n", {"helper.py": "Y = 1\n"}),
    "shadow": Case("a new file that hides a module it imports", "import colorsys\n", {"colorsys.py": ""}, others=False),
    "glob_new": Case("a new file matched by a glob", "assert glob.glob('data/*.txt')\n", {"data/new.txt": "x"}),
    "walk_new": Case("a new file deep in a folder it walks", "assert list(os.walk('data'))\n", {"data/deep/new.txt": "x"}),
    "glob_gone": Case("a deleted file that a glob matched", "assert glob.glob('data/*.txt')\n", {"data/b.txt": None}),
    "deleted": Case("a deleted file whose existence it asked for", "assert os.path.exists('data/b.txt')\n",
                    {"data/b.txt": None}),
    "created": Case("a file that was not there when it asked", "assert not os.path.exists('later.txt')\n",
                    {"later.txt": ""}, others=False),
    "opened_absent": Case("a file that was not there when it opened it",
                          "try:\n    open('later.txt')\nexcept FileNotFoundError:\n    pass\n", {"later.txt": ""}, others=False),
    "link": Case("the file behind a symbolic link", "open('link.txt').read()\n", {"data/a.txt": "2"}),
    "git_setting": Case("a git setting", SAY.format("['git', 'config', 'demo.planted']"), do=setting("2"),
                        undo=setting("1")),
    "git_home": Case("a git setting of the user", SAY.format("['git', 'config', 'demo.user']"), do=personal("2"),
                     undo=personal("1")),
    "git_home_env": Case("a git setting of the user, with the environment given to git",
                         SAY.format("['git', 'config', 'demo.user'], env=dict(os.environ)"), do=personal("2"),
                         undo=personal("1")),
    "git_alias": Case("a file read by a program that a git setting starts",
                      SAY.format("['git', '-c', 'alias.peek=!cat data/a.txt', 'peek']"), {"data/a.txt": "2"}, blind=True),
    "git_env": Case("a file read by a program that a variable makes git start",
                    SAY.format("['git', '-c', 'diff.autoRefreshIndex=false', 'diff', '--ext-diff', 'HEAD~1'], env={**os.environ, 'GIT_EXTERNAL_DIFF': './peek.sh'}"),
                    {"data/a.txt": "2"}, blind=True),
    "git_tag": Case("a git tag", SAY.format("['git', 'tag', '--list']"), do=lambda lab: git(lab.repo, "tag", "t1") and None,
                    undo=lambda lab: git(lab.repo, "tag", "-d", "t1") and None),
    "git_merge": Case("a merge under way", "assert not os.path.exists('.git/MERGE_HEAD')\n", do=in_git("MERGE_HEAD", "0" * 40)),
    "git_fetch": Case("what git fetched last", "assert not glob.glob('.git/FETCH_*')\n", do=in_git("FETCH_HEAD", "x")),
    "git_rebase": Case("a rebase under way", "assert 'REBASE_HEAD' not in os.listdir('.git')\n", do=in_git("REBASE_HEAD", "x")),
    "git_hook": Case("a hook", "assert not os.path.isfile('.git/hooks/pre-push')\n", do=in_git("hooks/pre-push", "x")),
    "git_index": Case("the index as a file", "open('.git/index', 'rb').read()\n",
                      do=lambda lab: git(lab.repo, "update-index", "--assume-unchanged", "other.txt") and None,
                      undo=lambda lab: git(lab.repo, "update-index", "--no-assume-unchanged", "other.txt") and None),
    "git_flag": Case("a mark in the index", SAY.format("['git', 'ls-files', '-v']"),
                     do=lambda lab: git(lab.repo, "update-index", "--assume-unchanged", "other.txt") and None,
                     undo=lambda lab: git(lab.repo, "update-index", "--no-assume-unchanged", "other.txt") and None),
    "environment": Case("an environment variable", "assert os.environ['NONSLOPLAB_PLANTED']\n", do=variable("2"),
                        undo=variable("1"), others=False),
    "environment_new": Case("a variable that was not set", "assert 'NONSLOPLAB_LATER' not in os.environ\n",
                            do=lambda _: os.environ.update(NONSLOPLAB_LATER="1"),
                            undo=lambda _: os.environ.pop("NONSLOPLAB_LATER") and None, others=False),
    "outside": Case("a file outside the repository", "open(os.path.expanduser('~/.toolrc')).read()\n", do=outside("2"),
                    undo=outside("1")),
    "program": Case("a script it starts", SAY.format("['./tool.sh']"), {"tool.sh": "#!/bin/sh\nexit 0\n"}, blind=True),
    "mode": Case("whether a file can be executed", "assert os.access('tool.sh', os.X_OK)\n", do=executable(0o644),
                 undo=executable(0o755)),
}
PORT, SOCKET, PID, MEMORY = (f"os.environ['NONSLOPLAB_{name}']" for name in ("PORT", "SOCKET", "PID", "MEMORY"))
UDP = "one = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
UNIX = "one = socket.socket(socket.AF_UNIX)\n"
# What no record can answer for: something outside that can change with nothing here changing
ALWAYS = {
    "tcp": ("connects to a server", f"socket.create_connection(('127.0.0.1', int({PORT}))).close()\n"),
    "udp_sendto": ("sends without connecting", UDP + f"one.sendto(b'x', ('127.0.0.1', int({PORT})))\n"),
    "udp_sendmsg": ("sends a message without connecting", UDP + f"one.sendmsg([b'x'], [], 0, ('127.0.0.1', int({PORT})))\n"),
    "udp_connect": ("connects a datagram socket", UDP + f"one.connect(('127.0.0.1', int({PORT})))\n"),
    "udp_child": ("sends from a Python process it starts",
                  ("subprocess.run([sys.executable, '-c', \"import os, socket; "
                  f"socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b'x', ('127.0.0.1', int({PORT})))\"], check=True)\n")),
    "unix": ("connects to a program over a socket file", UNIX + f"one.connect({SOCKET})\n"),
    "unix_absent": ("looks for a program at an abstract address",
                    UNIX + "try:\n    one.connect('\\0nonsloplab-nobody')\nexcept OSError:\n    pass\n"),
    "signal": ("asks whether another process lives", f"os.kill(int({PID}), 0)\n"),
    "memory": ("reads memory that another program shares",
               f"import _posixshmem\n_posixshmem.shm_open('/' + {MEMORY}, os.O_RDWR, mode=0o600)\n"),
    "proc_net": ("reads the machine's connections", "open('/proc/net/tcp').read()\n"),
    "uptime": ("reads how long the machine is up", "open('/proc/uptime').read()\n"),
    "load": ("asks how busy the machine is", "os.getloadavg()\n"),
    "another": ("reads about another process", f"open('/proc/' + {PID} + '/cmdline').read()\n"),
}
# What stays inside the test, so it is no reason to run it again. The value: whether the Python hooks can follow it.
INSIDE = {
    "own_tcp": ("a server of its own", True, ("server = socket.create_server(('127.0.0.1', 0))\n"
                "one = socket.create_connection(server.getsockname())\nserver.accept()[0].close()\n")),
    "own_udp": ("a datagram to itself", True, "server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
                "server.bind(('127.0.0.1', 0))\n" + UDP + "one.sendto(b'x', server.getsockname())\nserver.recv(1)\n"),
    "own_unix": ("a socket file of its own", True, "path = os.environ['TMPDIR'] + '/s'\nserver = socket.socket(socket.AF_UNIX)\n"
                 "server.bind(path)\nserver.listen()\n" + UNIX + "one.connect(path)\n"),
    "own_pair": ("a pair of sockets", True, "a, b = socket.socketpair()\na.sendall(b'x')\nb.recv(1)\n"),
    "own_child": ("a signal to its own child", True,
                  ("child = subprocess.Popen([sys.executable, '-c', 'import time; print(1, flush=True); "
                  "time.sleep(60)'], stdout=subprocess.PIPE)\nchild.stdout.readline()\n"
                  "os.kill(child.pid, 15)\nchild.wait()\n")),
    "own_memory": ("shared memory of its own", False, ("from multiprocessing import shared_memory\n"
                   "one = shared_memory.SharedMemory(create=True, size=8)\none.close()\none.unlink()\n")),
    "host": ("the name of this machine", True, "socket.gethostname()\n"),
}
FILES = {"peek.sh": "#!/bin/sh\ncat data/a.txt\n", "data/a.txt": "1", "data/b.txt": "1", "data/deep/c.txt": "1",
         "helper.py": "X = 1\n", "tool.sh": "#!/bin/sh\ntrue\n", "other.txt": "1", "t/test_control.py": GO + "open('other.txt').read()\n",
         **{f"t/test_{name}.py": GO + body for name, (_, body) in ALWAYS.items()},
         **{f"t/test_{name}.py": GO + body for name, (*_, body) in INSIDE.items()},
         **{f"t/test_{name}.py": GO + case.body for name, case in CASES.items()}}


def apply(lab: Lab, case: Case) -> None:
    if case.do:
        case.do(lab)
    for name, text in case.change.items():
        if text is None:
            (lab.repo / name).unlink()
        else:
            write(lab.repo, {name: text})


def restore(lab: Lab, case: Case) -> None:
    if case.undo:
        case.undo(lab)
    while lab.made:
        lab.made.pop().unlink()
    for name in case.change:
        if name in FILES:
            write(lab.repo, {name: FILES[name]})
        else:
            (lab.repo / name).unlink()


def planted(lab: Lab, kind: str, folder: Path) -> None:
    os.environ["NONSLOP_WATCH_BACKEND"] = kind
    os.environ[KEY_NAME] = KEY
    store, why = passes.open_store(folder)
    assert not why, why
    settings = testpick.Settings(tests=["t/test_*.py"], run=f"{sys.executable} {{test}}", select="only", reuse=True, jobs=2)

    def runner() -> testpick.Runner:
        return testpick.Runner(lab.repo, settings, store, ".claude/tmp")

    def plan() -> dict[str, testpick.Result]:
        return {one.unit[7:-3]: one for one, _ in runner().plan(False)[0]}

    first = runner().run()
    check(f"{kind}: every planted test passes", first.ok and not first.unrecorded, (first.unrecorded, [
        (one.unit, one.log) for one in first.results if one.result == "fail"]))
    before = plan()
    known = {name for name, case in CASES.items() if not (case.blind and kind == "python")}
    check(f"{kind}: with nothing changed the watched tests are left out", all(before[name].predicted for name in known),
          [(name, before[name].why) for name in known if not before[name].predicted])
    for name, (what, _) in ALWAYS.items():
        check(f"{kind}: a test that {what} always runs ({before[name].why})", not before[name].predicted, before[name])
    for name, (what, followed, _) in INSIDE.items():
        if followed or kind == "strace":
            check(f"{kind}: {what} is no reason to run it", before[name].predicted, before[name])
    for name, case in CASES.items():
        apply(lab, case)
        now = plan()
        restore(lab, case)
        check(f"{kind}: {case.what}: the test runs ({now[name].why})", not now[name].predicted, now[name])
        if case.others:
            check(f"{kind}: {case.what}: a test that does not use it is left out", now["control"].predicted, now["control"])
    after = plan()
    check(f"{kind}: with everything back as it was they are left out again", all(after[name].predicted for name in known),
          [(name, after[name].why) for name in known if not after[name].predicted])


def body(work: Path) -> None:
    repo = make_repo(work / "repo", FILES)
    for script in ("tool.sh", "peek.sh"):
        (repo / script).chmod(0o755)
    (repo / "link.txt").symlink_to("data/a.txt")
    git(repo, "update-index", "--chmod=+x", "tool.sh", "peek.sh")
    git(repo, "add", "link.txt")
    git(repo, "commit", "-q", "-m", "modes")
    home = work / "home"
    write(home, {".toolrc": "1"})
    lab = Lab(repo, home)
    setting("1")(lab)
    personal("1")(lab)
    # Undoing these leaves an empty `packed-refs` and another index behind: that has to be so from the start.
    for name in ("git_tag", "git_flag"):
        CASES[name].do(lab)
        CASES[name].undo(lab)
    # A git setting of this machine that starts programs would make every test that calls git run.
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        del os.environ[name]
    os.environ.update(HOME=str(home), NONSLOPLAB_PLANTED="1", GIT_CONFIG_NOSYSTEM="1")
    address = tempfile.mkdtemp(prefix="nonsloplab-", dir="/tmp") + "/s"  # a socket's path has to be short
    memory = shared_memory.SharedMemory(create=True, size=8)
    other = subprocess.Popen(["sleep", "600"])
    try:
        with socket.create_server(("127.0.0.1", 0)) as server, socket.create_server(address, family=socket.AF_UNIX):
            os.environ.update(NONSLOPLAB_PORT=str(server.getsockname()[1]), NONSLOPLAB_SOCKET=address,
                              NONSLOPLAB_MEMORY=memory.name, NONSLOPLAB_PID=str(other.pid))
            threading.Thread(target=accept, args=(server,), daemon=True).start()
            planted(lab, "python", work / "python")
            if shutil.which("strace") and backend_works():
                planted(lab, "strace", work / "strace")
            else:
                print("note: strace does not work here, so only the Python hooks were tested")
    finally:
        other.kill()
        other.wait()
        memory.close()
        memory.unlink()
        shutil.rmtree(os.path.dirname(address))


def backend_works() -> bool:
    os.environ.pop("NONSLOP_WATCH_BACKEND", None)
    return depwatch.backend() == "strace"


def accept(server: socket.socket) -> None:
    while True:
        try:
            server.accept()[0].close()
        except OSError:
            return


if __name__ == "__main__":
    sys.exit(run("queue-deps-", body, totals))
