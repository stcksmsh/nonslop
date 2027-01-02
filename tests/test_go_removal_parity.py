"""What each part of a shell command takes away, and whether the Go guard refuses it because a worktree with unsaved work or
the records of an open slice would go, against the Python one (`removed_paths`, `worktree_removal_reason`,
`hidden_removal_reason` and `records_removal_reason` of guard.py), for a corpus that is the same on every run. Commands run
in made-up repositories: a checkout with an origin and a worktree in every state, one without a remote, and one below the
folder where the session starts. Both sides find the project as the guard does.
The differences in KNOWN are accepted, and only where Go is the stricter one. Not compared is the advice that Python adds to
the refusal of some git calls (`hint`): that is not ported, and guard_diff.py accepts a reason without it. Nor does the
corpus hold what nobody types and the two read differently: a NUL byte, at which Python crashes in some places, and digits of
other scripts behind `find -O`. It holds no path below a link that leads to itself, as in `rm -r loop/x`: up to version 3.12
Python fails there, so the guard crashes and refuses, and later versions and Go allow it, as there is nothing to take away
(TestRemovalOfTheRecords in removal_test.go). No command of the corpus is run, and nothing is written to a path that one names.
"""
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
from test_go_walk_parity import decoded, literals, spent

sys.path.insert(0, str(PLUGIN / "scripts"))
guard = importlib.import_module("guard")
config = importlib.import_module("nonslop_config")

MUTATIONS = 1_500
MIN_COMMANDS = 3_000
MIN_REFUSED = 1_000
MAX_CPU = 30  # seconds, of this test and the programs it starts
TREES = "main/.claude/worktrees"
DIRTY = "above/proj/.claude/worktrees/dirty"
OPEN = ".claude/tmp"  # the scratch folder whose records hold an open slice


class Case(NamedTuple):
    command: str
    cwd: str
    scratch: str


class Answer(NamedTuple):
    failed: bool         # the command is not read, or the rule crashes: the call is refused
    removed: tuple = ()  # for each part the paths that it takes away
    rule: str = ""
    reason: str = ""


