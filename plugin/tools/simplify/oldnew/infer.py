"""What kind of values each parameter wants: from annotations, defaults, how the code uses it, and its name.

A shape is a tuple: ("int",) ("float",) ("str",) ("bytes",) ("bool",) ("none",) ("any",) ("list", s) ("set", s)
("fset", s) ("iter", s) ("tuple", (s, ...)) ("vtuple", s) ("dict", k, v) ("record", ((key, s), ...)) ("fn",) ("path",)
("file",) ("object", class name) ("std", name) ("pick", (recipe, ...)) ("or", (s, ...)) ("json",) ("match", regex)
("path", s) ("file", s) and ("std", "Path", s) when it is known how the content is used, ("json", s) for JSON of an s
("chars", (character, ...)) for text made mostly of those characters, ("same", name) for a type variable.
"""
import ast
import collections
import collections.abc
import enum
import inspect
import re
import types
import typing
from typing import Any

from .recipes import from_value

ANY = ("any",)
STR, INT, FLOAT, BYTES, BOOL, NONE = ("str",), ("int",), ("float",), ("bytes",), ("bool",), ("none",)
SIMPLE = {int: INT, float: FLOAT, str: STR, bytes: BYTES, bytearray: BYTES, bool: BOOL, type(None): NONE,
          complex: FLOAT, object: ANY, typing.Any: ANY, None: NONE}
STD = {"Decimal", "Fraction", "date", "datetime", "timedelta", "Path", "PurePath", "PosixPath", "UUID", "Pattern"}
METHODS = {
    "str": "split strip lstrip rstrip lower upper title startswith endswith encode replace splitlines partition "
           "rpartition rsplit isdigit isalpha isalnum isspace isupper islower capitalize casefold swapcase ljust rjust "
           "center zfill format join expandtabs translate removeprefix removesuffix isidentifier",
    "bytes": "decode hex", "list": "append extend insert sort reverse",
    "dict": "items keys values get setdefault update popitem",
    "set": "add discard union intersection difference issubset issuperset symmetric_difference",
    "file": "read readline readlines write seek tell close flush", "date": "isoformat strftime toordinal weekday",
    "float": "is_integer", "fn": "__name__ __doc__ __wrapped__",
}
METHOD_KIND = {name: kind for kind, names in METHODS.items() for name in names.split()}
NAMES = (
    (r"(text|string|s|line|word|msg|message|prefix|suffix|sep|delim\w*|label|title|char|ch|c|pattern|pat|template|"
     r"source|src|\w*_?(name|str|text|string|line|id|char|sep|word))", STR),
    (r"(n|m|i|j|k|num|count|size|width|height|index|idx|limit|depth|length|len|offset|start|stop|end|step|lo|hi|pos|"
     r"port|year|month|day|hour|minute|(max|min|num|n)_\w+|\w+_(size|count|len|length|width|index|limit|depth))", INT),
    (r"(x|y|z|value|val|a|b|ratio|rate|scale|factor|amount|price|r|g|h|l|v|t|ttl|timeout|seconds|\w*_?time|now)",
     ("or", (INT, FLOAT))),
    (r"(path|file_?name|filepath|fname|directory|folder|\w+_(path|dir|file))", ("path",)),
    (r"(fp|stream|fileobj|instream|handle)", ("file",)),
    (r"(items|values|seq|sequence|iterable|iterables|data|xs|ys|lst|rows|elements|numbers|nums|array|arr|heap|"
     r"\w+_list|names|words|lines|args)", ("list", ANY)),
    (r"(d|dct|mapping|options|opts|config|headers|params|kwargs|env|attrs|table|\w+_(map|dict))", ("dict", STR, ANY)),
    (r"(func|function|fn|f|callback|predicate|pred|handler|transform|cmp|default_factory|factory|action)", ("fn",)),
    (r"(k|key|item|elem|element|node|tag|token|\w+_key)", ("or", (STR, INT))),
    (r"(flag|verbose|strict|reverse|recursive|force|posix|ascii|((is|has|use|allow|include|keep|with)_\w+))", BOOL),
)


