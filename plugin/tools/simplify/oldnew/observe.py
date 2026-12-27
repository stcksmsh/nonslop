"""Turns what a run did into text that is equal exactly when a caller could not tell the two runs apart.

Left out on purpose: private attributes, memory addresses, the wording of errors raised by Python itself, and the order
of sets. Kept: types, order, exceptions the code raises itself with their text, changes to the arguments, whether a
result is one of the arguments or a copy, and the state other code can see.
"""
import collections
import contextlib
import enum
import functools
import io
import itertools
import re
import types
import zlib

from . import controls, recipes

ADDRESS = re.compile(r" at 0x[0-9a-fA-F]+")
MOST_ITEMS, MOST_PARTS, DEEPEST = 300, 20_000, 12
PLAIN = (str, int, bool, type(None), bytes, complex, type(Ellipsis), type(NotImplemented))
VIEWS = (type({}.keys()), type({}.values()), type({}.items()))
LIMITS = (RecursionError, MemoryError)
WITH_TEXT = (KeyError, StopIteration, SystemExit, recipes.CallbackError, controls.BlockedEffect)
CRASHES = (TypeError, AttributeError)


class CaseTimeout(BaseException):
    """The case ran longer than allowed. Not an Exception, so the code under test does not swallow it."""


def rest(values: object, start: int) -> str:
    """Items past the limit are not written out, but simple ones still have to be the same."""
    if not isinstance(values, (list, tuple)):
        return ", and more"
    left = values[start:]
    simple = all(type(value) in PLAIN or type(value) is float for value in left)
    return f", and {len(left)} more" + (f" ({zlib.crc32(repr(left).encode('utf-8', 'replace')):x})" if simple else "")


