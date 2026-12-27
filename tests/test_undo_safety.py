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


# whose change it is

def everywhere(p: Project, done: dict) -> str:
    """The text of the project and of every copy the answer names."""
    folders = [Path(done["replaced"]["folder"])] if done.get("replaced") else []
    named = [Path(saved["copy"]) for saved in done.get("saved", ())]
    files = [path for folder in (p.root, *folders) for path in folder.rglob("*") if ".git" not in path.parts]
    return "\n".join(path.read_text(errors="replace") for path in (*files, *named) if path.is_file())


def test_no_end(work: Path) -> None:
    """A call that was denied or interrupted has no hook after it. What a person does then is not its work."""
    with Project(work, "no-end") as p:
        p.write("mine.txt", "one\n")
        first = p.step("echo a > agent.txt")
        p.before("rm -rf everything")   # denied: nothing ran, and nothing says so
        p.write("mine.txt", "one\nwritten by hand\n")
        p.write("new.txt", "new by hand\n")
        p.step("echo b > later.txt")
        done = p.undo(first)
        check("a call without an end does not take a person's edit", p.read("mine.txt") == "one\nwritten by hand\n",
              p.read("mine.txt"))
        check("nor a person's new file", p.read("new.txt") == "new by hand\n")
        check("what calls with an end did is gone", (p.read("agent.txt"), p.read("later.txt")) == (None, None))
        why = dict(done["kept"]).get(str(p.root / "mine.txt"), "")
        check("the answer says why they stay", "never reported" in why and "--everything" in why, done["kept"])
        done = p.undo(first, everything=True)
        check("--everything takes them back, with copies", p.read("mine.txt") == "one\n" and p.read("new.txt") is None
              and "written by hand" in everywhere(p, done) and "new by hand" in everywhere(p, done), done)


def test_no_end_last(work: Path) -> None:
    """`undo last` on such a step does nothing by itself, and says what would."""
    with Project(work, "no-end-last") as p:
        p.write("a.txt", "one\n")
        p.step("true")
        p.before("sleep 100")
        p.write("a.txt", "two\n")
        p.hook("stop", {"hook_event_name": "Stop"})
        found = p.cli("last", "-y")
        check("an unfinished step alone: nothing changes, and the way to do it is named",
              p.read("a.txt") == "two\n" and "--everything" in found.stdout, found.stdout + found.stderr)


def test_keeper_gone_in_a_call(work: Path) -> None:
    """The undo process dies while a command runs: the hook after it starts a new one."""
    with Project(work, "gone-in-call") as p:
        p.write("mine.txt", "one\n")
        first = p.step("true")
        call = p.before("echo a > agent.txt")
        p.kill()
        p.sh("echo a > agent.txt")
        p.after(call)
        steps = p.ask("list", all=True)["steps"]
        check("the call is closed all the same", steps[-1]["state"] == "done" and steps[-1]["changed"], steps[-1])
        p.write("mine.txt", "one\nby hand\n")
        p.step("echo b > b.txt", session="s2")
        p.undo(first, sessions="all")
        check("and a later edit is the person's", (p.read("mine.txt"), p.read("agent.txt")) == ("one\nby hand\n", None))


def test_no_beginning(work: Path) -> None:
    """The hook before a call never got through: its end is the first that is heard of it."""
    with Project(work, "no-beginning") as p:
        p.write("a.txt", "one\n")
        p.step("true")
        p.write("a.txt", "changed\n")
        p.hook("post", {"tool_name": "Bash", "tool_input": {"command": "sed -i s/one/changed/ a.txt"},
                        "tool_use_id": "unseen"})
        step = p.ask("list", all=True)["steps"][-1]
        check("the call is in the list, and says that it has no sure beginning",
              "sed" in step["summary"] and "no checkpoint" in step["note"], step)
        p.undo("last")
        check("what changed counts as the person's", p.read("a.txt") == "changed\n")


