"""The Go judges of variables, interpreter arguments, inline code and heredoc bodies (internal/secret) against the Python
ones (plugin/scripts/guard.py): the same result of each function for every text of a corpus that is the same on every run,
read as a command, as code and as a heredoc body. The corpus is named edge cases, every entry of the Python tables and words
beside it, the string literals of the guard's tests, and mutations of all those. KNOWN lists the accepted differences.
No command of the corpus is run: both sides only read it, and look at made-up files in the test's own folder.
Builds the Go side, and fails without a Go toolchain. Run: python3 tests/test_go_code_parity.py"""
import functools
import itertools
import os
import resource
import string
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import test_go_guard_frame as frame
from harness import run
from test_go_reader_parity import (
    FILES,
    LINKS,
    MAX_CPU,
    Case,
    build,
    compare,
    corpus,
    cpu_seconds,
    grow,
    only_newlines,
)
from test_go_secret_parity import GUARD, PRIVATE

check, SH = frame.check, GUARD.SH

MUTATIONS = 9_000
MIN_CASES = 10_000
MAX_MEMORY = 100  # MB
MANY = " ".join(f"w{i}" for i in range(GUARD.MAX_BRACES - 1))

VARIABLES = [
    "f=.env; cat $f", "f=.env; cat \"$f\"", "f=.env; cat '$f'", "f=.env; cat ${f}", "f=.env; cat ${f:-x}", "f=x; cat ${f:-.env}", "export f=.env; cat $f", "export f=.env g; cat $f", "export 1f=.env; cat $1f", "export f+=.env; cat $f", "export -x f=.env; cat $f",
    "f=.env; g=$f; cat $g", "f=.env; export g=$f; cat $g", "f=.e; cat ${f}nv", "f=.e; cat $fnv", "f=.e; cat $f'nv'", "f=.e; cat $f.nv", "f=.env;cat $f.example", "cat $f; f=.env", "f=.env; f=a; cat $f", "f=a; f=.env; cat $f", "f=.env cat $f", "f=.env cat a; cat $f",
    "f=a g=.env; cat $f $g", "f=.e g=nv; cat $f$g", "f=.env g=$f; cat $g", "g=$f f=.env; cat $g", "read f; cat $f", "f=.env; read f; cat $f", "IFS=; cat $IFS", "f=; cat $f.env", "f=; cat .env$f", "f==.env; cat $f", "f=a=.env; cat $f", "f='a .env'; cat $f", "F_1=.env; cat $F_1",
    "f=.env; cat < $f", "f=.env; < $f", "f=.env; < $f cat", "f=.env; cat > $f", "f=.env; echo $f", "f=.env; grep $f x", "f=.env; grep x $f", "p=cat; $p .env", "p=cat; $p x", "p=python3; $p x.py .env", "f=.env; cat $$f", "f=.env; cat $ f", "f=.env; cat ${ f}", "f=.env; cat ${f", "f=.env; cat ${f$f",
    "f=.env; cat ${}$f", "f=.env; cat ${${f}", "f=.env; cat $-f", "f='$g'; g=.env; cat $f", "f='.e*'; cat $f", "f='.e*'; cat \"$f\"", "f='{.env,a}'; cat $f", "f=.env; python3 x.py $f", "f=.env; python3 -c \"open('$f')\"", "f=d.key; python3 -c $f", "f=d.key; python3 -c 'x $f'", "f=.env; ksh x $f", "f=.env; busybox sh x $f",
    "f=HEAD; git show $f:.env", "f=.env; git show HEAD:$f", "f=.env; git log $f", "f=.env; node x.js $f", "f=.env; (cat $f)", "(f=.env); cat $f", "if f=.env; then cat $f; fi", "f=.env && cat $f", "f=.env\ncat $f", "f=.env; cat $(cat $f)", "f=$(cat x).env; cat $f", "f=private.pem; cat $f", "f=public.pem; cat $f", "f=x.pem; cat $f",
    "f=~/.ssh/id; cat $f", "f=.env; cat $f.pem", "f=.env; cat x/$f y", "f=.env; cat $missing $f", "f=.env; cat $missing.env", "f=.env; unset f; cat $f", "f=.env; cat $\u00e9$f", "export f=.env\0; cat $f", "\u00e9=.env; cat $\u00e9", "export \u00e9=.env; cat $\u00e9", "f=.env; cat $f\u00e9", "f=.env; cat $f\u00b2", "a=x; f=.env; cat $a $f $a",
    "f=.env; cat $f\0", "f=.env\r\ncat $f\r\n", "f=\u00e9; cat $f.pem", "declare f=.env; cat $f", "export=1; cat .env", "/bin/export f=.env; cat $f",
]
LOOPS = [
    "for f in .env a; do cat $f; done", "for f in a .env; do cat $f; done", "for f in a b; do cat $f; done", "for f in *; do cat $f; done", "for f in .e*; do cat $f; done", "for f in $(ls); do cat $f; done", "for f in $(ls) .env; do cat $f; done", "for f in $g .env; do cat $f; done", "for f in; do cat $f; done", "for f; do cat $f; done", "for f in",
    "for f in '' .env; do cat $f; done", "for f in {a,.env}; do cat $f; done", "for f in .{env,a}; do cat $f; done", "for f in {a,*}; do cat $f; done", "for f in .env; do echo $f; done", "for f in a; do echo $f; done; cat $f", "for f in a; do for g in .env; do cat $f $g; done; done", "for f in .e; do for g in nv; do cat $f$g; done; done",
    "for d in a b; do for f in .env; do cat $d/$f; done; done", "g=.env; for f in $g; do cat $f; done", "g=.env; for f in a$g $g; do cat $f; done", "f=.env; for f in a; do cat $f; done", "f=.env; for f in *; do cat $f; done", "for f in /etc/a.pem; do cat $f; done", "for f in ~/.ssh/id; do cat $f; done", "for f in private.pem; do cat $f; done",
    "for f in public.pem; do cat $f; done", "for f in \u00e9.pem; do cat $f; done", "for f in d.key; do python3 $f; done", "for f on .env; do cat $f; done", "x for f in .env; do cat $f; done", "/bin/for f in .env; do cat $f; done", "for $f in .env; do cat $f; done", "for f in a\\$b .env; do cat $f; done",
    f"for f in {MANY} .env; do cat $f; done", f"for f in {MANY} a .env; do cat $f; done", f"for f in * {MANY} .env; do cat $f; done", f"for f in {MANY}; do for g in a .env; do cat $g $f; done; done", f"for f in {MANY}; do for g in a .env; do cat $f $g; done; done", f"for f in {MANY}; do for g in a .env; do cat x$f$g; done; done", "for f in a b; do for g in c .env; do cat $f $g; done; done",
    "for f in a b c; do for g in d e f; do for h in g h .env; do cat $f $g $h; done; done; done", "for f in " + "{a,b}" * 8 + " .env; do cat $f; done", "for f in " + "{a,b}" * 9 + "; do cat $f; done", "a=x; " + "a=$a$a; " * 12 + "cat $a.pem",
]
INTERPRETERS = [
    "python3 x.py .env", "python3 .env", "python3 x.py a", "python3 -c \"open('.env')\"", "python3 -c 'open(\".env\")'", "python3 -c \"open('x/.env')\"", "python3 -c 'open(.env)'", "python3 -c 'print(a); .env'", "python3 -c 'd.key'", "python3 -c \"'d.key'\"", "python3 -c 'd.key' d.key", "python3 x d.key", "python3 -c 'q.key'", "python3 -c 'foo.key'", "python3 -c 'foo.key' -c",
    "python3 -d -c 'd.key'", "python3 -c x 'd.key'", "python3 -cd.key", "python3 -C 'd.key'", "python3 -e 'd.key'", "python3.9 -c 'd.key'", "python3.9x -c 'd.key'", "python -c 'd.key'", "python2 -c 'd.key'", "python33 -c 'd.key'", "node -e 'e.key'", "node -c 'e.key'", "node -p 'e.key'", "deno -e 'e.key'", "bun -e 'e.key'", "ruby -e 'e.key'", "perl -e 'e.key'", "php -e 'e.key'", "php -r 'e.key'",
    "node -e 'require(\"fs\").readFileSync(\".env\")'", "node -e \"fs.readFileSync(`.env`)\"", "openssl x509 -out a.pem", "python3 x.py -out a.pem", "python3 x.py -o a.pem", "python3 x.py -o private.pem", "python3 x.py --out a.pem", "python3 x.py --output a.pem", "python3 x.py --output=a.pem", "python3 x.py -o .env", "python3 x.py -o d/.env", "python3 x.py -o d/x.pem", "python3 x.py -o 'x a.pem'", "python3 x.py -o -o .env", "python3 -o x .env",
    "python3 x.py a.pem", "python3 x.py private.pem", "python3 x.py public.pem", "python3 x.py d/x.pem", "python3 x.py \"'a.pem'\"", "python3 x.py '\"a.pem\"'", "python3 x.py 'a \"b a.pem'", "python3 x.py \"'x' a.pem\"", "python3 x.py A.PEM", "python3 x.py ~/.ssh/id", "python3 x.py '~/.ssh/id'", "python3 x.py link", "python3 x.py .envrc", "bash x.sh .env", "sh -c 'cat .env'", "zsh .env", "dash .env", "fish .env", "ksh .env", "ksh -c 'd.key'",
    "busybox sh .env", "busybox ash .env", "busybox cat .env", "busybox", "python3", "bash", "cat .env", "vim .env", "/usr/bin/python3 x .env", "python3 \"a=''.env''\"", "python3 \"'.env\"", "python3 \"a''.env\"", "python3 'a|.env'", "python3 'a&.env'", "python3 'a<.env>b'", "python3 'a`.env`'", "python3 'a(.env)'", "python3 'a,.env'", "python3 'a=.env'", "python3 'a:.env'",
    "python3 'a\u00a0.env'", "python3 'a\x1c.env\x1fb'", "python3 'a\x1b.env'", "python3 'a\x0b.env'", "python3 'a\u2028.env'", "python3 'a\u0085.env'", "python3 '\u00e9.pem'", "python3 '\u00b2.pem'", "python3 '.env\0'", "python3 '.env\n'", "python3 'a\r\n.env\r\n'",
]
BODIES = [
    "open('.env')", "open(\".env\")", "open(`.env`)", "x = '.env'  # it's", "# it's\nopen('.env')", "# it's\nopen('private.pem')", "# it's\nopen('a.pem')", "# don't\nx = 'a.pem'\n# can't", "x = 'abc\ny = '.env'", "x = 'abc\ny = 'a.pem'", "x = \"abc\ny = 'a.pem'", "'''.env'''", "'''a.pem'''", "\"\"\"a.pem\"\"\"", "'''a\na.pem'''", "'''a\n'a.pem' '''", "'''a.pem", "'''a.pem\n'b'", "''''a.pem'''",
    "`a.pem`", "`a\na.pem`", "`${x}/.env`", "`a.pem", "``a.pem`", "''a.pem''", "\"\"a.pem\"\"", "'a\\'a.pem'", "'a.pem\\'", "'a.pem\\", "'\\\\'a.pem'", "'a\\\na.pem'", "\"'a.pem'\"", "'\"a.pem\"'", "'a.pem'", "a.pem", "a.pem\nb", "x a.pem y", "private.pem", "x private.pem", "public.pem", "'public.pem'", "d/x.pem", ".env", "a\n.env\nb", "a\r\n.env\r\nb", "cat .env",
    "a=$(cat .env)", "a=`cat .env`", "$(ls) .env", "$ (ls) .env", "$(ls)", "`ls`", "A=.env.example", "x = \u00e9.pem", "'\u00e9.pem'", "'\u00e9\\\u00e9.pem'", "\0.env", ".env\0", "", "\n", "'", "\"", "`", "''", "'''", "''''", "'''''", "''''''", "'\\", "d.key", "'d.key'", "x.d.key", "d.key()", "-o\na.pem", "-o\n.env", "--out\nprivate.pem", "'a' 'a.pem", "'a\\\\' a.pem'", "it's 'a.pem' isn't", "\"a\nb'a.pem'\"", "'a\nb\"a.pem\"",
]
KEYS = [
    "obj.key", "'obj.key'", "\"obj.key\"", "`obj.key`", "d.key", "q.key", "foo.key", "self.key", "xself.key", "self.keys", "self.key_", "self.key2", "self.key\u00e9", "self.key.x", "self.key/x", "self.key'x'", "self.key\"", "self.key`x`", "self.key-x", "self.key~", "self.key]", "self.key(", "self.key=1", "x.self.key", "/self.key", "~self.key", "'x'self.key", "\"x\"self.key", "`x`self.key", "-self.key",
    "(self.key", "$self.key", "@self.key", "+self.key", "\u00e9self.key", "\u00e9d.key", "D.key", "1.key", "_.key", "\u00e9.key", ".key", "a.key b.key", "a.key+b.key", "a.key b.key 'c.key' d.key", "a.key.key", "a.keya.key", "self.KEY", "Self.key", "a\n.key", "a.key\n", "a .key", "'a' b.key \"c\" e.key", "'''a''' b.key", "'a b.key", "z.key", "a.key\u00b2", "`a\nb.key` b.key",
]
KNOWN_FILES = {"d.key": PRIVATE, "q/x": "", "self.key/x": "", "zsh": ""}


