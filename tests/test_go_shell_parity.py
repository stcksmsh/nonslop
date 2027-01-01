"""The Go shell reader (internal/shell) against the Python one (plugin/tools/slopstop/shellcmd.py): the same tables,
and for every command of a corpus that is the same on every run the same result, or the same failure, of `parse`,
`commands`, and of `git_call`, `options`, `has_long`, `shell_body` and `used_again` on each simple command found. The
corpus is named edge cases, every entry of the Python tables, the string literals of this repository's tests, mutations
of those, and every character. KNOWN lists the differences that are accepted.
"""
import ast
import base64
import importlib
import json
import math
import random
import re
import shlex
import shutil
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from harness import PLUGIN, ROOT, run

sys.path.insert(0, str(PLUGIN / "tools" / "slopstop"))
SH = importlib.import_module("shellcmd")

MUTATIONS = 12_000
MIN_COMMANDS = 20_000
MEGABYTE = 1 << 20
LIMIT = 2 * SH.MAX_DEPTH


def scripts(depth: int) -> str:
    """A heredoc that a shell runs, in such a heredoc, and so on."""
    text = "a"
    for i in range(depth):
        text = f"sh <<E{i}\n{text}\nE{i}"
    return text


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
    "1 MB in quotes": "a '" + "b" * MEGABYTE, "many commands": "git commit -m x;" * 16_384,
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
    "heredoc in substitutions to the limit": "a $(" * LIMIT + "b <<E",
    "heredoc in substitutions past the limit": "a $(" * (LIMIT + 1) + "b <<E",
    "scripts to the depth limit": scripts(SH.MAX_DEPTH), "scripts past the depth limit": scripts(SH.MAX_DEPTH + 1),
    "runners to the depth limit": "npx " * SH.MAX_DEPTH + "a", "runners past the depth limit": "npx " * (SH.MAX_DEPTH + 1) + "a",
    "unknown options to the limit": "npx " + "-z " * SH.RUNNER_UNKNOWN + "a b",
    "unknown options past the limit": "npx " + "-z " * (SH.RUNNER_UNKNOWN + 1) + "a b",
    "1 MB of runners": "npx " * (MEGABYTE // 4), "1 MB of less-thans": "<" * MEGABYTE,
    "many runner commands": "npx a b;" * 4096, "many words behind a runner": "npx a " + "b " * 65536,
    "a heredoc for each kind of delimiter": "a <<E <<'F' <<\"G\" <<\\H <<-I <<- 'J'\n$(e)\nE\n$(f)\nF\n$(g)\nG\n$(h)\nH\n\t$(i)\n\tI\n$(j)\nJ\n$(k)",
    "a half-quoted delimiter": "a <<E'F'\n$(b)\nEF\n$(c)\nE\nd", "a quote closed in a delimiter": "a <<'E'F\n$(b)\nEF\n$(c)",
    "a dollar in a delimiter": "a <<\"$E\"\n$(b)\n$E\n$(c)", "a backslash in a delimiter": "a <<E\\F\n$(b)\nEF\n$(c)",
    "two backslashes in a delimiter": "a <<\\\\E\n$(b)\nE\n$(c)", "a backslash in a quoted delimiter": "a <<'\\E'\n$(b)\nE\n$(c)\n\\E\n$(d)",
    "an escaped odd delimiter": "a <<\\é\n$(b)\né\n$(c)\nE\nd", "a star as the delimiter": "a <<*\n$(b)\n*\n$(c)",
    "empty quoted delimiter": "a <<''\n$(b)\n\n$(c)", "no delimiter": "a <<\n$(b)\n\n$(c)", "a heredoc that is a comment": "a # <<E\n$(b)\nE",
    "a heredoc in quotes": "a '<<E' \"<<E\"\n$(b)\nE", "a heredoc in a heredoc": "a <<E\nb <<F\nE\n$(c)\nF", "a heredoc in backticks": "a `b <<E\n$(c)\nE\n`",
    "a heredoc in a quoted substitution": "a \"$(b <<E\n$(c)\nE\n)\"", "a heredoc without an end": "sh <<E\na\n\n", "odd backticks": "a <<E\n`b`c`\nE",
    "substitutions open in a heredoc": "a <<E\n$(b $(c '$(d\nE", "a script of CRLF lines": "sh <<'E'\r\na\r\nE\r\n",
    "a heredoc for a pipe to a shell": "cat <<'E' | sudo sh\nrm a\nE", "a heredoc beside a shell": "bash a.sh; cat <<'E'\nrm a\nE",
    "a heredoc for a file that is run": "cat >d/x.sh <<'E'; cd d; sh x.sh\nrm a\nE", "a heredoc for a file by its directory": "sh a; cat >d/x <<'E'; b d\nrm a\nE",
    "the same heredoc twice": "sh <<'E'; cat <<'F'\nrm a\nE\nrm a\nF", "a heredoc for a file by a brace": "sh a; cat >x <<'E'; b {x,y}\nrm a\nE",
    "a heredoc for no command": "sh a; >b <<'E'\nrm a\nE", "a heredoc for a shell's name": "sh a; ssh b bash <<'E'\nrm a\nE",
    "a heredoc for a file run by xargs": "sh a; cat >x <<'E'; xargs b\nrm a\nE", "a heredoc for a file read by its variable": "sh a; cat >x <<'E'; A=x b\nrm a\nE",
    "a shell that reads a named file": "sh <a; cat <<'E'\nrm a\nE", "a shell that reads a glob": "sh <*; cat <<'E'\nrm a\nE",
    "a shell with an expanded argument": "sh $(a); cat <<'E'\nrm a\nE", "a script and a glob": "sh -c 'a' *; cat <<'E'\nrm a\nE",
    "a script with a variable": "sh -c '$A'; cat <<'E'\nrm a\nE", "a shell behind xargs": "xargs sh a; cat <<'E'\nrm a\nE",
    "a shell with a plus option": "sh +x; cat <<'E'\nrm a\nE", "a shell that reads a device": "sh /dev/fd/3; cat <<'E'\nrm a\nE",
    "a shell with -s": "sh -s a; cat <<'E'\nrm a\nE", "source without a file": "source; cat <<'E'\nrm a\nE", "a runner with a runner": "npx uv run pnpm dlx a",
    "a runner with a quoted script": "npx -c 'a | b' c", "a runner with --call=": "npx --call='a | b' --call=$(c)", "double dash of a runner": "uv run -- a -- b",
    "a runner's options in order": "npx -z -y -p -z --a=b -w c d", "a runner behind sudo": "sudo -u x npx a", "a runner behind env": "env A=1 npx env A=2 B=$(c) a",
    "a runner behind xargs": "xargs npx a <b >c", "a runner with a substitution": "npx $(a) b -c d", "two subcommands": "pnpm exec dlx a; pnpm dlx exec a",
    "a runner that runs a shell": "npx sh -c 'uv run git push'", "a dash for a runner": "npx - a", "a runner with nothing to run": "npx; npx -p; uv; uv run; npx --",
    "git in directories": "git -C a -C b c; git -C a/ -C b c; git -C /a -C /b c; git -C a -C '' c; git -C a -C $(b) c; git -C $(a) c; git -C '' c",
    "git with config": "git -c A.B=C -cD.E=F=G -c H -c=I -c A=B J -c K", "git without a subcommand": "git; git -C a; git -C; git --git-dir b; git --bare",
    "git with options": "git --git-dir x --work-tree=y --bare -p z", "options of every kind": "a -bc -e f -ge -hei j --message k --mes l --m=n --message=o -- -p --q",
    "an option of one dash": "a - -- -", "non-ASCII options": "a -é\ud800b --é=f -@x", "an option value at the end": "a -xe; a --message",
    "abbreviated long options": "a --fo --forc --force --forced --f --del --rec --",
    "busybox": "busybox sh -c a; busybox", "path before a program": "/bin/bash -xc 'a'; /; a/",
}
# one command for each pair: one word that may be the file is enough for it to count as used again
EDGES |= {f"the glob {glob} for a file": f"cat >ab-c.sh; b {glob}" for glob in (
    "*", "a*", "*?", "[a]*", "[!a]*", "[a-c]b*", "[]a]*", "[!]a]*", "[a", "ab[-]c.*", "ab[+--]c.sh", "a**h", "*.[st]h", "x/*.sh",
    "x,ab*", "[[]", "*a", "b*", "ab?c.sh?", "[]", "[!]", "a[b-]-c.sh", "*[h", "*-*-*", "[a-a]*", "[b-c]*", "ab-[a-b].sh")}