def either(shapes: list[tuple]) -> tuple:
    flat = [part for shape in shapes for part in (shape[1] if shape[0] == "or" else (shape,))]
    unique = tuple(dict.fromkeys(flat))
    return unique[0] if len(unique) == 1 else ("or", unique) if unique else ANY


def from_annotation(hint: Any, classes: dict[type, str], depth: int = 0) -> tuple:
    """The shape of a resolved type hint. `classes` names the classes of the module under test."""
    if depth > 5 or hint in (inspect.Parameter.empty, typing.Any, typing.Self):
        return ANY
    if isinstance(hint, type) and hint in SIMPLE or hint is None:
        return SIMPLE[hint]
    origin, args = typing.get_origin(hint), typing.get_args(hint)

    def inner(index: int = 0) -> tuple:
        return from_annotation(args[index], classes, depth + 1) if index < len(args) else ANY
    if origin in (typing.Union, types.UnionType):
        return either([from_annotation(arg, classes, depth + 1) for arg in args])
    if origin is typing.Literal:
        return ("pick", tuple(from_value(arg) for arg in args))
    if origin in (typing.Annotated, typing.Final, typing.ClassVar, typing.Required, typing.NotRequired):
        return inner()
    if isinstance(hint, typing.TypeVar):
        choices = hint.__constraints__ or ((hint.__bound__,) if hint.__bound__ else ())
        return either([from_annotation(c, classes, depth + 1) for c in choices]) if choices else ("same", hint.__name__)
    if isinstance(hint, typing.NewType):
        return from_annotation(hint.__supertype__, classes, depth + 1)
    kind = origin or hint
    return class_shape(kind, args, classes, inner) if isinstance(kind, type) else ANY


def class_shape(kind: type, args: tuple, classes: dict[type, str], inner: collections.abc.Callable) -> tuple:
    if kind in classes:
        return enum_shape(kind, classes) or ("object", classes[kind])
    if kind is type:
        return ("pick", (("ref", "builtins:int"), ("ref", "builtins:str"), ("ref", "builtins:list")))
    if kind is tuple:
        if len(args) == 2 and args[1] is Ellipsis:
            return ("vtuple", inner())
        return ("tuple", tuple(map(inner, range(len(args))))) if args else ("vtuple", ANY)
    if kind is collections.abc.Callable:
        return ("fn",)
    return standard_shape(kind, inner)


def standard_shape(kind: type, inner: collections.abc.Callable) -> tuple:
    abc = collections.abc
    if kind.__name__ in STD:
        return ("std", kind.__name__)
    if kind.__module__ in ("typing", "io", "_io") and "IO" in kind.__name__:
        return ("file",)
    if issubclass(kind, (dict, abc.Mapping)):
        return ("dict", inner(), inner(1))
    if issubclass(kind, frozenset):
        return ("fset", inner())
    if issubclass(kind, abc.Set):
        return ("set", inner())
    if kind in (abc.Iterator, abc.Generator):
        return ("iter", inner())
    if kind in (abc.Iterable, abc.Collection):
        return ("or", (("list", inner()), ("iter", inner()), ("vtuple", inner())))
    if issubclass(kind, abc.Sequence) or kind is collections.deque:
        return ("or", (("list", inner()), ("vtuple", inner()))) if kind is abc.Sequence else ("list", inner())
    if kind.__name__ in ("PathLike",):
        return ("path",)
    if kind.__module__ == "numbers" or kind.__name__ in ("SupportsInt", "SupportsFloat", "SupportsIndex"):
        return ("or", (INT, FLOAT))
    return ANY


def enum_shape(kind: type, classes: dict[type, str]) -> tuple | None:
    if not issubclass(kind, enum.Enum):
        return None
    return ("pick", tuple(("ref", f":{classes[kind]}.{name}") for name in list(kind.__members__)[:20]))


