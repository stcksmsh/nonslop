"""The Go judges of readers and recursive searches (internal/secret) against the Python ones (plugin/scripts/guard.py): the
same tables, and the same result of each function for every command and every tree of a corpus that is the same on every
run. The corpus is named edge cases, every entry of the Python tables and words beside it, the string literals of the
guard's tests, and mutations of all those. KNOWN lists the differences that are accepted: in each only Go is stricter.
No command of the corpus is run: both sides only read it, and look at made-up files in the test's own folder.
Builds the Go side, and fails without a Go toolchain. Run: python3 tests/test_go_reader_parity.py"""
import functools
import itertools
import json
import os
import random
import re
import resource
import shutil
import string
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import test_go_guard_frame as frame
from harness import ROOT, run
from test_go_secret_parity import GUARD, NEWLINE, PRIVATE, PUBLIC, ask_go, literals
from test_go_secret_parity import mutated as mutated_word
from test_go_shell_parity import mutated

check, SH = frame.check, GUARD.SH

MUTATIONS = 6_000
TREES = 60
BATCH = 5_000  # cases
MIN_COMMANDS = 10_000  # with the trees
MAX_CPU = 60  # seconds, of this test and the programs it starts
LONGEST = 2_000  # characters of a mutation: Python reads some long ones for seconds
Case = list[Any]  # function, name, base, whether a public file passes, and the words of the command

SEARCHES = ("grep", "egrep", "rg", "ag")
PROGS = (*SEARCHES, "fgrep", "jq", "sed", "awk", "yq", "cat", "")
FILES = {".env": "A=made-up", "public.pem": PUBLIC, "private.pem": PRIVATE, "notes.txt": "x", "d/a.py": "x", "d/.env": "A=made-up", "e/x": "x",
         "recurse": "x", "home/.ssh/id": "x"}
LINKS = {"link": ".env", "dirlink": "d", "broken": "nowhere"}

