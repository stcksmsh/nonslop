"""Advice about code that is likely wrong, not only untidy. Standard library, no model, no project code run.

`defect_checks` returns (rule, line, message, hint) for one file; every one is advisory. Each check
answers one question whose answer is in the text of the change, and stays silent when it cannot be sure:

  unknown-attribute   a method or name the standard library does not have (`Path.read_json`)
  mocked-subject      a test replaces the function it then calls, so it tests its own mock
  weak-test           every assertion only says that something came back
  comment-mismatch    a comment gives another limit, duration, percentage or first page than the code
  doc-mismatch        the documentation names a parameter or a default the function does not have
  missing-await       a coroutine or a promise assertion is started and dropped
  missing-interpolation  `{name}` or `${name}` printed as it stands
  unreachable-code    statements after a return, raise, break or continue
  same-branches       both branches are the same, or a condition repeats itself
  unused-import       TypeScript, JavaScript, Java and Kotlin (ruff does Python)
  unused-function     a new function that nothing in the repository names (whole check only)
  effect-no-cleanup   a React effect that starts a timer or listener and never stops it
  unclosed-body       a Go HTTP response whose body is never closed
  stray-file          a new file that is a tool's output, a note about the work or a second lock file
"""
from __future__ import annotations

import ast
import importlib
import re
import warnings
from collections.abc import Callable, Iterator

Hit = tuple[str, int, str, str]
FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
JS = {"javascript", "typescript", "tsx"}

# --------------------------------------------------------------------------- the standard library's own names

# Modules whose import has no effect, so their names can be read from the running interpreter.
STDLIB = {
    "ast", "asyncio", "base64", "bisect", "calendar", "collections", "contextlib", "copy", "csv", "dataclasses",
    "datetime", "decimal", "enum", "fnmatch", "fractions", "functools", "glob", "gzip", "hashlib", "heapq", "hmac",
    "html", "inspect", "io", "itertools", "json", "logging", "math", "operator", "os", "os.path", "pathlib", "pickle",
    "platform", "random", "re", "secrets", "shlex", "shutil", "statistics", "string", "subprocess", "tempfile",
    "textwrap", "threading", "time", "traceback", "types", "typing", "urllib.parse", "urllib.request", "uuid",
    "warnings", "zipfile",
}
# Names that exist only on some systems or in a newer Python than the one running this.
ELSEWHERE = {
    "AddedToken", "GenericAlias", "NoDefault", "O_BINARY", "O_NOINHERIT", "ProactorEventLoop", "QueueShutDown",
    "ReadOnly", "STARTF_USESHOWWINDOW", "STARTUPINFO", "SW_HIDE", "TypeAliasType", "TypeIs", "UnionType",
    "WindowsPath", "WindowsProactorEventLoopPolicy", "WindowsSelectorEventLoopPolicy", "batched", "binomialvariate",
    "copy", "copy_into", "eager_task_factory", "evaluate_forward_ref", "fma", "from_uri", "full_match",
    "get_annotations", "get_protocol_members", "info", "is_junction", "is_protocol", "listdrives", "listmounts",
    "listvolumes", "markcoroutinefunction", "move", "move_into", "override", "process_cpu_count", "startfile",
    "sumprod", "timeout_at", "uuid6", "uuid7", "uuid8", "walk",
}
OS_ONLY = re.compile(r"^(?:CREATE_|[A-Z]+_PRIORITY_CLASS|DETACHED_|(?:get|set)[a-z]*[ug]ids?$|get(?:pgid|sid|login|loadavg)$"
                     r"|fork|kill|sched_|SCHED_|O_|RTLD_|P_|WNOHANG|W[A-Z]+|mkfifo|uname|ch(?:own|root|flags)|l?chown|tz)")


def stdlib_types() -> dict[str, type]:
    import datetime as dt
    import pathlib
    return {"Path": pathlib.Path, "datetime": dt.datetime, "date": dt.date, "timedelta": dt.timedelta, "str": str,
            "bytes": bytes, "int": int, "float": float, "bool": bool, "list": list, "dict": dict, "set": set,
            "tuple": tuple}


BUILT_IN = {"str", "bytes", "int", "float", "bool", "list", "dict", "set", "tuple"}
SAME_TYPE = {  # calls on a value of a type that give a value of the same type
    "Path": {"resolve", "absolute", "expanduser", "joinpath", "with_suffix", "with_name", "with_stem", "relative_to"},
    "str": {"lower", "upper", "strip", "lstrip", "rstrip", "replace", "title", "capitalize", "casefold", "join",
            "removeprefix", "removesuffix", "zfill", "ljust", "rjust", "center", "format"},
    "datetime": {"replace", "astimezone"},
}
MADE_BY = {"datetime": {"now", "utcnow", "today", "fromtimestamp", "fromisoformat", "strptime", "combine"},
           "date": {"today", "fromisoformat"}, "Path": {"cwd", "home"}}
GIVES = {("Path", "read_text"): "str", ("Path", "read_bytes"): "bytes", ("Path", "as_posix"): "str",
         ("datetime", "isoformat"): "str", ("datetime", "strftime"): "str", ("datetime", "date"): "date",
         ("datetime", "timestamp"): "float", ("str", "split"): "list", ("str", "splitlines"): "list",
         ("str", "encode"): "bytes", ("bytes", "decode"): "str", ("date", "isoformat"): "str"}


class Python:
    """One parsed file, walked once. `modules` maps an alias to a stdlib module, `classes` to a stdlib type."""

    def __init__(self, tree: ast.Module):
        self.tree = tree
        self.nodes = list(ast.walk(tree))
        self.functions = [n for n in self.nodes if isinstance(n, FUNCS)]
        self.modules: dict[str, str] = {}
        self.classes: dict[str, str] = {t: t for t in BUILT_IN}
        self.imported: dict[str, str] = {}  # local name -> dotted origin
        origin = {"Path": "pathlib", "datetime": "datetime", "date": "datetime", "timedelta": "datetime"}
        for node in self.nodes:
            if isinstance(node, ast.Import):
                for a in node.names:
                    self.imported[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
                    if a.name in STDLIB and (a.asname or "." not in a.name):
                        self.modules[a.asname or a.name] = a.name
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                for a in node.names:
                    self.imported[a.asname or a.name] = f"{node.module}.{a.name}"
                    if origin.get(a.name) == node.module:
                        self.classes[a.asname or a.name] = a.name
        # a name the file also assigns or defines is not the library's any more
        for node in self.nodes:
            name = (node.id if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)
                    else node.arg if isinstance(node, ast.arg)
                    else node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else None)
            if name:
                self.modules.pop(name, None)
                self.classes.pop(name, None)


