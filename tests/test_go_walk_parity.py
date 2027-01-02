"""Where the Go guard sees each part of a shell command run, what the part writes, and whether the path rule refuses it,
against the Python one (`places`, `chained`, `judge_all`, `write_targets` and `path_reason` of guard.py), for a corpus
that is the same on every run. Commands run in made-up folders: a main checkout, its worktrees, an installed plugin.
The differences in KNOWN are accepted, and only where Go is the stricter one. Not compared is the advice that Python adds
to the refusal of some git calls (`hint`): that is not ported, and guard_diff.py accepts a reason without it. Nor does
the corpus hold a `cd` from a folder that the user may not enter (`cd ~root && cd none`), as its outcome depends on who
runs this test: some versions of Python fail there with a PermissionError, so the guard crashes and refuses, and Go goes
on with every place (TestWalk in walk_test.go). Nor does it hold a `cd` into a name that is too long for a file, as in
`cd <300 times n> && touch a`: Python crashes there (OSError 36) and refuses, and Go judges the part in every folder where
it may run, and so allows it when it may run in all of them. No command of the corpus is run, and nothing is written to a path that one
names.
"""
import ast
import base64
import importlib
import itertools
import math
import os
import random
import re
import resource
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import NamedTuple
from unittest import mock

from harness import PLUGIN, ROOT, run
from test_go_attribution_parity import mutations
from test_go_path_parity import W, grow
from test_go_polling_parity import ask
from test_go_shell_parity import FAILED, PASSED, check, encoded

sys.path.insert(0, str(PLUGIN / "scripts"))
guard = importlib.import_module("guard")

MUTATIONS = 2_000
MIN_COMMANDS = 8_000
MIN_REFUSED = 2_000
MIN_MOVED = 2_000
MAX_CPU = 30  # seconds, of this test and the programs it starts


class Setting(NamedTuple):
    """The environment of both guards. {base} is the folder that holds everything here."""
    cdpath: str = ""
    plugin: str = "{base}/installed"


class Case(NamedTuple):
    command: str
    cwd: str
    setting: Setting


class Answer(NamedTuple):
    failed: bool         # the command is not read, or the rule crashes: the call is refused
    places: tuple = ()   # for each part every place where it may run
    targets: tuple = ()  # for each part the paths that it writes
    reason: str = ""     # of the path rule


