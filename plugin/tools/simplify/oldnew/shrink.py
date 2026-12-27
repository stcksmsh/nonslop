"""Makes a case that shows a difference as short as it can while it still shows it."""
import time
from collections.abc import Callable, Iterator

from .recipes import (SEQUENCES, case_weight, children, drop_step, step_inputs, uses, with_children,
                      with_inputs)

BATCH = 24


def smaller(recipe: tuple) -> Iterator[tuple]:
    """Simpler recipes, the boldest cuts first."""
    kind = recipe[0]
    if kind == "v":
        yield from smaller_value(recipe[1])
        return
    if kind in SEQUENCES or kind == "dict":
        items = recipe[1]
        for size in dict.fromkeys((len(items), len(items) // 2, len(items) // 4, 1)):
            for start in range(0, len(items), size) if size else ():
                yield (kind, items[:start] + items[start + size:])
        if kind in ("iter", "tuple", "fset", "set"):
            yield ("list", items)
    elif kind == "times":
        yield recipe[1]
        for count in (1, recipe[2] // 2, recipe[2] * 3 // 4, recipe[2] - 10, recipe[2] - 1):
            if 0 < count < recipe[2]:
                yield ("times", recipe[1], count)
    elif kind == "nest":
        yield from (("nest", n) for n in (1, 2, recipe[1] // 2, recipe[1] - 1) if 0 < n < recipe[1])
    elif kind in ("path", "file"):
        yield from ((*recipe[:-1], text) for text in shorter_text(recipe[-1]))
    elif kind == "fn" and recipe[1] not in ("id", "none"):
        yield ("fn", "id")
        yield ("fn", "none")
    parts = children(recipe)
    if kind != "new":
        yield from parts
    for index, part in enumerate(parts):
        for less in smaller(part):
            yield with_children(recipe, [*parts[:index], less, *parts[index + 1:]])


def shorter_text(text: str) -> Iterator[str]:
    for size in dict.fromkeys((len(text), len(text) // 2, len(text) // 4, len(text) // 8, 1)):
        for start in range(0, len(text), size) if size else ():
            yield text[:start] + text[start + size:]
    for index, char in enumerate(text[:40]):
        for simple in "a 0":
            if char != simple and (char not in "a 0" or simple == "a"):
                yield text[:index] + simple + text[index + 1:]


def smaller_value(value: object) -> Iterator[tuple]:
    if isinstance(value, bool) or value is None or value is Ellipsis:
        if value is not None:
            yield ("v", None)
        if value is True:
            yield ("v", False)
        return
    if isinstance(value, int):
        near = (value // 2, value * 3 // 4, value - 1) if value > 0 else (-value, value // 2, value + 1)
        options: tuple = (0, 1, 2, *near)
        yield from (("v", n) for n in dict.fromkeys(options) if abs(n) < abs(value) or n == -value > 0)
    elif isinstance(value, float):
        whole = int(value) if abs(value) < 1e15 else 0
        yield from (("v", n) for n in dict.fromkeys((0.0, 1.0, float(whole), round(value, 1) if value == value else 0.0))
                    if repr(n) != repr(value) and len(repr(n)) <= len(repr(value)))
    elif isinstance(value, str):
        yield from (("v", text) for text in shorter_text(value))
    elif isinstance(value, bytes):
        yield from (("v", text.encode("latin-1")) for text in shorter_text(value.decode("latin-1")))


def smaller_cases(case: tuple) -> Iterator[tuple]:
    if len(case) > 3:
        half = len(case) // 2
        for start in (half, 1):
            kept = case
            for index in range(min(start + half, len(case)) - 1, start - 1, -1):
                if index < len(kept):
                    kept = drop_step(kept, index)
            if kept:
                yield kept
    for index in range(len(case) - 1, -1, -1):
        less = drop_step(case, index)
        if less:
            yield less
    for index, step in enumerate(case):
        names = [name for name, _ in step[-1]]
        for gone in range(len(names)):
            yield (*case[:index], (*step[:-1], step[-1][:gone] + step[-1][gone + 1:]), *case[index + 1:])
        if step[-2] and not names and not (step[0] == "op" and step[2].startswith("set ")):
            yield (*case[:index], (*step[:-2], step[-2][:-1], ()), *case[index + 1:])
        inputs = step_inputs(step)
        for place, recipe in enumerate(inputs):
            for less in smaller(recipe):
                yield (*case[:index], with_inputs(step, [*inputs[:place], less, *inputs[place + 1:]]), *case[index + 1:])


def valid(case: tuple) -> bool:
    return bool(case) and all(max(uses(step), default=-1) < index for index, step in enumerate(case))


def shortest(case: tuple, still: Callable[[list[tuple]], list[bool]], seconds: float) -> tuple:
    """`still` says for a list of cases which of them show the same difference."""
    end, tried = time.monotonic() + seconds, {case}
    better = True
    while better and time.monotonic() < end:
        better, batch = False, []
        now = case_weight(case)
        for less in smaller_cases(case):
            if less in tried or not valid(less) or case_weight(less) >= now:
                continue
            tried.add(less)
            batch.append(less)
            if len(batch) == BATCH:
                if found := first(batch, still):
                    break
                batch = []
                if time.monotonic() > end:
                    return case
        else:
            found = first(batch, still)
        if found:
            case, better = found, True
    return case


def first(batch: list[tuple], still: Callable[[list[tuple]], list[bool]]) -> tuple | None:
    good = [case for case, shows in zip(batch, still(batch), strict=True) if shows] if batch else []
    return min(good, key=case_weight) if good else None
