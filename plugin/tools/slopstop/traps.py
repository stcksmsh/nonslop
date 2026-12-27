"""Advice about code that reads right and does something else. Standard library, no model, no project code run.

`trap_checks` returns (rule, line, message, hint) for one file, like `defects.defect_checks`; every one is advisory.
Each check knows one fact about a language or library and looks for code that needs the opposite to be true:

  unit-mismatch       a value named after one unit goes where another is expected (`timeout=timeout_ms`)
  always-true         a condition no value can change (`x != "a" or x != "b"`, an array as a condition)
  never-asserted      an assertion that cannot run or compares a call with itself
  spent-generator     a generator is read a second time, when it is empty
  changed-in-loop     a list or dict loses items while a loop walks it
  unhandled-choice    a command line option offers a choice that no code looks at
  text-sort           JavaScript sorts numbers as text
  month-from-zero     JavaScript months start at 0
  ignored-option      `fetch` has no `timeout`
  lost-in-subshell    a shell loop behind a pipe sets a variable that is read after it
  unread-variable     a shell variable is set and never read
  key-too-short       a cache key leaves out a parameter the cached value depends on
  doc-mismatch        the documentation promises an order or a rounding the code does not do
  missing-await       JavaScript: a promise from an async function of the same file is dropped
"""
from __future__ import annotations

import ast
import re
from collections.abc import Iterator

from defects import JS, Hit, Python, Script, closing, dotted, line_at, own_nodes, tests_of, touched

# --------------------------------------------------------------------------- units in names

UNITS = {
    "ns": "nanoseconds", "nanos": "nanoseconds", "nanoseconds": "nanoseconds", "us": "microseconds",
    "micros": "microseconds", "microseconds": "microseconds", "ms": "milliseconds", "msec": "milliseconds",
    "msecs": "milliseconds", "millis": "milliseconds", "milliseconds": "milliseconds", "sec": "seconds",
    "secs": "seconds", "seconds": "seconds", "mins": "minutes", "minutes": "minutes", "hours": "hours", "days": "days",
    "bytes": "bytes", "kb": "kilobytes", "kib": "kilobytes", "mb": "megabytes", "mib": "megabytes",
    "gb": "gigabytes", "gib": "gigabytes", "cents": "cents", "dollars": "dollars", "euros": "euros",
}
KINDS = [{"nanoseconds", "microseconds", "milliseconds", "seconds", "minutes", "hours", "days"},
         {"bytes", "kilobytes", "megabytes", "gigabytes"}, {"cents", "dollars"}, {"cents", "euros"}]


def unit(name: str) -> str | None:
    """`timeout_ms`, `timeoutMs` and `TIMEOUT_MS` are milliseconds. `ms` alone too, but not `items` or `forms`."""
    words = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", name.rsplit(".", 1)[-1])
    if not words or len(words) > 2 and words[-2].lower() in ("per", "to", "in", "from", "as"):
        return None  # `ms_per_sec`, `seconds_to_ms`
    return UNITS.get(words[-1].lower())


def differ(a: str | None, b: str | None) -> bool:
    return bool(a and b and a != b and any({a, b} <= k for k in KINDS))


# `name = other.name` and `name: other.name`, the value being nothing but a name
PASSED = re.compile(r"(?<![\w.$?])([A-Za-z_$][\w$.]*)\s*(:=|[:=])\s*([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s*(?=[,;)}\n]|$)")


def text_units(code: str, added) -> Iterator[Hit]:
    for m in PASSED.finditer(code):
        a, b = unit(m[1]), unit(m[3])
        if differ(a, b) and (n := line_at(code, m.start())) in added:
            yield unit_hit(n, m[3], b, m[1], a)


def unit_hit(n: int, value: str, has: str, target: str, wants: str) -> Hit:
    return "unit-mismatch", n, f"`{value}` holds {has}, but `{target}` takes {wants}", f"convert it to {wants} first"


SECONDS = re.compile(r"(?:^|\.)(?:sleep|wait_for|urlopen|settimeout|create_connection|check_output|check_call|communicate)$"
                     r"|^(?:requests|httpx|subprocess)\.\w+$|session\.(?:get|post|put|patch|delete|head|request)$")


