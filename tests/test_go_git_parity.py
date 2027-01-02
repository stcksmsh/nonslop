"""Whether the Go guard refuses a command for what a git call in it shows, and the whole reason, against the Python one
(`git_reason`, `alias_reason`, `isolated_reason` and `git_config_env` of guard.py), for a corpus that is the same on every
run. What an alias stands for is judged by every rule on git, files and secrets, so these are compared too. The rules on
pushes, lost branches and history, which Go does not have, are switched off in the Python guard. Each command is asked
for the main session and for a subagent. The corpus leaves out NUL bytes and broken characters. No command of it is run:
git is only asked about the config of made-up repositories.
"""
import itertools
import os
import random
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, NamedTuple
from unittest import mock

import guard_diff
import test_go_bash_secret_parity as secret
import test_go_walk_parity as walk
from harness import ROOT, run
from test_go_attribution_parity import mutations
from test_go_bash_secret_parity import USED, timed
from test_go_path_parity import git
from test_go_polling_parity import ask, count_differences
from test_go_removal_parity import config, guard, root_of
from test_go_shell_parity import FAILED, PASSED, check, encoded
from test_go_walk_parity import decoded, spent

SOURCES = ("test_hooks.py", "test_hooks_guard.py", "test_guard_push.py", "test_shell_reader.py")
MUTATIONS = 800
MIN_COMMANDS = 5_000
MIN_REFUSED = 2_000
MAX_CPU = 30  # seconds, of this test and the programs it starts
SCRATCH = ".claude/tmp"
FAILED_CALL = "the command is not read, or the rule crashes"  # so the call is refused
SESSIONS = ("main", "main/.claude/worktrees/w", "main/sub", "above", "above/proj", "main/.claude/worktrees/w/sub", "outside", "other", "main/.claude/worktrees/pruned")  # every edge in the first five
PENDING = ("merge_reason", "merged_pr", "gh_api_reason", "push_reason", "branch_loss_reason", "history_reason")


class Case(NamedTuple):
    command: str
    cwd: str
    subagent: bool
    git: str = ""  # the shell line that stands in for git, "absent" for none
    scratch: str = SCRATCH


ALIASES = {
    "st": "status", "x": "reset --hard", "xs": "!git reset --hard", "r": "reset", "rs": "!git reset", "cfg": "config", "say": "!echo", "p": "push", "ps": "!git push origin trunk", "q": "'log", "qs": "!echo 'a", "two": "x", "three": "two", "log": "reset --hard",
    "force": "add -f", "n1": "st", "n2": "n1", "n3": "n2", "n4": "n3", "n5": "n4", "m1": "stash", "m2": "m1", "m3": "m2", "m4": "m3", "loop": "loop", "ping": "pong", "pong": "ping", "quoted": 'log --grep "reset --hard"', "blank": "", "self": "!echo hi; git x", "cdx": "!cd sub && git x",
    "w": "!touch .claude/tmp/nonslop/a", "env": "!cat .env", "envs": "!cat", "del": "!rm -r link/x", "tree": "worktree remove --force", "hooks": "config core.hooksPath x", "sendp": "send-pack", "rh": "remote set-head", "both": "!git log; git stash", "find": "!find . -name", "opt": "-c core.hooksPath=x log",
    "sw": "switch --discard-changes", "co": "checkout", "cl": "clean -fd", "dash-ed": "stash pop", "esc": r"log\ a", "sub.name": "stash", "b64": "!f() { git reset --hard; }; f", "comment": "log # reset --hard", "push2": "subtree push", "args": '!sh -c "git $1" -',
}
OPTIONS = ["", "-C sub ", "-C none ", "-C {base}/other ", "-C .. ", "-C sub -C .. ", "-c a.b=c ", "-c core.hooksPath=x ", "-c CORE.HOOKSPATH= ", "-ccore.hookspath=x ", "-c alias.p=push ", "-c Alias.x=y ", "-c include.path=x ", "-c includeIf.gitdir:a.path=x ", "--config-env=core.hooksPath=X ",
           "--config-env core.hooksPath=X ", "--config-env=alias.p=X ", "--config-env alias.p=X ", "--config-env ", "--git-dir=x ", "--git-dir x ", "--work-tree . ", "-p ", "--no-pager ", "-c ", "-C ", "--exec-path=a "]
