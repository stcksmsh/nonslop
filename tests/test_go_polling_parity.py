"""The Go rule against CI polling (internal/polling) against the Python one (plugin/scripts/polling.py): the same
tables, and for every command of a corpus that is the same on every run the same reason, or none, in the foreground
and in the background. The corpus is named edge cases, every entry of the Python tables, the string literals of
tests/test_polling.py, combinations of CI reads, loops and sleeps, and mutations of all those. KNOWN lists the
differences that are accepted. No command of the corpus is run: both sides only read it.
"""
import ast
import base64
import importlib
import itertools
import json
import math
import random
import re
import resource
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

from harness import PLUGIN, ROOT, run
from test_go_shell_parity import FAILED, PASSED, check, encoded, mutated

sys.path.insert(0, str(PLUGIN / "scripts"))
guard = importlib.import_module("guard")

P, SH = guard.polling, guard.polling.SH

MUTATIONS = 9_000
MIN_COMMANDS = 10_000
MIN_REFUSED = 2_000
MAX_CPU = 60  # seconds, of this test and the programs it starts
LONGEST = 5_000  # characters of a mutation: Python reads some long ones for seconds

READS = [
    "gh pr checks 5", "gh pr checks", "gh pr view '#5' --json state", "gh -R a/b pr checks 5", "gh -Ra/b pr checks 5", "gh -R=a/b pr view 5",
    "gh pr checks 5 --repo=a/b", "gh pr checks 5 --repo a/b", "gh pr checks 5 -R", "gh pr checks 5 -R ''", "GH_REPO=a/b gh pr checks 5",
    "GH_REPO=a/b gh pr checks 5 --repo=", "env GH_REPO=a/b gh run list", "gh pr view https://github.com/a/b/pull/5",
    "gh pr view https://github.com/a/b/pull/5/files#c", "gh pr view https://git.example.com/a/b/pull/5", "gh pr view http://github.com/a/b/pull/5",
    "gh pr view -w 5", "gh pr view -c 5", "gh pr view 5 --help", "gh pr list", "gh pr view branch", "gh run list", "gh run list -w 9", "gh run list 9",
    "gh run view 9", "gh run view -R a/b 9 --log", "gh run view x9", "gh run view --job 9", "gh run view", "gh run view 9 --repo=", "gh", "gh -", "gh pr", "gh - pr checks 5",
    "gh pr view $p", "gh pr view \"${p}\"", "gh pr view ${!p}", "gh pr view ${#p}", "gh pr view $pp", "gh pr view ${pp}", "gh pr view $(echo $p)", "gh pr view $(echo 5)",
    "GH_REPO=$p gh pr view 5", "GH_REPO=$(echo $p) gh pr view 5", "gh pr view 5; gh pr view $p", "echo gh pr checks 5", "/usr/bin/gh pr checks 5",
    "gh run view 9; gh pr checks 5 -R c/d", "gh run list; gh run view 9 -R c/d", "gh pr view; gh run view 9", "export GH_REPO=a/b; gh pr checks 5", "export A=1 GH_REPO=; gh pr checks 5",
    "export GH_REPO=; export GH_REPO=a/b; gh run list", "gh api repos/a/b/pulls/5",
    *(f"gh api {path}" for path in (
        "repos/a/b/commits/c/status", "repos/a/b/commits/c/d/statuses", "commits/c?/status", "xcommits/c/status", "repos/a/b/check-runs", "check-runs", "check-runs/5",
        "check-runs?a=b", "/check-runs", "check-runsx", "xcheck-runs", "check-suites", "repos/a/b/actions/runs", "/repos/a/b/actions/runs?c=d", "actions/workflows/c.yml/runs",
        "actions/workflows/c/d/runs", "actions/workflows//runs", "https://api.github.com/repos/a/b/actions/runs", "https://api.github.com/repos/a/b/check-suites?c",
        "https://example.com/repos/a/b/check-runs", "'repos/{owner}/{repo}/actions/runs'", "repos/$a/b/actions/runs", "'repos/a/b?c/actions/runs'", "'repos/a:x/b/actions/runs'",
        "'repos/{a/b/actions/runs'", "'repos/a/{b}/actions/runs'", "'repos/a/$b/actions/runs'")),
    "gh pr view https://github.com/a/b/pull/x", "gh pr view https://github.com/a/b/issues/5", "gh pr view repos/a/b/check-runs", "GH_REPO=a/b gh pr checks 5 -R",
    *(f"gh api repos/a/b/actions/runs {options}" for options in (
        "-X POST", "-XPOST", "-X=POST", "-X GET -f a=b", "-X=GET -f a=b", "-Xget -F a=b", "--method=get", "--method=POST", "--method=", "--method GET --input -", "-X", "-X ''", "--method POST -X GET",
        "-f a=b", "-fa=b", "-F a=b", "--field a=b", "--field=a=b", "--fields", "--raw-field a=b", "--raw-fieldx", "--input -", "--input=x", "--inputs", "-H a -q b", "-i")),
]
LOOPS = [
    "{read}; {sleep}", "{sleep}; {read}", "{sleep} && {read}", "{sleep} & {read}", "while :; do {read}; {sleep}; done", "until {read}; do {sleep}; done",
    "for p in 1 2; do {read}; {sleep}; done", "for p in 1 2; do {read}; {sleep}; done; {sleep}; {read}", "for p; do {read}; {sleep}; done",
    "for p in 1; do while :; do {read}; {sleep}; done; done", "while :; do for p in 1; do {read}; {sleep}; done; done", "while :; do {read}; done; {sleep}",
    "while :; do {read}; {sleep}", "{read}; {sleep}; done", "echo while; {read}; {sleep}; done", "echo $(while :; do {read}; {sleep}; done)",
    "bash <<'E'\nfor p in 1 2; do {read}; {sleep}; done\nE", "cat <<'E'\nwhile :; do {read}; {sleep}; done\nE", "({read}; {sleep}; exit)",
]
SLEEPS = [
    "sleep 5", "sleep 5.0", "sleep 5.1", "sleep .5m", "sleep 1 2 3", "sleep 1 2 2", "sleep $n", "sleep inf", "sleep infinity", "sleep 5x", "sleep ''", "sleep", "sleep 5.",
    "sleep 9s", "sleep 9.", "sleep 1 inf", "sleep 9 $n", "sleep Inf", "sleep -- 9", "sleep 9 9x", "sleep $(echo 9)", "/bin/sleep 9", "echo sleep 9", "true",
]
EDGES = [
    "", " ", ";", "gh pr checks 5 --watch", "gh pr checks 5 --watch=false", "gh pr checks 5 --watch=0 --watch", "gh pr checks 5 --watch --watch=0", "gh pr checks 5 --watchx",
    "gh pr checks 5 --watch=", "gh pr view 5 --watch", "gh pr checks 5 --watch --help", "gh run watch 9", "gh run watch x", "gh run watch", "gh run watch 9 --help",
    "gh run watch 9 -R a/b", "GH_REPO=a/b gh run watch 9", "export GH_REPO=a/b; gh run watch 9", "export GH_REPO=a/b; gh run watch 9 -R c/d", "gh pr checks --watch -R a/b",
    "export GH_REPO=a/b; gh pr checks 5 --watch", "gh run watch 9; gh pr checks 5 --watch", "gh run list --watch", "sleep 30", "sleep 30; }", "{ sleep 30; }", "sleep 30 &",
    "bash -c 'sleep 30'", "bash -c 'sleep 30; make'", "sleep 30; make", "A=1; sleep 30", "sleep 2; sleep 30", "sleep 5 & sleep 5", "sleep 30; sleep $n", "sleep $n; sleep 30; gh pr view 5",
    "watch -n 5 gh pr checks 5", "watch -- gh pr checks 5", "watch -d gh pr checks 5", "watch --interval 5 'gh run view 9'", "watch -q 5 gh run list", "watch --equexit 5 gh run list",
    "watch -n gh pr checks 5", "watch -- -n 5 gh pr checks 5", "watch", "watch -n", "watch --", "watch sleep 30", "watch make; gh pr checks 5", "watch gh pr list",
    "export GH_REPO=a/b; watch gh run list", "watch 'sleep 30; gh run watch 9'", "sudo watch gh pr checks 5", "watch watch gh pr checks 5",
    "while :; do gh pr checks 5; sleep 1; echo 'done'; done", "while :; do gh pr checks 5; # done\nsleep 1; done", "while :; do cat <<E\ndone\nE\ngh pr checks 5; sleep 1; done",
    "while :; do echo done; gh pr checks 5; sleep 1; done", "while :; do echo $(done); gh pr checks 5; sleep 1; done", "bash -c 'while :; do gh pr checks 5; sleep 1; done'",
    "bash <<E\nwhile :; do gh pr checks 5; sleep 1; done\nE", "while :; do 'done'; gh pr checks 5; sleep 1; done", "while :; do \\done; gh pr checks 5; sleep 1; done",
    "while :; do d\\one; gh pr checks 5; sleep 1; done", "while :; do done.x; gh pr checks 5; sleep 1; done", "while :; do done$(a); gh pr checks 5; sleep 1; done",
    "'while' :; do gh pr checks 5; sleep 1; done", "wh'ile' :; do gh pr checks 5; sleep 1; done", "a\nwhile\n:; do gh pr checks 5; sleep 1; done", "x=while :; do gh pr checks 5; sleep 1; done",
    "./while :; do gh pr checks 5; sleep 1; done", "a > while; gh pr checks 5; sleep 1; done", "while :; do gh pr checks 5; sleep 1; 'd'one", "$(a)while :; do gh pr checks 5; sleep 1; done",
    "for\tp\tin\t1; do gh pr view $p; sleep 9; done", "for\np in 1; do gh pr view $p; sleep 9; done", "for p inx; do gh pr view $p; sleep 9; done", "for 1p in 1; do gh pr view $1p; sleep 9; done",
    "for p in 1; do gh pr view $p; sleep 9; done; for q in 1; do gh pr view $q; sleep 9; done", "for p in 1; do gh pr view $p; sleep 9; done; gh pr view $p",
    "for p in 1; do gh pr view $p; sleep 9; done; sleep 9; gh pr view $q", "for p in 1; do gh pr view $p; sleep 9; done; gh pr view $p; gh pr view $p; sleep 9",
    "for p in 1; do gh pr view $p; sleep 5; done; sleep 9", "for p in 1; do gh pr view $p; sleep 9; gh pr view $p; sleep 9; done",
    "for p in 1; do gh pr view $p; sleep 3; done; gh pr view 5","for P_1 in 1; do gh pr view $P_1; sleep 9; done", "bash -c \"for p in 1; do gh pr view \\$p; sleep 9; done\"",
    "gh pr checks 5\r\nsleep 9\r\n", "while :\r\ndo gh pr checks 5\r\nsleep 1\r\ndone\r\n", "gh pr checks 5 --watch\0", "gh pr\0 checks 5 --watch", "sleep 9\0", "gh pr checks é --watch",
    "gh pr checks \ud800 --watch", "gh pr checks -R \udc80/é --watch", "gh -Ré/b run watch 9", "while :; do gh pr checks 5; sleep 1; done\ud800", "éwhile :; do gh pr checks 5; sleep 1; done",
    f"sleep {'9' * 400}", f"sleep {'9' * 400}; gh pr view 5", "sleep 5.0000000001", "sleep 4.9999999999", "sleep 0.1 4.9", "sleep 0.1 0.2 4.7", "sleep 2.5 2.5", "sleep .0013889h", "sleep 0.00005d",
]


