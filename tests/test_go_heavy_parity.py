"""The Go rules heavy-build and stdin-wait against the Python ones (`heavy_verdict` and `stdin_verdict` in
plugin/scripts/guard.py): the same tables, and for every command of a corpus that is the same on every run the same whole
reason, or none, in the main session and in a subagent. The corpus is named edge cases, every entry of the tables of
either side, the string literals of tests/test_machine.py and tests/test_guard_stdin.py, and mutations of all those.
KNOWN lists the differences that are accepted. No command of the corpus is run: both sides only read it.

Then whole calls to both guards: the kinds of machine.toml, and calls with a field that is missing or of an odd type.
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
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import guard_diff
import test_go_guard_frame as frame
from harness import PLUGIN, ROOT, run
from test_go_polling_parity import ask, count_differences
from test_go_shell_parity import FAILED, PASSED, check, encoded, mutated

sys.path.insert(0, str(PLUGIN / "scripts"))
guard = importlib.import_module("guard")

M, SH = guard.machine, guard.SH

MUTATIONS = 20_000
MIN_COMMANDS = 10_000
MIN_REFUSED = {"heavy-build": 5_000, "stdin-wait": 1_200}
MAX_CPU = 60  # seconds, of this test and the programs it starts
LONGEST = 5_000  # characters of a mutation

BUILDS = [
    "gradle", "./gradlew", "/opt/x/mvn", "mvn", "cargo", "cargo test", "/a/cargo test", "gradle/ build", "gradlew/", "./mvn clean", "gradlex", "xgradle", "cargo-test", "mvnw", "mvnd", "GRADLE",
    "cargo +nightly --config a=b test", "cargo +nightly test", "cargo +a +b test", "cargo -q test", "cargo -- test", "cargo --config test", "cargo --config", "cargo fmt", "cargo tests", "cargo ''", "cargo '' test",
    "gradle tasks", "gradle :app:dependencies --configuration x", "gradle :app:dependencies :app:test", "gradle :", "gradle a:", "gradle app:tasks", "gradle tasks:app", "gradle tasks build", "gradle build tasks",
    "gradle $T", "gradle '$T'", "gradle '`'", "gradle tasks $T", "gradle tasks --all=`a`", "gradle -h $T", "gradle $(a)", "gradle tasks $(a)", "gradle --stop", "gradle -x --stop", "gradle -x a", "gradle -x a --stop",
    "gradle ''", "gradle -- tasks", "gradle - tasks", "gradle --configuration tasks", "gradle --configuration tasks build", "gradle --tests tasks", "gradle -q", "gradle --help build", "gradle -p a test", "gradle -p",
    "gradle --configuration a test", "mvn --configuration help:x a", "mvn -pl a", "mvn -pl a b",
    "mvn help:effective-pom", "mvn help:", "mvn help:a.b", "mvn xhelp:a", "mvn help:a:b", "mvn 'help:é'", "mvn 'help:a b'", "mvn dependency:tree", "mvn dependency:list", "mvn dependency:trees", "mvn dependency:get",
    "mvn dependency:tree dependency:list", "mvn dependency:tree install", "mvn install", "mvn tasks", "mvn -v", "mvn -v install", "mvn -B -pl a verify", "mvn help", "mvn 'help:a`b`'", "mvn",
    "gradle écommand -v", "gradle Acommand -v", "gradle 1command -v", "gradle a_command -v", "gradle a.command -v", "gradle a-command -v", "gradle a/command -v", "gradle a+command -v",
    "/a/cargo +nightly test", "/opt/x/mvn -pl a b",
]
AROUND = [
    "{build}", "FOO=1 timeout 600 {build}", "FOO=1 {build}", "env A=1 {build}", "xargs {build}", "xargs -n 1 {build}", "echo a | xargs {build}", "nice xargs command {build}", "command -v {build}", "command -V {build}",
    "command -pv {build}", "command -p {build}", "command {build}", "command\t-v {build}", "command -- {build}", "command -v a; {build}", "{build}; command -v gradle", "xcommand -v {build}", "./command -v {build}",
    "/usr/bin/command -v {build}", "a.command -v {build}", "A=/command -v {build}", "A=/command timeout -v {build}", "écommand -v {build}", "+command -v {build}", "(command -v {build})", "command -v command -v {build}", "command -x -v {build}", "command -x {build}",
    "command \\\n-v {build}", "'command' -v {build}", "command -pvp {build}", "command --no-v {build}", "timeout -v 5 {build}", "timeout -v 5 command {build}", "command timeout -v 5 {build}", "sudo -u command -v {build}",
    "nonslop heavy -- {build}", "nonslop heavy {build}", "sh -c '{build}'", "bash -lc \"{build}\"", "sh -c 'sh -c \"{build}\"'", "echo $({build})", "echo `{build}`", "echo '{build}'", "echo {build}", "a=$({build})",
    "bash <<E\n{build}\nE", "cat <<E\n{build}\nE", "cat <<E\n$({build})\nE", "cat <<'E'\n$({build})\nE", "{build} &", "if {build}; then a; fi", "{{ {build}; }}", "! {build}", "time {build}", "exec {build}", "uv run {build}", "npx {build}",
    "find . -exec {build} \\;", "find . -execdir {build} {{}} +", "find . -ok {build} ';'", "find . -okdir {build}", "find . -exec a \\; -exec {build} \\;", "find . -exec {build} \\; -exec gradle a \\;", "find . -exec", "find . -execs {build} \\;",
    "find . -exec a \\; {build}", "find . -exec a + {build}", "xfind . -exec {build} \\;", "/usr/bin/find . -exec {build} \\;", "find/ . -exec {build} \\;", "sudo find . -exec timeout 5 {build} \\;", "find . -exec A=1 {build} \\;",
    "find . -exec sh -c '{build}' \\;", "find . -exec sh -c \"echo 'a'; {build}\" \\;", "find . -exec command -v {build} \\;", "find . -exec find . -exec {build} \\; \\;", "find . -exec nonslop heavy -- {build} \\;", "find . -exec if {build} \\;",
    "{build}; {build}", "{build}; gradle a", "cargo build && {build}", "a {build}", "{build} > cat", "{build}; cat", "cat; {build}",
]
CATS = [
    "cat", "cat -n", "cat -", "cat file", "cat -nA -", "cat -n1", "cat -é", "cat ''", "cat --", "cat -- a", "cat --help", "cat --version", "cat -n --help", "/bin/cat", "/usr/bin/cat", "./cat", "ccat", "bat", "'cat'", "c'a't", "$cat", "cat $f", "cat $(a)",
    "cat > f", "cat>f", "cat 2>&1", "cat < f", "cat <f", "0<f cat", "cat <<< a", "cat <> f", "cat <&3", "cat < <(a)", "cat <(a)", "cat >(a)", "A=1 cat", "A=1 B=2 cat -n", "1A=1 cat", "sudo cat", "time cat", "! cat", "exec cat", "command cat", "true",
]
CAT_PLACES = [
    "{cat}", "a | {cat}", "a |& {cat}", "a |\n{cat}", "a |\n\n{cat}", "a | b | {cat}", "a | b; {cat}", "{cat} | a", "{cat} &", "{cat}; a", "{cat}\na", "{cat} && a", "a && {cat}", "a && {cat} &", "a || {cat} || b", "a; {cat} & b", "a & {cat}", "a && b &&\n{cat}",
    "({cat})", "(a; {cat})", "(a); {cat}", "(a; (b); {cat})", "{{ {cat}; }}", "{{ a; }}; {cat}", "{{ {{ a; }}; {cat}; }}", "if {cat}; then a; fi", "if a; then b; fi; {cat}", "if a; then {cat}; fi", "if a; then b; else {cat}; fi",
    "while {cat}; do a; done", "while a; do b; done; {cat}", "until a; do {cat}; done", "until a; do b; done; {cat}", "for x in a; do b; done; {cat}", "for x in a; do {cat}; done", "select x in a; do b; done; {cat}", "[[ -f a ]] && {cat}", "[[ a && b ]]; {cat}", "[[ a || {cat} ]]",
    "[[ a ]]; if b; then {cat}; fi", "! {{ {cat}; }}", "done; {cat}", "}}; {cat}", "fi; {{ {cat}; }}",
    "exec < f; {cat}", "exec > f; {cat}", "exec; {cat}", "exec <<E\na\nE\n{cat}", "cat() {{ a; }}; {cat}", "cat () {{ a; }}; {cat}", "function cat {{ a; }}; {cat}", "function cat b {{ a; }}; {cat}", "function cat; {cat}", "function f {{ a; }}; {cat}", "function f {{ {cat}; }}", "function {cat}", "f() {{ {cat}; }}",
    "f() {{ a; }}; {cat}", "coproc {cat}", "coproc N {{ a; }}; {cat}", "coproc {{ {cat}; }}", "coproc a; {cat}", "case a in b) {cat};; esac", "case a in b) c;; esac; {cat}", "a case; {cat}", "{cat}; case a in b) c;; esac",
    "echo $'a'; {cat}", "echo '$'; {cat}", "echo \"$\"'a'; {cat}", "{cat} <<E\na\nE", "{cat} <<E", "{cat} <<'E'\na\nE", "{cat} <<\\E\na\nE", "{cat} <<\"E\"\na\nE", "{cat} <<'E F'\na\nE F", "{cat} <<$E\na\n$E", "{cat} <<E'F'\na\nEF", "{cat} <<-E\na\n\tE", "{cat} <<- E\na\nE",
    "a <<E; {cat}\nb\nE", "a <<E\nb\nE\n{cat}", "a <<E | {cat}\nb\nE", "a <<E && {cat}\nb\nE", "a <<É\nb\nÉ\n{cat}", "a <<E\u00a0\nb\nE\u00a0\n{cat}", "a <<'É'\nb\nÉ\n{cat}", "a <<\"E F\"\nb\nE F\n{cat}", "a <<E\x1c\nb\nE\n{cat}", "a <<E>f\nb\nE\n{cat}", "a <<E#\nb\nE#\n{cat}", "a <<\n{cat}",
    "a <<E\x0b\nb\nE\n{cat}", "a <<E\x85\nb\nE\n{cat}", "a <<E_F\nb\nE_F\n{cat}", "a <<E.F\nb\nE.F\n{cat}", "a <<E| b\nE\n{cat}", "a <<E& b\nE\n{cat}", "a <<E<f\nE\n{cat}",
    "a |&\n{cat}", "{cat} &&\na &", "{cat} ||\na &", "{cat}\na &", "{cat} &&", "{cat} ||\n",
    "a << E\nb\nE\n{cat}", "(a <<E)\nb\nE\n{cat}", "{cat}; a <<E", "a <<E\u0663\nb\nE\u0663\n{cat}",
    "for while in a; do b; done; {cat}", "select while in a; do b; done; {cat}", "[[ while ]]; {cat}", "}}; for {cat}; do a; done",
    "a <<<b; {cat}", "a <<<<b; {cat}", "a <<<<<b; {cat}", "a <<E<<'F G'\nE\nF G\n{cat}", "a << b <<'c d'; {cat}", "echo $(a <<E\n)\nE\n); {cat}", "echo $(a <<<b); {cat}", "echo $(a); {cat}", "echo `a << E`; {cat}", "echo $({cat})", "echo \"$({cat})\"", "sh -c '{cat}'",
    "a '<<'; {cat}", "a '<< b'; {cat}", "# {cat}", "a # b\n{cat}", "\\\n{cat}", "{cat}\n", "\n\n{cat}", "{cat} ;", "{cat};;", ";{cat}", "a\r\n{cat}\r\n", "x={cat}", "{cat} {cat}", "echo {cat}; b", "{cat} > cat; a", "> f {cat}", "a > {cat}; b",
]
EDGES = [
    "", " ", ";", "\0", "gradle\0", "\ud800", "gradle \ud800", "./é/gradlew \udc80", "cat \udc80", "cat\ud800", "cat\u0663", "a <<\ud800\nb\n\ud800\ncat", "gradle build\r\n", "cat\r\n", "command -v\u00a0gradle", "comm\\\nand -v gradle",
    "sh -c " * 9 + "gradle", "cat <<A\n$(cat <<B\n$(cat <<C\n$(cat <<D\n$(gradle)\nD\n)\nC\n)\nB\n)\nA", "gradle a; ./gradlew a; /x/gradlew a; gradle a; cargo test; mvn; gradle b", "find", "find -exec", "find . -exec \\;", "find . -exec '' \\;",
    "gradle 'a\nb'", "gradle 'tasks\n'", "mvn 'help:a\n'", "gradle '--stop\n'", "find . -exec sh -c 'bash <<E\ngradle a\nE' \\;", "find . -exec sh -c 'gradle \"a b\"' \\;", "find . -exec gradle 'a '\\''b' \\;", "find . -exec é gradle \\;",
    "find . -exec sh -c '" + "$(" * 200 + "gradle a" + ")" * 200 + "' \\;",
]


def every_table_entry(tables: dict[str, list[str]]) -> Iterator[str]:
    """Commands that are judged differently when one side lacks an entry of `tables`, or has it in another one too."""
    options = sorted({entry for entries in tables.values() for entry in entries if entry.startswith("-")})
    words = sorted({entry for entries in tables.values() for entry in entries} - set(options))
    for program, heavy, light in (("gradle", "a", "tasks"), ("mvn", "a", "help:b"), ("cargo", "test", "fmt")):
        yield from (f"{program} {call}" for option in options for call in (
            option, f"{option} {heavy}", f"{option} {light}", f"{option} {heavy} {light}", f"{option} {light} {heavy}", f"{option} -v"))
        yield from (f"{program} {call}" for word in words for call in (word, f"a:{word}", f"{word} {heavy}", f"-q {word}"))
    yield from (f"cat {option}" for option in options)
    yield from (command for word in sorted({*words, *SH.KEYWORDS, *SH.HEADS}) for command in (
        f"{word} cat", f"{word} a; cat", f"{word}; cat", f"{{ {word}; cat", f"{{ {{ {word}; cat", f"{word} a ]]; cat", f"{word} gradle a"))


def literals() -> list[str]:
    """Every string literal of the tests of the two rules, also as what a command is made of there: its lines."""
    found = {}
    for name in ("test_machine.py", "test_guard_stdin.py"):
        nodes = ast.walk(ast.parse((ROOT / "tests" / name).read_text(encoding="utf-8")))
        found |= {node.value: True for node in nodes if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    return list(found)


def corpus(tables: dict[str, list[str]]) -> dict[str, str]:
    """The distinct commands, each with the name of where it came from."""
    rng = random.Random(20270101)
    found = dict.fromkeys(EDGES, "edge")
    for name, commands in (
            ("build", (around.format(build=build) for around, build in itertools.product(AROUND, BUILDS[:24]))), ("build", BUILDS),
            ("cat", (place.format(cat=cat) for place, cat in itertools.product(CAT_PLACES, CATS[:25]))), ("cat", CATS),
            ("literal", literals()), ("table entry", every_table_entry(tables))):
        found |= {command: name for command in commands if command not in found}
    seeds = list(found)
    wanted = len(found) + MUTATIONS
    while len(found) < wanted:
        command = rng.choice(seeds)
        for _ in range(rng.randint(1, 3)):
            command = mutated(command, rng.choice(seeds), rng)
        if len(command) < LONGEST:
            found.setdefault(command, "mutation")
    return found


def python_answer(command: str, subagent: bool = False) -> tuple[str, str, bool]:
    """The reason of the guard's `heavy_verdict`, else of its `stdin_verdict`, or "", then `heavy_kind` and `waiting_cat`."""
    try:
        hit = guard.Guard.heavy_verdict(SimpleNamespace(deadline=math.inf, subagent=subagent), command)
    except SH.OutOfTime:  # nested too deeply; any other error ends this test
        hit = guard.Guard.timeout_verdict()
    hit = hit or guard.Guard.stdin_verdict(command, False)
    return hit[1] if hit else "", M.heavy_kind(command.split(" ")) or "", guard.waiting_cat(command)


