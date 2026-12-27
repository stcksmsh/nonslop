"""Inputs as recipes: small tuples that can be stored, mutated, shrunk, printed as code and built afresh in each version.

A recipe is one of
  ("v", constant)                     int, float, str, bytes, bool, None, complex, Ellipsis
  ("list" | "tuple" | "set" | "fset" | "iter", (recipe, ...))    "iter" is a one-shot iterator
  ("times", recipe, n)                a list, tuple or string repeated n times
  ("nest", n)                         n lists inside each other
  ("dict", ((key recipe, value recipe), ...))
  ("new", "module:Name.attr", (recipe, ...), ((name, recipe), ...))   a call; module "" is the code under test
  ("ref", "module:Name.attr")         an object that exists already, such as an enum member
  ("fn", kind)                        a callback whose calls are recorded; the same one each time within a case
  ("path", kind, text)                the name of a file made for this run ("text", "missing" or "dir")
  ("file", text)                      an open file with that content
  ("var", n)                          the result of step n of the same case
A case is a tuple of steps, each ("call", target, args, kwargs) or ("op", n, operation, args, kwargs). The targets
"!sleep", "!stdin", "!argv" and "!set name" act on the world around the code, "=name" is an object the module has made.
"""
import collections
import importlib
import io
import os
import sys
from typing import Any

LATEST_NANS: collections.deque[float] = collections.deque(maxlen=101)  # keeps their addresses taken for a while
SEQUENCES = ("list", "tuple", "set", "fset", "iter")
SCALARS = (int, float, str, bytes, bool, type(None), complex, type(Ellipsis))
FN_KINDS = ("id", "str", "len", "none", "true", "false", "neg", "first", "raise", "args", "cmp")


class CannotBuild(Exception):
    """The recipe does not make a value in this version, for example an unhashable dict key."""


class CallbackError(Exception):
    """Raised by the callback of kind "raise"."""


def resolve(ref: str, modules: dict) -> Any:
    module, _, path = ref.partition(":")
    found = modules[""] if not module else sys.modules.get(module) or importlib.import_module(module)
    for name in path.split("."):
        found = getattr(found, name)
    return found


def callback(kind: str, log: list, error: type) -> Any:
    def compare(args: tuple) -> Any:
        a, b = args[0], args[-1]
        return (a > b) - (a < b)

    results = {
        "id": lambda a: a[0] if a else None, "str": lambda a: str(a[0]) if a else "", "none": lambda a: None,
        "len": lambda a: len(a[0]) if a and hasattr(a[0], "__len__") else 0, "true": lambda a: True,
        "false": lambda a: False, "neg": lambda a: -a[0] if a else 0, "first": lambda a: a[0][0] if a else None,
        "args": lambda a: a, "cmp": compare,
    }
    kind, _, _ = kind.partition(" ")

    def recorded(*args: Any, **kwargs: Any) -> Any:
        if len(log) < 200:
            log.append((kind, args, kwargs))
        if kind == "raise":
            raise error("callback")
        return results[kind](args)
    recorded.__name__ = recorded.__qualname__ = f"callback_{kind}"
    return recorded


def another_nan() -> float:
    """The hash of a NaN is its address. One that comes at the same address every time would make the order of a set look
    fixed, and a rewrite that builds the same set would then seem to change it."""
    found = float("nan")
    LATEST_NANS.append(found)
    return found


