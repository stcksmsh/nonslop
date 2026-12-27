"""What can be called in a module and with what: made by looking at the loaded module and its source."""
import ast
import builtins
import dataclasses
import enum
import functools
import inspect
import re
import types
import typing
from typing import Any

from . import infer, sources
from .infer import ANY, Clue
from .observe import Encoder
from .project import Project
from .recipes import from_value
from .run import BINARY

POSITIONAL = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
# Looked at in every observation anyway, or not part of what a class promises.
NOT_OPERATIONS = {"__init__", "__new__", "__class_getitem__", "__init_subclass__", "__getattribute__", "__getattr__",
                  "__setattr__", "__delattr__", "__del__", "__reduce__", "__reduce_ex__", "__getstate__",
                  "__setstate__", "__sizeof__", "__dir__", "__format__", "__subclasshook__", "__set_name__"}

CHANGING = {"append", "add", "update", "pop", "popleft", "popitem", "clear", "remove", "discard", "insert", "extend",
            "setdefault", "sort"}


@dataclasses.dataclass
class Param:
    name: str
    kind: str  # "positional", "keyword", "rest" (*args) or "options" (**kwargs)
    required: bool
    default: tuple | None
    shapes: list[tuple[float, tuple]]
    inner: "list[Param]" = dataclasses.field(default_factory=list)  # what **kwargs is handed on to
    annotated: tuple | None = None  # the shape its annotation promises
    evidence: tuple[tuple, ...] = ()  # shapes that its use in the code and its default speak for


@dataclasses.dataclass
class Operation:
    name: str
    params: list[Param]


@dataclasses.dataclass
class ClassPlan:
    name: str
    constructors: list[Operation]
    operations: list[Operation]


@dataclasses.dataclass
class Plan:
    functions: dict[str, Operation]
    classes: dict[str, ClassPlan]
    promises: dict[str, str]  # public name -> its signature or value as text
    returns: dict[str, tuple]
    patterns: list[tuple[str, int]]  # regular expressions and flags; text that fits them reaches more code
    errors: list[str]  # exceptions the module defines or catches, for callbacks to raise
    settings: dict[str, tuple]  # simple public module variables that functions read -> their value
    stateful: bool  # functions change module-level data, so calls after each other matter
    asks: tuple[str, ...]  # what it takes from outside its parameters: "!argv", "!stdin"


