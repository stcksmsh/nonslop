"""The Go guard's path rule (`PathReason` in internal/guard/path.go) against the Python one (`Guard.path_reason`): for
every case of a corpus that is the same on every run the same whole reason, or none. A case is a path, the folder of the
session and the settings: the scratch folder, the home folder, XDG_CONFIG_HOME and where the plugin is installed. Then
both guards get whole calls of the edit tools, for what is decided around the rule. No difference is accepted.
Nothing is written to a path of the corpus, and no command is run but git's questions about the session folder.
"""
import base64
import importlib
import itertools
import os
import random
import resource
import shutil
import subprocess
import sys
from collections import Counter
from functools import cache
from pathlib import Path
from typing import NamedTuple
from unittest import mock

import test_go_guard_frame as frame
from harness import PLUGIN, ROOT, run
from test_go_polling_parity import ask
from test_go_shell_parity import FAILED, PASSED, check

sys.path.insert(0, str(PLUGIN / "scripts"))
guard = importlib.import_module("guard")

RANDOM = 800
MIN_CASES = 2_300
MIN_REFUSED = 400
MAX_CPU = 30  # seconds, of this test and the programs it starts


class Settings(NamedTuple):
    """{base} is the folder that holds everything here."""
    scratch: str = ".claude/tmp"
    home: str | None = "{base}/home"  # None: not set
    xdg: str | None = None
    plugin: str = "{base}/installed"


class Case(NamedTuple):
    path: bytes
    cwd: str
    settings: Settings


OTHER_SETTINGS = [
    *(Settings(scratch=scratch) for scratch in ("", "/", ".claude/tmp/", "//.claude/tmp//", "tmp", ".", "..", "./tmp", "a b", ".claude")),
    *(Settings(home=home) for home in (None, "", "home", "{base}/home/", "{base}/homelink", "{base}/main", "{base}/main/.claude/worktrees/w", "/")),
    *(Settings(xdg=xdg) for xdg in ("", "xdg", "{base}/xdg", "{base}/xdglink", "{base}/main/sub", "{base}/xdg/")),
    *(Settings(plugin=plugin) for plugin in ("{base}/main", "{base}/main/plugin", "{base}/main/.claude/worktrees/w/plugin", "{base}", "{base}/pluginlink", "{base}/gone",
                                             "{base}/home/.claude/plugins/cache/nonslop/nonslop/1.0", "/")),
]
FILES = [
    "main/a", "main/sub/a", "main/sub/nonslop/machine.toml", "main/plugin/hooks/a", "main/.claude/tmp/a", "main/.claude/tmp/nonslop/guard.jsonl", "main/.claude/tmp/nonslop-x/a", "main/tmp/nonslop/a",
    "main/nonslop/a", "main/a b/nonslop/a", "main/.config/nonslop/machine.toml", "main/.claude/plugins/cache/nonslop/a", "outside/a", "outside/main/a",
    "home/a", "home/.config/nonslop/machine.toml", "home/.config/nonslop/other", "home/.claude/plugins/cache/nonslop/nonslop/1.0/hooks/a", "home/.claude/plugins/cache/other/a", "xdg/nonslop/machine.toml",
    "installed/hooks/a", "installed2/a", "main2/a",
]
W = "main/.claude/worktrees/w"
LINKS = {
    f"{W}/file": "{base}/main/a", f"{W}/folder": "{base}/main/sub", f"{W}/own": "sub/a", f"{W}/state": "{base}/main/.claude/tmp/nonslop", f"{W}/gone": "{base}/main/nowhere", f"{W}/loop": "loop",
    "main/tree": ".claude/worktrees/w", "main/out": "../outside", "main/settings": "{base}/home/.config/nonslop/machine.toml", "main/hooks": "{base}/installed/hooks", "outside/in": "../main/sub",
    "homelink": "home", "xdglink": "xdg", "pluginlink": "installed", "mainlink": "main",
}
# The session folders. After the first two lines: a folder below .git, no repository, a bare one, links.
CWDS = ["main", "main/sub", W, f"{W}/sub", "beside", "main/.claude/worktrees/other",
        "main/.git", "main/.git/worktrees/w", "main/.claude/tmp", "outside", "gone", "bare.git", "bare.git/refs", "mainlink", "mainlink/sub", "main/tree", "main/out",
        "main2", "new\nline", "new\nline/sub", "installed", "home", "installed/repo", "home/.claude/plugins/cache/nonslop/nonslop/1.0"]
PLACES = ["main", W, "main/.claude/worktrees/other", "main/.claude/worktrees", "beside", "outside", "home", "xdg", "installed", "installed2", "installed/repo", "main2", "bare.git", "mainlink", "new\nline",
          "home/.claude/plugins/cache/nonslop", "home/.claude/plugins/cache", "home/.config", "home/.config/nonslop", "xdg/nonslop"]
