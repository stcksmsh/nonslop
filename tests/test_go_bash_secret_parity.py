"""Whether the Go guard refuses a shell command that would put a secret file into the conversation, and why, against the
Python one (the parts of `Guard.bash_verdict`, `Guard.heredoc_secret` and `Guard.secret_reason` with the rule
`secret-read`), for a corpus that is the same on every run. Commands run in made-up folders: a project with files that are
secret, public, ignored or tracked, and a session that starts at its top, below it, above it or behind a link. Both sides
find the project as the guard does.
The differences in KNOWN are accepted, and only where Go is the stricter one. Not in the corpus is a NUL byte, at which
Python crashes in some places, and half a surrogate pair, which the Go guard refuses before any rule.
No command of the corpus is run: both sides only read it. Builds the Go side, and fails without a Go toolchain.
Run: python3 tests/test_go_bash_secret_parity.py"""
import ast
import importlib
import itertools
import json
import os
import random
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from functools import cache, lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, NamedTuple
from unittest import mock

import test_go_code_parity as code
import test_go_guard_frame as frame
import test_go_reader_parity as reader
from harness import ROOT, run
from test_go_attribution_parity import mutations
from test_go_secret_parity import GUARD, PRIVATE, PUBLIC
from test_go_walk_parity import spent

check, SH = frame.check, GUARD.SH
config = importlib.import_module("nonslop_config")

SOURCES = ("test_hooks_chains.py", "test_hooks_guard.py", "test_guard_false_refusals.py")
MUTATIONS = 500
MIN_COMMANDS = 10_000
MIN_REFUSED = 3_000
MAX_CPU = 30  # seconds, of this test and the programs it starts
TOP = "above/proj"
USED: dict[str, float] = {}  # the seconds of CPU time of each side


class Case(NamedTuple):
    command: str
    cwd: str


# A reason, "" for none, and None where the command is not read or the rule crashes, so that the call is refused.
Answer = str | None

FILES = {
    **reader.FILES, **code.KNOWN_FILES, ".gitignore": ".env\n.envrc\nignored/\n", config.CONFIG_NAME: "[env]\n", "a.py": "x", ".envrc": "A=made-up",
    # the same name holds a private key in one folder, a public one in another, and is not there in a third
    "key.pem": PRIVATE, "a/key.pem": PUBLIC, "b/key.pem": PRIVATE, "c/x": "x", "pub.pem": PUBLIC, "a/pub.pem": PRIVATE, "b/pub.pem": PUBLIC,
    "own.pem": PUBLIC, "b/own.pem": PRIVATE, "a/self.key/x": "", "b/self.key": PRIVATE, "a/obj.key": PRIVATE,
    # searched: a secret that git ignores, one that it tracks, both, one without a repository's rule, and a translation
    "ignored/id_rsa": PRIVATE, "ign/.env": "A=made-up", "ign/x": "x", "tracked/id_rsa": PRIVATE, "tracked/x": "x", "both/.env": "A=made-up", "both/id_rsa": PRIVATE,
    "text/.env.fr.json": "{}", "text/credentials.json": "{}", "src/x.py": "x", "sp ace/id_rsa": PRIVATE, "deep/sub/id_rsa": PRIVATE, "open/x.pem": PUBLIC,
}
LINKS = {**reader.LINKS, "to-a": "a", "to-key": "b/key.pem", "gone": "nowhere"}
CWDS = [TOP, f"{TOP}/a", f"{TOP}/c", "above", "link"]

