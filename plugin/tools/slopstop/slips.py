"""Advice about library and language slips that no compiler reports. Standard library, no model, no project code run.

`slip_checks` returns (rule, line, message, hint) for one file, like `defects.defect_checks`; every one is advisory:

  discarded-result   a string or array method gives a new value, and the line drops it
  not-a-tuple        `x in ("admin")` looks for letters in one text
  lost-path          joining a path that starts with `/` drops everything before it
  wrong-date-format  minutes where the month belongs, or a pattern of another language
  value-in-sql       a value is written into the text of a query
  unread-option      a parameter such as `dry_run` or `limit` that the function never reads
  never-asserted     a test whose only assertions sit in the `catch`, or an `expect` that checks nothing
  async-callback     `.filter(async ...)` tests a promise, which is always true
  unawaited-list     the promises of `map(async ...)` are used as if they were the values
  unchanged-state    React gets the same array back, so it does not draw again
  guessable-secret   a token or password made with a random generator that can be predicted
  unread-error       Go: the error of a call that can fail is dropped
  shadowed-variable  Go: `:=` in an inner block leaves the outer variable empty
  defer-in-loop      Go: files stay open until the function ends
  late-wait          Go: `wg.Add` inside the goroutine it counts
  blocking-sleep     Rust: `thread::sleep` in an async function holds up its thread
  lost-exit-code     shell: a pipe or `local` hides that the command failed
  half-await         a call is awaited in one place of a file and dropped in another (Python)
  open-pattern       input is refused with a pattern that only looks at its start
  extra-page         a page count with one page too many when the last page is full
  whole-number       a share is divided to a whole number before it is multiplied by 100
  unlocked-map       Go: goroutines write to one map without a lock
  timer-not-cleared  a class forgets its interval without stopping it
"""
from __future__ import annotations

import ast
import re
from collections.abc import Iterator

from defects import JS, Hit, Python, Script, closing, dotted, line_at, own_nodes, tests_of, touched

SQL = re.compile(r"\b(?:select\b.+?\bfrom|insert\s+into|update\b.+?\bset|delete\s+from)\b", re.I | re.S)
VALUE_NEXT = re.compile(r"(?:[=<>]|\blike|\bvalues\s*\(|\bin\s*\()\s*['\"%]*$|'%?$", re.I)


# --------------------------------------------------------------------------- Python

NEW_TEXT = {"strip", "lstrip", "rstrip", "upper", "lower", "capitalize", "casefold", "removeprefix", "removesuffix", "zfill"}