def go_answers(binary: Path, calls: list[tuple[str, bool]]) -> list[tuple[str, str, bool]]:
    answers = ask(binary, [{"command": encoded(command), "subagent": subagent} for command, subagent in calls])
    return [(base64.b64decode(given["reason"] or "").decode("utf-8", "surrogatepass"), given["kind"], given["waits"]) for given in answers]


Same = Callable[[str, tuple[str, str, bool], bool], bool]

# The accepted differences: why, a command that still shows it, and whether two answers differ only so.
KNOWN: list[tuple[str, str, Same]] = [
    ("Go takes the name of `gradle/.` for `.`; no system runs a program by such a path", "gradle/. build",
     lambda command, go, subagent: go == python_answer(re.sub(r"(?<=[a-z])(/+\.)+/*(?=\s|$)", "/x", command), subagent)),
]


def build(work: Path) -> Path:
    """The Go side. No Go toolchain, or a failed build, fails this test: it must never pass without comparing."""
    go = shutil.which("go") or "/usr/local/go/bin/go"
    binary = work / "heavydump"
    subprocess.run([go, "build", "-buildvcs=false", "-o", str(binary), "./cmd/heavydump"], cwd=ROOT, check=True, timeout=300)
    return binary


def python_tables() -> dict[str, list[str]]:
    long = [f"--{name}" for name in ("", *re.findall(r"[a-z-]{4,}", guard.CAT_READS.pattern))]
    names = ("INFO_ONLY", "CARGO_HEAVY", "CARGO_VALUE", "GRADLE_VALUE", "MAVEN_VALUE", "INFO_TASKS", "INFO_TASK_VALUE")
    return {**{name: sorted(getattr(M, name)) for name in names}, "CAT_READS": [name for name in long if guard.CAT_READS.fullmatch(name)],
            "BLOCK_OPENS": sorted(guard.BLOCK_OPENS), "BLOCK_CLOSES": sorted(guard.BLOCK_CLOSES)}


