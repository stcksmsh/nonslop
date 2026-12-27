"""Test choice must never leave out a test that could have failed. Each case plants one dependency, changes it, and
checks that its test would run, while a test that uses none of it stays left out.
Run: python3 tests/test_queue_deps.py
"""
import os
import shutil
import socket
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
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
    port: int = 0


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
                    SAY.format("['git', 'diff', '--ext-diff', 'HEAD~1'], env={**os.environ, 'GIT_EXTERNAL_DIFF': './peek.sh'}"),
                    {"data/a.txt": "2"}, blind=True),
    "git_tag": Case("a git tag", SAY.format("['git', 'tag', '--list']"), do=lambda lab: git(lab.repo, "tag", "t1") and None,
                    undo=lambda lab: git(lab.repo, "tag", "-d", "t1") and None),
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
FILES = {"peek.sh": "#!/bin/sh\ncat data/a.txt\n", "data/a.txt": "1", "data/b.txt": "1", "data/deep/c.txt": "1",
         "helper.py": "X = 1\n", "tool.sh": "#!/bin/sh\ntrue\n", "other.txt": "1", "t/test_control.py": GO + "open('other.txt').read()\n",
         "t/test_network.py": GO + "socket.create_connection(('127.0.0.1', int(os.environ['NONSLOPLAB_PORT']))).close()\n",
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
    check(f"{kind}: a test that uses the network always runs", not before["network"].predicted
          and "connected to" in before["network"].why, before["network"])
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
    # A git setting of this machine that starts programs would make every test that calls git run.
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        del os.environ[name]
    os.environ.update(HOME=str(home), NONSLOPLAB_PLANTED="1", GIT_CONFIG_NOSYSTEM="1")
    with socket.create_server(("127.0.0.1", 0)) as server:
        os.environ["NONSLOPLAB_PORT"] = str(server.getsockname()[1])
        threading.Thread(target=accept, args=(server,), daemon=True).start()
        planted(lab, "python", work / "python")
        if shutil.which("strace") and backend_works():
            planted(lab, "strace", work / "strace")
        else:
            print("note: strace does not work here, so only the Python hooks were tested")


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