READ = [
    "cat .env", "cat -- .env", "cat < .env", "echo $(< .env)", "< .env", "cp .env x", "cp x .env", "cp -t d .env", "cp --target-directory=d .env", "cp --target-directory d .env",
    "~/.ssh/cat x", "cat -a/.env", "cp", "cp .env","cp -r .env", "dd if=.env", "dd of=.env", "dd if=a if=.env of=b", "dd", "sed -n 1p .env", "sed .env", "sed -i .env x", "sed -e .env -e x", "sed --expression=p .env",
    "grep x .env", "grep -e x .env", "grep -f .env x", "grep -ex .env", "grep -f.env x", "grep --file=.env x", "grep --file .env x", "grep --regexp x .env",
    "grep --regexp= .env", "grep --regexp=$'a\\nb' .env", "grep --regexp='a\nb' .env", "grep --regexps x .env", "grep -e", "grep -f", "grep --file", "grep -- x .env", "grep -- .env", "grep -x -- -f .env", "grep - .env", "grep x -",
    "jq . .env", "jq --rawfile a .env .", "jq --arg a .env .", "jq --arg a", "jq --rawfile", "jq --rawfile a", "jq -f .env x", "jq --from-file .env x", "jq .env", "jq -n --slurpfile a b . .env",
    "rg --arg a .env .", "awk -f .env x", "awk -f x .env", "awk -F x .env", "awk -v a=b '{print}' .env", "/usr/bin/cat .env", "./grep -f .env", "a/ .env", "'a b/cat' .env",
    "cat -n a -b .env -", "cat .env -n", "grep .env -r x", "grep x a b .env -n", "ag -A 3 .env x", "ag -A .env x", "ag -A \u00b2 x y", "ag -A 1\u00b2 x y", "ag -A \u0663 x y", "ag -A '' x y", "cat '.env.example\n'", "cat '.env.example\n' .env", "cat ~/.ssh/config '.ssh/config\n'", "ag -A3 .env x", "ag -A", "ag -AB 3 x", "ag -G 3 x y", "ag -rA 3 x y",
    "ag --context 3 x", "ag --after 3 x", "ag --before 3 x", "ag --context=3 x", "grep --context 3 x", "ag --depth 3 x", "rg --depth 3 x", "ag --ignore .env x", "rg --ignore .env x", "diff .env x", "tee .env", ". .env",
    "source .env", "ls .env", "rm < .env", "cat ~/.ssh/id", "cat $HOME/.ssh/id", "cat public.pem", "cat private.pem", "cat *.pem", "cat d/.env", "cat link", "cat x.pem", "cat .env.example",
    "cat '.e'nv*", "cat \".env*\"", "cat \\*", "cat \\.e\\*", "cat '.e*' .e*", "cat .e* '.e*'", "cat '.e*'; cat .e*", "cat '.e*'", "cat \"*.pem\" '*.pem'", "cat a'*'", "cat '*", "cat \"a*", "cat a\"b*\"c",
    "cat '{.env,a}'", "cat {.env,a}", "cat '['", "cat '.[e]nv'", "cat a#'*'\n'?'", "# '*'", "cat '*'#'?' '['\n{", "cat '*';'?'&'['|'{'", "cat a\\\n'*'", "cat '*\n'", "cat 'a'\\''*'", "cat a\\'*", "cat \"\\\"*\"",
    "cat x'\"*", "cat \"'*'\"", "cat ''*", "cat \\\\*", "cat '*'\r\ncat", "cat\t'*'", "cat '*'>'?'", "cat ('*')", "cat \u00a0'*'", "cat \x0b'*'", "cat '*'\x0c",
]
SUBSTITUTE = [
    "cat \"$(printf .e)nv\"", "cat \"$(ls)\"", "cat x/$(a).env", "cat `a`nv", "cat `a`", "cat $(a $(b))nv", "cat $(a $(b)", "cat `a", "cat $(a", "cat .e$(a)", "cat $(a)$(b)", "cat $(a).$(b)", "cat .$(a)",
    "cat e$(a)nv", "cat .[!x]nv", "cat .[^x]nv", "cat x$(a)", "cat $(a)/x", "cat $(a)/.env", "cat $(a)/", "cat /$(a)", "cat d/$(a)nv", "cat d/x$(a)nv", "cat < $(a)nv", "cat < .e$(a)", "cat .env $(a)", "cat $((1+2))nv", "cat $(a)nv .e$(b)", "cat .e$(b) $(a)nv",
    "$(a)nv", "$(a) .env", "$(a)cat .env", "rm $(a)nv", "if cat $(a)nv; then b; fi", "grep $(a)nv x", "grep -f $(a)nv x", "cat \\$(a)nv", "cat '$(a)nv'", "cat $(a `b`)nv", "cat `a $(b)`nv", "cat $(a)_rsa", "cat $(a)b.pem",
    "cat \x01nv", "cat \x01nv $(a)", "cat $(a)\x01", "cp $(a)nv x", "cp x $(a)nv", "dd if=$(a)nv", "dd if=x/$(a)nv", "dd if=x/.$(a)v",
    "cat" + " $(a)x" * 20, "cat" + " $(a)x" * 7 + " .e$(a)", "cat" + " .e$(a)" * 20, "cat $(a)nv" + " $(a)x" * 7, "cat $(a)nv" + " $(a)x" * 8, "cat $(a)nv" + " x$(a)" * 8, "cat" + " $(a)x" * 8 + " $(a)nv", "cat $(a)nv $(b)nvrc",
]
SEARCH = [
    "grep x d", "grep -r x", "grep -R x", "grep -rn x", "grep -nr x .", "grep -nr x", "grep -d recurse x", "grep -drecurse x", "grep -d skip x", "grep --directories=recurse x", "grep --directories recurse x",
    "grep --directories skip x", "grep -d", "grep -e recurse x", "grep -m recurse x", "grep --recursive x", "grep --dereference-recursive x", "grep --recursive=x y", "egrep -r x", "fgrep -R x d", "grep -er x", "grep -e -r x",
    "grep -e --recursive x", "grep -r -e --help", "grep -r --help", "grep -h -r x", "grep -hr x", "grep -r", "grep -r x < f", "grep -r x <<< f", "grep -r x notes.txt", "grep -r x missing", "grep -r x missing/a", "grep -r x d e",
    "grep -r x link", "grep -r x dirlink", "grep -r x broken", "grep -r x ~", "grep -r x ..", "grep -r x ../d", "grep -r x '~nobody'", "grep -r x 'd*'", "grep -r x ''", "grep -rf d", "grep -r x '[' d", "grep -r x '{a'", "grep -r x 'a?'",
    "rg x", "rg -m 1 X", "rg -m 1 X d", "a | rg x", "rg x < f", "rg x <<< y", "rg x <<E\nb\nE", "rg --files", "rg -e --files", "rg --files d", "rg x d", "rg x notes.txt", "rg x missing", "rg", "rg -h", "rg -H x", "rg -V", "rg -v x",
    "ag -G x", "ag -G x y", "ag -g x", "ag x", "ag x -g", "ag -gx", "ag -h x", "ag x d < f", "ag -l x", "rg -l x d e", "/usr/bin/rg x", "find x", "git grep x", "rg -u x", "rg -uu x", "rg -U x", "rg -nu x", "rg -eu x", "ag -u x", "ag -U x",
    "ag -a x", "ag -la x", "ag -Aa x", "ag -A \u00b2 notes.txt", "ag -A \u00b2 d", "ag -A \u00b2 x d", "a | ag -A \u00b2 x d", "a | ag -A \u00b2 x", "ag -A \u0663 notes.txt", "rg -A \u00b2 notes.txt", "rg -A \u00b2 x notes.txt", "grep -u x", "cat -u x", "rg --no-ignore x", "rg --no-ignore-vcs x", "rg --no-ignore-vc x", "rg --no-ignored x", "rg --unrestricted x", "ag --unrestricted x", "ag --skip-vcs-ignores x", "ag --all-types x",
    "rg -e --no-ignore x", "rg '--no-ignore\n' x",
]
OPTIONS = [
    "", "-g '!.env'", "-g .env", "-g '!.e*'", "-g '*.py'", "-g '!*.py'", "-g '!**/.env'", "-g '**/.env'", "-g '!d/.env'", "-g '!/d/.env'", "-g '!d/**'", "-g !", "-g ''", "-g", "-g'!.env'", "-g=!.env", "--glob '!.env'", "--glob=!.env", "--glob=", "--glob",
    "--iglob '!.ENV'", "--iglob '!.env'", "--iglob=.env", "-t py", "-tpy", "-t ''", "-t", "--type py", "--type=py", "--type=", "--type", "--type-not py", "-T py", "--exclude=.env", "--exclude .env", "--exclude='.e*'", "--exclude=", "--exclude", "--exclude='*/.env'",
    "--exclude='d*'", "--exclude=a --exclude=.env", "--exclude-dir=d", "--exclude-dir d", "--exclude-dir=d/", "--exclude-dir=d//", "--exclude-dir=", "--exclude-dir=/", "--exclude-dir=e --exclude-dir=d", "--exclude-dir='*'", "--exclude-dir=.",
    "--include=*.py", "--include='.e*'", "--include=*.py --include=.env", "--include=", "--include", "--include .env --exclude .env", "--ignore .env", "--ignore=.env", "--ignore '**/.env'", "--ignore-dir d", "--ignore", "-e --exclude=.env", "--exclude='.[e]nv'",
    "--exclude='.[!a]nv'", "--exclude='.[^a]nv'", "--exclude='.[e'", "--exclude='.[]e]nv'", "--exclude='.[a-e]nv'", "--exclude='.[!a-d]nv'", "--exclude='.[a-de]nv'", "--exclude='.[e-]nv'", "--exclude='.[-e]nv'", "--exclude='[!]'", "--exclude='\\.env'", "--exclude='?env'",
    "--exclude='.??v'", "--exclude='*v'", "--exclude='*.e*n*v'", "--exclude='**'", "--exclude='.env\n'", "--exclude='[[:alpha:].]*'", "--exclude='.[a-]nv'", "--exclude='.[!e-]nv'", "--exclude='[z-a!.]env'", "--exclude='.[z-a]nv'", "-g '![z-a!.]env'", "--ignore '[z-a!.]env'", "--include='[z-a!.]env'", "-g '!a' -g .env", "-g '!.env' -g .env", "-g 'a' -g .env", "-g '!'",
]
SKIPPED = [(".env", ".env"), (".env", "d/.env"), (".env", "a/d/.env"), ("a.pem", "d/a.pem"), (".env\n", ".env\n"), ("", "."), ("\u00e9.pem", "d/\u00e9.pem")]
SCRIPTS = [
    "", " ", ";", "\n", "cat a; cd b", "cat a", "cat a && ls | wc -l", "python3 x.py", "python3 - <<E\na\nE", "python3 - a", "python3", "python3 -c code arg", "python3 -c code 'a b'", "python3 -c code -x", "python3 -c", "node -e x a.b", "node -p x", "node -x y",
    "bun run x", "bun x.ts", "bun ./x", "python3 x.py -o y", "python3 'a b.py'", "python3 -W.x", "./python3 x.py", "python x.py", "python2 x.py", "python3.12 x.py", "python3. x.py", "python3.1a x.py", "python4 x.py", "bash x.sh", "a/sh x.sh", "cd a; python3 x.py; cat b",
    "cp a b; python3 x.py", "python3 x.py; node y.js", "python3 \u00e9.py", "python3 '\u00b2.py'", "python3 'a\n.py'", "python3 a+b@c~d-e_f/g.py", "python3 a:b.py", "python3 -c x ''", "python3 ''", "python3 -", "python3.\u0663 x.py",
    "for f in a b; do cat $f; done", "for PATH in a; do cat b; done", "for Path in a; do cat b; done", "for f in a", "for f in; do cat a; done", "for f; do cat a; done", "for _ in a; do cat b; done", "for f1 in a; do cat b; done", "for in in in", "for \u00e9 in a; do cat b; done", "do for f in a",
    *(f"for {name} in a; do cat b; done" for name in ("a", "z", "aA", "aZ", "a@", "a[", "a\x7f", "a\u00e9", "~", "`", "{")), "cat a > 5", "cat a > -",
    "if cat a; then cat b; fi", "while cat a; do rm b; done", "{ cat a; }", "! cat a", "time cat a", "(cat a)", "case a in b) cat c;; esac", "env cat a", "A=1 cat a", "A=1", "/bin/cat a", "sort a", "sed p a",
    "cat a > b", "cat a >> b", "cat a 2>&1", "cat a >&2", "cat a >&-", "cat a >& b", "cat a >&2b", "cat a >/dev/null", "cat a > /dev/null 2>&1", "cat a &> b", "cat a &>/dev/null", "cat a >| b", "cat a <> b", "cat a < b", "cat a <& 3", "cat a > '/dev/null'", "cat a >", "cat a > ''", "cat a >& ''", "cat a >&\u00b2", "cat a >&1\u00b2",
    "cat a > ; b", "cat >&\u0663 a", "cat a 2> b", "cat a <<< b", "cat <<< 'a b'", "cat <<<<E", "cat <<E\na\nE", "cat <<'E'\na\nE", "cat <<\"E\"\na\nE", "cat <<\\E\na\nE", "cat <<-E\na\n\tE", "cat <<- E\na\nE", "cat << E; ls\na\nE", "cat <<E|wc\na\nE", "cat <<E>x\na\nE",
    "cat <<'E F'\na\nE F", "cat <<'E'F\na\nEF", "cat <<E'F'\na\nEF", "cat <<$E\na\n$E", "cat <<E\"\"\na\nE", "cat <<''\na\n", "cat <<", "cat << ", "cat <<\nE", "cat <<E", "cat <<E\r\na\r\nE\r\n", "cat <<E\x0ba\nE", "cat <<E\u00a0a\nE", "cat <<\u00c9\na\n\u00c9", "cat <<E.-_\na\nE.-_",
    "cat <<E <<'F G'\nE\nF G", "cat a <<<b <<'E F'\nE F", "cat <<A <<B\nA\nB", "echo $((1<<2))", "echo '<<'", "echo '<<a b'", "cat <<\u00b2\na\n\u00b2",
    "cat $'a'", "cat $\"a\"", "cat '$'a", "cat \"$'a'\"", "cat $(a)", "cat `a`", "cat '$(a)'", "cat <(a)", "cat >(a)", "cat \\$(a)", "cat ${a}", "cat $((1))",
    "rg --pre x a", "rg --pre=x a", "rg --prefix a", "rg --hostname-bin x", "rg --hostname-bin=x", "rg --hostname a", "grep --pre x a", "rg -p a", "openssl x509 -in a", "openssl x509 -in a -out b", "openssl x509 -in a --out b", "openssl x509 -in a -out=b", "openssl x509 -in a -outform b",
    "openssl x509 -in a '-out\n'", "openssl x509 -in a '-out\nx'", "openssl x509 -in a -writerand b", "openssl x509 -in a -writerand=b", "openssl x509 -in a -CA b", "openssl x509 -in a --CAkey b", "openssl x509 -in a -CX", "openssl x509 -in a x-out", "openssl x509 a", "openssl x509", "openssl", "openssl rsa -in a",
]
GIT = [
    "git show HEAD:.env", "git show x:.env.example", "git cat-file -p HEAD:a/.env", "git diff a:b", "git diff a:.env", "git show a:b:.env", "git show :.env", "git show :/.env", "git show :0:.env", "git show -a:.env", "git show .env", "git show HEAD", "git show HEAD:a.pem", "git show 'HEAD:.env.example\n'", "git show HEAD:a.KEY",
    "git show HEAD:a.pem HEAD:.env", "git cat-file -e HEAD:.env", "git cat-file -t HEAD:.env", "git cat-file -s HEAD:.env", "git cat-file -p -s HEAD:.env", "git show -s HEAD:.env", "git show -e HEAD:.env", "git cat-file blob HEAD:.env", "git -C d show HEAD:.env", "git show HEAD:~/.ssh/id", "git show HEAD:x.ssh/id",
    "git show HEAD:*.pem", "git show HEAD:", "git show", "git", "git show HEAD:.env/", "git show HEAD:.aws/credentials",
]
PIPED = [
    "a | rg x", "a |& rg x", "a || rg x", "a && rg x", "a & rg x", "a; rg x", "a\nrg x", "rg x <<< y", "rg <<< y x", "rg x < f", "rg x <<E\nb\nE", "a | (rg x)", "a | (rg x; rg y)", "a | ( (rg x) )", "a | b (rg x)", "a | { rg x; }", "a | { rg x; rg y; }", "a | { { rg x; } }", "a | rg { x", "{ rg x; }", "(a; rg x)",
    "a | A=1 rg x", "a | A=1 B=2 rg x", "a | A= rg x", "a | 1A=1 rg x", "a | A+=1 rg x", "a | \u00c9=1 rg x", "a | \u00b2A=1 rg x", "a | A\u00b2=1 rg x", "a | A-B=1 rg x", "a | A=1", "a | 'A'=1 rg x", "a | rg x > f", "a | rg > f x", "a | > f rg x", "a | 2>&1 rg x", "a | rg 'x y'", "a | r\"g\" \\x", "a | rg x | rg x", "a | rg x; rg x",
    "echo $(a | rg x)", "echo `a | rg x`", "echo $(echo $(a | rg x))", "a | rg $(b | c)", "a | rg \"$(b | c)\"", "a | while read x; do rg $x; done", "a |", "| a", "|", "a | | b", "a | ''", "a | '' b", "a | rg x # c", "a | rg 'x", "a | rg $(b", "<<< a", "a <<< b | c <<< d", "a <<< (b)", "a <<< ; b",
]
ODD = ["a | rg { x", "{ rg x <<< y; }", "cat 'a\\\n*'", "a | rg 'x\\\ny'", "a\0b", "cat .env\0", "cat\r\n.env\r\n", "grep -r x\r\n", "cat \u00e9.pem", "cat '\u00e9*'", "\u00e9 | \u00e9", "cat \u0130d_rsa", "rg x \u2028", "cat a\u0085b", "cat \U0001f600 '*'"]


