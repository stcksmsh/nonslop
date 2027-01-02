"""Whether the Go guard refuses a git call for the files it takes, and the whole reason, against the Python one
(`scratch_git_reason`, `wide_reason` and `checkout_reason` of guard.py): scratch files that go into git, adds and restores of
more than files by name, and writes from a linked worktree into the main checkout. The comparison itself is that of
test_go_git_parity.py, with a corpus that is the same on every run and is asked for the main session and for a subagent. No
command of it is run: git is only asked about made-up repositories.
"""
import itertools
import random
import re
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from harness import run
from test_go_attribution_parity import mutations
from test_go_git_parity import FAILED_CALL, HANGS, SCRATCH, Case, compare_in, grow, in_pruned
from test_go_path_parity import git
from test_go_removal_parity import config
from test_go_shell_parity import FAILED, PASSED

MUTATIONS = 150
MIN_COMMANDS = 3_000
MIN_REFUSED = 2_000
ELSEWHERE = "work/tmp"  # the scratch folder of one of the projects
TREE = "main/.claude/worktrees/w"
SESSIONS = ("main", TREE, "main/sub", "above", "above/proj", TREE + "/sub", "outside", "other", "elsewhere", "main/.claude/tmp/repo", "main/.claude/worktrees/pruned")
# Projects by a scratch file that is staged there, as `git commit` is told its name
STAGED = {"plain": "x", "space": "a b", "newline": "a\nb", "accent": "\u00e9", "quote": "a'\"b"}
COMMITS = ["commit -m x", "commit", "commit -am x", "commit --al", "commit --a", "commit -- a", "-C sub commit -a", "-C none commit", "-C .. commit -m x", "add a", "status"]
SCRATCH_CALLS = [
    "add .claude/tmp/x", "add .claude/tmp", "add .claude/tmp/", "add ./.claude/tmp/x", "add :/.claude/tmp/x", "add :(top).claude/tmp/x", "add link-tmp/x", "add link-tmp", "add sub/../.claude/tmp/x", "add {base}/main/.claude/tmp/x", "add ~/x", "add -- .claude/tmp/x", "add a .claude/tmp/x", "add -f .claude/tmp/x", "add -n .claude/tmp/x", "add .claude", "add '.claude/tmp/a b'",
    "add .claude/tmp/none", "add .claude/tmpx", "add work/tmp/x", "add :/work/tmp/x", "add ../.claude/tmp/x", "add $PWD/.claude/tmp/x", "add \"$x\"/.claude/tmp/x", "add .claude/worktrees/w/.claude/tmp/x", "add ../../../.claude/tmp/x", "stage .claude/tmp/x", "mv .claude/tmp/x a", "rm .claude/tmp/x", "-C .claude/tmp add x", "-C .claude/tmp add -A", "-C .claude/tmp commit x", "-C .claude/tmp/repo add .",
    "-C .claude/tmp/repo add -A", "-C .claude/tmp/repo add a", "-C .claude/tmp/repo commit -m x", "-C .claude/tmp/repo commit -am x", "-C .claude/tmp/repo checkout sub", "-C .claude/tmp/repo restore sub", "-C link-tmp/repo add -A", "-C .claude/tmp/none add .", "commit .claude/tmp/x", "commit -m x .claude/tmp/x", "commit -m .claude/tmp/x", "commit -F .claude/tmp/x", "commit --only :/.claude/tmp/x", "commit -- .claude/tmp/x",
]
ADDS = ["", "-A", "--all", "--al", "--a", "-A a", "-nA", "-vA", "-A -n", "-A --dry-run", "--dry-run .", ".", "./", "*", "'*'", ":/", ":(top)", ":/sub", ":(top)sub", ":!x", ":^x", ":(exclude)x", ":/:x", "..", "../", "sub", "sub/", "sub/..", "sub/.", "$PWD", "\"$PWD\"", "{base}/main", "{base}", "{base}/" + TREE, "/", "~", "~/", "-u", "-u .", "-u sub", "--no-ignore-removal", "--no-ignore-removal .", "--no-ig", "--no-i", "-- .",
        "-- -A", "-- a", "--", "\"$x\"", "\"$(ls)\" .", "$(ls)", "a", "a sub/a", "-p", "-p .", "'*.py'", "a .", "-A sub", "-N .", "--renormalize .", "-e", ":", "''", "-A ''", "none", "link", "--chmod=+x .", "--pathspec-from-file=a"]
