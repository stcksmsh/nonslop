"""Plants one small fault at a time in the old code, to measure how many of them the generated inputs would notice."""
import ast
import contextlib
import dataclasses
import random
import types
from collections.abc import Iterator

from . import sources
from .project import Compiled

COMPARE = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
           ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is}
ARITHMETIC = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Add, ast.Div: ast.Mult, ast.FloorDiv: ast.Div,
              ast.Mod: ast.FloorDiv, ast.Pow: ast.Mult, ast.BitAnd: ast.BitOr, ast.BitOr: ast.BitAnd,
              ast.BitXor: ast.BitOr, ast.LShift: ast.RShift, ast.RShift: ast.LShift}
OTHER_CALL = {"min": "max", "max": "min", "any": "all", "all": "any", "sorted": "list", "reversed": "list",
              "list": "", "tuple": "list", "set": "list", "dict": "", "frozenset": "list", "abs": "", "int": "",
              "float": "", "round": "", "str": "", "iter": "", "deepcopy": "copy"}
OTHER_METHOD = {"strip": "lstrip", "rstrip": "strip", "lstrip": "strip", "lower": "", "upper": "", "copy": "",
                "startswith": "endswith", "endswith": "startswith", "find": "rfind", "rfind": "find",
                "split": "rsplit", "rsplit": "split", "partition": "rpartition", "rpartition": "partition",
                "casefold": "lower", "append": "remove", "popleft": "pop", "setdefault": "get", "isdigit": "isalnum",
                "isalpha": "isalnum", "update": "__len__", "extend": "append", "match": "search", "fullmatch": "match",
                "search": "match"}
ERRORS = {"ValueError": "TypeError", "KeyError": "LookupError", "IndexError": "LookupError", "TypeError": "ValueError"}
KINDS = {
    "compare": "comparison turned round or off by one", "logic": "and/or/not changed", "arithmetic": "other operator",
    "number": "number changed", "text": "text constant changed", "flag": "True and False swapped",
    "condition": "condition always true or false", "return": "result thrown away", "lost step": "statement removed",
    "call": "other built-in or method, copy not made", "argument": "keyword argument dropped", "slice": "slice bound moved",
    "loop": "loop ends early, starts late or runs backwards", "error": "other exception or message",
}


@dataclasses.dataclass
class Mutant:
    kind: str
    line: int
    owner: str
    before: str
    after: str
    parent: ast.AST = dataclasses.field(repr=False)
    field: str
    index: int | None
    node: ast.AST = dataclasses.field(repr=False)

    def text(self) -> str:
        return f"line {self.line}: {self.before} -> {self.after}"


def constant_changes(node: ast.Constant) -> list[tuple[str, ast.expr]]:
    value = node.value
    if isinstance(value, bool):
        return [("flag", ast.Constant(not value))]
    if isinstance(value, int):
        return [("number", ast.Constant(value + 1)), ("number", ast.Constant(value - 1))]
    if isinstance(value, float):
        return [("number", ast.Constant(value * 2 + 1.0)), ("number", ast.Constant(value * 1.001))]
    if isinstance(value, (str, bytes)):
        longer = value + "X" if isinstance(value, str) else value + b"X"
        return [("text", ast.Constant(longer)), *([("text", ast.Constant(value[1:]))] if value else [])]
    return []


def call_changes(node: ast.Call) -> list[tuple[str, ast.expr]]:
    found = []
    if isinstance(node.func, ast.Name) and node.func.id in OTHER_CALL and node.args:
        other = OTHER_CALL[node.func.id]
        if other or len(node.args) == 1:
            keywords = [] if node.func.id in ("sorted", "reversed") else node.keywords
            found.append(("call", ast.Call(ast.Name(other, ast.Load()), node.args, keywords) if other else node.args[0]))
        if node.func.id == "range" or node.func.id == "sorted":
            found.append(("loop", ast.Call(ast.Name("reversed", ast.Load()), [node], [])))
    if isinstance(node.func, ast.Attribute) and node.func.attr in OTHER_METHOD and not (
            node.func.attr in ("split", "rsplit") and len(node.args) + len(node.keywords) < 2):  # both sides are the same
        other = OTHER_METHOD[node.func.attr]
        if other:
            func = ast.Attribute(node.func.value, other, ast.Load())
            found.append(("call", ast.Call(func, [] if other == "__len__" else node.args, node.keywords)))
        elif not node.args:
            found.append(("call", node.func.value))
    for index, keyword in enumerate(node.keywords):
        if keyword.arg:
            found.append(("argument", ast.Call(node.func, node.args,
                                               node.keywords[:index] + node.keywords[index + 1:])))
    return found