def table_entries() -> Iterator[str]:
    """Texts with each entry of each table, and with words that only look like one."""
    def near(word: str) -> tuple[str, ...]:
        return word, word + "x", word[:-1], word.upper(), "x" + word

    for word in sorted(GUARD.DECLARE):
        yield from (f"{name} f=.env; cat $f" for name in near(word))
    for prog in ("python", "python2", "python3", "python3.", "python3.9", "python3.12", "python3.x", "python4", "node", "deno", "bun", "ruby", "perl", "php", *sorted(SH.SHELLS), "busybox"):
        for name in near(prog):
            yield from (f"{name} x .env", f"{name} -c d.key", f"{name} -c e.key", f"{name} -e e.key", f"p={name}; $p x .env")
    for option in sorted(GUARD.OUTPUT_OPTIONS):
        yield from (f"python3 {name} a.pem" for name in near(option))
    for name in (*string.ascii_letters, "self", "this", "item", "row", "obj", "event", "entry", "node", "props", "args"):
        yield from (f"{one}.key" for one in near(name))
    for char in map(chr, (*range(1, 256), 0x1680, 0x2003, 0x2028, 0x3000, 0xfeff)):
        yield from (f"f=.env; cat $f{char}", f"a{char}.env", f"{char}self.key{char}", f"{char}a.pem{char}", f"'{char}.env'")
    for end in GUARD.PEM_ENDS:
        yield from (f"python3 {one}" for name in near("a" + end) for one in (name, f"d/{name}", f"\"'{name}'\""))


