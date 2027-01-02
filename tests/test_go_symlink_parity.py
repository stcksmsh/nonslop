"""Whether the Go guard refuses a command because a deletion may follow a symlink, or because it makes one in the scratch
folder, and the whole reason, against the Python one (`symlink_reason` of guard.py), for a corpus that is the same on every
run. Commands run in made-up projects that differ in where they hold a link. Both sides find the project as the guard does.
Only the lists of more than 200,000 entries are not compared here but tested in symlink_test.go. The corpus leaves out NUL
bytes and broken characters. No command of the corpus is run, and nothing is written to a path that one names.
"""
import ast
import importlib
import itertools
import os
import random
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple
from unittest import mock

from harness import PLUGIN, ROOT, run
from test_go_attribution_parity import mutations
from test_go_path_parity import git
from test_go_polling_parity import ask
from test_go_shell_parity import FAILED, PASSED, check, encoded
from test_go_walk_parity import decoded, spent

sys.path.insert(0, str(PLUGIN / "scripts"))
guard = importlib.import_module("guard")
config = importlib.import_module("nonslop_config")

SOURCES = ("test_hooks_guard.py", "test_guard_writes.py", "test_scratch.py")
MUTATIONS = 2_000
MIN_COMMANDS = 5_000
MIN_REFUSED = 2_000
MAX_CPU = 30  # seconds, of this test and the programs it starts
SCRATCH = ".claude/tmp"


class Case(NamedTuple):
    command: str
    cwd: str
    scratch: str


class Answer(NamedTuple):
    failed: bool  # the command is not read, or the rule crashes: the call is refused
    reason: str = ""