MOVES = [
    "cd a", "cd b", "cd c", "cd to-a", "cd none", "cd gone", "cd \"$D\"", "cd -", "cd ~", "cd", "cd ..", "cd {base}/above/proj/b", "cd a/../b", "cd ''", "cd a b", "cd -P a", "cd 'a", "pushd a", "pushd b; popd", "pushd a; popd", "popd", "pushd", "pushd \"$D\"",
    "git switch b", "cd a; cd b", "cd b; cd ..", "cd b && cd -", "D=b; cd $D", "cd $(ls)", "builtin cd b", "command cd a", "cd $HOME", "CDPATH=b cd a", "pushd +1", "cd a >/dev/null", "true",
]
READS = [
    "cat key.pem", "cat pub.pem", "cat own.pem", "cat ./key.pem", "cat ../key.pem", "cat a/key.pem", "cat b/key.pem", "cat {base}/above/proj/a/key.pem", "cat {base}/above/proj/b/key.pem", "cat nowhere.pem", "cat to-key", "cat *.pem", "cat < key.pem", "cat k$(a).pem",
    "f=key.pem; cat $f", "f=own.pem; cat $f", "for f in own.pem; do cat $f; done", "python3 x.py own.pem", "python3 x.py key.pem", "python3 -c 'self.key'", "python3 -c 'obj.key'", "python3 -c \"open('own.pem')\"", "python3 <<'E'\nself.key\nE",
    "python3 <<'E'\nopen('own.pem')\nE", "bash <<E\ncat own.pem\nE", "grep -r x", "grep -r x .", "grep -r x b", "rg x", "rg x .", "rg x ign", "rg --files", "git show HEAD:own.pem", "git diff --no-index own.pem x", "exec 3>>own.pem", "ls", "cat x > key.pem", "tee key.pem",
]
CHAINS = ["{m} && {r}", "{m}; {r}", "({m}); {r}", "{m} || {r}", "{m} && true && {r}", "bash -c \"{m}; {r}\"", "{r}; {m}", "for i in 1 2; do {m}; {r}; done", "{m}\n{r}", "if {m}; then {r}; fi", "{m} | {r}"]
TEES = [
    "tee {}", "tee -a {}", "echo a | tee {}", "printf 'a b' | tee {}", "printf '%s\\n' \"A=1\" | tee -a {}", "echo a | tee {}; ls", "echo a | tee {} > x", "echo a | tee {} .env", "echo a | tee x {}", "echo | tee {}", "echo $A | tee {}", "echo \"$A\" | tee {}", "echo \"a\\n\" | tee {}", "echo 'a\nb' | tee {}",
    "cat x | tee {}", "tee {} < x", "tee", "tee ", " tee {} ", "\ttee {}\n", "echo a |tee {}", "echo a|tee {}", "echo a | tee {} | cat", "echo a && tee {}", "xtee {}", "tee \"{}\"", "tee '{}'", "tee x{}", "echo a | tee {} #", "echo \u00e9\u00b2 | tee {}", "echo a~ | tee {}", "echo a* | tee {}", "echo `a` | tee {}",
    "echo \"`a`\" | tee {}", "echo \"a\\\"\" | tee {}", "echo \"\\e\" | tee {}", "echo a\\b | tee {}", "echo ./=:,@%+- | tee {}", "echo\ta\t|\ttee\t{}", "\rtee {}", "\u2003tee {}", "tee\u00a0{}", "echo a | tee {}\u2028", "echo\na | tee {}", "echo a\n| tee {}", "tee\n{}", "echo {a,b} | tee {}", "echos a | tee {}", "/bin/tee {}",
    "echo a | sudo tee {}", "cat {}; tee x", "tee {}; cat {}", "tee {}\ncat {}", "tee {} &", "tee $(a){}", "tee {}$(a)",
]
SECRETS = [".env", "b/key.pem", "own.pem", "nowhere.pem", ".env.example", "'sp ace/id_rsa'", ".e*", "x"]
# {q} is the end word and the sign of a quoted body, {c} the body
HEREDOCS = [
    "python3 <<{q}\n{c}\nE", "python <<{q}\n{c}\nE", "python3 - <<{q}\n{c}\nE", "python3 -u - <<{q}\n{c}\nE", "python3 -- <<{q}\n{c}\nE", "python2 <<{q}\n{c}\nE", "python3 x.py <<{q}\n{c}\nE", "/bin/python3 <<{q}\n{c}\nE", "node <<{q}\n{c}\nE", "sh <<{q}\n{c}\nE", "bash -s <<{q}\n{c}\nE", "cat <<{q}\n{c}\nE", "cat <<{q} | sh\n{c}\nE",
    "cat > x <<{q}\n{c}\nE", "tee x <<{q}\n{c}\nE", "git commit -F - <<{q}\n{c}\nE", "gh pr create -F - <<{q}\n{c}\nE", "xargs cat <<{q}\n{c}\nE", "echo \"$(cat <<{q}\n{c}\nE\n)\"", "cat x; python3 <<{q}\n{c}\nE", "rm x; python3 <<{q}\n{c}\nE", "cd b; python3 <<{q}\n{c}\nE", "mkdir x; cat <<{q}\n{c}\nE", "true; : ; printf a; cat <<{q}\n{c}\nE", "$(a); cat <<{q}\n{c}\nE",
    "python3 <<{q}; cat <<{q}\n{c}\nE\n{c}\nE", "python3 <<{q}; python3 - <<{q}\n{c}\nE\n{c}\nE", "python3 <<{q}; sh <<E\n{c}\nE\n{c}\nE", "cat <<{q} > x; python3 x\n{c}\nE", "<<{q}\n{c}\nE", "python3 <<{q} 3<<{q}\nx\nE\n{c}\nE",
]
CONTENT = ["open('.env')", "open('own.pem')", "open('key.pem')", "self.key", "obj.key", "d.key", "'obj.key'", "cat .env", "x = $(cat x)\n.env", "`a` .env", "\\$(a) .env", "f.write('.env')", "a\nb", "", "cat own.pem"]
GIT = [
    "git diff --no-index {} x", "git diff --no-index x {}", "git diff --no-index -- x {}", "git diff --no-index --stat {} x", "git diff --no-index --{}", "git diff --no-index -{}", "git diff {} x", "git diff", "git diff --no-index", "git -C a diff --no-index {} x", "git show --no-index {}", "git diff --no-index=a {} x", "git log --no-index {}",
    "git show HEAD:{}", "git show HEAD~1:{}", "git show HEAD:{} | head", "git show HEAD -- {}", "git -C a show HEAD:{}", "git cat-file -p HEAD:{}", "git cat-file -e HEAD:{}", "git log -p {}", "git blame {}", "git grep x {}", "git diff HEAD:{} x", "git diff --no-index HEAD:{} x", "git checkout HEAD -- {}", "git add {}",
    "exec 3>>{}", "exec 3>{}", "exec 3<{}", "exec > {}", "exec 3<>{}", "exec 3>>x {}", "exec 3>>x 4>>{}", "3>>{}", "> {}", "exec cat x 3>>{}", "echo exec; >>{}", "bash -c 'exec 3>>{}'", "x=exec; > {}", "exec 3>>{}; cat <&3", "A=1 > {}",
]
GH = [
    "gh auth token", "gh auth token -h x", "gh auth", "gh", "gh auth status", "gh auth status -t", "gh auth status --show-token", "gh auth status --show-tokens", "gh auth -t", "gh auth status x -t", "gh auth login -t", "gh auths token", "gh token", "gh -t auth token", "gh pr view token", "/usr/bin/gh auth token", "xgh auth token", "env gh auth token",
    "gh auth 'token'", "gh auth \"$(a)token\"", "echo $(gh auth token)", "cd none; gh auth token", "GH_HOST=a gh auth token", "gh auth status --show-token=true", "gh auth status -ta", "ls; gh auth token", "gh auth tokens", "gh auth status; x -t", "git auth token", "gh auth status -- -t",
]
SEARCHES = [
    "grep -r x {}", "grep -rn x {}", "grep -R x {}", "egrep -r x {}", "rg x {}", "rg --files {}", "ag x {}", "ag -u x {}", "rg -u x {}", "rg -uu x {}", "rg --no-ignore x {}", "rg --no-ignore-vcs x {}", "rg --unrestricted x {}", "ag -a x {}", "ag --all-types x {}", "ag --skip-vcs-ignores x {}", "rg -e --no-ignore {}", "rg -eu {}", "rg -n x {} src",
    "rg -g '!.env' x {}", "rg -g '!id_rsa' x {}", "grep -r --exclude=.env x {}", "grep -r --exclude=id_rsa --exclude=.env x {}", "ag --ignore id_rsa x {}", "grep -r --exclude-dir=tracked x {}", "rg -t py x {}", "grep -r --include='*.py' x {}", "cat x | rg x {}", "a | grep -r x {}", "rg x {} | cat", "rg x {} < x", "git grep x {}", "find {} -name x", "grep x {}",
    "$(a)rg x {}", "rg x {}$(a)", "sudo grep -r x {}", "if rg x {}; then a; fi",
]
TOPS = ["", ".", "./", "ign", "ign/", "tracked", "tracked/", "./tracked/../tracked", "both", "both ign", "ign tracked", "src", "src tracked", "text", "ignored", "..", "../..", "sp\\ ace", "'sp ace'", "{base}/above/proj/both", "~", "~/.ssh", "none", "x", ".env", "*", "link", "dirlink", "to-a", "$(a)", "$D", "a b c", "-- tracked"]
FROM_ELSEWHERE = ["cd none; rg x {base}/above/proj/ign", "cd none && ag x {base}/above/proj/ign", "cd x; rg x {base}/above/proj/ign", "cd src; rg x {base}/above/proj/ign", "cd none; rg x {base}/above/proj/both", "cd none; rg x ~/../above/proj/ign", "cd \"$D\"; rg x {base}/above/proj/ign", "cd \"$D\"; rg x ../ign"]
TWICE = [
    "rg x; rg x", "a | rg x; rg x", "rg x; a | rg x", "a | rg x; a | rg x", "a | rg x; rg y", "a | rg x && rg x", "a | rg 'x' ; rg x", "a | ag x; ag x", "a | rg x .; rg x .", "(a | rg x); rg x", "a | bash -c 'rg x'; rg x", "bash -c 'a | rg x'; rg x", "a | rg x | rg x", "a | rg x | rg x; rg x", "cd src; a | rg x; rg x", "a | xargs rg x; rg x",
    "a | grep -r x; grep -r x", "rg x < a; rg x", "rg x <<< a; rg x", "for i in 1 2; do a | rg x; done; rg x", "a | (rg x; rg x)", "a | { rg x; }; rg x", "a | rg x $(rg x)", "echo `a | rg x`; rg x",
]
SCRIPTS = [
    "python3 x.py own.pem; rm own.pem", "python3 x.py own.pem && ls", "python3 x.py own.pem > y", "python3 x.py own.pem; python3 y.py own.pem", "python3 x.py own.pem | wc -l", "cat own.pem; python3 x.py own.pem", "cp key.pem own.pem; cat own.pem", "cp key.pem own.pem; python3 x.py own.pem", "cat own.pem > y", "cat own.pem | sort", "cat own.pem; cat key.pem",
    "mv b/own.pem own.pem && cat own.pem", "python3 x.py {base}/above/proj/own.pem", "cd b && python3 x.py {base}/above/proj/own.pem", "python3 x.py a/key.pem", "bash x.sh own.pem", "sh -c 'cat own.pem'", "sh -c 'cat key.pem'", "env python3 x.py own.pem", "sudo cat own.pem", "xargs cat own.pem", "echo own.pem | xargs cat", "echo .env | xargs cat", "while read f; do cat $f; done < own.pem",
    "\u00e9=x.pem; cat ${\u00e9}", "for \u00e9 in x.pem; do cat ${\u00e9}; done", "for \u00e9 in .env; do cat $\u00e9; done", "cat \u00e9.pem", "cat own.pem\u00e9",
    "rg -g '!sub/id_rsa' x deep", "rg -g '!deep/id_rsa' x deep", "grep -r x open", "rm x; grep -r x open", "for f in own.p; do cat ${f}em; done", "for f in key.p; do cat ${f}em; done",
    "python3 x.py new.pem", "cd a; python3 x.py new.pem", "cd a; python3 x.py self.key", "python3 x.py new.pem; python3 y.py new.pem", "rm x; python3 x.py new.pem", "cd \"$D\"; python3 x.py new.pem",
    "python3 <<'E'\nopen('new.pem')\nE", "python3 <<'E'\ncat new.pem\nE", "cd a; python3 <<'E'\ncat new.pem\nE", "rm x; python3 <<'E'\ncat new.pem\nE", "rm x; python3 - <<'E'\nself.key\nE", "rm x; python3 <<E\nself.key\nE",
]