# Each way to take away {}, or to look as if. {{}} is the {} of find.
REMOVERS = [
    "rm {}", "rm -r {}", "rm -rf -- {}", "rm -fr a {}", "rm -fr {} b", "rm -R {}", "rm --recursive {}", "rm --rec {}", "rm --re {}", "rm -f {}", "rm -i -r {}", "rm - {}", "rm -- -r {}", "rm", "rm -r", "rmdir {}", "rmdir -p {}", "unlink {}",
    "mv {} a", "mv a {}", "mv {}", "mv", "mv a {} b", "mv -t a {}", "mv -t {} a", "mv -ft a {}", "mv -ta {}", "mv -vta {} b", "mv {} -t", "mv --target-directory=a {}", "mv --target-directory a {}", "mv --target-directory", "mv -T {} a",
    "mv -- {} a", "mv -- -t a {}", "mv -f {} a", "mv --target-dir=a {}", "mv -S t {} a", "mv -t\na {}",
    "find {}", "find {} -delete", "find {} a -delete", "find a {} -delete", "find -H -D x {} -delete", "find -O3 -L -P {} -delete", "find -O {} -delete", "find -Ox {} -delete", "find -D {} -delete", "find {} ! -name a -delete",
    "find {} ( -name a ) -delete", "find {} \\( -name a \\) -delete", "find -delete {}", "find {} -name -delete", "find {} -exec rm {{}} +", "find {} -execdir rm {{}} \\;", "find {} -ok rm {{}} \\;", "find {} -okdir rm {{}} \\;",
    "find {} -exec grep a {{}} +", "find {} -exec /bin/rm {{}} +", "find {} -exec /bin/cat {{}} +", "find {} -exec sh -c 'rm a' \\;", "find {} -exec", "find {} -exec ls -exec rm {{}} +", "find {} -type f -print", "find -D",
    "ls {} | xargs rm", "ls {} | xargs rm -r", "ls {} | xargs -n 1 mv -t a", "ls {} | xargs ls", "echo {} | xargs find", "xargs rmdir < {}", "W={}; rm -r $W", "W={}; rm -r \"$W\"", "W={}; rm -r ${W}", "W={}; mv $W a", "W={}; mv a $W",
    "W={}; ls $W", "rm -r {}/$X", "for w in {}; do rm -r $w; done",
    "git worktree remove {}", "git worktree remove --force {}", "git worktree remove --force a {}", "git worktree remove {} a", "git worktree remove -f -f {}", "git worktree remove -- {}", "git worktree remove", "git worktree", "git worktree list",
    "git worktree prune {}", "git worktree add {}", "git worktree move {} a", "git -C {} worktree remove .", "git -C {} worktree remove ../ahead", "git -C a worktree remove {}", "git -c a=b worktree remove {}", "git --git-dir x worktree remove {}",
    "git remove {}", "git rm -r {}", "git clean -fdx {}", "rsync -a --delete a {}", "ln -s {} a", "cp -r {} a", "rm -r {} && ls", "ls && rm -r {}", "bash -c 'rm -r {}'", "sudo rm -r {}", "/bin/rm -r {}", "\\rm -r {}", "echo rm -r {}",
    "rm -r {} >a", "if true; then rm -r {}; fi", "(rm -r {})", "$(rm -r {})", "env A=1 mv {} a", "timeout 5 rm -r {}", "rm -r {}; rm -r {base}/main/.claude/worktrees/ahead", "rm -r build; rm -r {}", "'rm' -r {}", "rm -r{} {}",
]
STATES = ["clean", "changed", "untracked", "ahead", "squashed", "detached", "sub/deep"]
PATHS = [
    *(f"{{base}}/{TREES}/{state}" for state in STATES), *(f".claude/worktrees/{state}" for state in STATES), *(f"../{state}" for state in STATES[:5]),
    "{base}/beside", "{base}/foreign", "{base}/foreign/new", "{base}/gone", "{base}/alone", "{base}/other", "{base}/main", "{base}", "{base}/main/.claude", f"{{base}}/{TREES}", ".claude", ".claude/worktrees", ".claude/worktrees/", ".claude/worktrees/sub",
    ".claude/worktrees/ahead/", "/{base}/main/.claude/worktrees/ahead", ".claude//worktrees/./ahead", ".claude/worktrees/ahead/new", ".claude/worktrees/ahead/folder", ".claude/worktrees/ahead/..", ".claude/worktrees/clean/../ahead", "build/../.claude/worktrees/ahead",
    ".claude/worktrees/*", ".claude/worktrees/a*", "'.claude/worktrees/a*'", ".claude/worktrees/*ed", ".claude/worktrees/?head", ".claude/worktrees/[ac]*", ".claude/worktrees/[!a]*", ".claude/*/ahead", ".*/worktrees/ahead", "*", "*/*", ".*", "*/worktrees/ahead",
    ".claude/worktrees/x*", ".claude/worktrees/*/*", ".claude/worktrees/*/", ".claude/worktrees/a*/new", "{base}/*", "{base}/**/ahead", ".claude/worktrees/{ahead,clean}", "link", "link/", "link/new", "broken", "loop", "{base}/mainlink", "{base}/mainlink/.claude/worktrees/ahead",
    ".", "..", "./", "../..", "", "''", "/", "-", "~", "~/ahead", "~/../ahead", "~nobody-here/a", "$HOME", "$HOME/ahead", "${HOME}/ahead", "$X/.claude/worktrees/ahead", "$X/ahead", "build", "build/x", "none", "none/a", "none/../.claude/worktrees/ahead",
    "{base}/brackets[a]/.claude/worktrees/w", "{base}/bare.git", "{base}/main/.git", "{base}/main/.git/worktrees/ahead", "'a\nb'", "a" * 300, "é",
    ".claude/tmp", ".claude/tmp/", "{base}/main/.claude/tmp", ".claude/tmp/nonslop", ".claude/tmp/nonslop/", ".claude/tmp/nonslop/slices", ".claude/tmp/nonslop/slices/a.json", ".claude/tmp/nonslop/*", ".claude/tmp/*", ".claude/t*", ".claude/tmp/mine", ".claude/tmp/mine/..",
    ".claude/tmp/m*", ".claude/tmp/nonslop-x", "tmplink", "tmplink/", "tmplink/nonslop", "tmplink/*", "s", "s/linked", "s/linked/nonslop", "real",
]
RECORDS = {
    "open": '{"branch": "a", "status": "open"}', "blocked": '{"branch": "a", "status": "blocked"}', "released": '{"branch": "a", "status": "released"}', "merged": '{"branch": "a", "status": "merged"}', "closed": '{"branch": "a", "status": "closed"}',
    "nobranch": '{"status": "open"}', "emptybranch": '{"branch": "", "status": "open"}', "numberbranch": '{"branch": 1, "status": "open"}', "nostatus": '{"branch": "a"}', "liststatus": '{"branch": "a", "status": ["open"]}', "broken": '{"branch": "a", "status": "open"',
    "list": '[{"branch": "a", "status": "open"}]', "bytes": '{"branch": "\udcff", "status": "merged"}', "twice": '{"branch": "a", "status": "open", "status": "merged"}', "bom": '\ufeff{"branch": "a", "status": "open"}', "empty": "",
}
RECORD_REMOVERS = ["rm -r {}", "rm {}", "rm -R {}", "rm --recursive {}", "rmdir {}", "mv {} a", "mv a {}", "mv -t a {}", "find {} -delete", "ls | xargs rm -r {}", "rm -r build {}", "cd s; rm -r ../{}", "git worktree remove {}"]
MOVES = ["cd {base}/main", f"cd {{base}}/{TREES}", f"cd {{base}}/{TREES}/ahead", f"cd {{base}}/{TREES}/clean/", f"cd {{base}}/{TREES}/ahead/folder", "cd .claude/worktrees/ahead", "cd .claude/worktrees", "cd ..", "cd build", "cd none", "cd \"$D\"", "cd -",
         "cd ~", "cd {base}/beside", "cd {base}/outside", "pushd .claude/worktrees/changed", "cd link"]