class Clue:
    """Evidence about one value, and about the values inside it."""

    def __init__(self) -> None:
        self.kinds: collections.Counter[str] = collections.Counter()
        self.members: set[str] = set()
        self.picks: dict[Any, None] = {}
        self.keys: dict[str, Clue] = {}
        self.given_to: list[tuple[str, int | str]] = []
        self.pair: list[Clue] = []
        self.regexes: list[str] = []
        self.mapped = False  # looked up with keys that come from the value itself or were found to be in it
        self._inside: Clue | None = None
        self.content: Clue | None = None  # of the file a path or a stream leads to
        self.parsed: Clue | None = None  # what the text says when it is read as JSON

    @property
    def inside(self) -> "Clue":
        self._inside = self._inside or Clue()
        return self._inside

    def read(self) -> "Clue":
        self.content = self.content or Clue()
        return self.content

    def parse(self) -> "Clue":
        self.parsed = self.parsed or Clue()
        self.kinds["json"] += 3
        return self.parsed


SAME_TEXT = {"lower", "upper", "casefold", "strip", "lstrip", "rstrip"}  # what the result is compared with fits the text
NUMBER_CALLS = {"range", "abs", "round", "divmod", "chr", "bin", "hex", "math"}
LOOPING_CALLS = {"list", "tuple", "sorted", "enumerate", "iter", "reversed", "min", "max", "sum", "any", "all", "map",
                 "filter", "zip", "set", "frozenset", "join", "chain", "extend", "deque", "Counter", "reduce", "islice",
                 "next"}
CLASS_KINDS = {"str": "str", "int": "int", "float": "float", "bytes": "bytes", "bool": "bool", "list": "list",
               "tuple": "vtuple", "dict": "dict", "set": "set", "frozenset": "fset", "Mapping": "dict",
               "Sequence": "list", "Iterable": "list", "bytearray": "bytes", "complex": "float", "Number": "int",
               "Path": "path", "PathLike": "path", "basestring": "str", "Iterator": "iter", "date": "date",
               "datetime": "date"}