def cases(text: str, origin: str, tree: Path) -> Iterator[Case]:
    """Each function on one text, with the arguments the Python guard gives it."""
    known, unknown = str(tree), ""
    places = [(known, True), (unknown, True), (known, False)]
    for base, public in places:
        yield ["assigned_secret", "", base, public, {"Texts": [text, "f=.env; cat $f"] if len(text) % 11 == 0 else [text]}]
    for simple in SH.parse(text, keywords=True):
        for base, public in places:
            yield ["interpreter_secret", known, base, public, {"Argv": simple.argv}]
    for option in ("-c", "-o", "x"):
        yield ["interpreter_secret", known, known, True, {"Argv": ["python3", option, text]}]
    for base in (known, str(tree / "d")):
        yield ["without_code_keys", text, base, True]
    docs, more = [{"Body": text, "Quoted": False}], [{"Body": "a", "Quoted": False}, {"Body": text, "Quoted": True}]
    for base, public in places:
        yield ["heredoc_secret", "", base, public, {"Docs": docs}]
    yield ["heredoc_secret", "", known, True, {"Docs": docs, "TextOnly": True}]
    if origin == "edge" or len(text) % 5 == 0:
        yield ["heredoc_secret", "", known, True, {"Docs": more}]
        yield ["heredoc_secret", "", known, True, {"Docs": more, "TextOnly": True}]


