"""Says which side of a difference looks wrong, when there is evidence, and never guesses without it."""
import math
import re
from collections.abc import Iterator
from typing import Any

from .observe import Caught
from .recipes import step_inputs, walk

INTERNAL = ("raises IndexError", "raises UnboundLocalError", "raises ZeroDivisionError", "raises AssertionError",
            "raises NameError", "raises StopIteration")
TYPE_TEXT = {
    "int": r"-?\d+", "float": r"-?[\d.]+(e[+-]?\d+)?|-?inf|nan|-?\d+", "bool": "True|False", "none": "None",
    "str": r"['\"].*['\"]", "bytes": r"b['\"].*['\"]", "list": r"\[.*\]", "vtuple": r"\(.*\)", "tuple": r"\(.*\)",
    "dict": r"\w*\{.*\}",
}
TIMED_OUT = "limit time"


def contradictions(label: str, value: Any, case: tuple) -> list[str]:
    """Checks a container-like object against itself, with the keys the case used."""
    found: list[str] = []
    with Caught() as caught:
        found += disagreements(label, value, case)
    if caught.error:
        found.append(f"going through {label} raises {type(caught.error).__name__}")
    return found[:3]


def disagreements(label: str, value: Any, case: tuple) -> Iterator[str]:
    own = {name for owner in type(value).__mro__ if owner is not object for name in vars(owner)}
    if "__iter__" not in own or "__next__" in own:
        return
    items = list(value)
    if "__len__" in own:
        if len(value) != len(items):
            yield f"len({label}) is {len(value)} but going through it gives {len(items)} items"
        for name in sorted(own & {"keys", "values", "items"}):
            if callable(getattr(value, name)) and len(shown := list(getattr(value, name)())) != len(value):
                yield f"len({label}) is {len(value)} but {label}.{name}() has {len(shown)}"
    if "__contains__" in own:
        for item in items:
            if item not in value and not (isinstance(item, float) and math.isnan(item)):
                yield f"{item!r} comes up when going through {label}, yet `in` says it is not there"
        used = {recipe[1] for step in case for top in step_inputs(step) for recipe in walk(top)
                if recipe[0] == "v" and isinstance(recipe[1], (str, int, bytes))}
        if not items or not isinstance(items[0], tuple):
            for key in sorted(used, key=repr):
                if key in value and key not in items:
                    yield f"{key!r} is in {label}, yet going through it never shows it"


def fits(shape: tuple | None, text: str) -> bool | None:
    """Whether a result has the type the annotation promises; None when that cannot be told."""
    if shape is None:
        return None
    options = shape[1] if shape[0] == "or" else (shape,)
    patterns = [TYPE_TEXT[option[0]] for option in options if option[0] in TYPE_TEXT]
    if len(patterns) < len(options) or text.startswith(("raises", "limit", "same#", "async", "with ")):
        return None
    return any(re.fullmatch(pattern, text, re.DOTALL) for pattern in patterns)


def verdict(what: str, texts: tuple[str, str], expected: str | None, returns: tuple | None,
            broken: tuple[list[str], list[str]]) -> tuple[str, str]:
    """("old" | "new" | "unclear", reason) for the observations of the shortest case."""
    sides = ("old", "new")
    if expected is not None and what == "result":
        right = [plain(text) == plain(expected) for text in texts]
        if right[0] != right[1]:
            return sides[right[0]], f"a test or doctest of the project expects {expected}"
    for side in (0, 1):
        if broken[side] and not broken[1 - side]:
            return sides[side], f"its object contradicts itself: {broken[side][0]}"
    for side in (0, 1):
        mine, other = texts[side], texts[1 - side]
        if mine.startswith("limit") and not other.startswith("limit"):
            how = "does not finish" if mine == TIMED_OUT or "hangs" in mine else "runs out of memory or stack"
            return sides[side], f"it {how}, the other version answers"
        if fits(returns, mine) is False and fits(returns, other):
            return sides[side], "the result does not have the type the function's annotation promises"
    for side in (0, 1):
        if texts[side].startswith(INTERNAL) and not texts[1 - side].startswith("raises"):
            return sides[side], "it fails with an internal error where the other version answers"
    if what == "arguments after":
        return "unclear", "one version changes what it was given, or changes it differently"
    if "raises crash" in texts:
        return "unclear", "one version fails with a wrong-type error; the input may not be one the code is meant for"
    return "unclear", "nothing in the code, its tests or its annotations says which result is right"


def plain(text: str) -> str:
    return re.sub(r"\s+", "", text)