def python_units(names: Python, added) -> Iterator[Hit]:
    for node in names.nodes:
        pairs: list[tuple[str, ast.AST]] = []
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            pairs = [(dotted(node.targets[0]), node.value)]
        elif isinstance(node, ast.Call):
            pairs = [(k.arg, k.value) for k in node.keywords if k.arg]
            f = dotted(node.func)
            if SECONDS.search(f):
                timed = [k.value for k in node.keywords if k.arg == "timeout"]
                timed += node.args[:1] if f.endswith(("sleep", "settimeout")) and "page" not in f else []
                for v in timed:
                    if differ("seconds", has := unit(dotted(v))) and v.lineno in added:
                        yield unit_hit(v.lineno, dotted(v), has, f, "seconds")
        for target, value in pairs:
            if differ(unit(target), has := unit(dotted(value))) and value.lineno in added:
                yield unit_hit(value.lineno, dotted(value), has, target, unit(target))


GO_DURATION = re.compile(r"(\*\s*)?time\.Duration\(\s*([\w.]+)\s*\)(\s*\*)?")
JS_TIMER = re.compile(r"(?<![\w$])(?:setTimeout|setInterval|AbortSignal\.timeout)\(")


def go_units(code: str, added) -> Iterator[Hit]:
    for m in GO_DURATION.finditer(code):
        has = unit(m[2])
        if not m[1] and not m[3] and differ("nanoseconds", has) and (n := line_at(code, m.start())) in added:
            line = code.splitlines()[n - 1]
            if not re.search(r"\btime\.(?:Nano|Micro|Milli)?(?:second|Second|Minute|Hour)s?\b", line):
                yield ("unit-mismatch", n, f"`{m[2]}` holds {has}, but a bare `time.Duration` counts nanoseconds",
                       f"multiply it: `time.Duration({m[2]}) * time.{has.rstrip('s').capitalize()}`")


def js_timers(code: str, added) -> Iterator[Hit]:
    for m in JS_TIMER.finditer(code):
        last = re.search(r"([\w$.]+)\s*,?\s*\)$", code[m.start():closing(code, m.end() - 1)])
        if last and differ("milliseconds", has := unit(last[1])):
            n = line_at(code, m.start() + last.start(1))
            if n in added:
                yield unit_hit(n, last[1], has, m[0].rstrip("("), "milliseconds")


# --------------------------------------------------------------------------- conditions nothing can change

NEVER_BOTH = re.compile(r"([\w$.]+)\s*(!==?|===?)\s*((['\"])[^'\"\n]*\4|-?\d[\w.]*|[A-Z][\w$]*(?:\.\w+)*)\s*(\|\||&&)\s*\1\s*(!==?|===?)\s*"
                        r"((['\"])[^'\"\n]*\8|-?\d[\w.]*|[A-Z][\w$]*(?:\.\w+)*)(?=\s*(?:[)&|;?{\n]|$))")


def text_conditions(shown: str, added) -> Iterator[Hit]:
    """`shown` keeps its strings; its comments are gone."""
    for m in NEVER_BOTH.finditer(shown):
        first, joined, second = m[2][0], m[5], m[6][0]
        if first != second or m[3].strip("'\"") == m[7].strip("'\"") or (first, joined) not in (("!", "||"), ("=", "&&")):
            continue
        if not all(re.match(r"['\"\d-]", x) for x in (m[3], m[7])) and "." not in m[3]:
            continue  # two names may hold the same value
        if (n := line_at(shown, m.start())) in added:
            yield constant_condition(n, m[1], joined == "||")


def constant_condition(n: int, name: str, true: bool) -> Hit:
    return ("always-true", n, f"always {str(true).lower()}: `{name}` cannot equal both values at once",
            f"join the two comparisons with `{'and' if true else 'or'}`" + (" (`&&`)" if true else " (`||`)"))