NAMES = [
    "", ".", "..", "./a", "a", "a b", "a\nb", "a\udcffb", "é", "é\udcc3", "sub", "sub/a", "sub/", "sub//a", "sub/../a", "none/a", "none/../a", "a/../a", "../a", "../../a", "../../../a", "../../../../a", "../other/a", "../../a b",
    "file", "folder", "folder/a", "folder/../a", "folder/../../a", "own", "state", "state/a", "state/../a", "gone", "gone/a", "loop", "loop/a", "tree", "tree/a", "tree/../a", "out/a", "out/in/a", "settings", "hooks/a", "in/a",
    ".claude", ".claude/tmp", ".claude/tmp/", ".claude/tmp/a", ".claude/tmp/nonslop", ".claude/tmp/nonslop/", ".claude/tmp/nonslop/a", ".claude/tmp/nonslop/../a", ".claude/tmp/nonslop-x", ".claude/tmpx", ".claude/worktrees",
    ".claude/worktrees/w", ".claude/worktrees/w/a", ".claude/worktreesx", ".git/config", ".nonslop.toml", "tmp/nonslop/a", "tmp/a", "nonslop", "nonslop/a", "a b/nonslop/a", "plugin/hooks/a", "hooks/hooks.json", "machine.toml",
    "nonslop/machine.toml", "nonslop/1.0/hooks/a", "a" * 300, "a\0b",
]
HOME = ["~", "~/", "~/a", "~/.config/nonslop/machine.toml", "~/.config/nonslop", "~/.config", "~/.claude/plugins/cache/nonslop/x", "~/.claude/plugins/cache/nonslop", "~/.claude/plugins/cache/nonslopx", "~/../main/a",
        "~root/a", "~nobody-here/a", "$HOME/a", "${HOME}/a", "$HOME", "$HOMEX/a", "x$HOME/a", "$HOME/.config/nonslop/machine.toml", "${HOME}/.claude/plugins/cache/nonslop/x", "$HOME/../main/a", "'~/a'", "a/~", "\\$HOME/a",
        "/", "//", "/etc/passwd", "/proc/self/cwd/a", "~/.claude/tmp/nonslop/a"]


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)


def grow(base: Path) -> None:
    for name in ("main", "main2", "new\nline", "installed/repo"):
        (base / name).mkdir(parents=True)
        git(base / name, "init", "-q")
        git(base / name, "commit", "-qm", "base", "--allow-empty")
    git(base, "init", "-q", "--bare", "bare.git")
    for name in (base / W, base / "beside", base / "main/.claude/worktrees/other"):
        git(base / "main", "worktree", "add", "-q", "-b", name.name, str(name))
    for name in FILES + [f"{folder}/sub/a" for folder in (W, "new\nline", "beside")]:
        (base / name).parent.mkdir(parents=True, exist_ok=True)
        if not (base / name).is_dir():
            (base / name).write_text("", encoding="utf-8")
    for name, target in LINKS.items():
        (base / name).symlink_to(target.format(base=base))


def corpus(base: Path) -> dict[Case, str]:
    """The distinct cases, each with the name of where it came from."""
    rng = random.Random(20270102)
    whole = [f"{base}/{place}/{name}" for place, name in itertools.product(PLACES, NAMES)]
    found: dict[Case, str] = {}

    def add(kind: str, path: str, cwd: str, settings: Settings) -> None:
        home, xdg = (value and value.replace("{base}", str(base)) for value in (settings.home, settings.xdg))
        given = Settings(settings.scratch, home, xdg, settings.plugin.replace("{base}", str(base)))
        found.setdefault(Case(os.fsencode(path), f"{base}/{cwd}", given), kind)

    # of each product every fourth or fifth: each entry of each table is still there, a few times
    for path, cwd in itertools.islice(itertools.product(NAMES + HOME, CWDS), 0, None, 5):
        add("path in each folder", path, cwd, Settings())
    for path, cwd in itertools.islice(itertools.product(whole, ("main", W)), 0, None, 5):
        add("whole path", path, cwd, Settings())
    add("other settings", "/", "main", Settings(plugin="/"))
    key = [".claude/tmp/nonslop/a", "tmp/nonslop/a", "a b/nonslop/a", "nonslop/a", "nonslop", "a", f"{base}/main/a", f"{base}/main/tmp/a", f"{base}/main/.claude/tmp/a", f"{base}/main/.claude/worktrees/other/a",
           f"{base}/installed/hooks/a", f"{base}/main/plugin/hooks/a", f"{base}/xdg/nonslop/machine.toml", f"{base}/home/.config/nonslop/machine.toml", f"{base}/main/sub/nonslop/machine.toml", "xdg/nonslop/machine.toml",
           f"{base}/home/.claude/plugins/cache/nonslop/x", *HOME[:10], "$HOME/a"]
    for settings, path, cwd in itertools.islice(itertools.product(OTHER_SETTINGS, key, ("main", W, "outside")), 0, None, 4):
        add("other settings", path, cwd, settings)
    parts = ["..", "..", ".", "", "sub", "nonslop", ".claude", "tmp", "worktrees", "w", "other", "plugin", "hooks", "a", *(name.rsplit("/", 1)[-1] for name in LINKS)]
    wanted = len(found) + RANDOM
    while len(found) < wanted:
        start = rng.choice([*whole, *NAMES, *HOME])
        path = "/".join([start, *rng.choices(parts, k=rng.randint(0, 5))])
        add("random", path, rng.choice(CWDS), rng.choice([Settings(), Settings(), *OTHER_SETTINGS]))
    return found