def python_says(case: Case) -> Any:
    function, name, folder, public = case[:4]
    words: dict[str, Any] = case[4] if len(case) > 4 else {}
    base = Path(folder) if folder else None
    with mock.patch.object(GUARD, "PUBLIC_OK", public):
        match function:
            case "assigned_secret":
                return GUARD.assigned_secret(words["Texts"], base) or ""
            case "interpreter_secret":  # as Guard.secret_reason has it
                simple = SH.Simple(list(words["Argv"]))
                args = [GUARD.without_code_keys(word, Path(name)) if GUARD.CODE_OPTION.fullmatch(f"{simple.prog} {before}") else word
                        for before, word in itertools.pairwise(simple.argv)]
                return (GUARD.INTERPRETER.fullmatch(simple.prog) or SH.shell_argv(simple)) and GUARD.interpreter_secret(args, base) or ""
            case "without_code_keys":
                return GUARD.without_code_keys(name, Path(folder))
            case "heredoc_secret":  # as Guard.heredoc_secret has it
                for doc in words["Docs"]:
                    body, quoted = doc["Body"], doc["Quoted"]
                    if (hit := GUARD.body_secret(body, base)) and (not words.get("TextOnly") or (not quoted and ("$(" in body or "`" in body))):
                        return hit
                return ""
    raise ValueError(function)