def python_conditions(names: Python, added) -> Iterator[Hit]:
    for node in names.nodes:
        if isinstance(node, ast.BoolOp) and node.lineno in added:
            want = ast.NotEq if isinstance(node.op, ast.Or) else ast.Eq
            seen: dict[str, str] = {}
            for c in node.values:
                if isinstance(c, ast.Compare) and len(c.ops) == 1 and isinstance(c.ops[0], want) \
                        and isinstance(c.comparators[0], ast.Constant) and not isinstance(c.left, ast.Call):
                    left, right = ast.dump(c.left), repr(c.comparators[0].value)
                    if seen.setdefault(left, right) != right:
                        yield constant_condition(node.lineno, ast.unparse(c.left), want is ast.NotEq)
                        break
        elif isinstance(node, (ast.If, ast.While)) and isinstance(node.test, ast.BoolOp) and isinstance(node.test.op, ast.Or) \
                and node.lineno in added and isinstance(node.test.values[0], ast.Compare):
            loose = [v for v in node.test.values[1:] if isinstance(v, ast.Constant) and isinstance(v.value, str) and v.value]
            if loose:
                yield ("always-true", node.lineno, f"always true: `or {ast.unparse(loose[0])}` is not compared with anything",
                       "repeat the comparison, or use `in (...)`")


ARRAY = re.compile(r"(?<![\w$])(?:const|let)\s+([\w$]+)\s*=\s*")
MAKES_ARRAY = re.compile(r"(?:\.(?:filter|split)|^\s*Object\.(?:keys|values|entries))\($")


def ends_as_array(code: str, start: int) -> bool:
    """Whether the expression at `start` ends with a call that always gives an array."""
    i, last = start, ""
    while i < len(code):
        c = code[i]
        if c in "([{":
            last = code[start:i + 1]
            i = closing(code, i)
            continue
        if c in ";?|&,)]}":
            return c == ";" and bool(MAKES_ARRAY.search(re.sub(r"[^.(]*$", "", last) or last)) and not code[:i].endswith("]")
        if c == "\n" and not re.match(r"\s*[.?:|&)]", code[i:i + 200]) and code[start:i].strip():
            return bool(MAKES_ARRAY.search(last)) and code[start:i].rstrip().endswith(")")
        last = last if c.isspace() else "" if c != "." and last and code[i - 1] in ")]" else last
        i += 1
    return False


def js_arrays(code: str, added) -> Iterator[Hit]:
    for m in ARRAY.finditer(code):
        name = re.escape(m[1])
        tests = list(re.finditer(rf"\bif\s*\(\s*!?\s*{name}\s*\)|(?<![\w$.]){name}\s*\?(?![.?:])", code[m.end():]))
        if not tests or len(re.findall(rf"(?:const|let|var|function)\s+{name}\b|\b{name}\s*(?::[^=;(){{}}\n]*)?=(?![=>])", code)) > 1:
            continue
        if not ends_as_array(code, m.end()):
            continue
        for t in tests:
            if (n := line_at(code, m.end() + t.start())) in added:
                yield ("always-true", n, f"`{m[1]}` is an array, and an empty array counts as true too",
                       f"test `{m[1]}.length`")


# --------------------------------------------------------------------------- assertions that prove nothing

SAME_TWICE = re.compile(r"determin|idempot|same|stable|cache|memo|consist|repeat|equal|hash|singleton|reproduc|twice|identical|"
                        r"unique|random|differ|seed|pure|again|reuse|shared|return.*instance", re.I)


def assertions(names: Python, added) -> Iterator[Hit]:
    for fn in tests_of(names, added):
        made = {}
        for n in own_nodes(fn):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                name = n.targets[0].id
                made[name] = None if name in made else n.value
            if isinstance(n, (ast.With, ast.AsyncWith)):
                yield from inside_raises(n, added)
        if SAME_TWICE.search(fn.name + (ast.get_docstring(fn) or "")):
            continue
        for n in own_nodes(fn):
            if isinstance(n, ast.Assert) and isinstance(n.test, ast.Compare) and isinstance(n.test.ops[0], ast.Eq) \
                    and len(n.test.ops) == 1 and touched(n, added):
                sides = [made.get(s.id) or s if isinstance(s, ast.Name) else s for s in (n.test.left, n.test.comparators[0])]
                # Something that ran in between may have changed what the call gives: then this is a real check.
                between = any(isinstance(x, (ast.Expr, ast.With, ast.For, ast.Delete)) and min(y.lineno for y in sides) < x.lineno < n.lineno
                              for x in own_nodes(fn))
                if all(isinstance(s, ast.Call) and s.args for s in sides) and ast.dump(sides[0]) == ast.dump(sides[1]) and not between:
                    yield ("never-asserted", n.lineno, f"compares `{ast.unparse(sides[0])[:60]}` with itself, so any result passes",
                           "write the expected value out")


