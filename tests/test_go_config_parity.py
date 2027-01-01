"""The Go config reader (internal/config) against the Python one (plugin/scripts/nonslop_config.py): `load_config`,
`load_checked_config`, `start_dir`, `wired_elsewhere` and `side` must give the same result, or raise the same error,
on cases that are the same on every run. Results are compared with keys sorted and dates as TOML writes them.

Each side reads TOML with its own library. A file that both accept must give equal values, and one that both refuse
the same class of error. Where only one refuses, ACCEPTED must name the difference; each example there is checked.

Not compared:
- The words of the TOML library, after the `.nonslop.toml: ` of a ConfigError, and of a RecursionError, a
  UnicodeDecodeError, and a TypeError or ValueError for a `cwd` that is no path. The class is.
- The repr of a character newer than the Unicode version of this Python, in an error text: Go's tables are newer.
- Input that Go's JSON decoder reads in another way: a lone surrogate in `cwd`, and NaN or Infinity in the plugin.json
  of a repository next to others.
"""
import ast
import collections
import datetime
import importlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unicodedata
from collections.abc import Iterable, Iterator
from pathlib import Path

from harness import PLUGIN, ROOT, run
from test_go_shell_parity import FAILED, PASSED, check

sys.path.insert(0, str(PLUGIN / "scripts"))
CONFIG = importlib.import_module("nonslop_config")

MUTATIONS, DOCUMENTS, MIN_CASES = 6000, 6000, 2000
SIDES = [{"NONSLOP_SIDE": None, "CLAUDE_CODE_REMOTE": None}, {"NONSLOP_SIDE": None, "CLAUDE_CODE_REMOTE": "true"},
         {"NONSLOP_SIDE": "laptop", "CLAUDE_CODE_REMOTE": "true"}, {"NONSLOP_SIDE": "cloud", "CLAUDE_CODE_REMOTE": None},
         {"NONSLOP_SIDE": "other", "CLAUDE_CODE_REMOTE": "true"}]
# What may differ: an example, and what Go makes of it; None where Go refuses a file that Python accepts.
# `difference` decides which one a file is.
ACCEPTED: dict[str, tuple[str, str | None]] = {
    "TOML 1.1 syntax": ("a = {b = 1,}", "{'a': {'b': 1}}"),
    "byte order mark": ("\ufeffa = 1", "{'a': 1}"),
    "lone carriage return at a line end": ("a = 1\r\r\n", "{'a': 1}"),
    "year 0": ("a = 0000-01-01", "{'a': 0000-01-01}"),
    "nesting and key length": ("a = " + "[" * 5000 + "]" * 5000, "{'a': " + "[" * 5000 + "]" * 5000 + "}"),
    # Go puts the parts together. It refuses the file where its library would drop one of them.
    "table declared twice": ("a.b = 1\n[a]\nc = 2", "{'a': {'b': 1, 'c': 2}}"),
    # There it does not see the drop if another element has that key as well. No setting is in such an array.
    "declared twice in an array of tables": ("[[t]]\na.b = 1\na = 2\n[[t]]\na = 3", "{'t': [{'a': {'b': 1}}, {'a': 3}]}"),
    "integer beyond 64 bits": ("a = 9223372036854775808", None),
    "float beyond 64 bits": ("a = 1e400", None),  # infinity in Python
    "empty key": ("'' = 1", None)}
# one value or more of every TOML type
VALUES = [
    "'text'", "''", '"it\'s\\t\\"q\\" \\\\ \\u00e9\\u0007"', "'''a\n'b'''", "3", "0", "-7", "+1_000", "0xff", "0o17", "0b101",
    "9223372036854775807", "9223372036854775808", "-9223372036854775809", "0xffff_ffff_ffff_ffff_ffff", "1.5", "1.0",
    "-0.0", "1e16", "1e15", "1e-5", "0.0001", "6.02E+23", "1e400", "-1e400", "1e-400", "5e-324", "0.1",
    "123456789.123456789", "nan", "-nan", "+nan", "inf", "-inf", "true", "false", "1979-05-27", "07:32:00", "07:32:01.5",
    "00:00:00.000001", "1979-05-27T07:32:00", "1979-05-27 07:32:09.1234567", "1979-05-27T07:32:00Z",
    "1979-05-27t07:32:00z", "1979-05-27T07:32:00-07:30", "1979-05-27T07:32:00.25+00:00", "1979-05-27T07:32:00-00:00",
    "1979-05-27T07:32:00+23:59", "[]", "['a']", "['a', 'b',]", "['a', 3]", "[3]", "[true]", "[['a']]", "[{}]",
    "[{a = 1}, {b = 'c'}]", "[1, 2.5, 'x', 1979-05-27, [nan], {a.b = [1]}]", "[ # note\n 'a' , # b\n 'c'\n]", "{}",
    "{a = 1}", "{ x.y = 1, x.z = 'b', 'q r' = [1, {s = 2}] }"]