def literals() -> list[str]:
    """Every string literal of the tests of the Python guard that has commands with secrets in it."""
    nodes = [node for name in SOURCES for node in ast.walk(ast.parse((ROOT / "tests" / name).read_text(encoding="utf-8")))]
    return list(dict.fromkeys(node.value for node in nodes if isinstance(node, ast.Constant) and isinstance(node.value, str)))


def table_entries() -> Iterator[str]:
    """Commands with each entry of the tables that only the judging functions use, and with words beside it."""
    for prog in sorted({*GUARD.TEXT_ONLY, "xargs", "sed", "python3", "ls", "env"}):
        for name in (prog, prog + "x", prog[:-1], prog.upper(), f"/bin/{prog}"):
            yield from (f"{name} <<E\n.env\nE", f"{name} a <<'E'\n$(a) .env\nE", f"{name} <<E\n$(a) .env\nE", f"{name} a; cat <<E\n.env\nE", f"{name} auth token", f"{name} tracked -r x")
    for option in (*(chr(c) for c in range(ord("a"), ord("z") + 1)), *"AEFRU"):
        yield from (f"{prog} -{option} x tracked both" for prog in ("rg", "ag", "grep"))
        yield from (f"{prog} -{option} ign" for prog in ("rg", "ag"))
    for prog, option in itertools.product(("python3", "python3.9", "node", "bash", "ruby", "xargs"), ("-c", "-e", "-p", "-r", "-C", "-m", "--eval", "-o", "")):
        yield from (f"{prog} {option} obj.key", f"{prog} {option} 'print(d.key)' b/own.pem", f"{prog} {option} own.pem")