def every_table_entry() -> Iterator[str]:
    """Commands that are judged differently when one entry of the Python tables is missing in Go, or is in another."""
    options = sorted(P.GH_VALUED | guard.GH_API_VALUED | {"--web", "-z", "--paginate"})
    for option in options:
        yield from (f"gh {before} 7 5 --watch" for before in (f"pr checks {option}", f"{option} pr checks", f"pr {option} checks"))
        yield from (f"gh {option} {call}" for call in ("7 run watch 9", "run watch 9"))
        yield from (f"gh run {call}" for call in (f"watch {option} 7 9", f"{option} 7 watch 9"))
        yield from (f"gh api {call}; sleep 9" for call in (f"{option} actions/runs", f"{option} a actions/runs", f"-X GET {option} actions/runs", f"-X GET actions/runs {option}"))
    yield from (f"gh pr checks 5 --watch={value}" for value in sorted(P.FALSE | {"no", "1", "true", "T", "FAlse"}))
    words = sorted(P.BEFORE_COMMAND | P.CLOSERS | {"for", "case", "in", "select", "function f {", "("})
    yield from (f"{word} while a; do gh pr checks 5; sleep 1; done" for word in words)
    yield from (f"while a; do gh pr checks 5; sleep 1; {word} done" for word in words)
    yield from (f"{word} for p in 1; do gh pr view $p; sleep 9; done; do a; done" for word in words)
    yield from (f"{command}; {path}{word}" for word in words for path in ("", "/x/") for command in ("sleep 9", "sleep 9; gh pr checks 5"))
    yield from (f"sleep {number}{unit}" for unit in [*P.UNITS, "w", "M"] for number in (
        "0", "1", "5", "6", "0.08", "0.09", "0.001", "0.002", "0.00005", "0.00006"))