def value_type(node: ast.AST | None, names: Python, known: dict[str, str | None]) -> str | None:
    """The stdlib type of an expression, or None when that is not plain from the expression itself."""
    if isinstance(node, ast.JoinedStr):
        return "str"
    if isinstance(node, ast.Constant):
        return type(node.value).__name__ if type(node.value).__name__ in BUILT_IN else None
    if isinstance(node, (ast.Dict, ast.DictComp)):
        return "dict"
    if isinstance(node, (ast.List, ast.ListComp)):
        return "list"
    if isinstance(node, (ast.Set, ast.SetComp)):
        return "set"
    if isinstance(node, ast.Name):
        return known.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return "Path" if value_type(node.left, names, known) == "Path" else None
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        return "Path" if value_type(node.value, names, known) == "Path" else None
    if isinstance(node, ast.Call):
        f = node.func
        if isinstance(f, ast.Name):
            return names.classes.get(f.id)
        if isinstance(f, ast.Attribute):
            owner = f.value
            if isinstance(owner, ast.Name) and names.classes.get(owner.id) and owner.id not in known:
                kind = names.classes[owner.id]
                return kind if f.attr in MADE_BY.get(kind, ()) else None
            if isinstance(owner, ast.Attribute) and isinstance(owner.value, ast.Name) \
                    and names.modules.get(owner.value.id) == "datetime" and owner.attr in ("datetime", "date"):
                return owner.attr if f.attr in MADE_BY[owner.attr] else None
            if isinstance(owner, ast.Name) and f.attr == "Path" and names.modules.get(owner.id) == "pathlib":
                return "Path"
            kind = value_type(owner, names, known)
            if kind:
                return kind if f.attr in SAME_TYPE.get(kind, ()) else GIVES.get((kind, f.attr))
    return None


def text_of(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def own_nodes(fn: ast.AST) -> Iterator[ast.AST]:
    """The nodes of one function without those of functions and classes inside it."""
    todo = list(ast.iter_child_nodes(fn))
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, (*FUNCS, ast.ClassDef, ast.Lambda)):
            todo += ast.iter_child_nodes(node)


def local_types(fn: ast.AST, names: Python) -> dict[str, str | None]:
    """Name -> type for the names of a function that only ever hold one plain type; None for the others."""
    known: dict[str, str | None] = {}
    if isinstance(fn, FUNCS):
        a = fn.args
        for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs]:
            ann = arg.annotation
            known[arg.arg] = names.classes.get(ann.id) if isinstance(ann, ast.Name) else (
                "Path" if isinstance(ann, ast.Attribute) and ann.attr == "Path" and isinstance(ann.value, ast.Name)
                and names.modules.get(ann.value.id) == "pathlib" else None)
        known.update({x.arg: None for x in (a.vararg, a.kwarg) if x})
    nodes = sorted((n for n in own_nodes(fn) if isinstance(n, (ast.stmt, ast.expr))), key=lambda n: (n.lineno, n.col_offset))
    plain: dict[int, str | None] = {}
    for node in nodes:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            plain[id(node.targets[0])] = value_type(node.value, names, known)
            name = node.targets[0].id
            kind = plain[id(node.targets[0])]
            known[name] = kind if name not in known or known[name] == kind else None
    for node in nodes:  # any other way to bind a name, or a test of its type: not plain
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load) and id(node) not in plain:
            known[node.id] = None
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("isinstance", "hasattr") \
                and node.args and isinstance(node.args[0], ast.Name):
            known[node.args[0].id] = None
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            known.update(dict.fromkeys(node.names))
    return known


def _has(module: str, attr: str) -> bool | None:
    try:
        return hasattr(importlib.import_module(module), attr)
    except ImportError:  # an interpreter built without the module says nothing about the attribute
        return None


def closest(attr: str, kind: type | str) -> str:
    import difflib
    have = [n for n in (dir(kind) if isinstance(kind, type) else dir(importlib.import_module(kind))) if n[0] != "_"]
    near = difflib.get_close_matches(attr, have, 1, 0.6)
    return f"; the closest name is `{near[0]}`" if near else ""


def guarded_names(names: Python) -> set[str]:
    """Attributes the file asks about, tries, or puts there itself, so a missing one is handled."""
    out: set[str] = set()
    for node in names.nodes:
        inside: list[ast.AST] = []
        if isinstance(node, ast.Call) and dotted(node.func) in ("hasattr", "getattr") and len(node.args) > 1:
            out |= {str(c.value) for c in node.args[1:2] if isinstance(c, ast.Constant)}
        elif isinstance(node, ast.Try) and any("AttributeError" in ast.dump(h.type) for h in node.handlers if h.type):
            inside = [node]
        elif isinstance(node, ast.If) and re.search(r"version_info|platform|'os'.*'name'", ast.dump(node.test)):
            inside = [node]
        elif isinstance(node, (ast.Assign, ast.Delete)):
            inside = [*node.targets]
        out |= {n.attr for i in inside for n in ast.walk(i) if isinstance(n, ast.Attribute)}
    return out


def unknown_attributes(names: Python, added) -> Iterator[Hit]:
    types, tree = stdlib_types(), names.tree
    module_types: dict[str, str | None] | None = None
    found: list[tuple[str, Hit]] = []
    for scope in [tree, *(f for f in names.functions if touched(f, added))]:
        looked_up = [n for n in own_nodes(scope) if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load)
                     and n.lineno in added and n.attr not in ELSEWHERE and n.attr[0] != "_" and not OS_ONLY.match(n.attr)]
        if not looked_up:
            continue
        module_types = local_types(tree, names) if module_types is None else module_types
        known = module_types
        if scope is not tree:  # a global's type holds where the function does not bind the name
            own = local_types(scope, names)
            known = {**module_types, **own}
        for node in looked_up:
            attr, owner = node.attr, node.value
            module = names.modules.get(owner.id) if isinstance(owner, ast.Name) else None
            if module:
                if _has(module, attr) is False and _has(f"{module}.{attr}", "__name__") is None:
                    found.append((attr, ("unknown-attribute", node.lineno, f"Python's `{module}` has no `{attr}`",
                                         f"use a name that exists{closest(attr, module)}")))
                continue
            kind = value_type(owner, names, known)
            if kind and not hasattr(types[kind], attr):
                found.append((attr, ("unknown-attribute", node.lineno,
                                     f"a `{kind}` has no `{attr}`, so this raises AttributeError",
                                     f"use a method that exists{closest(attr, types[kind])}")))
    guarded = guarded_names(names) if found else set()
    yield from (hit for attr, hit in found if attr not in guarded)