USUAL, CDPATH, HUGE, OWN = Setting(), Setting(cdpath="{base}/outside"), Setting(plugin="{base}/huge"), Setting(plugin="{base}/main/plugin")
MOVES = [
    "cd sub", "cd ./sub", "cd sub/", "cd 'sub'", "cd {base}/main", "cd {base}/main/", "cd /{base}/main", "cd {base}/main/sub", "cd {base}/outside", "cd {base}/installed/hooks", "cd {base}/main/.claude/worktrees/other", "cd ..", "cd ../..",
    "cd ../../..", "cd ../../../sub", "cd .", "cd", "cd ''", "cd -", "cd --", "cd -- sub", "cd -P sub", "cd -L {base}/main", "cd ~", "cd ~/a", "cd ~/.config/nonslop", "cd ~daemon", "cd - sub", "cd ~+", "cd ~-", "cd $HOME", "cd ${HOME}/.config",
    "cd \"$D\"", "cd $D", "cd $D/scripts", "cd \"${D:-/x}/scripts\"", "cd \"${D:-/x/y}\"", "cd ${D}x/hooks", "cd \"${D:-${E}/x}/hooks\"", "cd ${D/hooks", "cd $(a)/hooks", "cd \"$(pwd)\"", "cd `pwd`", "cd $1/hooks", "cd $/hooks",
    "cd $?/hooks", "cd \"$D/$E/hooks\"", "cd \"$D/..\"", "cd \"$D/../hooks\"", "cd $é/hooks", "cd a b", "cd sub sub", "cd *", "cd su?", "cd [s]ub", "cd +1", "cd none", "cd none/../sub", "cd a", "cd folder", "cd folder/..", "cd file",
    "cd gone", "cd loop", "cd own", "cd state", "cd é", "cd 'a b'", "cd \"a\nb\"", "pushd sub", "pushd {base}/main", "pushd", "pushd -n sub", "pushd +1", "popd", "env -C sub true", "env -C {base}/main true", "builtin cd {base}/main",
    "command cd {base}/main", "\\cd {base}/main", "/bin/cd {base}/main", "sudo -D {base}/main true", "A=1 cd {base}/main", "cd {base}/main >x", "<x cd {base}/main", "git switch b", "git checkout b", "git -C sub switch b",
    "git -C sub status", "git -c a=b status", "git --git-dir=x status", "GIT_DIR=x git status", "env A=1 true", "CD {base}/main", "chdir {base}/main", "nonslop heavy -- cd {base}/main",
]
# What follows a move: {m} is the move, {w} a write.
CHAINS = [
    "{m} && {w}", "{m}; {w}", "{m} || {w}", "{m} | {w}", "{m} & {w}", "{m}\n{w}", "({m}); {w}", "({m} && {w})", "{m} && true && {w}", "{w} && {m}", "{w}; {m} && {w}", "true && {m} && {w}", "{m} && {m} && {w}",
    "cd {base}/outside && {m} && {w}", "cd \"$D\"; {m}; {w}", "{m}; cd \"$D\"; {w}", "{m} && cd - && {w}", "pushd sub; popd; {m}; {w}", "bash -c '{m}; {w}'", "bash -c \"{m}\" && {w}", "if {m}; then {w}; fi", "for i in a; do {m}; {w}; done",
    "while {m}; do {w}; done", "{{ {m}; {w}; }}", "{w} && {m} && {w}", "! {m} && {w}", "{m} && (cd {base}/outside) && {w}", "{m} && git switch b && {w}", "f() {{ {m}; }}; f; {w}", "{m} && $X && {w}", "time {m} && {w}",
    "cd sub && cd .. && {m} && {w}", "cd none && {m} && {w}", "{m} && cd none; {w}", "{w}; cd \"$D\"", "{w}; cd \"$D\" && {w}", "{m} &&", "&& {m}; {w}", "{m} && ; {w}", "x=$({m}) && {w}", "{w}\n{m}",
]
# Each way to write one file or folder, {}.
WRITES = [
    "echo x > {}", "echo x >{}", "echo x >> {}", "echo x >| {}", "echo x 2> {}", "echo x &> {}", "echo x &>> {}", "echo x <> {}", "echo x 3> {}", "echo x >& {}", "> {}", "> {} echo x", "exec 3> {}", "echo x < {}", "echo x > a > {}",
    "tee {}", "tee -a {}", "tee a {} b", "x | tee {} | y", "cp a {}", "cp {} a", "cp a b {}", "cp -t {} a", "cp -t a {}", "cp -rt {} a", "cp -t{} a", "cp -rt{} a b/", "cp --target-directory={} a", "cp --target-directory {} a",
    "cp --target-directory=a {}", "cp a -t", "cp --target-directory", "cp -S t {} a", "cp -St {} a", "cp -t a -t {} b", "cp", "cp {}", "mv {} a", "mv a {}", "mv -t {} a b", "ln -s a {}", "ln -s {} a", "ln -st {} a", "install a {}",
    "install -m t {} a", "install -Dm 644 a {}", "install -t {} a", "install -d {}", "rsync -a a {}", "rsync -t {} a", "rsync a b:{}", "scp a {}", "tar xf a -C {}", "tar -xC {} -f a", "tar xC {}", "tar xfC a {}", "tar xCf {} a",
    "tar -x --directory {}", "tar -x --directory={}", "tar -cC {} a", "tar --extract -C{}", "tar --get -C {}", "tar cf {} a", "tar tf a -C {}", "tar x", "tar -C {}", "sed -i s/a/b/ {}", "sed -i.bak s/a/b/ {}", "sed -ni p {}",
    "sed --in-place s/a/b/ {}", "sed --in-place=.b s/a/b/ {}", "sed s/a/b/ {}", "sed -n p {}", "sed -e i {}", "perl -pi -e 1 {}", "perl -i.bak -pe 1 {}", "perl -pe 1 {}", "dd of={}", "dd if={}", "dd if=a of={} bs=1", "touch {}", "touch a {}",
    "touch -d x {}", "rm {}", "rm -rf {}", "rm -- {}", "rmdir {}", "unlink {}", "shred {}", "truncate -s 0 {}", "chmod +x {}", "chmod 644 {}", "chown a {}", "patch {}", "patch {} < a", "mkdir {}", "cat {}", "ls {}", "git checkout -- {}",
    "git checkout {}", "git restore {}", "git restore -s HEAD {}", "git rm {}", "git mv a {}", "git mv {} a", "git add {}", "git -C {} restore a", "git -C {} checkout -- a", "git -C sub restore {}", "git -C {} status", "git rm -r --cached {}",
    "git --work-tree={} checkout a", "python3 -c \"open('{}','w')\"", "python3 -c 'open(\"{}\", \"a\")'", "python -c \"print('{}')\"", "python3 -c \"open('{}')\"", "python3.11 -c \"open('{}','w')\"", "node -e \"fs.writeFileSync('{}')\"",
    "node --eval \"fs.rmSync('{}')\"", "node -p \"fs.unlink('{}')\"", "python3 -m x '{}' write", "python3 -c write -c '{} write'", "node -e", "bash -c 'touch {}'", "bash -c 'echo x > {}'", "sh -c \"rm {}\"", "eval 'touch {}'",
    "sudo touch {}", "env A=1 touch {}", "env -C sub touch {}", "xargs touch {}", "find . -exec touch {} \\;", "timeout 5 touch {}", "nohup tee {} &", "$(touch {})", "echo $(touch {})", "echo `touch {}`", "cat <(touch {})", "A=1 touch {}",
    "touch {}; touch {}", "touch \"{}\"", "touch '{}'", "if true; then touch {}; fi", "echo touch {}", "# touch {}", "touch a # {}", "touch {}/..", "touch {}/", "touch {}//a", "touch {}*", "touch {}/$X", "busybox touch {}", "/usr/bin/touch {}",
]
FILES = [
    "a", "sub/a", "../../../a", "{base}/main/a", "{base}/main/.claude/worktrees/other/a", "{base}/main/.claude/tmp/a", "{base}/main/.claude/tmp/nonslop/a", ".claude/tmp/nonslop/a", "{base}/installed/hooks/a", "hooks/a", "a b",
    "~/.claude/plugins/cache/nonslop/x", "~/.config/nonslop/machine.toml", "$HOME/.config/nonslop/machine.toml", "{base}/outside/a", "$F", "file", "folder/a", "/dev/null", "",
]
KEY_WRITES = ["touch a", "touch hooks/a", "touch ../hooks/a", "echo x > ../a"]
CODE = [
    "open('{}', 'w')", "open('{}', \"w\")", "open('{}', 'x')", "open('{}', 'a')", "open('{}','wb')", "open('{}', '+')", "open('{}',\n'w')", "open('{}', mode='w')", "open('{}', 'r')", "open('{}')", "print('{}')", "write('{}')", "xwrite('{}')",
    "_write('{}')", "f.write('{}')", "unlink('{}')", "xunlink('{}')", "remove('{}')", "xremove('{}')", "rename('{}')", "xrename('{}')", "x.replace('{}')", "replace ('{}')", "shutil.copy('{}')", "truncate('{}')", "rmSync('{}')", "os.mkdir('{}')",
    "xos.mkdir('{}')", "os.('{}')", "os.path.join('{}')", "os.environ['{}']", "os.getcwd('{}')", "os.getenv('{}')", "os.listdir('{}')", "os.scandir('{}')", "os.stat('{}')", "os.walk('{}')", "os.walker('{}')", "os.path.x; os.link('{}')",
    "open(F, '>{}')", "open(F, '+>{}')", "open($f, \">\", '{}')", "x > '{}'", "x '{}' > y", "write {}\n{}", "write({})", "write:{}:", "write x{}", "write={}", "write '{}x'",
]
HEREDOCS = ["python3 <<{q}\n{c}\nE", "python3 - <<-{q}\n{c}\nE", "node <<{q}\n{c}\nE", "cat <<{q}\n{c}\nE", "tee x <<{q}\n{c}\nE", "git commit -F - <<{q}\n{c}\nE", "cat <<{q} | sh\n{c}\nE", "bash <<{q}\n{c}\nE",
            "cat > x <<{q}\n{c}\nE", "echo \"$(python3 <<{q}\n{c}\nE\n)\"", "xargs cat <<{q}\n{c}\nE", "cd sub && python3 <<{q}\n{c}\nE", "cat <<{q}; $(a)\n{c}\nE"]