def table_entries() -> Iterator[str]:
    """Commands with each entry of each table, and with words that only look like one."""
    def near(word: str) -> tuple[str, ...]:
        return word, word + "x", word[:-1], word.upper()

    for prog in sorted({*GUARD.READERS, *GUARD.PLAIN_READERS, *SH.SHELLS, *SH.KEYWORDS, "python", "python3", "python3.9", "node", "deno", "bun", "ruby", "perl", "php", "fish", "ls", "rm"}):
        for name in near(prog):
            yield from (f"{name} .env x", f"{name} x .env", f"{name} -r x", f"{name} a.b c", f"a; {name}", f"/bin/{name} -e .env .env")
    words = {*GUARD.JQ_NAMED, *GUARD.AG_LONG_OPTIONAL, *GUARD.AG_LONG_VALUED, *GUARD.LONG_VALUED, *itertools.chain(*GUARD.NO_CONTENT.values()),
             "--regexp", "--expression", "--file", "--from-file", "--no-ignore", "--no-ignore-vcs", "--unrestricted", "--skip-vcs-ignores", "--all-types"}
    for option, prog in itertools.product(sorted(words), PROGS[:-1]):
        yield from (f"{prog} {option} a .env b -r", f"{prog} {option}=a .env b -r", f"{prog} {option}x a .env b -r", f"{prog} {option[:-1]} a .env b -r", f"{prog} x -r {option}")
    for letter, prog in itertools.product(string.ascii_letters + "1=", PROGS[:-1]):
        yield from (f"{prog} -{letter} 1 .env d", f"{prog} -{letter}r .env d", f"{prog} -r{letter} recurse .env")