# what may stand after `a = `, valid or not
SCALARS = [
    "9" * 4300, "9" * 4301, "-" + "9" * 4300, "-" + "9_" * 4300 + "9", "0x" + "f" * 3000, "1" + "0" * 5000 + ".0",
    "0." + "1" * 5000, "[1e999, 99999999999999999999, -1e999]", "0o7777777777777777777777777", "0b" + "1" * 70,
    "1 # 99999999999999999999", "99999999999999999999\na = 1", "99999999999999999999\nb =", "0XFF", "0xFF", "-0xff", "01",
    "01.5", "1e01", "1.", ".5", "1__0", "1_", "1_.5", "True", "infinity", "Inf", "++1", "- 1", "1x", "1_0.0_1e1_0", "+0", "-0",
    '"\\e"', '"\\x41"', '"""\\x41"""', '"\\\\e\\\\x41"', "'\\e\\x41'", '"\\/"', '"\\ud800"', '"\\U00110000"', '"\\u12"',
    '"\\b\\t\\n\\f\\r\\"\\\\\\u0000\\U0001F600"', '"""x \\\n   \n  y \\\n"""', '"""x \\  \n y"""', '"""x \\ y"""',
    '"""\n\nx"""\nb = \'\'\'\n\nx\'\'\'', "\"\"\"\"x\"\"\"\"\"\nb = '''''x'''''", '""""""\nb = \'\'\'\'\'\'', '"""x""""""',
    '"""x\\""""', '"x', '"x\ny"', "'x\ty'", "'x\x7f'", "'x\0'", "'x\ry'", "'''x\ry'''", "'\ufeff'",
    "[,1]", "[1,,2]", "[1", "[1 2]", "[\n\n1\n,\n2\n\n]", "[1,2,{b=3}]#", "[1]]", "1#x\nb = true#y\nc = 1979-05-27#z",
    "{\nb = 1}", "{b = 1\n}", "{b = 1,\nc = 2}", "{b = 1,}", "{b = 1 , }", "{,}", "{b = 1 # c\n}", "{ # c\n}", "{b = 1 c = 2}",
    "{b = [\n1, # c\n2\n], c = '''\nx\n'''}", "{b.c = 1, b.d = 2}", "{b = 1, b.c = 2}", "{b = {}, b.c = 2}", "{b = 1, b = 2}",
    "{b.c = {}, b.c.d = 1}", "{b.c = 1, b = 2}", "{b = [{}], b.c = 1}", "{'b' = 1, \"\\u0062\" = 2}",
    "07:32", "1979-05-27T07:32", "1979-05-27T07:32Z", "2023-02-29", "2024-02-29", "0000-01-01", "0000-01-01T00:00:00",
    "0001-01-01", "9999-12-31T23:59:59.999999Z", "23:59:60", "24:00:00", "23:60:00", "1979-13-01", "1979-05-27T00:00:00+24:00",
    "1979-05-27T00:00:00+01:60", "1979-05-27T00:00:00+0100", "07:32:00Z", "1979-05-27Z", "07:32:00.", "1979-5-27",
    "1979-05-27  07:32:00", "1979-05-27 \nb = 1979-05-27 # c\nc = [1979-05-27 , 07:32:00 ]\nd = {e = 1979-05-27 }",
    "1979-05-27 x", "1979-05-27_07:32:00", "07:32:00.123456789", "07:32:00.9999999999", "1979-05-27T07:32:00.5-07:00",
    "[" * 50 + "]" * 50, "{a = " * 50 + "1" + "}" * 50, "[" * 300 + "]" * 300, "[" * 5000 + "]" * 5000,
    "{a = " * 2000 + "1" + "}" * 2000, "[{a = " * 1000 + "1" + "}]" * 1000, "[" + "[]," * 1000 + "]"]