def inside_raises(n: ast.With | ast.AsyncWith, added) -> Iterator[Hit]:
    for item in n.items:
        if not isinstance(item.context_expr, ast.Call) or not isinstance(item.optional_vars, ast.Name) \
                or not re.search(r"(?:^|\.)(?:raises|assertRaises(?:Regex)?)$", dotted(item.context_expr.func)):
            continue
        for s in n.body[1:]:
            if s.lineno in added and any(isinstance(x, ast.Name) and x.id == item.optional_vars.id for x in ast.walk(s)):
                yield ("never-asserted", s.lineno, "never runs: the line above raises and leaves the `with` block",
                       "move it out of the `with` block")
                return


# --------------------------------------------------------------------------- values that change under the reader

READS_ALL = {"list", "tuple", "set", "frozenset", "sorted", "sum", "max", "min", "dict", "Counter", "len", "join", "extend"}
READS_SOME = {"next", "iter", "islice", "isinstance", "type", "any", "all", "zip", "id", "print", "repr", "str", "peekable",
              "tee", "chain", "callable", "send", "close", "takewhile", "enumerate", "wraps", "cast"}


def reads(stmt: ast.stmt, name: str) -> tuple[bool, bool]:
    """(some call or loop of the statement takes the generator, one certainly reads it to the end)"""
    some = whole = False
    for n in ast.walk(stmt):
        if isinstance(n, (ast.For, ast.comprehension)) and isinstance(n.iter, ast.Name) and n.iter.id == name:
            stops = isinstance(n, ast.For) and any(isinstance(x, (ast.Break, ast.Return)) for x in ast.walk(n))
            some, whole = some or not stops, whole or not stops
        elif isinstance(n, ast.Call) and any(isinstance(a, ast.Name) and a.id == name for a in n.args):
            f = n.func.attr if isinstance(n.func, ast.Attribute) else dotted(n.func)
            some, whole = some or f not in READS_SOME, whole or f in READS_ALL
    return some, whole


def spent_generators(names: Python, added) -> Iterator[Hit]:
    local = {f.name for f in names.tree.body if isinstance(f, ast.FunctionDef) and not f.decorator_list
             and any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in own_nodes(f))}
    for fn in names.functions:
        if not touched(fn, added):
            continue
        stores = [n.id for n in own_nodes(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)]
        for block in blocks(fn):
            for i, s in enumerate(block):
                if not (isinstance(s, ast.Assign) and isinstance(s.targets[0], ast.Name) and stores.count(s.targets[0].id) == 1):
                    continue
                name = s.targets[0].id
                if not (isinstance(s.value, ast.GeneratorExp) or isinstance(s.value, ast.Call) and dotted(s.value.func) in local):
                    continue
                spent = None
                for later in block[i + 1:]:
                    some, whole = reads(later, name)
                    if spent and whole and (later.lineno in added or spent in added):
                        yield ("spent-generator", later.lineno, f"`{name}` is a generator that line {spent} already read, so it is empty here",
                               f"make it a list: `{name} = list(...)`")
                        break
                    if some and not isinstance(later, (ast.If, ast.Return, ast.Raise)):
                        spent = spent or later.lineno


def blocks(fn: ast.AST) -> Iterator[list[ast.stmt]]:
    for node in (fn, *own_nodes(fn)):
        for field in ("body", "orelse", "finalbody"):
            if isinstance(block := getattr(node, field, None), list) and len(block) > 1:
                yield block


