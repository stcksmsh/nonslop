"""Whether the Go guard refuses a command because a deletion may follow a symlink, or because it makes one in the scratch
folder, and the whole reason, against the Python one (`symlink_reason` of guard.py), for a corpus that is the same on every
run. Commands run in made-up projects that differ in where they hold a link. Both sides find the project as the guard does.
Only the lists of more than 200,000 entries are not compared here but tested in symlink_test.go. The corpus leaves out NUL
bytes and broken characters. No command of the corpus is run, and nothing is written to a path that one names.
"""
import itertools
import os
import random
import re
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import test_go_removal_parity as removal
import test_go_walk_parity as walk
from harness import ROOT, run
from test_go_attribution_parity import mutations
from test_go_bash_secret_parity import USED, timed
from test_go_path_parity import git
from test_go_polling_parity import ask, count_differences
from test_go_removal_parity import Case, config, guard
from test_go_shell_parity import FAILED, PASSED, check, encoded
from test_go_walk_parity import decoded, spent

SOURCES = ("test_hooks_guard.py", "test_guard_writes.py", "test_scratch.py")
MUTATIONS = 2_000
MIN_COMMANDS = 5_000
MIN_REFUSED = 2_000
MAX_CPU = 30  # seconds, of this test and the programs it starts
SCRATCH = ".claude/tmp"
FAILED_CALL = "the command is not read, or the rule crashes"  # so the call is refused
SESSIONS = ("one", "deep/dir", "one-tree", "none-tree/dir", "above", "above/proj/dir", "outside", "linked", "linked/dir", f"one/{SCRATCH}", "inscratch", "intree/.claude/worktrees/x")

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


def filled(form: str, path: str) -> str:
    return re.sub(r"\{\{\}\}|\{\}", lambda match: path if match[0] == "{}" else "{}", form).replace("{{base}}", "{base}")


def written(projects: list[str], sessions: list[str], turns: Iterator[str]) -> Iterator[tuple[str, Case]]:
    """The cases made from the tables above and from the string literals of the tests of this rule in the Python guard, each after the name of where it came from."""
    for form, path in itertools.product(DELETIONS, PATHS):
        yield "deletion", Case(filled(form, path), next(turns), SCRATCH)
    for project, path, form in itertools.product(projects, PATHS, ("rm -r {}", "rsync --delete a {}")):
        yield "path in each project", Case(filled(form, path), project, SCRATCH)
    for cwd, path, form in itertools.product(sessions, PATHS[::2], ("rm -r {}", "find {} -delete", "ln -s a {}")):
        yield "path in each session", Case(filled(form, path), cwd, SCRATCH)
    for form, path in itertools.product(LINKS, [path for path in PATHS if "tmp" in path or "scratch" in path or path in ("link/x", "$D", "~/x", ".", "a b")]):
        yield "link", Case(filled(form, path), sessions[len(path) % 3], SCRATCH)
    for move, moved, chain in itertools.product(MOVES, MOVED, CHAINS):
        yield "after a move", Case(chain.replace("{m}", move).replace("{r}", moved), next(turns), SCRATCH)
    for scratch, form, cwd in itertools.product(("", "..", "dir", "dir/", "/dir", "none", "{base}/one/dir", ".claude/tmp/"), ("ln -s a dir/b", "ln -s a {base}/one/dir/b", "ln -s a {base}/out/b", "ln -s a ../dir/b", "rm -r dir/link/x", "rm -r dir/$D", "ln -s a link/b"), sessions[:4]):
        yield "scratch folder", Case(form, cwd, scratch)
    for command in ("", " ", "'", "rm 'a", "rm -r link/x #" + "x" * 17_000, "cd link; rm x #" + "x" * 17_000, "rm a; " * 300 + "rm -r link/x", "rm -r " + "a " * 2_000 + "link/x", "rm $D " * 50):
        yield "edge", Case(command, sessions[0], SCRATCH)
    climb = "../" * 50
    for command, cwd in itertools.product(("rm 'a`b'", "rm -r dir/'`a`'", "rm -r {a,/b}/x", "rsync --delete dir/ b -e link", "ln -Ss a b", "ln -S -s a b", "ln -s a b --suffix dir", "ln -t -s a", "ln --target-directory -s a", "ln --suffix -s a b", f"rm {climb}none/a", f"rm {climb}none/../../a", "cd " + "x" * 300 + "/a; rm a"),
                                          (sessions[-3], sessions[-2], projects[1], projects[3] + "/dir")):
        yield "edge", Case(command, cwd, SCRATCH)
    with mock.patch.object(walk, "SOURCES", SOURCES):
        texts = walk.literals()
    for cwd, text in itertools.product((projects[1], projects[0]), texts):
        yield "literal", Case(text, cwd, SCRATCH)