class Builder:
    """Turns recipes into values for one case; remembers callback calls and the files it made."""

    def __init__(self, modules: dict, results: list) -> None:
        self.modules, self.results, self.calls, self.files, self.pulled = modules, results, [], 0, 0
        self.callbacks: dict[str, Any] = {}

    def __call__(self, recipe: tuple) -> Any:
        kind = recipe[0]
        if kind == "v":
            value = recipe[1]
            return another_nan() if value != value and type(value) is float else value
        if kind == "var":
            return self.results[recipe[1]]
        try:
            return getattr(self, "make_" + kind)(*recipe[1:])
        except (TypeError, ValueError, AttributeError, LookupError, OverflowError, OSError, ArithmeticError) as error:
            raise CannotBuild(f"{type(error).__name__}: {error}") from error

    def make_list(self, items: tuple) -> list:
        return [self(item) for item in items]

    def make_tuple(self, items: tuple) -> tuple:
        return tuple(self.make_list(items))

    def make_set(self, items: tuple) -> set:
        return set(self.make_list(items))

    def make_fset(self, items: tuple) -> frozenset:
        return frozenset(self.make_list(items))

    def make_iter(self, items: tuple) -> Any:
        def pull(values: list) -> Any:
            for value in values:
                self.pulled += 1
                yield value
        return pull(self.make_list(items))

    def make_times(self, recipe: tuple, count: int) -> Any:
        return self(recipe) * count

    def make_nest(self, count: int) -> list:
        found: list = []
        for _ in range(count - 1):
            found = [found]
        return found

    def make_dict(self, pairs: tuple) -> dict:
        return {self(key): self(value) for key, value in pairs}

    def make_new(self, ref: str, args: tuple, kwargs: tuple) -> Any:
        return resolve(ref, self.modules)(*[self(a) for a in args], **{name: self(a) for name, a in kwargs})

    def make_ref(self, ref: str) -> Any:
        return resolve(ref, self.modules)

    def make_fn(self, kind: str) -> Any:
        if kind not in self.callbacks:
            _, _, error = kind.partition(" ")
            self.callbacks[kind] = callback(kind, self.calls, resolve(error, self.modules) if error else CallbackError)
        return self.callbacks[kind]

    def make_path(self, kind: str, text: str) -> str:
        self.files += 1
        name = f"in{self.files}.txt"
        if kind == "text":
            with open(name, "w", encoding="utf-8", errors="surrogatepass", newline="") as handle:
                handle.write(text)
        elif kind == "dir":
            os.mkdir(name)
        return name

    def make_file(self, text: str) -> io.StringIO:
        return io.StringIO(text, newline="")


def from_value(value: Any, depth: int = 0) -> tuple | None:
    """The recipe for plain data; None when the value is not plain data."""
    if isinstance(value, SCALARS) and type(value) in SCALARS:
        return ("v", value)
    kind = {list: "list", tuple: "tuple", set: "set", frozenset: "fset", dict: "dict"}.get(type(value))
    if depth > 8 or kind is None:
        return None
    if isinstance(value, dict):
        pairs = [(from_value(k, depth + 1), from_value(v, depth + 1)) for k, v in value.items()]
        return None if any(None in pair for pair in pairs) else ("dict", tuple(pairs))
    inside: Any = value
    items = [from_value(item, depth + 1) for item in inside]
    return None if None in items else (kind, tuple(items))


def children(recipe: tuple) -> list[tuple]:
    kind = recipe[0]
    if kind in SEQUENCES:
        return list(recipe[1])
    if kind == "dict":
        return [item for pair in recipe[1] for item in pair]
    if kind == "new":
        return [*recipe[2], *(value for _, value in recipe[3])]
    return [recipe[1]] if kind == "times" else []


def with_children(recipe: tuple, items: list[tuple]) -> tuple:
    kind = recipe[0]
    if kind in SEQUENCES:
        return (kind, tuple(items))
    if kind == "dict":
        return (kind, tuple(zip(items[::2], items[1::2], strict=True)))
    if kind == "new":
        split = len(recipe[2])
        names = [name for name, _ in recipe[3]]
        return (kind, recipe[1], tuple(items[:split]), tuple(zip(names, items[split:], strict=True)))
    return (kind, items[0], recipe[2]) if kind == "times" else recipe


def weight(recipe: tuple) -> tuple[int, int]:
    """Size used by shrinking: number of parts first, then the amount of text and digits."""
    kind = recipe[0]
    if kind == "v":
        value = recipe[1]
        if isinstance(value, (str, bytes)):
            text = value if isinstance(value, str) else value.decode("latin-1")
            return 1 + len(value), sum(0 if c in "a0" else 1 if c.isalnum() else 2 for c in text)
        if value is None or value is False:
            return 1, 0
        if isinstance(value, bool):
            return 1, 1
        return 1, min(len(repr(value)) * 2 + (value != 0), 10**6)
    if kind in ("path", "file"):
        return 2 + len(recipe[-1]), 0
    if kind == "nest":
        return recipe[1], 0
    parts = [weight(child) for child in children(recipe)]
    if kind == "times":
        return parts[0][0] + recipe[2], parts[0][1]
    return 1 + sum(p[0] for p in parts), sum(p[1] for p in parts) + (kind == "new")


def step_inputs(step: tuple) -> list[tuple]:
    return [*step[-2], *(value for _, value in step[-1])]