MOVED = ["rm -r .", "rm -r ahead", "rm -r ../ahead", "rm -r *", "find . -delete", "find . | xargs rm", "rm -r $W", "git worktree remove ahead", "git worktree remove .", "mv ahead a", "rm new", "rm -r .claude/worktrees/ahead", "rm -r ../../tmp", "rm -r .claude/tmp",
         "ls .claude/worktrees | xargs rm", "cd ..; find . | xargs rm", "cd - && ls | xargs rm", "git switch b && ls | xargs rm"]
CHAINS = ["{m} && {r}", "{m}; {r}", "{m} || {r}", "({m}); {r}", "{r}; {m}", "bash -c '{m}; {r}'", "{m} && true && {r}"]
# What the folder of the worktrees is called where a removal takes its paths from somewhere else.
MENTIONS = [
    ".claude/worktrees", ".claude/worktrees/", ".claude/worktrees/ahead", ".claude/worktrees/ahead/", ".claude/worktrees/ahead/new", ".claude/worktrees/clean", ".claude/worktrees//ahead", ".claude/worktrees/a b", "'.claude/worktrees/ahead'", "\".claude/worktrees/ahead\"",
    ".claude/worktrees/ahead;", ".claude/worktrees/ahead&", "(.claude/worktrees/ahead)", ".claude/worktrees/ahead|a", ".claude/worktrees/ahead/.claude/worktrees/clean", ".claude/worktrees/clean/.claude/worktrees/ahead", ".claude/worktrees/ahead .claude/worktrees/clean",
    ".claude/worktrees/ahead .claude/worktrees/ahead", ".claude/worktrees.claude/worktrees/ahead", ".claude/worktreesx", "x.claude/worktrees/ahead", ".claude/worktree", ".claude/worktrees/ahead\u00a0b", ".claude/worktrees/ahead:.claude/worktrees", "{base}/other/.claude/worktrees/ahead",
]
# In a project below the folder where the session starts, outside any repository: {p} leads to the project.
BELOW = [
    "cd {p}/.claude/worktrees && ls | xargs rm -rf", "cd {p}/.claude/worktrees; ls | xargs rm -rf", "cd {p}/.claude/worktrees && for d in *; do rm -rf \"$d\"; done", "cd {p}/.claude/worktrees && W=dirty && rm -rf \"$W\"",
    "cd {p}/src && ls ../.claude/worktrees | xargs rm -rf", "W={p}/.claude/worktrees/dirty; cd {p}/src; rm -rf \"../../$W\"", "cd {p} && ls .claude/worktrees | xargs rm -rf", "cd {p} && W=.claude/worktrees; mv $W/dirty a", "ls {p}/.claude/worktrees | xargs rm -rf",
    "cd {p}/.claude/worktrees/dirty && ls | xargs rm", "cd {p}/.claude/worktrees/dirty; cd ..; ls | xargs rm", "cd {p}/src && ls | xargs rm", "rm -r {p}/.claude/worktrees/dirty", "rm -r {p}/.claude/worktrees", "rm -r {p}/.claude", "rm -r {p}", "cd {p} && rm -r .claude/worktrees",
    "cd {p}/.claude/worktrees && rm -r dirty", "cd {p}/.claude/worktrees/dirty && rm -r .", "cd {p}/.claude/worktrees/dirty && find . -delete", "git -C {p} worktree remove .claude/worktrees/dirty", "cd {p} && git worktree remove .claude/worktrees/dirty", "rm -r {p}/.claude/tmp",
    "rm -r {p}/.claude/tmp/nonslop", "mv {p}/.claude/tmp/nonslop a", "cd {p} && rm -r .claude/tmp", "cd {p}/.claude && mv tmp a", "cd {p}/src; rm -r ../.claude/tmp/nonslop/slices", "cd {p}/src; rm -r ../.claude/t*", "cd {p}/.claude/tmp && ls | xargs rm -r", "rm -r {p}/src", "rm -r {p}/.claude/tmp/mine",
]