CALLS = [
    "", "status", "diff", "commit -m x", "commit -m 'reset --hard'", "config core.hooksPath x", "config CORE.HOOKSPATH x", "config --unset core.hooksPath", "config --unset-all core.hooksPath", "config --uns core.hooksPath", "config --un core.hooksPath", "config --u core.hooksPath", "config --get core.hooksPath", "config --get core.hooksPath x",
    "config core.hooksPath", "config --global core.hooksPath x", "config --global core.hooksPath", "config set core.hooksPath x", "config get core.hooksPath", "config unset core.hooksPath", "config unset", "config --remove-section core", "config --remove-section Core", "config --remove-section user", "config --remo core", "config --rem core", "config --re core",
    "config --rename-section core x", "config --ren core x", "config remove-section core", "config rename-section core x", "config --edit", "config -e", "config --list", "config", "config -f a --unset core.hooksPath", "config --file a --unset core.hooksPath", "config --type bool --unset core.hooksPath", "config core.hooksPath core.hooksPath", "config a.b core.hooksPath",
    "config core.hooksPathx y", "config alias.z push", "send-pack origin a", "http-push origin a", "subtree push -P a origin trunk", "subtree push -P a origin refs/heads/trunk", "subtree push -P a origin b", "subtree push", "subtree split push", "subtree pull a push", "subtree", "push --dry-run", "remote set-head origin -a", "remote -v set-head origin trunk", "remote add set-head a", "remote",
    "symbolic-ref refs/remotes/origin/HEAD x", "symbolic-ref refs/remotes/origin/HEAD", "symbolic-ref -d refs/remotes/origin/HEAD", "symbolic-ref HEAD refs/heads/x", "add -f a", "add --force a", "add -vf a", "add a -f", "add -- -f", "add a", "add --forc a", "add -A", "reset --hard", "reset --har", "reset HEAD --hard", "reset --merge", "reset --mer a", "reset --me a", "reset --keep a", "reset --soft a", "reset",
    "clean -f", "clean -fd", "clean -n", "clean -fn", "clean --force", "clean --forc", "clean", "clean -xdf a", "clean -f --dry-run", "stash", "stash list", "stash show -p", "stash pop", "stash -u", "stash -- list", "stash push -m list", "checkout .", "checkout -- .", "checkout :/", "checkout '*'", "checkout *", "checkout -f", "checkout --force a", "checkout --for a", "checkout --fo a", "checkout -b f", "checkout -bf", "checkout -B . a", "checkout a", "checkout ./",
    "restore .", "restore :/", "restore --staged .", "restore a", "restore -- '*'", "restore --force a", "restore -f a", "switch -f a", "switch --force a", "switch --discard-changes a", "switch --dis a", "switch --di a", "switch -c f", "switch -cf", "switch -C . -f", "switch .", "switch a",
    "worktree remove .claude/worktrees/w", "worktree list", "whatchanged", "hook run a", "nosuch", "1a", "a_b", "a.", "é", "\"$X\"", "$(a)", "{a,b}", "-h", "--version", "X", "x HEAD", "r --hard", "rs --hard", "rs 'a b' --hard", "r --soft", "cfg core.hooksPath x", "say reset --hard", "envs .env", "tree .claude/worktrees/w", "co .", "co a", "rh origin -a", "push2 -P a origin trunk", "push2 -P a origin b",
    "args 'reset --hard'", "find '*.c' -delete", "say \"it's\" a", *ALIASES,
]
AROUND = ["{}", "env {}", "env A=b {}", "command {}", "sudo {}", "timeout 5 {}", "echo a | xargs {}", "({})", "for a in b; do {}; done", "if true; then {}; fi", "ls && {}", "{}; ls", "{} | cat", "{} > out", "echo {}", "cd sub; {}", "cd sub && {}", "cd none; {}", "cd \"$D\"; {}", "cd {{base}}/other; {}", "cd .claude/worktrees/w; {}", "git config a.b c; {}", "git config alias.x push; {}", "{}; git config --get a.b", "git x; {}",
          "GIT_CONFIG_COUNT=1 {}", "GIT_CONFIG_GLOBAL=a {}", "env GIT_CONFIG_COUNT=1 {}", "GIT_DIR=a {}", "export GIT_CONFIG_COUNT=1; {}", "export GIT_'CONFIG'_COUNT=1; {}", "export GIT_\"CONF\"IG_COUNT=1; {}", "export GIT_CON\\FIG_COUNT=1; {}", "printf -v GIT_CONFIG_COUNT 1; {}", "printf  -v GIT_CONFIG_COUNT 1; {}", "printf a GIT_CONFIG_COUNT; {}",
          "read GIT_CONFIG_COUNT; {}", "declare -x GIT_CONFIG_COUNT=1; {}", "typeset -x GIT_CONFIG_COUNT=1; {}", "echo GIT_CONFIG_COUNT; {}", "GIT_CONFIG_COUNT=1; {}", "GIT_CONFIG_COUNT=1 ls; {}", "{} # GIT_CONFIG", "{} && export GIT_CONFIG=a", "bash <<E\n{}\nE", "cat <<E\n$({})\nE", "cat .env; {}", "{}; cat .env", "$({})", "! {}", "time {}", "{} &", "while read GIT_CONFIG_X; do {}; done"]