# The accepted differences: why, an example, and whether a case, Go's result and Python's are one.
KNOWN = [
    ("an exempt name with a newline at its end is a secret in Go, as test_go_secret_parity.py has it",
     ["assigned_secret", "", "", True, {"Texts": ["f='.env.example\n'; cat $f"]}],
     lambda case, ours, theirs: case[0] == "assigned_secret" and theirs == "" != ours and only_newlines(ours, theirs)),
]


def body(work: Path) -> None:
    binary, tree = build(work), work / "tree"
    grow(tree, FILES | KNOWN_FILES, LINKS)
    texts = corpus([*VARIABLES, *LOOPS, *INTERPRETERS, *BODIES, *KEYS], table_entries(), MUTATIONS)
    print(f"{len(texts)} texts: {dict(Counter(texts.values()))}")
    check("the corpus is large enough", len(texts) >= MIN_CASES, len(texts))
    with (mock.patch.dict(os.environ, HOME=str(tree / "home")), mock.patch.object(GUARD, "glob_secret", functools.cache(GUARD.glob_secret))):
        compare(binary, itertools.chain((example for _, example, _ in KNOWN), *(cases(text, origin, tree) for text, origin in texts.items())), python_says, KNOWN)
    used = cpu_seconds()
    check(f"the comparison takes at most {MAX_CPU} s of CPU time", used <= MAX_CPU, f"{used:.0f} s")
    print(f"{used:.0f} s of CPU time")
    used = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss >> 10
    check(f"at most {MAX_MEMORY} MB of memory", used <= MAX_MEMORY, f"{used} MB")


if __name__ == "__main__":
    sys.exit(run("go-code-", body, lambda: (frame.passed, frame.failed)))