# The links of each project and what they point at. {base} is the folder with all projects.
PROJECTS = {
    "none": {},
    "one": {"link": "{base}/out"},
    "deep": {"dir/link": "../dir/sub"},
    "inscratch": {SCRATCH + "/link": "{base}/out"},
    "intree": {".claude/worktrees/x/link": "{base}/out"},
    "inmodules": {"node_modules/pkg/link": "{base}/out", "dir/.venv/link": "{base}/out", "venv/link": "{base}/out"},
    "nested": {"node_modules/pkg/node_modules/q/link": "{base}/out"},
    "ingit": {".git/link": "{base}/out"},
    "dangling": {"link": "{base}/nowhere"},
    "loop": {"link": "link"},
    "closed": {"closed/link": "{base}/out"},  # a folder that cannot be read
}
DELETIONS = [
    "rm {}", "rm -r {}", "rm -rf -- {}", "rm -r a {}", "rm -r {} a", "rm", "rmdir {}", "unlink {}", "mv {} a", "mv a {}", "mv -t dir {}", "mv -t {} a", "mv --target-directory=dir {}", "mv -- {} a", "find {} -delete", "find -L {} -delete", "find -H {} -delete",
    "find {} -follow -delete", "find -P {} -delete", "find {} -exec rm {{}} +", "find {} -exec grep a {{}} +", "find {} -L", "find {} -type f", "rm -r {}; ls", "ls; rm -r {}", "(rm -r {})", "bash -c 'rm -r {}'", "for w in {}; do rm -r $w; done",
    "for w in a b; do rm -r {}; done", "D={}; rm -r \"$D\"", "ls {} | xargs rm -r", "rm -r $(ls {})", "rm -r {}/$(ls)", "echo rm {}", "sudo rm -r {}", "git rm {}", "rm -r {} >a", "$(rm -r {})", "bash <<E\nrm -r {}\nE",
    "rsync -a --delete a/ {}", "rsync -a --delete {} a", "rsync -a a/ {}", "rsync -a --delete {}", "rsync --delete", "rsync -a --delete a b {}", "rsync -aL --delete a/ {}", "rsync -aK --delete a/ {}", "rsync -a --del a/ {}", "rsync -a --delete-after a/ {}",
    "rsync -a --deletes a/ {}", "rsync --copy-links --delete a/ {}", "rsync --copy-unsafe-links --delete a/ {}", "rsync --keep-dirlinks --delete a/ {}", "rsync -L a/ {}", "rsync -e L --delete a/ {}", "rsync -a --delete a/ {}/", "rsync -a --delete -f K a/ {}",
]
LINKS = [
    "ln -s a {}", "ln -s a b {}", "ln -sf a {}", "ln -s {}", "ln -s", "ln a {}", "ln -t {} -s a", "ln -st {} a", "ln -s --target-directory={} a", "ln -s --target-directory {} a", "ln -S s a {}", "ln -S s -s a {}", "ln --suffix s a {}", "ln --symbolic a {}",
    "ln --sym a {}", "ln --sy a {}", "ln --s a {}", "cp -s a {}", "cp --symbolic-link a {}", "cp --sym a {}", "cp -rs a {}", "cp -r a {}", "cp -s -t {} a", "cp -s {}", "cp -S s a {}", "ln -s a {}/b", "ln -sr a {} && ls", "(cd {} && ln -s a)", "cd {}; ln -s a",
    "cd {}; ln -s a b", "cd {}; cp -s /a .", "link a {}", "ln -s {} a", "bash -c 'ln -s a {}'", "ln -s -- a {}",
]
PATHS = [
    "link", "link/", "link/.", "link//", "link/sub", "link/sub/", "link/..", "link/../a", "./link", "dir", "dir/", "dir/link", "dir/link/", "dir/link/x", "dir/../link/x", "dir/sub", "dir/*", "dir/*/.", "dir/./link/x", "dir/*/x", "dir/sub/*", "dir/.*", "dir/.[!.]*", "dir/{a,b}", "dir/{a,.b}", "dir/$D",
    "dir/$D/x", "dir/../*", "dir/*/../x", "dir/[a].c", "dir/a.[ch]", "dir/a?", "link/*", "link/$D", "*", "*/", "./*", "../*", "../none/link*", ".*", "*.o", "\"$D\"", "\"$D\"/x", "$D/link", "$(pwd)", "$(pwd)/x", "`pwd`/x", "a$(b)", "'$D'", "'*'", "{a,b}", "{a,b}/x", "{a,/b}",
    "~", "~/x", "~/link", "~/link/x", "~/*", "~other/x", "~other/*", "/", "/*", "/etc/x", "/{{base}}/none/link/x", "//{{base}}/none/link/x", "{{base}}/one/link", "{{base}}/one/link/x", "{{base}}/one/link/*", "{{base}}/one/../one/link/x", "{{base}}/one/*", "{{base}}/{one,none}/x", "{{base}}/out/*", "{{base}}/linked/x", "{{base}}/linked/link/x",
    "{{base}}/outlink/x", "{{base}}/*", "{{base}}/intree/.claude/worktrees/x/link/x", "{{base}}/intree/.claude/worktrees/x/*", ".claude", ".claude/*", ".claude/tmp", ".claude/tmp/", ".claude/tmp/x", ".claude/tmp/*", ".claude/tmp/link", ".claude/tmp/link/x", ".claude/tmp/../tmp/x", ".claude/tmp/../x", ".claude/tmpx", ".claude/t*", "{{base}}/toscratch/x", "{{base}}/linked/.claude/tmp/x",
    ".claude/worktrees/*", ".claude/worktrees/x/*", ".claude/worktrees/x/link/x", "node_modules", "node_modules/*", "node_modules/pkg/*", "node_modules/pkg/link/x", "dir/.venv/*", "closed/*", "closed/link/x", ".git/*", ".git/link/x", "none", "none/x", "a/x", ".", "./", "..", "../", "", "''", "-", "-x", "a b", "é/*", "x" * 300, "x/" * 9 + "*",
]
MOVES = ["cd link", "cd link/sub", "cd dir/link", "cd \"$D\"", "cd *", "cd -", "cd ../link", "cd dir", "cd ..", "cd", "cd ~", "cd none", "pushd link", "pushd $D", "cd $(pwd)", "cd \"$(git rev-parse --show-toplevel)\"", "cd \"\"", "cd -P link", "cd -- $D", "cd dir $D", "cd .claude/tmp", "cd .claude/tmp/link",
         "cd {base}/one/link", "cd {base}/linked", "cd {base}/outlink", "cd {base}/out", "cd {a,b}", "cd ~other", "cd {base}/one && cd link", "builtin cd $D", "popd", "D=dir; cd $D"]