def test_late(work: Path) -> None:
    """The undo process hangs, the hook gives up, the command runs: the checkpoint comes too late to be sure."""
    with Project(work, "late") as p:
        p.write("a.txt", "one\n")
        p.step("true")
        pid = p.pid()
        os.kill(pid, signal.SIGSTOP)
        p.store.joinpath("tired").touch()       # so that the hook gives up after half a second
        call = p.before("echo two > a.txt")
        check("the hook says that there is no checkpoint", "no checkpoint" in json.dumps(call["answer"]), call["answer"])
        p.sh("echo two > a.txt")
        os.kill(pid, signal.SIGCONT)
        p.after(call)
        step = p.ask("list", all=True)["steps"][-1]
        check("the step does not claim that it changed nothing", "before its checkpoint" in step["note"], step)
        shown = p.cli("list").stdout
        check("the list shows such a step", "before its checkpoint" in shown, shown)
        shown = p.cli("show", str(step["id"])).stdout
        check("so does show", "before its checkpoint" in shown, shown)
        done = p.cli("last", "-y")
        check("and the undo", "before its checkpoint" in done.stdout + done.stderr, done.stdout + done.stderr)


def test_said_each_time(work: Path) -> None:
    """Every call without a checkpoint says so, not only the first one of a session."""
    with Project(work, "each-time") as p:
        p.step("true")
        pid = p.pid()
        os.kill(pid, signal.SIGSTOP)
        p.store.joinpath("tired").touch()
        answers = [json.dumps(p.before("true")["answer"]) for _ in range(2)]
        os.kill(pid, signal.SIGCONT)
        check("no checkpoint is said each time", all("no checkpoint" in answer for answer in answers), answers)


def test_two_sessions(work: Path) -> None:
    """While a long call of one session runs, another session works. --only-session leaves the other one's work."""
    with Project(work, "two") as p:
        p.write("a.txt", "one\n")
        p.write("b.txt", "one\n")
        p.step("true")
        long = p.before("sleep 1; echo two > a.txt", "A")
        p.step("echo two > b.txt; echo new > bnew.txt", "B")
        p.write("a.txt", "two\n")
        p.after(long)
        step = next(each["id"] for each in p.ask("list", all=True)["steps"] if each["session"] == "A")
        done = p.undo(step, sessions="one")
        check("the other session's files stay", (p.read("b.txt"), p.read("bnew.txt")) == ("two\n", "new\n"), done["kept"])
        check("its own are taken back", p.read("a.txt") == "one\n")
        why = dict(done["kept"]).get(str(p.root / "b.txt"), "")
        check("the answer names the other session's step", "step 3" in why, done["kept"])


# nothing goes that is not saved

def test_too_big(work: Path) -> None:
    """A file over max_file_mb has no saved copy, so an undo leaves it."""
    with Project(work, "big", "[undo]\nmax_file_mb = 1\n") as p:
        p.write("old.bin", b"o" * 3_000_000)
        p.step("true")
        p.step("head -c 3000000 /dev/zero > new.bin; echo x > small.txt; echo x >> old.bin")
        done = p.undo("last", force=True)
        check("a new file without a saved copy stays", (p.root / "new.bin").exists(), done)
        check("the rest is undone", p.read("small.txt") is None)
        check("the answer says why", "cannot be saved" in dict(done["kept"]).get(str(p.root / "new.bin"), ""), done["kept"])
        p.undo("redo")
        check("a redo works after it", p.read("small.txt") == "x\n" and (p.root / "new.bin").exists())


def test_too_many(work: Path) -> None:
    """A folder left out because of max_files is not covered: an undo names it instead of `nothing to undo`."""
    with Project(work, "many", "[undo]\nmax_files = 2\n", git=False) as p:
        for number in range(9):
            p.write(f"node_modules/{number}.js", "one\n")
        p.write("a.txt", "one\n")
        p.step("true")
        p.step("echo two > node_modules/3.js; echo two > a.txt")
        shown = p.cli("last", "--dry-run").stdout
        check("the preview names the folder that is not covered", "node_modules" in shown, shown)
        shown = p.cli("last", "-y").stdout
        check("so does the undo", "node_modules" in shown, shown)
        shown = p.cli("to", "1", "-y").stdout
        check("and when there is nothing to do", "node_modules" in shown, shown)
        p.step("rm -r node_modules")
        done = p.cli("last", "-y")
        check("a deleted folder whose files were not recorded is not said to be back",
              done.returncode == 1 and "not all it holds was recorded" in done.stdout, done.stdout + done.stderr)


