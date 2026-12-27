"""Advice where one documented fact about a library makes the code wrong. Standard library, no model, no project code run.

`fact_checks` returns (rule, line, message, hint) for one file, like `defects.defect_checks`; every one is advisory:

  false-is-true       `bool("false")` is true, so a flag read from the environment is always on
  unsorted-groups     `itertools.groupby` starts a new group each time the key changes
  path-prefix         `startswith` also accepts a folder beside the allowed one
  dropped-timezone    a time loses its zone and is then read as local time
  part-of-duration    `.seconds` and `subsec_millis` give only a part of a longer time
  uncommitted-write   sqlite3 forgets rows that nobody commits
  secret-in-log       a password or token is written to the log
  unchecked-response  `fetch` and `curl` report no error when the server answers 404 or 500
  changed-props       `sort` and `reverse` change the list the parent component still uses
  new-timer-each-draw a debounced function made while drawing is a new one every time
  dropped-context     Go: work for a request goes on after the request was cancelled
  no-timeout          Go: `http.Get` waits for ever
  split-character     Rust: a text cut at a byte count panics inside a letter such as é
  lost-error          Go: `:=` in an inner block hides the `err` that is checked after it;
                      Rust: failed items are filtered out of a function that returns `Result`
"""
from __future__ import annotations

import ast
import re
from collections.abc import Iterator

from defects import JS, Hit, Python, Script, closing, dotted, line_at, own_nodes, touched

FLAG = re.compile(r"(?:^|_)(?:ENABLED?|DISABLED?|DEBUG|VERBOSE|ALLOW|USE|TRUST|SKIP|STRICT|DRY_RUN|IS)(?:_|$)|_(?:ON|OFF)$")
SECRET = r"(?:password|passwd|secret|api_?key|private_?key|(?:access|auth|refresh|bearer|session|reset)_?token)"


def false_is_true(n: int, name: str) -> Hit:
    return "false-is-true", n, f"`{name}=false` turns this on, because any text counts as true", "compare it with \"true\""


# --------------------------------------------------------------------------- Python

def python_facts(names: Python, added, is_test: bool) -> Iterator[Hit]:
    for n in names.nodes:
        if getattr(n, "lineno", None) not in added or not isinstance(n, ast.Call):
            continue
        f = dotted(n.func)
        if f == "bool" and len(n.args) == 1:
            a = n.args[0]
            read = a.args[0] if isinstance(a, ast.Call) and dotted(a.func) in ("os.environ.get", "os.getenv", "environ.get", "getenv") and a.args \
                else a.slice if isinstance(a, ast.Subscript) and dotted(a.value) in ("os.environ", "environ") else None
            if isinstance(read, ast.Constant) and FLAG.search(str(read.value)):
                yield false_is_true(n.lineno, str(read.value))
        elif isinstance(n.func, ast.Attribute) and n.func.attr == "startswith" and len(n.args) == 1:
            if as_text(n.func.value) and as_text(n.args[0]) and re.search(r"root|dir|folder|base|parent", ast.unparse(n.args[0]), re.I):
                yield path_prefix(n.lineno, "use `path.is_relative_to(folder)`")
        elif f.endswith("datetime.fromisoformat") and len(n.args) == 1 and drops_z(n.args[0]):
            yield ("dropped-timezone", n.lineno, "without its `Z` this UTC time counts as local time", "replace `Z` with `+00:00` instead")
        elif isinstance(n.func, ast.Attribute) and n.func.attr == "timestamp" and isinstance(n.func.value, ast.Call) \
                and dotted(n.func.value.func).endswith("datetime.utcnow"):
            yield ("dropped-timezone", n.lineno, "`utcnow()` has no zone, so `timestamp()` reads it as local time", "use `datetime.now(timezone.utc)`")
    if is_test:
        return
    for fn in names.functions:
        if touched(fn, added):
            own = list(own_nodes(fn))
            yield from unsorted_groups(fn, own, names, added)
            yield from duration_parts(own, added)
            yield from uncommitted(own, names, added)