def compare(work: Path) -> None:
    binary = build(work)
    tables, python = ask(binary, [{"command": None}])[0]["tables"], python_tables()
    wrong = {name: sorted(set(tables.get(name, [])) ^ set(python.get(name, []))) for name in tables.keys() | python.keys()
             if name != "CAT_READS" and sorted(tables.get(name, [])) != python.get(name)}
    check("the two sides have the same tables", not wrong, f"entries of only one of them: {wrong}")

    commands = corpus({name: sorted({*tables.get(name, []), *python[name]}) for name in python})
    calls = list(itertools.product(commands, (False, True)))
    python_says = [python_answer(*call) for call in calls]
    heavy = {command for (command, _), says in zip(calls, python_says, strict=True) if says[0].startswith("heavy")}
    waits = {command for (command, _), says in zip(calls, python_says, strict=True) if says[2]}
    accepted, different = count_differences(commands, calls, go_answers(binary, calls), python_says, KNOWN, "subagent")
    print(f"{len(commands)} commands, heavy-build refuses {len(heavy)} and stdin-wait {len(waits)} of them, {len(calls)} comparisons, "
          f"{accepted} accepted differences, {different} others")
    refused = {"heavy-build": len(heavy), "stdin-wait": len(waits)}
    check("the corpus is large enough", len(commands) >= MIN_COMMANDS and all(refused[rule] >= least for rule, least in MIN_REFUSED.items()),
          (len(commands), refused))
    check("the two sides agree", different == 0, f"{different} differences")
    for (why, command, same), go in zip(KNOWN, go_answers(binary, [(command, False) for _, command, _ in KNOWN]), strict=True):
        check(f"still a difference: {why}", go != python_answer(command) and same(command, go, False), (command, go))