def test_comes_into_view(work: Path) -> None:
    """Files of a folder that is recorded only later were not made then: an undo must not delete them."""
    with Project(work, "view", "[undo]\nmax_files = 12\n", git=False) as p:
        for number in range(9):
            p.write(f"node_modules/{number}.js", "one\n")
            p.write(f"src/{number}.txt", "one\n")
        p.step("true")
        p.step("rm src/1.txt src/2.txt src/3.txt src/4.txt src/5.txt src/6.txt src/7.txt src/8.txt")
        p.cli("list")
        p.step("echo more > src/0.txt")
        p.undo("1")
        there = sorted(path.name for path in (p.root / "node_modules").iterdir())
        check("files that came into view are not deleted", len(there) == 9, there)
        check("and the deleted ones are back", all(p.read(f"src/{n}.txt") == "one\n" for n in range(9)), p.picture())


def test_shell_window(work: Path) -> None:
    """A person saves a file while a command runs. Nothing can tell whose it is: it goes back, and a copy is named."""
    with Project(work, "window") as p:
        p.write("mine.txt", "one\n")
        p.step("true")
        call = p.before("sleep 5; echo x > agent.txt")
        p.write("mine.txt", "saved while it ran\n")
        p.write("note.txt", "a new note\n")
        p.write("agent.txt", "x\n")
        p.after(call)
        done = p.undo("last")
        found = everywhere(p, done)
        check("the versions an undo replaces are in the folder it names",
              "saved while it ran" in found and "a new note" in found, done)
        shown = p.cli("redo", "-y").stdout
        check("a redo brings them back", p.read("note.txt") == "a new note\n", shown)
        shown = p.cli("last", "-y").stdout
        check("the command names the folder", str(p.store / "saved") in shown, shown)


def test_write_races(work: Path) -> None:
    """A person edits the file while the permission question for an edit of it is open."""
    with Project(work, "race") as p:
        p.write("a.txt", "one\n")
        p.step("true")
        call = {"tool_name": "Edit", "tool_use_id": "e1",
                "tool_input": {"file_path": str(p.root / "a.txt"), "old_string": "one", "new_string": "two"}}
        p.hook("pre", call)
        p.write("a.txt", "by hand\none\n")
        p.write("a.txt", "by hand\ntwo\n")
        p.hook("post", call)
        done = p.undo("last")
        check("what the edit alone does not explain is saved", "by hand" in everywhere(p, done), done)


# git

def test_pushed(work: Path) -> None:
    """A push cannot be undone here. The remote's branch as this repository knows it stays true."""
    with Project(work, "pushed") as p:
        p.sh("git add . && git commit -qm first && git init -q --bare ../pushed.git && git remote add origin ../pushed.git"
             " && git push -q origin main && git fetch -q")
        p.step("true")
        old = p.sh("git rev-parse main")
        p.step("echo x > x.txt; git add x.txt; git commit -qm second; git push -q origin main")
        new = p.sh("git rev-parse main")
        shown = p.cli("last", "--dry-run").stdout
        check("the preview says that the push stays", "push" in shown and "origin/main" in shown, shown)
        done = p.cli("last", "-y")
        check("the commit is taken back", p.sh("git rev-parse main") == old, done.stdout + done.stderr)
        check("the remote's branch stays where the remote is", p.sh("git rev-parse origin/main") == new)
        check("the result says that the push stays", "push" in done.stdout and "origin/main" in done.stdout, done.stdout)
        p.sh("git pack-refs --all && git commit -q --allow-empty -m by-hand && git push -q -f origin main")
        p.step("git fetch -q; git commit -q --allow-empty -m third; git push -q origin main; git pack-refs --all")
        new = p.sh("git rev-parse main")
        p.undo("last")
        check("also when the branches are packed", p.sh("git rev-parse origin/main") == new
              and p.sh("git rev-parse main") != new, p.sh("git log --oneline --all"))


def test_git_elsewhere(work: Path) -> None:
    """A project inside a larger repository has no history of its own: an undo says that git is not covered."""
    with Project(work, "larger") as p:
        p.write("part/.nonslop.toml", "")
        p.write("part/a.txt", "one\n")
        part = p.root / "part"
        for command in ("true", "echo two > a.txt"):
            call = p.before(command, cwd=str(part))
            p.sh(command, part)
            p.after(call)
        shown = p.cli("last", "-y", cwd=part).stdout
        check("it says that git history is not covered", "git" in shown and str(p.root) in shown, shown)
        check("and undoes the file", p.read("part/a.txt") == "one\n")
        os.kill(int(json.loads(p.cli("status", "--json", cwd=part).stdout)["pid"]), signal.SIGTERM)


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