def as_text(a: ast.AST) -> bool:
    return isinstance(a, ast.Call) and dotted(a.func) == "str" and len(a.args) == 1


def path_prefix(n: int, hint: str) -> Hit:
    return "path-prefix", n, "a folder whose name only begins the same passes this check too (`/data` and `/data-old`)", hint


def drops_z(a: ast.AST) -> bool:
    if not isinstance(a, ast.Call) or not isinstance(a.func, ast.Attribute):
        return False
    given = [x.value for x in a.args if isinstance(x, ast.Constant)]
    return a.func.attr == "replace" and given == ["Z", ""] or a.func.attr in ("rstrip", "strip", "removesuffix") and given == ["Z"]


def unsorted_groups(fn: ast.AST, own: list, names: Python, added) -> Iterator[Hit]:
    text = ast.unparse(fn)
    if re.search(r"sort|order.by", text, re.I):
        return
    for n in own:
        gen, put = None, False
        if isinstance(n, ast.DictComp):
            gen, put = n.generators[0].iter, True
        elif isinstance(n, ast.For):
            gen = n.iter
            put = any(isinstance(s, ast.Assign) and isinstance(s.targets[0], ast.Subscript) for s in n.body)
        if put and isinstance(gen, ast.Call) and gen.lineno in added and names.imported.get(dotted(gen.func).split(".")[0], "") in ("itertools", "itertools.groupby") \
                and dotted(gen.func).endswith("groupby"):
            yield ("unsorted-groups", gen.lineno, "`groupby` starts again when the key comes back later, and the later group replaces the first",
                   "sort by the same key first")


def duration_parts(own: list, added) -> Iterator[Hit]:
    if any(isinstance(n, ast.Attribute) and n.attr in ("days", "total_seconds") for n in own):
        return
    spans = {dotted(n.targets[0]) for n in own if isinstance(n, ast.Assign) and isinstance(n.value, ast.BinOp) and is_time_gap(n.value)}
    for n in own:
        if isinstance(n, ast.Attribute) and n.attr in ("seconds", "microseconds") and n.lineno in added \
                and (is_time_gap(n.value) or dotted(n.value) in spans - {""}):
            yield part_of_duration(n.lineno, f".{n.attr}", "use `.total_seconds()`")


def is_time_gap(a: ast.AST) -> bool:
    return isinstance(a, ast.BinOp) and isinstance(a.op, ast.Sub) and bool(re.search(r"datetime|\bnow\(|\butcnow\(", ast.unparse(a)))


def part_of_duration(n: int, part: str, hint: str) -> Hit:
    return "part-of-duration", n, f"`{part}` is only a part of the time, so a long one looks short", hint


def uncommitted(own: list, names: Python, added) -> Iterator[Hit]:
    calls = [n for n in own if isinstance(n, ast.Call)]
    opened = next((n for n in calls if dotted(n.func) == "sqlite3.connect"), None)
    if not opened or opened.keywords and any(k.arg in ("isolation_level", "autocommit") for k in opened.keywords):
        return
    if any(isinstance(n.func, ast.Attribute) and n.func.attr in ("commit", "executescript") for n in calls):
        return
    if any(isinstance(n, (ast.Return, ast.Yield)) and n.value is not None and re.search(r"\b(?:conn\w*|db|connection|self)\b", ast.unparse(n.value)) for n in own):
        return
    if any(isinstance(n, ast.With) and any(not isinstance(i.context_expr, ast.Call) or i.context_expr is opened for i in n.items) for n in own):
        return  # `with connection:` commits
    texts = {n.targets[0].id: n.value for n in names.tree.body if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}
    for n in calls:
        if not isinstance(n.func, ast.Attribute) or n.func.attr not in ("execute", "executemany") or not n.args or n.lineno not in added:
            continue
        query = texts.get(dotted(n.args[0]), n.args[0])
        if isinstance(query, ast.Constant) and re.match(r"\s*(?:insert|update|delete|replace)\b", str(query.value), re.I):
            yield "uncommitted-write", n.lineno, "nothing commits this, so the rows are gone when the connection closes", "call `commit()` after it"
            return