EDGES = [
    "", "  \t\n\n ", "# a", "# a\x01", "a = 1", "[done]\r\nplain = true\r\n# c\r\na = '''x\r\ny'''\r\n", "a = 1\rb = 2", "a = 1\r\r\n",
    "# a\rb\n", "a = 1\r", "a = 1\f", "a\v= 1", "a = 1\0", "# \0", "a\u00a0= 1", "a = 1\u2028", "\ufeffa = 1", "\ufeff",
    "a = 1\n\ufeffb = 2", "\ufeff\ufeffa = 1", "a = 1\na = 2", "a = 1\n'a' = 2", 'a = 1\n"\\u0061" = 2', "[a]\n[a]", "[a]\n[\"a\"]",
    "a = 1\n[a]", "[a]\nb = 1\n[a.b]", "a = 1\n[a.b]", "a = 1\n[[a]]", "a = [{}]\n[[a]]", "a = []\n[[a]]", "[[a]]\n[a]", "[a]\n[[a]]",
    "[[a]]\n[a.b]\n[[a]]\n[a.b]", "[[a]]\n[[a.b]]\nc = 1\n[[a.b]]\n[[a]]\n[[a.b]]", "[a.b]\n[a]", "a.b = 1\n[a]", "a.b.c = 1\n[a.b]",
    "a.b = 1\n[a.c]", "[a.b]\nc = 1\n[a]\nb.d = 2", "[a.b.c]\nz = 9\n[a]\nb.c.t = 1", "[a.b.c]\nz = 9\n[a]\nb.t = 1", "a = {}\na.b = 1",
    "a.b = 1\na = 2", "a.b = 1\na = {c = 2}", "a.b = 1\na = {b = 2}", "a = [1]\na.b = 2", "a = {b.c = 1, b = 2}", "a.b = 1\na = [2]",
    "a = {}\n[a.b]", "a = {b = {}}\na.b.c = 1", "a = [{}]\na.b = 1", "[[a]]\nb = 1\n[c]\n[a.d]\ne = 1", "[[a.b]]\n[a]\n[a.b.c]",
    "[a.b]\n[[a]]", "a = [{b = 1}]\n[a.c]", '"\\e" = 1', '"\\b\\u0000\\U0001F600" = 1', '"""a""" = 1', "= 1", '"" = 1\n[""]\n',
    "a..b = 1", "[a]\n'' = [1]\n''.b = 2",
    "a. = 1", " a . 'b.c' .\t\"d\" = 1\n[ x . y ]\n[[ z ]]", "1.2 = 3\n-_- = 1\n1e5 = 2", "é = 1", "'é' = 1", "a+b = 1",
    "a", "a 1", "a = 1 b = 2", "[a] b = 1", "[a] # x\nb = 1 # y\n[[c]] # z", "[ [a] ]", "[[a] ]", "[a\nb = 1", "[]", "[[]]", "[a.\nb]",
    "a =\n1", "a=1\nb =2\n", "[a]]", "'a]' = 1\n['b]'.\"c]\"]\n[['d]']]", ".".join(["a"] * 400) + " = 1", "[" + ".".join(["a"] * 400) + "]",
    "[done]\nmin_free_gb = 99999999999999999999\nstop_retries = 99999999999999999999", "[[done]]\nplain = true",
    "[state]\nfile = 1\n[env]\naudio_sink = 1\nscratch = 2"]
PROFILES = [
    "profile = 3\n[done]\nplain = true", "profile.laptop = 3\nprofile.cloud = []", "[profile.other]\na = 1",
    "done = 3\n[profile.laptop.done]\nplain = true\n[profile.cloud.done]\nplain = 3",
    "[done]\nplain = true\n[profile.laptop]\ndone = 1\n[profile.cloud]\ndone = 'x'",
    ("[env]\na = 1\nscratch = 'b'\n[env.deep]\nx = 1\n[profile.laptop.env]\nscratch = 'l'\nz = 1\ndeep = {y = 2}\n"
     "[profile.laptop.new]\nq = 1\n[profile.cloud.env]\nscratch = 5"),
    "[profile.laptop]\na = 1\nprofile = {laptop = 2}\n[profile.cloud]\nprofile = 3",
    "[[profile]]\nlaptop = {a = 1}\n[[profile.cloud]]\nb = 1", "[[profile.laptop]]\na = 1"]
# not UTF-8: each way a sequence can be wrong, and cut short
BYTES = [
    b"a = '\xe9'", b"\x80", b"a = '\xc0\x80'", b"\xe0\x80\x80", b"\xf0\x80\x80\x80", b"a = '\xed\xa0\x80'", b"\xf4\x90\x80\x80",
    b"\xf5\x80\x80\x80", b"\xff", "a = 1".encode("utf-16"), b"a\xc3", b"a\xe2", b"a\xe2\x82", b"\xf0\x9f\x98", b"\xc3a", b"\xe2\x82a",
    b"\xf0\x9f\x98a", b"\xf0\x9fa", b"a = = \n\xff", "é€ ".encode() + b"\xff"]
LINES = ["a = 1", "a.b = 1", "a.b.c = 1", "b.a = 1", "b = {}", "b = {c = 1}", "a = {b.c = 1}", "a = [{b = 1}]", "a.b = {c = {}}",
         "c = []", "b.c = [{}]", "c.a.b = 1", "[a]", "[b]", "[a.b]", "[a.b.c]", "[a.c]", "[b.a]", "[c.a.b]", "[[a]]", "[[b]]",
         "[[a.b]]", "[[a.b.c]]", "[[b.a]]", "[a.b.a]", "[[c.a]]"]
ODD = ["\n", "\r\n", "\r", " ", "\t", "=", ".", ",", "[", "]", "[[", "]]", "{", "}", "'", '"', "'''", '"""', "\\", "\\e", "\\x41",
       "\\u00e9", "\\\n", "#", "-", "+", "_", "0", "1", "9" * 20, "e5", ":", "1979-05-27", "07:32", "nan", "inf", "true", "é",
       "\u00a0", "\u2028", "\ufeff", "\0", "\x7f", "😀", "a", "a = 1\n", ", b = 1", "{a = 1}", "[1, ]"]