RESTORES = [
    "restore sub", "restore sub/", "restore ./sub", "restore sub/a", "restore --staged sub", "restore --stag sub", "restore --sta sub", "restore -S sub", "restore -SW sub", "restore -S -W sub", "restore --staged --worktree sub", "restore --staged --work sub", "restore --staged --wo sub", "restore -W sub", "restore -s HEAD sub", "restore --source=HEAD sub", "restore --source HEAD a", "restore -- sub", "restore a", "restore none",
    "restore docs", "restore link", "restore link/", "restore link-sub", "restore link-sub/", "restore '*.py'", "restore 'a*b'", "restore 'a*c'", "restore '[x]'", "restore '[y]'", "restore 'a?'", "restore ..", "restore .", "restore :/", "restore :/sub", "restore :/a", "restore ':(top)sub'", "restore :!a", "restore ':(glob)a'", "restore \"$x\"", "restore \"$x\" sub", "restore", "restore --staged", "restore --staged .", "restore -p sub", "restore locked",
    "restore ~", "restore {base}/main/sub", "restore {base}/main", "restore {base}/main/a", "restore a sub docs", "checkout -- sub", "checkout -- a", "checkout -- none", "checkout --", "checkout HEAD -- sub", "checkout HEAD -- a", "checkout HEAD sub", "checkout HEAD a", "checkout sub HEAD", "checkout trunk", "checkout nobranch", "checkout sub", "checkout docs", "checkout docs sub", "checkout docs docs", "checkout -- docs", "checkout docs -- a", "checkout docs -- docs",
    "checkout -b sub", "checkout -B sub", "checkout -b sub trunk", "checkout --orphan sub", "checkout --orph sub", "checkout --orp sub", "checkout --or sub", "checkout -b sub -- sub", "checkout -q sub", "checkout --ours sub", "checkout -t sub", "checkout link", "checkout link-sub", "checkout -- link-sub", "checkout 'a*b'", "checkout '*.py'", "checkout -- '*.py'", "checkout '[x]'", "checkout -- '[y]'", "checkout \"$x\"", "checkout \"$x\" sub", "checkout \"$x\" -- sub",
    "checkout .", "checkout -- .", "checkout ..", "checkout :/sub", "checkout :!a", "checkout", "checkout -", "checkout -- {base}/main/sub", "checkout --detach", "checkout -p sub", "checkout --pathspec-from-file=a", "switch sub", "switch docs", "rm -r sub", "diff sub", "log -- sub",
]
WRITES = ["add a", "am", "am a", "apply a", "apply", "bisect", "bisect start", "checkout trunk", "checkout -- a", "checkout-index a", "cherry-pick HEAD", "clean", "clean -d", "commit -m x", "filter-branch", "merge x", "mv a b", "pull", "read-tree HEAD", "rebase", "reset", "restore a", "revert HEAD", "rm a", "sparse-checkout", "sparse-checkout set sub", "stash", "stash pop", "switch x", "update-index a"]
READS = ["stash list", "stash show", "stash show -p", "bisect log", "bisect view", "bisect visualize", "sparse-checkout list", "apply --stat a", "apply --stat --apply a", "apply --check a", "apply --numstat a", "apply --summary a", "apply --summary --apply", "apply --chec a", "am --show-current-patch", "am --show-current-patch=diff", "branch", "branch x", "tag -l", "tag x", "status", "log", "diff", "show", "fetch", "push --dry-run", "worktree list",
         *(f"{sub} {flag}" for sub, flag in itertools.product(("add", "clean", "mv", "rm", "commit", "merge", "pull", "apply", "stash", "rebase"), ("-n", "--dry-run", "-h", "--help", "-n a", "-nf a")))]