EDGES |= {f"the glob {glob!a} for an odd file": f"a >\ud800é; b {glob}" for glob in ("??", "[\ud800]?", "?[à-ê]", "?[à-é]", "[!é]é", "???")}
EDGES |= {f"{target} by {word}": f"a >{target}; b {word}"
          for target in ("x/y", "-/x", "./x/../y", "//x/y", "///x/y", "/y", "../y", "/", ".", "''", "x/", "..")
          for word in ("x", "./x", "//x", "/x", "/", "..", ".", "''", "-", "x/y/z", "./", "y", "/y", "//y")}
EDGES |= {f"{first} beside {second}": f"{first}; {second}" for first, second in (
    ("npx a$(b)", "npx a"), ("npx a", "npx a >x"), ("npx a", "npx a <x"), ("A=1 npx a", "A=2 npx a"), ("A=1 npx a", "B=1 npx a"),
    ("A=1 B=2 npx a", "B=2 A=1 npx a"), ("cat >aXbYb", "b *a*b"), ("a >b-", "b [a-]?"), ("git -C a -C $(b)x c", "git -C $(b)x -C a c"))}
EDGES |= {f"substitutions {depth} deep in a script of a runner": f"npx sh -c '{'<$(' * depth}a >b{')' * depth}'" for depth in range(3, 8)}
EDGES |= {f"text beside {command}": f"{command} <<'E'\nrm a\nE" for command in (
    "a | busybox sh; cat", "sh - a; cat", "sh -c a -; cat", "/usr/bin/xargs sh a; cat", "sh a; sudo -u /bin/sh cat")}