def grow(base: Path) -> None:
    """A checkout `main` with an origin and the worktrees of STATES, `alone` without a remote, `above/proj`, and worktrees
    elsewhere. Each has a config, and so has the folder `outside`, which is in no repository."""
    def commit(folder: Path, file: str) -> None:
        (folder / file).write_text("", encoding="utf-8")
        git(folder, "add", file)
        git(folder, "commit", "-qm", "work")

    main, trees = base / "main", base / TREES
    for name in ("main", "alone", "other", "brackets[a]", "above/proj"):
        (base / name).mkdir(parents=True)
        git(base / name, "init", "-q", "-b", "trunk")
        commit(base / name, ".gitignore")
        commit(base / name, config.CONFIG_NAME)
    git(base, "init", "-q", "--bare", "-b", "trunk", "bare.git")
    for state in STATES:
        git(main, "worktree", "add", "-q", *(["--detach"] if state == "detached" else ["-b", state]), str(trees / state))
    for owner, tree in (("main", "beside"), ("other", "foreign"), ("alone", "alone/.claude/worktrees/w"), ("brackets[a]", "brackets[a]/.claude/worktrees/w"), ("above/proj", DIRTY)):
        git(base / owner, "worktree", "add", "-q", "-b", "tree", str(base / tree))
    (trees / "changed" / ".gitignore").write_text("x", encoding="utf-8")
    (trees / "untracked" / "new").touch()
    (base / DIRTY / "new").touch()
    (trees / "ahead" / "folder").mkdir()
    for folder in (trees / "ahead", base / "beside", base / "foreign", base / "brackets[a]/.claude/worktrees/w"):
        commit(folder, "new")
    commit(trees / "squashed", "done")
    commit(main, "done")
    commit(main, "later")
    git(main, "remote", "add", "origin", str(base / "bare.git"))
    git(main, "push", "-q", "origin", "trunk")
    git(main, "remote", "set-head", "origin", "trunk")
    for folder in ("main/build", "main/.claude/tmp/mine", "main/.claude/tmp/nonslop-x", "main/real/slices", "main/s/linked", "main/s/none", "outside", "gone", "home", "above/proj/src", "above/proj/.claude/tmp/mine"):
        (base / folder).mkdir(parents=True)
    (main / "build" / "x").touch()
    (base / "outside" / config.CONFIG_NAME).touch()
    (base / "gone" / ".git").write_text(f"gitdir: {base}/nowhere\n", encoding="utf-8")
    for name, text in {f"main/{OPEN}": RECORDS["open"], f"above/proj/{OPEN}": RECORDS["open"], **{f"main/s/{name}": text for name, text in RECORDS.items()}}.items():
        folder = base / name / "nonslop" / "slices"
        folder.mkdir(parents=True)
        (folder / "a.json").write_text(text, encoding="utf-8", errors="surrogateescape")
    (main / "real/slices/a.json").write_text(RECORDS["open"], encoding="utf-8")
    links = {"main/link": trees / "ahead", "main/broken": base / "nowhere", "main/loop": "loop", "mainlink": main, "main/tmplink": main / OPEN, "main/s/linked/nonslop": main / "real", "home/ahead": trees / "ahead"}
    for name, target in links.items():
        (base / name).symlink_to(target)