def python_slips(names: Python, added, lines: list[str]) -> Iterator[Hit]:
    patterns = {n.targets[0].id: n.value.args[0].value for n in names.nodes if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
                and isinstance(n.value, ast.Call) and dotted(n.value.func) == "re.compile" and n.value.args
                and isinstance(n.value.args[0], ast.Constant) and isinstance(n.value.args[0].value, str)}
    awaited = {ast.unparse(n.value.func) for n in names.nodes if isinstance(n, ast.Await) and isinstance(n.value, ast.Call)
               and isinstance(n.value.func, ast.Attribute)}
    for n in names.nodes:
        if getattr(n, "lineno", None) not in added:
            continue
        if isinstance(n, ast.If) and isinstance(n.body[-1], ast.Raise):
            yield from open_patterns(n, patterns)
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call):
            f, call = n.value.func, n.value
            pure = isinstance(f, ast.Attribute) and (f.attr in NEW_TEXT and not call.keywords and len(call.args) < 2
                                                     or f.attr == "replace" and len(call.args) == 2 and not call.keywords)
            pattern = isinstance(f, ast.Attribute) and f.attr == "sub" and dotted(f.value) in patterns
            if ast.unparse(f) in awaited:
                yield ("half-await", n.lineno, f"`{ast.unparse(f)}` is awaited elsewhere in this file, but not here, so this call may never run", "add `await`")
            elif pure and dotted(f.value) != "os" or pattern or dotted(f) in ("re.sub", "sorted", "os.path.join"):
                yield ("discarded-result", n.lineno, f"`{ast.unparse(f)}` gives back a new value, and this line drops it", "assign the result")
        elif isinstance(n, ast.Compare) and isinstance(n.ops[0], (ast.In, ast.NotIn)):
            c = n.comparators[0]
            if isinstance(c, ast.Constant) and isinstance(c.value, str) and len(c.value) > 1 and c.lineno == c.end_lineno:
                row = lines[c.lineno - 1].encode()
                if row[:c.col_offset].rstrip().endswith((b"in (", b"in(")) and row[c.end_col_offset:].lstrip().startswith(b")"):
                    yield ("not-a-tuple", c.lineno, f"`({c.value!r})` is a text, not a tuple, so any part of it matches",
                           f"add the comma: `({c.value!r},)`")
        elif isinstance(n, ast.Call) and re.search(r"(?:^|\.)(?:path\.join|joinpath)$", dotted(n.func)):
            for a in n.args[1:] if dotted(n.func).endswith("path.join") else n.args:
                if starts_at_root(a):
                    yield lost_path(a.lineno, a.value)
        elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div) and starts_at_root(n.right):
            yield lost_path(n.lineno, n.right.value)
        elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.Mult) and isinstance(n.left, ast.BinOp) and isinstance(n.left.op, ast.FloorDiv) \
                and getattr(n.right, "value", None) == 100 and not isinstance(n.left.right, ast.Constant):
            yield whole_number(n.lineno, ast.unparse(n.left))
        elif isinstance(n, ast.Assign) and PAGES.search(dotted(n.targets[0])) and isinstance(n.value, ast.BinOp) and isinstance(n.value.op, ast.Add) \
                and isinstance(n.value.left, ast.BinOp) and isinstance(n.value.left.op, ast.FloorDiv) and getattr(n.value.right, "value", None) == 1 \
                and not re.search(r"- ?1\b", ast.unparse(n.value.left)):
            yield extra_page(n.lineno, "divide with `math.ceil`")
        elif isinstance(n, ast.JoinedStr):
            before = ""
            whole = "".join(str(v.value) if isinstance(v, ast.Constant) else " ? " for v in n.values)
            if not SQL.match(whole.strip()):
                continue
            for v in n.values:
                if isinstance(v, ast.Constant):
                    before += str(v.value)
                    continue
                name = ast.unparse(v.value)
                if VALUE_NEXT.search(before) and not is_marker(name):
                    yield value_in_sql(v.lineno if v.lineno in added else n.lineno, name)
                    break
                before += " ? "


def open_patterns(n: ast.If, patterns: dict[str, str]) -> Iterator[Hit]:
    for t in n.test.values if isinstance(n.test, ast.BoolOp) and isinstance(n.test.op, ast.Or) else [n.test]:
        if not isinstance(t, ast.UnaryOp) or not isinstance(t.op, ast.Not) or not isinstance(t.operand, ast.Call):
            continue
        f, a = dotted(t.operand.func), t.operand.args
        shape = patterns.get(f.removesuffix(".match")) if f.endswith(".match") and f != "re.match" else \
            a[0].value if f == "re.match" and isinstance(a[0], ast.Constant) else None
        if isinstance(shape, str) and re.search(r"(?:\]|\\w|\\d|\))(?:[+*?]|\{\d*,?\d*\})\)?$", shape):
            yield ("open-pattern", n.lineno, "`match` only looks at the start, so anything may follow a valid beginning", "use `fullmatch`")


PAGES = re.compile(r"(?:^|_)(?:pages|page_?count|pagecount|last_?page|lastpage)$", re.I)


def extra_page(n: int, hint: str) -> Hit:
    return "extra-page", n, "counts one page too many when the last page is exactly full", hint


def whole_number(n: int, share: str) -> Hit:
    return ("whole-number", n, f"`{share}` is cut to a whole number first, so this is 0 for any share under 1", "multiply by 100 before you divide")