# a machine.toml, and whether both refuse a heavy build with it
MACHINE = {"enforce = false": False, "": True, "enforce = true": True, "enforce = 0": True, 'enforce = "false"': True, "enforce = [": True,
           "[profiles.a]\nenforce = false": True, "[profile.laptop]\nenforce = false": True, "enforce = false\n[profile.laptop]\nmax = 1": False}


def compare_machine_toml(guards: frame.Guards, work: Path) -> None:
    repo = frame.project(work, "machine")
    gradle = frame.call(repo, command="gradle a")

    def same(name: str, refused: bool, **env: str) -> None:
        words = ("heavy build without", 1) if refused else ("", 0)
        guards.same(f"a build with {name}", repo, gradle, "deny" if refused else "allow", *words, env={"NONSLOP_SIDE": "laptop", **env})

    def folder(name: str, text: bytes) -> str:
        file = work / name / "nonslop" / "machine.toml"
        file.parent.mkdir(parents=True)
        file.write_bytes(text)
        return str(work / name)

    for number, (text, refused) in enumerate(MACHINE.items()):
        same(f"machine.toml {text!r}", refused, XDG_CONFIG_HOME=folder(f"config{number}", text.encode()))
    same("no machine.toml", True, XDG_CONFIG_HOME=str(work / "none"))
    (work / "odd" / "nonslop" / "machine.toml").mkdir(parents=True)
    same("a folder as machine.toml", True, XDG_CONFIG_HOME=str(work / "odd"))
    locked = Path(folder("locked", b"enforce = false")) / "nonslop" / "machine.toml"
    locked.chmod(0)
    same("a machine.toml that may not be read", not os.access(locked, os.R_OK), XDG_CONFIG_HOME=str(work / "locked"))
    folder("home/.config", b"enforce = false")
    folder("machine/relative", b"")  # in the folder that both guards start in
    for base in ("", "relative"):
        same(f"XDG_CONFIG_HOME={base!r}", False, XDG_CONFIG_HOME=base, HOME=str(work / "home"))

    same("an empty HOME", True, XDG_CONFIG_HOME="", HOME="")
    with mock.patch.dict(frame.ENV), mock.patch.dict(os.environ, XDG_CONFIG_HOME=""):
        del frame.ENV["HOME"], os.environ["HOME"]
        same("HOME not set", M.enforced(), XDG_CONFIG_HOME="")  # the user's own home folder and machine.toml

    def differ(name: str, command: str, config: str, python: str, go: str) -> None:
        env, stdin = {"NONSLOP_SIDE": "laptop", "XDG_CONFIG_HOME": config}, frame.call(repo, command=command)
        got = [frame.ask(guard, stdin, repo, env)[0][:2] for guard in (frame.PYTHON, guards.go)]
        check(f"still a difference: {name}", all(reason.startswith(wanted) and bool(reason) == bool(wanted)
                                                 for (_, reason), wanted in zip(got, (python, go), strict=True)), got)

    # Accepted: Go reads every file with one reader, which lays the profile of this side over the file.
    both = folder("profile", b"enforce = false\n[profile.laptop]\nenforce = false")
    differ("only Go refuses a build when a [profile.laptop] has an `enforce` too", "gradle a", both, "", "nonslop: heavy build")
    # Accepted: the config reader of Go takes a byte order mark on purpose, as an editor may write one.
    marked = folder("marked", b"\xef\xbb\xbfenforce = false")
    differ("only Python refuses a build when machine.toml starts with a byte order mark", "gradle a", marked, "nonslop: heavy build", "")
    # Accepted: Python crashes on this file, so that it refuses each call and names no cause that helps.
    latin = folder("latin", b"enforce = false # \xff")
    for command, go in {"gradle a": "nonslop: heavy build", "ls": ""}.items():
        differ(f"Python crashes on a machine.toml that is no UTF-8, at {command!r}", command, latin, "nonslop: internal error", go)