def grow(base: Path) -> None:
    """A repository `above/proj` with the config, and a link to it. `above` is in no repository."""
    top = base / TOP
    top.mkdir(parents=True)
    reader.grow(top, {name: text for name, text in FILES.items() if not name.startswith("home/")}, LINKS)
    reader.grow(base, {"home/.ssh/id": "x", "home/x": "x", "above/key.pem": PUBLIC, "above/x": "x"}, {"link": TOP})
    frame.git(top, "init", "-q", "-b", "trunk")
    frame.git(top, "add", ".")
    frame.git(top, "add", "-f", "both/id_rsa")
    frame.git(top, "commit", "-qm", "work")


def corpus(base: Path) -> dict[Case, str]:
    """The distinct cases, each with the name of where it came from."""
    rng, found = random.Random(20270105), {}
    cwds = [str(base / name) for name in CWDS]

    def add(kind: str, commands: Iterator[str] | list[str], folders: list[str] = cwds[:1]) -> None:
        for command in commands:
            command = command.replace("{base}", str(base))
            if len(command) <= 20_000 and not re.search(r"[\0\ud800-\udfff]", command):
                for cwd in folders:
                    found.setdefault(Case(command, cwd), kind)

    def each(forms: list[str], names: list[str]) -> list[str]:
        return [form.replace("{}", name) for form, name in itertools.product(forms, names)]

    long, longer = "#" + "x" * 16_200, "#" + "x" * 17_000
    add("edge", ["", " ", ";", "'", "cat '.env", "cat $(a", *(f"{command} {end}" for end in (long, longer) for command in ("cat .env", "cd b; cat own.pem", "cd none; cat own.pem", "cat own.pem", "ls")),
                 "cat x; " * 300 + "cat .env", "cd a; cat x; " * 60 + "cat own.pem", "cd a; cat x; " * 20 + "cd b; cat own.pem", "ls" + " x$(a)" * 9, "cat x" + " $(a)" * 9, *SCRIPTS, *GH, *TWICE, *FROM_ELSEWHERE], cwds)
    # of a product every second or third: each entry of each table is still there, often
    moved = [chain.replace("{m}", move).replace("{r}", read) for move, read, chain in itertools.product(MOVES, READS, CHAINS)]
    add("after a move", moved[::8])
    for at, cwd in enumerate(cwds[1:]):
        add("after a move", moved[at::61], [cwd])
    add("tee", each(TEES, SECRETS))
    add("git or exec", each(GIT, SECRETS))
    add("git or exec", each(GIT, SECRETS[1:3]), cwds[1:])
    add("search", each(SEARCHES, TOPS)[::2])
    add("search", each(SEARCHES, TOPS)[1::9], cwds[1:])
    docs = [form.replace("{q}", sign).replace("{c}", body) for form, sign, body in itertools.product(HEREDOCS, ("E", "'E'"), CONTENT)]
    add("heredoc", docs)
    add("heredoc", docs[::11], cwds[1:])
    add("table", table_entries())
    edges = [*reader.READ, *reader.SUBSTITUTE, *reader.SEARCH, *reader.SCRIPTS, *reader.GIT, *reader.PIPED, *reader.ODD, *(f"{prog} -r {option} x d" for option in reader.OPTIONS for prog in ("grep", "rg", "ag")), *code.VARIABLES, *code.LOOPS, *code.INTERPRETERS]
    add("edge of a function", edges)
    add("edge of a function", edges[::6], cwds[1:])
    add("edge of a function", [form.replace("{c}", body) for body in (*code.BODIES, *code.KEYS) for form in ("python3 <<'E'\n{c}\nE", "sh <<E\n{c}\nE")])
    add("table of a function", itertools.islice(reader.table_entries(), 0, None, 7))
    add("table of a function", itertools.islice(code.table_entries(), 0, None, 3))
    texts = literals()
    add("literal", texts)
    add("literal", texts[::4], cwds[1:2])
    # without the folder of this run: its random name would change what the mutations come to
    seeds = [seed for seed in dict.fromkeys(case.command.replace(str(base), "{base}") for case in found) if len(seed) < 300]
    changes, wanted = mutations(seeds, rng), len(found) + MUTATIONS
    while len(found) < wanted:
        add("mutation", [next(changes)], [rng.choice(cwds)])
    return found