def literals() -> list[str]:
    """Every string literal of tests/test_polling.py."""
    nodes = ast.walk(ast.parse((ROOT / "tests" / "test_polling.py").read_text(encoding="utf-8")))
    return list(dict.fromkeys(node.value for node in nodes if isinstance(node, ast.Constant) and isinstance(node.value, str)))


def corpus() -> dict[str, str]:
    """The distinct commands, each with the name of where it came from."""
    rng = random.Random(20270101)
    found = dict.fromkeys(EDGES, "edge")
    for name, commands in (("literal", literals()), ("table entry", every_table_entry())):
        found |= {command: name for command in commands if command not in found}
    found |= dict.fromkeys(READS, "CI read")
    seeds = list(found)
    combined = [loop.format(read=read, sleep=sleep) for loop, (read, sleep) in itertools.product(LOOPS, [
        *((read, sleep) for read in READS for sleep in ("sleep 1", "sleep 9")),
        *((read, sleep) for read in ("gh pr checks 5", "gh pr view $p", "gh run view 9") for sleep in SLEEPS)])]
    found |= {command: "combination" for command in combined if command not in found}
    wanted = len(found) + MUTATIONS
    while len(found) < wanted:
        command = rng.choice(rng.choice([seeds, combined]))
        for _ in range(rng.randint(1, 3)):
            command = mutated(command, rng.choice(seeds), rng)
        if len(command) < LONGEST:
            found.setdefault(command, "mutation")
    return found