EDGES |= {f"a heredoc for a file by the glob {part}": f"sh a; cat >x.sh <<'E'; b \"k{part}\"\nrm a\nE"
          for part in (" x*", "/x*", "=x*", ":x*", ",x*", "'x*'")}
EDGES |= {f"the long option {option}": f"a {option}" for option in (
    "--f", "--fo", "--forced", "--re", "--rec", "--de", "--del", "--dele", "--al", "--all", "--")}
EDGES |= {
    "a heredoc for a file by a glob after =": "sh a; cat >x.sh <<'E'; b k=*.sh\nrm a\nE", "a heredoc for a file named as an option": "sh a; cat >-x <<'E'; b -x\nrm a\nE",
    "a heredoc's text for a shell too": "cat <<'E'; sh <<'F'\nrm a\nE\nrm a\nF", "a quoted backtick in a delimiter": 'a <<"E`"\n$(b)\nE`\n$(c)',
    "a quoted backslash in a delimiter": 'a <<"E\\F"\n$(b)\nE\\F\n$(c)\nEF\n$(d)', "an escaped star as the delimiter": "a <<\\*\n$(b)\n*\n$(c)",
    "a heredoc for a file by a glob in double quotes": "sh a; cat >x.sh <<'E'; b 'k\"x*\"'\nrm a\nE", "a heredoc beside one for a shell": "sh <<'F'; cat <<'E'\nrm b\nF\nrm a\nE",
    "two double dashes of a runner": "npx -- -- a", "an option after a runner's double dash": "npx -- -z a", "git with a config joined to its option": "git -cA push",
    "a heredoc in the word after a quoted <<": "a 'x <<'y<<E'z'\n$(b)\nEz\n$(c)",
    "an escaped surrogate as the delimiter": "a <<\\\ud800\n$(b)\n\ud800\n$(c)",
}
ODD = ["\0", "\x01", "\x0b", "\x0c", "\r", "\x1b", "\x1c", "\x1f", "\x7f", "\x85", "\u00a0", "\u1680", "\u2003", "\u200b",
       "\u2028", "\u3000", "\ufeff", "é", "ß", "²", "½", "٣", "①", "一", "𝟙", "😀", "e\u0301", "\ud800", "\udc80", "\ufffd",
       "\n", "\r\n", "\t", "\\", "'", '"', "`", "$(", ")", "(", "#", "&", "|", "<", ">", "<<", "=", "{", "}", "!", "-", "2"]

