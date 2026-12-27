"""`nonslop undo` on files and git: every step can be taken back and brought back, and a person's edits stay.
Run: python3 tests/test_undo.py"""
import json
import os
import socket
import stat
import sys
import tempfile
import time
from pathlib import Path

from harness import run
from undo_lab import Project, differences

passed = failed = 0


def check(name: str, condition: object, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{detail}")


def there_and_back(p: Project, name: str, command: str) -> None:
    """The command, its undo and the redo of that undo: each lands exactly on the state it promises."""
    old = p.picture()
    step = p.step(command)
    new = p.picture()
    check(f"{name}: the command did something", old != new)
    p.undo(step)
    now = p.picture()
    check(f"{name}: undone", now == old, differences(old, now))
    p.undo("redo")
    now = p.picture()
    check(f"{name}: redone", now == new, differences(new, now))


def filled(work: Path, name: str, config: str = "") -> Project:
    p = Project(work, name, config)
    p.write(".gitignore", "*.log\nbuild/\n")
    p.write("a.txt", "one\ntwo\nthree\nfour\nfive\nsix\nseven\n")
    p.write("src/b.py", "x = 1\n")
    p.write("src/deep/c.bin", bytes(range(256)) * 300)
    p.write("tool.sh", "#!/bin/sh\n", 0o755)
    p.sh("git add a.txt src tool.sh .gitignore .nonslop.toml && git commit -qm first")
    p.write("notes.md", "untracked\n")
    p.write("build/out.log", "ignored\n")
    return p


def test_kinds(work: Path) -> None:
    with filled(work, "kinds") as p:
        there_and_back(p, "content", "echo more >> a.txt")
        there_and_back(p, "same size, same second", "sed -i s/one/ONE/ a.txt")
        there_and_back(p, "deleted untracked and ignored files", "rm notes.md build/out.log")
        there_and_back(p, "whole folder", "rm -r src")
        there_and_back(p, "file becomes folder", "rm tool.sh; mkdir tool.sh; echo x > tool.sh/inside")
        there_and_back(p, "folder becomes file", "rm -r tool.sh; echo x > tool.sh")
        there_and_back(p, "links", "ln -s a.txt link; ln -s nowhere dangling; ln -s src folderlink")
        there_and_back(p, "link becomes file", "rm link; echo real > link; ln -sfn /etc dangling")
        there_and_back(p, "modes", "chmod 600 a.txt; chmod 755 link; mkdir -m 700 private")
        there_and_back(p, "only the case of a name", "mv a.txt A.txt")
        there_and_back(p, "odd names", "touch $'new\\nline' 'sp ace' $'\\xff\\xfe' -- -dash 'ü'")
        there_and_back(p, "empty folders", "mkdir -p e/f/g; rmdir private")
        there_and_back(p, "read-only folder", "mkdir ro; echo x > ro/f; chmod 555 ro")
        there_and_back(p, "change in a read-only folder", "chmod 755 ro; echo y > ro/f; chmod 555 ro")
        there_and_back(p, "sparse and big", "truncate -s 40M big; printf end >> big")
        there_and_back(p, "big file, one byte", "printf X | dd of=big bs=1 seek=20000000 conv=notrunc status=none")
        p.sh("chmod 755 ro")


def test_hard_links(work: Path) -> None:
    with filled(work, "hard") as p:
        p.step("ln a.txt twin; echo v1 > one; ln one two")
        there_and_back(p, "hard links", "rm twin two; echo v2 > one")
        p.undo("last")
        same = os.stat(p.root / "one").st_ino == os.stat(p.root / "two").st_ino
        check("hard links are one file again", same and p.read("two") == "v1\n")


def test_git(work: Path) -> None:
    with filled(work, "git") as p:
        p.sh("git branch keep")
        there_and_back(p, "commit", "echo x >> a.txt; git commit -qam second")
        there_and_back(p, "staged only", "echo y >> a.txt; git add a.txt; echo z >> a.txt")
        there_and_back(p, "stash", "git stash -q")
        there_and_back(p, "stash dropped", "git stash drop -q")
        there_and_back(p, "branch deleted", "git branch -d keep")
        there_and_back(p, "packed refs and gc", "git tag t1; git pack-refs --all; git tag -d t1")
        there_and_back(p, "merge conflict", "git checkout -q -b side HEAD~1; echo side > a.txt; git commit -qam s;"
                                            " git merge main")
        p.sh("git merge --abort", ok=False)
        check("git finds nothing wrong", p.sh("git fsck --connectivity-only 2>&1 | grep -v dangling", ok=False) == "",
              p.sh("git fsck 2>&1", ok=False))
        old = p.picture()
        step = p.step("git worktree add -q ../git-wt -b wt; cd ../git-wt; echo w > w.txt")
        p.undo(step)
        check("worktree added and undone", not (work / "git-wt" / "w.txt").exists()
              and "git-wt" not in p.sh("git worktree list"), differences(old, p.picture()))


def test_lost_objects(work: Path) -> None:
    """History thrown away for good, objects included, comes back."""
    with filled(work, "objects") as p:
        p.sh("echo x >> a.txt; git commit -qam second")
        head = p.sh("git rev-parse HEAD")
        step = p.step("git update-ref refs/heads/main HEAD~1; git reflog expire --expire=now --all;"
                      " git gc -q --prune=now")
        check("the commit is really gone", "bad" in p.sh(f"git cat-file -t {head} 2>&1 || echo bad", ok=False)
              or not p.sh(f"git cat-file -t {head}", ok=False))
        p.undo(step)
        check("the commit is back", p.sh("git log --format=%s") == "second\nfirst", p.sh("git log 2>&1", ok=False))
        check("the repository is whole", p.sh("git fsck 2>&1 | grep -iE 'missing|broken|error'", ok=False) == "")


def test_packed(work: Path) -> None:
    """Git packs its objects by itself now and then. Their files are gone then, and nothing is lost."""
    with filled(work, "packed") as p:
        p.sh("for i in $(seq 40); do echo $i > n$i; done; git add n*; git commit -qm many; git gc -q")
        p.sh("for i in $(seq 40); do echo $i$i > n$i; done; git commit -qam more")
        step = p.step("echo x >> a.txt; git commit -qam third; git gc -q")
        plan = p.ask("preview", to=str(step))
        check("objects that git still has are left alone",
              not [item for item in plan["actions"] if "/objects/" in item["path"]], plan["actions"])
        p.undo(step)
        check("history is back", p.sh("git log --format=%s") == "more\nmany\nfirst")
        check("nothing is missing", p.sh("git fsck 2>&1 | grep -iE 'missing|broken|error'", ok=False) == "")
        check("files that git has not finished are not copied",
              p.ask("show", step=p.step("echo x > .git/objects/pack/tmp_pack_x"))["git_objects"] == 0)
        lost = p.step("rm -r .git/objects/pack")
        p.undo(lost)
        check("a lost pack comes back", p.sh("git fsck 2>&1 | grep -iE 'missing|broken|error'", ok=False) == ""
              and p.sh("git show HEAD:n7") == "77")


def test_worktree(work: Path) -> None:
    with filled(work, "main") as p:
        tree = work / "side-tree"
        p.sh(f"git worktree add -q {tree} -b side")
        (tree / "draft.txt").write_text("never committed\n")
        step = p.step("true", cwd=tree)
        step = p.step(f"git worktree remove --force {tree}")
        check("the worktree is gone", not tree.exists())
        p.undo(step)
        check("removed worktree is back with its uncommitted file", (tree / "draft.txt").exists()
              and "draft.txt" in p.sh("git status --short", cwd=tree))
        step = p.step("echo changed > a.txt; git commit -qam wt", cwd=tree)
        found = p.cli("to", str(step), "-y", cwd=tree)
        check("a step inside a worktree, undone from there", found.returncode == 0
              and p.sh("git log --format=%s", cwd=tree) == "first", found.stdout + found.stderr)


def test_submodule(work: Path) -> None:
    with filled(work, "library") as library, filled(work, "super") as p:
        p.sh(f"git -c protocol.file.allow=always submodule add -q {library.root} lib && git commit -qm sub")
        there_and_back(p, "submodule", "cd lib; echo in >> a.txt; git commit -qam inner; cd ..; git add lib;"
                                       " git commit -qm outer; rm -r lib/src")


def test_person(work: Path) -> None:
    """Edits a person made after the step are never lost."""
    with filled(work, "person") as p:
        step = p.step("sed -i s/one/ONE/ a.txt; echo y = 2 >> src/b.py; rm notes.md; echo gen > gen.txt")
        p.write("a.txt", p.read("a.txt").replace("seven", "SEVEN by hand"))
        p.write("src/b.py", "all mine\n")
        p.write("mine.txt", "mine\n")
        p.write("gen.txt", "gen, then edited\n")
        found = p.undo(step)
        check("a separate edit is merged", p.read("a.txt") == "one\ntwo\nthree\nfour\nfive\nsix\nSEVEN by hand\n",
              p.read("a.txt"))
        check("an edit on the same lines stays, or is copied", p.read("src/b.py") == "all mine\n" or any(
              Path(copy["copy"]).read_text() == "all mine\n" for copy in found["saved"]), found)
        check("and the person is told", any("b.py" in path for path, _ in found["kept"])
              or any("b.py" in copy["path"] for copy in found["saved"]), found)
        check("a file of the person is not touched", p.read("mine.txt") == "mine\n")
        check("an edited new file is not lost", p.read("gen.txt") == "gen, then edited\n" or any(
              Path(copy["copy"]).read_text() == "gen, then edited\n" for copy in found["saved"]), found)
        check("the deleted file is back", p.read("notes.md") == "untracked\n")
        p.write("a.txt", "written after the undo\n")
        p.undo("redo")
        everywhere = [p.read("a.txt")] + [f.read_text() for f in (p.store / "saved").rglob("a.txt")]
        check("an edit after an undo survives the redo", "written after the undo\n" in everywhere, everywhere)


def test_everything(work: Path) -> None:
    with filled(work, "everything") as p:
        old = p.picture()
        step = p.step("echo x >> a.txt")
        p.write("a.txt", "by hand\n")
        p.write("hand.txt", "by hand\n")
        found = p.undo(step, everything=True)
        check("--everything goes all the way", p.picture() == old, differences(old, p.picture()))
        texts = [Path(copy["copy"]).read_text() for copy in found["saved"]]
        check("--everything saves copies", texts.count("by hand\n") == 2, found["saved"])


def test_undo_of_undo(work: Path) -> None:
    with filled(work, "chain") as p:
        states, steps = [p.picture()], []
        for number in range(4):
            steps.append(p.step(f"echo {number} >> a.txt; echo {number} > f{number}"))
            states.append(p.picture())
        for expected in (3, 2, 1):
            p.undo("last")
            check(f"last, down to {expected}", p.picture() == states[expected],
                  differences(states[expected], p.picture()))
        for expected in (2, 3, 4):
            p.undo("redo")
            check(f"redo, up to {expected}", p.picture() == states[expected],
                  differences(states[expected], p.picture()))
        found = p.ask("undo", to="redo")
        check("nothing more to redo", "error" in found, found)
        p.undo(steps[1])
        p.undo(steps[0])
        check("two jumps back", p.picture() == states[0], differences(states[0], p.picture()))
        p.undo("redo")
        check("redo of the second", p.picture() == states[1], differences(states[1], p.picture()))
        p.step("echo new > new.txt")
        found = p.ask("undo", to="redo")
        check("a redo over new work is refused and says how", "undo to" in found.get("error", ""), found)
        undo = [s for s in p.ask("list")["steps"] if s["tool"] == "undo"][-1]
        p.undo("last")
        p.undo(undo["id"])
        check("going back before an undo", p.read("new.txt") is None)


def test_paths(work: Path) -> None:
    with filled(work, "paths") as p:
        step = p.step("echo x >> a.txt; echo x >> src/b.py; rm src/deep/c.bin")
        found = p.cli("to", str(step), "deep", "-y", cwd=p.root / "src")
        check("only a folder, named from where the person is", found.returncode == 0
              and p.read("src/deep/c.bin") is not None and p.read("a.txt").endswith("x\n"), found.stdout + found.stderr)
        found = p.cli("to", str(step), "nothing.txt", "-y")
        check("an unknown path is an error", found.returncode == 1 and "nothing.txt" in found.stderr, found.stderr)
        p.undo(step)
        check("the rest can still be undone", not p.read("a.txt").endswith("x\n") and p.read("src/b.py") == "x = 1\n")


def test_sessions(work: Path) -> None:
    with filled(work, "sessions") as p:
        first = p.step("echo A > shared.txt; echo A > only-a.txt", session="A")
        p.step("echo B > only-b.txt", session="B")
        found = p.ask("undo", to=first)
        check("another session's work needs a word", "--only-session" in found.get("error", ""), found)
        p.undo(first, sessions="one")
        check("only this session", p.read("only-a.txt") is None and p.read("only-b.txt") == "B\n")
        p.undo("redo")
        p.undo(first, sessions="all")
        check("all sessions", p.read("only-a.txt") is None and p.read("only-b.txt") is None)
        p.undo("redo")
        one, two = p.before("a", "A"), p.before("b", "B")
        p.write("while-both-run.txt", "?\n")
        p.after(two)
        p.after(one)
        rows = [s for s in p.ask("list")["steps"] if s["changed"]][-2:]
        shown = p.ask("show", step=rows[0]["id"])["files"]
        check("a change while two run names both", any(item["with"] for item in shown), shown)


def test_edit_tool(work: Path) -> None:
    with filled(work, "tools") as p:
        old = p.picture()
        step = p.edit("src/new/file.py", "print(1)\n")
        p.undo(step)
        check("a file written by the Write tool", p.picture() == old, differences(old, p.picture()))
        outside = work / "outside.txt"
        outside.write_text("before\n")
        step = p.edit(str(outside), "after\n")
        p.undo(step)
        check("a file outside the project edited by a tool", outside.read_text() == "before\n")


def test_times(work: Path) -> None:
    """Build tools go by change times: an undo must not leave a stale object newer than its restored source."""
    with filled(work, "times") as p:
        os.utime(p.root / "a.txt", ns=(1_000_000_000_123_456_789,) * 2)
        step = p.step("echo x >> a.txt")
        p.undo(step)
        check("the change time comes back", (p.root / "a.txt").stat().st_mtime_ns == 1_000_000_000_123_456_789)


def test_private(work: Path) -> None:
    with filled(work, "private") as p:
        p.write("secret.key", "k\n", 0o600)
        step = p.step("rm secret.key; echo more > other.key")
        p.undo(step, everything=True)
        loose = [path for path in [p.store, *p.store.rglob("*")] if not path.is_symlink()
                 and stat.S_IMODE(path.lstat().st_mode) & 0o077 and not path.is_socket()]
        check("nobody else can read the store", not loose, loose)
        check("a restored secret keeps its mode", stat.S_IMODE((p.root / "secret.key").stat().st_mode) == 0o600)
        diff = p.cli("show", str(step), "--diff").stdout
        check("a diff does not print secrets", "content not shown" in diff, diff)


def test_limits(work: Path) -> None:
    with filled(work, "limits", "[undo]\nmax_file_mb = 1\nexclude = ['skipped']\n") as p:
        p.write("skipped/x", "1\n")
        p.write("large", os.urandom(2_000_000))
        step = p.step("rm large; rm -r skipped; echo x > a.txt")
        found = p.cli("to", str(step), "-y")
        check("what is not covered is said, and nothing done", found.returncode == 1 and "large" in found.stdout
              and p.read("a.txt") == "x\n", found.stdout + found.stderr)
        found = p.cli("to", str(step), "-y", "--force")
        check("--force does the rest", found.returncode == 0 and p.read("a.txt").startswith("one"),
              found.stdout + found.stderr)
        status = p.cli("status").stdout
        check("status names left out folders", "skipped" in status or (p.root / "skipped").exists() is False, status)


def test_store_limit(work: Path) -> None:
    with filled(work, "cleanup", "[undo]\nstore_gb = 0.03\n") as p:
        for _ in range(8):
            p.step("head -c 5000000 /dev/urandom > noise.bin")
        before = p.ask("status")["bytes"]
        found = p.cli("clean", "--json")
        status = p.ask("status")
        check("clean answers", found.returncode == 0 and json.loads(found.stdout)["left"] >= 1, found.stderr)
        for _ in range(60):
            p.step("head -c 1000000 /dev/urandom > noise.bin")
        for _ in range(100):
            status = p.ask("status")
            if status["bytes"] <= status["limit"]:
                break
            time.sleep(0.1)
        check("the store gets back under its limit by itself", status["bytes"] <= status["limit"], (before, status))
        check("and keeps the newest steps", 1 < status["steps"] < 68, status["steps"])
        p.cli("clean", "--everything", "-y")
        status = p.ask("status")
        check("clean --everything forgets it all", status["steps"] == 0 and status["bytes"] < 12_000_000, status)
        old = p.picture()
        step = p.step("rm -r src noise.bin")
        p.undo(step)
        check("undo works after cleaning", p.picture() == old, differences(old, p.picture()))


def test_unwired(work: Path) -> None:
    with filled(work, "plain") as p:
        (p.root / ".nonslop.toml").unlink()
        answer = p.before("echo x")["answer"]
        check("without .nonslop.toml the hooks do nothing", answer == {} and not p.home.exists())
        found = p.cli("list")
        check("the command says that nothing is recorded, and makes nothing", found.returncode == 1
              and "nothing is recorded" in found.stderr and not p.home.exists(), found.stderr)
        check("a wrong word is a usage error", p.cli("frobnicate").returncode == 2)


def test_no_git(_: Path) -> None:
    # not in the usual folder: that one is inside this repository
    with tempfile.TemporaryDirectory(prefix="test-undo-nogit-") as outside, \
            Project(Path(outside), "nogit", git=False) as p:
        p.write("a.txt", "1\n")
        there_and_back(p, "a project without git", "rm a.txt; echo 2 > b.txt")


def test_no_notices(work: Path) -> None:
    """Where the system gives no change notices, every hook looks at every file."""
    p = filled(work, "scan")
    p.env["NONSLOP_UNDO_WATCH"] = "scan"
    with p:
        p.step("true")
        check("without change notices", p.ask("status")["watcher"] == "full scan", p.ask("status")["watcher"])
        there_and_back(p, "files", "rm -r src; echo x >> a.txt; mkdir new; echo y > new/z")
        p.write("mine.txt", "a person's\n")
        step = p.step("echo z >> a.txt")
        p.undo(step)
        check("a person's file is told apart", p.read("mine.txt") == "a person's\n")


def test_long_path(work: Path) -> None:
    """A socket's path may have about 100 characters; a store further down uses a local port with a password."""
    p = filled(work, "deep")
    p.home = work / ("d" * 90) / "home"
    p.env["NONSLOP_UNDO_HOME"] = str(p.home)
    with p:
        there_and_back(p, "a store with a long path", "rm a.txt")
        port = p.store / "port"
        check("it uses a port, and only its owner can read which", stat.S_IMODE(port.stat().st_mode) == 0o600)
        number = int(port.read_text().split()[0])
        with socket.create_connection(("127.0.0.1", number), 5) as stranger:
            stranger.sendall(b"0" * 64 + b"\n" + b"x" * 100)
            stranger.shutdown(socket.SHUT_WR)
            stranger.settimeout(5)
            try:
                said = stranger.recv(1000)
            except OSError:
                said = b""
        check("somebody without the password gets nothing", said == b"", said)


def test_other_checkouts(work: Path) -> None:
    """Somebody else works in another worktree while a command runs: none of that is the command's."""
    with filled(work, "team") as p:
        mine, theirs = work / "mine", work / "theirs"
        p.sh(f"git worktree add -q {mine} -b mine && git worktree add -q {theirs} -b theirs")
        p.step("true", cwd=mine)
        call = p.before("make all", cwd=str(mine))
        (mine / "built.txt").write_text("by the command\n")
        (theirs / "a.txt").write_text("their work\n")
        (theirs / "new.txt").write_text("their work\n")
        p.sh("git add new.txt && git commit -qm theirs", cwd=theirs)
        p.write("in-main.txt", "their work\n")
        p.after(call)
        step = p.ask("list")["steps"][-1]["id"]
        found = p.cli("to", str(step), "-y", cwd=mine)
        check("the command's own files go", not (mine / "built.txt").exists(), found.stdout + found.stderr)
        check("work in the other checkouts stays", (theirs / "a.txt").read_text() == "their work\n"
              and (theirs / "new.txt").exists() and p.read("in-main.txt") == "their work\n"
              and p.sh("git log -1 --format=%s", cwd=theirs) == "theirs", found.stdout)
        check("and that is said", "perhaps not by it" in found.stdout, found.stdout)
        step = p.step("cd ../theirs && echo mine >> a.txt && git commit -qam more", cwd=mine)
        p.undo(step)
        check("a command that names another checkout is undone there", (theirs / "a.txt").read_text() == "their work\n"
              and p.sh("git log -1 --format=%s", cwd=theirs) == "theirs", p.ask("show", step=step))
        call = p.before("make clean", cwd=str(mine))
        (theirs / "new.txt").unlink()
        p.after(call)
        p.undo(p.ask("list")["steps"][-1]["id"])
        check("what a command may have deleted there comes back", (theirs / "new.txt").exists())


def test_messages(work: Path) -> None:
    with filled(work, "words") as p:
        step = p.step("echo x >> a.txt; mkdir many; touch many/{1..40}; printf '\\033[31m' > $'many/\\033[31mred'")
        found = p.cli("to", str(step), "--dry-run")
        check("a dry run changes nothing", found.returncode == 0 and (p.root / "many/1").exists())
        check("long lists are cut", "more paths to remove" in found.stdout and found.stdout.count("\n") < 30,
              found.stdout)
        check("control characters do not reach the terminal", "\033" not in p.cli("show", str(step)).stdout)
        found = p.cli("to", str(step))
        check("without a terminal it asks for --yes", found.returncode == 1 and "--yes" in found.stderr, found.stderr)
        preview = json.loads(p.cli("to", str(step), "--json", "--dry-run").stdout)
        p.write("a.txt", "changed while reading\n")
        done = p.ask("undo", to=step, seal=preview["seal"])
        check("a change after the preview gives a new preview", done.get("changed_meanwhile")
              and p.read("a.txt") == "changed while reading\n", done)
        check("an unknown step names the oldest", "no step 999" in p.cli("show", "999").stderr)


def body(work: Path) -> None:
    chosen = sys.argv[1:]
    for name, test in list(globals().items()):
        if name.startswith("test_") and (not chosen or name in chosen):
            try:
                test(work)
            except (RuntimeError, OSError, LookupError, ValueError, TypeError) as error:  # one broken case must not hide the others
                check(name, False, f"{type(error).__name__}: {error}")


if __name__ == "__main__":
    sys.exit(run("test-undo-", body, lambda: (passed, failed)))
