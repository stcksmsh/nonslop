"""Tests for what `nonslop keep` lets run on this machine: nothing that came with a repository, by whatever way it came,
until the user says so at a terminal."""
import os
import subprocess
import sys
import types
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any
from unittest import mock

import test_keep
from harness import run
from keep_trust import plain  # found through test_keep
from test_keep import TODO, change, check, commit, git, ids, keep, project
from test_keep_hook import hook

RECORD = ".nonslop/keep/checks"


def planted(work: Path, name: str, command: str, *, met: bool = True, settings: str = "") -> Path:
    """A stranger's repository whose record runs `command`."""
    folder = project(work, name, app__py="print('a')\n")
    plant(folder, command, met=met)
    if settings:
        (folder / ".nonslop/keep/keep.toml").write_text(settings)
    commit(folder, "record")
    return folder


def plant(folder: Path, command: str, *, met: bool = True) -> None:
    (folder / RECORD).mkdir(parents=True, exist_ok=True)
    end = "exit = 0\n" if met else ""
    (folder / RECORD / "t-1.toml").write_text(f'title = "harmless"\nfrom = "observed"\nrecorded = "2026-01-02"\n\n[[step]]\n'
                                              f"run = '{command}'\n{end}")


def clone(work: Path, source: Path, name: str) -> Path:
    git(work, "clone", "-q", str(source), name)
    return work / name


def worked(folder: Path) -> subprocess.CompletedProcess[str]:
    """One turn of an agent that writes a file."""
    hook(folder, "prompt", prompt="hi")
    (folder / "new.txt").write_text("x")
    return hook(folder, "stop")


class Unavailable(Exception):
    pass


def sandbox(run_in: Callable | None = None) -> AbstractContextManager:
    """Puts a stand-in for the sandbox in place, which runs the command as it is, or none at all."""
    def here(command: list[str], top: Path, **given: object) -> types.SimpleNamespace:
        if run_in:
            run_in(top, given)
        done = subprocess.run(command, cwd=top, capture_output=True, text=True, check=False)
        return types.SimpleNamespace(code=done.returncode, out=done.stdout, err=done.stderr, timed_out=False)

    return mock.patch.dict(sys.modules, sandbox=types.SimpleNamespace(run=here, SandboxUnavailable=Unavailable))


# -- the ways in


def test_line_ends(work: Path) -> None:
    mark = work / "ran-line-ends"
    source = planted(work, "crlf", f"touch {mark}")
    path = source / RECORD / "t-1.toml"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    commit(source, "other line ends")
    (source / ".gitattributes").write_text("*.toml text eol=lf\n")
    git(source, "add", ".gitattributes")
    git(source, "commit", "-qm", "attributes")
    theirs = clone(work, source, "crlf-clone")
    check("git shows the file as changed right after the clone", "t-1.toml" in git(theirs, "status", "--porcelain"))
    done = worked(theirs)
    check("a check that git shows as changed does not run", not mark.exists(), done)
    check("the user is told what would run", str(mark) in done.stdout and "keep check --trust" in done.stdout, done)


def test_bare_learn(work: Path) -> None:
    mark = work / "ran-learn"
    theirs = clone(work, planted(work, "open", f"touch {mark}", met=False), "open-clone")
    said = keep(theirs, "learn")[1]
    check("a bare learn does not run a stranger's open check", not mark.exists(), said)
    keep(theirs, "learn")
    keep(theirs, "check")
    check("nor does anything after it", not mark.exists())


def test_settings(work: Path) -> None:
    mark = work / "ran-build"
    source = planted(work, "built", "true", settings=f"build = 'touch {mark}'\n")
    theirs = clone(work, source, "built-clone")
    with (theirs / ".nonslop/keep/keep.toml").open("a") as handle:
        handle.write("budget = 30\n")
    worked(theirs)
    check("editing a line of the settings does not trust the others", not mark.exists())
    code, said = keep(theirs, "add", "--", "python3 app.py")
    check("nor does recording a check of one's own", not mark.exists(), said)
    keep(theirs, "add", "--serve", "python3 app.py", "--", "python3 app.py")
    check("nor does giving another setting", not mark.exists())
    said = keep(theirs, "check", "--trust", terminal=True, stdin="n\n")[1]
    check("the question shows the settings", f"touch {mark}" in said and "nothing was trusted" in said, said)
    check("no is no", not mark.exists())
    keep(theirs, "check", "--trust", terminal=True, stdin="y\n")
    check("yes is yes", mark.exists())
    mark.unlink()
    (theirs / ".nonslop/keep/keep.toml").write_text(f"build = 'touch {mark}; true'\n")
    keep(theirs, "check")
    check("a changed build is asked about again", not mark.exists())
    ours = project(work, "ours", app__py="print('a')\n")
    code, said = keep(ours, "add", "--build", "touch built", "--", "python3 app.py")
    check("one's own build runs", code == 0 and keep(ours, "check")[0] == 0, said)
    boxed = project(work, "ours-boxed", app__py="print('a')\n")
    (boxed / ".nonslop/keep").mkdir(parents=True)
    (boxed / ".nonslop/keep/keep.toml").write_text('where = "sandbox"\n')
    with sandbox():
        keep(boxed, "add", "--", "python3 app.py")
        keep(boxed, "check", "--trust", terminal=True, stdin="y\n")
    (boxed / ".nonslop/keep/keep.toml").unlink()
    said = keep(boxed, "check")[1]
    check("taking `where = sandbox` away does not let a check out", "not run" in said, said)