class Usage(ast.NodeVisitor):
    """Collects clues for the parameters of one function from its body."""

    def __init__(self, names: dict[str, Clue], attributes: dict[str, Clue], receiver: str | None,
                 body: list[ast.stmt]) -> None:
        self.names, self.attributes, self.receiver = names, attributes, receiver
        self.counters = {name.id for statement in body for node in ast.walk(statement)
                         if isinstance(node, (ast.For, ast.comprehension)) and isinstance(node.iter, ast.Call)
                         and dotted_name(node.iter.func) in ("range", "enumerate")
                         for name in (node.target.elts[:1] if isinstance(node.target, ast.Tuple) else [node.target])
                         if isinstance(name, ast.Name)}
        self.emptied = {target.id for statement in body for node in ast.walk(statement)
                        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                        and node.value.value is None for target in node.targets if isinstance(target, ast.Name)}
        self.lookups = {(ast.dump(node.value), ast.unparse(node.slice)) for statement in body
                        for node in ast.walk(statement) if isinstance(node, ast.Subscript)}

    def looked_up(self, owner: ast.AST, key: ast.AST) -> bool:
        """Whether the code reads owner[key] for a name `key`."""
        return isinstance(key, ast.Name) and (ast.dump(owner), key.id) in self.lookups

    def counted(self, key: ast.AST) -> bool:
        """Whether an index is a whole number, so that the value is a sequence and not a mapping."""
        return isinstance(key, (ast.BinOp, ast.UnaryOp)) or (isinstance(key, ast.Name) and key.id in self.counters) or (
            isinstance(key, ast.Constant) and type(key.value) is int)

    def clue(self, node: ast.AST) -> Clue | None:
        """The clue an expression stands for, when it is a parameter or a part of one."""
        if isinstance(node, ast.Name):
            return self.names.get(node.id)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == self.receiver:
            return self.attributes.setdefault(node.attr, Clue())
        if isinstance(node, ast.Subscript) and not isinstance(node.slice, ast.Slice):
            owner = self.clue(node.value)
            if owner is None:
                return None
            if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                owner.kinds["dict"] += 2
                owner.mapped = True
                return owner.keys.setdefault(node.slice.value, Clue())
            return owner.inside
        if isinstance(node, (ast.NamedExpr, ast.Starred)):
            return self.clue(node.value)
        if isinstance(node, ast.BoolOp):
            return self.clue(node.values[0])
        return self.result_clue(node) if isinstance(node, ast.Call) else None

    def result_clue(self, node: ast.Call) -> Clue | None:
        """What the result of a call says about a parameter: the same value changed a little, a part of it, or the
        content of the file it names."""
        name = dotted_name(node.func)
        first = node.args[0] if node.args else None
        if first is not None and name in ("iter", "list", "tuple", "sorted", "reversed", "set", "deque", "open", "Path",
                                          "pathlib.Path"):
            return self.clue(first)
        if first is not None and name in ("json.load", "json.loads"):
            source = self.clue(first)
            return source and (source.read() if name == "json.load" else source).parse()
        if not isinstance(node.func, ast.Attribute):
            return None
        method, owner = node.func.attr, node.func.value
        if method in SAME_TEXT or method == "open":
            return self.clue(owner)
        if method in ("read", "read_text"):
            source = self.clue(owner)
            if source and method == "read_text":
                source.kinds["path"] += 2
            return source and source.read()
        if method in ("get", "pop", "setdefault") and isinstance(first, ast.Constant) and isinstance(first.value, str):
            source = self.clue(owner)
            return source and source.keys.setdefault(first.value, Clue())
        return None

    def note(self, node: ast.AST, kind: str, amount: int = 1) -> None:
        clue = self.clue(node)
        if clue is not None:
            clue.kinds[kind] += amount

    def bind(self, target: ast.AST | None, source: Clue | None) -> None:
        """A name takes a value: from now on what is learnt about the name is learnt about the value."""
        if source is None:
            return
        if isinstance(target, ast.Name):
            known = self.names.get(target.id)
            if known is None:
                self.names[target.id] = source
        elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) \
                and target.value.id == self.receiver:
            self.attributes.setdefault(target.attr, source)
        elif isinstance(target, (ast.Tuple, ast.List)):
            source.kinds["pair"] += 1
            while len(source.pair) < len(target.elts):
                source.pair.append(Clue())
            for part, clue in zip(target.elts, source.pair, strict=False):
                self.bind(part, clue)

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self.bind(target, self.clue(node.value))
            if isinstance(target, ast.Subscript):
                self.note(target.value, "dict" if isinstance(target.slice, ast.Constant)
                          and isinstance(target.slice.value, str) else "changeable")
        self.generic_visit(node)

    def loop(self, target: ast.AST, source: ast.AST) -> None:
        if isinstance(source, ast.Call) and isinstance(source.func, ast.Attribute) and source.func.attr == "items":
            owner = self.clue(source.func.value)
            if owner is not None and isinstance(target, ast.Tuple) and len(target.elts) == 2:
                owner.kinds["dict"] += 2
                self.bind(target.elts[0], owner.keys.setdefault("", Clue()))
                self.bind(target.elts[1], owner.inside)
                return
        if isinstance(source, ast.Call) and dotted_name(source.func) == "enumerate" and source.args \
                and isinstance(target, ast.Tuple) and len(target.elts) == 2:
            target, source = target.elts[1], source.args[0]
        self.note(source, "looped", 2)
        owner = self.clue(source)
        if owner is not None and self.looked_up(source, target):
            owner.mapped = True
            self.bind(target, owner.keys.setdefault("", Clue()))
        elif owner is not None:
            self.bind(target, owner.inside)

    def visit_For(self, node: ast.For) -> None:
        self.loop(node.target, node.iter)
        self.generic_visit(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        self.loop(node.target, node.iter)
        self.generic_visit(node)

    def visit_ListComp(self, node: Any) -> None:
        for generator in node.generators:
            self.visit(generator)
        self.generic_visit(node)

    visit_SetComp = visit_GeneratorExp = visit_DictComp = visit_ListComp

    def visit_With(self, node: ast.With) -> None:
        for item in node.items:
            if isinstance(item.context_expr, ast.Call):
                self.bind(item.optional_vars, self.clue(item.context_expr))
            else:
                self.note(item.context_expr, "file")
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        clue = self.clue(node.value)
        if clue is not None:
            clue.members.add(node.attr)
            if node.attr in METHOD_KIND:
                clue.kinds[METHOD_KIND[node.attr]] += 2
        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        self.note(node.value, "sliced" if isinstance(node.slice, ast.Slice) else "indexed")
        if self.counted(node.slice):
            self.note(node.value, "counted")
        self.clue(node)
        for part in ast.walk(node.slice) if isinstance(node.slice, ast.Slice) else ():
            self.note(part, "int")
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        sides = [node.left, *node.comparators]
        for one, operator, other in zip(sides, node.ops, sides[1:], strict=False):
            table = self.clue(other) if isinstance(operator, (ast.In, ast.NotIn)) and self.looked_up(other, one) else None
            if table:
                table.mapped = True
            for side, against in ((one, other), (other, one)):
                self.compared(side, operator, against, side is one)
        self.generic_visit(node)

    def compared(self, side: ast.AST, operator: ast.cmpop, against: ast.AST, left: bool) -> None:
        clue = self.clue(side)
        if isinstance(side, ast.Call) and dotted_name(side.func) == "len" and side.args:
            self.note(side.args[0], "sized")
        if clue is None:
            return
        if isinstance(operator, (ast.In, ast.NotIn)):
            if not left:
                clue.kinds["looped"] += 1
                if isinstance(against, ast.Constant) and isinstance(against.value, str):
                    clue.kinds["str" if len(against.value) == 1 else "dict"] += 1
                    clue.keys.setdefault(against.value, Clue())
                return
            values = against.elts if isinstance(against, (ast.Tuple, ast.List, ast.Set)) else []
            if isinstance(against, ast.Constant) and isinstance(against.value, str):
                values = [ast.Constant(letter) for letter in against.value[:12]]
        else:
            values = [against]
        for value in values:
            if isinstance(value, ast.Constant) and value.value is None:
                clue.kinds["none"] += not (isinstance(side, ast.Name) and side.id in self.emptied)
            elif isinstance(value, ast.Constant):
                clue.picks[value.value] = None
                clue.kinds[type(value.value).__name__] += 1
            elif isinstance(value, ast.BinOp) and any(isinstance(part, ast.Constant) and type(part.value) is int
                                                      for part in (value.left, value.right)):
                clue.kinds["number"] += 1
            elif isinstance(operator, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
                clue.kinds["number"] += 1

    def visit_BinOp(self, node: ast.BinOp) -> None:
        for side, other in ((node.left, node.right), (node.right, node.left)):
            if isinstance(other, (ast.Constant, ast.JoinedStr)) and isinstance(node.op, ast.Add):
                self.note(side, type(getattr(other, "value", "")).__name__)
            elif isinstance(node.op, ast.Mod) and side is node.left:
                self.note(side, "int")
            elif not isinstance(node.op, (ast.Add, ast.BitOr, ast.BitAnd, ast.Mod)):
                self.note(side, "number")
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.note(node.value, "number")
        self.generic_visit(node)

    def visit_UnaryOp(self, node: ast.UnaryOp) -> None:
        if isinstance(node.op, (ast.USub, ast.Invert)):
            self.note(node.operand, "number")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        called = self.clue(node.func)
        if called is not None:
            called.kinds["fn"] += 3
        name = dotted_name(node.func)
        last = name.rsplit(".", 1)[-1]
        if last == "isinstance" and len(node.args) == 2:
            kinds = node.args[1].elts if isinstance(node.args[1], ast.Tuple) else [node.args[1]]
            for kind in kinds:
                self.note(node.args[0], CLASS_KINDS.get(dotted_name(kind).rsplit(".", 1)[-1], "other"), 2)
        elif last == "len" and node.args:
            self.note(node.args[0], "sized", 2)
        elif last in ("open", "Path") or name.startswith("os."):
            touches = last in ("open", "Path") or not name.startswith("os.path.") or last.startswith(("is", "get", "ex"))
            for argument in node.args[:1]:
                self.note(argument, "path" if touches else "str", 2)
        elif name.startswith("re."):
            self.regex_call(node)
        elif last == "loads":
            self.note(node.args[0] if node.args else node, "json", 3)
        elif last in ("int", "float") and node.args:
            self.note(node.args[0], "digits")
        else:
            self.built_in_call(node, name, last)
        self.passed_on(node, name)
        self.generic_visit(node)

    def built_in_call(self, node: ast.Call, name: str, last: str) -> None:
        if last == "callable" and node.args:
            self.note(node.args[0], "fn", 2)
            self.note(node.args[0], "anything")
        elif last in NUMBER_CALLS or name.startswith("math."):
            for argument in node.args:
                self.note(argument, "int" if last == "range" else "number", 2)
        elif last in ("min", "max") and len(node.args) > 1:
            for argument in node.args:
                self.note(argument, "number")
        elif last in LOOPING_CALLS and not (isinstance(node.func, ast.Attribute) and self.clue(node.func.value)):
            for argument in node.args:
                self.note(argument, "looped")

    def passed_on(self, node: ast.Call, name: str) -> None:
        for position, argument in enumerate(node.args):
            clue = self.clue(argument)
            if clue is not None and name:
                clue.given_to.append((name, position))
        for keyword in node.keywords:
            clue = self.clue(keyword.value)
            if clue is not None and name and keyword.arg:
                clue.given_to.append((name, keyword.arg))
            if keyword.arg == "key" and clue is not None:
                clue.kinds["fn"] += 2

    def regex_call(self, node: ast.Call) -> None:
        for position, argument in enumerate(node.args[:3]):
            self.note(argument, "str", 2)
            if position and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                clue = self.clue(argument)
                if clue is not None:
                    clue.regexes.append(node.args[0].value)


def dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        before = dotted_name(node.value)
        return f"{before}.{node.attr}" if before else node.attr
    return ""


def guesses(kind: str, amount: float, clue: Clue, members: dict[str, set[str]], depth: int) -> list[tuple[float, tuple]]:
    """What one kind of use says about a value: shapes and how strongly it speaks for each."""
    def inside() -> tuple:
        return shape_of(clue.inside, members, depth + 1)
    found: list[tuple[float, tuple]] = []
    if kind in ("int", "float", "str", "bytes", "bool", "none"):
        found.append((amount, (kind,)))
    elif kind == "number":
        found += [(amount, INT), (amount * 0.6, FLOAT)]
    elif kind == "digits":
        found += [(amount, ("match", r"[+-]?[0-9]{1,4}(\.[0-9]{1,2})?")), (amount * 0.7, INT)]
    elif kind in ("list", "changeable", "indexed", "sliced", "looped", "sized", "vtuple", "iter"):
        found.append((amount * (1 if kind == "list" else 0.6), ("list", inside())))
        if kind in ("sliced", "sized", "looped", "indexed"):
            found.append((amount * 0.4, STR))
        if kind in ("looped", "vtuple", "iter"):
            found += [(amount * 0.3, ("iter", inside())), (amount * 0.3, ("vtuple", inside()))]
        if kind == "indexed":
            found.append((amount * 0.4, ("dict", STR, inside())))
    elif kind == "dict":
        found.append((amount, dict_shape(clue, members, depth)))
    elif kind in ("set", "fset"):
        found.append((amount, (kind, inside())))
    elif kind == "anything":
        found.append((amount * 0.3, ANY))
    elif kind == "json" and clue.parsed:
        found.append((amount, (kind, shape_of(clue.parsed, members, depth + 1))))
    elif kind in ("path", "file") and clue.content:
        found.append((amount, (kind, shape_of(clue.content, members, depth + 1))))
    elif kind in ("fn", "path", "file", "json"):
        found.append((amount, (kind,)))
    elif kind == "date":
        found += [(amount, ("std", "datetime")), (amount, ("std", "date"))]
    elif kind == "pair":
        found.append((amount * 2, ("tuple", tuple(shape_of(part, members, depth + 1) for part in clue.pair))))
    return found


def shape_of(clue: Clue, members: dict[str, set[str]], depth: int = 0) -> tuple:
    """The most likely shapes for what is known, most likely first."""
    if depth > 4:
        return ANY
    letters = tuple(v for v in clue._inside.picks if isinstance(v, str)) if clue._inside else ()

    found = [guess for kind, amount in (+clue.kinds).items() for guess in guesses(kind, amount, clue, members, depth)]
    if letters and all(len(letter) == 1 for letter in letters):
        found.append((6.0, ("chars", letters)))
    if clue.picks:
        found.append((2.0 + len(clue.picks), ("pick", tuple(("v", value) for value in clue.picks))))
    found += [(4.0, ("match", regex)) for regex in clue.regexes[:4]]
    for name, own in members.items():
        shared = clue.members & own
        if shared and len(shared) * 2 >= len(clue.members) and not shared <= METHOD_KIND.keys():
            found.append((3.0 * len(shared), ("object", name)))
    if clue.mapped:
        found.append((4.0, dict_shape(clue, members, depth)))
    ruled_out = impossible(clue)
    found = [pair for pair in sorted(found, key=lambda pair: -pair[0]) if pair[1][0] not in ruled_out]
    shapes = [shape for _, shape in found[:6]]
    return either(shapes if set(shapes) != {NONE} else [ANY, NONE])


def impossible(clue: Clue) -> set[str]:
    """Shapes that the operations on a value rule out, although others of its operations would allow them."""
    kinds = clue.kinds
    whole = {type(value) for value in clue.picks}
    if whole and whole <= {str, bytes, int, float}:  # compared with one: it is one, not a list of them
        return {"list", "vtuple", "tuple", "iter", "set", "fset", "dict", "record"} | (
            {"str"} if not whole & {str, bytes} else set())
    if clue.mapped:
        return {"list", "vtuple", "tuple", "str", "iter", "set", "fset"}
    if kinds["changeable"]:
        return {"vtuple", "tuple", "str", "iter", "set", "fset"} | ({"dict"} if kinds["counted"] else set())
    gone = set()
    if kinds["indexed"] or kinds["sliced"]:
        gone |= {"iter", "set", "fset"}
    elif kinds["sized"]:
        gone.add("iter")
    if kinds["counted"]:
        gone |= {"dict"}
    letters = clue._inside.picks if clue._inside else ()
    if letters and not clue.kinds["changeable"] and all(isinstance(v, str) and len(v) == 1 for v in letters):
        gone |= {"list", "vtuple", "iter"}
    if clue._inside and any(clue._inside.kinds[kind] for kind in (
            "number", "int", "float", "pair", "dict", "indexed", "changeable", "fn")):
        gone.add("str")
    return gone


def dict_shape(clue: Clue, members: dict[str, set[str]], depth: int) -> tuple:
    named = tuple((key, shape_of(inner, members, depth + 1)) for key, inner in clue.keys.items() if key)
    if named:
        return ("record", named)
    key = shape_of(clue.keys[""], members, depth + 1) if "" in clue.keys else STR
    return ("dict", STR if key == ANY else key, shape_of(clue.inside, members, depth + 1))


def by_name(name: str) -> tuple | None:
    plain = name.strip("_").lower()
    for pattern, shape in NAMES:
        if re.fullmatch(pattern, plain):
            return shape
    return None