LEAVES = (ast.Return, ast.Raise, ast.Break)


def changed_in_loop(names: Python, added) -> Iterator[Hit]:
    for loop in names.nodes:
        if not isinstance(loop, ast.For):
            continue
        it = loop.iter
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Attribute) and it.func.attr in ("keys", "items", "values") and not it.args:
            it = it.func.value
        name = dotted(it)
        if not name:
            continue
        for block in [loop.body, *blocks(loop), *(b.body for b in ast.walk(loop) if isinstance(b, ast.If))]:
            if isinstance(block[-1], LEAVES):
                continue
            for s in block:
                gone = isinstance(s, ast.Expr) and isinstance(s.value, ast.Call) and isinstance(s.value.func, ast.Attribute) \
                    and s.value.func.attr in ("remove", "pop", "discard", "insert") and dotted(s.value.func.value) == name \
                    or isinstance(s, ast.Delete) and isinstance(s.targets[0], ast.Subscript) and dotted(s.targets[0].value) == name
                if gone and s.lineno in added:
                    yield ("changed-in-loop", s.lineno, f"changes `{name}` while the loop walks it, which skips items or raises",
                           f"loop over a copy: `for ... in list({ast.unparse(loop.iter)})`")
                    return


def unhandled_choices(names: Python, added) -> Iterator[Hit]:
    texts = [n.value for n in names.nodes if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    for call in names.nodes:
        if not isinstance(call, ast.Call) or not dotted(call.func).endswith(".add_argument") or not call.args:
            continue
        given = {k.arg: k.value for k in call.keywords}
        options = given.get("choices")
        if not isinstance(options, (ast.List, ast.Tuple)) or not touched(call, added) \
                or not all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in options.elts):
            continue
        flags = [a.value for a in call.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
        dest = (given["dest"].value if isinstance(given.get("dest"), ast.Constant)
                else next((f for f in flags if f.startswith("--")), flags[0] if flags else "").lstrip("-").replace("-", "_"))
        used = [n for n in names.nodes if isinstance(n, ast.Attribute) and n.attr == dest]
        compared = [n.left for n in names.nodes if isinstance(n, ast.Compare) and isinstance(n.ops[0], (ast.Eq, ast.NotEq))]
        if not used or any(not any(u is c for c in compared) for u in used):
            continue  # handed on: another place may look at it
        default = getattr(given.get("default"), "value", None)
        left = [e.value for e in options.elts if texts.count(e.value) == 1 and e.value != default]
        if left and len(left) < len(options.elts) - (default is None):
            yield ("unhandled-choice", call.lineno, f"offers `{left[0]}`, but no code looks for it, so it does what the default does",
                   f"handle `{left[0]}`, or take it out of the choices")


# --------------------------------------------------------------------------- documentation against code

DOWN = re.compile(r"\b(?:latest|newest|most recent|largest|highest|biggest|longest)(?: \w+)? first\b|\bdescending\b", re.I)
UP = re.compile(r"\b(?:earliest|oldest|smallest|lowest|shortest)(?: \w+)? first\b|\bascending\b", re.I)


def promises(names: Python, added) -> Iterator[Hit]:
    for fn in names.functions:
        doc = ast.get_docstring(fn) or ""
        if not doc or not touched(fn, added):
            continue
        calls = [n for n in own_nodes(fn) if isinstance(n, ast.Call)]
        sorts = [c for c in calls if dotted(c.func) == "sorted" or isinstance(c.func, ast.Attribute) and c.func.attr == "sort"]
        if len(sorts) == 1 and bool(DOWN.search(doc)) != bool(UP.search(doc)):
            body = ast.unparse(sorts[0])
            turned = any(k.arg == "reverse" and getattr(k.value, "value", True) for k in sorts[0].keywords)
            other = re.search(r"-\w|cmp_to_key|ORDER BY", body) or any(
                re.search(r"\breverse(?:d)?\b|\[::-1\]", ast.unparse(s)) and sorts[0] not in ast.walk(s) for s in fn.body[1:])
            if not other and turned != bool(DOWN.search(doc)):
                said = (DOWN.search(doc) or UP.search(doc))[0]
                yield ("doc-mismatch", sorts[0].lineno, f"the documentation says \"{said}\", but this sorts the other way round",
                       "add `reverse=True`" if not turned else "drop `reverse=True`, or correct the text")
        if re.search(r"\bround(?:ed|s)?\b.{0,20}\bnearest\b|\bto the nearest\b", doc, re.I):
            cuts = [c for c in calls if dotted(c.func) in ("int", "math.floor", "math.trunc")]
            if len(cuts) == 1 and not re.search(r"round|quantize|0?\.5\b|// ?2", ast.unparse(ast.Module(fn.body[1:], []))):
                yield ("doc-mismatch", cuts[0].lineno, f"the documentation says it rounds, but `{dotted(cuts[0].func)}` cuts the fraction off",
                       "use `round`")


ASIDE = re.compile(r"^(?:self|cls|_\w*|\w*(?:ttl|timeout|force|refresh|cache|log|logger|session|client|conn|connection|db|now|max_age|callback"
                   r"|loader|fetch\w*|compute\w*|factory|request|ctx|context|value|result|data|default|func|fn|verbose|debug))$", re.I)


def short_keys(names: Python, added) -> Iterator[Hit]:
    """A function that returns what a cache holds under a key, and computes it with a parameter the key leaves out."""
    for fn in names.functions:
        a = fn.args
        params = {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs) if not ASIDE.match(x.arg)}
        if len(params) < 2 or not touched(fn, added):
            continue
        nodes = list(own_nodes(fn))
        put = [n for n in nodes if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Subscript)
               and re.search(r"cache|memo", dotted(n.targets[0].value), re.I) and isinstance(n.targets[0].slice, ast.Name)]
        if len(put) != 1:
            continue
        key, where = put[0].targets[0].slice.id, dotted(put[0].targets[0].value)
        made = [n for n in nodes if isinstance(n, ast.Assign) and dotted(n.targets[0]) == key]
        if len(made) > 1 or not made and key not in params:
            continue
        # every name that went into the key, through the names made from the parameters
        source = {n.targets[0].id: n.value for n in nodes if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}
        inside, todo = set(), [key]
        while todo:
            name = todo.pop()
            if name not in inside:
                inside.add(name)
                todo += [x.id for x in ast.walk(source[name]) if isinstance(x, ast.Name)] if name in source else []
        looked_up = any(isinstance(n, ast.Call) and dotted(n.func) == f"{where}.get" for n in nodes) or any(
            isinstance(n, ast.Compare) and isinstance(n.ops[0], (ast.In, ast.NotIn)) and dotted(n.comparators[0]) == where for n in nodes)
        used = {x.id for n in nodes if isinstance(n, ast.Call) for x in ast.walk(n) if isinstance(x, ast.Name)}
        used -= {n.value.id for n in nodes if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}  # the object asked
        left = sorted(params & used - inside)
        held = {n.targets[0].id for n in nodes if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
                and where in ast.unparse(n.value)}
        gives = any(isinstance(n, ast.Return) and n.value and (where in ast.unparse(n.value) or held & {
            x.id for x in ast.walk(n.value) if isinstance(x, ast.Name)}) for n in nodes)
        if looked_up and gives and left:
            n = made[0].lineno if made else put[0].lineno
            yield ("key-too-short", n, f"the cache key leaves out `{left[0]}`, so a call with another `{left[0]}` gets the wrong value",
                   f"put `{left[0]}` into the key")