def commands() -> dict[str, str]:
    return corpus([*READ, *SUBSTITUTE, *SEARCH, *SCRIPTS, *GIT, *PIPED, *ODD, *(f"{prog} -r {option} x d" for option in OPTIONS for prog in ("grep", "rg", "ag")),
                   *(f"{prog} {option} -- x" for option in OPTIONS for prog in ("rg", "ag"))], table_entries(), MUTATIONS)


def corpus(edges: list[str], entries: Iterator[str], mutations: int) -> dict[str, str]:
    """The distinct texts of a corpus, each with where it came from."""
    rng = random.Random(20270102)
    found = dict.fromkeys(edges, "edge")
    for origin, texts in (("table entry", entries), ("literal", literals())):
        for text in texts:
            found.setdefault(text, origin)
    seeds = [text for text in found if len(text) < LONGEST // 4]
    wanted = len(found) + mutations
    while len(found) < wanted:
        text, other = rng.choice((edges, seeds)[rng.random() < 0.3]), rng.choice((edges, seeds)[rng.random() < 0.3])
        for _ in range(rng.randint(1, 2)):
            text = mutated_word(text, rng.choice((".env", "a", "x/")), rng) if rng.random() < 0.5 else mutated(text, other, rng)
        if len(text) < LONGEST:
            found.setdefault(text, "mutation")
    # the Go guard refuses a call with half a surrogate pair
    return {text: origin for text, origin in found.items() if not any("\ud800" <= c <= "\udfff" for c in text)}


def words_of(simple: Any, **more: object) -> dict:
    return {"Argv": simple.argv, "Reads": simple.reads, "Heredoc": bool(simple.heredocs), **more}


def cases(text: str, tree: Path) -> Iterator[Case]:
    """Each function of one command, with the arguments the Python guard gives it."""
    segments = GUARD.raw_segments(text)
    yield ["raw_segments", text, "", True]
    if segments is not None:
        yield ["only_reads", "", "", True, {"Segments": segments}]
        yield ["runs_one_script", "", "", True, {"Segments": segments}]
    for function in ("quoted_globs", "piped_argvs", "substituted_secret"):
        yield [function, "", "", True, {"Texts": [text, "a | b '*' $(c)nv"] if len(text) % 7 == 0 else [text]}]
    literal = dict.fromkeys(GUARD.quoted_globs([text]), True)
    for simple in SH.parse(text, keywords=True):
        used = {word: True for word in literal if word in simple.argv + simple.reads}
        for base, public in ((str(tree), True), ("", True), (str(tree), False)):
            yield ["reader_secret", "", base, public, words_of(simple, Literal=used)]
        if call := SH.git_call(simple):
            yield ["revision_secret", call.sub, "", True, {"Argv": call.args}]
        yield ["search_words", "", "", True, {"Argv": simple.argv}]
        for word in simple.argv[1:]:
            yield ["short_flags", word, simple.prog if simple.prog in PROGS else "", True]
        if simple.prog in (*SEARCHES, "fgrep", "cat"):
            for base, piped in ((tree, False), (tree, True), (tree / "d", False)):
                yield ["recursive_search", "", str(base), True, words_of(simple, Piped=piped)]
            yield ["reads_ignored", "", "", True, {"Argv": simple.argv}]
            for name, relative in SKIPPED[:3 if len(text) % 5 else None]:
                yield ["search_skips", name, "", True, {"Argv": simple.argv, "Relative": relative}]


def translations() -> Iterator[Case]:
    pairs = map("".join, itertools.product(string.ascii_lowercase, repeat=2))
    for name in (*(f"credentials_{pair}.json" for pair in pairs), "credentials-en.json", "credentials.en.json", "credentials_en_GB.json", "credentials_en-gb.json", "credentials_en_GBR.json", "credentials_en_G.json",
                 "credentials_en.json\n", "xcredentials_en.json", "credentials_en.jsonx", "credentials_enxjson", "credentials_en\u00e9\u00e9.json", "Credentials_en.json", ""):
        yield ["is_translation", name, "", True]


def python_says(case: Case) -> Any:
    function, name, base, public = case[:4]
    words: dict[str, Any] = case[4] if len(case) > 4 else {}
    argv, texts = words.get("Argv", []), words.get("Texts", [])
    simple = SH.Simple(list(argv), reads=list(words.get("Reads", [])), heredocs=["body"] if words.get("Heredoc") else [])
    with mock.patch.object(GUARD, "PUBLIC_OK", public):
        match function:
            case "raw_segments":
                return GUARD.raw_segments(name)
            case "only_reads" | "runs_one_script":
                return getattr(GUARD, function)(words["Segments"])
            case "reader_secret":
                return GUARD.reader_secret(simple, frozenset(words["Literal"]), Path(base) if base else None) or ""
            case "search_words":
                files, options = GUARD.search_words(argv)
                return [files, [list(option) for option in options]]
            case "short_flags":
                return sorted(GUARD.short_flags(name, base))
            case "substituted_secret":
                return GUARD.substituted_secret(texts) or ""
            case "revision_secret":
                return GUARD.revision_secret(SimpleNamespace(sub=name, args=argv)) or ""
            case "quoted_globs":
                return sorted(GUARD.quoted_globs(texts))
            case "recursive_search":
                found = GUARD.recursive_search(simple, Path(base), words["Piped"])
                return found and list(found)
            case "reads_ignored":  # as Guard.recursive_reason has it
                letters = GUARD.NO_IGNORE_LETTERS.get(simple.prog, set())
                return simple.prog in GUARD.GREPS or any(
                    bool(GUARD.NO_IGNORE.fullmatch(word) or letters & GUARD.short_flags(word, simple.prog)) for word, _, _ in GUARD.search_words(argv)[1])
            case "is_translation":
                return bool(GUARD.TRANSLATION.fullmatch(name))
            case "search_skips":
                return GUARD.search_skips(simple, name, words["Relative"])
            case "secrets_below":
                return [str(path) for path in GUARD.secrets_below(Path(base))]
            case "piped_argvs":
                return counted(GUARD.piped_argvs(texts).elements())
    raise ValueError(function)


def counted(argvs: Any) -> list:
    return sorted([list(argv), count] for argv, count in Counter(map(tuple, argvs)).items())


def same_shape(function: str, ours: Any) -> object:
    """A Go result in the shape python_says gives: what has no order there is sorted here."""
    return {"short_flags": lambda: sorted(set(ours)), "quoted_globs": lambda: sorted(ours or []), "piped_argvs": lambda: counted(ours)}.get(function, lambda: ours)()


def reads_as(case: Case, pattern: str, instead: str) -> Any:
    """What Python says of a command or its words with each character that matches `pattern` replaced."""
    def plain(word: str) -> str:
        return re.sub(pattern, instead, word)

    words = case[4] if len(case) > 4 else {}
    return python_says([case[0], plain(case[1]), *case[2:4], {**words, "Argv": [plain(word) for word in words.get("Argv", [])]}])


def only_newlines(ours: Any, theirs: Any) -> bool:
    """Whether each secret that only Go found is an exempt name with a newline at its end."""
    if isinstance(ours, str):
        return bool(NEWLINE.search(ours.rpartition(":")[2]))
    return set(theirs) < set(ours) and all(NEWLINE.search(path) for path in set(ours) - set(theirs))


# The accepted differences: why, an example, and whether a case, Go's result and Python's are one. In each, Go sees a
# secret, or leaves the question to the caller as not known, where Python does not.
KNOWN: list[tuple[str, Case, Callable[[Case, Any, Any], bool]]] = [
    ("only ASCII whitespace ends the delimiter of a heredoc in Go",
     ["raw_segments", "cat <<E\x0ba\nE", "", True],
     lambda case, ours, theirs: case[0] == "raw_segments" and ours is None and reads_as(case, r"[^\S \t\n\f\r]", "\0") is None),
    ("only decimal digits name a descriptor in Go",
     ["raw_segments", "cat a >&\u00b2", "", True],
     lambda case, ours, theirs: case[0] == "raw_segments" and ours is None and reads_as(case, "[\u00b2\u00b3\u00b9]", "x") is None),
    ("only decimal digits are a number for ag in Go, so that the next word is a file",
     ["search_words", "", "", True, {"Argv": ["ag", "-A", "\u00b2", "x"]}],
     lambda case, ours, theirs: case[0] == "search_words" and len(ours[0]) > len(theirs[0])
     and [len(part) for part in reads_as(case, "[\u00b2\u00b3\u00b9]", "x")] == [len(part) for part in ours]),
    ("only an ASCII name is a loop variable in Go",
     ["only_reads", "", "", True, {"Segments": [["for", "\u00e9", "in", "a"]]}],
     lambda case, ours, theirs: case[0] == "only_reads" and ours is False
     and any(words[i] == "for" and not words[i + 1].isascii() for words in case[4]["Segments"] for i in range(len(words) - 2))),
    ("a glob with a backwards range leaves no file out in Go",
     ["search_skips", ".env", "", True, {"Argv": ["grep", "-r", "--exclude=.[z-a!.]nv", "x"], "Relative": ".env"}],
     lambda case, ours, theirs: case[0] == "search_skips" and ours is False
     and any(low > high for word in case[4]["Argv"] for low, high in re.findall(r"(?=\[[^]]*?(.)-([^]]))", word))),
    ("an exempt name with a newline at its end is a secret in Go, as test_go_secret_parity.py has it",
     ["reader_secret", "", "", True, {"Argv": ["cat", ".env.example\n"], "Reads": [], "Literal": {}, "Heredoc": False}],
     lambda case, ours, theirs: case[0] in ("reader_secret", "substituted_secret", "revision_secret", "secrets_below") and only_newlines(ours, theirs)),
    ("Go searches the folder too when ag's number has other than decimal digits",
     ["recursive_search", "", "", True, {"Argv": ["ag", "-A", "\u00b2", "/", "/"], "Reads": [], "Piped": False, "Heredoc": False}],
     lambda case, ours, theirs: case[0] == "recursive_search" and case[4]["Argv"][0].rpartition("/")[2] == "ag" and ours is not None and ours[0][-1] == "." and set((theirs or [[]])[0]) < set(ours[0])
     and any(word.isdigit() and not word.isdecimal() for word in case[4]["Argv"])),
    ("with more than eight substitutions Python does not get to every reading",
     ["substituted_secret", "", "", True, {"Texts": ["cat $(a)nv" + " x$(a)" * 8]}],
     lambda case, ours, theirs: case[0] == "substituted_secret" and theirs == "" and GUARD.names_secret(ours)
     and any(text.count("$(") + text.count("`") // 2 > 8 for text in case[4]["Texts"])),
    ("with two secrets built around a substitution Go may name the other one",
     ["substituted_secret", "", "", True, {"Texts": ["cat $(a)nv $(b)nvrc"]}],
     lambda case, ours, theirs: case[0] == "substituted_secret" and theirs != "" != ours and GUARD.names_secret(ours)
     and any(text.count("$(") + text.count("`") // 2 > 1 for text in case[4]["Texts"])),
]


def answered(binary: Path, asked: Iterator[Case]) -> Iterator[tuple[Case, object]]:
    """Each distinct case and Go's result, from a few thousand at a time: all at once take 400 MB."""
    seen = set()
    while batch := list(itertools.islice(asked, BATCH)):
        new = [case for case in batch if (key := hash(json.dumps(case))) not in seen and not seen.add(key)]
        yield from zip(new, ask_go(binary, new)[1], strict=True)


def compare(binary: Path, asked: Iterator[Case], python_says: Callable[[Case], Any] = python_says, known: list = KNOWN) -> None:
    """Checks that both sides give the same results, but for the accepted differences, and that those still are."""
    count, accepted, different = Counter(), [], []
    for case, ours in answered(binary, asked):
        count[case[0]] += 1
        ours, theirs = same_shape(case[0], ours), python_says(case)
        if ours == theirs:
            continue
        why = next((why for why, _, is_known in known if is_known(case, ours, theirs)), "")
        accepted.append((why, case))
        if not why:
            different.append(f"{case!a}\n  python: {str(theirs)[:500]!a}\n  go:     {str(ours)[:500]!a}")
    print("cases:", dict(count))
    check(f"{count.total()} results are the same", not different, f"{len(different)} differ, first:\n" + "\n".join(different[:5]))
    for why, example, _ in known:
        check(f"still a difference: {why}", (why, example) in accepted, example)
    print("accepted:", dict(Counter(why for why, _ in accepted)))


def grow(tree: Path, files: dict[str, str], links: dict[str, str]) -> None:
    for name, text in files.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(text, encoding="utf-8")
    for name, target in links.items():
        (tree / name).symlink_to(target)


def trees(work: Path) -> list[Path]:
    """Folders to search: named edge cases, and random ones of secret and other names."""
    rng = random.Random(7)
    made = []

    def plant(files: dict[str, str], links: dict[str, str] | None = None) -> Path:
        made.append(work / f"tree{len(made)}")
        made[-1].mkdir()
        grow(made[-1], files, links or {})
        return made[-1]

    for depth in range(4):
        plant({"d/" * depth + ".env": ""})
    plant({})
    plant({".git/.env": "", "a/.git/.env": "", ".git/a/.env": ""})
    plant({"d/.env": "", "x/a": ""}, {"link": "d", ".npmrc": "nowhere", "x/.netrc": "a", ".envrc": "d"})
    plant({".env.example\n": "", "a/.env.example": "", "a/.env.sample\n": "", "a/b.key\n": PRIVATE})
    plant({".env/a": "", ".env/.env": "", "x.pem/y.pem": PRIVATE, "a.pem": PUBLIC, "b.pem": PRIVATE})
    (plant({"a/.env": "", "b/.env": ""}) / "a").chmod(0)
    for count in (GUARD.SCAN_MAX - 1, GUARD.SCAN_MAX):
        plant({**{f"a{i:04}": "" for i in range(count)}, "z.key": PRIVATE})
        plant({**{f"b/a{i:04}": "" for i in range(count - 1)}, "b/z.key": PRIVATE, "a/.env": ""})
    names = [".env", ".env.example", ".envrc", "a", "b", "B", "\u00e9", "z", "id_rsa", "\U0001f600.pem", "\uffee.pem", "x.key", "credentials_en.json", "a\nb.pem"]
    for _ in range(TREES):
        folders = ["", *(f"{name}.d/" for name in rng.sample(names, 3)), ".git/", ".ssh/", "a.d/b.d/"]
        plant({rng.choice(folders) + name: rng.choice((PUBLIC, PRIVATE)) for name in rng.choices(names, k=rng.randint(0, 12))} | {"~": ""})
    return made


def test_tables(binary: Path) -> None:
    ours = ask_go(binary, [["tables", "", "", True]])[1][0]
    valued = {"grep": GUARD.GREP_VALUED, **GUARD.SHORT_VALUED}
    theirs = {**{name: getattr(GUARD, name) for name in ("PLAIN_READERS", "READERS", "PATTERN_FIRST", "GREPS", "JQ_NAMED", "JQ_FILES", "LONG_VALUED", "AG_LONG_VALUED", "DECLARE", "OUTPUT_OPTIONS")},
              **{f"NO_CONTENT {prog}": GUARD.NO_CONTENT[prog] for prog in ("rg", "ag", "grep")}, **{f"SHORT_VALUED {prog}": valued[prog] for prog in ("grep", "rg", "ag")}}
    check("the tables are the same", {name: sorted(words) for name, words in ours.items()} == {name: sorted(words) for name, words in theirs.items()}, ours)


def cpu_seconds() -> float:
    """Of this test and the programs it started."""
    return sum(part.ru_utime + part.ru_stime for part in map(resource.getrusage, (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)))


def check_cpu() -> None:
    """That cpu_seconds() stays within MAX_CPU."""
    used = cpu_seconds()
    check(f"at most {MAX_CPU} s of CPU time", used <= MAX_CPU, f"{used:.0f} s")
    print(f"{used:.0f} s of CPU time")


def build(work: Path) -> Path:
    binary = work / "secretdump"
    go = shutil.which("go") or "/usr/local/go/bin/go"
    subprocess.run([go, "build", "-buildvcs=false", "-o", str(binary), "./cmd/secretdump"], cwd=ROOT, check=True, timeout=300)
    return binary


def body(work: Path) -> None:
    binary, tree = build(work), work / "tree"
    test_tables(binary)
    grow(tree, FILES, LINKS)
    texts, planted = commands(), trees(work / "tree" / "e")
    print(f"{len(texts)} commands: {dict(Counter(texts.values()))}, and {len(planted)} trees")
    check("the corpus is large enough", len(texts) + len(planted) >= MIN_COMMANDS, len(texts))
    # The same last part comes in many commands, and the walk is slow in Python. It also builds each way to read a command
    # before it takes the first MAX_BRACES: 300 MB for 20 substitutions.
    first = SimpleNamespace(**vars(itertools) | {"product": lambda *parts: itertools.islice(itertools.product(*parts), GUARD.MAX_BRACES)})
    with (mock.patch.dict(os.environ, HOME=str(tree / "home")), mock.patch.object(GUARD, "itertools", first),
          mock.patch.object(GUARD, "glob_secret", functools.cache(GUARD.glob_secret))):
        below = (["secrets_below", "", str(top), public] for top in (*planted, tree / "missing", tree / ".env") for public in (True, False))
        compare(binary, itertools.chain((example for _, example, _ in KNOWN), translations(), below, *(cases(text, tree) for text in texts)))
    used = cpu_seconds()
    check(f"at most {MAX_CPU} s of CPU time", used <= MAX_CPU, f"{used:.0f} s")
    print(f"{used:.0f} s of CPU time")


if __name__ == "__main__":
    sys.exit(run("go-reader-", body, lambda: (frame.passed, frame.failed)))
