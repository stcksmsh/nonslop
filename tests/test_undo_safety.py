"""`nonslop undo` and what is not the agent's: a person's work stays or is saved in a copy that the message names.
Run: python3 tests/test_undo_safety.py [TEST ...]"""
import json
import os
import signal
import sys
import tempfile
from pathlib import Path

from harness import run
from undo_lab import Project, stay_home
import undo_client

passed = failed = 0


def check(name: str, condition: object, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{detail}")


# where a project ends

def test_never_above(_: Path) -> None:
    """The folder with .nonslop.toml is the project, also inside somebody else's repository."""
    with tempfile.TemporaryDirectory(prefix="undo-above-") as folder:
        top = Path(folder).resolve()
        parent, sub = top / "parent", top / "parent" / "sub"
        with Project(top, "parent") as around:
            around.write("theirs.txt", "theirs\n")
            around.sh("git add . && git commit -qm first")
            around.write("sub/.nonslop.toml", "")
            around.write("sub/src/a.txt", "one\n")
            check("a folder with its own .nonslop.toml", undo_client.find_root(str(sub / "src")) == str(sub),
                  undo_client.find_root(str(sub / "src")))
            around.step("true")     # now the repository around it has a store
            found = around.cli("list", cwd=sub / "src")
            check("the same for a person's shell",
                  found.returncode == 1 and f"recorded for {sub} yet" in found.stderr, found.stderr)
            check("and the command names the other one", f"steps of {parent}," in found.stderr, found.stderr)
        around.sh(f"git init -q --separate-git-dir {top}/apart.git {top}/apart")
        check("a checkout whose git folder is elsewhere", undo_client.find_root(str(top / "apart")) == f"{top}/apart")
        around.sh(f"git init -q --separate-git-dir {top}/inside.git {parent}/inside")
        check("the same inside another repository",
              undo_client.find_root(str(parent / "inside")) == f"{parent}/inside",
              undo_client.find_root(str(parent / "inside")))
        around.sh(f"git clone -q --bare {parent} {top}/bare.git && git -C {top}/bare.git worktree add -q {top}/tree")
        check("a worktree of a bare repository", undo_client.find_root(str(top / "tree")) == f"{top}/tree",
              undo_client.find_root(str(top / "tree")))
        os.environ["CLAUDE_PROJECT_DIR"] = str(sub)
        try:
            check("a command that went to the folder above", undo_client.find_root(str(parent)) == str(sub),
                  undo_client.find_root(str(parent)))
        finally:
            del os.environ["CLAUDE_PROJECT_DIR"]


def test_stay_home(_: Path) -> None:
    """These tests refuse to work in a checkout of this repository that is not their own."""
    with tempfile.TemporaryDirectory(prefix="undo-other-") as folder:
        other = Path(folder) / "other"
        (other / "plugin" / ".claude-plugin").mkdir(parents=True)
        (other / ".git").mkdir()
        refused = ""
        try:
            stay_home(other / "plugin")
        except SystemExit as stop:
            refused = str(stop)
        check("the tests refuse another checkout", "another checkout" in refused, refused)


def test_too_broad(work: Path) -> None:
    """A repository that is a whole home folder is not recorded, and the person hears it."""
    with Project(work, "homely") as p:
        p.env["HOME"] = str(p.root)
        answers = [p.before("true")["answer"], p.before("true")["answer"]]
        check("nothing is recorded for a home folder, said once",
              ["whole home" in json.dumps(answer) for answer in answers] == [True, False], answers)
        found = p.cli("list")
        check("the command says it too", found.returncode == 1 and "whole home" in found.stderr, found.stderr)
        p.write("work/.nonslop.toml", "")
        inner = p.root / "work"
        p.before("true", cwd=str(inner))
        found = p.cli("status", "--json", cwd=inner)
        check("a project inside it is recorded", found.returncode == 0, found.stderr)
        pid = int(json.loads(found.stdout)["pid"])
        os.kill(pid, signal.SIGTERM)
        p.wait_gone(pid)


def body(work: Path) -> None:
    chosen = sys.argv[1:]
    for name, test in list(globals().items()):
        if name.startswith("test_") and (not chosen or name in chosen):
            try:
                test(work)
            except (RuntimeError, OSError, LookupError, ValueError, TypeError) as error:
                check(name, False, f"{type(error).__name__}: {error}")


if __name__ == "__main__":
    sys.exit(run("test-undo-safety-", body, lambda: (passed, failed)))
