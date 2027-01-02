"""The Go names of secret files (internal/secret, internal/pypath) against the Python ones (plugin/scripts/guard.py): each
function must give the same result for every name, path and glob of a corpus that is the same on every run, and both
guards the same answer to a Read or Grep. The only differences that are accepted are an exempt name with a newline at
its end, as `.env.example\\n`, `.ssh/config\\n` and `.ssh/authorized_keys\\n` are (STRICTER), and, at the end of
test_calls, a switch that is no boolean: Go refuses there and Python does not. The files are made up.
Builds the Go side, and fails without a Go toolchain. Run: python3 tests/test_go_secret_parity.py"""
import ast
import functools
import importlib
import itertools
import json
import multiprocessing
import os
import random
import re
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

import guard_diff
import test_go_guard_frame as frame
from harness import PLUGIN, ROOT, run

sys.path.insert(0, str(PLUGIN / "scripts"))
GUARD = importlib.import_module("guard")
check, call = frame.check, frame.call

MIN_NAMES = 20_000
MUTATIONS = 4_500
Case = tuple[str, str, str, bool]  # function, name, base, whether a public file passes


def pem(label: str, end: str = "\n") -> str:
    return f"-----BEGIN {label}-----{end}"


PUBLIC, PRIVATE = pem("CERTIFICATE"), pem("PRIVATE KEY")
LABELS = [f"{left}{kind}" for left in ("", "X509 ", "TRUSTED ", "NEW ", "RSA ", "PGP ", "EC ", "ENCRYPTED ")
          for kind in ("CERTIFICATE", "CERTIFICATE REQUEST", "PUBLIC KEY", "PUBLIC KEY BLOCK", "PRIVATE KEY", "PRIVATE KEY BLOCK")]
FILES = {"public.pem": PUBLIC, "PUBLIC.KEY": PUBLIC, "public.crt.key": PUBLIC, "private.pem": PRIVATE, "both.pem": PUBLIC + PRIVATE,
         "both2.pem": PRIVATE + PUBLIC, "empty.pem": "", "text.pem": "no label", "unreadable.pem": PUBLIC,
         "big.pem": PUBLIC + "x" * GUARD.PEM_MAX, "limit.pem": PUBLIC.ljust(GUARD.PEM_MAX), "below.pem": PUBLIC.ljust(GUARD.PEM_MAX - 1),
         "crlf.pem": pem("CERTIFICATE", "\r\n"), "blank.pem": pem("CERTIFICATE", " \t\n"), "late.pem": "x" + pem("CERTIFICATE", "x\n"),
         "late2.pem": "x" + PUBLIC, "one-line.pem": pem("CERTIFICATE", "") + PUBLIC, "cr.pem": pem("CERTIFICATE", "\r") + PRIVATE,
         "no-dashes.pem": "-----BEGIN CERTIFICATE\n", "no-space.pem": "-----BEGINCERTIFICATE-----\n", "public.tfvars": PUBLIC,
         ".env": "A=made-up", "notes.txt": "x", "sub/.env": "A=made-up", "sub/public.pem": PRIVATE, "folder.pem/x": "x", ".env.d/x": "x",
         "home/.ssh/id": "x", "home/.ssh/config": "x", "home/.ssh/keys/id": "x", "home/.aws/credentials": "x", "home/public.pem": PUBLIC,
         **{f"labels/{i}.pem": pem(label) for i, label in enumerate(LABELS)}}
LINKS = {"link": ".env", "chain": "sub/../link", "absolute": "{tree}/.env", "loop": "loop2", "loop2": "loop", "own.env": "notes.txt",
         ".envrc": "notes.txt", "gone": "nowhere/.netrc", "up": "sub", "key": "private.pem", "cert": "public.pem", "sshdir": "home/.ssh/keys",
         "sshfile": "home/.ssh/id", "x[1]": ".env", "x*": ".env", "x?": ".env", "x{": ".env", "inloop": "loop/.env"}