def with_inputs(step: tuple, inputs: list[tuple]) -> tuple:
    split = len(step[-2])
    names = [name for name, _ in step[-1]]
    return (*step[:-2], tuple(inputs[:split]), tuple(zip(names, inputs[split:], strict=True)))


def case_weight(case: tuple) -> tuple[int, int, int]:
    parts = [weight(recipe) for step in case for recipe in step_inputs(step)]
    return len(case), sum(p[0] for p in parts), sum(p[1] for p in parts)


def walk(recipe: tuple) -> list[tuple]:
    return [recipe, *(deep for child in children(recipe) for deep in walk(child))]


def uses(step: tuple) -> set[int]:
    """The earlier steps whose results this step needs."""
    needed = {recipe[1] for top in step_inputs(step) for recipe in walk(top) if recipe[0] == "var"}
    return needed | {step[1]} if step[0] == "op" else needed


def has_nan(recipe: tuple) -> bool:
    return any(part[0] == "v" and part[1] != part[1] for part in walk(recipe))


def holds_nan(case: tuple) -> bool:
    return any(has_nan(recipe) for step in case for recipe in step_inputs(step))


def renumber(recipe: tuple, numbers: dict[int, int]) -> tuple:
    if recipe[0] == "var":
        return ("var", numbers[recipe[1]])
    parts = children(recipe)
    return with_children(recipe, [renumber(part, numbers) for part in parts]) if parts else recipe


def renumber_step(step: tuple, numbers: dict[int, int]) -> tuple:
    step = with_inputs(step, [renumber(recipe, numbers) for recipe in step_inputs(step)])
    return ("op", numbers[step[1]], *step[2:]) if step[0] == "op" else step


def drop_step(case: tuple, gone: int) -> tuple:
    """The case without step `gone` and without every step that needed its result."""
    removed = {gone}
    for index in range(gone + 1, len(case)):
        if uses(case[index]) & removed:
            removed.add(index)
    kept = [index for index in range(len(case)) if index not in removed]
    numbers = {before: after for after, before in enumerate(kept)}
    return tuple(renumber_step(case[index], numbers) for index in kept)


def dotted(ref: str) -> str:
    module, _, path = ref.partition(":")
    return f"{module}.{path}" if module and module != "builtins" else path if module else f"m.{path}"


def show(recipe: tuple) -> str:
    """The recipe as Python source; `m` is the module under test."""
    kind = recipe[0]
    if kind == "v":
        value = recipe[1]
        special = isinstance(value, float) and repr(value) in ("nan", "inf", "-inf")
        return f'float("{value!r}")' if special else "..." if value is Ellipsis else repr(value)
    if kind == "var":
        return f"r{recipe[1] + 1}"
    if kind in SEQUENCES:
        inner = ", ".join(show(item) for item in recipe[1])
        if kind == "tuple":
            return f"({inner}{',' if len(recipe[1]) == 1 else ''})"
        if kind == "set":
            return "{" + inner + "}" if inner else "set()"
        return {"list": f"[{inner}]", "fset": f"frozenset([{inner}])", "iter": f"iter([{inner}])"}[kind]
    if kind == "dict":
        return "{" + ", ".join(f"{show(key)}: {show(value)}" for key, value in recipe[1]) + "}"
    if kind == "new":
        return f"{dotted(recipe[1])}({show_inputs(recipe[2], recipe[3])})"
    if kind == "ref":
        return dotted(recipe[1])
    if kind == "times":
        return f"{show(recipe[1])} * {recipe[2]}"
    if kind == "nest":
        return f"nested({recipe[1]})"
    if kind == "file":
        return f"io.StringIO({recipe[1]!r})"
    if kind == "path":
        return {"text": f"file_with({recipe[2]!r})", "dir": "new_directory()"}.get(recipe[1], '"missing.txt"')
    return {"id": "lambda x: x", "str": "str", "len": "len", "none": "lambda *a: None", "true": "lambda *a: True",
            "false": "lambda *a: False", "neg": "lambda x: -x", "first": "lambda x: x[0]", "raise": "raising(RuntimeError)",
            "args": "lambda *a: a", "cmp": "lambda a, b: (a > b) - (a < b)"}.get(recipe[1]) or \
        f"raising({dotted(recipe[1].partition(' ')[2])})"


def show_inputs(args: tuple, kwargs: tuple) -> str:
    return ", ".join([*(show(a) for a in args), *(f"{name}={show(value)}" for name, value in kwargs)])