MOVED = ["rm -r x", "rm -r *", "rm -r link/x", "rm {base}/none/a", "rm -r \"$D\"", "mv x y", "find . -delete", "rsync -a --delete a/ b", "ln -s a", "ln -s a b", "ls"]
CHAINS = ["{m} && {r}", "{m}; {r}", "{m} || {r}", "({m}); {r}", "({m}; {r})", "{r}; {m}", "bash -c '{m}; {r}'", "{m} && true && {r}", "for d in a b; do {m}; {r}; done", "while {r}; do {m}; done", "if {m}; then {r}; fi", "bash <<E\n{m}\n{r}\nE"]


def grow(base: Path) -> None:
    """The projects, each a repository, and beside them: linked worktrees of `one` and `none`; `above`, a folder in no project with the
    project `proj`; `outside`, a folder with a config in no repository; and links that lead to all of this."""
    places = {**PROJECTS, "above/proj": PROJECTS["one"]}
    for name, links in places.items():
        for folder in ("dir/sub", SCRATCH, "node_modules/pkg", ".claude/worktrees/x", "closed", "b"):
            (base / name / folder).mkdir(parents=True)
        for file in ("a", "dir/a", "dir/sub/a", ".claude/tmp/x", config.CONFIG_NAME):
            (base / name / file).touch()
        git(base / name, "init", "-q")
        for link, target in links.items():
            (base / name / link).parent.mkdir(parents=True, exist_ok=True)
            (base / name / link).symlink_to(target.replace("{base}", str(base)))
    for name in ("one", "none"):
        git(base / name, "add", config.CONFIG_NAME)
        git(base / name, "commit", "-qm", "base")
        git(base / name, "worktree", "add", "-q", "-b", "tree", str(base / f"{name}-tree"))
    for folder in ("out/sub", "home/x", "outside/dir", f"one-tree/{SCRATCH}", "one-tree/dir", "none-tree/dir"):
        (base / folder).mkdir(parents=True)
    (base / "outside" / config.CONFIG_NAME).touch()
    for link, target in {"linked": "one", "outlink": "out", "home/link": "out", "outside/link": "out", "one-tree/dir/link": "out", "none-tree/link": "out", "toscratch": f"one/{SCRATCH}"}.items():
        (base / link).symlink_to(base / target)
    (base / "closed" / "closed").chmod(0)


def literals() -> list[str]:
    """Every string literal of the tests of this rule in the Python guard."""
    nodes = [node for name in SOURCES for node in ast.walk(ast.parse((ROOT / "tests" / name).read_text(encoding="utf-8")))]
    return list(dict.fromkeys(node.value for node in nodes if isinstance(node, ast.Constant) and isinstance(node.value, str)))