def expression_changes(node: ast.expr) -> list[tuple[str, ast.expr]]:
    if isinstance(node, ast.Compare):
        found: list[tuple[str, ast.expr]] = [
                 ("compare", ast.Compare(node.left, [COMPARE[type(op)]() if i == n else op for i, op in
                                                     enumerate(node.ops)], node.comparators))
                 for n in range(len(node.ops))]
        if len(node.ops) == 1 and isinstance(node.ops[0], (ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
            other = {ast.Lt: ast.Gt, ast.LtE: ast.GtE, ast.Gt: ast.Lt, ast.GtE: ast.LtE}[type(node.ops[0])]
            found.append(("compare", ast.Compare(node.left, [other()], node.comparators)))
        return found
    if isinstance(node, ast.BoolOp):
        other = ast.Or() if isinstance(node.op, ast.And) else ast.And()
        less = [node.values[:n] + node.values[n + 1:] for n in range(len(node.values))]
        return [("logic", ast.BoolOp(other, node.values)),
                *(("logic", ast.BoolOp(node.op, rest) if len(rest) > 1 else rest[0]) for rest in less)]
    if isinstance(node, ast.BinOp) and type(node.op) in ARITHMETIC:
        return [("arithmetic", ast.BinOp(node.left, ARITHMETIC[type(node.op)](), node.right))]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.USub)):
        if isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant):
            return []
        return [("logic" if isinstance(node.op, ast.Not) else "arithmetic", node.operand)]
    if isinstance(node, ast.IfExp):
        return [("condition", node.body), ("condition", node.orelse)]
    if isinstance(node, ast.Constant):
        return constant_changes(node)
    if isinstance(node, ast.Call):
        return call_changes(node)
    return []


def one_more(node: ast.expr) -> ast.expr:
    return ast.BinOp(node, ast.Add(), ast.Constant(1))


def slice_changes(node: ast.Slice) -> list[tuple[str, ast.expr]]:
    found: list[tuple[str, ast.expr]] = []
    if node.lower is not None:
        found += [("slice", ast.Slice(other, node.upper, node.step)) for other in (one_more(node.lower), None)]
    if node.upper is not None:
        found += [("slice", ast.Slice(node.lower, other, node.step)) for other in (one_more(node.upper), None)]
    return found