SOURCES = ("test_hooks_chains.py", "test_guard_writes.py", "test_hooks.py")


def literals() -> list[str]:
    """Every string literal of the tests of the Python guard that has commands in it."""
    nodes = [node for name in SOURCES for node in ast.walk(ast.parse((ROOT / "tests" / name).read_text(encoding="utf-8")))]
    return list(dict.fromkeys(node.value for node in nodes if isinstance(node, ast.Constant) and isinstance(node.value, str)))


def corpus(base: Path) -> dict[Case, str]:
    """The distinct cases, each with the name of where it came from."""
    rng = random.Random(20270103)
    tree, found = str(base / W), {}

    def add(kind: str, commands: list[str], cwd: str = tree, setting: Setting = USUAL) -> None:
        given = Setting(*(value.replace("{base}", str(base)) for value in setting))
        for command in commands:
            command = command.replace("{base}", str(base))
            if len(command) <= 20_000 and not re.search("[\ud800-\udfff]", command):
                found.setdefault(Case(command, cwd, given), kind)

    def moved(moves: list[str], writes: list[str], chains: list[str]) -> list[str]:
        return [chain.replace("{{", "{").replace("}}", "}").replace("{m}", move).replace("{w}", write)
                for move, write, chain in itertools.product(moves, writes, chains)]

    add("edge", ["", " ", ";", "&&", "'", "cd", "$(" * 200 + "touch a" + ")" * 200, "touch a\0b", "cd a\0b; touch a", "touch $(a)", "{base}/main/a", "cd {base}/main; touch a #" + "x" * 16_340, "cd {base}/main; touch a #" + "x" * 17_000,
                 "cd {base}/main; touch a #" + "é" * 15_000, "cd sub;cd ..;" * 1_000 + "touch a", "cd sub && cd .. && " * 50 + "touch ../../../a", "touch a && " * 300 + "touch {base}/main/a"])
    def part(commands: list[str], last: list[str], step: int) -> list[str]:
        """Each `step`th command of a product whose last table is `last`, which still holds every entry of its tables."""
        assert math.gcd(step, len(last)) == 1, "the step leaves out entries of the last table"
        return commands[::step]

    add("write", part([write.replace("{}", file) for write, file in itertools.product(WRITES, FILES)], FILES, 3))
    add("write from the main checkout", [write.replace("{}", file) for write, file in itertools.product(WRITES[::3], FILES[:10])], str(base / "main"))
    add("move", moved(MOVES, KEY_WRITES, CHAINS[:2]))
    add("move in a chain", part(moved(MOVES, ["touch a"], CHAINS[2:]), CHAINS[2:], 4))
    add("move out of the way", moved(["cd {base}/outside", "cd {base}/main", "cd \"$D\"", "cd sub"], ["touch a", "touch hooks/a"], CHAINS))
    add("move with a CDPATH", moved(MOVES, ["touch ../../../a"], CHAINS[:1]), setting=CDPATH)
    add("move with a large plugin", moved(MOVES, KEY_WRITES[:2], CHAINS[:2]), setting=HUGE)
    add("move with a plugin of this project", moved(MOVES, KEY_WRITES[:2], CHAINS[:2]), setting=OWN)
    names = {*guard.SHELL_STATE, *guard.SH.KEYWORDS, *guard.SH.HEADS, *guard.TEXT_ONLY, *guard.slop.MUTATE_ALL, *guard.slop.MUTATE_LAST, *guard.slop.INLINE_CODE, "sed", "perl", "dd", "tar", "cargo", "xargs"}
    main = "{base}/main/a"
    for name in sorted(names):
        add("table", [f"{name} {main}", f"{name} {main} b", f"{name} x -t {main}", f"{name} -i {main}", f"{name} -c \"open('{main}','w')\"", f"cd sub && {name} x && touch ../a", f"cd sub && {name} && touch ../../../../a", f"{name} cd sub && touch ../a",
                      f"/bin/{name} {main}", f"{name} <<E\nopen('{main}','w')\nE", f"true; {name} x; {name} <<E\nopen('{main}','w')\nE"])
    add("code", [f"{name} {option} \"{code}\"" for name, option, code in itertools.product(("python3", "node"), ("-c", "-e"), (c.replace("{}", main).replace('"', '\\"') for c in CODE))])
    add("heredoc", [form.replace("{q}", quote).replace("{c}", code.replace("{}", path)) for form, quote, code, path in itertools.product(HEREDOCS[:1], ("E", "'E'"), CODE, (main, "../../../a", "a", "~/.config/nonslop/machine.toml"))])
    add("heredoc", [form.replace("{q}", quote).replace("{c}", code.replace("{}", main)) for form, quote, code in itertools.product(HEREDOCS, ("E", "'E'"), CODE[::4])])
    texts = literals()
    add("literal", texts)
    add("literal after a move", [f"cd sub; {text}" for text in texts if " " in text and "\n" not in text])
    changes, wanted = mutations([case.command for case in found if len(case.command) < 1_000], rng), len(found) + MUTATIONS
    while len(found) < wanted:
        add("mutation", [next(changes)])
    return found