PY_LOG = re.compile(r"^\s*(?:print|log(?:ger|ging)?\.(?:debug|info|warning|error|critical|exception))\(.*?(?:\{|,\s*)((?:\w+\.)*\w*?" + SECRET + r")\s*[,})]", re.I)
JS_LOG = re.compile(r"\b(?:console|log(?:ger)?)\.(?:log|debug|info|warn|error)\(.*?(?:\$\{|,\s*)((?:[\w$]+\.)*[\w$]*?" + SECRET + r")\s*[,})]", re.I)


def logged_secrets(rows: dict[int, str], shape: re.Pattern) -> Iterator[Hit]:
    for n, row in rows.items():
        if (m := shape.search(row)) and not re.search(r"mask|redact|hash|has_?" + SECRET, row, re.I):
            yield "secret-in-log", n, f"`{m[1]}` ends up in the log, where others can read it", "leave it out, or log only that it is set"


# --------------------------------------------------------------------------- JavaScript and TypeScript

JS_FLAG = re.compile(r"(?:\bBoolean\(|!!)\s*process\.env\.(\w+)")
COMPONENT = re.compile(r"\bfunction\s+[A-Z]\w*\s*\(\s*(?=\{)|\bconst\s+[A-Z]\w*\s*(?::[^=\n]*)?=\s*(?:React\.)?(?:memo\()?\(\s*(?=\{)")


def function_after(code: str, pos: int) -> str:
    """From `pos` to the end of the block that holds it."""
    depth = 0
    for i in range(pos, len(code)):
        depth += (code[i] == "{") - (code[i] == "}")
        if depth < 0:
            return code[pos:i]
    return code[pos:]


def js_facts(js: Script, added, is_test: bool) -> Iterator[Hit]:
    code = js.code
    for m in JS_FLAG.finditer(code):
        if FLAG.search(m[1]) and (n := line_at(code, m.start())) in added:
            yield false_is_true(n, m[1])
    if is_test:
        return
    for m in re.finditer(r"\bconst\s+([\w$]+)(?:\s*:[^=\n]*)?\s*=\s*await\s+fetch\(", code):
        n, rest = line_at(code, m.start()), function_after(code, closing(code, m.end() - 1))
        read = re.search(rf"\b{re.escape(m[1])}\s*\.\s*(?:json|text|blob)\(", rest)
        if n in added and read and not re.search(rf"\b{re.escape(m[1])}\b(?!\s*\.\s*(?:json|text|blob|headers|body)\b)", rest):
            yield unchecked(n, "`fetch` does not fail on a 404 or 500, so an error page is read as the answer", f"check `{m[1]}.ok` first")
    for m in re.finditer(r"^[ \t]*await\s+fetch\(", code, re.M):
        end = closing(code, m.end() - 1)
        method = re.search(r"\bmethod\s*:\s*['\"](?:POST|PUT|PATCH|DELETE)", js.quoted[m.start():end])
        best_effort = re.search(r"\b(?:abort|cancel|track|analytics|telemetry|ping|logs?)\b", js.text[m.end():js.text.find("\n", m.end())], re.I)
        if method and not best_effort and re.match(r"[ \t]*(?:;|\n)", code[end:]) and (n := line_at(code, m.end() - 6)) in added:
            yield unchecked(n, "`fetch` does not fail on a 404 or 500, so a refused request counts as done", "keep the response and check `.ok`")
    for m in re.finditer(r"\b([\w$]+)\.startsWith\(\s*([\w$.]+)\s*\)", code):
        if re.search(r"root|dir|base|folder", m[2], re.I) and re.search(rf"\b{re.escape(m[1])}\s*=\s*(?:path\.)?(?:resolve|join|normalize|realpath\w*)\(", code) \
                and "path.sep" not in code and (n := line_at(code, m.start())) in added:
            yield path_prefix(n, f"compare with `{m[2]} + path.sep`")
    yield from react_facts(code, added)