def statement_changes(node: ast.stmt) -> list[tuple[str, ast.stmt]]:
    if isinstance(node, (ast.If, ast.While)):
        always = [] if isinstance(node, ast.While) else [True]
        return [("condition", type(node)(ast.Constant(value), node.body, node.orelse)) for value in [*always, False]
                if not isinstance(node.test, ast.Constant)]
    if isinstance(node, ast.Return) and node.value is not None and not (
            isinstance(node.value, ast.Constant) and node.value.value is None):
        return [("return", ast.Return(ast.Constant(None)))]
    if isinstance(node, ast.For):
        everything = ast.Call(ast.Name("list", ast.Load()), [node.iter], [])
        parts = {"last": ast.Slice(None, ast.Constant(-1), None), "first": ast.Slice(ast.Constant(1), None, None),
                 "back": ast.Slice(None, None, ast.Constant(-1))}
        return [("loop", ast.For(node.target, ast.Subscript(everything, part, ast.Load()), node.body, node.orelse))
                for part in parts.values()]
    if isinstance(node, ast.Break):
        return [("loop", ast.Continue())]
    if isinstance(node, ast.Continue):
        return [("loop", ast.Break()), ("lost step", ast.Pass())]
    if isinstance(node, ast.Raise) and node.exc is not None:
        found: list[tuple[str, ast.stmt]] = [("lost step", ast.Pass())]
        if isinstance(node.exc, ast.Call) and isinstance(node.exc.func, ast.Name) and node.exc.func.id in ERRORS:
            other = ast.Name(ERRORS[node.exc.func.id], ast.Load())
            found.append(("error", ast.Raise(ast.Call(other, node.exc.args, node.exc.keywords), node.cause)))
        return found
    if isinstance(node, ast.AugAssign) and type(node.op) in ARITHMETIC:
        other = ast.AugAssign(node.target, ARITHMETIC[type(node.op)](), node.value)
        return [("lost step", ast.Pass()), ("arithmetic", other)]
    if isinstance(node, (ast.AugAssign, ast.Delete)) or (
            isinstance(node, ast.Expr) and not isinstance(node.value, (ast.Constant, ast.Yield, ast.YieldFrom))):
        return [("lost step", ast.Pass())]
    if isinstance(node, ast.Assign) and all(isinstance(t, (ast.Attribute, ast.Subscript)) for t in node.targets):
        return [("lost step", ast.Pass())]
    return []