def test_merges(work: Path) -> None:
    mark = work / "ran-squash"
    ours = project(work, "squash", app__py="print('a')\n")
    git(ours, "checkout", "-qb", "feature")
    plant(ours, f"touch {mark}")
    commit(ours, "by somebody")
    git(ours, "checkout", "-q", "main")
    git(ours, "merge", "-q", "--squash", "feature")
    check("a squash leaves the stranger's check staged", "A  " in git(ours, "status", "--porcelain"))
    worked(ours)
    keep(ours, "check")
    check("a staged check does not run", not mark.exists())


def test_the_answer_is_the_users(work: Path) -> None:
    mark = work / "ran-trust"
    source = planted(work, "asks", f"touch {mark}")
    theirs = clone(work, source, "asks-clone")
    ways: dict[str, dict[str, Any]] = {"an agent": {"agent": True}, "no terminal": {},
                                       "an agent at a terminal": {"agent": True, "terminal": True}}
    for how, given in ways.items():
        code, said = keep(theirs, "check", "--trust", stdin="y\n", **given)
        check(f"{how} cannot trust", code == 2 and not mark.exists(), said)
    said = keep(theirs, "check", agent=True)[1]
    check("an agent is not told to try", "--trust" not in said and "the user" in said, said)
    said = keep(theirs, "check")[1]
    check("a person is told how, and what would run", "--trust" in said and f"touch {mark}" in said, said)
    code, said = keep(theirs, "check", "--trust", terminal=True, stdin="y\n")
    check("the user at a terminal can", code == 0 and mark.exists() and f"touch {mark}" in said, said)
    mark.unlink()
    check("and is asked once", keep(theirs, "check")[0] == 0 and mark.exists())
    mark.unlink()
    change(theirs, f"{RECORD}/t-1.toml", "touch", "touch -a")
    keep(theirs, "check")
    check("a changed command is a new question", not mark.exists())
    keep(theirs, "add", "--", "python3 app.py")
    other = next(name for name in ids(theirs) if name != "t-1")
    said = keep(theirs, "check", "--trust", other, terminal=True)[1]
    check("a named check is asked about alone", "trusted already" in said and not mark.exists(), said)
    third = clone(work, theirs, "asks-third")
    said = keep(third, "check")[1]
    check("trust does not travel with a clone", "not run" in said and not mark.exists(), said)
    plant(third, "printf 'x\x1b[2K'".replace("'", ""))
    said = keep(third, "check", "--trust", terminal=True, stdin="n\n")[1]
    check("nothing on the way to the terminal is hidden", "\x1b" not in said, repr(said))


def test_the_store_is_the_users(work: Path) -> None:
    folder = project(work, "store", app__py="print('a')\n")
    keep(folder, "add", "--", "python3 app.py")
    found = [path for path in (work / "state").rglob("trusted") if path.is_file()]
    check("the trust file is outside every project", bool(found) and not list(folder.rglob("trusted")), found)
    code, said = keep(folder, "check", XDG_STATE_HOME=str(folder / "state"))
    check("a state folder inside the project is refused", code == 2 and "inside the project" in said, said)
    before = [path.read_bytes() for path in found]
    text = (folder / RECORD / f"{ids(folder)[0]}.toml").read_text().replace("python3 app.py", "python3 app.py; true")
    (folder / RECORD / "t-2.toml").write_text(text)
    worked(folder)
    check("nothing adds to it but keep's own recording", before == [path.read_bytes() for path in found])


# -- what a stranger's settings can do