# --------------------------------------------------------------------------- JavaScript and TypeScript

BARE_SORT = re.compile(r"(?:\[\s*\.\.\.\s*([\w$]+)\s*\]|(?<![\w$.])([\w$]+)(?:\.slice\(\))?)\.(?:sort|toSorted)\(\s*\)")
RAW_MONTH = re.compile(r"(?:\bString\(\s*|\$\{\s*)[\w$.]+(?:\(\))?\.get(?:UTC)?Month\(\)\s*[)}]|\.get(?:UTC)?Month\(\)\s*\.toString\(")
FETCH = re.compile(r"(?<![\w$.])(?:globalThis\.|window\.)?fetch\(")
JS_ASYNC = re.compile(r"(?:\basync\s+function\s*\*?\s*([\w$]+)|\b(?:const|let)\s+([\w$]+)\s*=\s*async\b|^[ \t]*(?:(?:private|public|protected|static|override)\s+)*async\s+(#?[\w$]+)\s*(?:<[^()]*>)?\()", re.M)
JS_BODY = re.compile(r"(\basync\b[^;{}=]*?(?:=>\s*)?|=>\s*|\bfunction\b[^{;]*|^[ \t]+(?!if|for|while|switch|catch|else|do|try|with)[\w$#]+\([^;{}]*\)\s*(?::[^{;=]*)?)\{", re.M)
BARE_CALL = re.compile(r"^[ \t]*((?:this\.)?#?[\w$]+)\(", re.M)