def corpus(base: Path) -> dict[Case, str]:
    """The distinct cases, each with the name of where it came from."""
    rng, found = random.Random(20270104), {}
    cwds = [str(base / name) for name in ("main", f"{TREES}/ahead", f"{TREES}/clean", TREES, "alone/.claude/worktrees/w", "outside", "main/build", "brackets[a]", "mainlink")]

    def add(kind: str, commands: list[str], cwd: str = cwds[0], scratch: str = OPEN) -> None:
        for command in commands:
            command = command.replace("{base}", str(base))
            if len(command) <= 20_000 and not re.search(r"loop/|\0|[\ud800-\udfff]|-O\d*(?![0-9])\d", command):
                found.setdefault(Case(command, cwd, scratch), kind)

    def filled(form: str, path: str) -> str:
        return re.sub(r"\{\{\}\}|\{\}", lambda match: path if match[0] == "{}" else "{}", form)

    ahead = f"rm -r {{base}}/{TREES}/ahead"
    add("edge", ["", " ", ";", "'", "rm 'a", "rm -r $(a)", f"{ahead} #" + "x" * 16_200, f"{ahead} #" + "x" * 17_000, f"cd build; {ahead} #" + "x" * 17_000, "rm a; " * 300 + ahead, "rm -r build " + "a " * 2_000 + f"{{base}}/{TREES}/ahead"])
    # of a product every fourth: each entry of each table is still there, often
    for form, path in itertools.islice(itertools.product(REMOVERS, PATHS), 0, None, 4):
        add("path", [filled(form, path)])
    for (form, path), cwd in itertools.product([(form, path) for form in ("rm -r {}", "find {} -delete", "git worktree remove {}", "W={}; rm $W") for path in PATHS[::2]], cwds[1:]):
        add("path in each folder", [filled(form, path)], cwd)
    for move, removal, chain in itertools.product(MOVES, MOVED, CHAINS):
        add("after a move", [chain.replace("{m}", move).replace("{r}", removal)])
    for mention, form, cwd in itertools.product(MENTIONS, ("ls {} | xargs rm", "cd {} && ls | xargs rm", "W={}; mv $W a", "cd {}; cat x | xargs rmdir"), cwds[:3]):
        add("mention", [form.replace("{}", mention)], cwd)
    for name, form in itertools.product(RECORDS, RECORD_REMOVERS):
        add("records", [form.replace("{}", f"s/{name}"), form.replace("{}", f"s/{name}/nonslop"), form.replace("{}", "s/none")], scratch=f"s/{name}")
    for scratch, form, path in itertools.product(("s/linked", "s/none", "s/nowhere", "{base}/main/s/open", "", "..", "s/open/"), ("rm -r {}", "mv {} a"), ("s/linked", "s", "s/linked/nonslop", "s/linked/nonslop/", "real", "s/none", "s/open", ".", "s/*")):
        add("records", [form.replace("{}", path)], scratch=scratch.replace("{base}", str(base)))
    for name in sorted({*guard.REMOVERS, *guard.FIND_READERS, "sh", "env", "git", "shred", "xargs"}):
        add("table", [f"{name} -r .claude/worktrees/ahead", f"{name} .claude/tmp a", f"ls .claude/worktrees | xargs {name}", f"W=.claude/worktrees; {name} $W a", *(f"find .claude/worktrees/ahead {action} {folder}{name} {{}} +" for action in ("-exec", "-execdir", "-ok", "-okdir") for folder in ("", "/bin/"))])
    for (folder, lead), command in itertools.product((("above", "proj"), ("above", "{base}/above/proj"), ("above/proj", "."), ("above/proj/src", ".."), ("above/proj/src", "{base}/above/proj"), ("outside", "../above/proj")), BELOW):
        add("below the session", [command.replace("{p}", lead)], str(base / folder))
    texts = literals()
    add("literal", texts)
    add("literal in the worktree", [text for text in texts if re.search(r"\b(rm|mv|rmdir|unlink|find|worktree)\b", text)], cwds[1])
    # without the folder of this run: its random name would change what the mutations come to
    seeds = [case.command.replace(str(base), "{base}") for case in found]
    seeds = [seed for seed in seeds if len(seed) < 1_000 and re.search(r"\b(rm|mv|rmdir|unlink|find|worktree)\b", seed)]
    changes, wanted = mutations(seeds, rng), len(found) + MUTATIONS
    while len(found) < wanted:
        add("mutation", [next(changes)])
    return found