def variables(settings: Settings) -> dict[str, str | None]:
    return {"HOME": settings.home, "XDG_CONFIG_HOME": settings.xdg, "CLAUDE_PLUGIN_ROOT": settings.plugin}


def python_reason(case: Case) -> bytes | None:
    """None when the rule crashes, which refuses the call."""
    for name, value in variables(case.settings).items():
        os.environ.pop(name, None)
        if value is not None:
            os.environ[name] = value
    config = {"env": {"scratch": case.settings.scratch}}
    try:
        with mock.patch.object(guard, "PLUGIN_ROOT", Path(case.settings.plugin)):
            return os.fsencode(guard.Guard({"cwd": case.cwd}, config, Path(case.cwd)).path_reason(os.fsdecode(case.path)) or "")
    except guard.INTERNAL_ERRORS:
        return None


def compare(base: Path, binary: Path) -> None:
    def go_reasons(cases: list[Case]) -> list[bytes | None]:
        answers = ask(binary, [{"path": base64.b64encode(case.path).decode(), "cwd": case.cwd, "root": case.cwd, "scratch": case.settings.scratch,
                                "env": variables(case.settings)} for case in cases])
        return [None if answer["failed"] else base64.b64decode(answer["reason"]) for answer in answers]

    cases = corpus(base)
    before = dict(os.environ)
    with mock.patch.object(guard, "main_root", cache(guard.main_root)), mock.patch.object(guard, "worktree_root", cache(guard.worktree_root)):
        python = {case: python_reason(case) for case in cases}
    os.environ.clear()
    os.environ.update(before)
    others = [(case, ours) for case, ours in zip(cases, go_reasons(list(cases)), strict=True) if ours != python[case]]
    for case, ours in others[:5]:
        print(f"DIFFERENCE ({cases[case]})\ncase:   {case}\npython: {python[case]}\ngo:     {ours}")
    refused = sum(bool(reason) for reason in python.values())
    print(f"{len(cases)} cases, {refused} refused by Python, {len(others)} differences: {dict(Counter(cases.values()))}")
    check("the corpus is large enough", len(cases) >= MIN_CASES and refused >= MIN_REFUSED, (len(cases), refused))
    check("the two rules agree", not others, f"{len(others)} differences")