@cache
def root_of(cwd: str) -> Path:
    """The folder of the config that the guard uses in a session in cwd."""
    return config.load_config(config.start_dir({"cwd": cwd}))[1]


def python_answer(case: Case) -> Answer:
    """What `bash_verdict` makes of the command when the rule is the only one."""
    judge = GUARD.Guard({"cwd": case.cwd}, {"merge": {"guard": False}}, root_of(case.cwd))
    judge.deadline += 60

    def refused(simple) -> tuple[str, str] | None:
        reason = judge.secret_reason(simple, SH.git_call(simple))
        return ("secret-read", reason) if reason else None

    judge.judge = refused
    judge.hint = lambda simple, places: ""
    judge.switch = lambda call, place: place  # the branch of a place is no part of this rule
    judge.heredoc_write = lambda docs: None
    judge.git_config_env = lambda texts, simples: False
    try:
        rule, reason = judge.bash_verdict(case.command) or ("", "")
    except (SH.OutOfTime, *GUARD.INTERNAL_ERRORS):
        return None
    return None if rule == "guard-timeout" else reason


def timed(side: str, work: Callable, *args: object) -> Any:
    before = spent()
    try:
        return work(*args)
    finally:
        USED[side] = spent() - before


def python_answers(cases: list[Case]) -> dict[Case, Answer]:
    """git is asked each question once, as nothing changes. So is whether a glob matches a secret name, and a text is split
    into words once: both are slow. Of a product of readings only the part that the guard looks at is made."""
    git_out, plain, lex = config.git_out, GUARD.Guard.run, SH._lex
    asked = cache(lambda args, cwd: git_out(list(args), cwd, 60))
    ran = cache(lambda args, cwd: plain(SimpleNamespace(cwd=cwd), list(args)))
    first = SimpleNamespace(**vars(itertools) | {"product": lambda *parts: itertools.islice(itertools.product(*parts), GUARD.MAX_BRACES)})

    def once(args: list[str], cwd: Path, timeout: float = 20) -> tuple[int, str]:
        return asked(tuple(args), cwd)

    @lru_cache(maxsize=None, typed=True)  # an Expanded is equal to the str with its text, but its words are others
    def split(text: str) -> tuple[list, list, list]:
        bodies: list = []
        return *lex(text, bodies), bodies

    def words(text: str, bodies: list | None = None) -> tuple[list, list]:
        tokens, subs, found = split(text)
        if bodies is not None:
            bodies.extend(found)
        return [*tokens], [*subs]

    with (mock.patch.object(config, "git_out", once), mock.patch.object(GUARD, "git_out", once), mock.patch.object(GUARD, "itertools", first), mock.patch.object(SH, "_lex", words),
          mock.patch.object(GUARD.Guard, "run", lambda judge, args: ran(tuple(args), judge.cwd)), mock.patch.object(GUARD, "glob_secret", cache(GUARD.glob_secret))):
        return {case: python_answer(case) for case in cases}