PATHS = ["", "/", ".", "..", "/..", "//", "~", "~/", "~/.ssh", "~/.ssh/", "~/.ssh/id", "~/.ssh/id/", "~/.ssh/keys", "~/.ssh/known_hosts",
         "~/.ssh/known_hosts.old", "~/.ssh/known_hosts*", "~/.ssh/config", "~/.ssh/configs", "~/.ssh/authorized_keys", "~/.ssh/authorized_keys2",
         "~/.ssh/a*", "~/.ssh/a?", "~/.ssh/a[", "~/.ssh/a{", "~/.ssh/$a", "~/.ssh/a.pub", ".ssh/id", "x.ssh/id", ".SSH/id", ".aws/credentials",
         "x.aws/credentials", "~/.aws/credentials", "~/.aws/credentials/", "~/.aws/credentials.bak", "~/.AWS/credentials", "~/.aws/config",
         "$HOME/.aws/credentials", "${HOME}/.aws/credentials", "$HOME/public.pem", "${HOME}/public.pem", "$HOMEX/public.pem",
         "$HOME\u00e9/public.pem", "$HOME\u00b2/public.pem", "$HOME_/public.pem", "$HOME-/public.pem", "$HOME", "$", "$$HOME", "${HOME", "$HOME$HOME",
         "~/public.pem", "~root/public.pem", "~root", "~root/", "~no-such-user/public.pem", "a~/public.pem", "sub/../public.pem", "sub/public.pem",
         "./public.pem", "sub/.env/", "up/../public.pem", "up/../up/.env", "up/.env", "up/../.env", "notes.txt/../.env", "no/such/../../.env", "loop/../.env",
         "sub//.env", "sub/./.env", ".env\0", "a\0.pem", ".env\n", "\n.env", ".e\nnv", "a\nb.pem", ".aws/credentials\n", ".ssh/id\n", ".ssh/\n",
         ".env.example", ".env.example/", ".env.example\n", ".ssh/config\n", ".ssh/authorized_keys\n", ".ssh/known_hosts\n", ".ENV", ".Env.Example", "\u017fecrets.yml",
         "\u0131d_rsa", "\u0130d_rsa", ".Kube", "a.Key", "a.\u212aey", ".env.\u00e9", "\u00e9.pem", ".npmrc.", "secrets.yaml.pub"]
MANY = ["{" + ",".join(map(str, range(count))) + "}" for count in (255, 256, 300)]
GLOBS = ["*", "?", "**", "*?", "*.*", "*.pe?", "*.pem", "*.p*", "*.?em", ".e*", ".*", ".?nv", "[.]env", "[.-.]env", "[.-a]env", "[+-.]env", "[..]env", "[!a]env", "[^a]env",
         "[a.]env", "[!a-z]env", ".[a-z]nv", ".[z-a]nv", ".[e-e]nv", ".[]e]nv", ".[!]]nv", ".[e-]nv", ".[-e]nv", ".[a-]nv", ".[", ".env[", "[]", "[!]", "[!",
         "[", ".[!e]nv", ".[^a]nv", ".[xea]nv", ".[abf]nv", "[!\0-\u00e9].pem", ".env.exampl[!\0-dF-\uffff]", ".env.exampl[D-f]", ".env.exampl[E-e]", ".env.sam[p-q]le", ".env.s[`-a]mple", ".env.p[!\0-tv-\uffff]b", ".[\u00e9-\u00fc]nv", ".[a-\u00e9]nv", ".[\0-\x7f]nv", "[\u0130]d_rsa", "[\u017f]ecrets.yml", ".EN?", ".E[N]V", "\u00e9*",
         "\u00e9*.pem", "\u00e9*.key[", "{a,.env}", "{a,b}.env", ".{env,x}",
         ".en{v,w", ".e{n{v,x},y}", "{.env}", "{,.env}", "{a}{b,.env}", "{a..z}.env", "{.env,a", "{{a,b},.env}", "{a,b}}", "}{,}", "{a,{b}", "{{,}", "a{,}", "{a,b}/.env",
         "{a,b}/*.key", "sub/{.env,x}", "{public,private}.pem", "{public}.pem", ".env/{a,b}", "credentials*", "credentials.*", "cred*.json", "credential[s]*.json",
         "credentials*.jso?", "client_secret*", "client_*.json", "client_secre?*.json", "secrets*", "secrets.*", "secrets.y*", "secret*.yml", "secrets.y?ml", "s*.yaml", "*.yml",
         "*.json", "*.tf*", "*.tfvars", "*.tfvar?", "a*.tfvars", "?.pem", ".pem", "*pem", "*.pem.example", "*.env", "*.env.*", ".env.*", ".env.*.example", ".env.ex*", ".env.?",
         ".env*.sample", ".env.*.pu?", ".env.*.pub*", ".env?*.example", "*.key*", "id_*", "id_[rd]sa", "id_*.pub", "id_rsa.pu[b]", "\\.env", ".e\\nv", "\\*.pem", "a/*", "**/.en?", "*/", ".e*/",
         ".env.d\u0130st", ".env.*.d\u0130st", "\u0130d_rs?", ".env{}", ".\nen?", "?\n.pem", "*.\0em", "?" * 20 + "x", "?" * 64 + "x", "*.txt" + "x" * 59, "*.txt" + "x" * 60, "\u00e9" * 59 + "*.txt", "\u00e9" * 60 + "*.txt",
         "{a,b}" * 7 + ".env", "{a,b}" * 8 + "x", "{a,b}" * 9 + ".en?", *(many + "x" for many in MANY), *(many + "{.env,b}" for many in MANY),
         *("{.env,b}" + many + "{c,d}" for many in MANY)]