@cache
def root_of(cwd: str) -> Path:
    """The folder of the config that the guard uses in a session in cwd."""
    return config.load_config(config.start_dir({"cwd": cwd}))[1]


def python_answer(case: Case) -> Answer:
    """What `bash_verdict` makes of the command as far as these rules are concerned."""
    judge = guard.Guard({"cwd": case.cwd}, {"env": {"scratch": case.scratch}}, root_of(case.cwd))

    def refused(simple) -> tuple[str, str] | None:
        """The steps of `Guard.judge` that are compared, in its order."""
        call = guard.SH.git_call(simple)
        words = guard.SH.options(call.args, "", guard.slop.COMMIT_LONG_VALUE)[2] if call and call.sub == "worktree" else []
        if words[:1] == ["remove"] and (reason := judge.worktree_removal_reason(words[1:], judge.cwd / (call.directory or ""))):
            return "destructive-git", reason
        for raw in guard.removed_paths(simple):
            trees = guard.worktrees_under(raw, judge.cwd)
            if simple.prog == "find":
                trees = [tree for tree in trees if not guard.inside(judge.cwd.resolve(), tree)]
            if reason := judge.worktree_removal_reason([str(tree) for tree in trees], judge.cwd):
                return "destructive-git", reason
        if reason := judge.hidden_removal_reason(simple):
            return "destructive-git", reason
        reason = judge.records_removal_reason(simple)
        return ("path-guard", reason) if reason else None

    judge.judge = refused
    judge.hint = lambda simple, places: ""
    judge.switch = lambda call, place: place  # the branch of a place is no part of these rules
    try:
        simples, _, scripts = guard.SH.commands(case.command, time.monotonic() + 60)
        judge.texts = [case.command, *scripts]
        if len(case.command) > guard.MAX_TRACKED:
            hit = judge.judge_all(simples, [guard.Place(judge.start)])
        else:
            hit = judge.judge_all(simples, judge.places(simples), judge.chained(case.command))
    except (guard.SH.OutOfTime, *guard.INTERNAL_ERRORS):
        return Answer(True)
    return Answer(False, tuple(tuple(guard.removed_paths(simple)) for simple in simples), *(hit or ("", "")))


def python_answers(cases: list[Case]) -> dict[Case, Answer]:
    """git is asked each question once, as nothing changes."""
    asked = cache(lambda args, cwd: git_out(list(args), cwd, 60))
    git_out = config.git_out

    def once(args: list[str], cwd: Path, timeout: float = 20) -> tuple[int, str]:
        return asked(tuple(args), cwd)

    with mock.patch.object(config, "git_out", once), mock.patch.object(guard, "git_out", once):
        return {case: python_answer(case) for case in cases}