def touched(node: ast.stmt | ast.expr, added) -> bool:
    return any(n in added for n in range(node.lineno, (node.end_lineno or node.lineno) + 1))


# --------------------------------------------------------------------------- tests that cannot fail for the right reason

PATCHERS = {"patch", "setattr"}


def dotted(node: ast.AST) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return ".".join([node.id, *reversed(parts)]) if isinstance(node, ast.Name) else ""


def origin(node: ast.AST, names: Python) -> str:
    """`orders.subtotal` as the dotted name the import gives it: `shop.orders.subtotal`."""
    head, _, rest = dotted(node).partition(".")
    return f"{names.imported.get(head, head)}.{rest}" if rest else names.imported.get(head, head)


def mocked_names(fn: ast.AST, names: Python) -> dict[str, int]:
    out: dict[str, int] = {}
    for call in ast.walk(fn):
        if not isinstance(call, ast.Call) or not call.args:
            continue
        func, first = dotted(call.func), call.args[0]
        last = func.rsplit(".", 1)[-1]
        if last in PATCHERS and isinstance(first, ast.Constant) and isinstance(first.value, str):
            out[first.value] = call.lineno
        elif (func.endswith("patch.object") or last == "setattr") and len(call.args) > 1 \
                and isinstance(call.args[1], ast.Constant) and dotted(first):
            out[f"{origin(first, names)}.{call.args[1].value}"] = call.lineno
    return out


def tests_of(names: Python, added) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [f for f in names.functions if f.name.startswith("test") and touched(f, added)]


def asserted(fn: ast.AST) -> list[ast.expr]:
    """What each assertion of a test looks at; a call named like an assertion counts as one."""
    out: list[ast.expr] = []
    for n in own_nodes(fn):
        if isinstance(n, ast.Assert):
            out.append(n.test)
        elif isinstance(n, ast.Call) and re.match(r"_?(assert|expect|check|verify|validate|raises|warns|fail)",
                                                  dotted(n.func).rsplit(".", 1)[-1] or getattr(n.func, "attr", "")):
            out.append(n)
    return out


def mocked_subjects(names: Python, added) -> Iterator[Hit]:
    for fn in tests_of(names, added):
        mocks = mocked_names(fn, names)
        if not mocks:
            continue
        results = {t.id: n.value for n in own_nodes(fn) if isinstance(n, ast.Assign) for t in n.targets
                   if isinstance(t, ast.Name)}
        looked_at = [c for a in asserted(fn) for c in ast.walk(a)]
        looked_at += [c for n in list(looked_at) if isinstance(n, ast.Name) and n.id in results
                      for c in ast.walk(results[n.id])]
        for call in looked_at:
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.lineno in added:
                name = origin(call.func, names)
                if name in mocks:
                    yield ("mocked-subject", call.lineno,
                           f"`{call.func.attr}` is mocked in this test, so the assertion only checks the mock",
                           "call the real function, and mock only what it depends on")
                    break


def is_weak(test: ast.AST) -> bool:
    if isinstance(test, ast.BoolOp):
        return all(map(is_weak, test.values))
    if isinstance(test, ast.Compare):
        return (len(test.ops) == 1 and isinstance(test.ops[0], ast.IsNot)
                and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value is None)
    if isinstance(test, ast.Call):
        name = dotted(test.func).rsplit(".", 1)[-1]
        if name in ("isinstance", "assertIsInstance") and len(test.args) > 1:  # a class of the project's own says more
            return dotted(test.args[1]) in BUILT_IN
        return name in ("assertIsNotNone", "callable")
    return False


SMOKE = re.compile(r"import|exist|instan|init|creat|construct|smoke|load|type|none|null|default|singleton|factory|available|works?_|provides|raise|error")


def weak_tests(names: Python, added) -> Iterator[Hit]:
    for fn in tests_of(names, added):
        looks = asserted(fn)
        if not looks or not all(map(is_weak, looks)) or SMOKE.search(fn.name) or fn.decorator_list:
            continue
        if any(isinstance(n, FUNCS) for n in fn.body):  # checks inside a callback are not read here
            continue
        lines = {n.lineno for n in looks}
        if lines <= set(added) and fn.lineno in added:
            yield ("weak-test", min(lines), f"`{fn.name}` passes for any result that is not None",
                   "assert the value it should return for this input")


# --------------------------------------------------------------------------- comment and code disagree

NUM = r"(\d[\d_,]*(?:\.\d+)?)"
SAYS = [  # what the words claim about N itself, and the comparison that claims the opposite
    (re.compile(rf"\b(?:from|at least|minimum(?: of)?|no (?:less|fewer) than)\s+\$?{NUM}(?!\s*(?:to|-|–)\s*\d)", re.I), ">", "included"),
    (re.compile(rf"\b{NUM}\s*(?:\+|(?:and|or) (?:up|above|more|over|higher|greater|later|older))(?!\w)", re.I), ">", "included"),
    (re.compile(rf"\b(?:more than|over|above|greater than|exceed(?:s|ing)?|older than|longer than)\s+\$?{NUM}", re.I), ">=", "excluded"),
    (re.compile(rf"\b(?:less than|under|below|fewer than|shorter than|younger than)\s+\$?{NUM}", re.I), "<=", "excluded"),
]
COMPARE = re.compile(rf"(?<![<>=!-])(>=|<=|>|<)(?![<>=])\s*{NUM}\b(?![\w.]|\s*[-+*/])")
UNITS = {"ns": 1e-9, "us": 1e-6, "ms": 1e-3, "s": 1, "min": 60, "h": 3600, "d": 86400, "w": 604800}
UNIT_WORD = {"nanosecond": "ns", "microsecond": "us", "millisecond": "ms", "msec": "ms", "ms": "ms", "second": "s",
             "sec": "s", "minute": "min", "min": "min", "hour": "h", "hr": "h", "day": "d", "week": "w"}
SIZE = {"kb": 1, "kib": 1, "mb": 2, "mib": 2, "gb": 3, "gib": 3}
DURATION = re.compile(rf"^\W*(?:~|=|about\s+|approx\.?\s+)?{NUM}[\s-]*({'|'.join(sorted(UNIT_WORD, key=len, reverse=True))})s?\b"
                      rf"(?!\s*(?:\w+\s+)?(?:from now|ago|x|\*|per)\b)", re.I)