def js_traps(js: Script, added) -> Iterator[Hit]:
    code = js.code
    for m in BARE_SORT.finditer(code):
        name = re.escape(m[1] or m[2])
        numbers = rf"(?<![\w$.]){name}\s*\??\s*:\s*(?:readonly\s+)?(?:number\[\]|(?:Readonly)?Array<number>)|\b(?:const|let)\s+{name}\s*=[^;\n]*\.map\((?:Number|parseFloat)\)"
        if re.search(numbers, code) and (n := line_at(code, m.start())) in added:
            yield ("text-sort", n, "sorts numbers as text, so 100 comes before 20", "use `.sort((a, b) => a - b)`")
    for m in RAW_MONTH.finditer(code):
        n = line_at(code, m.start())
        if n in added and not re.search(r"\[\s*$", code[:m.start()][-3:]):
            yield ("month-from-zero", n, "`getMonth()` starts at 0, so January is written as 0", "add 1 to it")
    if not re.search(r"['\"](?:node-fetch|cross-fetch|undici|ofetch)['\"]|\bfunction fetch\b|\bfetch\s*[=:,}]", js.quoted):
        for m in FETCH.finditer(code):
            call = code[m.start():closing(code, m.end() - 1)]
            if (o := re.search(r"[{,]\s*(timeout)\s*[:,}]", call)) and call.count("{", 0, o.start(1)) == call.count("}", 0, o.start(1)) + 1 \
                    and (n := line_at(code, m.start() + o.start(1))) in added:
                yield ("ignored-option", n, "`fetch` has no `timeout` and ignores it, so a request can hang for ever",
                       "pass `signal: AbortSignal.timeout(ms)`")


def floating_promises(code: str, added) -> Iterator[Hit]:
    """A bare call of an async function of this file, straight inside another async function."""
    defined = [m[1] or m[2] or m[3] for m in JS_ASYNC.finditer(code)]
    names = {n for n in defined if len(re.findall(rf"\bfunction\s+{re.escape(n)}\b|\b(?:const|let)\s+{re.escape(n)}\b", code)) < 2}
    if not names:
        return
    spans = [(m.end() - 1, closing(code, m.end() - 1), "async" in m[1] or re.search(r"\basync\b[^;{}]*$", code[max(0, m.start() - 200):m.start()]))
             for m in JS_BODY.finditer(code)]
    for m in BARE_CALL.finditer(code):
        own = m[1].removeprefix("this.")
        n = line_at(code, m.start(1))
        if own not in names or n not in added or re.search(r"(?:=>|[=(,&|?:]|\breturn|\bawait)\s*$", code[max(0, m.start() - 80):m.start()]):
            continue
        rest = code[closing(code, m.end() - 1):][:60]
        around = [s for s in spans if s[0] < m.start() < s[1]]
        if around and max(around)[2] and re.match(r"\s*;|[ \t]*\n(?!\s*[.?&|])", rest):
            yield ("missing-await", n, f"`{m[1]}` is async, and nothing waits for it or sees its error",
                   "add `await`, or write `void` and handle the error if it should run beside this")


# --------------------------------------------------------------------------- shell

