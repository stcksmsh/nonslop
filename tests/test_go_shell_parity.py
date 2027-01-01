"""The Go shell reader (internal/shell) against the Python one (plugin/tools/slopstop/shellcmd.py): `parse` must
give the same simple commands, or the same failure, for every command of a corpus that is the same on every run:
named edge cases, every entry of the Python tables, the string literals of this repository's tests, mutations of those,
and every character.
"""
import ast
import base64
import importlib
import json
import random
import shlex
import shutil
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Iterator
from pathlib import Path

from harness import PLUGIN, ROOT, run

sys.path.insert(0, str(PLUGIN / "tools" / "slopstop"))
SH = importlib.import_module("shellcmd")

MUTATIONS = 40_000
MIN_COMMANDS = 20_000
MEGABYTE = 1 << 20
LIMIT = 2 * SH.MAX_DEPTH
EDGES = {
    "empty": "", "space": " ", "whitespace only": " \t \n\n ", "only a comment": "# a", "only an operator": ";",
    "unterminated single quote": "a 'b c; d", "unterminated double quote": 'a "b c; d',
    "unterminated backtick": "a `b c", "backslash at the end": "a b\\", "backslash at the end of a quote": 'a "b\\',
    "unterminated substitution": "a $(b c", "unterminated substitution in quotes": 'a "$(b c',
    "unterminated process substitution": "a <(b c", "substitution open at the end": "a $(",
    "quote open in a substitution": "a $(b ')' \"c) d", "escaped paren in a substitution": "a $(b \\) c) d",
    "substitutions to the depth limit": "a $(" * LIMIT + "b" + ")" * LIMIT,
    "substitutions past the depth limit": "a $(" * (LIMIT + 1) + "b" + ")" * (LIMIT + 1),
    "evals to the depth limit": "eval " * LIMIT + "a", "evals past the depth limit": "eval " * (LIMIT + 1) + "a",
    "1 MB of words": "abcdefg " * (MEGABYTE // 8), "1 MB in one word": "a" * MEGABYTE,
    "1 MB in quotes": "a '" + "b" * MEGABYTE, "1 MB of commands": "git commit -m x;" * (MEGABYTE // 16),
    "1 MB of open substitutions": "$(" * (MEGABYTE // 2), "1 MB of non-ASCII": "é²\u3000" * (MEGABYTE // 7),
    "1 MB heredoc": "cat <<E\n" + "line\n" * (MEGABYTE // 5) + "E\nb",
    "1 MB of assignments": " ".join(f"a{i}=1" for i in range(MEGABYTE // 10)),
    "NUL alone": "\0", "NUL in a word": "a\0b c", "NUL in quotes": "a 'b\0' \"\0\"", "NUL in a heredoc": "a <<E\0\nb\nE\0",
    "lone high surrogate": "a \ud800 b", "lone low surrogate": "a\udc80b;c", "escaped surrogate": "a \\\udcff>b",
    "surrogates that a word brings together": "a \ud83d'\ude00'", "surrogate in a delimiter": "a <<\udc80\nb\n\udc80\nc",
    "surrogate in an assignment": "A=\ud800 \ud800=1 b", "surrogate before a redirection": "a \ud800>b",
    "CRLF": "a b\r\nc 'd\r\n'\r\n", "CRLF heredoc": "cat <<E\r\na\r\nE\r\nb\r\n", "CRLF after a backslash": "a \\\r\nb",
    "CRLF quoted delimiter": "cat <<'E'\r\na\r\nE\r\nb\nE\nc", "carriage return alone": "a\rb\r",
    "non-ASCII spaces": "a\u00a0b\u3000c\u2028d\x85e f", "non-ASCII space after a delimiter": "a <<E\u00a0F\nb\nE\nc",
    "ASCII separators after a delimiter": "a <<E\x1cF\nb\nE\nc", "no delimiter but a non-ASCII space": "a <<\u3000\nb",
    "non-ASCII digits before a redirection": "a ²>b ٣>c ½>d 一>e 1²>>f ①<g", "non-ASCII duration": "timeout ٣.٣s a; timeout ² b",
    "digits quoted before a redirection": "a '2'>b \"2\">c \\2>d", "no digit before a redirection": "a ''>b",
    "mark left by a file descriptor": "a $(b)2>c d; e", "mark lost by env": "env A=$(b) c",
    "newline after a duration": "timeout '5\n' a", "newline after an assignment": "'A=1\n' a", "newline in a flag": "bash '-c\n' a",
    "two heredocs on one line": "a <<E <<-'F' b\n1\nE\n\t2\n\tF\nc", "heredoc at the very end": "a <<E\n", "no heredoc body": "a <<E",
    "heredoc ended by an empty line": "a <<\\\nb\n\nc", "heredoc delimiter of backslashes": "a <<\\\\ b\nc\n\nd",
    "heredoc in a substitution": "a $(cat <<E\n)\nE\n) b", "here-string": "a <<<b <<< 'c d'", "four less-thans": "a <<<<b",
    "operators in a row": "a >> > b &>> c |& d >| e >& f <& g", "wrapper alone": "sudo -u", "wrappers only": "sudo env nice",
    "assignment twice": "A=1 B=2 A=3 env B=4 C=5 a", "function alone": "function", "coproc with a group": "coproc N { a; }",
    "shell without a script": "bash -c", "double dash as the script": "bash -c --", "double dash before it": "bash -c -- a",
    "busybox": "busybox sh -c a; busybox", "path before a program": "/bin/bash -xc 'a'; /; a/",
}
ODD = ["\0", "\x01", "\x0b", "\x0c", "\r", "\x1b", "\x1c", "\x1f", "\x7f", "\x85", "\u00a0", "\u1680", "\u2003", "\u200b",
       "\u2028", "\u3000", "\ufeff", "é", "ß", "²", "½", "٣", "①", "一", "𝟙", "😀", "e\u0301", "\ud800", "\udc80", "\ufffd",
       "\n", "\r\n", "\t", "\\", "'", '"', "`", "$(", ")", "(", "#", "&", "|", "<", ">", "<<", "=", "{", "}", "!", "-", "2"]

SHELLS = ["bash -c ", "sh -lc ", "/bin/zsh -c -- ", "busybox sh -c ", "eval ", "sudo bash -xc ", "fish -C -c "]
PASSED, FAILED = [], []


def check(name: str, ok: bool, detail: object = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"{'ok  ' if ok else 'FAIL'}  {name}" + ("" if ok else f": {detail}"))


def words(command: str, rng: random.Random, change: Callable[[str], str]) -> str:
    """`command` with one of the parts between its spaces changed."""
    parts = command.split(" ")
    at = rng.randrange(len(parts))
    parts[at] = change(parts[at])
    return " ".join(parts)


def mutated(command: str, other: str, rng: random.Random) -> str:
    """`command` after one random change; `other` is a second command to put beside it."""
    at = rng.randrange(len(command) + 1)
    prefix = rng.choice(["A=1 ", "A=$(b) _b2='c d' ", "env -u X A=1 B=$(c) ", "sudo -u me ", "timeout -s 9 1.5m ", "timeout ٣h ",
                         "nice -n 5 env ", "xargs -n 1 ", "command ", "if ", "! ", "then A=1 ", "function f { ", "coproc N { ",
                         "time ", "/usr/bin/env -S ", "stdbuf -o L ", "exec -a x ", "é=1 ", "busybox "])
    redirect = rng.choice([" > out", " 2>&1", " 2>> log", " ²> x", " ٣>x", "9>|x", " &> all", " &>>all", " < in", " <&0 ",
                           " <<< word", " >", " 1²<x", " >$(c)", "$(c)2>x y", " >'a b'"])
    delimiter = rng.choice(["E", "'E'", '"E"', "\\E", "-E", "-'E'", "- \tE", "'E", "É", "E\u00a0F", "E'F'", "$(E)", ""])
    body = rng.choice(["E", "\tE", "É", "E\r", "x", ""])
    return rng.choice([
        lambda: words(command, rng, lambda w: f"'{w}'"),
        lambda: words(command, rng, lambda w: f'"{w}"'),
        lambda: words(command, rng, lambda w: "\\" + w),
        lambda: words(command, rng, lambda w: w[:len(w) // 2] + "''" + w[len(w) // 2:]),
        lambda: command.translate(str.maketrans("'\"", "\"'")),
        lambda: command + rng.choice([";", " ; ", "&&", " && ", "|", " || ", " |& ", " & ", "\n", "\r\n", ";;"]) + other,
        lambda: f"({command})",
        lambda: f"echo $({command})",
        lambda: f'{other} "a $({command}) b"',
        lambda: f"echo `{command}` b",
        lambda: f"diff <({command}) >({other})",
        lambda: rng.choice(SHELLS) + shlex.quote(command),
        lambda: rng.choice(SHELLS) + '"' + command + '"',
        lambda: prefix + command,
        lambda: command[:at] + redirect + command[at:],
        lambda: command + redirect,
        lambda: f"{command} <<{delimiter}\n{other}\n{body}\n{command}",
        lambda: command[:at] + "<<" + delimiter + command[at:],
        lambda: command[:at] + rng.choice(ODD) + command[at:],
        lambda: command[:at] + rng.choice(ODD) + command[at + 1:],
        lambda: command[:at],
        lambda: command[at:],
    ])()


def literals() -> list[str]:
    """Every string literal of the tests and the selftest that `parse` reads a command in."""
    found = {}
    for file in [*sorted((ROOT / "tests").glob("*.py")), PLUGIN / "tools" / "slopstop" / "selftest.py"]:
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and python_reads(node.value, False, False) != []:
                found[node.value] = True
    return list(found)


def every_table_entry() -> Iterator[str]:
    """Commands that read differently when one entry of the Python reader's tables is missing in Go. An option's value
    is a word that would be the program if the option took none."""
    for wrapper, options in SH.WRAPPERS.items():
        yield f"{wrapper} git push"
        yield from (f"{wrapper} {option} value git push" for option in sorted(options))
    yield from (f"{word} git push" for word in sorted(SH.KEYWORDS | SH.HEADS))
    yield from (f"{shell} -c 'git push'" for shell in sorted(SH.SHELLS))
    yield from (f"busybox {shell} -c 'git push'" for shell in sorted(SH.BUSYBOX_SHELLS))
    redirects = sorted(SH.OUT_REDIRECTS | {"<", "<&", "<<<", ">&"})
    yield from (f"git push {op} b c" for op in sorted(SH.SEPARATORS))
    yield from (f"git push {number}{op}b c" for op in redirects for number in ("", 2))
    # `&&` read as two `&` shows only in front of certain other operators
    operators = [*sorted(SH.SEPARATORS), *redirects]
    yield from (f"git push {one}{two}{end}b c" for one in operators for two in operators for end in ("", "&"))
    yield from (f"timeout 5{unit} git push" for unit in "smhd")


def every_character() -> Iterator[str]:
    """Commands that hold each character this Python knows where a digit or a space would matter: before a
    redirection, in a duration, in a heredoc's delimiter. ASCII one by one, the rest 256 to a command."""
    known = [chr(code) for code in range(sys.maxunicode + 1) if unicodedata.category(chr(code)) not in ("Cn", "Co")]
    blocks = [[c] for c in known if c < "\x80"]
    rest = known[len(blocks):]
    blocks += [rest[i:i + 256] for i in range(0, len(rest), 256)]
    for form in ("a {0}>f;", "timeout {0} a;", "cat <<E{0}F\nx\nE\nE{0}F\n"):
        yield from ("".join(map(form.format, block)) for block in blocks)


def corpus() -> dict[str, str]:
    """The distinct commands, each with the name of where it came from."""
    rng = random.Random(20270101)
    found = {command: f"edge: {name}" for name, command in EDGES.items()}
    found |= {command: "table entry" for command in every_table_entry() if command not in found}
    found |= {command: "every character" for command in every_character() if command not in found}
    seeds = literals()
    found |= {command: "literal" for command in seeds if command not in found}
    wanted = len(found) + MUTATIONS
    while len(found) < wanted:
        command = rng.choice(seeds)
        for _ in range(rng.randint(1, 3)):
            command = mutated(command, rng.choice(seeds), rng)
        found.setdefault(command, "mutation")
    return found


def encoded(text: str) -> str:
    return base64.b64encode(text.encode("utf-8", "surrogatepass")).decode()


def word(text: str) -> list:
    return [encoded(text), isinstance(text, SH.Expanded)]


def python_reads(command: str, keywords: bool, expanded: bool) -> list | str:
    """What the Python reader makes of `command`, in the shape cmd/shelldump prints; "OutOfTime" when it raises that."""
    try:
        simples = SH.parse(SH.Expanded(command) if expanded else command, keywords=keywords)
    except SH.OutOfTime:  # the one failure it has; any other ends this test
        return "OutOfTime"
    return [[[*map(word, s.argv)], [[encoded(k), word(v)] for k, v in s.env.items()], [*map(word, s.writes)],
             [*map(word, s.reads)], [*map(word, s.heredocs)], [*map(word, s.prefix)]] for s in simples]


def readable(result: list | str) -> str:
    """A result with its base64 turned back into text; the name of a failure as it is."""
    def text(value: list | str | bool) -> object:
        if isinstance(value, list):
            return [text(v) for v in value]
        return base64.b64decode(value).decode("utf-8", "surrogatepass") if isinstance(value, str) else value

    return result if isinstance(result, str) else ascii(text(result))[:4000]


def build(work: Path) -> Path:
    """The Go side. No Go toolchain, or a failed build, fails this test: it must never pass without comparing."""
    go = shutil.which("go") or "/usr/local/go/bin/go"
    binary = work / "shelldump"
    subprocess.run([go, "build", "-buildvcs=false", "-o", str(binary), "./cmd/shelldump"], cwd=ROOT, check=True, timeout=300)
    return binary


def compare(work: Path) -> None:
    binary = build(work)
    commands = corpus()
    calls = [(command, keywords, expanded) for command in commands for keywords in (False, True)
             for expanded in ((False, True) if commands[command].startswith("edge") and len(command) < 10_000 else (False,))]
    requests = "".join(json.dumps({"command": encoded(command), "keywords": keywords, "expanded": expanded}) + "\n"
                       for command, keywords, expanded in calls)
    done = subprocess.run([str(binary)], input=requests, capture_output=True, text=True, timeout=300, check=False)
    answers = done.stdout.splitlines()
    distinct, different = set(), 0
    for (command, keywords, expanded), line in zip(calls, answers):
        answer = json.loads(line)
        go, python = answer.get("error") or answer["simples"], python_reads(command, keywords, expanded)
        distinct.add(json.dumps(python))
        if go != python:
            different += 1
            if different == 1:
                print(f"FIRST DIFFERENCE ({commands[command]}, keywords={keywords}, expanded={expanded})\n"
                      f"command: {command[:2000]!a}\npython:  {readable(python)}\n"
                      f"go:      {readable(go)}")
    print(f"{len(commands)} commands, {len(calls)} comparisons, {len(distinct)} distinct Python results, {different} differences")
    check("the corpus is large enough", len(commands) >= MIN_COMMANDS, len(commands))
    check("every command was answered", done.returncode == 0 and len(answers) == len(calls),
          (done.returncode, len(answers), done.stderr[:2000]))
    check("the two readers agree", different == 0, f"{different} differences")
    past = [name for name in EDGES if "past the depth limit" in name]
    check("the depth limit is reached", all(python_reads(EDGES[name], False, False) == "OutOfTime" for name in past), past)


if __name__ == "__main__":
    sys.exit(run("go-shell-", compare, lambda: (len(PASSED), len(FAILED))))