def python_answer(case: Case) -> Answer:
    """What `bash_verdict` makes of the command as far as this rule is concerned. Every place is asked about, also after
    a refusal: the first one counts."""
    os.environ["CDPATH"] = case.setting.cdpath
    judge = guard.Guard({"cwd": case.cwd}, {"env": {"scratch": ".claude/tmp"}}, Path(case.cwd))
    judge.deadline = math.inf
    places: dict[int, dict[str, None]] = {}
    found: list[str | None] = []

    def first(targets: list[str]) -> None:
        for target in [] if found else targets:
            try:
                reason = judge.path_reason(target)
            except guard.INTERNAL_ERRORS:
                found.append(None)
                return
            if reason:
                found.append(reason)
                return

    def judge_part(simple) -> None:
        places.setdefault(judge.index, {})[f"{judge.cwd}{'?' if judge.unknown else ''}{judge.tail}"] = None
        first(targets[judge.index])

    try:
        simples, docs, _ = guard.SH.commands(case.command, math.inf)
    except guard.SH.OutOfTime:
        return Answer(True)
    targets = [guard.slop.write_targets(simple, guard.SH) + guard.target_dirs(simple) for simple in simples]
    if not all(not any(s.argv) or s.prog in guard.TEXT_ONLY and not guard.from_xargs(s) for s in simples):
        try:
            hit = judge.heredoc_write(docs)
        except guard.INTERNAL_ERRORS:
            hit = ("", None)
        found += [hit[1]] if hit else []
    judge.judge = judge_part
    judge.switch = lambda call, place: place  # the branch of a place is no part of this rule
    try:
        if len(case.command) > guard.MAX_TRACKED:
            judge.judge_all(simples, [guard.Place(judge.start)])
        else:
            judge.judge_all(simples, judge.places(simples), judge.chained(case.command))
    except guard.INTERNAL_ERRORS:  # a NUL in the target of a cd
        return Answer(True)
    return Answer(found == [None], tuple(tuple(places[i]) for i in range(len(simples))), tuple(map(tuple, targets)), next(iter(found), "") or "")