SIZED = re.compile(rf"^\W*(?:~|=|about\s+)?{NUM}\s*({'|'.join(SIZE)})\b", re.I)
PERCENT = re.compile(rf"^\W*(?:~|=)?{NUM}\s?%(?=\s*(?:$|[a-z.,;)]))", re.I)
CONST = re.compile(r"(?:[=:(,]|\breturn\b)\s*((?:\d[\d_]*(?:\.\d+)?)(?:\s*\*\s*\d[\d_]*(?:\.\d+)?)*)\s*[,;)\]}]*\s*$")
FROM_ONE = re.compile(r"\b(?:pages?|page numbers?|numbering|index(?:es)?|indices)\s+(?:\w+\s+)?(?:counts?|starts?|begins?|are|is|numbered)\s+"
                      r"(?:counted\s+)?(?:from|at)\s+(?:1|one)\b|\b(?:1|one)[- ]?(?:based|indexed)\s+page|\bpages?\s+(?:is|are)\s+(?:1|one)[- ]?(?:based|indexed)", re.I)
PAGE_TIMES = re.compile(r"(?<![\w.\-+(])(?:\w+\.)*\w*page\w*\s*\*\s*\w*(?:size|limit|per|count)\w*", re.I)


def number(text: str) -> float:
    return float(text.replace(",", "").replace("_", "") or 0)


def product(text: str) -> float:
    out = 1.0
    for part in text.split("*"):
        out *= float(part.strip().replace("_", ""))
    return out


def near(a: float, b: float) -> bool:
    return abs(a - b) <= 0.02 * max(abs(a), abs(b))


def disagrees(code: str, comment: str) -> tuple[str, str] | None:
    compares = [(op, number(n)) for op, n in COMPARE.findall(code)]
    if len(compares) == 1:
        op, n = compares[0]
        for words, wrong, included in SAYS:
            m = words.search(comment)
            # a price is often held in cents
            if m and op == wrong and any(near(number(m[1]) * k, n) for k in (1, 100)) and n:
                return (f"the comment says {m[1]} itself is {included}, but `{op} {n:g}` has it the other way",
                        f"use `{op[0]}{'' if len(op) > 1 else '='} {n:g}`, or correct the comment")
    if FROM_ONE.search(comment) and PAGE_TIMES.search(code):
        return ("pages count from 1, but `page * size` skips the first page", "use `(page - 1) * size`")
    c = CONST.search(code.rstrip())
    if not c:
        return None
    value = product(c[1])
    if m := DURATION.match(comment):
        seconds = number(m[1]) * UNITS[UNIT_WORD[m[2].lower()]]
        if value and seconds and not any(near(seconds / u, value) for u in UNITS.values()) and value > 1:
            return (f"the comment says {m[1]} {m[2]}, but the value is {c[1].strip()}",
                    "correct whichever of the two is wrong")
    elif m := SIZED.match(comment):
        power = SIZE[m[2].lower()]
        sizes = [number(m[1]) * b ** (power - k) for b in (1000, 1024) for k in range(power + 1)]
        if value > 1 and not any(near(s, value) for s in sizes):
            return (f"the comment says {m[1]} {m[2]}, but the value is {c[1].strip()}",
                    "correct whichever of the two is wrong")
    elif (m := PERCENT.match(comment)) and value:
        p = number(m[1])
        if not any(near(x, value) for x in (p, p / 100, 1 - p / 100, 1 + p / 100, 100 - p, p * 100)):
            return (f"the comment says {m[1]}%, but the value is {c[1].strip()}", "correct whichever of the two is wrong")
    return None


COMMENT = {"python": "#", "bash": "#", "ruby": "#", "lua": "--"}


def split_comment(line: str, mark: str) -> tuple[str, str]:
    quote = ""
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "\"'`":
            quote = ch
        elif line.startswith(mark, i) and (i == 0 or line[i - 1] != ":"):
            return line[:i], line[i + len(mark):]
        i += 1
    return line, ""


def comment_mismatches(lines: list[str], lang: str, added) -> Iterator[Hit]:
    mark = COMMENT.get(lang, "//")
    for n in sorted(added):
        if n > len(lines) or mark not in lines[n - 1]:
            continue
        code, comment = split_comment(lines[n - 1], mark)
        if not comment.strip():
            continue
        at = n
        if not code.strip():  # a comment on its own line speaks about the next one
            if n >= len(lines) or (n > 1 and lines[n - 2].strip().startswith(mark)):
                continue
            code, own = split_comment(lines[n], mark)
            if own.strip() or not code.strip():
                continue
            at = n + 1
        if at in added and (d := disagrees(code, comment)):
            yield ("comment-mismatch", at, *d)


# --------------------------------------------------------------------------- documentation and signature disagree

SECTION = re.compile(r"^(\s*)(Args|Arguments|Parameters|Params|Keyword Args|Keyword Arguments)\s*:?\s*$")
NEXT_SECTION = re.compile(r"^\s*(?:Returns?|Raises?|Yields?|Examples?|Notes?|Attributes|See Also|Warnings?|References|Side Effects)\s*:?\s*$")
DEFAULT = re.compile(r"\(?\bdefaults?(?:\s+(?:to|is|value is)|\s*[:=])\s*[`'\"]*([^\s`'\"),;]+)", re.I)


def documented(doc: str) -> list[tuple[str, str, int]]:
    """(parameter, its text, line inside the docstring) for the Google, NumPy and Sphinx styles."""
    out: list[tuple[str, str, int]] = []
    lines = doc.splitlines()
    for i, line in enumerate(lines):
        if m := re.match(r"\s*:param\s+(?:[\w\[\], |.]+\s+)?(\w+)\s*:\s*(.*)", line):
            out.append((m[1], m[2], i))
    inside, indent, depth = False, 0, None
    for i, line in enumerate(lines):
        if m := SECTION.match(line):
            inside, indent, depth = True, len(m[1]), None
            continue
        if not inside or not line.strip() or set(line.strip()) == {"-"}:
            continue
        at = len(line) - len(line.lstrip())
        if NEXT_SECTION.match(line) or at < indent:
            inside = False
            continue
        depth = at if depth is None else depth
        if at == depth and (m := re.match(r"\s*\*{0,2}([A-Za-z_]\w*)\s*(?:\([^)]*\)|\s:[^:]*$)?\s*(?::\s*(.*))?$", line)):
            if m[2] is None and depth > indent:  # Google style needs the colon, NumPy puts names at the margin
                continue
            out.append((m[1], line, i))
        elif at > depth and out:
            name, text, first = out[-1]
            out[-1] = (name, f"{text} {line.strip()}", first)
    return out