def corpus(base: Path) -> dict[Case, str]:
    """The distinct cases, each with the name of where it came from."""
    found: dict[Case, str] = {}

    def keep(kind: str, case: Case) -> None:
        if len(case.command) <= 20_000 and not re.search("[\0\ud800-\udfff]", case.command):
            found.setdefault(Case(*(part.replace("{base}", str(base)) for part in case)), kind)

    projects = [str(base / name) for name in PROJECTS]
    turns = itertools.cycle(projects)
    for kind, case in written(projects, [str(base / name) for name in SESSIONS], turns):
        keep(kind, case)
    # without the folder of this run: its random name would change what the mutations come to
    texts = [case.command.replace(str(base), "{base}") for case in found if len(case.command) < 1_000]
    changes = mutations([text for text in texts if re.search(r"\b(rm|mv|rmdir|unlink|find|rsync|ln|cp)\b", text)], random.Random(20270105))
    wanted = len(found) + MUTATIONS
    while len(found) < wanted:
        keep("mutation", Case(next(changes), next(turns), SCRATCH))
    return found


def python_answers(cases: list[Case]) -> list[str]:
    """What `bash_verdict` makes of each command as far as this rule is concerned: a reason, "" for none, or FAILED_CALL. The
    removal test asks the guard for its own rules; here the last of them is this rule, and the others refuse nothing."""
    def nothing(*_: object) -> None:
        return None

    with (mock.patch.multiple(guard.Guard, worktree_removal_reason=nothing, hidden_removal_reason=nothing, records_removal_reason=guard.Guard.symlink_reason),
          mock.patch.object(guard, "worktrees_under", lambda *_: [])):
        return [FAILED_CALL if answer.failed else answer.reason for answer in removal.python_answers(cases).values()]


def go_answers(binary: Path, cases: list[Case]) -> list[str]:
    answers = ask(binary, [{"command": encoded(case.command), "cwd": case.cwd, "scratch": case.scratch} for case in cases])
    return [FAILED_CALL if answer["failed"] else decoded(answer["reason"] or "") for answer in answers]


def empty_folder(_: str, go: str, refused_by_python: bool) -> bool:
    return not refused_by_python and "here makes a symlink in the scratch directory (``)" in go


# The accepted differences: why, a case that still shows it, and whether two answers differ so. In all of them Go refuses
# what Python allows.
KNOWN = [("Python takes the empty folder of a new symlink, as it reads `$(pwd)`, for none", Case("ln -s a $(pwd)", "{base}/one/" + SCRATCH, SCRATCH), empty_folder)]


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
    python, go = timed("Python", python_answers, list(cases)), timed("Go", go_answers, binary, list(cases))
    accepted, different = count_differences({str(case): kind for case, kind in cases.items()}, [(str(case), bool(answer)) for case, answer in zip(cases, python, strict=True)], go, python, KNOWN, "refused by Python")
    commands, refused = len({case.command for case in cases}), sum(map(bool, python))
    print(f"{len(cases)} cases of {commands} commands, {refused} refused by Python, {accepted} accepted differences, {different} others: {dict(Counter(cases.values()))}")
    check("the corpus is large enough", commands >= MIN_COMMANDS and refused >= MIN_REFUSED, (commands, refused))
    check("the two guards agree", different == 0, f"{different} differences")
    for why, example, known in KNOWN:
        case = Case(*(part.replace("{base}", str(base)) for part in example))
        [theirs], [ours] = python_answers([case]), go_answers(binary, [case])
        check(f"still a difference: {why}", known(str(case), ours, bool(theirs)), (case, ours, theirs))
    used = spent() - built
    check(f"at most {MAX_CPU} s of CPU time", used <= MAX_CPU, f"{used:.0f} s")
    print(f"{used:.1f} s of CPU time: {USED['Python']:.1f} for Python, {USED['Go']:.1f} for Go")


if __name__ == "__main__":
    sys.exit(run("go-symlink-", compare, lambda: (len(PASSED), len(FAILED))))