TO_MAIN = ["git -C {base}/main {}", "git -C ../../.. {}", "cd {base}/main && git {}", "cd {base}/main; git {}"]
# ways into a folder, for a few calls
INTO = [
    "git -C {base}/main/sub {}", "git -C '{base}/main' {}", "git -C {base} {}", "git -C {base}/other {}", "git -C {base}/above/proj {}", "git -C {base}/" + TREE + " {}", "git -C {base}/main/.claude/worktrees/pruned {}", "git -C {base}/none {}", "git -C {base}/main/locked {}", "git -C {base}/main/a {}", "git -C {base}/main/.claude/tmp/repo {}", "git -C {base}/main/.claude {}", "git -C \"$x\" {}", "git -C ~/../main {}", "git -C {base}/main -C sub {}", "git -C {base}/linked {}",
    "cd ../../.. && git {}", "cd {base}/main && ls && git {}", "cd {base}/main && ls; git {}", "cd {base}/main || git {}", "cd {base}/main & git {}", "cd {base}/main | git {}", "cd \"$x\" && git {}", "cd \"$x\"; git -C {base}/main {}", "cd {base}/none && git {}", "cd {base}/main/locked && git {}", "cd - && git {}", "cd && git {}", "cd {base}/main && cd - && git {}", "cd {base}/main && cd {base}/" + TREE + " && git {}", "cd {base}/main\ngit {}", "pushd {base}/main && git {}", "pushd {base}/main && popd && git {}",
    "(cd {base}/main && git {})", "(cd {base}/main); git {}", "(cd {base}/main; git {}); git {}", "if cd {base}/main; then git {}; fi", "for a in b; do cd {base}/main; git {}; done", "while cd {base}/main; do git {}; done", "! cd {base}/main; git {}", "{ cd {base}/main; git {}; }", "f() { cd {base}/main; git {}; }; f", "f() { git {}; }; f", "bash -c 'cd {base}/main && git {}'", "bash -c 'git -C {base}/main {}'", "sh -c 'git {}'", "cd {base}/main && bash -c 'git {}'", "env -C {base}/main git {}", "sudo -D {base}/main git {}", "eval cd x; git -C {base}/main {}",
    "cd {base}/main && env git {}", "cd {base}/main && command git {}", "env git -C {base}/main {}", "command git -C {base}/main {}", "xargs git -C {base}/main {}", "echo a | xargs git {}", "git init {base}/main && git -C {base}/main {}", "git clone a {base}/main; git -C {base}/main {}", "git -C {base}/main init; cd {base}/main && git {}", "git -C {base}/main {} && git -C {base}/main {}", "git switch -c n; git -C {base}/main {}", "cd sub && git switch -c n; git {}", "git --git-dir={base}/main/.git {}", "git --git-dir x {}", "git --work-tree={base}/main {}",
    "GIT_DIR={base}/main/.git git {}", "GIT_WORK_TREE=x git {}", "git --git-dir=$x {}", "git -c a.b=c -C {base}/main {}", "$(cd {base}/main && git {})", "true && cd {base}/main && git {}", "false || cd {base}/main && git {}", "time cd {base}/main && git {}", "cd {base}/main > out && git {}",
]
# repositories that the command makes itself, for an add or a restore
MADE = [
    "git init .claude/tmp/r && git -C .claude/tmp/r {}", "git init -q .claude/tmp/r; cd .claude/tmp/r && git {}", "git init && git {}", "git init sub && git -C sub {}", "git init .claude/tmp/r && git {}", "git init .claude/tmp/r && git -C .claude/tmp/other {}", "git init .claude/tmp/r && git -C .claude/tmp/r/deep {}", "git -C .claude/tmp init r && git -C .claude/tmp/r {}", "git -C .claude/tmp/r {} && git init .claude/tmp/r", "git init -b x .claude/tmp/r && git -C .claude/tmp/r {}", "git init --initial-branch x .claude/tmp/r && git -C .claude/tmp/r {}",
    "git clone url .claude/tmp/r && git -C .claude/tmp/r {}", "git clone --depth 1 url .claude/tmp/r && cd .claude/tmp/r && git {}", "git clone url && git {}", "cd .claude/tmp && git clone https://a.b/c/r.git && git -C r {}", "cd .claude/tmp && git clone a@b:r.git && cd r && git {}", "cd .claude/tmp && git clone a/r/ && cd r && git {}", "git clone && git {}", "mkdir -p .claude/tmp/n && cd .claude/tmp/n && git init && git {}", "mkdir -p .claude/tmp/n && cd .claude/tmp/n && git {}", "mkdir -p .claude/tmp/n && cd .claude/tmp/n && git init -q . && git {}",
    "mkdir n && cd n && git init && git {}", "mkdir n && cd n && git {}", "mkdir n; cd n; git {}", "cd n && git {}", "mkdir .claude/tmp/n; cd .claude/tmp/n; git init; git {}", "git init link-tmp/r && git -C link-tmp/r {}", "git init {base}/main/.claude/tmp/r && git -C {base}/main/.claude/tmp/r {}", "git init ../../tmp/r && git -C ../../tmp/r {}", "git init work/tmp/r && git -C work/tmp/r {}", "git init \"$x\" && git {}", "git init .claude/tmp && git -C .claude/tmp {}", "git -C .claude/tmp/repo init && git -C .claude/tmp/repo {}", "cd .claude/tmp/repo && git {}", "cd .claude/tmp && git {}",
]
TAKES = ["add .", "add -A", "add a", "add ..", "add :/", "stage --all", "restore sub", "checkout -- sub", "checkout docs", "commit -m x", "add -A a"]
ALIASES = {"aa": "add -A", "ad": "add", "rest": "restore", "cm": "commit -m x", "here": "!git add .", "intomain": "-C sub add .", "tomain": "!cd {base}/main && git merge x", "mainly": "!git -C {base}/main add a", "scr": "add .claude/tmp/x"}
ALIASED = ["aa", "aa a", "ad .", "ad a", "ad .claude/tmp/x", "rest sub", "rest a", "cm", "here", "here a", "intomain", "tomain", "mainly", "scr", "-C {base}/main ad a", "-C {base}/main cm", "-C .claude/tmp/repo aa", "-C .claude/tmp/repo here"]
BROKEN = ["exit 1", "exit 128", "exit 0", "absent", HANGS]
UNDER_BROKEN = ["commit -m x", "commit -am x", "add .", "add a", "add .claude/tmp/x", "restore sub", "checkout docs", "-C {base}/main add a", "-C {base}/main commit -m x", "-C sub merge x"]