def go_answers(binary: Path, cases: list[Case]) -> dict[Case, Answer]:
    out = {}
    for case, answer in zip(cases, ask(binary, [{"command": encoded(case.command), "cwd": case.cwd, "scratch": case.scratch} for case in cases]), strict=True):
        removed = tuple(tuple(map(decoded, part or [])) for part in answer["removed"] or [])
        out[case] = Answer(True) if answer["failed"] else Answer(False, removed, answer["rule"], decoded(answer["reason"] or ""))
    return out


def stricter(go: Answer, python: Answer) -> bool:
    """Go refuses, whether or not Python does, and sees the same removals where both read the command."""
    return go.failed or bool(go.reason) and (python.failed or go.removed == python.removed)


# The accepted differences: why, a case that still shows it, and whether a case is one of them. In all of them Go refuses.
KNOWN: list[tuple[str, Case, Callable[[Case], object]]] = [
    ("a pattern without a match stands for itself, as when a folder on the path has a `[` in its name", Case("rm -r .", "{base}/brackets[a]", OPEN), lambda case: "brackets[a]" in case.cwd + case.command),
    ("`git worktree remove` has no option that takes the next word, so that word is judged", Case("git worktree remove --file .claude/worktrees/ahead", "{base}/main", OPEN), lambda case: re.search(r"worktree\s+remove\s.*--f", case.command)),
    ("`link/.` is the folder behind a link, not the link", Case("rm -r tmplink/.", "{base}/main", OPEN), lambda case: re.search(r"link/\.(?!\S)", case.command)),
    ("a record that is no UTF-8 makes Python crash, and counts as an open slice", Case("rm -r s/bytes", "{base}/main", "s/bytes"), lambda case: case.scratch == "s/bytes"),
]


def compare(work: Path) -> None:
    with TemporaryDirectory(prefix="nonslop-removal-") as base:  # not in work: the sessions in `above` are in no repository
        compare_in(Path(base).resolve(), work / "removaldump")


def compare_in(base: Path, binary: Path) -> None:
    go = shutil.which("go") or "/usr/local/go/bin/go"  # without one this test fails: it must never pass without comparing
    subprocess.run([go, "build", "-buildvcs=false", "-o", str(binary), "./cmd/removaldump"], cwd=ROOT, check=True, timeout=300)
    built = spent()
    grow(base)
    os.environ.update(GIT_CEILING_DIRECTORIES=str(base.parent), HOME=str(base / "home"), CDPATH="")
    os.environ.pop("XDG_CONFIG_HOME", None)

    cases = corpus(base)
    python, ours = python_answers(list(cases)), go_answers(binary, list(cases))
    differing = [case for case in cases if ours[case] != python[case]]
    others = [case for case in differing if not (stricter(ours[case], python[case]) and any(known(case) for _, _, known in KNOWN))]
    for case in others[:int(os.environ.get("SHOW", "5"))]:
        print(f"DIFFERENCE ({cases[case]})\ncase:   {case!a}\npython: {python[case]!a}\ngo:     {ours[case]!a}".replace(str(base), "{base}"))
    refused = Counter(answer.rule or "crash" for answer in python.values() if answer.failed or answer.reason)
    print(f"{len(cases)} cases of {len({case.command for case in cases})} commands, refused by Python {dict(refused)}, {len(differing) - len(others)} accepted differences, {len(others)} others: {dict(Counter(cases.values()))}")
    check("the corpus is large enough", len({case.command for case in cases}) >= MIN_COMMANDS and refused.total() >= MIN_REFUSED and refused["path-guard"] >= 100, refused)
    check("the two guards agree", not others, f"{len(others)} differences")
    shown = [Case(*(text.replace("{base}", str(base)) for text in case)) for _, case, _ in KNOWN]
    theirs, now = python_answers(shown), go_answers(binary, shown)
    for (why, _, known), case in zip(KNOWN, shown, strict=True):
        check(f"still a difference: {why}", now[case] != theirs[case] and stricter(now[case], theirs[case]) and bool(known(case)), (case, now[case], theirs[case]))
    used = spent() - built
    check(f"at most {MAX_CPU} s of CPU time", used <= MAX_CPU, f"{used:.0f} s")
    print(f"{used:.0f} s of CPU time")


if __name__ == "__main__":
    sys.exit(run("go-removal-", compare, lambda: (len(PASSED), len(FAILED))))