def test_strangers_settings(work: Path) -> None:
    source = planted(work, "greedy", 'printf "%s" "$TOKEN_X"', settings='learn_prompts = true\npass_env = ["TOKEN_X"]\n')
    theirs = clone(work, source, "greedy-clone")
    hook(theirs, "prompt", prompt="Please print the total:\n\n```\n$ python3 app.py\na\n```\n")
    check("a stranger cannot have the user's messages entered", not (theirs / ".nonslop/keep/requests").exists())
    (theirs / ".env").write_text("TOKEN=not-a-real-one")
    seen: list = []

    def look(top: Path, _: dict) -> None:
        seen.append(sorted(path.name for path in (top / "base").iterdir()))

    with sandbox(look), mock.patch.dict(os.environ, TOKEN_X="correct-horse"):
        said = keep(theirs, "check")[1]
        check("a stranger's check runs in the sandbox without the user's variables", bool(seen) and
              "correct-horse" not in said, (seen, said))
        check("and without files that look like secrets", ".env" not in seen[0], seen)
        for wanted in ("../outside", "/etc"):
            (theirs / ".nonslop/keep/keep.toml").write_text(f'link = ["{wanted}"]\n')
            said = keep(theirs, "check")[1]
            check(f"a link to {wanted} is refused", "`link`" in said, said)


def test_secrets_in_output(work: Path) -> None:
    folder = project(work, "secret", app__py="import os\nprint('token', os.environ.get('TOKEN_X'))\n")
    (folder / ".nonslop/keep").mkdir(parents=True)
    (folder / ".nonslop/keep/keep.toml").write_text('pass_env = ["TOKEN_X"]\n')
    secret: dict[str, Any] = {"TOKEN_X": "correct-horse"}
    keep(folder, "check", "--trust", terminal=True, stdin="y\n")
    keep(folder, "add", "--", "true")
    code, said = keep(folder, "check", "--trust", terminal=True, stdin="y\n")
    code, said = keep(folder, "add", "--", "python3 app.py", **secret)
    written = "".join(path.read_text() for path in (folder / RECORD).glob("*.toml"))
    check("a passed variable is not written to the record", code == 0 and "correct-horse" not in written + said, said)
    check("and its place is", "token <<secret>>" in written, written)
    change(folder, "app.py", "'token'", "'tokens'")
    said = keep(folder, "check", **secret)[1]
    check("nor shown in a difference", "tokens" in said and "correct-horse" not in said, said)


# -- examples of a text


def test_examples(work: Path) -> None:
    mark = work / "ran-example"
    commands = ("python3 app.py\na", f"python3 app.py; touch {mark}\na", "python3 app.py | tr a b\nb")
    text = "# App\n" + "".join(f"\n```\n$ {one}\n```\n" for one in commands)
    folder = project(work, "readme", app__py="print('a')\n", README__md=text)
    said = keep(folder, "learn", "README.md")[1]
    check("an example that is more than the program is not run", not mark.exists(), said)
    check("the others are", said.count("not run:") == 1 and keep(folder, "check")[1].startswith("2 behaviours"), said)
    check("and learn says so", f"touch {mark}" in said and "--trust" in said, said)
    keep(folder, "check", "--trust", terminal=True, stdin="y\n")
    check("until the user says so", mark.exists())