# the plugin.json of a repository that stands beside a wired one
MANIFESTS = [
    "", "{", "[]", "3", '"nonslop"', "null", '{"name": 3}', '{"name": null}', '{"Name": "nonslop"}', '{"name": "Nonslop"}',
    '{"name": "nonslop", "name": "x"}', '{"name": "x", "name": "nonslop"}', '{"name": "nonslop"} x', '\ufeff{"name": "nonslop"}',
    '{"n\\u0061me": "nonslop"}', ' {"a": [1e999, {"b": true}],\n"name": "nonslop"}\n', "{'name': 'nonslop'}",
    '{"name": "nonslop",}', '{"name": "non\tslop"}', '{"a": "\\ud800", "name": "nonslop"}', '{"a": "\x01", "name": "nonslop"}']
CALLS = ("start_dir", "load_config", "load_checked_config", "wired_elsewhere")


def table_entries() -> Iterator[str]:
    """Every key of the Python table with every value, in the config and in the profile of either side."""
    for table, keys in CONFIG.TABLE_KEYS.items():
        yield from (f"{table} = {value}" for value in VALUES)
        for key in [*keys, "unknown"]:
            for value in VALUES:
                yield f"[{table}]\n{key} = {value}"
                yield f"[profile.laptop.{table}]\n{key} = {value}\n[profile.cloud]\n{table}.{key} = {value}\n[{table}]\n{key} = 0"


def literals() -> Iterator[str]:
    """Every string of the tests that may be TOML, also one that tomllib refuses. In an f-string, `x` stands for
    each value."""
    for file in sorted((ROOT / "tests").glob("*.py")):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            text = ""
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = node.value
            elif isinstance(node, ast.JoinedStr):
                text = "".join(str(part.value) if isinstance(part, ast.Constant) else "x" for part in node.values)
            if "=" in text or "[" in text:
                yield text


def every_character() -> Iterator[str]:
    """Error texts that quote each character this Python knows; the first ones also in each part of a file."""
    known = [chr(c) for c in range(sys.maxunicode + 1) if unicodedata.category(chr(c)) not in ("Cn", "Co", "Cs")]
    for c in known[:300]:
        yield from (f"a{c} = 1", f"a = 1 #{c}", f"a = 1{c}", f"a = '{c}'")
    escaped = [f"\\U{ord(c):08x}" for c in known]
    yield from ('[env]\nscratch = ["' + "".join(escaped[i:i + 256]) + '"]' for i in range(0, len(escaped), 256))


def key_limit() -> Iterator[str]:
    """Keys at tomllib's limit of parts, and past it where this tomllib has the limit."""
    limit = sys.getrecursionlimit()
    for parts in (limit, limit + 1):
        key = ".".join(["a"] * parts)
        yield from (f"{key} = 1", f"[{key}]")
        try:
            tomllib.loads(f"{key}.a = 1")
        except RecursionError:
            continue
        return


def mutated(text: str, other: str, rng: random.Random) -> str:
    at = rng.randrange(len(text) + 1)
    lines = text.split("\n")
    line = rng.randrange(len(lines))
    return rng.choice([
        lambda: text[:at] + rng.choice(ODD) + text[at:],
        lambda: text[:at] + rng.choice(ODD) + text[at + 1:],
        lambda: text[:at] + text[at + rng.randint(1, 9):],
        lambda: text[:at],
        lambda: "\n".join([*lines[:line], rng.choice(other.split("\n")), *lines[line:]]),
        lambda: "\n".join([*lines[:line], *lines[line + 1:]]),
        lambda: "\n".join([*lines, lines[line]]),
        lambda: "\n".join([*lines[:line], rng.choice(LINES), *lines[line:]]),
        lambda: text + "\n" + other,
        lambda: text.replace("\n", "\r\n"),
        lambda: text.replace(" = ", f" = {rng.choice(VALUES)} #", 1),
        lambda: text.replace(rng.choice(["done", "env", "rules"]), rng.choice(["profile.cloud", "profile.laptop.done", "env"])),
    ])()


def is_toml(text: str) -> bool:
    try:
        return bool(tomllib.loads(text))
    except (ValueError, RecursionError):
        return False