def skipped(node: ast.AST) -> set[str]:
    """Fields that are not behaviour: annotations and docstrings."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return {"returns", "type_params"}
    return {"annotation"} if isinstance(node, (ast.arg, ast.AnnAssign)) else set()


def never_runs(node: ast.AST) -> bool:
    """`if 0:` and `if 0 and ...` switch code off; a fault in there cannot be noticed."""
    test = node.test if isinstance(node, (ast.If, ast.While)) else node
    first = test.values[0] if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And) else test
    return isinstance(node, (ast.If, ast.While)) and isinstance(first, ast.Constant) and not first.value


def last_steps(tree: ast.AST) -> set[int]:
    """The `continue` statements after which the loop would go round again anyway."""
    found: set[int] = set()

    def tail(body: list[ast.stmt]) -> None:
        if body and isinstance(body[-1], ast.Continue):
            found.add(id(body[-1]))
        elif body and isinstance(body[-1], ast.If):
            tail(body[-1].body)
            tail(body[-1].orelse)
    for node in ast.walk(tree):
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            tail(node.body)
    return found


def candidates(tree: ast.Module, focus: set[str]) -> list[Mutant]:
    """Every fault that could be planted in the definitions named in `focus`."""
    found: list[Mutant] = []
    known = sources.definitions(tree)
    harmless = last_steps(tree)

    def offer(owner: str, parent: ast.AST, field: str, index: int | None,
              node: ast.stmt | ast.expr) -> None:
        changes = slice_changes(node) if isinstance(node, ast.Slice) else \
            statement_changes(node) if isinstance(node, ast.stmt) else \
            expression_changes(node) if isinstance(node, ast.expr) and isinstance(
                getattr(node, "ctx", ast.Load()), ast.Load) else []
        if isinstance(node, ast.Delete) and not isinstance(parent, ast.ClassDef) and all(
                isinstance(target, ast.Name) for target in node.targets):
            return  # forgetting to drop a local name changes nothing
        if id(node) in harmless:
            changes = [c for c in changes if c[0] != "lost step"]
        if isinstance(parent, ast.MatchValue):
            changes = [c for c in changes if isinstance(c[1], ast.Constant)]
        for kind, other in changes:
            found.append(Mutant(kind, node.lineno, owner, short(node), short(other), parent, field, index, other))

    def visit(owner: str, node: ast.AST) -> None:
        ignored = skipped(node)
        for field, value in ast.iter_fields(node):
            if field in ignored or isinstance(node, ast.JoinedStr):
                continue
            for index, child in enumerate(value) if isinstance(value, list) else [(None, value)]:
                if not isinstance(child, ast.AST):
                    continue
                if isinstance(child, ast.Expr) and isinstance(child.value, ast.Constant):
                    continue
                if isinstance(child, ast.keyword) and child.arg == "maxsize":
                    continue  # the size of a cache shows only in speed
                if never_runs(child):
                    visit(owner, ast.Module(vars(child)["orelse"], []))  # the same list, so its faults land in the tree
                    continue
                name = f"{owner}.{child.name}".lstrip(".") if isinstance(child, sources.DEFINITIONS) else ""
                if name in known and known[name] is child:
                    continue  # it is in the focus itself or it has not changed
                if isinstance(child, (ast.stmt, ast.expr)):
                    offer(owner, node, field, index, child)
                visit(owner, child)
    for name in sorted(focus):
        if name in known or not name:  # the empty name stands for the code outside all definitions
            visit(name, known[name] if name else tree)
    return found


def short(node: ast.AST) -> str:
    text = " ".join(ast.unparse(ast.fix_missing_locations(node)).split()) if not isinstance(node, ast.Pass) else "nothing"
    return text if len(text) <= 90 else text[:87] + "..."


def essence(code: types.CodeType) -> tuple:
    """What a code object does, without line numbers."""
    return (code.co_code, code.co_names, code.co_varnames, code.co_flags, code.co_exceptiontable,
            tuple(essence(c) if isinstance(c, types.CodeType) else (type(c), repr(c)) for c in code.co_consts))


@contextlib.contextmanager
def fault_in(mutant: Mutant) -> Iterator[None]:
    """The tree has this one fault for as long as the block runs."""
    held = getattr(mutant.parent, mutant.field)
    original = held if mutant.index is None else held[mutant.index]
    ast.copy_location(mutant.node, original)
    for part in ast.walk(mutant.node):
        if "lineno" in part._attributes and not hasattr(part, "lineno"):
            ast.copy_location(part, original)
    try:
        if mutant.index is None:
            setattr(mutant.parent, mutant.field, mutant.node)
        else:
            held[mutant.index] = mutant.node
        yield
    finally:
        if mutant.index is None:
            setattr(mutant.parent, mutant.field, original)
        else:
            held[mutant.index] = original


def compiled(tree: ast.Module, mutant: Mutant, source: str, path: str) -> Compiled | None:
    """The module with this one fault, or None when it does not compile."""
    try:
        with fault_in(mutant):
            return Compiled(compile(tree, path, "exec", dont_inherit=True), source)
    except (SyntaxError, ValueError, TypeError):
        return None


def planted(source: str, path: str, focus: set[str], most: int, seed: int) -> list[tuple[Mutant, Compiled]]:
    return chosen(ast.parse(source), source, path, focus, most, seed)


def chosen(tree: ast.Module, source: str, path: str, focus: set[str], most: int, seed: int) -> list[tuple[Mutant, Compiled]]:
    """Up to `most` faults that change the compiled code, spread evenly over the definitions and the kinds of fault."""
    whole = essence(compile(tree, path, "exec", dont_inherit=True))
    groups: dict[tuple[str, str], list[Mutant]] = {}
    for mutant in candidates(tree, focus):
        groups.setdefault((mutant.owner, mutant.kind), []).append(mutant)
    order = random.Random(seed)
    for group in groups.values():
        order.shuffle(group)
    found, seen = [], {whole}
    while groups and len(found) < most:
        for key in list(groups):
            if len(found) >= most:
                break
            mutant = groups[key].pop()
            if not groups[key]:
                del groups[key]
            code = compiled(tree, mutant, source, path)
            if code is not None and (kept := essence(code.code)) not in seen:
                seen.add(kept)
                found.append((mutant, code))
    return found


def planted_text(source: str, most: int, seed: int) -> list[tuple[Mutant, str]]:
    """Like planted, for a whole program: the code outside definitions counts too, and each fault comes as a file."""
    try:
        tree = ast.parse(source)
        found = chosen(tree, source, "program", {"", *sources.definitions(tree)}, most, seed)
    except (SyntaxError, ValueError):
        return []
    out, first = [], source.partition("\n")[0] + "\n" if source.startswith("#!") else ""
    for mutant, _ in found:
        with fault_in(mutant):
            out.append((mutant, first + ast.unparse(tree)))
    return out