def unchecked(n: int, why: str, hint: str) -> Hit:
    return "unchecked-response", n, why, hint


def react_facts(code: str, added) -> Iterator[Hit]:
    for m in COMPONENT.finditer(code):
        opened = m.end()
        end = closing(code, opened)
        given = set(re.findall(r"[{,]\s*([\w$]+)(?=\s*[,}=])", code[opened:end]))
        start = re.search(r"\)[^{;]*?(?:=>\s*)?\{", code[end:])
        if not start:
            continue
        a = end + start.end() - 1
        body = code[a:closing(code, a)]
        for s in re.finditer(r"(?<![\w$.\])])([\w$]+)\s*\.(sort|reverse)\(", body):
            if s[1] in given and not re.search(rf"\b(?:const|let)\s+{re.escape(s[1])}\b", body) and (n := line_at(code, a + s.start())) in added:
                yield ("changed-props", n, f"`{s[2]}` changes `{s[1]}` itself, which the parent still uses", f"sort a copy: `[...{s[1]}].{s[2]}(...)`")
        if not re.search(r"\buse(?:State|Effect|Ref|Reducer)\b", body):
            continue
        for s in re.finditer(r"^[ \t]*const\s+[\w$]+\s*=\s*(?:_\.)?(debounce|throttle)\(", body, re.M):
            if body[:s.start()].count("{") - body[:s.start()].count("}") == 1 and (n := line_at(code, a + s.end())) in added:
                yield ("new-timer-each-draw", n, f"every draw makes a new `{s[1]}`, so earlier calls are never held back", "wrap it in `useMemo`")


# --------------------------------------------------------------------------- Go, Rust, shell

def go_facts(code: str, added, is_test: bool) -> Iterator[Hit]:
    if is_test:
        return
    for m in re.finditer(r"(?<![\w.])http\.(Get|Post|PostForm|Head)\(", code):
        if (n := line_at(code, m.start())) in added and not re.search(r"http\.DefaultClient\.Timeout", code):
            yield "no-timeout", n, f"`http.{m[1]}` has no time limit, so a server that does not answer holds it for ever", "use an `http.Client` with a `Timeout`"
    for m in re.finditer(r"\bfunc\b[^\n]*?\b(\w+)\s+(\*http\.Request|context\.Context)\b[^\n]*\{[ \t]*$", code, re.M):
        body = code[m.end() - 1:closing(code, m.end() - 1)]
        for b in re.finditer(r"\bcontext\.(?:Background|TODO)\(\)", body):
            line = body[body.rfind("\n", 0, b.start()) + 1:].partition("\n")[0]
            before = body[:b.start()]
            left = before[before.rfind("go func"):] if "go func" in before else ""
            aside = left and left.count("{") > left.count("}") or re.search(r"defer|Done\(\)|[Ss]hutdown|[Cc]leanup|[Cc]lose|[Rr]ollback|WithoutCancel|== nil", before[-300:] + line)
            if not aside and (n := line_at(code, m.end() - 1 + b.start())) in added:
                own = f"{m[1]}.Context()" if m[2].startswith("*") else m[1]
                yield "dropped-context", n, "this goes on after the caller gave up, and ignores its time limit", f"pass `{own}`"
    for m in re.finditer(r"^(\t+)\w+,\s*err\s*:=", code, re.M):
        if len(m[1]) < 2:
            continue
        outer = m[1][:-1]
        end = re.search(rf"^{outer}\}}[ \t]*\n(?={outer}if err != nil)", code[m.end():], re.M)
        inner = code[m.end():m.end() + end.start()] if end else "return"
        if not re.search(rf"\breturn\b|^{outer}\S", inner, re.M) and (n := line_at(code, m.start())) in added:
            yield "lost-error", n, "`:=` makes a second `err` here, so the check after this block never sees it", "declare the other name first and assign with `=`"