def corpus(base: Path) -> dict[Case, str]:
    """The distinct cases, each with the name of where it came from."""
    rng, found = random.Random(20270105), {}
    projects = [str(base / name) for name in PROJECTS]
    sessions = [str(base / name) for name in ("one", "deep/dir", "one-tree", "none-tree/dir", "above", "above/proj/dir", "outside", "linked", "linked/dir", f"one/{SCRATCH}", "inscratch", "intree/.claude/worktrees/x")]

    def add(kind: str, commands: list[str], cwd: str, scratch: str = SCRATCH) -> None:
        for command in commands:
            command = command.replace("{base}", str(base))
            if len(command) <= 20_000 and not re.search("[\0\ud800-\udfff]", command):
                found.setdefault(Case(command, cwd, scratch), kind)

    def filled(form: str, path: str) -> str:
        return re.sub(r"\{\{\}\}|\{\}", lambda match: path if match[0] == "{}" else "{}", form).replace("{{base}}", "{base}")

    turns = itertools.cycle(projects)
    for form, path in itertools.product(DELETIONS, PATHS):
        add("deletion", [filled(form, path)], next(turns))
    for project, path, form in itertools.product(projects, PATHS, ("rm -r {}", "rsync --delete a {}")):
        add("path in each project", [filled(form, path)], project)
    for cwd, path, form in itertools.product(sessions, PATHS[::2], ("rm -r {}", "find {} -delete", "ln -s a {}")):
        add("path in each session", [filled(form, path)], cwd)
    for form, path in itertools.product(LINKS, [path for path in PATHS if "tmp" in path or "scratch" in path or path in ("link/x", "$D", "~/x", ".", "a b")]):
        add("link", [filled(form, path)], sessions[len(path) % 3])
    for move, removal, chain in itertools.product(MOVES, MOVED, CHAINS):
        add("after a move", [chain.replace("{m}", move).replace("{r}", removal)], next(turns))
    for scratch, form, cwd in itertools.product(("", "..", "dir", "dir/", "/dir", "none", "{base}/one/dir", ".claude/tmp/"), ("ln -s a dir/b", "ln -s a {base}/one/dir/b", "ln -s a {base}/out/b", "ln -s a ../dir/b", "rm -r dir/link/x", "rm -r dir/$D", "ln -s a link/b"), sessions[:4]):
        add("scratch folder", [form], cwd, scratch.replace("{base}", str(base)))
    for command in ("", " ", "'", "rm 'a", "rm -r link/x #" + "x" * 17_000, "cd link; rm x #" + "x" * 17_000, "rm a; " * 300 + "rm -r link/x", "rm -r " + "a " * 2_000 + "link/x", "rm $D " * 50):
        add("edge", [command], sessions[0])
    climb = "../" * 50
    for command, cwd in itertools.product(("rm 'a`b'", "rm -r dir/'`a`'", "rm -r {a,/b}/x", "rsync --delete dir/ b -e link", "ln -Ss a b", "ln -S -s a b", "ln -s a b --suffix dir", "ln -t -s a", "ln --target-directory -s a", "ln --suffix -s a b", f"rm {climb}none/a", f"rm {climb}none/../../a", "cd " + "x" * 300 + "/a; rm a"),
                                          (sessions[-3], sessions[-2], projects[1], projects[3] + "/dir")):
        add("edge", [command], cwd)
    texts = literals()
    for cwd in (projects[1], projects[0]):
        add("literal", texts, cwd)
    # without the folder of this run: its random name would change what the mutations come to
    seeds = [case.command.replace(str(base), "{base}") for case in found]
    seeds = [seed for seed in seeds if len(seed) < 1_000 and re.search(r"\b(rm|mv|rmdir|unlink|find|rsync|ln|cp)\b", seed)]
    changes, wanted = mutations(seeds, rng), len(found) + MUTATIONS
    while len(found) < wanted:
        add("mutation", [next(changes)], next(turns))
    return found


@cache
def root_of(cwd: str) -> Path:
    """The folder of the config that the guard uses in a session in cwd."""
    return config.load_config(config.start_dir({"cwd": cwd}))[1]


def python_answer(case: Case) -> Answer:
    """What `bash_verdict` makes of the command as far as this rule is concerned."""
    judge = guard.Guard({"cwd": case.cwd}, {"env": {"scratch": case.scratch}}, root_of(case.cwd))

    def refused(simple) -> tuple[str, str] | None:
        reason = judge.symlink_reason(simple)
        return ("symlink-guard", reason) if reason else None

    judge.judge = refused
    judge.hint = lambda simple, places: ""
    judge.switch = lambda call, place: place  # the branch of a place is no part of this rule
    try:
        simples, _, scripts = guard.SH.commands(case.command, time.monotonic() + 60)
        judge.texts = [case.command, *scripts]
        if len(case.command) > guard.MAX_TRACKED:
            hit = judge.judge_all(simples, [guard.Place(judge.start)])
        else:
            hit = judge.judge_all(simples, judge.places(simples), judge.chained(case.command))
    except (guard.SH.OutOfTime, *guard.INTERNAL_ERRORS):
        return Answer(True)
    return Answer(False, hit[1] if hit else "")