def compare_calls(guards: frame.Guards, work: Path) -> None:
    """All of this but the order of the rules is decided outside the two functions that the corpus compares."""
    repo = frame.project(work, "calls")

    def same(name: str, words: str, agent: str = "", **fields: object) -> None:
        guards.same(name, repo, frame.call(repo, agent, "Bash", **fields), "deny" if words else "allow", words, int(bool(words)),
                    {"XDG_CONFIG_HOME": str(work / "none")})

    cat, build, loop = "waits for input", "heavy build", "until gh pr checks 1; do sleep 30; done"
    for value in (True, False, "false", "", 1, 0, None, [], {"a": 1}):
        same(f"`cat` with run_in_background={value!r}", "" if value else cat, command="cat", run_in_background=value)
        same(f"a build with run_in_background={value!r}", build, command="gradle a", run_in_background=value)
    same("a subagent's `cat`", cat, agent="a1", command="cat")
    same("a subagent's build", "at the very start of the command", agent="a1", command="gradle a")
    same("a build before a CI wait and `cat`", build, command=f"gradle a; {loop}; cat")
    same("a CI wait before `cat`", "CI", command=f"{loop}; cat")
    same("a CI wait in the background", "CI", command=loop, run_in_background=True)
    for background in (True, False):
        same(f"`gh run watch` with run_in_background={background}", "" if background else "gh run watch", command="gh run watch 1", run_in_background=background)
    same("a command that nests too deeply", "took too long to check", command="$(" * 200 + "gradle a" + ")" * 200)
    same("an empty command", "", command="")
    same("no command", "", description="a")
    for value in (None, 5, ["cat"]):
        same(f"the command {value!r}", "internal error", command=value)