def project(top: Path, scratch: str = SCRATCH) -> None:
    (top / scratch).mkdir(parents=True)
    (top / "sub").mkdir()
    for file in ("a", "sub/a"):
        (top / file).touch()
    (top / config.CONFIG_NAME).write_text(f'[env]\nscratch = "{scratch}"\n')
    git(top, "init", "-q", "-b", "trunk")
    git(top, "add", ".")
    git(top, "commit", "-qm", "base")


def lay_out(base: Path) -> None:
    """The folders of test_go_git_parity.py with more files in `main`, its worktree and `other`; `elsewhere`, a project with another
    scratch folder; a project for each of STAGED; and `tracked`, where a scratch file is in git and changed."""
    grow(base)
    git(base / "main", "branch", "docs")
    for alias, value in ALIASES.items():
        git(base / "main", "config", f"alias.{alias}", value.replace("{base}", str(base)))
    for top in (base / "main", base / TREE, base / "other"):
        for name in ("a*b", "[x]"):
            (top / name).touch()
        for name in ("docs", "locked", "sub", ".claude/tmp"):
            (top / name).mkdir(parents=True, exist_ok=True)
        (top / ".claude/tmp/x").touch()
        (top / "link-sub").symlink_to("sub")
        (top / "link-tmp").symlink_to(".claude/tmp")
        (top / "locked").chmod(0)
    (base / "linked").symlink_to("main")
    project(base / "main/.claude/tmp/repo")
    project(base / "elsewhere", ELSEWHERE)
    for name, file in {**STAGED, "tracked": "x"}.items():
        project(base / name)
        (base / name / SCRATCH / file).touch()
        git(base / name, "add", "-f", f"{SCRATCH}/{file}")
    git(base / "tracked", "commit", "-qm", "x")
    (base / "tracked" / SCRATCH / "x").write_text("x")


def written() -> Iterator[tuple[str, str, bool]]:
    """Where a command comes from, the command, and whether a linked worktree is asked about it too."""
    everything = [*SCRATCH_CALLS, *(f"add {files}".strip() for files in ADDS), *RESTORES, *ALIASED]
    for call in everything:
        yield "edge", f"git {call}", True
    for files in ADDS:
        yield "edge", f"git stage {files}", False
        yield "edge", f"git -C sub add {files}", False
    for call in RESTORES:
        yield "edge", f"git -C sub -C .. {call}", False
    for call in everything:
        yield "edge", f"cd sub; git {call}", False
    for around, call in itertools.product(MADE, TAKES):
        yield "made", around.replace("{}", call), False
    for at, around in enumerate(INTO):
        yield from (("surroundings", around.replace("{}", call), False) for call in everything[at % 29::29])
    yield "long", "git add . #" + "x" * 17_000, True