def starts_at_root(a: ast.AST) -> bool:
    return isinstance(a, ast.Constant) and isinstance(a.value, str) and bool(re.match(r"/\w", a.value))


def lost_path(n: int, part: str) -> Hit:
    return "lost-path", n, f"`{part}` starts with `/`, so everything before it is dropped", f"write `{part.lstrip('/')}`"


def is_marker(name: str) -> bool:
    """`?` lists, table names and constants are not values from outside."""
    return bool(re.search(r"place|param|marks|binds|join\(|table|schema|\bcol(?:umn)?s?\b|column|field|\bph\b|escape|quote|literal|ident|int\(|float\(", name, re.I)) \
        or name.rsplit(".", 1)[-1].isupper()


def value_in_sql(n: int, name: str) -> Hit:
    return ("value-in-sql", n, f"`{name}` is written into the query text, so a quote in it changes the query",
            "pass it as a parameter")


OPTION = re.compile(r"^(?:dry_run|limit|offset|page|page_size|per_page|strict|overwrite|recursive|case_sensitive|timeout(?:_\w+)?|retries"
                    r"|max_\w+|min_\w+|include_\w+|exclude_\w+|skip_\w+|only_\w+|since|until|start_date|end_date|sort_by|order_by|encoding|reverse)$")


def unread_options(names: Python, added) -> Iterator[Hit]:
    inherits = {id(m) for c in names.nodes if isinstance(c, ast.ClassDef) and (c.bases or c.decorator_list) for m in c.body}
    for fn in names.functions:
        a = fn.args
        given = [x for x in (*a.posonlyargs, *a.args, *a.kwonlyargs) if OPTION.match(x.arg) and x.lineno in added]
        real = [s for s in fn.body if not isinstance(s, (ast.Pass, ast.Raise)) and not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
        if not given or len(real) < 2 or fn.decorator_list or id(fn) in inherits:
            continue
        used = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
        if "locals" in used:
            continue
        for x in given:
            if x.arg not in used:
                yield ("unread-option", x.lineno, f"`{fn.name}` takes `{x.arg}` and never reads it, so passing it changes nothing",
                       "use it, or drop it")


def python_catch_only(names: Python, added) -> Iterator[Hit]:
    for fn in tests_of(names, added):
        body = [s for s in fn.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
        if not body or not isinstance(body[-1], ast.Try) or body[-1].orelse or body[-1].finalbody:
            continue
        t = body[-1]
        checks = lambda part: any(isinstance(n, (ast.Assert, ast.Raise)) or isinstance(n, ast.Call) and re.search(
            r"assert|fail|raises|verify|check|expect", dotted(n.func), re.I) for s in part for n in ast.walk(s))
        inside = [s for h in t.handlers for s in h.body]
        if checks(inside) and not checks(body[:-1]) and not checks(t.body) and t.handlers[0].lineno in added:
            yield only_in_catch(t.handlers[0].lineno, "with pytest.raises(...)")


def only_in_catch(n: int, better: str) -> Hit:
    return "never-asserted", n, "every assertion is in the error branch, so the test passes when nothing fails", f"use `{better}`"


SECRET = re.compile(r"(?<![a-z])(?:token|secret|password|passwd|otp|api_?key|nonce|salt|session_?id|reset_?code|verification_?code|invite_?code)s?(?![a-z])", re.I)


def words(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)


def python_secrets(names: Python, added) -> Iterator[Hit]:
    for fn in names.functions:
        if not touched(fn, added):
            continue
        for n in own_nodes(fn):
            if isinstance(n, ast.Call) and n.lineno in added and re.match(
                    r"random\.(?:choices?|randint|randrange|random|getrandbits|sample)$", dotted(n.func)):
                target = next((dotted(s.targets[0]) for s in own_nodes(fn) if isinstance(s, ast.Assign) and n in ast.walk(s)), "")
                if SECRET.search(words(target)) or re.match(r"_?(?:generate|create|make|new|random|build)_", fn.name) and SECRET.search(fn.name):
                    yield secret(n.lineno, dotted(n.func), "use the `secrets` module")
                    break


def secret(n: int, call: str, hint: str) -> Hit:
    return "guessable-secret", n, f"`{call}` can be predicted, so this secret can be guessed", hint


# --------------------------------------------------------------------------- date patterns, any language

PY_DATE = re.compile(r"%[YymdB][-/. ]%M[-/. ]%[dYy]|%[Yy][-/.]%M\b|%d[-/.]%M\b|%H:%m\b")
JS_DATE = re.compile(r"[Yy]{4}[-/.]mm[-/.][Dd]{2}|[Dd]{2}[-/.]mm[-/.][Yy]{4}|HH:MM(?!\w)")


def date_patterns(lang: str, rows: dict[int, str]) -> Iterator[Hit]:
    for n, row in rows.items():
        if lang == "python" and (m := PY_DATE.search(row)):
            yield ("wrong-date-format", n, f"in `{m[0]}` the month and the minutes are mixed up", "`%m` is the month, `%M` the minutes")
        elif lang in JS and (m := re.search(r"(?:format|parse|dayjs|moment|DateTime)\w*\([^)\n]*(['\"])([^'\"\n]*)\1", row)) and (d := JS_DATE.search(m[2])):
            yield ("wrong-date-format", n, f"in `{d[0]}` the month and the minutes are mixed up", "`MM` is the month, `mm` the minutes")
        elif lang == "go" and (m := re.search(r"(?:\.Format|time\.Parse)\(\s*\"([^\"]*)\"", row)) and re.search(r"[Yy]{4}|%Y|2006-02-01|01-02-2006 03:04\"?$|HH:mm", m[1]):
            yield ("wrong-date-format", n, f"Go reads `{m[1]}` as text, not as a pattern", "write the pattern as the date `2006-01-02 15:04:05`")


# --------------------------------------------------------------------------- JavaScript and TypeScript

JS_DROPS = re.compile(r"^[ \t]*((?!return\b|await\b|yield\b|new\b)[\w$]+(?:\.[\w$]+)*)\.(concat|slice|trim|trimStart|trimEnd|toUpperCase|toLowerCase|padStart|padEnd"
                      r"|replaceAll|toSorted|toReversed|filter)\(", re.M)
ASYNC_TEST = re.compile(r"\.(filter|some|every|find|findIndex)\(\s*async\b")
ASYNC_MAP = re.compile(r"\bconst\s+([\w$]+)\s*=\s*(?!await\b)[\w$.]+\.map\(\s*async\b")
STATE = re.compile(r"\bconst\s*\[\s*([\w$]+)\s*,\s*(set[\w$]+)\s*\]\s*=\s*(?:React\.)?useState\b")
JS_OPTION = re.compile(r"^(?:options|opts|signal|limit|offset|page|pageSize|dryRun|timeout(?:Ms)?|retries|strict|overwrite|recursive"
                       r"|(?:max|min|include|exclude|skip|only)[A-Z]\w*|since|until|startDate|endDate|sortBy|orderBy)$")
JS_TEST = re.compile(r"(?<![\w$.])(?:it|test)(?:\.only)?\(")
WEAK_RANDOM = re.compile(r"\bMath\.random\(\)")


def js_slips(js: Script, added, is_test: bool) -> Iterator[Hit]:
    code = js.code
    for m in JS_DROPS.finditer(code):
        end = closing(code, m.end() - 1)
        opened = re.search(r"(?:^|[;{}])\s*$", code[:m.start()])
        if opened and re.match(r"[ \t]*;", code[end:]) and (n := line_at(code, m.start(1))) in added:
            yield ("discarded-result", n, f"`{m[1]}.{m[2]}` gives back a new value, and this line drops it", "assign the result")
    for m in ASYNC_TEST.finditer(code):
        if (n := line_at(code, m.start())) in added:
            yield ("async-callback", n, f"an async callback gives `{m[1]}` a promise, which always counts as true",
                   "wait for the answers first with `Promise.all`, then test them")
    for m in ASYNC_MAP.finditer(code):
        name, rest = re.escape(m[1]), code[closing(code, code.index("(", m.end() - 12)):]
        rest = rest[:next((x.start() for x in re.finditer(r"^\}", rest, re.M)), len(rest))]
        read = re.search(rf"(?<![\w$.]){name}\s*\.(?:filter|map|reduce|forEach|find|some|join|sort)\(|\bof\s+{name}\)\s*\{{(?!\s*await)", rest)
        if read and not re.search(rf"Promise\s*\.\w+\([^)]*\b{name}\b|await\s+{name}\b|for\s+await", rest) and not re.search(r"\bawait\b", rest[read.end():read.end() + 80]):
            if (n := line_at(code, m.start())) in added:
                yield ("unawaited-list", n, f"`{m[1]}` is a list of promises, but the code below reads it as values",
                       "write `await Promise.all(...)` around the `map`")
    for m in STATE.finditer(code):
        name = re.escape(m[1])
        for put in re.finditer(rf"(?<![\w$.]){re.escape(m[2])}\(\s*{name}\s*\)", code):
            before = code[max(0, put.start() - 600):put.start()]
            change = re.search(rf"(?<![\w$.]){name}(?:\.(?:push|splice|sort|reverse|unshift|pop|shift)\(|\[[^\]\n]+\]\s*=(?!=)|\.[\w$]+\s*=(?!=))(?!.*(?:const|let)\s+{name}\b)", before, re.S)
            if change and (n := line_at(code, put.start())) in added:
                yield ("unchanged-state", n, f"`{m[1]}` is still the same object, so React does not draw the change",
                       f"pass a copy: `{m[2]}([...{m[1]}, item])`")
    if is_test:
        yield from js_catch_only(js, added)
        for m in re.finditer(r"(?<![\w$.])expect\(", code):
            end = closing(code, m.end() - 1)
            if (n := line_at(code, m.start())) in added and re.match(r"[ \t]*;|(?:\.not)?\.to[A-Z]\w*[ \t]*;", code[end:]) and re.search(r"[;{}]\s*$", code[:m.start()]):
                yield "never-asserted", n, "this `expect` checks nothing: no matcher is called", "call one, such as `.toBe(...)`"
        return
    for m in WEAK_RANDOM.finditer(code):
        n = line_at(code, m.start())
        line = code.splitlines()[n - 1]
        around = re.findall(r"\bfunction\s+([\w$]+)|\bconst\s+([\w$]+)\s*=\s*(?:async\s*)?\([^)]*\)[^=\n]*=>", code[code.rfind("\n}", 0, m.start()) + 1:m.start()])
        target = re.match(r"\s*(?:(?:const|let|var)\s+)?([\w$.]+)\s*(?::[^=]*)?=", line)
        fn = next(iter(filter(None, around[-1])), "") if around else ""
        if n in added and (target and SECRET.search(words(target[1])) or re.match(r"generate|create|make|new", fn) and SECRET.search(words(fn))):
            yield secret(n, "Math.random", "use `crypto.randomUUID()` or `crypto.getRandomValues`")
    for m in re.finditer(r"\.(?:query|execute|raw|\$queryRawUnsafe|\$executeRawUnsafe|prepare|all|get|run)(?:<[^>\n]*>)?\(\s*`([^`]*)`", js.text):
        if js.code[m.start()] != "." or not SQL.match(m[1].strip()):
            continue
        for v in re.finditer(r"\$\{([^}]*)\}", m[1]):
            if VALUE_NEXT.search(m[1][:v.start()]) and not is_marker(v[1]) and (n := line_at(js.text, m.start(1) + v.start())) in added:
                yield value_in_sql(n, v[1].strip())
                break
    now = "|".join([r"Date\.now\(\)", *(rf"\b{re.escape(m[1])}\b" for m in re.finditer(r"\bconst\s+([\w$]+)\s*=\s*Date\.now\(\)\s*;", code))])
    for m in re.finditer(rf"(?:{now})\s*(?:<=?|>=?|-)\s*(?:[\w$.?!]*\.)?exp\b(?!\s*\*)|(?<![\w$])(?:[\w$.?!]*\.)?exp\s*(?:<=?|>=?|-)\s*(?:{now})(?!\s*[/+])", code):
        if (n := line_at(code, m.start())) in added:
            yield ("unit-mismatch", n, "`exp` of a token holds seconds, but `Date.now()` gives milliseconds", "compare with `Date.now() / 1000`")


    for m in re.finditer(r"\b(?:const|let)\s+([\w$]+)\s*=\s*Math\.floor\([^;\n]*/[^;\n]*\)\s*\+\s*1\s*;", code):
        if PAGES.search(m[1]) and not re.search(r"-\s*1\s*\)", m[0]) and (n := line_at(code, m.start())) in added:
            yield extra_page(n, "use `Math.ceil`")
    if not re.search(r"\bclear(?:Interval|Timeout)\b", code):
        for m in re.finditer(r"\bthis\.(#?[\w$]+)\s*=\s*setInterval\(", code):
            if re.search(rf"\bthis\.{re.escape(m[1])}\s*=\s*(?:undefined|null)\b", code) and (n := line_at(code, m.start())) in added:
                yield ("timer-not-cleared", n, f"nothing stops this interval: setting `this.{m[1]}` to nothing leaves it running",
                       f"call `clearInterval(this.{m[1]})` first")
    for m in re.finditer(r"\bfunction\s+([\w$]+)\s*\(", code):
        end = closing(code, m.end() - 1)
        start = re.match(r"(?:\s*:[^={;]*?)?\s*\{", code[end:])
        if not start:
            continue
        body = code[end + start.end():closing(code, end + start.end() - 1)]
        for a in re.finditer(r"[(,]\s*(\w+)\s*\??(?=\s*[:=,)])", code[m.end() - 1:end]):
            if (JS_OPTION.match(a[1]) and body.count(";") > 1 and not re.search(rf"\b(?:{a[1]}|arguments)\b", body)
                    and (n := line_at(code, m.end() - 1 + a.start(1))) in added):
                yield ("unread-option", n, f"`{m[1]}` takes `{a[1]}` and never reads it, so passing it changes nothing", "use it, or drop it")


def js_catch_only(js: Script, added) -> Iterator[Hit]:
    code = js.code
    for m in JS_TEST.finditer(code):
        body = code[m.start():closing(code, m.end() - 1)]
        for c in re.finditer(r"\bcatch\s*(?:\([^)]*\))?\s*\{", body):
            end = closing(body, c.end() - 1)
            inside, outside = body[c.end():end], body[:c.start()] + body[end:]
            n = line_at(code, m.start() + c.start())
            if re.search(r"\bexpect\(|\bassert\b", inside) and not re.search(r"expect|assert|\bfail\b|\bthrow\b|\bdone\b", outside, re.I) and n in added:
                yield only_in_catch(n, "await expect(...).rejects.toThrow(...)")


# --------------------------------------------------------------------------- Go, Rust, shell

GO_BARE = re.compile(r"^[ \t]*(json\.Unmarshal|xml\.Unmarshal|yaml\.Unmarshal|os\.(?:WriteFile|MkdirAll|Mkdir|Rename|Chmod)|io\.Copy|[\w.]+\.(?:Scan|Decode))\(", re.M)


def alone(code: str, body: str) -> bool:
    """A channel with room for one lets one goroutine in at a time."""
    return any(re.search(rf"\b{c}\s*:?=\s*make\(\s*chan\b[^,()]*,\s*1\s*\)", code) for c in re.findall(r"\b(\w+)\s*<-|<-\s*(\w+)", body) for c in c if c)


def go_slips(code: str, added, is_test: bool) -> Iterator[Hit]:
    if not is_test:
        for m in GO_BARE.finditer(code):
            if (n := line_at(code, m.start(1))) in added and re.match(r"[ \t]*(?:\n|$)", code[closing(code, m.end() - 1):]) \
                    and not re.search(r"[=,(]\s*$", code[:m.start()][-80:]) and not re.search(r"(?i)scanner|wg|\bsc\.", m[1]):
                yield ("unread-error", n, f"`{m[1]}` can fail, and its error is dropped", f"write `if err := {m[1]}(...); err != nil`")
    for m in re.finditer(r"\bgo\s+func\([^)]*\)\s*\{", code):
        body = code[m.start():closing(code, m.end() - 1)]
        if (a := re.search(r"\b(\w+)\.Add\(1\)", body)) and f"{a[1]}.Done()" in body and (n := line_at(code, m.start() + a.start())) in added:
            yield "late-wait", n, f"`{a[1]}.Wait` can finish before this goroutine counts itself", f"call `{a[1]}.Add(1)` before `go`"
        looped = re.search(r"\bfor\b[^\n]*\{(?:\{\}|[^{}])*$", code[max(0, m.start() - 400):m.start()])
        for w in re.finditer(r"^[ \t]*(\w+)\[[^\]\n]+\]\s*[-+]?=(?!=)", body, re.M):
            shared = re.search(rf"\b{w[1]}\s*:?=\s*(?:make\(\s*map\[|map\[)", code[:m.start()])
            if looped and shared and not re.search(r"Lock\(\)", body) and not alone(code, body) and (n := line_at(code, m.start() + w.start(1))) in added:
                yield "unlocked-map", n, f"several goroutines write to the map `{w[1]}` at once, which can crash the program", "hold a `sync.Mutex` around the write"
                break
    for m in re.finditer(r"^[ \t]*for\b[^\n]*\{(?=[ \t]*$)", code, re.M):
        body = code[m.end() - 1:closing(code, m.end() - 1)]
        d = re.search(r"^[ \t]*defer\s+(\w+(?:\.\w+)*)\.Close\(\)", body, re.M)
        if d and not re.search(r"\bfunc\b", body[:d.start()]) and (n := line_at(code, m.end() - 1 + d.start(1))) in added:
            yield ("defer-in-loop", n, f"`{d[1]}` stays open until the function ends, once per turn of the loop",
                   "close it in the loop, or move the body into its own function")
    for m in re.finditer(r"^([ \t]+)var\s+(\w+)\s+[\w.*\[\]]+[ \t]*$", code, re.M):
        rest = code[m.end():]
        end = re.search(rf"^{m[1][:-1]}\}}", rest, re.M)
        rest = rest[:end.start()] if end else rest
        name = m[2]
        hidden = re.search(rf"^{m[1]}[ \t]+(?:\w+,\s*)?{name}(?:,\s*\w+)?\s*:=", rest, re.M)
        if hidden and name != "err" and not re.search(rf"&{name}\b|(?<![\w.]){name}(?:,\s*\w+)*\s*[-+]?=[^=]|,\s*{name}\s*=[^=]|\b{name}\.(?:Write|Lock|Add|Set|Unmarshal|Decode)\w*\(|{name}\+\+", rest) \
                and re.search(rf"^{m[1]}(?!\s)[^\n]*\b{name}\b", rest[hidden.end():], re.M):
            n = line_at(code, m.end() + hidden.end() - 1)
            if n in added:
                yield ("shadowed-variable", n, f"`:=` makes a second `{name}` here, so the one outside stays empty", "assign with `=`")
    for m in re.finditer(r"^([ \t]+)(\w+),\s*err\s*:=[^\n]*[(,]\s*\2\s*[,)][^\n]*$", code, re.M):
        outer = re.search(rf"^{m[1][:-1]}{m[2]}(?:,\s*\w+)?\s*:=|^func[^\n]*[(,]\s*{m[2]}\s", code[code.rfind("\nfunc ", 0, m.start()) + 1:m.start()], re.M)
        closes = re.search(rf"^{m[1][:-1]}\}}", code[m.end():], re.M)
        if not outer or not closes or m[2] in ("ctx", "err"):
            continue
        inner, after = code[m.end():m.end() + closes.start()], code[m.end() + closes.end():]
        after = after[:next((x.start() for x in re.finditer(r"^\}", after, re.M)), len(after))]
        if not re.search(rf"\b{m[2]}\b", re.sub(r"\breturn\b[^\n]*", "", inner)) and re.search(rf"\b{m[2]}\b", after) and (n := line_at(code, m.start(2))) in added:
            yield ("shadowed-variable", n, f"`:=` makes a second `{m[2]}` here, so the one outside keeps its old value", "declare `err` first and assign with `=`")
    for m in re.finditer(r"fmt\.Sprintf\(\s*([\"`])(.*?)\1", code, re.S):
        if SQL.match(m[2].strip()) and (v := re.search(r"(?:=|\blike|\bvalues\s*\()\s*'%?%[sv]", m[2], re.I)) and (n := line_at(code, m.start(2) + v.start())) in added:
            yield value_in_sql(n, v[0][-2:])


def rust_slips(code: str, added) -> Iterator[Hit]:
    for m in re.finditer(r"(?<![\w.])([\w.]+(?:\(\))?\s*/\s*[a-z_][\w.]*(?:\(\))?)\s*\*\s*100\b(?![._]\d)", code):
        if (n := line_at(code, m.start())) in added:
            yield whole_number(n, m[1])
    for m in re.finditer(r"\basync\s+fn\b[^{;]*\{", code):
        a, b = m.end() - 1, closing(code, m.end() - 1)
        for s in re.finditer(r"(?<!\w)(?:std::)?thread::sleep\(", code[a:b]):
            before = code[a:a + s.start()]
            if (n := line_at(code, a + s.start())) in added and not re.search(r"spawn_blocking|thread::spawn", before[-300:]):
                yield ("blocking-sleep", n, "`thread::sleep` holds up every other task on this thread", "use `tokio::time::sleep(...).await`")


def shell_slips(lines: list[str], added) -> Iterator[Hit]:
    text = "\n".join(lines)
    stops = re.search(r"^\s*set\s+-\w*e|^#!.*\s-\w*e", text, re.M)
    if stops and "pipefail" not in text and "PIPESTATUS" not in text:
        for n in sorted(added):
            if n <= len(lines) and re.match(r"\s*(?!#|echo\b|printf\b|if\b|while\b|cat\b)[\w./\"$]+[^#|]*[^|]\|\s*(?:tee|gzip|zstd|xz|bzip2|pigz)\b", lines[n - 1]):
                yield ("lost-exit-code", n, "a pipe reports only its last command, so the script goes on when the first one failed",
                       "add `set -o pipefail` at the top")
    for n in sorted(added):
        if n < len(lines) and (m := re.match(r"\s*(?:local|declare|readonly|export)\s+(?:-\w+\s+)?(\w+)=[\"']?\$\(", lines[n - 1])):
            if re.search(r"\$\?", lines[n]):
                yield ("lost-exit-code", n + 1, f"`$?` is the result of setting `{m[1]}`, which never fails",
                       f"declare `{m[1]}` on its own line first, then assign it")


# --------------------------------------------------------------------------- entry

def slip_checks(lang: str, added, lines: list[str], is_test: bool, names: Python | None = None,
                js: Script | None = None) -> list[Hit]:
    """`names` and `js` are the file as `defect_checks` already read it."""
    out: list[Hit] = []
    rows = {n: lines[n - 1] for n in added if n <= len(lines)}
    if not is_test:
        out += date_patterns(lang, rows)
    if names is not None:
        out += python_slips(names, added, lines)
        out += python_catch_only(names, added)
        if not is_test:
            out += unread_options(names, added)
            out += python_secrets(names, added)
    elif js is not None:
        out += js_slips(js, added, is_test)
    elif lang == "go":
        out += go_slips(re.sub(r"(?m)//.*$", "", "\n".join(lines)), added, is_test)
    elif lang == "rust":
        out += rust_slips(re.sub(r"(?m)//.*$", "", "\n".join(lines)), added)
    elif lang == "bash":
        out += shell_slips(lines, added)
    return out