# what each simple command is asked for: options that take a value, and abbreviations of long ones
OPTIONS = [("", ()), ("efBTM@", ("--message", "--force-with-lease")), ("bcjou", ("--template", "--separate-git-dir"))]
HAS_LONG = [("--force", 4), ("--recursive", 3), ("--delete", 5), ("--all", 3)]
USED_AGAIN = 4  # of so many simple commands, and so many words of each
SHELLS = ["bash -c ", "sh -lc ", "/bin/zsh -c -- ", "busybox sh -c ", "eval ", "sudo bash -xc ", "fish -C -c "]
RUNNERS = ["npx ", "uv run ", "npm exec -- ", "pnpm --silent dlx -z ", "npx -c ", "yarn exec --call=", "sudo npx -y ", "uv -q run --with x "]
FEEDS = ["bash", "sh -s", "cat >x.sh", "tee d/x.sh", "cat", "source /dev/stdin", "sudo sh", "npx sh", "cat | sh; cat", "ssh a sh", "python3 -"]
USES = ["bash x.sh", ". ./*.sh", "sh d/*", "bash -c 'a'", "sh y.sh", "xargs sh", "cat d", "echo x.sh", "bash <x.sh", "sh $A", "git add ."]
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
        lambda: rng.choice(RUNNERS) + command,
        lambda: rng.choice(RUNNERS) + shlex.quote(command),
        lambda: f"{rng.choice(FEEDS)} <<{delimiter}; {rng.choice(USES)}\n{command}\n{body}\n{other}",
        lambda: f"{rng.choice(FEEDS)} <<{delimiter}\n{command}\nE\n{rng.choice(USES)}",
        lambda: "git " + rng.choice(["-C a ", "-C /b ", "-c A.b=C ", "-cD=e ", "--git-dir x ", "--bare ", "-C $(a) "]) + command.removeprefix("git "),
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
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and python_parse(node.value, False) != {}:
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
    for (program, sub), options in SH.RUNNERS.items():
        runner = f"{program} {sub}".strip()
        for before in ("", "sudo ", "A=1 "):
            yield f"{before}{runner} git push"
            yield from (f"{before}{runner} {option} value git push" for option in sorted(options | SH.RUNNER_FLAGS | SH.RUNNER_SHELL))
            yield from (f"{before}{runner} {option}=value git push" for option in sorted(options | SH.RUNNER_FLAGS | SH.RUNNER_SHELL))
        yield from (f"{program} {option} {sub} git push" for option in sorted(options))
    yield from (f"git {option} value push -f" for option in sorted(SH.GIT_GLOBAL_VALUE))
    yield from (f"git {option}=value push -f" for option in sorted(SH.GIT_GLOBAL_VALUE))
    text = " <<'E'\nrm a\nE"
    shells = [*sorted(SH.SHELLS), *(f"busybox {shell}" for shell in sorted(SH.BUSYBOX_SHELLS))]
    yield from (f"{shell}{text}" for shell in [*shells, "eval", "source", ".", *(f"source {name}" for name in sorted(SH.STDIN))])
    yield from (f"sh a; {command}{text}" for shell in shells for command in (f"cat {shell}", f"sudo -u {shell} cat", f"/bin/{shell} -x"))
    yield from (f"sh a; cat >x.sh <<'E'; {program} *.sh\nrm a\nE" for program in ("cd", "pushd", "mkdir", "echo", "printf", "cat"))


def known_characters() -> list[str]:
    return [chr(code) for code in range(sys.maxunicode + 1) if unicodedata.category(chr(code)) not in ("Cn", "Co")]


def in_blocks(characters: list[str]) -> Iterator[list[str]]:
    """The ASCII ones one by one, the rest 256 together."""
    ascii_only = [c for c in characters if c < "\x80"]
    yield from ([c] for c in ascii_only)
    yield from (characters[i:i + 256] for i in range(len(ascii_only), len(characters), 256))


def every_character() -> Iterator[str]:
    """Commands that hold each character this Python knows where a digit or a space would matter to `parse`: before a
    redirection, in a duration, in a heredoc's delimiter."""
    for form in ("a {0}>f;", "timeout {0} a;", "cat <<E{0}F\nx\nE\nE{0}F\n"):
        yield from ("".join(map(form.format, block)) for block in in_blocks(known_characters()))


def every_delimiter() -> Iterator[str]:
    """Heredocs with each character this Python knows in the delimiter: to `heredocs`, one of letters and numbers ends
    its body, and one with almost any other character does not."""
    known = known_characters()
    blocks = ["".join(block) for block in in_blocks([c for c in known if c.isalnum()])]
    yield from (f"a <<E{text}\n$(b)\nE{text}\n$(c)" for text in [*blocks, *(c for c in known if not c.isalnum())])