def compare_calls(guards: frame.Guards, work: Path) -> None:
    """What is decided around the rule: the field that names the path, the types, the order, the plugin's folder."""
    repo, tree = frame.project(work, "calls"), work / "calls-tree"
    plugin = work / "plugin"
    (plugin / "bin").mkdir(parents=True)
    env = {"CLAUDE_PLUGIN_ROOT": str(PLUGIN), "HOME": str(work / "home")}
    there = str(repo / "a")
    wrong = "is in the main checkout"

    def same(name: str, words: str, tool: str = "Edit", cwd: Path = tree, **fields: object) -> None:
        guards.same(name, repo, frame.call(cwd, "", tool, **fields), "deny" if words else "allow", words, int(bool(words)), env)

    for tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        same(f"{tool} of file_path", wrong, tool, file_path=there)
        same(f"{tool} of notebook_path", wrong, tool, notebook_path=there)
        same(f"{tool} in the worktree", "", tool, file_path=str(tree / "a"))
    same("Edit of two paths, the first allowed", "", file_path="a", notebook_path=there)
    same("Edit of two paths, the first refused", wrong, file_path=there, notebook_path="a")
    same("Edit of an empty file_path", "", file_path="")
    same("Edit of an empty file_path and a notebook", wrong, file_path="", notebook_path=there)
    same("Edit without a path", "", content=there)
    for value in (None, False, 0, []):
        same(f"Edit of the path {value!r}", "", file_path=value)
    for value in (5, True, ["a"], {"a": 1}):
        same(f"Edit of the path {value!r}", "internal error", file_path=value)
    same("Edit of a path with a NUL", "internal error", file_path="a\0")
    same("Read of the same path", "", "Read", file_path=there)
    same("Edit of the plugin", "installed nonslop plugin", file_path=str(PLUGIN / "hooks" / "hooks.json"))
    for text, refused in {"": ".claude/tmp", '[env]\nscratch = ""': "", '[env]\nscratch = "/tmp/"': "tmp", "[env]\nscratch = 5": None}.items():
        (repo / ".nonslop.toml").write_text(text, encoding="utf-8")
        for folder in (".claude/tmp", "tmp", ""):
            python, go = (frame.ask(command, frame.call(repo, tool="Edit", file_path=f"{folder}/nonslop/a".lstrip("/")), repo, env)[0][0] for command in (frame.PYTHON, guards.go))
            shutil.rmtree(repo / "tmp", ignore_errors=True)  # the log of a guard whose scratch is there
            shutil.rmtree(repo / "nonslop", ignore_errors=True)
            check(f"state in {folder!r} with {text!r}", python == go and (go == "deny") == (refused is None or folder == refused != ""), (python, go))

    # Without CLAUDE_PLUGIN_ROOT the plugin is the folder above the binary's own, also through a link to the binary.
    (repo / ".nonslop.toml").write_text("", encoding="utf-8")
    shutil.copy(guards.go[0], plugin / "bin" / "nonslop-hook")
    (work / "link").symlink_to(plugin / "bin" / "nonslop-hook")
    for binary, (path, words) in itertools.product((plugin / "bin" / "nonslop-hook", work / "link"), ((plugin / "a", "installed nonslop plugin"), (work / "plugin2", ""))):
        given = frame.call(repo, tool="Edit", file_path=str(path))
        reason = frame.ask([str(binary), "guard"], given, repo, {"HOME": env["HOME"], "CLAUDE_PLUGIN_ROOT": ""})[0][1]
        check(f"the plugin of {binary.name}: {path.name}", words in reason and bool(words) == bool(reason), reason)


def compare_git_starts(binary: Path, work: Path) -> None:
    """A Bash call that writes nowhere starts no git of its own, a write or an edit one at most; the log of a refusal is not counted."""
    repo, fake, calls = frame.project(work, "starts"), work / "fake", work / "started"
    fake.mkdir()
    (fake / "git").write_text(f'#!/bin/sh\necho x >> "{calls}"\nexec {shutil.which("git")} "$@"\n', encoding="utf-8")
    (fake / "git").chmod(0o700)
    env = {"PATH": f"{fake}:{os.environ['PATH']}", "HOME": str(work / "home"), "CLAUDE_PLUGIN_ROOT": str(PLUGIN)}
    commands = {"ls": 0, "git commit -m a": 0, "cd a && cat b": 0, "go test ./...": 0, "echo x > a": 1, "cd sub; touch a; rm b": 1}
    for name, most, given in (*((command, most, frame.call(repo, command=command)) for command, most in commands.items()),
                              ("Edit", 1, frame.call(repo, tool="Edit", file_path="a")), ("Edit from a worktree", 1, frame.call(work / "starts-tree", tool="Edit", file_path="a"))):
        calls.write_text("", encoding="utf-8")
        decision = frame.ask([str(binary), "guard"], given, repo, env)[0][0]
        started = len(calls.read_text(encoding="utf-8").splitlines())
        check(f"{name} starts at most {most} git", decision == "allow" and started == most, (decision, started))


def body(work: Path) -> None:
    os.environ["GIT_CEILING_DIRECTORIES"] = str(work)  # work is a repository
    go = shutil.which("go") or "/usr/local/go/bin/go"  # without one this test fails: it must never pass without comparing
    subprocess.run([go, "build", "-buildvcs=false", "-o", str(work / "pathdump"), "./cmd/pathdump"], cwd=ROOT, check=True, timeout=300)
    base = work / "base"
    base.mkdir()
    grow(base)
    compare(base, work / "pathdump")
    binary = frame.build(work)
    compare_calls(frame.Guards(binary), work)
    compare_git_starts(binary, work)
    used = sum(part.ru_utime + part.ru_stime for part in map(resource.getrusage, (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)))
    check(f"at most {MAX_CPU} s of CPU time", used <= MAX_CPU, f"{used:.0f} s")
    print(f"{used:.0f} s of CPU time")


if __name__ == "__main__":
    sys.exit(run("go-path-", body, lambda: (len(PASSED) + frame.passed, len(FAILED) + frame.failed)))
