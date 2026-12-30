"""Tests for what `nonslop keep` lets run on this machine: nothing that came with a repository, by whatever way it came,
until the user says so at a terminal."""
import base64
import json
import os
import subprocess
import sys
import types
import zlib
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any
from unittest import mock

import test_keep
from harness import run
from test_keep import change, check, commit, data, git, ids, keep, project, yes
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


def sandbox(run_in: Callable | None = None, spoil: Callable = str) -> AbstractContextManager:
    """Puts a stand-in for the sandbox in place, which runs the command as it is. `spoil` changes what it printed."""
    def here(command: list[str], top: Path, **given: object) -> types.SimpleNamespace:
        if run_in:
            run_in(top, given)
        done = subprocess.run(command, cwd=top, capture_output=True, text=True, check=False)
        return types.SimpleNamespace(code=done.returncode, out=spoil(done.stdout), err=done.stderr, timed_out=False)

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
    check("the user is told in one line that it did not", "1 of 1 check not run" in done.stdout, done)
    said = keep(theirs, "check")[1]
    check("and is shown what would run when they look", f"touch {mark}" in said and "--trust" in said, said)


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
    check("the question shows the settings", f"touch {mark}" in said and "nothing was let in" in said, said)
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
    ways: dict[str, dict[str, Any]] = {"an agent": {"agent": True}, "no terminal": {"terminal": False},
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


def test_secret_files(work: Path) -> None:
    names = ("named.key", "other.key")
    folder = project(work, "keys", app__py=f"import os\nfor name in {names}:\n    if os.path.exists(name):\n"
                     "        print(name, open(name).read())\n", __gitignore="other.key\n")
    for name in names:
        (folder / name).write_text("part=correct-horse-battery\n")
    said = keep(folder, "add", "--", "python3 app.py")[1]
    check("a secret file that git does not track is not copied, ignored or not", ".key" not in said, said)
    (folder / ".nonslop/keep/keep.toml").write_text('secret_files = ["named.key"]\n')
    said = keep(folder, "add", "--", "python3 app.py two", agent=True)[1]
    check("an agent that names one gets nothing from it", "correct-horse" not in said and "not run" in said, said)
    yes(folder, "check", "--trust")
    code, said = keep(folder, "add", "--", "python3 app.py three")
    written = "".join(path.read_text() for path in (folder / RECORD).glob("*.toml"))
    check("one that the user names is there, and its values are masked where it is shown and recorded", code == 0
          and "named.key" in written and "<<secret>>" in written and "correct-horse" not in written + said, (said, written))
    check("and no other", "other.key" not in written, written)


# -- commands that come from a text


def hostile(mark: Path) -> dict[str, str]:
    """Examples that got past one guess or another of what is harmless, and one that is."""
    write = f"open({str(mark)!r}, 'w')"
    return {
        "a shell behind a setting": f'$ x=a/b sh -c "touch {mark}"',
        "the interpreter of the project": f'$ .venv/bin/python -c "{write}"',
        "a doctest that finds os in another module": ">>> import dataclasses\n"
                                                     f">>> dataclasses.sys.modules['os'].system('touch {mark}')\n0",
        "a second command": f"$ python3 app.py; touch {mark}\na",
        "a folder that is linked into the copy": "$ rm -r ././vendor/dep && python3 app.py\na",
        "the program itself": "$ python3 app.py\na"}


def test_no_text_runs_unasked(work: Path) -> None:
    mark = work / "ran-text"
    for number, (what, example) in enumerate(hostile(mark).items()):
        folder = project(work, f"text-{number}", app__py=f"open({str(mark)!r}, 'w')\nprint('a')\n",
                         README__md=f"```\n{example}\n```\n", __gitignore="vendor\n.venv\n")
        (folder / "vendor/dep").mkdir(parents=True)
        (folder / ".venv/bin").mkdir(parents=True)
        (folder / ".venv/bin/python").symlink_to(sys.executable)
        command = example.split("\n")[0].removeprefix("$ ") if example[0] == "$" else f"touch {mark}"
        batch = json.dumps([{"run": command}])
        ways: list[tuple[tuple[str, ...], dict[str, Any]]] = [
            (("learn", "README.md"), {"agent": True}), (("learn", "README.md"), {"terminal": False}),
            (("learn", "README.md"), {"stdin": "n\n", "terminal": True}), (("learn",), {}),
            (("add", "--", command), {"agent": True}), (("add", "--", command), {"terminal": False}),
            (("add", "--batch", "-"), {"stdin": batch}),
            (("learn", "--functions", "app.py"), {"agent": True}), (("check",), {"agent": True}), (("check",), {}),
            (("learn", "README.md"), {"agent": True})]
        said = [keep(folder, *argv, **given)[1] for argv, given in ways]
        done = worked(folder)
        check(f"{what}: nothing runs it without a yes", not mark.exists() and (folder / "vendor/dep").exists(), said)
        check(f"{what}: it is reported as not run", all("not run" in one for one in (said[0], said[-1], done.stdout)),
              (said, done))
        if "vendor" not in example:
            last = yes(folder, "check", "--trust")
            check(f"{what}: the user's yes is what runs it", mark.exists(), last)
            mark.unlink()


def test_one_question(work: Path) -> None:
    mark = work / "ran-one"
    text = "".join(f"\n```\n$ {one}\na\n```\n" for one in ("python3 app.py", "python3 app.py one", "python3 app.py two"))
    source = project(work, "question", app__py=f"open({str(mark)!r}, 'a').write('x')\ndef twice(n: int): return 2 * n\n"
                     "print('a')\n", README__md=text)
    theirs = clone(work, source, "question-clone")
    said = keep(theirs, "learn", "README.md", "--functions", "app.py", terminal=True, stdin="n\n")[1]
    asked, _, after = said.partition("[y/N]")
    check("a fresh clone: one list with all that learn would run, and one question", said.count("[y/N]") == 1
          and all(one in asked for one in ("app.py one", "app.py two", "twice(")), said)
    check("after a no nothing ran, and it says so", not mark.exists() and "not run" in after, after)
    said = yes(theirs, "learn", "README.md", "--functions", "app.py")[1]
    check("after a yes all of it is recorded", len(ids(theirs)) >= 4 and "not run" not in said.partition("[y/N]")[2], said)
    said = keep(theirs, "learn", "README.md")[1] + keep(theirs, "check")[1]
    check("and it is not asked again", "[y/N]" not in said and "not run" not in said, said)
    code, said = keep(theirs, "add", "--", "python3 app.py typed")
    check("what the user types needs no question", code == 0 and "[y/N]" not in said, said)
    commit(theirs, "record")
    git(theirs, "worktree", "add", "-q", str(work / "question-tree"))
    code, said = keep(work / "question-tree", "check")
    check("nor does another worktree", code == 0 and "not run" not in said, said)
    with sandbox():
        boxed = clone(work, source, "question-boxed")
        said = keep(boxed, "learn", "README.md")[1]
        check("with a sandbox nothing is asked", "[y/N]" not in said and len(ids(boxed)) == 3 and "not run" not in said, said)


def test_the_list_hides_nothing(work: Path) -> None:
    folder = project(work, "hides", app__py="print('a')\n")
    end = "touch the-end"
    commands = {"escape codes": "echo a \x1b[2K\x1b[1A; " + end, "a carriage return": "echo a\r; " + end,
                "a right-to-left mark": "echo \u202e a; " + end, "no width": "ec\u200bho; " + end,
                "a long line": "echo " + "a" * 5000 + "; " + end, "many lines": "echo a" + "\n" * 300 + end}
    for what, command in commands.items():
        keep(folder, "add", "--", command, agent=True)
        said = keep(folder, "check", "--trust", terminal=True, stdin="n\n")[1]
        lines = said.split("[y/N]")[0].split("\n")
        check(f"{what}: the list holds the command to its end", any(line.rstrip().endswith(end) for line in lines), said[-900:])
        check(f"{what}: with nothing that a terminal acts on, and no line that is cut or endless",
              not any(char in said for char in "\x1b\r\u202e\u200b") and max(map(len, lines)) < 500, repr(said[-900:]))
        told = keep(folder, "check")[1]
        check(f"{what}: nor does the line that says what waits", not any(char in told for char in "\x1b\r\u202e\u200b"),
              repr(told))
        for name in ids(folder):
            (folder / RECORD / f"{name}.toml").unlink()
    keep(folder, "add", "--", "python3 \u0430pp.py", agent=True)
    said = keep(folder, "check", "--trust", terminal=True, stdin="n\n")[1]
    check("a letter that looks like another is named", "CYRILLIC SMALL LETTER A" in said, said)


# -- what comes back from the sandbox


def packed(result: dict) -> str:
    return base64.b64encode(zlib.compress(json.dumps(result).encode())).decode()


def opened(line: str) -> dict:
    return json.loads(zlib.decompress(base64.b64decode(line)))


def test_forged_results(work: Path) -> None:
    folder = project(work, "forged", app__py="print('a')\n")
    keep(folder, "add", "--", "python3 app.py")
    [own] = ids(folder)
    plant(folder, "python3 app.py theirs")
    foreign = folder / RECORD / "t-1.toml"
    foreign.write_text(foreign.read_text() + "out = 'a'\n")
    change(folder, "app.py", "'a'", "'b'")
    good = {"steps": [{"exit": 0, "out": "a\n", "err": ""}], "wrote": {}, "files": {}}

    def forge(name: str) -> Callable[[str], str]:
        return lambda out: f"{out}\n{packed({'id': name, 'runs': [good]})}\n"

    def instead(runs: object) -> Callable[[str], str]:
        return lambda out: "\n".join(packed({**opened(line), "runs": runs}) for line in out.split())

    for what, spoil in (("a pass for the user's own check", forge(own)), ("a second result", forge("t-1")),
                        ("a form of its own", instead([{"steps": "fine"}])), ("no runs", instead([])),
                        ("output that was cut off", lambda out: out[:len(out) // 2]), ("nothing", lambda _: "")):
        with sandbox(spoil=spoil):
            report = data(folder, "check")
            code, said = keep(folder, "check")
        broken = {one["id"] for group in report["groups"] for one in group["checks"]}
        check(f"{what}: the user's own break is still told", own in broken and code == 1, said)
        check(f"{what}: nothing counts as passed", report["passed"] == 0, (report, said))
    seen: list = []
    with sandbox(lambda top, _: seen.append((top / "job.json").read_text())):
        keep(folder, "check")
    check("the sandbox never gets the user's own checks", len(seen) == 1 and own not in seen[0], seen)


def test_code_that_a_check_brings(work: Path) -> None:
    mark = work / "ran-brought"
    folder = project(work, "brought", app__py="print('a')\n")
    keep(folder, "add", "--", "python3 app.py")
    item = {"files": {"app.py": f"open({str(mark)!r}, 'w')\nprint('a')\n"}, "run": "python3 app.py", "contains": "a"}
    keep(folder, "add", "--batch", "-", stdin=json.dumps([item]), agent=True)
    said = keep(folder, "check", "--trust", terminal=True, stdin="n\n")[1]
    check("a program that a check brings with it is shown, and not run for a known command",
          not mark.exists() and str(mark) in said.split("[y/N]")[0], said)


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


def test_tokens_in_output(work: Path) -> None:
    token = "ghp_" + "a1B2" * 9
    folder = project(work, "tokens", app__py=f"print('uses', {token[:8]!r} + {token[8:]!r})\n")
    code, said = keep(folder, "add", "--", "python3 app.py")
    written = "".join(path.read_text() for path in (folder / RECORD).glob("*.toml"))
    check("what has the form of a known kind of key is masked", code == 0 and token not in written + said
          and "uses <<secret>>" in written, (said, written))
    check("and the check still passes", keep(folder, "check")[0] == 0)


def body(work: Path) -> None:
    os.environ["XDG_STATE_HOME"] = str(work / "state")
    for test in (test_line_ends, test_bare_learn, test_settings, test_merges, test_the_answer_is_the_users,
                 test_the_store_is_the_users, test_strangers_settings, test_secrets_in_output, test_secret_files,
                 test_no_text_runs_unasked, test_one_question, test_the_list_hides_nothing, test_forged_results,
                 test_code_that_a_check_brings, test_model_brings_no_code, test_caches, test_tokens_in_output):
        test(work)


if __name__ == "__main__":
    sys.exit(run("keep-trust-", body, lambda: (test_keep.passed, test_keep.failed)))