def python_answers(cases: list[Case]) -> dict[Case, Answer]:
    """git is asked each question once, as nothing changes."""
    asked = cache(lambda args, cwd: git_out(list(args), cwd, 60))
    git_out = config.git_out

    def once(args: list[str], cwd: Path, timeout: float = 20) -> tuple[int, str]:
        return asked(tuple(args), cwd)

    with mock.patch.object(config, "git_out", once), mock.patch.object(guard, "git_out", once):
        return {case: python_answer(case) for case in cases}


def go_answers(binary: Path, cases: list[Case]) -> dict[Case, Answer]:
    answers = ask(binary, [{"command": encoded(case.command), "cwd": case.cwd, "scratch": case.scratch} for case in cases])
    return {case: Answer(True) if answer["failed"] else Answer(False, decoded(answer["reason"] or "")) for case, answer in zip(cases, answers, strict=True)}


def stricter(go: Answer, python: Answer) -> bool:
    return (go.failed or bool(go.reason)) and not python.failed and not python.reason


# The accepted differences: why, a case that still shows it, and whether a reason of Go is one of them. In all of them Go
# refuses what Python allows.
KNOWN: list[tuple[str, Case, Callable[[str], bool]]] = [
    ("Python takes the empty folder of a new symlink, as it reads `$(pwd)`, for none", Case("ln -s a $(pwd)", "{base}/one/" + SCRATCH, SCRATCH),
     lambda reason: "here makes a symlink in the scratch directory (``)" in reason),
]


def compare(work: Path) -> None:
    with TemporaryDirectory(prefix="nonslop-symlink-") as base:  # not in work: the session in `above` is in no repository
        try:
            compare_in(Path(base).resolve(), work / "linkdump")
        finally:
            (Path(base) / "closed" / "closed").chmod(0o700)


def compare_in(base: Path, binary: Path) -> None:
    go = shutil.which("go") or "/usr/local/go/bin/go"  # without one this test fails: it must never pass without comparing
    subprocess.run([go, "build", "-buildvcs=false", "-o", str(binary), "./cmd/linkdump"], cwd=ROOT, check=True, timeout=300)
    built = spent()
    grow(base)
    os.environ.update(GIT_CEILING_DIRECTORIES=str(base.parent), HOME=str(base / "home"), CDPATH="")
    os.environ.pop("XDG_CONFIG_HOME", None)

    cases = corpus(base)
    python = python_answers(list(cases))
    asked = spent()
    ours = go_answers(binary, list(cases))
    answered = spent()
    differing = [case for case in cases if ours[case] != python[case]]
    others = [case for case in differing if not (stricter(ours[case], python[case]) and any(known(ours[case].reason) for _, _, known in KNOWN))]
    for case in others[:int(os.environ.get("SHOW", "5"))]:
        print(f"DIFFERENCE ({cases[case]})\ncase:   {case!a}\npython: {python[case]!a}\ngo:     {ours[case]!a}".replace(str(base), "{base}"))
    commands, refused = len({case.command for case in cases}), sum(answer.failed or bool(answer.reason) for answer in python.values())
    print(f"{len(cases)} cases of {commands} commands, {refused} refused by Python, {len(differing) - len(others)} accepted differences, {len(others)} others: {dict(Counter(cases.values()))}")
    check("the corpus is large enough", commands >= MIN_COMMANDS and refused >= MIN_REFUSED, (commands, refused))
    check("the two guards agree", not others, f"{len(others)} differences")
    shown = [Case(*(text.replace("{base}", str(base)) for text in case)) for _, case, _ in KNOWN]
    theirs, now = python_answers(shown), go_answers(binary, shown)
    for (why, _, known), case in zip(KNOWN, shown, strict=True):
        check(f"still a difference: {why}", stricter(now[case], theirs[case]) and known(now[case].reason), (case, now[case], theirs[case]))
    used = spent() - built
    check(f"at most {MAX_CPU} s of CPU time", used <= MAX_CPU, f"{used:.0f} s")
    print(f"{used:.1f} s of CPU time: {asked - built:.1f} for Python and the corpus, {answered - asked:.1f} for Go")


if __name__ == "__main__":
    sys.exit(run("go-symlink-", compare, lambda: (len(PASSED), len(FAILED))))
