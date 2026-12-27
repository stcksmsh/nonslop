#!/usr/bin/env python3
"""Compares the fast hook program (fast/) with the Python hooks on generated and recorded commands.

    python3 tests/guard_fuzz.py reader <binary> [seed] [count]

test_guard_fast.py runs a small part of it; run_all's glob does not match this file. The rule it
checks: what the fast program answers itself is what Python answers, and it may hand over anything.
"""
from __future__ import annotations

import json
import random
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "plugin" / "tools" / "slopstop"))
import shellcmd  # noqa: E402

WORDS = ("git push rm -rf / bash sh -c eval source . - -- env A=1 A=$(x) sudo -u timeout 5s nice -n xargs npx uv run npm exec "
         "pnpm dlx --call=ls -c --with -y --foo -x cat a.txt ./a.txt *.txt [a-c].txt [!a]* t? t busybox if then do { } ! time "
         "coproc function f for x in /dev/null /dev/stdin /tmp/a.txt ../b '' \"\" \u00e9 2 1 echo mkdir cd cp").split()
GLUE = [" ", " ", " ", " ", "\n", " ; ", " && ", " | ", "|&", " & ", "(", ")", "$(", "`", "'", '"', "\\", "\\\n", " > ", ">>",
        "2>", "&>", " < ", "<<<", " <<E\n", "\nE\n", " <<'E'\n", " <<-E\n", "\t", ' <<"E F"\n', "<(", ">(", " #", "${", "<<",
        "\x0b", "\x1f"]
FILES = ("a.txt ./a.txt b.txt d/a.txt a-b.txt *.txt [a-c].txt [!b]*.txt [a-].txt [c-a].txt [a-c-e]* d . .. xa.txt a.txt2 ?.txt "
         "d/../a.txt 'q a.txt' $(pwd)/a.txt \"\" [ab a[].txt []a]*").split(" ")
PROGRAMS = "git|gh|rm|mv|cp|ln|cat|tee|sed|grep|rg|ls|bash|sh|env|sudo|uv|npx|npm|pnpm|cd|echo|printf|eval|find|xargs|timeout|python3|nonslop"
RECORDED = re.compile(r'"((?:' + PROGRAMS + r')[ ](?:[^"\n\\]|\\.){2,300})"')


def recorded() -> list[str]:
    """Every command-like string literal in the hook tests."""
    found = set()
    for path in sorted(TESTS.glob("test_*.py")):
        for text in RECORDED.findall(path.read_text(encoding="utf-8")):
            try:
                found.add(json.loads(f'"{text}"'))
            except ValueError:
                continue
    return sorted(found)


def mutated(r: random.Random, commands: list[str]) -> str:
    s = list(r.choice(commands))
    for _ in range(r.randrange(0, 5)):
        i, q = r.randrange(len(s) + 1), r.random()
        if q < .4:
            s[i:i] = [r.choice(GLUE)]
        elif q < .7:
            s[i:i + r.randrange(1, 4)] = []
        else:
            s[i:i] = [r.choice(WORDS)]
    return "".join(s)


def random_words(r: random.Random) -> str:
    return "".join(r.choice(WORDS) + (r.choice(GLUE) if r.random() < .6 else " ") for _ in range(r.randrange(1, 16)))


def heredoc_case(r: random.Random) -> str:
    """A heredoc, something that may run it as a script, and more commands: the part of the reader that
    random words hardly reach."""
    def name() -> str:
        return r.choice(FILES)
    end = r.choice(["E", "'E'", '"E"', "\\E"])
    head = r.choice([f"cat > {name()} <<{end}\n", f"tee {name()} <<{end}\n", f"cat <<{end} > {name()}\n", f"python3 - <<{end}\n"])
    body = r.choice(["rm -rf /", "git push $(x `y`)", "echo \\) $(a \\) b) c", "a.txt"])
    shell = r.choice([
        "bash -c 'ls %s'", "sh -c 'cat %s'", "bash %s", "source %s", "eval ls %s", 'eval "x$(y) \\$(rm %s) \\`z\\`"',
        'eval "$(echo $(pwd)) %s"', "bash -c 'ls' && %s", "echo %s | bash", "xargs bash -c %s", "$(echo \\) %s \\( )",
        "bash -c 'eval \"a \\$(b %s)\"'"]) % name()
    more = "".join(r.choice(["; ", "\n", " && "]) + r.choice(["echo", "cat", "cd", "mkdir", "rm", f"A={name()} ls", "xargs rm", "printf"])
                   + " " + name() for _ in range(r.randrange(3)))
    parts = [head + body + "\nE\n", shell + "\n", more.lstrip("; &\n") + "\n"]
    r.shuffle(parts)
    return "".join(parts)


def shell_cases(r: random.Random, count: int) -> list[str]:
    real = recorded()
    makers = [lambda: mutated(r, real), lambda: random_words(r), lambda: heredoc_case(r)]
    return real + [makers[i % 3]() for i in range(count)]


def read_by_python(command: str) -> object:
    def word(w: str) -> list:
        return [str(w), isinstance(w, shellcmd.Expanded)]

    def words(ws: list[str]) -> list:
        return [word(w) for w in ws]
    try:
        simples, docs, scripts = shellcmd.commands(command, float("inf"))
    except shellcmd.OutOfTime:
        return "OutOfTime"
    return [[[words(s.argv), {k: word(v) for k, v in s.env.items()}, words(s.writes), words(s.reads),
              [str(b) for b in s.heredocs], words(s.prefix)] for s in simples],
            [[body, bool(quoted)] for body, quoted in docs], [str(s) for s in scripts]]


def compare_reader(binary: str, commands: list[str]) -> tuple[Counter, list[tuple]]:
    """How often the fast reader handed over, by reason, and where it answered something else than Python."""
    run = subprocess.run([binary, "read"], input="\x1e".join(commands).encode(), capture_output=True, check=True)
    lines = run.stdout.decode().split("\n")[:-1]
    if len(lines) != len(commands):
        raise SystemExit(f"{len(lines)} answers to {len(commands)} commands")
    handed, bad = Counter(), []
    for command, line in zip(commands, lines, strict=True):
        answer = json.loads(line)
        if isinstance(answer, str):
            handed[answer.partition(":")[0]] += 1
            continue
        expected = read_by_python(command)
        if expected != answer:
            bad.append((command, expected, answer))
    return handed, bad


def main() -> int:
    what, binary = sys.argv[1:3]
    seed, count = int((sys.argv[3:] or ["1"])[0]), int((sys.argv[4:] or ["20000"])[0])
    r = random.Random(seed)
    if what == "reader":
        cases = shell_cases(r, count)
        handed, bad = compare_reader(binary, cases)
    else:
        raise SystemExit(__doc__)
    print(f"{len(cases)} compared, {sum(handed.values())} handed over {dict(handed)}, {len(bad)} different")
    for case, expected, answer in sorted(bad, key=lambda b: len(str(b[0])))[:5]:
        print(f"{case!r}\n  python {json.dumps(expected)[:600]}\n  fast   {json.dumps(answer)[:600]}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