def python_answers(cases: list[Case]) -> dict[Case, Answer]:
    """Asked one setting at a time: the Python guard keeps the files of one plugin only."""
    out = {}
    with mock.patch.object(guard, "main_root", cache(guard.main_root)), mock.patch.object(guard, "worktree_root", cache(guard.worktree_root)):
        for setting in dict.fromkeys(case.setting for case in cases):
            with mock.patch.object(guard, "PLUGIN_ROOT", Path(setting.plugin)):
                out |= {case: python_answer(case) for case in cases if case.setting == setting}
    return out


def decoded(text: str) -> str:
    return base64.b64decode(text).decode("utf-8", "surrogatepass")


def go_answers(binary: Path, cases: list[Case]) -> dict[Case, Answer]:
    out = {}
    for setting in dict.fromkeys(case.setting for case in cases):
        os.environ.update(CDPATH=setting.cdpath, CLAUDE_PLUGIN_ROOT=setting.plugin)
        own = [case for case in cases if case.setting == setting]
        for case, answer in zip(own, ask(binary, [{"command": encoded(case.command), "cwd": case.cwd} for case in own]), strict=True):
            places, targets = (tuple(tuple(map(decoded, part or [])) for part in answer[key] or []) for key in ("places", "targets"))
            out[case] = Answer(answer["failed"], places, targets, decoded(answer["reason"] or ""))
    return out


def refuses(answer: Answer) -> bool:
    return answer.failed or bool(answer.reason)