def corpus(base: Path) -> dict[Any, str]:
    """The distinct cases, each with the name of where it came from."""
    found: dict[Any, str] = {}
    turns = itertools.cycle(SESSIONS)

    def keep(kind: str, command: str, sessions: Any, broken: str = "", agents: tuple[bool, ...] = (False, True)) -> None:
        command = command.replace("{base}", str(base))
        if re.search("[\0\ud800-\udfff]", command):
            return
        for name, subagent in itertools.product(sessions, agents):
            found.setdefault(Case(command, str(base / name), subagent, broken, ELSEWHERE if name == "elsewhere" else SCRATCH), kind)

    texts = []
    for kind, command, everywhere in written():
        if everywhere:  # the main session is refused less: the other folders are for a subagent only
            keep(kind, command, [TREE])
        keep(kind, command, [next(turns)], agents=(True,) if everywhere else (False, True))
        if len(command) < 1_000:
            texts.append(command)
    for call in (*WRITES, *READS):
        for way in TO_MAIN:
            keep("main checkout", way.replace("{}", call), [TREE])
    for at, way in enumerate(INTO):
        for call in (*WRITES, *READS)[at % 13::13]:
            keep("main checkout", way.replace("{}", call), [TREE])
    for call in COMMITS:
        keep("staged", f"git {call}", [*STAGED, "tracked"] if call.startswith("commit") else ["space"])
        keep("staged", f"cd {{base}}/space && git {call}", ["main", TREE])
        keep("staged", f"git -C {{base}}/tracked {call}", ["main"])
    for command in itertools.islice(mutations(texts, random.Random(20270102)), MUTATIONS):
        keep("mutation", command, [next(turns)])
    for call, broken in itertools.product(UNDER_BROKEN, BROKEN):
        keep("broken git", f"git {call}", SESSIONS[:2], broken)
    return found


WIDE = r"destructive-git: `git (add|stage) .*` adds everything|destructive-git: `git (restore|checkout)` of `.*` discards every change"
MAIN = r"destructive-git: `[^`]*` is in the main checkout, but you work in the worktree"
UNSURE = r"destructive-git: git does not answer, so `git [^`]*` in `[^`]*` may change the main checkout of this one\."
SWITCHED = r"(?s)\bgit\b.*\b(switch|checkout)\b.*\bgit\b"  # a call after one that may move a branch
# The accepted differences, as in test_go_git_parity.py: why, a case that still shows it, and whether two answers differ so. Go
# refuses in each, but for the one that test_go_git_parity.py has too: there Python refuses every call since no git works.
KNOWN: list[tuple[str, Case, Callable[[Case, str, bool], object]]] = [
    ("Python takes a pruned worktree, whose .git a working git cannot read, for the main checkout", Case("git -C {base}/main add a", "{base}/main/.claude/worktrees/pruned", True),
     lambda case, ours, refused: in_pruned(case, ours)),
    ("git cannot start in a folder that nobody may enter, so Go cannot ask it", Case("git -C {base}/main/locked commit -m x", "{base}/main", False),
     lambda case, ours, refused: not refused and re.search(r"(-C|cd)'? \S*/main/locked\b", case.command) and (ours == FAILED_CALL or "could not read what `git" in ours)),
    ("after `git switch` Python refuses a write into the main checkout by the path rule, and Go by this one", Case("git switch -c n; git -C {base}/main restore a", "{base}/main/.claude/worktrees/w", False),
     lambda case, ours, refused: refused and re.search(SWITCHED, case.command) and re.match(MAIN, ours)),
    ("after `git switch` Go judges a wide call in each place where it may run", Case("cd sub; git checkout -- a; git restore docs", "{base}/main/.claude/worktrees/w", False),
     lambda case, ours, refused: not refused and re.search(SWITCHED, case.command) and re.match(WIDE, ours)),
    ("Python takes a git that hangs or is not there for one with nothing staged", Case("git commit -m x", "{base}/main", False, "absent"),
     lambda case, ours, refused: case.git in ("absent", HANGS) and ours == FAILED_CALL),
    ("Python takes a session for the main one when git fails", Case("git add .", "{base}/main", False, "exit 1"),
     lambda case, ours, refused: case.git and (re.match(WIDE, ours) or re.match(UNSURE, ours))),
    ("Python refuses every call when git fails so, and Go names the scratch file", Case("git add .claude/tmp/x", "{base}/main", False, "exit 128"),
     lambda case, ours, refused: refused and case.git in ("exit 0", "exit 128") and ".claude/tmp/x` is in the scratch directory" in ours),
    ("Go knows git's common subcommands without git, where Python asks a git that fails and refuses", Case("git add a", "{base}/main", False, "exit 128"),
     lambda case, ours, refused: refused and case.git in ("exit 0", "exit 128") and ours == "" and
     (case.command in ("git add a", "git commit -m x", "git commit -am x") or case.cwd.endswith("/main") and re.fullmatch(r"git -C \S*/main (add a|commit -m x)", case.command) or case.git == "exit 0" and case.command == "git checkout docs")),
]


def compare(work: Path) -> None:
    with TemporaryDirectory(prefix="nonslop-git-files-") as base:  # not in work: the session in `above` is in no repository
        compare_in(Path(base).resolve(), work / "gitdump", lay_out, corpus, KNOWN, (MIN_COMMANDS, MIN_REFUSED))


if __name__ == "__main__":
    sys.exit(run("go-git-files-", compare, lambda: (len(PASSED), len(FAILED))))