class Planner:
    def __init__(self, project: Project, source: str, also: set[str]) -> None:
        self.module, self.project, self.also = project.module, project, also
        self.tree = ast.parse(source)
        self.defined = sources.definitions(self.tree)
        space = vars(self.module)
        listed = space.get("__all__")
        self.listed = {n for n in listed if isinstance(n, str)} if isinstance(listed, (list, tuple)) else None
        self.class_names = {value: name for name, value in space.items()
                            if isinstance(value, type) and value.__module__ == self.module.__name__}
        self.members = {name: {n for n in dir(kind) if not n.startswith("_")} for kind, name in
                        self.class_names.items()}
        self.clues: dict[str, dict[str, Clue]] = {}
        self.attributes: dict[str, dict[str, Clue]] = {}
        self.read_usage()

    def read_usage(self) -> None:
        for name, node in self.defined.items():
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            owner = name.rpartition(".")[0]
            attributes = self.attributes.setdefault(owner, {})
            arguments = node.args
            every = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
            receiver = every[0].arg if owner and every else None
            names = {a.arg: Clue() for a in every if a.arg != receiver}
            self.clues[name] = dict(names)
            if arguments.vararg:
                names[arguments.vararg.arg] = self.clues[name]["*"] = Clue()
            usage = infer.Usage(names, attributes, receiver, node.body)
            for _ in range(2):  # names bound late in a loop body are known on the second pass
                for statement in node.body:
                    usage.visit(statement)
        for _ in range(3):
            for name, clues in self.clues.items():
                for clue in clues.values():
                    self.follow(clue, name.rpartition(".")[0])

    def follow(self, clue: Clue, owner: str) -> None:
        """A parameter handed on to another function of the module wants what that function wants."""
        for callee, position in list(clue.given_to):
            last = callee.rsplit(".", 1)[-1]
            target = f"{owner}.{last}" if owner and f"{owner}.{last}" in self.clues else callee
            for candidate in (target, f"{callee}.__init__"):
                wanted = self.clues.get(candidate)
                if not wanted:
                    continue
                names = [n for n in wanted if n != "*"]
                key = position if isinstance(position, str) else names[position] if position < len(names) else "*"
                source = wanted.get(key)
                if source is None or source is clue:
                    continue
                for kind, amount in source.kinds.items():
                    clue.kinds[kind] = max(clue.kinds[kind], amount)
                clue.picks |= source.picks
                clue.members |= source.members
                clue.mapped |= source.mapped
                clue.regexes = list(dict.fromkeys(clue.regexes + source.regexes))
                for name, inner in source.keys.items():
                    clue.keys.setdefault(name, inner)
                if clue._inside is None and source._inside is not None:
                    clue._inside = source._inside
                clue.pair = clue.pair or source.pair

    def public(self, name: str, value: Any) -> bool:
        if name in self.also or (self.listed is not None and name in self.listed):
            return True
        if name.startswith("_") or isinstance(value, types.ModuleType):
            return False
        return name in self.defined

    def hints(self, function: Any) -> dict[str, Any]:
        try:
            return typing.get_type_hints(function)
        except (NameError, TypeError, AttributeError, ValueError, SyntaxError):
            found = {}
            for name, hint in getattr(function, "__annotations__", {}).items():
                space = {**vars(typing), **vars(self.module)}
                try:
                    found[name] = eval(hint, space) if isinstance(hint, str) else hint
                except (NameError, TypeError, AttributeError, SyntaxError, ValueError):
                    continue
            return found

    def params(self, function: Any, path: str, *, bound: bool) -> list[Param] | None:
        """None when the signature cannot be read, as for some built-in functions."""
        try:
            signature = list(inspect.signature(function).parameters.values())
        except (ValueError, TypeError):
            return None
        annotations: Any = function  # those of a class are about its attributes, not about what it is made with
        if isinstance(function, type):
            annotations = function.__init__ if "__new__" not in vars(function) else function.__new__
        hints = self.hints(inspect.unwrap(annotations))
        clues = self.clues.get(path, {})
        found = []
        for parameter in signature[1:] if bound else signature:
            kind = "positional" if parameter.kind in POSITIONAL else \
                {"KEYWORD_ONLY": "keyword", "VAR_POSITIONAL": "rest"}.get(parameter.kind.name, "options")
            required = parameter.default is parameter.empty
            default = None if required else from_value(parameter.default)
            clue = clues.get("*" if kind == "rest" else parameter.name)
            if kind == "rest" and clue is not None:
                clue = clue.inside
            found.append(Param(parameter.name, kind, required and kind in ("positional", "keyword"), default,
                               *self.shapes(parameter, hints.get(parameter.name), clue)))
            if kind == "options":
                given = {p.name for p in found}
                found[-1].inner = [p for p in self.handed_on(path, parameter.name) if p.name not in given]
        return found

    def handed_on(self, path: str, options: str) -> list[Param]:
        """The named parameters of the module's function or class that gets this function's **kwargs."""
        for node in ast.walk(self.defined.get(path) or ast.Pass()):
            if isinstance(node, ast.Call) and any(k.arg is None and infer.dotted_name(k.value) == options
                                                  for k in node.keywords):
                name = infer.dotted_name(node.func)
                target = getattr(self.module, name, None)
                target_path = f"{name}.__init__" if isinstance(target, type) else name
                if callable(target) and target_path != path and target_path in self.clues:
                    return [p for p in self.params(target, target_path, bound=False) or [] if p.kind != "rest"]
        return []

    @staticmethod
    def alternatives(shape: tuple) -> list[tuple]:
        return list(shape[1]) if shape[0] == "or" else [shape]

    def shapes(self, parameter: inspect.Parameter, hint: Any,
               clue: Clue | None) -> tuple[list[tuple[float, tuple]], list, tuple | None, tuple]:
        """Weighted shapes to try, and what the annotation and the code's own use say on their own."""
        found: dict[tuple, float] = {}
        annotated = None if hint is None else infer.from_annotation(hint, self.class_names)
        annotated = None if annotated == ANY else annotated

        def add(weight: float, shape: tuple | None) -> None:
            for part in shape[1] if shape and shape[0] == "or" else (shape,):
                if part and part != ANY:
                    found[part] = found.get(part, 0) + weight
        options = [] if clue is None else self.alternatives(infer.shape_of(clue, self.members))
        places = [shape for shape in options if shape[0] == "path"]
        if annotated and places:  # text and paths that lead to a file: most of them should lead to one
            named = self.alternatives(annotated)
            annotated = infer.either([(*shape, *places[0][1:]) if shape == ("std", "Path") else shape
                                      for shape in named])
            if infer.STR in named:
                add(16, places[0])
        add(8, annotated)
        for rank, shape in enumerate(options):
            add(3 / (rank + 1), shape)
        default = parameter.default
        if default is not parameter.empty and default is not None:
            if isinstance(default, enum.Enum):
                add(4, infer.enum_shape(type(default), self.class_names))
            add(3, {bool: infer.BOOL, int: infer.INT, float: infer.FLOAT, str: infer.STR, bytes: infer.BYTES,
                    tuple: ("vtuple", ANY), list: ("list", ANY), dict: ("dict", infer.STR, ANY),
                    set: ("set", ANY)}.get(type(default)))
            if callable(default):
                add(3, ("fn",))
        evidence = tuple(found) + ((infer.NONE,) if default is None and found else ())
        guess = infer.by_name(parameter.name)
        add(1.0 if found else 3.0, guess)
        found[ANY] = 0.4 if found else 1.0
        return [(weight, shape) for shape, weight in found.items()], [], annotated, evidence

    def operation(self, name: str, function: Any, path: str, *, bound: bool) -> Operation:
        params = self.params(function, path, bound=bound)
        if params is None:
            params = [] if name in ("copy", "clear", "popitem", "keys", "values", "items") else \
                [Param("value", "positional", True, None, [(1.0, ANY)])]
        return Operation(name, params)

    def class_plan(self, name: str, kind: type) -> ClassPlan:
        operations, constructors = [], []
        own = {n: owner for owner in reversed(kind.__mro__) if owner is not object for n in vars(owner)}
        for member, owner in own.items():
            value = inspect.getattr_static(kind, member)
            path = f"{self.class_names.get(owner, '')}.{member}"
            if member.startswith("_") and (member not in BINARY and member not in ("__enter__", "__exit__", "__call__")
                                           or member in NOT_OPERATIONS):
                continue
            if isinstance(value, (property, functools.cached_property)) or inspect.ismemberdescriptor(value):
                operations.append(Operation(f"get {member}", []))
                setter = getattr(value, "fset", None)
                if setter:
                    operations.append(Operation(f"set {member}", self.params(setter, path, bound=True) or []))
            elif isinstance(value, (staticmethod, classmethod)):
                found = self.operation(member, getattr(kind, member), path, bound=False)
                hint = self.hints(value.__func__).get("return")
                makes = hint in (kind, typing.Self, name) or member.startswith(("from_", "parse", "load"))
                (constructors if makes else operations).append(dataclasses.replace(found, name=member))
            elif callable(value) and not isinstance(value, type):
                operations.append(self.operation(member, value, path, bound=True))
        made_with = self.params(kind, f"{self.owner_of_init(kind)}.__init__", bound=False) or []
        for attribute in self.plain_attributes(kind):
            same = next((p for p in made_with if p.name == attribute), None)
            about = (same.shapes, [], same.annotated, same.evidence) if same else self.shapes(
                inspect.Parameter(attribute, inspect.Parameter.POSITIONAL_ONLY), None,
                self.attributes.get(name, {}).get(attribute))
            operations.append(Operation(f"set {attribute}", [Param(attribute, "positional", True, None, *about)]))
        first = [] if inspect.isabstract(kind) else [Operation("", made_with)]
        return ClassPlan(name, first + constructors, operations)

    def owner_of_init(self, kind: type) -> str:
        return next((self.class_names.get(owner, "") for owner in kind.__mro__ if "__init__" in vars(owner)), "")

    def plain_attributes(self, kind: type) -> list[str]:
        """Public attributes set by the constructor; a caller may set them too."""
        found = {}
        for owner in kind.__mro__:
            node = self.defined.get(f"{self.class_names.get(owner, '')}.__init__")
            for part in ast.walk(node) if node else ():
                if isinstance(part, ast.Attribute) and isinstance(part.ctx, ast.Store) \
                        and isinstance(part.value, ast.Name) and not part.attr.startswith("_") \
                        and not hasattr(kind, part.attr):
                    found[part.attr] = None
        return list(found)

    def plan(self) -> Plan:
        functions, classes, promises, returns = {}, {}, {}, {}
        for name, value in list(vars(self.module).items()):
            if not self.public(name, value):
                continue
            encoder = Encoder(self.project)
            if isinstance(value, type) and value in self.class_names:
                if not issubclass(value, enum.Enum) and not issubclass(value, BaseException):
                    classes[name] = self.class_plan(name, value)
                promises[name] = self.class_promise(value, encoder)
            elif callable(value) and not isinstance(value, type):
                functions[name] = self.operation(name, value, name, bound=False)
                promises[name] = self.signature(value, encoder)
                hint = self.hints(value).get("return") if hasattr(value, "__annotations__") else None
                if hint is not None:
                    returns[name] = infer.from_annotation(hint, self.class_names)
            else:
                kind = self.class_names.get(type(value))
                if kind and not isinstance(value, enum.Enum):
                    plan = classes.setdefault(kind, self.class_plan(kind, type(value)))
                    plan.constructors.append(Operation(f"={name}", []))
                promises[name] = encoder.text(value)
        if self.listed is not None:
            promises["__all__"] = ", ".join(sorted(self.listed))
        return Plan(functions, classes, promises, returns, self.patterns(), self.errors(), self.settings(),
                    self.stateful(), self.asks())

    def asks(self) -> tuple[str, ...]:
        words = {part.id if isinstance(part, ast.Name) else part.attr for part in ast.walk(self.tree)
                 if isinstance(part, (ast.Name, ast.Attribute))}
        return tuple(step for step, signs in (("!argv", {"argv", "parse_args", "parse_known_args"}),
                                              ("!stdin", {"stdin", "input"})) if words & signs)

    def errors(self) -> list[str]:
        """Exceptions a caller's callback could raise that this code treats in its own way."""
        caught = {infer.dotted_name(part) for node in ast.walk(self.tree) if isinstance(node, ast.ExceptHandler)
                  and node.type for part in (node.type.elts if isinstance(node.type, ast.Tuple) else [node.type])}
        found = [f"builtins:{name}" for name in sorted(caught) if isinstance(vars(builtins).get(name), type)
                 and issubclass(vars(builtins)[name], Exception)]
        return found + [f":{name}" for kind, name in self.class_names.items() if issubclass(kind, Exception)]

    def settings(self) -> dict[str, tuple]:
        """Variables such as `verbose = False` that a caller may switch; names in capitals are constants."""
        read = {n.id for name, node in self.defined.items() if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                for n in ast.walk(node) if isinstance(n, ast.Name)}
        return {name: ("v", value) for name, value in vars(self.module).items()
                if name in self.defined and name in read and not name.startswith("_") and not name.isupper()
                and type(value) in (bool, int, float, str, type(None))}

    def stateful(self) -> bool:
        shared = {name for name, node in self.defined.items() if "." not in name
                  and isinstance(node, (ast.Assign, ast.AnnAssign))}
        for node in ast.walk(self.tree):
            changed = None
            if isinstance(node, ast.Global):
                return True
            if isinstance(node, ast.Subscript) and not isinstance(node.ctx, ast.Load):
                changed = node.value
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in CHANGING:
                changed = node.func.value
            if isinstance(changed, ast.Name) and changed.id in shared:
                return True
        return False

    def patterns(self) -> list[tuple[str, int]]:
        values = [value for space in (self.module, *self.class_names) for value in vars(space).values()]
        found = [(value.pattern, value.flags) for value in values if isinstance(value, re.Pattern) and isinstance(value.pattern, str)]
        found += [(regex, 0) for clues in self.clues.values() for clue in clues.values() for regex in clue.regexes]
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call) and infer.dotted_name(node.func).startswith("re.") and node.args \
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                found.append((node.args[0].value, 0))
        return list(dict.fromkeys(found))[:60]

    def signature(self, value: Any, encoder: Encoder) -> str:
        try:
            found = inspect.signature(value)
        except (ValueError, TypeError):
            return "callable"
        kind = "async " if inspect.iscoroutinefunction(inspect.unwrap(value)) else ""
        return kind + "(" + ", ".join(self.parameter_text(p, encoder) for p in found.parameters.values()) + ")"

    def parameter_text(self, parameter: inspect.Parameter, encoder: Encoder) -> str:
        star = {"VAR_POSITIONAL": "*", "VAR_KEYWORD": "**"}.get(parameter.kind.name, "")
        place = {"KEYWORD_ONLY": " (by name only)", "POSITIONAL_ONLY": " (by place only)"}.get(parameter.kind.name, "")
        value = "" if parameter.default is parameter.empty else "=" + encoder.text(parameter.default)
        return star + parameter.name + value + place

    def class_promise(self, kind: type, encoder: Encoder) -> str:
        lines = [f"bases {', '.join(base.__qualname__ for base in kind.__mro__[1:-1] if not self.hidden(base))}"]
        if issubclass(kind, enum.Enum):
            return "; ".join([*lines, *(f"{m.name}={encoder.text(m.value)}" for m in kind)])
        lines.append("constructor " + self.signature(kind, encoder))
        for member in sorted(dir(kind)):
            if member.startswith("_"):
                continue
            value = inspect.getattr_static(kind, member)
            value = getattr(kind, member) if isinstance(value, (staticmethod, classmethod)) else value
            if callable(value):
                lines.append(member + self.signature(value, encoder))
            elif isinstance(value, (property, functools.cached_property)):
                lines.append(f"{member} property{' that can be set' if getattr(value, 'fset', None) else ''}")
            elif inspect.ismemberdescriptor(value):
                lines.append(f"{member} attribute")
            else:
                lines.append(f"{member}={encoder.text(value)}")
        return "; ".join(lines)

    def hidden(self, kind: type) -> bool:
        """A private base class, or one from elsewhere that only helps to build classes, is not a promise."""
        return kind.__name__.startswith("_") or kind.__module__ in ("typing", "abc")