def corpus() -> dict[str, str]:
    """The distinct commands, each with the name of where it came from."""
    rng = random.Random(20270101)
    found = {command: f"edge: {name}" for name, command in EDGES.items()}
    found |= {command: "table entry" for command in every_table_entry() if command not in found}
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


def python_parse(command: str, expanded: bool) -> dict:
    """What the Python reader makes of `command`, in the shape cmd/shelldump prints."""
    try:
        return found(simples=dumped(SH.parse(SH.Expanded(command) if expanded else command)))
    except SH.OutOfTime:  # the one failure it has; any other ends this test
        return {"error": "OutOfTime"}


def found(**parts: list) -> dict:
    return {name: part for name, part in parts.items() if part}


def dumped(simples: list) -> list:
    return [[[*map(word, s.argv)], [[encoded(k), word(v)] for k, v in s.env.items()], [*map(word, s.writes)],
             [*map(word, s.reads)], [*map(word, s.heredocs)], [*map(word, s.prefix)]] for s in simples]


def python_commands(command: str) -> dict:
    """`python_parse` for `commands`, with what the other functions make of each simple command."""
    try:
        simples, docs, run_from = SH.commands(command, math.inf)
    except SH.OutOfTime:
        return {"error": "OutOfTime"}
    return found(
        simples=dumped(simples), heredocs=[[encoded(body), quoted] for body, quoted in docs], scripts=[*map(encoded, run_from)],
        calls=[python_calls(s) for s in simples],
        used=[SH.used_again(target, s, simples, math.inf) for s in simples[:USED_AGAIN] for target in [*s.writes, *s.argv][:USED_AGAIN]])


def python_calls(simple: Any) -> list:
    git, script = SH.git_call(simple), SH.shell_body(simple)
    calls = [git and [word(git.sub), [*map(word, git.args)], [*map(encoded, git.config)], word(git.directory or "")],
             None if script is None else word(script)]
    for short, long in OPTIONS:
        letters, names, positional = SH.options(simple.argv, short, long)
        calls += [[encoded(c) for c in sorted(letters)], [*map(encoded, names)], [*map(word, positional)],
                  [SH.has_long(names, full, minimum) for full, minimum in HAS_LONG]]
    return calls


def same_but_key_case(go: dict, python: dict) -> bool:
    """Whether the two results differ only in how a whole text is lowercased in the key of a `git -c`."""
    def without_case(result: dict) -> dict:
        calls = [[git and [*git[:2], [known(entry) for entry in git[2]], *git[3:]], *rest] for git, *rest in result.get("calls", [])]
        return result | {"calls": calls}

    def known(entry: str) -> tuple[str, str]:
        key, _, value = base64.b64decode(entry).decode("utf-8", "surrogatepass").partition("=")
        return key.replace("i\u0307", "i").replace("ς", "σ"), value

    return without_case(go) == without_case(python)


# The accepted differences: why, a command that still shows it, and whether the results of a command differ only so.
KNOWN = [
    (("the key of `git -c` is lowercased letter by letter in Go, and by Python's rules for a whole text in Python: git"
      " knows no key with such a letter"), "git -c \u0130=1 a",
     lambda command, go, python: same_but_key_case(go, python)),
    (("a glob with a range from a higher to a lower character matches any character in Go, so that a file counts as used"
      " again and its text is read: Go reads more"), "a >x; b [z-y]",
     lambda command, go, python: any(low > high for low, high in re.findall(r"(?=\[[^]]*?(.)-([^]]))", command))
     and ("error" in go or "error" not in python and all(len(go.get(k, [])) >= len(python.get(k, [])) for k in ("simples", "scripts"))
          and all(g or not p for g, p in zip(go.get("used", []), python.get("used", []))))),
]


def readable(result: dict) -> str:
    """A result with its base64 turned back into text; the name of a failure as it is."""
    def text(value: list | str | bool | None) -> object:
        if isinstance(value, list):
            return [text(v) for v in value]
        return base64.b64decode(value).decode("utf-8", "surrogatepass") if isinstance(value, str) else value

    return result.get("error") or ascii({name: text(part) for name, part in result.items()})[:4000]