OPERATORS = {
    "__len__": "len({0})", "__iter__": "iter({0})", "__getitem__": "{0}[{1}]", "__setitem__": "{0}[{1}] = {2}",
    "__delitem__": "del {0}[{1}]", "__contains__": "{1} in {0}", "__eq__": "{0} == {1}", "__ne__": "{0} != {1}",
    "__lt__": "{0} < {1}", "__le__": "{0} <= {1}", "__gt__": "{0} > {1}", "__ge__": "{0} >= {1}",
    "__add__": "{0} + {1}", "__sub__": "{0} - {1}", "__mul__": "{0} * {1}", "__truediv__": "{0} / {1}",
    "__floordiv__": "{0} // {1}", "__mod__": "{0} % {1}", "__pow__": "{0} ** {1}", "__and__": "{0} & {1}",
    "__or__": "{0} | {1}", "__xor__": "{0} ^ {1}", "__lshift__": "{0} << {1}", "__rshift__": "{0} >> {1}",
    "__matmul__": "{0} @ {1}", "__radd__": "{1} + {0}", "__rsub__": "{1} - {0}", "__rmul__": "{1} * {0}",
    "__ror__": "{1} | {0}", "__iadd__": "{0} += {1}", "__ior__": "{0} |= {1}", "__isub__": "{0} -= {1}",
    "__iand__": "{0} &= {1}", "__neg__": "-{0}", "__pos__": "+{0}", "__abs__": "abs({0})", "__invert__": "~{0}",
    "__bool__": "bool({0})", "__hash__": "hash({0})", "__repr__": "repr({0})", "__str__": "str({0})",
    "__int__": "int({0})", "__float__": "float({0})", "__reversed__": "reversed({0})", "__next__": "next({0})",
    "__copy__": "copy.copy({0})", "__deepcopy__": "copy.deepcopy({0})", "__enter__": "{0}.__enter__()",
}


def show_step(step: tuple) -> str:
    if step[1] == "!sleep":
        return f"time.sleep({show(step[2][0])})"
    if step[1] == "!stdin":
        return f"sys.stdin = io.StringIO({show(step[2][0])})"
    if step[1] == "!argv":
        return f"sys.argv = {['program', *(str(arg[1]) for arg in step[2])]!r}"
    if step[0] == "call" and step[1].startswith("!set "):
        return f"m.{step[1][5:]} = {show(step[2][0])}"
    if step[0] == "call" and step[1].startswith("="):
        return f"m.{step[1][1:]}"
    if step[0] == "call":
        return f"m.{step[1]}({show_inputs(step[2], step[3])})"
    owner, name = f"r{step[1] + 1}", step[2]
    if name.startswith(("get ", "set ")):
        verb, attribute = name.split(" ")
        return f"{owner}.{attribute}" + (f" = {show(step[3][0])}" if verb == "set" else "")
    if name in OPERATORS and not step[4] and OPERATORS[name].count("{") == len(step[3]) + 1:
        return OPERATORS[name].format(owner, *(show(a) for a in step[3]))
    if name == "__call__":
        return f"{owner}({show_inputs(step[3], step[4])})"
    return f"{owner}.{name}({show_inputs(step[3], step[4])})"


def shared_callbacks(case: tuple) -> dict[str, str]:
    """Callbacks a case uses more than once: code -> name, since writing a lambda twice would make two functions."""
    counted = collections.Counter(part for step in case for top in step_inputs(step) for part in walk(top)
                                  if part[0] == "fn")
    texts = [show(part) for part, count in counted.items() if count > 1]
    return {text: f"callback{number + 1}" for number, text in enumerate(t for t in texts if "(" in t or " " in t)}


def show_steps(case: tuple) -> tuple[list[str], list[str]]:
    """The lines that make shared callbacks, and one line per step."""
    shared, lines = shared_callbacks(case), []
    for step in case:
        text = show_step(step)
        for code, name in shared.items():
            text = text.replace(code, name)
        lines.append(text)
    return [f"{name} = {code}" for code, name in shared.items()], lines


def show_case(case: tuple) -> str:
    lines, texts = show_steps(case)
    used = set().union(*(uses(step) for step in case))
    lines += [f"r{index + 1} = {text}" if index in used else text for index, text in enumerate(texts)]
    return "\n".join(lines)