def python_reason(command: str, background: bool) -> str:
    """What guard.py's `polling_verdict` gets, without a deadline."""
    def read(text: str) -> list:
        return SH.commands(text, math.inf)[0]

    try:
        return P.reason(command, SH.commands(command, math.inf)[2], background, read, SH.shell_body, guard.GH_API_VALUED, math.inf) or ""
    except SH.OutOfTime:  # nested too deeply; any other error ends this test
        return "error"


# characters that `\w`, `\d` and `\s` match in Python only, as one that they match in neither
PLAIN = {code: "+" for code in [0x0b, *range(0x1c, 0x20), *range(0x80, sys.maxunicode + 1)] if re.match(r"[\w\s]", chr(code))}


def same_but_classes(command: str, go: str, background: bool) -> bool:
    return go.translate(PLAIN) == python_reason(command.translate(PLAIN), background)


def same_but_newline(command: str, go: str, background: bool) -> bool:
    with mock.patch.object(P, "CI_PATH", re.compile(P.CI_PATH.pattern.replace("|$)", r"|\Z)"))):
        return go == python_reason(command, background)


def same_but_delimiter(command: str, go: str, background: bool) -> bool:
    """Whether Python agrees once a heredoc that ends at a loop keyword ends at another word."""
    found = re.search(r"<<-?\s*['\"\\]?(for|while|until|done)\b", command)
    if not found:
        return False
    renamed = command[:found.start(1)] + "E" + re.sub(rf"(?m)^(\t*){found[1]}$", r"\1E", command[found.end(1):], count=1)
    return go == python_reason(renamed, background)


# The accepted differences: why, a command that still shows it, and whether two reasons differ only so.
KNOWN = [
    (("a letter, digit or space outside ASCII, and a control character that Python counts as a space (\\x0b, \\x1c-\\x1f), is"
      " none to Go's patterns: gh knows no such number, and a shell no such name"), "gh run watch \u0663", same_but_classes),
    ("a path with a newline at its end reads no CI state in Go: GitHub has no such path", "gh api 'check-runs\n'; sleep 9", same_but_newline),
    (("a heredoc whose delimiter is a loop keyword ends there in Go, as in the shell; the mark that Python puts on the"
      " keyword makes it run on to the end"), "cat <<done\na\ndone\nwhile :; do gh pr checks 5; sleep 1; done", same_but_delimiter),
]