def doc_mismatches(names: Python, added) -> Iterator[Hit]:
    for fn in names.functions:
        if not touched(fn, added) or not (doc := ast.get_docstring(fn, clean=False)):
            continue
        a = fn.args
        plain = [*a.posonlyargs, *a.args]
        params = {x.arg for x in (*plain, *a.kwonlyargs, a.vararg, a.kwarg) if x}
        defaults = {x.arg: d for x, d in [*zip(reversed(plain), reversed(a.defaults)), *zip(a.kwonlyargs, a.kw_defaults)] if d}
        first = fn.body[0].lineno
        gone: list[tuple[int, str]] = []
        overloaded = any(dotted(d).endswith("overload") for d in fn.decorator_list)
        for name, text, offset in documented(doc):
            at = first + offset
            if at not in added and fn.lineno not in added:
                continue
            at = at if at in added else fn.lineno
            if name not in params:
                if not a.kwarg and not overloaded:
                    gone.append((at, name))
            elif (m := DEFAULT.search(text)) and name in defaults and isinstance(defaults[name], ast.Constant):
                said, real = m[1].rstrip("."), defaults[name].value
                if differs(said, real):
                    yield ("doc-mismatch", at, f"the docstring gives `{name}` the default {said}, the code {real!r}",
                           "make them the same")
        if gone:
            yield ("doc-mismatch", gone[0][0], f"the docstring describes {' and '.join(f'`{x}`' for _, x in gone[:3])}, "
                   f"which `{fn.name}` does not take", "remove it, or name the parameter that replaced it")


def differs(said: str, real: object) -> bool:
    if isinstance(real, bool) or real is None:
        return said.lower() in ("true", "false", "none") and said.lower() != str(real).lower()
    if isinstance(real, (int, float)):
        try:
            return float(said.replace(",", "").replace("_", "")) != real
        except ValueError:
            return False
    return False


# --------------------------------------------------------------------------- statements that do nothing

ENDS = (ast.Return, ast.Raise, ast.Break, ast.Continue)


def bodies(names: Python) -> Iterator[list[ast.stmt]]:
    for node in names.nodes:
        if isinstance(node, (ast.stmt, ast.Module, ast.ExceptHandler)):
            for field in ("body", "orelse", "finalbody"):
                if len(block := getattr(node, field, ())) > 1:
                    yield block


def python_logic(names: Python, added) -> Iterator[Hit]:
    for block in bodies(names):
        for a, b in zip(block, block[1:]):
            if isinstance(a, ENDS) and (b.lineno in added or a.lineno in added):
                yields = any(isinstance(n, (ast.Yield, ast.YieldFrom)) for s in block for n in ast.walk(s))
                if not yields:  # `raise X; yield` makes a function a generator on purpose
                    yield ("unreachable-code", b.lineno, f"never runs: the {type(a).__name__.lower()} above always leaves first",
                           "delete it, or move it above")
                break
    for node in names.nodes:
        if getattr(node, "lineno", 0) not in added:
            continue
        if isinstance(node, ast.If) and node.orelse and len(node.body) == len(node.orelse) \
                and [ast.dump(x) for x in node.body] == [ast.dump(x) for x in node.orelse] \
                or isinstance(node, ast.IfExp) and ast.dump(node.body) == ast.dump(node.orelse):
            yield ("same-branches", node.lineno, "both branches do the same, so the condition changes nothing",
                   "correct the branch that should differ, or drop the condition")
        elif isinstance(node, ast.BoolOp):
            parts = [ast.dump(v) for v in node.values]
            if len(set(parts)) < len(parts) and not any(isinstance(n, ast.Call) for n in ast.walk(node)):
                yield ("same-branches", node.lineno, "the same condition stands here twice",
                       "check the one that was meant, or delete the repeat")
        elif isinstance(node, ast.If) and len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If) \
                and ast.dump(node.test) == ast.dump(node.orelse[0].test) \
                and not any(isinstance(n, ast.Call) for n in ast.walk(node.test)):
            yield ("same-branches", node.orelse[0].lineno, "this `elif` repeats the condition above, so it never runs",
                   "check the condition that was meant")


def missing_awaits(names: Python, added) -> Iterator[Hit]:
    plain = {f.name for f in names.functions if isinstance(f, ast.FunctionDef)}
    coroutines = {n.name for n in names.tree.body if isinstance(n, ast.AsyncFunctionDef)} - plain
    methods = [(c, {m.name for m in c.body if isinstance(m, ast.AsyncFunctionDef)})
               for c in names.nodes if isinstance(c, ast.ClassDef)]
    for n in names.nodes:
        if not isinstance(n, ast.Expr) or not isinstance(n.value, ast.Call) or n.lineno not in added:
            continue
        name = dotted(n.value.func)
        own = name.removeprefix("self.")
        if name in coroutines or own != name and any(
                own in found and c.lineno <= n.lineno <= (c.end_lineno or 0) for c, found in methods):
            yield ("missing-await", n.lineno, f"`{name}` is async: without `await` this call never runs",
                   "add `await`, or keep the task if it should run beside this")


PLACE = re.compile(r"(?<!\{)\{([A-Za-z_]\w*)(?:\.\w+|\[[^\]{}]*\])*(?:![rsa])?(?::[^{}\s]*)?\}(?!\})")
SHOWN = re.compile(r"(?:^|\.)(?:print|debug|info|warning|warn|error|exception|critical|fail|exit|echo|secho|write|\w*(?:Error|Exception))$")