def python_tables() -> dict[str, list[str]]:
    """Every table and limit of the Python reader: its public names in capitals that hold a set, a dict or a number."""
    def entries(value: object) -> list[str]:
        if isinstance(value, dict):
            names = {key: " ".join(key if isinstance(key, tuple) else (key, "")) + ":" for key in value}
            return sorted([*names.values(), *(f"{names[key]} {option}" for key in value for option in value[key])])
        return sorted(value) if isinstance(value, set) else [str(value)]

    return {name: entries(value) for name, value in vars(SH).items() if name.isupper() and isinstance(value, (set, dict, int))}


def build(work: Path) -> Path:
    """The Go side. No Go toolchain, or a failed build, fails this test: it must never pass without comparing."""
    go = shutil.which("go") or "/usr/local/go/bin/go"
    binary = work / "shelldump"
    subprocess.run([go, "build", "-buildvcs=false", "-o", str(binary), "./cmd/shelldump"], cwd=ROOT, check=True, timeout=300)
    return binary


def ask(binary: Path, requests: list[dict]) -> list[dict]:
    """The answers of cmd/shelldump. One too few ends this test."""
    done = subprocess.run([str(binary)], input="\n".join(map(json.dumps, requests)), capture_output=True, text=True,
                          timeout=300, check=False)
    answers = [json.loads(line) for line in done.stdout.splitlines()]
    check("every request was answered", done.returncode == 0 and len(answers) == len(requests),
          (done.returncode, len(answers), done.stderr[:2000]))
    return answers


def request(command: str, call: str, expanded: bool = False) -> dict:
    return {"call": call, "command": encoded(command), "expanded": expanded, "used_again": USED_AGAIN,
            "options": [{"short": short, "long": long} for short, long in OPTIONS],
            "has_long": [{"full": full, "minimum": minimum} for full, minimum in HAS_LONG]}


def compare(work: Path) -> None:
    binary = build(work)
    tables = ask(binary, [{"call": "tables"}])[0]["tables"]
    python = python_tables()
    wrong = {name: sorted(set(tables.get(name, [])) ^ set(python.get(name, []))) for name in tables.keys() | python.keys()
             if sorted(tables.get(name, [])) != python.get(name)}
    check("the two readers have the same tables", not wrong, f"entries of only one of them: {wrong}")

    commands = corpus()
    calls = [(command, "commands", False) for command in [*commands, *every_delimiter()]]
    calls += [(command, "parse", False) for command in every_character()]
    # `commands` parses the long ones too, and Python takes seconds for each
    calls += [(command, "parse", False) for command in commands if len(command) < 10_000]
    calls += [(command, "parse", True) for command in EDGES.values() if len(command) < 10_000]
    answers = ask(binary, [request(*call) for call in calls])
    different, accepted = 0, 0
    for (command, call, expanded), go in zip(calls, answers):
        python = python_commands(command) if call == "commands" else python_parse(command, expanded)
        if go == python:
            continue
        if call == "commands" and any(same(command, go, python) for _, _, same in KNOWN):
            accepted += 1
            continue
        different += 1
        if different == 1:
            print(f"FIRST DIFFERENCE ({commands.get(command, 'every character')}, {call}, expanded={expanded})\ncommand: {command[:2000]!a}\n"
                  f"python:  {readable(python)}\ngo:      {readable(go)}")
    print(f"{len(commands)} commands and every character, {len(calls)} comparisons, {accepted} accepted"
          f" differences, {different} others")
    check("the corpus is large enough", len(commands) >= MIN_COMMANDS, len(commands))
    check("the two readers agree", different == 0, f"{different} differences")
    for (why, command, same), go in zip(KNOWN, ask(binary, [request(command, "commands") for _, command, _ in KNOWN])):
        python = python_commands(command)
        check(f"still a difference: {why}", go != python and same(command, go, python), (command, readable(go)))
    reached = {name: "past the" not in name for name in EDGES if re.search(r"(to|past) the (\w+ )?limit", name)}
    wrong = [name for name, read in reached.items() if ("error" in python_commands(EDGES[name])) == read]
    check("each limit is reached by one more", not wrong and len(reached) == 12, (wrong, len(reached)))


if __name__ == "__main__":
    sys.exit(run("go-shell-", compare, lambda: (len(PASSED), len(FAILED))))