def build(work: Path) -> Path:
    """The Go side. No Go toolchain, or a failed build, fails this test: it must never pass without comparing."""
    go = shutil.which("go") or "/usr/local/go/bin/go"
    binary = work / "polldump"
    subprocess.run([go, "build", "-buildvcs=false", "-o", str(binary), "./cmd/polldump"], cwd=ROOT, check=True, timeout=300)
    return binary


def ask(binary: Path, requests: list[dict]) -> list[dict]:
    """The answers of cmd/polldump. One too few ends this test."""
    done = subprocess.run([str(binary)], input="\n".join(map(json.dumps, requests)), capture_output=True, text=True,
                          timeout=300, check=False)
    answers = [json.loads(line) for line in done.stdout.splitlines()]
    check("every request was answered", done.returncode == 0 and len(answers) == len(requests),
          (done.returncode, len(answers), done.stderr[:2000]))
    return answers


def go_reasons(binary: Path, calls: list[tuple[str, bool]]) -> list[str]:
    answers = ask(binary, [{"command": encoded(command), "background": background, "seconds": 1000} for command, background in calls])
    return ["error" if "error" in answer else base64.b64decode(answer["reason"]).decode("utf-8", "surrogatepass") for answer in answers]


def python_tables() -> dict[str, list[str]]:
    sets = {name: value for name, value in vars(P).items() if name.isupper() and isinstance(value, set)}
    sets |= {"GH_API_VALUED": guard.GH_API_VALUED, "LIMIT": {str(P.LIMIT)}, "UNITS": {f"{unit}={seconds}" for unit, seconds in P.UNITS.items()}}
    return {name: sorted(value) for name, value in sets.items()}


def count_differences(commands: dict[str, str], calls: list[tuple[str, bool]], go: list, python: list, known: list, flag: str) -> tuple[int, int]:
    """How many answers differ as `known` accepts, and how many otherwise, of which the first five are printed."""
    accepted = different = 0
    for (command, value), go_says, python_says in zip(calls, go, python, strict=True):
        if go_says == python_says:
            continue
        if any(same(command, go_says, value) for _, _, same in known):
            accepted += 1
            continue
        different += 1
        if different <= 5:
            print(f"DIFFERENCE ({commands[command]}, {flag}={value})\ncommand: {command!a}\npython:  {python_says!a}\ngo:      {go_says!a}")
    return accepted, different


def compare(work: Path) -> None:
    binary = build(work)
    tables, python = ask(binary, [{"command": None}])[0]["tables"], python_tables()
    wrong = {name: sorted(set(tables.get(name, [])) ^ set(python.get(name, []))) for name in tables.keys() | python.keys()
             if sorted(tables.get(name, [])) != python.get(name)}
    check("the two rules have the same tables", not wrong, f"entries of only one of them: {wrong}")

    commands = corpus()
    calls = [(command, background) for command in commands for background in (False, True)]
    python_says = [python_reason(*call) for call in calls]
    refused = {command for (command, _), reason in zip(calls, python_says) if reason not in ("", "error")}
    accepted, different = count_differences(commands, calls, go_reasons(binary, calls), python_says, KNOWN, "background")
    print(f"{len(commands)} commands, {len(refused)} refused by Python, {len(calls)} comparisons, {accepted} accepted differences, {different} others")
    check("the corpus is large enough", len(commands) >= MIN_COMMANDS and len(refused) >= MIN_REFUSED, (len(commands), len(refused)))
    check("the two rules agree", different == 0, f"{different} differences")
    for (why, command, same), go in zip(KNOWN, go_reasons(binary, [(command, False) for _, command, _ in KNOWN])):
        check(f"still a difference: {why}", go != python_reason(command, False) and same(command, go, False), (command, go))
    used = sum(part.ru_utime + part.ru_stime for part in map(resource.getrusage, (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)))
    check(f"at most {MAX_CPU} s of CPU time", used <= MAX_CPU, f"{used:.0f} s")
    print(f"{used:.0f} s of CPU time")


if __name__ == "__main__":
    sys.exit(run("go-polling-", compare, lambda: (len(PASSED), len(FAILED))))