SH_SET = re.compile(r"(?:^|[;&|({]|\bdo\b|\bthen\b|\belse\b)\s*(?:\(\(\s*([a-zA-Z_]\w*)\s*(?:\+\+|--|[-+*/]?=)|(?:let\s+[\"']?)?([a-zA-Z_]\w*)(?:\+?=|\+\+))")


def shell_reads(text: str, name: str) -> bool:
    return bool(re.search(rf"\$\{{?[#!]?{name}\b|\(\([^)]*(?<!\$)\b{name}\b(?!\s*=[^=])|\[\[[^\]]*-\w+\s+{name}\b", text))


def shell_traps(lines: list[str], added) -> Iterator[Hit]:
    text = "\n".join(re.sub(r"(?:^|(?<=\s))#.*", "", x) for x in lines)
    rows = text.split("\n")
    if "lastpipe" not in text and "zsh" not in (lines[0] if lines else ""):
        for i, row in enumerate(rows):
            if not re.search(r"\|\s*(?:\\\s*)?while\b", row):
                continue
            depth, end = 0, None
            for k in range(i, len(rows)):
                depth += len(re.findall(r"(?:^|[;\s])do(?=\s|$)", rows[k])) - len(re.findall(r"(?:^|[;\s])done(?=[\s;|)&<>]|$)", rows[k]))
                if depth <= 0 and re.search(r"(?:^|[;\s])done\b", rows[k]):
                    end = k
                    break
            if end is None or end == i:
                continue
            for k in range(i + 1, end):
                for m in SH_SET.finditer(rows[k]):
                    name = m[1] or m[2]
                    before, after = "\n".join(rows[:i]), "\n".join(rows[end + 1:])
                    if k + 1 in added and re.search(rf"\b{name}=", before) and shell_reads(after, name) \
                            and not re.match(rf"\s*(?:local\s+)?{name}=", after):
                        yield ("lost-in-subshell", k + 1, f"`{name}` is set inside a loop behind a pipe, so the value is lost after `done`",
                               "feed the loop with `done < <(command)` instead of a pipe")
                        break
    if not lines or not lines[0].startswith("#!") or re.search(r"\b(?:eval|envsubst|source|export -f|set -a|(?:python[\d.]*|node|ruby|perl)\s+-[ce])\b|<<|^\s*\.\s", text, re.M):
        return
    for i, row in enumerate(rows):
        m = re.match(r"\s*(?:local\s+|readonly\s+)?([a-z][a-z0-9_]*)=", row)
        if m and i + 1 in added and not re.search(rf"^\s*{m[1]}=\S*\s+[\w./$]", row) and "\\" not in row[-1:]:
            others = re.sub(rf"(?m)^\s*(?:local\s+|readonly\s+)?{m[1]}=", "", text)
            if not re.search(rf"(?<![\w-]){m[1]}\b(?!=)", others):
                yield ("unread-variable", i + 1, f"`{m[1]}` is set, and nothing in this script reads it",
                       "use it where the value belongs, or delete it")


# --------------------------------------------------------------------------- entry

def trap_checks(lang: str, added, lines: list[str], is_test: bool, names: Python | None = None,
                js: Script | None = None) -> list[Hit]:
    """`names` and `js` are the file as `defect_checks` already read it."""
    out: list[Hit] = []
    if names is not None:
        out += python_units(names, added)
        out += python_conditions(names, added)
        out += spent_generators(names, added)
        out += changed_in_loop(names, added)
        out += unhandled_choices(names, added)
        out += promises(names, added)
        out += short_keys(names, added)
        if is_test:
            out += assertions(names, added)
    elif js is not None and lang in JS:
        out += text_units(js.code, added)
        out += js_timers(js.code, added)
        out += text_conditions(js.quoted, added)
        out += js_arrays(js.code, added)
        out += js_traps(js, added)
        if not is_test:
            out += floating_promises(js.code, added)
    elif lang == "go":
        code = re.sub(r"(?m)//.*$", "", "\n".join(lines))
        out += text_units(code, added)
        out += go_units(code, added)
        out += text_conditions(code, added)
    elif lang == "bash":
        out += shell_traps(lines, added)
    return out