# Only Go takes these for secrets: Python's `$` matches before a newline at the end, so it takes such a name for an exempt one.
STRICTER = (".env.example\n", ".ssh/config\n", ".ssh/authorized_keys\n")
# an exempt ending, or one of the two exempt files below .ssh, and the newline; `,}` end a brace alternative
NEWLINE = re.compile(rf"(?i:{'|'.join(map(re.escape, GUARD.SECRET_EXEMPT_ENDS))})\n(?=[,}}/]|\Z)"
                     r"|(?:^|[/{,])\.ssh/(?:config|authorized_keys)\n(?=[,}]|\Z)")


def is_glob(name: str) -> bool:
    return any(mark in name for mark in "*?[{")


def literals() -> list[str]:
    """Every string literal of the guard's tests, and every word of one."""
    found = {}
    for file in ("test_hooks_guard.py", "test_guard_false_refusals.py"):
        for node in ast.walk(ast.parse((ROOT / "tests" / file).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                found |= dict.fromkeys([node.value, *node.value.split()])
    return list(found)


def every_table_entry() -> Iterator[str]:
    """Each form and each exempt ending in several spellings, and with each letter another character that reads as it."""
    ends = ["", *GUARD.SECRET_EXEMPT_ENDS, ".examples", "x"]
    for form in GUARD.SECRET_GLOBS:
        fills = [form.replace("?", mark).replace("*", rest) for mark in ("", "a") for rest in ("", "b", ".c")]
        for name in dict.fromkeys([*fills, form, form.replace("?", "\u00e9"), form[:-1], form[1:], form[:-1] + "?", form[:-2] + "*", "x" + form, "*" + form[3:]]):
            if is_glob(name):  # slow in Python, and the walk takes all endings alike
                yield from (name, name + ".example", name + ".pub")
                continue
            for end in ends:
                yield from (name + end, (name + end).upper(), name.title() + end.title(), f"sub/{name}{end}", f"{name}{end}/", f"./{name}{end}//",
                            f"~/.ssh/{name}{end}", f"$HOME/{name}{end}", f"{name}{end}/x", f"x {name}{end}",
                            f"../{name}{end}", f"/no/{name}{end}")
        for at, letter in enumerate(form):
            yield from (form[:at] + "*" + form[at + 1:], form[:at] + "*", form[:at] + f"[{letter}]" + form[at + 1:])
    odd = [c for c in map(chr, [*range(0x80, 0xD800), *range(0xE000, sys.maxunicode + 1)])
           if any(part.isascii() for cased in (c.lower(), c.upper(), c.casefold()) for part in cased)]
    for c, form in itertools.product(odd, GUARD.SECRET_GLOBS + GUARD.SECRET_EXEMPT_ENDS):
        for at, letter in enumerate(form):
            if letter in (c.lower() + c.upper() + c.casefold()).lower():
                yield (".env" if form in GUARD.SECRET_EXEMPT_ENDS else "") + (form[:at] + c + form[at + 1:]).replace("?*", "a").replace("*", "")


def short_globs() -> Iterator[str]:
    """Every glob of up to three pieces, and every one of up to two before the rest of a secret name."""
    pieces = ["*", "?", ".", "e", "[", "]", "!", "-", "{", ",", "}", "[!.]", "[.]"]
    for size in range(4):
        for glob in map("".join, itertools.product(pieces, repeat=size)):
            yield from (glob, glob + "nv") if size < 3 else (glob,)


def mutated(name: str, other: str, rng: random.Random) -> str:
    at, mark = rng.randrange(len(name) + 1), rng.choice("*?[]{},.!-/~$\\\n\0aeE")
    return rng.choice([name[:at] + mark + name[at:], name[:at] + mark + name[at + 1:], name[:at] + "{" + name[at:] + "," + other + "}",
                       name[:at] + "[" + name[at:at + 1] + "]" + name[at + 1:], other + "/" + name,
                       name + rng.choice(GUARD.SECRET_EXEMPT_ENDS), name.swapcase(), name[:at] + other, name[:at], name[at:]])


def corpus(tree: Path) -> dict[str, str]:
    """The distinct names, each with where it came from."""
    rng = random.Random(20270101)
    named = [*PATHS, *FILES, *LINKS, *(f"{link}/.." for link in LINKS), *(f"sub/../{name}" for name in (*FILES, *LINKS))]
    found = dict.fromkeys([*named, *(f"{tree}/{name}" for name in named), *GLOBS], "edge")
    seeds = [name for name in (*named, *GLOBS, *literals()) if len(name) < 80]
    for origin, names in (("table entry", every_table_entry()), ("literal", literals()), ("short glob", short_globs())):
        for name in names:
            found.setdefault(name, origin)
    wanted = len(found) + MUTATIONS
    while len(found) < wanted:
        name = rng.choice(seeds)
        for _ in range(rng.randint(1, 3)):
            name = mutated(name, rng.choice(seeds), rng)
        found.setdefault(name, "mutation")
    # the Go guard refuses a call with half a surrogate pair
    return {name: origin for name, origin in found.items() if not any("\ud800" <= c <= "\udfff" for c in name)}


def cases(names: dict[str, str], tree: Path) -> list[Case]:
    found = []
    for name, origin in names.items():
        # names_secret asks glob_secret about each glob, and the walk is slow in Python: once is enough
        found += [("is_secret", name, str(tree), True), ("names_secret", name, str(tree), True), ("expand_home", name, "", True),
                  ("braces", name, "", True)]
        if origin in ("edge", "mutation"):
            found += [("is_secret", name, "", True), ("is_secret", name, str(tree), False), ("is_secret", name, "sub", True)]
            # both guards deny a NUL by a crash (see test_calls), and /proc/self and /dev/stdin differ between processes
            if not any(part in name for part in ("\0", "/proc", "/dev")):
                found.append(("realpath", name, str(tree), True))
        if origin == "edge":
            found.append(("glob_secret", name, "", True) if is_glob(name) else ("names_secret", name, "", False))
    return list(dict.fromkeys(found))


def python_says(case: Case) -> object:
    function, name, base, public = case
    if function == "realpath":
        return os.path.realpath(Path(base) / os.path.expanduser(name))
    based = [Path(base) if base else None] if function in ("is_secret", "names_secret") else []
    with mock.patch.object(GUARD, "PUBLIC_OK", public):
        return getattr(GUARD, function)(name, *based)


def ask_go(binary: Path, asked: Sequence[Sequence[Any]]) -> tuple[list, list]:
    """The tables of the Go side, and its results."""
    lines = "".join(json.dumps(case) + "\n" for case in asked)
    done = subprocess.run([str(binary)], input=lines.encode(), capture_output=True, timeout=120, check=True)
    tables, *results = map(json.loads, done.stdout.splitlines())
    return tables, results


def stricter(case: Case, ours: object) -> bool:
    """A case where Go's result differs from Python's is the accepted difference."""
    return case[0] in ("is_secret", "names_secret") and ours is True and bool(NEWLINE.search(case[1]))


def compare(name: str, binary: Path, asked: list[Case]) -> list[Case]:
    """Checks that both sides give the same results, and returns the cases of the accepted difference."""
    once = functools.cache(GUARD.glob_secret)  # the same last part comes below many folders
    with mock.patch.object(GUARD, "glob_secret", once), multiprocessing.get_context("fork").Pool() as pool:
        waiting = pool.map_async(python_says, asked, chunksize=200)
        go, python = ask_go(binary, asked)[1], waiting.get()
    accepted, different = [], []
    for case, ours, theirs in zip(asked, go, python, strict=True):
        if ours == theirs:
            continue
        if stricter(case, ours):
            accepted.append(case)
        else:
            different.append(f"{case!a}\n  python: {str(theirs)[:500]!a}\n  go:     {str(ours)[:500]!a}")
    check(f"{name}: {len(asked)} results are the same", not different, f"{len(different)} differ, first:\n" + "\n".join(different[:5]))
    return accepted


def grow(tree: Path) -> None:
    for name, text in FILES.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(text, encoding="utf-8", newline="")
    (tree / "unreadable.pem").chmod(0)
    for name, target in LINKS.items():
        (tree / name).symlink_to(target.replace("{tree}", str(tree)))


def test_functions(work: Path, tree: Path) -> None:
    binary = work / "secretdump"
    go = shutil.which("go") or "/usr/local/go/bin/go"
    subprocess.run([go, "build", "-buildvcs=false", "-o", str(binary), "./cmd/secretdump"], cwd=ROOT, check=True, timeout=300)
    tables = ask_go(binary, [])[0]
    check("the tables are the same", tables == [[*GUARD.SECRET_GLOBS], [*GUARD.SECRET_EXEMPT_ENDS], GUARD.SECRET_STEMS], tables)
    os.environ["HOME"] = str(tree / "home")
    names = corpus(tree)
    print(f"{len(names)} names: {dict(Counter(names.values()))}")
    check("the corpus is large enough", len(names) >= MIN_NAMES, len(names))
    accepted = compare("every function", binary, cases(names, tree))
    for name in STRICTER:
        check(f"only Go takes {name!a} for a secret, one of {len(accepted)} accepted cases", ("is_secret", name, "", True) in accepted, accepted)
    for home in (None, "", "/", "//", "/h/", "/$HOME/~"):
        os.environ.pop("HOME", None)
        if home is not None:
            os.environ["HOME"] = home
        compare(f"HOME={home}", binary, [(function, name, "", True) for name in PATHS for function in ("expand_home", "realpath")
                                         if "\0" not in name and (function != "realpath" or name.startswith("~"))])
    os.environ["HOME"] = str(tree / "home")


def test_calls(go: Path, tree: Path) -> None:
    """Read and Grep, asked of both guards. The project is <tree>."""
    config = tree / ".nonslop.toml"
    config.write_text("", encoding="utf-8")
    guards, home = frame.Guards(go), {"HOME": str(tree / "home")}

    def both(decision: str, tool: str, cwd: Path = tree, words: str = "", **fields: object) -> None:
        refused = decision == "deny"
        guards.same(f"{tool} {fields!a} in {cwd.name}", tree, call(cwd, "", tool, **fields), decision,
                    words or ("holds secrets" if refused else ""), int(refused), home)

    for name in (".env", str(tree / ".env"), "link", "chain", "absolute", "sub/../.env", "sub/.env", "key", "private.pem", "gone", "own.env/../.env",
                 "~/.ssh/id", "~/.aws/credentials", "sshfile", "up/.env", "missing.pem", ".env/", ".envrc"):
        both("deny", "Read", file_path=name)
    for name in (".env", "link", "sshfile", "key"):
        both("deny", "Grep", pattern="A", path=name)
    # each x is a link to a secret: a name with a glob character is not looked up by either guard
    for name in (".env.example", "notes.txt", "public.pem", "cert", "own.env", "sshdir", "~/.ssh/config", "~/.ssh/keys", "loop", "", "up", "~",
                 "x[1]", "x*", "x?", "x{"):
        both("allow", "Read", file_path=name)
    for name in ("notes.txt", "public.pem", "cert", "sshdir", "", "x[1]"):
        both("allow", "Grep", pattern="A", path=name)
    both("allow", "Read", tree / "sub", file_path="notes.txt")
    both("allow", "Grep", tree / ".env.d", pattern="A", path="")
    both("deny", "Read", tree / "sub", file_path="../link")
    both("deny", "Read", tree / "sub", file_path="public.pem")  # private there
    for glob in (".e*", "*.pem", "{a,.env}", "public.pem", "**/.en?"):
        both("deny", "Grep", pattern="A", glob=glob)
    for glob in ("*", "*.py", ".env.example", "link", ""):
        both("allow", "Grep", pattern="A", glob=glob)
    both("allow", "Read", file_path=".e*")
    both("deny", "Grep", pattern="A", path=".e*")
    both("deny", "Read", file_path="notes.txt", glob=".env")
    both("deny", "Read", file_path="x", path="sub/.env", glob="id_rsa", words="`sub/.env` holds")
    both("deny", "Grep", file_path=".envrc", path=".env", glob="id_rsa", words="`.envrc` holds")
    both("deny", "Grep", file_path="link", path="sub", glob="id_rsa", words="`id_rsa` holds")
    both("deny", "Grep", file_path="sub", path="link", words=f"`{tree}/.env` holds")
    both("deny", "Read", file_path="link", path="sshfile", words=f"`{tree}/.env` holds")
    for value in (None, 7, [".env"], {".env": ".env"}, False):
        both("allow", "Read", file_path=value, path=value, glob=value)
        both("deny", "Grep", file_path=value, path=value, glob=".env")
    both("allow", "Read")
    both("allow", "Glob", pattern=".env", path=".env")
    both("deny", "Read", file_path="a\0b", words="embedded null")
    both("deny", "Grep", file_path="a", path="a\0b", words="embedded null")
    both("deny", "Read", file_path=".env\0", path="a", words="embedded null")
    config.write_text("[guard]\nsecret_read = false\n", encoding="utf-8")
    both("allow", "Read", file_path=".env")
    both("allow", "Grep", glob=".e*")
    both("deny", "Read", file_path="a\0b", words="embedded null")
    config.write_text("[guard]\nsecret_read = true\n", encoding="utf-8")
    both("deny", "Read", file_path=".env")
    for value in ("0", '""'):
        config.write_text(f"[guard]\nsecret_read = {value}\n", encoding="utf-8")
        guards.stricter(f"a Read of a secret with secret_read = {value}", tree, call(tree, tool="Read", file_path=".env"), "holds secrets")


def test_judge() -> None:
    """Which differences of a name are accepted, and what the comparison mode says of a secret that only Python refuses
    and of an error with another answer around it."""
    for name, accepted in (("mypub\n", False), (".pub\n", True), ("id_rsa.pub\n", True)):
        check(f"Go refusing {name!a} alone is {'accepted' if accepted else 'a difference'}", stricter(("is_secret", name, "", True), True) is accepted)
    allow, deny = ("allow", "", ""), ("deny", "nonslop: `.env` holds secrets", "")
    for tool, kind in {"Bash": "pending", "Read": "different", "Grep": "different"}.items():
        got = guard_diff.judge(allow, [], deny, [{"rule": "secret-read", "tool": tool}])
        check(f"a Go guard that allows a {tool} of a secret is {kind}", got[0] == kind, got)
    words = "nonslop: internal error, so this call was not checked ({}). Do not retry it"
    for rest, kind in {"{}": "accepted", '{"more": 1}': "different"}.items():
        got = guard_diff.judge(("deny", words.format("a"), "{}"), [], ("deny", words.format("b"), rest), [])
        check(f"other words of an error are {kind} when the rest is {rest}", got[0] == kind, got)


def body(work: Path) -> None:
    tree = work / "tree"
    grow(tree)
    frame.git(tree, "init", "-q")
    test_judge()
    go = frame.build(work)  # before HOME changes, which is where the build cache is
    test_functions(work, tree)
    test_calls(go, tree)


if __name__ == "__main__":
    sys.exit(run("go-secret-", body, lambda: (frame.passed, frame.failed)))