def check_judge() -> None:
    """Python asks some rules that Go lacks before the ported ones, so Go may refuse by another rule, but never alone."""
    def judged(python: str, python_rule: str, *go_rules: str, reason: str = "a", go: str = "deny") -> str:
        logs = [[{"rule": rule, "tool": "Bash"} for rule in rules if rule] for rules in (go_rules, (python_rule,))]
        return guard_diff.judge((go, "b" if go == "deny" else "", ""), logs[0], (python, reason, ""), logs[1])[0]

    for wanted, *given in (("pending", "deny", "slice-guard", "stdin-wait"), ("different", "allow", "merge-guard", "stdin-wait"),
                           ("different", "deny", "heavy-build", "stdin-wait"), ("different", "deny", "slice-guard", "guard-timeout"),
                           ("different", "deny", "slice-guard", "stdin-wait", "stdin-wait"), ("different", "allow", "", "stdin-wait"),
                           ("pending", "deny", "slice-guard", "secret-read"), ("different", "deny", "secret-read", "stdin-wait"),
                           ("pending", "deny", "merge-guard", "path-guard"), ("different", "deny", "path-guard", "path-guard"),
                           ("different", "deny", "path-guard", "stdin-wait"), ("different", "deny", "attribution", "path-guard"),
                           ("pending", "deny", "slice-guard", "symlink-guard"), ("different", "deny", "symlink-guard", "path-guard"), ("different", "deny", "symlink-guard")):
        check(f"a guard diff of {given} is {wanted}", judged(*given) == wanted, judged(*given))
    # Go has the whole path rule, its refusal to take the slice records away too; only the `git -C` advice may be missing
    records = "`a` holds nonslop's slice records, and a slice is still open."
    advice = "\na `cd` earlier in this command is not trusted: run `git -C /a restore` as its own call."
    for wanted, reason, go, *rules in (("different", records, "allow"), ("different", records, "deny", "path-guard"), ("different", "`a` is nonslop's own state", "allow"),
                                       ("accepted", "b" + advice, "deny", "path-guard"), ("different", "a" + advice, "deny", "path-guard"), ("different", "b" + advice, "allow")):
        check(f"a guard diff of path-guard, {reason!r} and {go} is {wanted}", judged("deny", "path-guard", *rules, reason=reason, go=go) == wanted)
    # of destructive-git Go has what it says of worktrees with unsaved work and of the git call itself
    call = ("`core.hooksPath` set with `-c` or `--config-env` moves git away from its hooks. Leave", "unsetting `core.hooksPath` moves git away from its hooks. Leave",
            "`git send-pack` pushes past the push checks.", "`git subtree push` writes to a branch past the push checks.", "`alias.p` set on the command line can make a git subcommand run something else",
            "GIT_CONFIG_* variables can make git push to the default branch", "could not read what `git x` runs", "the remote's HEAD tells the hooks which branch is the default;", "`git add -f` commits files the project ignores",
            "`git reset --hard` discards work. Revert", "`git reset --merge` discards work. Revert", "`git clean` deletes untracked files, yours", "the stash is shared between worktrees: another",
            "`git checkout .` discards every change in the tree. Restore", "`git restore .` discards every change in the tree. Restore", "a forced `git switch` discards uncommitted changes. Commit")
    pending = ("`git checkout` of `a` discards every change in it. Restore", "`git add -A` adds everything, also what is not yours.", "`git reset` would rewrite commits that are already pushed", "git failed or took too long, so whether")
    alias = "`git x` is an alias for `!git y\ngit a`: "
    for wanted, reasons in (("different", call), ("pending", pending)):
        for reason in (before + reason for reason in reasons for before in ("", alias, alias * 2)):
            check(f"a guard diff of destructive-git, {reason!r} and allow is {wanted}", judged("deny", "destructive-git", reason=f"nonslop: {reason}", go="allow") == wanted)
    fed = "`rm` here takes its paths from xargs or a variable, in a command that names .claude/worktrees, and worktree `a` has uncommitted changes"
    for wanted, reason in (("different", "worktree `a` has uncommitted changes; removing it deletes them."), ("different", "worktree `a` has commits that are on no remote;"),
                           ("different", "checking worktree `a` took too long, so it was not checked."), ("different", fed), ("pending", "`git stash` in a worktree is shared")):
        check(f"a guard diff of destructive-git, {reason!r} and allow is {wanted}", judged("deny", "destructive-git", reason=f"nonslop: {reason}", go="allow") == wanted)


def body(work: Path) -> None:
    os.environ["XDG_CONFIG_HOME"] = str(work / "none")  # not the machine.toml of this machine
    compare(work)
    guards = frame.Guards(frame.build(work))
    compare_machine_toml(guards, work)
    compare_calls(guards, work)
    check_judge()
    used = sum(part.ru_utime + part.ru_stime for part in map(resource.getrusage, (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)))
    check(f"at most {MAX_CPU} s of CPU time", used <= MAX_CPU, f"{used:.0f} s")
    print(f"{used:.0f} s of CPU time")


if __name__ == "__main__":
    sys.exit(run("go-heavy-", body, lambda: (len(PASSED) + frame.passed, len(FAILED) + frame.failed)))