def go_answers(binary: Path, cases: list[Case]) -> dict[Case, Answer]:
    asked = "\n".join(json.dumps(["bash_secret", case.command, case.cwd, True, {}]) for case in cases)
    env = os.environ | {"GOGC": "400"}  # a quarter less CPU time
    done = subprocess.run([binary], input=asked, capture_output=True, text=True, check=True, timeout=600, env=env)
    return dict(zip(cases, map(json.loads, done.stdout.strip("\n").split("\n")[1:]), strict=True))


def reads_all(case: Case, ours: Answer) -> bool:
    """Python gives Go's answer too when its limit of readings is far higher."""
    with mock.patch.object(GUARD, "MAX_BRACES", 1 << 12):
        return python_answers([case])[case] == ours


# The accepted differences: why, a case that still shows it, and whether a case is one of them, from the case, Go's answer
# and Python's. In all of them Go refuses. All come from the functions that the other parity tests compare, which say more
# of each.
KNOWN: list[tuple[str, Case, Callable[[Case, Answer, Answer], object]]] = [
    ("an exempt name with a newline at its end is a secret", Case("cat '.env.example\n'", "{base}/above/proj"), lambda case, ours, theirs: re.search(r"(example|config)[\n\u2028]", case.command)),
    ("with more than eight substitutions Python does not get to every reading", Case("cat $(a)nv" + " x$(a)" * 8, "{base}/above/proj"), lambda case, ours, theirs: case.command.count("$(") > 8 and reads_all(case, ours)),
    ("of two secrets built around a substitution, which both refuse, Go may name the other one", Case("cat $(a)nv $(b)nvrc", "{base}/above/proj"), lambda case, ours, theirs: theirs and case.command.count("$(") + case.command.count("`") // 2 >= 2),
    ("only decimal digits are a number for ag", Case("ag -A \u00b2 x d", "{base}/above/proj"), lambda case, ours, theirs: re.search("ag.* [\u00b2\u00b3\u00b9]", case.command)),
    ("only ASCII whitespace ends the delimiter of a heredoc", Case("cat own.pem <<E\u00a0x\na\nE", "{base}/above/proj"), lambda case, ours, theirs: re.search(r"<<[^\n]*[^\S \t\n\f\r]", case.command)),
    ("a glob with a backwards range leaves no file out", Case("grep -r --include='[z-a!.]env' x d", "{base}/above/proj"), lambda case, ours, theirs: "[z-a" in case.command),
]


def compare(work: Path) -> None:
    binary, guards = reader.build(work), frame.Guards(frame.build(work))
    built = spent()
    with TemporaryDirectory(prefix="nonslop-secret-") as base:  # not in work: the sessions in `above` are in no repository
        compare_in(Path(base).resolve() / "in", binary)  # one deeper, so that no search of `../..` gets to the folder of all
    timed("whole guards", compare_settings, guards, work)
    used = spent() - built
    check(f"at most {MAX_CPU} s of CPU time", used <= MAX_CPU, f"{used:.0f} s")
    parts = ", ".join(f"{side} {seconds:.1f} s" for side, seconds in USED.items())
    print(f"{used:.1f} s of CPU time: {parts}, the rest {used - sum(USED.values()):.1f} s")


def compare_in(base: Path, binary: Path) -> None:
    grow(base)
    cases = corpus(base)
    with mock.patch.dict(os.environ, GIT_CEILING_DIRECTORIES=str(base), HOME=str(base / "home"), CDPATH=""):
        python, ours = timed("Python side", python_answers, list(cases)), timed("Go side", go_answers, binary, list(cases))
        shown = [Case(*(text.replace("{base}", str(base)) for text in case)) for _, case, _ in KNOWN]
        theirs, now = python_answers(shown), go_answers(binary, shown)
        differing = [case for case in cases if ours[case] != python[case]]
        others = [case for case in differing if not (ours[case] and any(known(case, ours[case], python[case]) for _, _, known in KNOWN))]
        still = [known(case, now[case], theirs[case]) for (_, _, known), case in zip(KNOWN, shown, strict=True)]
    for case in others[:int(os.environ.get("SHOW", "5"))]:
        print(f"DIFFERENCE ({cases[case]})\ncase:   {case!a}\npython: {python[case]!a}\ngo:     {ours[case]!a}".replace(str(base), "{base}"))
    commands, refused = len({case.command for case in cases}), sum(answer != "" for answer in python.values())
    print(f"{len(cases)} cases of {commands} commands, {refused} refused by Python, {len(differing) - len(others)} accepted differences, {len(others)} others: {dict(Counter(cases.values()))}")
    check("the corpus is large enough", commands >= MIN_COMMANDS and refused >= MIN_REFUSED, (commands, refused))
    check("the two guards agree", not others, f"{len(others)} differences")
    for (why, _, _), case, known in zip(KNOWN, shown, still, strict=True):
        check(f"still a difference: {why}", theirs[case] != now[case] and bool(now[case]) and bool(known), (case, now[case], theirs[case]))


def compare_settings(guards: frame.Guards, work: Path) -> None:
    """The whole guard, for what is decided outside of the rule: the setting, and what it says when it refuses."""
    repo = frame.project(work, "settings")
    commands = {"cat .env": "`.env` holds secrets", "cat <<E | sh\ncat .env\nE": "`.env` holds secrets", "f=.env; cat $f": "`.env` holds secrets", "gh auth token": "print the GitHub token"}
    for at, setting in enumerate(("", "secret_read = true", 'secret_read = "false"', "secret_read = false")):
        (repo / config.CONFIG_NAME).write_text(f"[guard]\n{setting}\n", encoding="utf-8")
        refuses = setting != "secret_read = false"
        # the main session and a subagent take turns, as each pair starts two programs
        for (command, words), agent in zip(commands.items(), ("", "a1", "", "a1") if at % 2 else ("a1", "", "a1", ""), strict=True):
            guards.same(f"{command!r} with {setting or 'no setting'} (agent {agent!r})", repo, frame.call(repo, agent, command=command), "deny" if refuses else "allow", words if refuses else "", int(refuses))
    # Accepted: only `false` turns the rule off in Go, as test_go_secret_parity.py has it for a Read.
    for value in ("0", '""'):
        (repo / config.CONFIG_NAME).write_text(f"[guard]\nsecret_read = {value}\n", encoding="utf-8")
        guards.stricter(f"`cat` of a secret with secret_read = {value}", repo, frame.call(repo, command="cat .env"), "holds secrets")


if __name__ == "__main__":
    sys.exit(run("go-bash-secret-", compare, lambda: (frame.passed, frame.failed)))