def stricter(go: Answer, python: Answer) -> bool:
    """Go refuses what Python refuses, and sees every place and every write that Python sees."""
    def holds(ours: tuple, theirs: tuple) -> bool:
        return len(ours) == len(theirs) and all(set(part) >= set(other) for part, other in zip(ours, theirs, strict=True))
    return go.failed or not python.failed and holds(go.places, python.places) and holds(go.targets, python.targets) and refuses(go) >= refuses(python)


# The accepted differences: why, commands that still show it, and whether a command is one of them. All are stricter.
KNOWN: list[tuple[str, list[str], Callable[[str], object]]] = [
    ("a letter outside ASCII before `write`, `os.` and the like hides them from Python", [f"python3 -c \"é{code}('{{base}}/main/a')\"" for code in ("write", "remove", "rename", "replace", "os.link")],
     re.compile(r"[^\x00-\x7f](?:write|remove|rename|replace\(|os\.)").search),
    ("a newline in an option hides it from Python", ["sed '-i\n' s/a/b/ {base}/main/a", "perl '-pi\n' -e 1 {base}/main/a", "cp '-t{base}/main\n' a b"], re.compile(r"'-[^']*\n").search),
    ("Python does not count a link to a folder among the files of the plugin", ["cd $D; touch hooks/linked"], re.compile(r"\bhooks/linked\b").search),
]


def compare(work: Path) -> None:
    binary, base = work / "walkdump", work / "base"
    go = shutil.which("go") or "/usr/local/go/bin/go"  # without one this test fails: it must never pass without comparing
    subprocess.run([go, "build", "-buildvcs=false", "-o", str(binary), "./cmd/walkdump"], cwd=ROOT, check=True, timeout=300)
    built = spent()
    base.mkdir()
    grow(base)
    (base / W / "hooks").mkdir()
    (base / "installed" / "hooks" / "linked").symlink_to(base / "outside")
    (base / "huge" / "many").mkdir(parents=True)
    for i in range(5_001):
        (base / "huge" / "many" / str(i)).touch()
    os.environ.update(GIT_CEILING_DIRECTORIES=str(work), HOME=str(base / "home"))
    os.environ.pop("XDG_CONFIG_HOME", None)

    cases = corpus(base)
    python, ours = python_answers(list(cases)), go_answers(binary, list(cases))
    differing = [case for case in cases if ours[case] != python[case]]
    others = [case for case in differing if not (stricter(ours[case], python[case]) and any(known(case.command) for _, _, known in KNOWN))]
    for case in others[:int(os.environ.get("SHOW", "5"))]:
        print(f"DIFFERENCE ({cases[case]})\ncase:   {case!a}\npython: {python[case]!a}\ngo:     {ours[case]!a}")
    refused, moved = sum(map(refuses, python.values())), sum(any(len(part) > 1 for part in answer.places) for answer in python.values())
    print(f"{len(cases)} commands, {refused} refused by Python, {moved} with a part in several places, {len(differing) - len(others)} accepted differences, "
          f"{len(others)} others: {dict(Counter(cases.values()))}")
    check("the corpus is large enough", len(cases) >= MIN_COMMANDS and refused >= MIN_REFUSED and moved >= MIN_MOVED, (len(cases), refused, moved))
    check("the two guards agree", not others, f"{len(others)} differences")
    for why, commands, known in KNOWN:
        shown = [Case(command.replace("{base}", str(base)), str(base / W), Setting("", str(base / "installed"))) for command in commands]
        theirs, now = python_answers(shown), go_answers(binary, shown)
        for case in shown:
            check(f"still a difference: {why}", now[case] != theirs[case] and stricter(now[case], theirs[case]) and bool(known(case.command)), (case, now[case], theirs[case]))
    used = spent() - built  # with an empty cache the build alone takes about that long
    check(f"at most {MAX_CPU} s of CPU time", used <= MAX_CPU, f"{used:.0f} s")
    print(f"{used:.0f} s of CPU time")


def spent() -> float:
    """The seconds of CPU time of this test and the programs it started."""
    return sum(part.ru_utime + part.ru_stime for part in map(resource.getrusage, (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)))


if __name__ == "__main__":
    sys.exit(run("go-walk-", compare, lambda: (len(PASSED), len(FAILED))))