class Encoder:
    """Writes values of one step as text. The same object seen twice is written as a reference to the first time."""

    def __init__(self, project: "object", digits: int | None = None, *, peek: bool = False) -> None:
        self.project, self.digits, self.peek = project, digits, peek
        self.parts: list[str] = []
        self.seen: dict[int, int] = {}
        self.keep: list[object] = []

    def text(self, value: object) -> str:
        start = len(self.parts)
        self.add(value, 0)
        found = "".join(self.parts[start:])
        del self.parts[start:]
        return self.clean(found)

    def clean(self, text: str) -> str:
        if " at 0x" in text:
            text = ADDRESS.sub(" at 0x..", text)
        if controls.guard.root in text:
            text = text.replace(controls.guard.root, "<dir>")
        return text.replace(self.project.root, "<project>") if self.project.root in text else text

    def again(self, value: object) -> bool:
        number = self.seen.get(id(value))
        if number is not None:
            self.parts.append(f"same#{number}")
            return True
        self.seen[id(value)] = len(self.seen)
        self.keep.append(value)
        return False

    def items(self, values: object, depth: int) -> None:
        for count, value in enumerate(values):
            if count >= MOST_ITEMS or len(self.parts) > MOST_PARTS:
                self.parts.append(rest(values, count))
                return
            if count:
                self.parts.append(", ")
            self.add(value, depth + 1)

    def pairs(self, mapping: object, depth: int) -> None:
        for count, (key, value) in enumerate(mapping):
            if count >= MOST_ITEMS or len(self.parts) > MOST_PARTS:
                self.parts.append(", and more")
                return
            if count:
                self.parts.append(", ")
            self.add(key, depth + 1)
            self.parts.append(": ")
            self.add(value, depth + 1)

    def add(self, value: object, depth: int) -> None:
        kind, out = type(value), self.parts
        if kind in PLAIN:
            out.append(repr(value))
        elif kind is float:
            out.append(repr(value) if self.digits is None else f"{value:.{self.digits}g}")
        elif depth > DEEPEST:
            out.append("(deeper)")
        elif kind is tuple:
            out.append("(")
            self.items(value, depth)
            out.append(",)" if len(value) == 1 else ")")
        elif kind is list:
            if not self.again(value):
                out.append("[")
                self.items(value, depth)
                out.append("]")
        elif kind is dict:
            if not self.again(value):
                out.append("{")
                self.pairs(value.items(), depth)
                out.append("}")
        elif kind in (set, frozenset):
            if kind is frozenset or not self.again(value):
                self.unordered(value, depth)
        else:
            self.other(value, kind, depth)

    def unordered(self, value: object, depth: int) -> None:
        texts = []
        for item in value:
            start = len(self.parts)
            self.add(item, depth + 1)
            texts.append("".join(self.parts[start:]))
            del self.parts[start:]
        self.parts.append(f"{type(value).__name__}<{', '.join(sorted(texts)[:MOST_ITEMS])}>")

    def other(self, value: object, kind: type, depth: int) -> None:
        out = self.parts
        if isinstance(value, type):
            out.append(f"class {value.__qualname__}")
        elif isinstance(value, (controls.real_datetime, controls.real_date)):
            zone = f" {value.tzinfo!r}" if getattr(value, "tzinfo", None) else ""
            out.append(f"{'datetime' if isinstance(value, controls.real_datetime) else 'date'} {value.isoformat()}{zone}")
        elif isinstance(value, BaseException):
            out.append(f"{kind.__qualname__}")
            self.add(value.args, depth + 1)
            self.attributes(value, depth)
        elif isinstance(value, enum.Enum):
            out.append(f"{kind.__qualname__}.{value.name}")
        elif isinstance(value, re.Pattern):
            out.append(f"regex {value.pattern!r} {value.flags}")
        elif isinstance(value, re.Match):
            out.append(f"match {value.span()} {value.groups()!r} of {value.string!r}")
        elif isinstance(value, types.ModuleType):
            out.append(f"module {value.__name__}")
        elif isinstance(value, types.MethodType):
            out.append(f"method {value.__name__} of ")
            self.add(value.__self__, depth + 1)
        elif isinstance(value, (types.FunctionType, types.BuiltinFunctionType)):
            local = value.__qualname__.endswith(f"<locals>.{value.__name__}")
            out.append("a function" if local else f"function {value.__name__}")
        elif isinstance(value, functools.partial):
            out.append("partial ")
            self.add((value.func, value.args, value.keywords), depth + 1)
        elif not self.again(value):
            self.fresh(value, kind, depth)

    def fresh(self, value: object, kind: type, depth: int) -> None:
        """An object that is written out because it has not been seen before in this step."""
        name = kind.__qualname__
        if isinstance(value, (io.StringIO, io.BytesIO)):
            self.parts.append(f"{name} closed" if value.closed else f"{name} at {value.tell()} {value.getvalue()!r}")
        elif isinstance(value, io.IOBase):
            self.parts.append(f"{name} {'closed' if value.closed else 'open'}")
        elif hasattr(kind, "__next__"):
            self.parts.append("iterator[")
            if not self.peek:
                self.guarded(lambda: self.items(itertools.islice(value, MOST_ITEMS), depth))
            self.parts.append("]")
            if self.project.owns(kind):
                self.attributes(value, depth)
        elif self.project.owns(kind):
            self.instance(value, kind, depth)
        elif isinstance(value, dict):
            self.parts.append(name + "{")
            self.pairs(dict.items(value), depth)
            self.parts.append("}")
        elif isinstance(value, (list, tuple, collections.deque, *VIEWS)):
            self.parts.append(name + "[")
            self.items(value, depth)
            self.parts.append("]")
        elif isinstance(value, (set, frozenset)):
            self.unordered(value, depth)
        else:
            self.parts.append(f"{name} {value!r}")

    def attributes(self, value: object, depth: int) -> None:
        found = dict(getattr(value, "__dict__", {}))
        for owner in type(value).__mro__:
            slots = owner.__dict__.get("__slots__", ())
            for name in (slots,) if isinstance(slots, str) else slots:
                if hasattr(value, name):
                    found[name] = getattr(value, name)
        for name in sorted(n for n in found if isinstance(n, str) and not n.startswith("_")):
            self.parts.append(f".{name}=")
            self.add(found[name], depth + 1)

    def instance(self, value: object, kind: type, depth: int) -> None:
        self.parts.append(f"<{kind.__qualname__}")
        self.attributes(value, depth)
        own = {name for owner in kind.__mro__ if owner is not object for name in vars(owner)}
        if "__len__" in own:
            self.parts.append(" len=")
            self.guarded(lambda: self.add(len(value), depth + 1))
        if "__iter__" in own and "__next__" not in own:
            self.parts.append(" iter=[")
            self.guarded(lambda: self.items(iter(value), depth))
            self.parts.append("]")
        if "keys" in own and callable(getattr(value, "items", None)):
            self.parts.append(" items=")
            self.guarded(lambda: self.add(value.items(), depth + 1))
        if "__repr__" in own:
            self.parts.append(" repr=")
            self.guarded(lambda: self.parts.append(repr(value)))
        self.parts.append(">")

    def guarded(self, look: object) -> None:
        """Looking at an object runs its own code, so what that raises is part of the observation."""
        try:
            look()
        except Exception as error:
            self.parts.append("raises " + self.project.error_text(error, self))


def settle(value: object, encoder: Encoder) -> str:
    """The text of a result; coroutines, context managers and returned functions are run to see what they do."""
    if isinstance(value, types.CoroutineType):
        return settle(run_async(value), encoder)
    if isinstance(value, types.AsyncGeneratorType):
        async def collect() -> list:
            return [item async for item in value]
        return "async " + encoder.text(run_async(collect()))
    if isinstance(value, contextlib._GeneratorContextManager):
        entered = encoder.text(value.__enter__())
        return f"with {entered} exit {value.__exit__(None, None, None)!r}"
    if isinstance(value, types.FunctionType | functools.partial | functools._lru_cache_wrapper):
        return encoder.text(value) + probes(value, encoder)
    return encoder.text(value)


def run_async(coroutine: object) -> object:
    import asyncio  # costs 50 ms, needed by few projects
    with asyncio.Runner() as runner:
        return runner.run(coroutine)


def probes(function: object, encoder: Encoder) -> str:
    """Calls a returned function with a few fixed inputs; twice with the first, to see a cache or a counter."""
    found = []
    for args in ((), (1,), (1,), ("ab",), ([3, 1, 2],), (1, 2), ("a", "b"), (None,)):
        try:
            found.append(encoder.text(function(*args)))
        except Exception as error:
            found.append(encoder.project.error_text(error, encoder))
    return " which returns " + "; ".join(found)