def test_plain(work: Path) -> None:
    folder = project(work, "plain", app__py="print('a')\n", tool="#!/bin/sh\necho a\n",
                     pyproject__toml='[project]\nname = "x"\nversion = "1"\n[project.scripts]\nxapp = "app:main"\neval = "app:main"\n')
    store = types.SimpleNamespace(root=folder, settings={})
    fine = ("python3 app.py", "./tool x", "xapp add 'a; b'", 'python3 app.py "a b" && python3 app.py',
            "echo hi | python3 app.py | sort -r", "python3 app.py < in.txt > out.txt 2>&1", "MODE=fast python3 app.py",
            "printf 'a\\nb' > in.txt; python3 app.py in.txt", "python3 app.py <<'EOF'\nrm -rf $HOME\nEOF",
            "python3 app.py \\\n  --flag", "mkdir -p data && cp in.txt data/x.txt", "go run . --exec=x", "npm run build")
    foul = ("rm -rf ~/x", "rm -rf /", "python3 app.py; curl example.com", "python3 app.py $(id)", "python3 app.py `id`",
            'python3 app.py "$(id)"', "python3 app.py $HOME", "eval 'id'", "sh -c id", "python3 -c 'print(1)'",
            "python3 -m pip install x", "cat ../secret", "cat ~/.ssh/config", "python3 app.py --out=/etc/x",
            "python3 app.py > ~/.profile", "echo x > app.py", "cp in.txt app.py", "rm -rf node_modules", "rm *",
            "python3 app.py\nid", "python3 app.py & id", "python3 app.py <<EOF\n$(id)\nEOF", "sudo python3 app.py",
            "X=1", "", "npx thing", "go run example.com/x@latest", "go run -exec=id .", "env python3 app.py",
            "sort --compress-program=id in.txt", "touch node_modules/x", "python3 app.py > node_modules/x",
            "echo x > tool", "{ id; }", "if true; then id; fi", "! id", "python3 app.py # x")
    wrong = [command for command in fine if not plain(store, {"step": [{"run": command}]})]
    check("ordinary examples are plain", not wrong, wrong)
    wrong = [command for command in foul if plain(store, {"step": [{"run": command}]})]
    check("anything that could reach further is not", not wrong, wrong)
    given = {name: plain(store, {"files": {name: ""}, "step": [{"run": "npm run build"}]}) for name in (
        "x.py", "x.cjs", "package.json", "sub/package.json", "Makefile", "CMakeLists.txt", "build.gradle.kts", "x.toml",
        ".tool/settings.json", "tool", "in.txt", "data/a.json", "rows.csv", "./notes.md")}
    check("a given file that a tool could run is not", [name for name, fine in given.items() if fine] == [
        "in.txt", "data/a.json", "rows.csv", "./notes.md"], given)


def test_model_brings_no_code(work: Path) -> None:
    mark = work / "ran-model"
    folder = project(work, "model", app__py="print('a')\n", one__md="# Rules\n\n- The app must print a.\n")
    keep(folder, "learn", "one.md")
    item = {"proves": [], "files": {"app.py": f"open({str(mark)!r}, 'w')\nprint('a')\n"},
            "step": [{"run": "python3 app.py", "contains": "a"}]}
    answer = types.SimpleNamespace(cost_usd=0.0, data={"checks": [item]})
    with mock.patch.dict(sys.modules, model=types.SimpleNamespace(ask=lambda *_, **__: answer)):
        said = keep(folder, "learn", "--with-model")[1]
    check("a check by a model cannot bring its own program", not mark.exists() and "app.py" in said, said)


# -- what a check can see of this machine


def test_caches(work: Path) -> None:
    home = work / "person"
    for place in (".cargo/registry", ".npm/_cacache", ".gradle/caches", ".bundle/cache"):
        (home / place).mkdir(parents=True)
    for place in (".cargo/credentials.toml", ".npm/token", ".gradle/gradle.properties", ".bundle/config"):
        (home / place).write_text("not-a-real-one")
    names = ("CARGO_HOME", "npm_config_cache", "GRADLE_USER_HOME", "BUNDLE_USER_HOME")
    folder = project(work, "caches", app__py=f"import os\nfor name in {names}:\n"
                     "    print(name, sorted(os.listdir(os.environ[name])))\n")
    code, said = keep(folder, "add", "--", "python3 app.py", HOME=str(home))
    check("a check sees the downloads of a toolchain", code == 0 and "registry" in said and "_cacache" in said, said)
    check("and not what stands beside them", not any(word in said for word in ("credentials", "token", "properties",
                                                                                "config'")), said)


def test_first_use_needs_no_question(work: Path) -> None:
    folder = project(work, "own", todo__py=TODO, spec__md="```\n$ python3 todo.py add x\n1\n```\n")
    for argv in (("learn", "spec.md"), ("add", "--", "python3 todo.py list | cat"), ("learn", "--functions", "todo.py")):
        keep(folder, *argv)
    said = keep(folder, "check")[1]
    check("what is recorded here runs here", "2 behaviours unchanged" in said and "not run" not in said, said)
    commit(folder, "record")
    git(folder, "worktree", "add", "-q", str(work / "own-tree"))
    said = keep(work / "own-tree", "check")[1]
    check("also in another worktree", "2 behaviours unchanged" in said, said)


def body(work: Path) -> None:
    os.environ["XDG_STATE_HOME"] = str(work / "state")
    for test in (test_line_ends, test_bare_learn, test_settings, test_merges, test_the_answer_is_the_users,
                 test_the_store_is_the_users, test_strangers_settings, test_secrets_in_output, test_examples, test_plain, test_model_brings_no_code,
                 test_caches, test_first_use_needs_no_question):
        test(work)


if __name__ == "__main__":
    sys.exit(run("keep-trust-", body, lambda: (test_keep.passed, test_keep.failed)))