def corpus() -> dict[bytes, str]:
    """The distinct config files, each with the name of where it came from."""
    rng = random.Random(20270101)
    found = dict.fromkeys(BYTES, "edge: not UTF-8")

    def add(name: str, texts: Iterable[str]) -> None:
        for text in texts:
            found.setdefault(text.encode(errors="ignore"), name)

    tracked = subprocess.run(["git", "ls-files", "-z", "*.toml"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    files = [(ROOT / name).read_text(encoding="utf-8") for name in tracked.split("\0") if name]
    add("file of this repository", files)
    add("profile", PROFILES)
    add("edge", [*EDGES, *(f"a = {value}" for value in SCALARS), *key_limit()])
    add("table entry", table_entries())
    add("character", every_character())
    quoted = list(dict.fromkeys(literals()))
    add("literal of the tests", quoted)
    wanted = len(found) + DOCUMENTS
    while len(found) < wanted:
        number = iter(range(7001, 7999))  # each one once, so that a lost value shows
        lines = [re.sub("= 1", lambda _, number=number: f"= {next(number)}", line) for line in rng.choices(LINES, k=rng.randint(2, 7))]
        add("document of tables", ["\n".join(lines)])
    small = [text for text in [*EDGES, *PROFILES] if len(text) < 500]
    seeds = [*small, *filter(is_toml, quoted)]
    wanted = len(found) + MUTATIONS
    while len(found) < wanted:
        text = rng.choice(files if rng.random() < 0.2 else seeds)
        for _ in range(rng.randint(1, 3)):
            text = mutated(text, rng.choice(small), rng)
        add("mutation", [text])
    return found


def shown(value: object) -> str:
    """A config value as config.Repr in Go shows it."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key!r}: {shown(value[key])}" for key in sorted(value)) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(map(shown, value)) + "]"
    if isinstance(value, (datetime.date, datetime.time)):
        return re.sub(r"(\.\d*?)0+(?!\d)", r"\1", value.isoformat()).replace("+00:00", "Z")
    return repr(value)


def python_answers(request: dict) -> dict:
    """What the Python reader makes of a request, in the shape cmd/configdump prints."""
    for name, value in request.get("env", {}).items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    call, start = request["call"], request.get("start")
    try:
        if call == "start_dir":
            return {"result": str(CONFIG.start_dir({"cwd": start}))}
        if call == "side":
            return {"result": CONFIG.side()}
        if call == "types":
            return {"result": [[table, [[key, expected] for key, (expected, _) in keys.items()]]
                               for table, keys in CONFIG.TABLE_KEYS.items()]}
        result = getattr(CONFIG, call)(Path(request["start"]))
    except (CONFIG.ConfigError, OSError, ValueError, TypeError, RecursionError) as error:
        text = str(error)
        if wrong := re.match(r"\[(\w+)]\.(\w+) must be .*?, got ", text):
            text = wrong[0] + shown(CONFIG.load_config(Path(request["start"]))[0][wrong[1]][wrong[2]])
        return {"result": None, "kind": type(error).__name__, "text": text}
    if not isinstance(result, tuple):
        return {"result": result}
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(10 * limit)  # to show a table as deep as tomllib reads
    try:
        return {"result": [shown(result[0]), str(result[1])]}
    finally:
        sys.setrecursionlimit(limit)


def refused(answer: dict) -> bool:
    """Whether the TOML was refused, and not the types of its values."""
    return answer.get("kind", "") in ("RecursionError", "ValueError") or answer.get("text", "").startswith(f"{CONFIG.CONFIG_NAME}: ")


def comparable(answer: dict) -> dict:
    """An answer without the words that may differ."""
    kind, text = answer.get("kind", ""), answer.get("text", "")
    if refused(answer) or kind in ("UnicodeDecodeError", "TypeError"):
        text = "..."
    return {"result": answer["result"], "kind": kind, "text": text}


def put_together(text: str) -> dict | None:
    """The values of a file read one statement at a time, so that a table may be declared twice. None where a key has
    a value and is a table as well. What tomllib refuses by itself is left out."""
    whole: dict = {}
    table, statement = whole, ""

    def add(place: dict, new: dict) -> object:
        """Returns what the innermost key of `new` now holds, None where that cannot be."""
        for key, value in new.items():
            old = place.setdefault(key, value)
            if old is value:
                while isinstance(value, dict) and value:
                    value = next(iter(value.values()))
                return value[-1] if isinstance(value, list) and value else value
            if isinstance(old, list) and old and isinstance(old[-1], dict):
                if isinstance(value, list):
                    old += value
                    return old[-1]
                old = old[-1]
            return add(old, value) if isinstance(old, dict) and isinstance(value, dict) else None
        return place

    # an inline table as the statements it stands for
    text = re.sub(r"^(\w+) = \{([^{}]+(?:\{\})?), ([^{}]+)\}$", r"\1.\2\n\1.\3", text, flags=re.MULTILINE)
    for line in text.split("\n"):
        statement += line + "\n"
        try:
            new = tomllib.loads(statement)
        except ValueError:
            continue
        if statement.lstrip().startswith("["):
            table = add(whole, new)
            if not isinstance(table, dict):
                return None
        elif add(table, new) is None:
            return None
        statement = ""
    return whole


def difference(text: str, go: dict, python: dict) -> str:
    """The name in ACCEPTED of a difference between the two readers, or "" when it has none."""
    why, config = python.get("text", ""), (go["result"] or [""])[0]
    if refused(go):
        if beyond := re.search("is out of range for (int|float)64", go["text"]):
            return f"{beyond[1].replace('int', 'integer')} beyond 64 bits"
        return "empty key" if "an empty key is not supported" in go["text"] and re.search("\"\"|''", text) else ""
    if not refused(python):
        return ""
    if python["kind"] == "RecursionError" or "TOML key has more than the allowed" in why:
        return "nesting and key length"
    if text.startswith("\ufeff"):
        return "byte order mark"
    if "\r" in text.replace("\r\n", "\n"):
        return "lone carriage return at a line end"
    if re.search("Cannot (declare|mutate|overwrite|redefine) ", why):
        whole = put_together(text)
        if whole is None:
            return "declared twice in an array of tables" if "[{" in config else ""
        try:
            whole = CONFIG.apply_profile(whole)
            CONFIG.check_types(whole)
            same = shown(whole) == config
        except CONFIG.ConfigError as error:  # a wrong type as well: Go reads on and names it
            same = str(error).split(", got ")[0] == go.get("text", "").split(", got ")[0]
        return "table declared twice" if same else ""
    if "Invalid date or datetime" in why and "0000-" in text:
        return "year 0"
    newer = {r"Unescaped '\\' in a string": r"\\[ex]", "Invalid initial character for a key part|Unclosed inline table": r"\{",
             "Expected newline or end of document|Unclosed (array|inline table)": r"\d\d:\d\d(?!:)"}
    return "TOML 1.1 syntax" if any(re.search(said, why) and re.search(has, text) for said, has in newer.items()) else ""


def build(work: Path) -> Path:
    """The Go side. No Go toolchain, or a failed build, fails this test: it must never pass without comparing."""
    go = shutil.which("go") or "/usr/local/go/bin/go"
    binary = work / "configdump"
    subprocess.run([go, "build", "-buildvcs=false", "-o", str(binary), "./cmd/configdump"], cwd=ROOT, check=True, timeout=300)
    return binary


def compare(name: str, binary: Path, cases: list[tuple[str, dict]]) -> list[dict]:
    """Sends the cases to both readers, from the folder this process is in. Returns Python's answers."""
    lines = "".join(json.dumps(request) + "\n" for _, request in cases)
    done = subprocess.run([str(binary)], input=lines, capture_output=True, text=True, timeout=300, check=False)
    answers = done.stdout.splitlines()
    check(f"{name}: every case was answered", done.returncode == 0 and len(answers) == len(cases),
          (done.returncode, len(answers), done.stderr[:2000]))
    different, expected, seen = 0, [], collections.Counter()
    for (case, request), line in zip(cases, answers):
        go, python = json.loads(line), python_answers(request)
        expected.append(python)
        if comparable(go) == comparable(python):
            continue
        reason = name == "texts" and difference(Path(request["start"], CONFIG.CONFIG_NAME).read_bytes().decode(errors="ignore"), go, python)
        if reason:
            seen[reason] += 1
        else:
            different += 1
            if different == 1:
                print(f"FIRST DIFFERENCE ({case})\nrequest: {ascii(request)[:2000]}\npython:  {ascii(python)[:4000]}\n"
                      f"go:      {ascii(go)[:4000]}")
                if name == "texts":
                    print(f"file:    {Path(request['start'], CONFIG.CONFIG_NAME).read_bytes()[:2000]}")
    if seen:
        print(f"{name}: accepted differences: {dict(seen)}")
    check(f"{name}: the two readers agree on {len(cases)} comparisons", different == 0, f"{different} differences")
    return expected


def compare_texts(binary: Path, work: Path) -> int:
    texts, cases = corpus(), []
    for n, (data, name) in enumerate(texts.items()):
        folder = work / "texts" / str(n)
        folder.mkdir(parents=True)
        (folder / CONFIG.CONFIG_NAME).write_bytes(data)
        # every side where a profile decides, else the two in turn
        sides = SIDES if name in ("profile", "file of this repository") else [SIDES[n % 2]]
        calls = ("load_checked_config",) if name in ("mutation", "document of tables") else ("load_config", "load_checked_config")
        cases += [(name, {"call": call, "start": str(folder), "env": side}) for side in sides for call in calls]
    answers = compare("texts", binary, cases)
    print(f"{len(texts)} distinct files, {sum(a['result'] is not None for a in answers)} of {len(cases)} reads accepted")
    check("there are enough cases", len(texts) >= MIN_CASES, len(texts))
    wrong = {a["text"].split(" must be ")[0] for a in answers if " must be " in a.get("text", "")}
    entries = {f"[{table}]" for table in CONFIG.TABLE_KEYS}
    entries |= {f"[{table}].{key}" for table, keys in CONFIG.TABLE_KEYS.items() for key in keys}
    check("every entry of the type table refused a value", wrong == entries, wrong ^ entries)
    values = [tomllib.loads(f"a = {value}")["a"] for value in VALUES]
    never = [f"[{table}].{key}" for table, keys in CONFIG.TABLE_KEYS.items() for key, (_, valid) in keys.items()
             if not any(map(valid, values))]
    check("every entry of the type table accepted a value", not never, never)
    return len(texts)


def compare_accepted(binary: Path, work: Path) -> None:
    """Each example of ACCEPTED behaves as the list says, and `difference` gives it that name."""
    for n, (name, (text, expected)) in enumerate(ACCEPTED.items()):
        folder = work / "accepted" / str(n)
        folder.mkdir(parents=True)
        (folder / CONFIG.CONFIG_NAME).write_bytes(text.encode())
        request = {"call": "load_checked_config", "start": str(folder)}
        line = subprocess.run([str(binary)], input=json.dumps(request), capture_output=True, text=True, timeout=60, check=True).stdout
        go, python = json.loads(line), python_answers(request)
        check(f"Go on {name}", go["result"] == (expected and [expected, str(folder)]), go)
        check(f"Python does the opposite on {name}", (python["result"] is None) == (expected is not None), python)
        check(f"the difference is {name}", difference(text, go, python) == name, (go, python))
    refusal = {"result": None, "kind": "ConfigError", "text": f"{CONFIG.CONFIG_NAME}: Cannot declare ('a',) twice"}
    for text, lossy in {"a.b = 'x'\n[a]\nc = 2": "{'a': {'c': 2}}", "a.b = true\n[a]\nc = 2\n[[t]]\nd = 1": "{'a': {'c': 2}, 't': [{'d': 1}]}",
                        "a.b = 1\n[a]\nc = 2": "{'a': {'b': 2, 'c': 2}}"}.items():
        check(f"a lost or changed value is no accepted difference: {text!r}", not difference(text, {"result": [lossy, ""]}, refusal))


def write(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def repository(path: Path, config: bool = True, manifest: str | None = None) -> Path:
    """A folder that looks like a repository; `manifest` is the text of its plugin.json."""
    (path / ".git").mkdir(parents=True)
    if config:
        write(path / CONFIG.CONFIG_NAME, "[done]\nplain = true")
    if manifest is not None:
        write(path / "plugin" / ".claude-plugin" / "plugin.json", manifest)
    return path


def folders(base: Path) -> Iterator[Path]:
    """Folders to start from, below `base`, which no config covers."""
    (base / "none" / "deep").mkdir(parents=True)
    wired = write(base / "wired" / CONFIG.CONFIG_NAME, "a = 1").parent
    (wired / "sub" / "deep").mkdir(parents=True)
    (repository(wired / "nested", config=False) / "deep").mkdir()
    (base / "link").symlink_to(wired / "sub")
    (base / "dangling").symlink_to(base / "nowhere")
    (base / "loop").symlink_to(base / "loop")
    yield from (base / name for name in (
        "", "none", "none/deep", "missing", "missing/deep", "wired", "wired/sub/deep", "wired/nested", "wired/nested/deep",
        "wired/gone/deep", f"wired/{CONFIG.CONFIG_NAME}", "link", "link/..", "link/deep/../..", "dangling", "loop", "loop/a",
        "wired/sub/../nested", "none/../wired", "n" * 300, "é'\" \n"))
    for name, make in {"folder": Path.mkdir, "dangling link": lambda p: p.symlink_to("nowhere"), "loop": lambda p: p.symlink_to(p.name),
                       "link to a folder": lambda p: p.symlink_to("."), "link to a file": lambda p: p.symlink_to(wired / p.name),
                       "fifo": os.mkfifo}.items():
        folder = base / f"config is a {name}"
        folder.mkdir()
        make(folder / CONFIG.CONFIG_NAME)
        yield folder
    for name, target, mode in (("unreadable config", CONFIG.CONFIG_NAME, 0), ("closed folder", "", 0),
                               ("folder without search", "", 0o600), ("folder without read", "", 0o300)):
        folder = write(base / name / "in" / CONFIG.CONFIG_NAME, "a = 1").parent
        (folder / "sub").mkdir()
        (folder / target).chmod(mode)
        yield from (folder, folder / "sub", folder.parent)


def homes(base: Path) -> Iterator[Path]:
    """Folders with repositories one level down."""
    wired, unwired, nonslop = {}, {"config": False}, {"manifest": '{"name": "nonslop"}'}
    layouts = [[wired], [wired, wired], [unwired], [wired, unwired], [nonslop], [wired, nonslop], [wired, wired, nonslop], [nonslop, nonslop],
               *([wired, {"manifest": text}] for text in MANIFESTS)]
    for n, children in enumerate(layouts):
        home = base / f"home{n}"
        for m, child in enumerate(children):
            repository(home / f"r{m}", **child)
        write(home / "file")
        yield home
    old = repository(base / "old layout" / "a").parent
    write(repository(old / "b") / ".claude-plugin" / "plugin.json", nonslop["manifest"])
    latin = repository(base / "manifest in Latin-1" / "a").parent
    repository(latin / "b", manifest="").joinpath("plugin/.claude-plugin/plugin.json").write_bytes(b'{"name": "nonslop", "a": "\xe9"}')
    closed = repository(base / "closed child" / "a").parent
    repository(closed / "b").chmod(0)
    inside = repository(repository(base / "inside a repository", config=False) / "a").parent
    (base / "linked child").mkdir()
    (base / "linked child" / "a").symlink_to(base / "home0" / "r0")
    bare = write(base / "no repository" / "a" / CONFIG.CONFIG_NAME).parent.parent
    folder = repository(base / "config is a folder" / "a", config=False).parent
    (folder / "a" / CONFIG.CONFIG_NAME).mkdir()
    yield from (old, latin, closed, inside, base / "linked child", bare, folder, base)


def git(where: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args],
                   cwd=where, check=True, capture_output=True)


def worktree(base: Path, branches: dict[str, bool], head: str = "", main: bool = False) -> Path:
    """A linked worktree without a config. `branches` says which branches origin has, and whether each holds the config;
    `head` is the one origin/HEAD names; `main` puts a config into the main checkout."""
    top = base / "main"
    top.mkdir(parents=True)
    git(top, "init", "-q", "-b", "work")
    git(top, "commit", "-q", "--allow-empty", "-m", "x")
    for branch, has in branches.items():
        if has:
            write(top / CONFIG.CONFIG_NAME)
            git(top, "add", CONFIG.CONFIG_NAME)
            git(top, "commit", "-q", "-m", "x")
        git(top, "update-ref", f"refs/remotes/origin/{branch}", "HEAD")
        if has:
            git(top, "rm", "-q", CONFIG.CONFIG_NAME)
            git(top, "commit", "-q", "-m", "x")
    if head:
        git(top, "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{head}")
    if main:
        write(top / CONFIG.CONFIG_NAME)
    git(top, "worktree", "add", "-q", "--detach", "../tree é")
    (base / "tree é" / "sub").mkdir()
    return base / "tree é"


def worktrees(base: Path) -> Iterator[Path]:
    layouts: list[tuple[dict[str, bool], str, bool]] = [
        ({}, "", True), ({"main": True}, "", False), ({"master": True}, "", False), ({"main": False, "master": True}, "", False),
        ({"main": False, "trunk": True}, "trunk", False), ({"main": True, "trunk": False}, "trunk", False),
        ({"main": True}, "gone", False), ({"main": False}, "", False), ({}, "", False), ({"a/b": True}, "a/b", False)]
    for n, (branches, head, main) in enumerate(layouts):
        made = worktree(base / f"repository{n}", branches, head, main)
        yield from (made, made / "sub", made / "missing", made / "a\0", made.parent / "main")
    for name, text in (("broken", "gitdir: /nowhere"), ("empty", "")):
        yield write(base / f"{name} git file" / ".git", text).parent


def compare_places(binary: Path, base: Path) -> int:
    places = [str(place) for make in (folders, homes, worktrees) for place in make(base / make.__name__)]
    top = f"{base}/folders"
    places += [f"{top}/wired//sub/./deep/", f"/{top}/wired", f"//{top}/wired", "/", "//", "///", f"{top}/none/", f"{top}/wired\0",
               f"{top}/none\0/a", "\0"]
    cases = [("place", {"call": call, "start": place}) for place in places for call in CALLS]
    cases += [("cwd", {"call": "start_dir", "start": value})
              for value in (None, "", 0, 0.0, False, [], {}, 5, 1.5, True, ["a"], {"a": 1})]
    cases += [("side", {"call": "side", "env": {"NONSLOP_SIDE": chosen, "CLAUDE_CODE_REMOTE": remote}})
              for chosen in (None, "", "laptop", "cloud", "Cloud", " cloud", "x") for remote in (None, "", "true", "True", "1")]
    answers = {json.dumps(answer) for answer in compare("places", binary, cases)}
    check("the places give many results", len(answers) >= 100, len(answers))
    total = len(cases)
    before = Path.cwd()
    (base / "deleted").mkdir()
    try:
        for folder in ("folders/wired/sub", "folders/none", "homes/home0", "deleted"):
            os.chdir(base / folder)
            if folder == "deleted":
                (base / folder).rmdir()
            starts = ("", ".", "..", "./", "deep", "deep/..", "../wired", "r0", "./r0/", "missing/a", "../..", str(base / "deleted"))
            cases = [(f"from {folder}", {"call": call, "start": start}) for start in starts for call in CALLS]
            compare(f"relative to {folder}", binary, [*cases, (f"from {folder}", {"call": "start_dir"})])
            total += len(cases) + 1
    finally:
        os.chdir(before)
    return total


def run_tests(work: Path) -> None:
    binary = build(work)
    compare("type table", binary, [("names, order and texts", {"call": "types"})])
    compare_accepted(binary, work)
    total = compare_texts(binary, work)
    with tempfile.TemporaryDirectory(prefix="go-config-") as outside:  # the scratch folder is inside a wired repository
        base = Path(outside).resolve()
        try:
            total += compare_places(binary, base)
        finally:  # or the folder cannot be removed
            for closed in ("closed folder/in", "folder without search/in", "folder without read/in"):
                (base / "folders" / closed).chmod(0o700)
            (base / "homes" / "closed child" / "b").chmod(0o700)
    print(f"{total} distinct cases")


if __name__ == "__main__":
    sys.exit(run("go-config-", run_tests, lambda: (len(PASSED), len(FAILED))))