def rust_facts(code: str, added) -> Iterator[Hit]:
    for m in re.finditer(r"\bfn\s+\w+[^{;]*\{", code):
        texts = re.findall(r"\b(\w+)\s*:\s*&(?:'\w+\s+)?(?:mut\s+)?(?:str|String)\b", m[0])
        a = m.end() - 1
        body = code[a:closing(code, a)]
        for name in texts:
            for s in re.finditer(rf"(?<![\w.]){name}\[\s*\.\.\s*(\d+|[A-Z][A-Z_]+|\w*(?:max|limit|width)\w*)(?:\s*-\s*\w+)?\s*\]", body):
                if not re.search(r"is_char_boundary|is_ascii|char_indices", body) and (n := line_at(code, a + s.start())) in added:
                    yield ("split-character", n, "this counts bytes, and panics when the cut falls inside a letter such as é", f"cut with `{name}.chars().take(...)`")
        if "-> Result<" in m[0] and (lost := re.search(r"\.filter_map\(\s*(?:Result::ok|\|(\w+)\|\s*\1\.ok\(\))\s*\)", body)) \
                and (n := line_at(code, a + lost.start())) in added:
            yield "lost-error", n, "rows that fail are left out in silence, though this function can return an error", "collect into `Result<Vec<_>, _>`"
    if not re.search(r"\bas_(?:secs|millis|micros|nanos)", code):
        for m in re.finditer(r"\.(subsec_(?:millis|micros|nanos))\(\)", code):
            if (n := line_at(code, m.start())) in added:
                yield part_of_duration(n, m[1], f"use `{m[1].replace('subsec', 'as')}()`")


CURL = re.compile(r"^\s*(?:(?:if|while|until|elif)\s+!?\s*)?curl\s")


def shell_facts(rows: dict[int, str], lines: list[str]) -> Iterator[Hit]:
    for n, row in rows.items():
        named = re.match(r"\s*(?:function\s+)?\w*(?:is_|healthy|ready|check|wait)\w*\s*\(\)\s*\{\s*$", lines[n - 2]) if n > 1 else None
        asks = named and CURL.match(row) and "|" not in row or re.match(r"\s*(?:if|while|until|elif)\s+!?\s*curl\s[^|]*$", row) or CURL.match(row) and re.search(r"(?:&&|\|\|)\s*(?!true\b|:)\w", row) and "|" not in row.replace("||", "")
        if asks and not re.search(r"\s(?:-[a-zA-Z]*f[a-zA-Z]*|--fail\S*)\s|http_code|\s-w\b|\\$", row):
            yield unchecked(n, "`curl` succeeds when the server answers 404 or 500, so this takes an error for a yes", "add `--fail`")


# --------------------------------------------------------------------------- entry

def fact_checks(lang: str, added, lines: list[str], is_test: bool, names: Python | None = None,
                js: Script | None = None) -> list[Hit]:
    """`names` and `js` are the file as `defect_checks` already read it."""
    out: list[Hit] = []
    rows = {n: lines[n - 1] for n in added if n <= len(lines)}
    if names is not None:
        out += python_facts(names, added, is_test)
        if not is_test:
            out += logged_secrets(rows, PY_LOG)
    elif js is not None:
        out += js_facts(js, added, is_test)
        if not is_test:
            out += logged_secrets(rows, JS_LOG)
    elif lang == "go":
        out += go_facts(re.sub(r"(?m)//.*$", "", "\n".join(lines)), added, is_test)
    elif lang == "rust":
        out += rust_facts(re.sub(r"(?m)//.*$", "", "\n".join(lines)), added)
    elif lang == "bash":
        out += shell_facts(rows, lines)
    return out