STARTS = ["git ", "/usr/bin/git ", "\\git ", "'git' ", "git  "]
# A git that cannot tell. Python takes all but the second and the third of them for one that knows no such alias.
HANGS = "exec /bin/sleep 60"
BROKEN = ["exit 1", "exit 128", "exit 0", "absent", HANGS]
DISCARDS = ["reset --hard", "reset --merge", "clean -fd", "stash", "stash pop", "checkout .", "checkout -f", "restore .", "switch -f a", "switch --discard-changes a"]
DISCARDED = "discards (work|every change|uncommitted changes)|deletes untracked files|the stash is shared"


def grow(base: Path) -> None:
    """`main`, a repository with an origin, a linked worktree and aliases; `above`, a folder in no project with the project `proj`;
    `outside`, a folder with a config in no repository; `other`, a repository where the names of `main` stand for other things;
    and `pruned`, a worktree that `main` no longer knows, so that git cannot read its .git."""
    (base / "home").mkdir()
    (base / "home" / ".gitconfig").write_text('[user]\n\tname = t\n\temail = t@t\n[alias]\n\tg = reset --hard\n\tsay = stash\n')
    for name in ("main", "above/proj", "other", "outside"):
        for folder in ("sub", ".claude/tmp"):
            (base / name / folder).mkdir(parents=True)
        for file in ("a", "sub/a", ".env.example", config.CONFIG_NAME):
            (base / name / file).touch()
        (base / name / "link").symlink_to(base / "home")
        if name != "outside":
            git(base / name, "init", "-q", "-b", "trunk")
            (base / name / ".gitignore").write_text(".claude\n")
            git(base / name, "add", ".")
            git(base / name, "commit", "-qm", "base")
            git(base / name, "update-ref", "refs/remotes/origin/trunk", "HEAD")
            git(base / name, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    for name in ("main", "above/proj"):
        for alias, value in ALIASES.items():
            git(base / name, "config", f"alias.{alias}", value)
    git(base / "other", "config", "alias.st", "stash")
    for name in ("w", "pruned"):
        git(base / "main", "worktree", "add", "-q", "-b", name, f".claude/worktrees/{name}")
    shutil.rmtree(base / "main/.git/worktrees/pruned")


def written() -> Iterator[tuple[str, str, bool]]:
    """Where a command comes from, the command, and whether it is asked in every session."""
    for call in CALLS:
        yield "edge", "git " + call, True
    # each of these with a part of the calls, and the next one with the calls after them
    for at, option in enumerate(OPTIONS):
        yield from (("option", f"git {option}{call}", False) for call in CALLS[at % 5::5])
    for at, around in enumerate(AROUND):
        yield from (("surroundings", around.replace("{}", "git " + call).replace("{{base}}", "{base}"), False) for call in CALLS[at % 5::5])
    for at, start in enumerate(STARTS):
        yield from (("start", start + call, False) for call in CALLS[at % 4::4])
    for first, second in itertools.product(CALLS[3::13], CALLS[5::11]):
        yield "pair", f"git {first}; git {second}", False
    for text in ("", " ", "'", "git 'a", "git", "git reset --hard #" + "x" * 17_000, "cd sub; git x #" + "x" * 17_000, "git log; " * 200 + "git x"):
        yield "edge", text, True
    with mock.patch.object(walk, "SOURCES", SOURCES):
        for text in walk.literals():
            if "git" in text.lower():  # the rules on other commands have tests of their own
                yield "literal", text, False


def corpus(base: Path) -> dict[Any, str]:
    """The distinct cases, each with the name of where it came from."""
    found: dict[Any, str] = {}
    turns = itertools.cycle(str(base / name) for name in SESSIONS)

    def keep(kind: str, command: str, everywhere: bool) -> None:
        if len(command) <= 20_000 and not re.search("[\0\ud800-\udfff]", command):
            cwds = [str(base / name) for name in SESSIONS[:5]] if everywhere else [next(turns)]
            for cwd, subagent in itertools.product(cwds, (False, True)):
                found.setdefault(Case(command.replace("{base}", str(base)), cwd, subagent), kind)

    texts = []
    for kind, command, everywhere in written():
        keep(kind, command, everywhere)
        if "git" in command and len(command) < 1_000:
            texts.append(command)
    for command in itertools.islice(mutations(texts, random.Random(20270112)), MUTATIONS):
        keep("mutation", command, False)
    commands = ("git log", "git p", "git nosuch a", "git -C none p", "git subtree push origin main", "git whatchanged", "export GIT_CONFIG_COUNT=1; git log", "git config a.b c; git p", *(f"git {call}" for call in DISCARDS))
    for command, name, broken, subagent in itertools.product(commands, SESSIONS[:2], BROKEN, (False, True)):
        found[Case(command, str(base / name), subagent, broken)] = "broken git"
    return found


def python_answer(case: Case) -> str:
    """What `bash_verdict` makes of the command: a reason, "" for none, or FAILED_CALL."""
    judge = guard.Guard({"cwd": case.cwd, "agent_id": "a" if case.subagent else ""}, {"env": {"scratch": case.scratch}}, root_of(case.cwd))
    judge.deadline = time.monotonic() + 60
    try:
        hit = judge.bash_verdict(case.command)
    except (guard.SH.OutOfTime, *guard.INTERNAL_ERRORS):
        return FAILED_CALL
    return f"{hit[0]}: {hit[1]}" if hit else ""


def without_gh_alias(judge: Callable) -> Callable:
    """`Guard.judge` without its rule on gh aliases, which Go does not have."""
    def judged(self: object, simple: Any) -> tuple[str, str] | None:
        if simple.prog == "gh" and simple.argv[1:2] == ["alias"]:
            simple = guard.SH.Simple(argv=["gh", "x", *simple.argv[2:]], env=simple.env, writes=simple.writes, reads=simple.reads)
        return judge(self, simple)
    return judged


def python_answers(cases: list[Any]) -> list[Any]:
    """The Python guard without the rules that Go does not have, and without its advice to run git with -C."""
    nothing = dict.fromkeys(PENDING, lambda *_: None)
    with (mock.patch.multiple(guard.Guard, **nothing, judge=without_gh_alias(guard.Guard.judge), hint=lambda *_: ""),
          mock.patch.multiple(guard, slice_subcommand=lambda _: None, hidden_nonslop=lambda *_: None),
          mock.patch.object(secret, "python_answer", python_answer)):
        return list(secret.python_answers(cases).values())


def go_answers(binary: Path, cases: list[Case]) -> list[str]:
    answers = ask(binary, [{"command": encoded(case.command), "cwd": case.cwd, "root": str(root_of(case.cwd)), "scratch": case.scratch, "subagent": case.subagent, "hangs": case.git == HANGS} for case in cases])
    return [FAILED_CALL if answer["failed"] else f"{answer['rule']}: {decoded(answer['reason'])}" if answer["rule"] else "" for answer in answers]


def both(binary: Path, cases: list[Case]) -> tuple[list[str], list[str]]:
    """Python's answers and Go's to cases that all have the same git."""
    path, folder = os.environ["PATH"], binary.with_name("bin")
    if broken := cases[0].git:
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        if broken != "absent":
            (folder / "git").write_text(f"#!/bin/sh\n{broken}\n")
            (folder / "git").chmod(0o755)
        path = str(folder)
    guard.git_builtins.cache_clear()
    root_of.cache_clear()
    with mock.patch.dict(os.environ, PATH=path), mock.patch.object(config, "_GIT_DEADLINE", []):
        if broken == HANGS:
            config.git_deadline(0.25)
        return timed("Python", python_answers, cases), timed("Go", go_answers, binary, cases)


def in_pruned(case: Case, ours: str) -> bool:
    """Whether Go refuses because git cannot read the .git of the session: a discarding call of the main session, or a write
    that may go to the main checkout."""
    told = re.match(r"destructive-git: (?:`git [^`]*` is an alias for `[^`]*`: )*git cannot read `([^`]*)/\.git` \(the repository may have pruned this worktree\), "
                    r"so (?:(whose work `git [^`]*` would take or discard here cannot be told\.)|`git [^`]*` in `[^`]*` may change the main checkout of this one\.)", ours)
    return not case.git and case.cwd.endswith("/pruned") and told is not None and told[1] == case.cwd and not (told[2] and case.subagent)


# The accepted differences: why, a case that still shows it, and whether two answers differ so, from the case, Go's answer
# and whether Python refuses. In the first three Go refuses what Python allows, and in the last one also what Python refuses by
# a later rule. In the fourth Python refuses every git call since no git works, and Go allows one that discards nothing. In the
# two after it both refuse.
KNOWN: list[tuple[str, Case, Callable[[Case, str, bool], object]]] = [
    ("Python takes a git that fails with 1, or that is not there, for one that knows no such alias", Case("git p", "{base}/main", False, "exit 1"),
     lambda case, ours, refused: not refused and case.git in ("exit 1", "absent", HANGS) and "could not read what `git" in ours),
    ("Python takes a session for the main one when git fails so, and Go refuses to discard what may be another's work", Case("git stash", "{base}/main/.claude/worktrees/w", False, "exit 1"),
     lambda case, ours, refused: not refused and case.git in ("exit 1", "absent", HANGS) and case.command[4:] in DISCARDS and (re.search(DISCARDED, ours) or case.git == HANGS and ours == FAILED_CALL)),
    ("only ASCII letters, digits and _ make a longer word of one that sets a variable", Case("export\u0661 GIT_CONFIG=a; git log", "{base}/main", True),
     lambda case, ours, refused: not refused and "GIT_CONFIG_* variables can make" in ours and re.search(r"[^\W\0-\x7f](export|read|declare|env|printf)|(export|read|declare|env|-v)[^\W\0-\x7f]", re.sub(r"['\"\\]", "", case.command))),
    ("Go knows git's common subcommands without git, where Python asks a git that fails and refuses", Case("git log", "{base}/main", False, "exit 128"),
     lambda case, ours, refused: refused and case.git and ours == "" and (case.command == "git log" or case.command == "export GIT_CONFIG_COUNT=1; git log" and not case.subagent)),
    ("the same, and Go refuses for what the call itself shows", Case("git stash", "{base}/main/.claude/worktrees/w", False, "exit 128"),
     lambda case, ours, refused: refused and case.git in ("exit 128", "exit 0") and (case.command[4:] in DISCARDS and re.search(DISCARDED, ours) or case.command.endswith("; git p") and "could not read what `git p`" in ours)),
    ("what Go asks a git that hangs is refused as not checked", Case("git subtree push origin main", "{base}/main", False, HANGS),
     lambda case, ours, refused: refused and case.git == HANGS and ours == FAILED_CALL),
    ("Python takes a pruned worktree, whose .git a working git cannot read, for the main checkout", Case("git stash", "{base}/main/.claude/worktrees/pruned", False),
     lambda case, ours, refused: in_pruned(case, ours)),
]


def compare(work: Path) -> None:
    with TemporaryDirectory(prefix="nonslop-git-") as base:  # not in work: the session in `above` is in no repository
        compare_in(Path(base).resolve(), work / "gitdump", grow, corpus, KNOWN, (MIN_COMMANDS, MIN_REFUSED))
    asker = Case("export GIT_CONFIG_COUNT=1; git log", "", True, "exit 128")
    check("Go may allow a changed config to the main session only", not any(same(asker, "", True) for _, _, same in KNOWN))


def compare_in(base: Path, binary: Path, lay_out: Callable, corpus_of: Callable, known: list, least: tuple[int, int]) -> None:
    """The comparison of this test and of test_go_git_files_parity.py, each with folders, cases and accepted differences of its own."""
    go = shutil.which("go") or "/usr/local/go/bin/go"  # without one this test fails: it must never pass without comparing
    subprocess.run([go, "build", "-buildvcs=false", "-o", str(binary), "./cmd/gitdump"], cwd=ROOT, check=True, timeout=300)
    built = spent()
    os.environ.update(GIT_CEILING_DIRECTORIES=str(base.parent), HOME=str(base / "home"), CDPATH="", GIT_CONFIG_GLOBAL=str(base / "home" / ".gitconfig"), GIT_CONFIG_NOSYSTEM="1", GOGC="400")  # a quarter less CPU time for Go
    os.environ.pop("XDG_CONFIG_HOME", None)
    lay_out(base)

    cases = corpus_of(base)
    asked = [case for case in cases if not case.git]
    python, go = both(binary, asked)
    times = dict(USED)
    for broken in BROKEN:
        asked += (now := [case for case in cases if case.git == broken])
        for answers, more in zip((python, go), both(binary, now)):
            answers += more
    accepted, different = count_differences(cases, list(zip(asked, map(bool, python), strict=True)), go, python, known, "refused by Python")
    commands, refused = len({case.command for case in cases}), sum(map(bool, python))
    print(f"{len(cases)} cases of {commands} commands, {refused} refused by Python, {accepted} accepted differences, {different} others: {dict(Counter(cases.values()))}")
    check("the corpus is large enough", commands >= least[0] and refused >= least[1], (commands, refused))
    check("the two guards agree", different == 0, f"{different} differences")
    missed = [reason for reason in python if reason.startswith("destructive-git: ") and not guard_diff.PORTED.match(reason.replace("destructive-git", "nonslop", 1))]
    check("guard_diff.py knows every refusal that Go has", not missed, missed[:3])
    for why, case, same in known:
        case = case._replace(command=case.command.replace("{base}", str(base)), cwd=case.cwd.replace("{base}", str(base)))
        [theirs], [ours] = both(binary, [case])
        check(f"still a difference: {why}", ours != theirs and bool(same(case, ours, bool(theirs))), (case, ours, theirs))
    used = spent() - built
    check(f"at most {MAX_CPU} s of CPU time", used <= MAX_CPU, f"{used:.0f} s")
    print(f"{used:.1f} s of CPU time: {times['Python']:.1f} for Python, {times['Go']:.1f} for Go")


if __name__ == "__main__":
    sys.exit(run("go-git-", compare, lambda: (len(PASSED), len(FAILED))))