def python_interpolation(names: Python, added) -> Iterator[Hit]:
    for fn in names.functions:
        if not touched(fn, added):
            continue
        a = fn.args
        local = {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs)}
        local |= {n.id for n in own_nodes(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        for call in own_nodes(fn):
            if not isinstance(call, ast.Call) or not SHOWN.search(dotted(call.func)):
                continue
            for arg in call.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.lineno in added \
                        and (found := PLACE.findall(arg.value)) and set(found) <= local:
                    yield ("missing-interpolation", arg.lineno, f"prints the text `{{{found[0]}}}`, not its value: the string has no `f`",
                           "put `f` before the opening quote")


# --------------------------------------------------------------------------- JavaScript and TypeScript, read as text

JS_STOP = re.compile(r"//|/\*|['\"`{}]|(?<=[=(,:!&|?\[;{}\n])\s*(/)(?![/*])(?=(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/)")
JS_REGEX = re.compile(r"/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/")
JS_QUOTED = {q: re.compile(rf"{q}((?:\\.|[^{q}\\\n])*){q}") for q in "'\""}
JS_TEMPLATE = re.compile(r"(?:\\.|\$(?!\{)|[^`\\$])*", re.S)


class Script:
    """One JavaScript or TypeScript file. `code` has comments, strings and template text as spaces, `quoted` only
    comments and template text, so a position means the same in all three. `strings` lists the plain ones."""

    def __init__(self, text: str):
        self.text, self.strings = text, []
        hidden: list[tuple[int, int]] = []
        stack: list[bool] = []  # one entry per open brace: does it close a `${`
        i, quoted = 0, []
        while m := JS_STOP.search(text, i):
            at, i = m.start(), m.end()
            token = "/" if m[1] else m[0]
            if token == "//":
                end = text.find("\n", at)
                i = len(text) if end < 0 else end
                hidden.append((at, i))
            elif token == "/*":
                end = text.find("*/", at + 2)
                i = len(text) if end < 0 else end + 2
                hidden.append((at, i))
            elif token == "/":
                if r := JS_REGEX.match(text, m.start(1)):
                    i = r.end()
                    quoted.append((m.start(1) + 1, i - 1))
            elif token in "'\"":
                if s := JS_QUOTED[token].match(text, at):  # none: an apostrophe in JSX text
                    i = s.end()
                    self.strings.append((at, s[1]))
                    quoted.append((at + 1, i - 1))
            elif token == "{":
                stack.append(False)
            elif token == "`" or (stack and stack.pop()):
                end = t.end() if (t := JS_TEMPLATE.match(text, i)) else i
                hidden.append((i, end))
                i = end + 1
                if text.startswith("${", end):
                    stack.append(True)
                    i += 1
        self.quoted = blanked(text, hidden)
        self.code = blanked(self.quoted, quoted)


def blanked(text: str, spans: list[tuple[int, int]]) -> str:
    out, last = [], 0
    for a, b in spans:
        out += [text[last:a], re.sub(r"[^\n]", " ", text[a:b])]
        last = b
    return "".join([*out, text[last:]])


def line_at(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def closing(text: str, start: int) -> int:
    """Index after the bracket that closes the one at `start`; the end of the text when none does."""
    pair = {"(": ")", "{": "}", "[": "]"}
    depth, want = 0, (text[start], pair[text[start]])
    for i in range(start, len(text)):
        depth += (text[i] == want[0]) - (text[i] == want[1])
        if not depth:
            return i + 1
    return len(text)


IMPORT = re.compile(r"^[ \t]*import\s+(?:type\s+)?((?:[\w$]+\s*,?\s*)?(?:\{[^}]*\}|\*\s*as\s+[\w$]+)?)\s*from\s*['\"]([^'\"]+)['\"]", re.M)
KEEP_IMPORT = {"React", "h", "jsx", "Fragment", "_"}


def unused_imports(path: str, js: Script, added) -> Iterator[Hit]:
    if path.endswith(".d.ts"):
        return
    # an apostrophe in JSX text can look like the start of a string, so those files keep theirs
    rest = js.quoted if path.endswith(("x", "js")) else js.code
    lines = js.text.splitlines()
    found = list(IMPORT.finditer(js.quoted))
    for m in found:
        rest = rest[:m.start()] + re.sub(r"[^\n]", " ", m[0]) + rest[m.end():]
    for m in found:
        for part in re.finditer(r"(?:[\w$]+\s+as\s+)?([\w$]+)(?=\s*(?:,|\}|$|\{))", re.sub(r"\btype\s+(?=[\w$])", lambda t: " " * len(t[0]), m[1])):
            name = part[1]
            n = line_at(js.text, m.start(1) + part.start(1))
            if name in KEEP_IMPORT or n not in added or name == "type" or (n > 1 and "disable" in lines[n - 2]):
                continue
            if not re.search(rf"(?<![\w$]){re.escape(name)}(?![\w$])", rest) and not re.search(rf"@\w+\s+\{{?[^\n]*\b{re.escape(name)}\b", js.text):
                yield ("unused-import", n, f"`{name}` is imported and never used", "remove it from the import")


JVM_IMPORT = re.compile(r"^import\s+(?!static\b)[\w.]+\.(\w+)(?:\s+as\s+(\w+))?\s*;?\s*$")
KOTLIN_OPERATORS = {"getValue", "setValue", "provideDelegate", "invoke", "plus", "minus", "times", "div", "get", "set",
                    "contains", "iterator", "component1", "component2", "rangeTo", "plusAssign", "minusAssign", "not", "compareTo"}


def jvm_imports(lines: list[str], added) -> Iterator[Hit]:
    rest = "\n".join(l for l in lines if not l.startswith("import "))
    for n in added:
        m = JVM_IMPORT.match(lines[n - 1]) if n <= len(lines) else None
        name = m and (m[2] or m[1])
        if name and name not in KOTLIN_OPERATORS and not re.search(rf"\b{re.escape(name)}\b", rest):
            yield ("unused-import", n, f"`{name}` is imported and never used", "remove the import")


JS_TEST_OPEN = re.compile(r"(?<![\w.$])(?:it|test)(?:\.only|\.concurrent)?\s*\(\s*(['\"`])((?:\\.|(?!\1).)*)\1\s*,")
EXPECT = re.compile(r"(?<![\w.$])expect(?:\.soft)?\s*\(")
WEAK_MATCH = re.compile(r"\s*(?:\.toBeDefined\(\)|\.not\.toBe(?:Null|Undefined)\(\)|\.toBeInstanceOf\([^()]*\)|\.not\.toBe\((?:null|undefined)\))")


DOM = re.compile(r"(?:get|query|find)(?:All)?By|querySelector|getElement|locator|\.find\(")
ACTS = re.compile(r"\b(?:fireEvent|userEvent|user|act)\b")


def weak_expect(body: str, e: re.Match) -> bool:
    end = closing(body, e.end() - 1)
    what = body[e.end():end - 1].strip()
    if not WEAK_MATCH.match(body[end:]) or DOM.search(what):
        return False
    made = list(re.finditer(rf"\b(?:const|let)\s+{re.escape(what)}\s*=([^;]*)", body[:e.start()])) if re.fullmatch(r"\w+", what) else []
    # that an element was found is a real result, unless the test acted on it after finding it
    return not made or not DOM.search(made[-1][1]) or bool(ACTS.search(body, made[-1].end(), e.start()))


def js_tests(js: Script, added) -> Iterator[Hit]:
    code = js.code
    for m in EXPECT.finditer(code):
        end = closing(code, m.end() - 1)
        after = re.match(r"\s*\.(resolves|rejects)\b", code[end:end + 40])
        n = line_at(code, m.start())
        before = code[:m.start()].rstrip()
        if after and n in added and before.endswith((";", "{", "}")):
            yield ("missing-await", n, f"`expect(...).{after[1]}` is not awaited, so the test passes whatever happens",
                   "put `await` before `expect`")
    for m in JS_TEST_OPEN.finditer(js.quoted):
        a, b = m.start(), closing(code, code.index("(", m.start()))
        body = code[a:b]
        expects = list(EXPECT.finditer(body))
        if not expects or re.search(r"(?<!\w)(?:assert|verify|check)\w*\s*[.(]|expect\w+\(|toThrow|\bfail\(", body) or SMOKE.search(m[2].lower()):
            continue
        weak = all(weak_expect(body, e) for e in expects)
        n = line_at(code, a + expects[0].start())
        if weak and n in added and line_at(code, a) in added:
            yield ("weak-test", n, f"\"{m[2][:50]}\" passes for any result that is defined",
                   "assert the value it should return for this input")


SPY = re.compile(r"\b(?:jest|vi)\.spyOn\(\s*([\w$.]+)\s*,\s*['\"](\w+)['\"]\s*\)\s*\.mock(?:Return|Resolved|Rejected|Implementation)")


def js_mocked(js: Script, added) -> Iterator[Hit]:
    code = js.code
    for m in SPY.finditer(js.quoted):
        call = re.compile(rf"(?<![\w$.]){re.escape(m[1])}\.{re.escape(m[2])}\(")
        for e in EXPECT.finditer(code, m.end()):
            inner = code[e.end():closing(code, e.end() - 1)]
            n = line_at(code, e.start())
            if n in added and re.match(r"\s*(?:await\s+)?", inner) and call.match(re.sub(r"^\s*(?:await\s+)?", "", inner)) and n - line_at(code, m.start()) < 40:
                yield ("mocked-subject", n, f"`{m[2]}` is mocked in this test, so the assertion only checks the mock",
                       "call the real function, and mock only what it depends on")
                break


EFFECT = re.compile(r"(?<![\w.$])(?:React\.)?use(?:Layout)?Effect\(\s*(?:\(\)\s*=>|function\s*\(\))\s*\{")
STARTS = re.compile(r"(?<![\w$])(?:setInterval\(|(?:window|document)\.addEventListener\(|new\s+(?:WebSocket|EventSource|ResizeObserver|IntersectionObserver|MutationObserver)\()")


def effects(code: str, added) -> Iterator[Hit]:
    for m in EFFECT.finditer(code):
        body = code[m.end() - 1:closing(code, m.end() - 1)]
        s = STARTS.search(body)
        if s and not re.search(r"\breturn\b", body):
            n = line_at(code, m.end() - 1 + s.start())
            if n in added:
                yield ("effect-no-cleanup", n, f"`{s[0].strip('(')}` starts here and nothing stops it when the component goes",
                       "return a function from the effect that clears it")


ASYNC_EACH = re.compile(r"\.forEach\(\s*async\b")


def js_logic(js: Script, added) -> Iterator[Hit]:
    code = js.code
    for m in ASYNC_EACH.finditer(code):
        if (n := line_at(code, m.start())) in added:
            yield ("missing-await", n, "`forEach` does not wait for an async callback, so what follows runs first",
                   "use `for ... of` with `await`, or `await Promise.all(items.map(...))`")
    for at, value in js.strings:
        name = re.search(r"(?<!\\)(?<!\$)\$\{([A-Za-z_]\w*)[^{}]*\}", value)
        if name and (n := line_at(js.text, at)) in added \
                and re.search(rf"\b(?:const|let|var)\s+{name[1]}\b|[(,]\s*{name[1]}\s*[,:)=]", code):
            yield ("missing-interpolation", n, f"prints the text `${{{name[1]}}}`, not its value: these quotes do not fill it in",
                   "write the string with backticks")
    code_lines = code.splitlines()
    for n in added:
        if n >= len(code_lines) or not re.match(r"\s*(?:return|throw|break|continue)\b[^{(\[]*;\s*$|\s*(?:return|throw)\b.*;\s*$", code_lines[n - 1]):
            continue
        after = next((k for k in range(n, min(n + 4, len(code_lines))) if code_lines[k].strip()), None)
        if after is None:
            continue
        nxt = code_lines[after]
        indent = len(nxt) - len(nxt.lstrip())
        prev = next((code_lines[k] for k in range(n - 2, -1, -1) if code_lines[k].strip()), "")
        braceless = re.match(r"\s*(?:\}?\s*else\b|if\b|for\b|while\b)", prev) and not prev.rstrip().endswith("{") or prev.rstrip().endswith((")", "else", "=>"))
        if indent == len(code_lines[n - 1]) - len(code_lines[n - 1].lstrip()) and not braceless \
                and not re.match(r"\s*(?:[})\]]|case\b|default\b|function\b|async function\b|export\b|\w+:\s*$|type\b|interface\b)", nxt):
            yield ("unreachable-code", after + 1, "never runs: the line above always leaves first", "delete it, or move it above")


JSDOC = re.compile(r"/\*\*((?:(?!\*/).)*)\*/\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\s*\*?\s*[\w$]*\s*(?:<[^()]*>)?\s*\(|(?:const|let)\s+[\w$]+\s*=\s*(?:async\s*)?\()", re.S)


def jsdoc(text: str, added) -> Iterator[Hit]:
    for m in JSDOC.finditer(text):
        end = closing(text, m.end() - 1)
        sig = Script(text[m.end():end - 1]).code
        if re.search(r"[{\[]\s*[\w$]+\s*[,}:\]=]|\.\.\.|arguments", re.sub(r":\s*[^,()]*", ":", sig)) or not sig.strip() or "{" in sig:
            continue
        params = set(re.findall(r"(?:^|,)\s*([\w$]+)\s*(?=[?:,=]|$)", sig.strip()))
        for p in re.finditer(r"@param\s+(?:\{[^}]*\}\s*)?\[?([\w$]+)(?![\w$.])", m[1]):
            n = line_at(text, m.start(1) + p.start(1))
            if p[1] not in params and n in added:
                yield ("doc-mismatch", n, f"the comment describes `{p[1]}`, which the function does not take",
                       "remove it, or name the parameter that replaced it")


# --------------------------------------------------------------------------- Go

GO_FUNC = re.compile(r"^func\b[^\n]*\{\s*$", re.M)
GO_RESPONSE = re.compile(r"^\s*(\w+)\s*,\s*\w+\s*:?=\s*(?:http\.(?:Get|Post|PostForm|Head)|[\w.]*[cC]lient(?:\(\))?\.(?:Do|Get|Post|PostForm|Head))\((?!ctx)", re.M)


def go_bodies(code: str, added) -> Iterator[Hit]:
    if '"net/http"' not in code:
        return
    for f in GO_FUNC.finditer(code):
        start = code.rindex("{", f.start(), f.end())
        body = code[start:closing(code, start)]
        for m in GO_RESPONSE.finditer(body):
            v = m[1]
            n = line_at(code, start + m.start(1))
            if v != "_" and n in added and not re.search(rf"\b{v}\.Body\.Close\b|\breturn\s+[^\n]*\b{v}\b(?!\.)|[(,]\s*{v}\s*[,)]|\b{v}\.Body\s*[,)]\s*$|=\s*{v}\s*$", body):
                yield ("unclosed-body", n, f"the body of `{v}` is never closed, so its connection leaks",
                       f"add `defer {v}.Body.Close()` after the error check")


# --------------------------------------------------------------------------- the whole repository

FRAMEWORK = re.compile(r"^(?:main|setup|teardown|setUp|tearDown|handler|lambda_handler|app|run|pytest_\w+|visit_\w+|do_[A-Z]+|on_\w+|test\w*"
                       r"|GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|loader|action|meta|links|headers|middleware|config|register|default|proxy|instrumentation"
                       r"|generate(?:Metadata|StaticParams|Viewport)|getServerSideProps|getStatic(?:Props|Paths)|upgrade|downgrade|forward|up|down)$")
JS_DEF = re.compile(r"^(export\s+)?(?:async\s+)?(?:function\s*\*?\s*([\w$]+)|const\s+([\w$]+)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[\w$]+)\s*(?::[^=]+)?=>)", re.M)


def new_functions(lang: str, tree: ast.Module | None, code: str, added) -> list[tuple[str, int]]:
    if tree is not None:
        exported = {e.value for n in tree.body if isinstance(n, ast.Assign) and dotted(n.targets[0]) == "__all__"
                    for e in ast.walk(n.value) if isinstance(e, ast.Constant)}
        return [(n.name, n.lineno) for n in tree.body if isinstance(n, FUNCS) and n.lineno in added
                and not n.decorator_list and n.name not in exported]
    if lang in JS:
        return [(m[2] or m[3], line_at(code, m.start(2) if m[2] else m.start(3))) for m in JS_DEF.finditer(code)
                if line_at(code, m.start()) in added]
    return []


def unused_functions(lang: str, tree: ast.Module | None, code: str, added, uses: Callable[[str], int]) -> Iterator[Hit]:
    for name, n in new_functions(lang, tree, code, added):
        if not FRAMEWORK.match(name) and not name.startswith("__") and uses(name) == 1:
            yield ("unused-function", n, f"nothing in the repository calls or tests `{name}`",
                   "call it where it is needed, or delete it")


# --------------------------------------------------------------------------- files that are not part of the project

NOTE = re.compile(r"[A-Z0-9][_-](?:SUMMARY|IMPLEMENTATION|FIX(?:ES)?|INVESTIGATION|VERIFICATION|OPTIMIZATIONS?|REFACTORING|COMPLETED?|PROGRESS"
                  r"|CHANGES|FINDINGS|ANALYSIS|TASK|REPORT|HANDOFF|ISSUE|RESULTS)\.(?:md|txt)$")
LEFT = re.compile(r"(?:^|/)(?:[=<>][\w.=]+|nohup\.out|coverage\.xml|\.coverage|pytest-report\.xml|core|\.DS_Store|Thumbs\.db"
                  r"|[^/]+\.(?:orig|rej|bak|swp|log|tmp|pyc|sqlite-(?:shm|wal)|db-(?:shm|wal)|prof|heapsnapshot))$")
LOCKS = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "bun.lock"}


def stray_file(path: str, siblings: set[str]) -> tuple[str, str] | None:
    """(message, hint) when a new file looks left behind by the work; `siblings` are the files beside it."""
    folder, _, name = path.rpartition("/")
    if LEFT.search(path) and "fixture" not in path and "testdata" not in path and not folder.startswith("test"):
        return f"`{name}` is output of a tool, not source", "delete it and add the pattern to .gitignore"
    if NOTE.search(name) and name == name.upper().replace(".MD", ".md").replace(".TXT", ".txt"):
        return f"`{name}` reads like a note about this work, not a document of the project", \
               "delete it, and put what readers need into the pull request or the docs"
    if not folder and re.match(r"(?:test|debug|check|verify|tmp|temp|scratch|repro)_\w+\.(?:py|js|mjs|ts|sh)$", name):
        return f"`{name}` in the top folder looks like a scratch script", "delete it, or move it to the tests"
    if name in LOCKS and (other := (siblings & LOCKS) - {name}):
        return f"the project already locks its packages with `{sorted(other)[0]}`", f"delete `{name}` and use the project's package manager"
    return None


# --------------------------------------------------------------------------- entry

def defect_checks(path: str, lang: str, added: dict[int, str] | set[int], lines: list[str], is_test: bool,
                  uses: Callable[[str], int] | None = None) -> list[Hit]:
    """`uses(name)` counts the lines of the repository that hold the name; None skips the checks that need it."""
    import facts  # here, because all three build on this module
    import slips
    import traps
    text = "\n".join(lines)
    out: list[Hit] = []
    out += comment_mismatches(lines, lang, added)
    tree, code, module, js = None, "", None, None
    if lang == "python":
        try:
            with warnings.catch_warnings():  # an odd escape in the file is not this tool's message
                warnings.simplefilter("ignore")
                tree = ast.parse(text)
        except (SyntaxError, ValueError):
            return out
        module = Python(tree)
        if not path.endswith(".pyi"):
            out += unknown_attributes(module, added)
        out += doc_mismatches(module, added)
        out += python_logic(module, added)
        out += missing_awaits(module, added)
        out += python_interpolation(module, added)
        if is_test:
            out += mocked_subjects(module, added)
            out += weak_tests(module, added)
    elif lang in JS:
        js = Script(text)
        code = js.code
        out += unused_imports(path, js, added)
        out += js_logic(js, added)
        out += jsdoc(text, added)
        out += effects(code, added)
        if is_test:
            out += js_tests(js, added)
            out += js_mocked(js, added)
    elif lang in ("java", "kotlin"):
        out += jvm_imports(lines, added)
    elif lang == "go":
        out += go_bodies(re.sub(r"(?m)//.*$", "", text), added)
    out += traps.trap_checks(lang, added, lines, is_test, module, js)
    out += slips.slip_checks(lang, added, lines, is_test, module, js)
    out += facts.fact_checks(lang, added, lines, is_test, module, js)
    if uses and not is_test and lang in ("python", *JS):
        out += unused_functions(lang, tree, code, added, uses)
    return sorted(set(out), key=lambda h: h[1])
