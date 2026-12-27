"""Steers inputs to the edges of comparisons. Where the code asks `high - low > 10000`, random inputs almost never have
a gap of exactly 10000, and that is where `>` and `>=` part. A copy of the code reports how far apart the two sides of
each comparison were; changing one number, length or repeat of an input by one shows how the gap follows, and from that
the input that lands on the edge is worked out."""
import ast
import collections
import dataclasses
import math
import re
import time
from collections.abc import Iterator
from typing import Any

from . import sources
from .generate import Generator, numbered
from .observe import REPORT
from .project import Compiled
from .recipes import SEQUENCES, children, step_inputs, uses, with_children, with_inputs
from .search import Search
from .worker import Version, Worker

NAMES = {ast.Lt: "lt", ast.LtE: "le", ast.Gt: "gt", ast.GtE: "ge", ast.Eq: "eq", ast.NotEq: "ne"}
SIMPLE = (ast.Name, ast.Constant, ast.Attribute)
NUMBERS = re.compile(r"\d{1,9}")
MOST_KNOBS = 24
MOST_LONGER = {"text": 100_000, "items": 5000, "again": 300}
EXAMPLES = 6  # how many different inputs are led to the edge of each comparison
AROUND = (-1, 0, 1)

Knob = tuple[int, tuple[int, ...], str, int]  # step, way to the part of its input, what to turn, which number in a text


class Reporting(ast.NodeTransformer):
    """Puts a call to `report` where the lines of interest compare. A chain is left alone when a later part of it could
    do anything, because all parts are worked out before the call."""

    def __init__(self, lines: set[int]) -> None:
        self.lines, self.places = lines, 0

    def visit_Compare(self, node: ast.Compare) -> ast.expr:
        self.generic_visit(node)
        if node.lineno not in self.lines or any(type(kind) not in NAMES for kind in node.ops) \
                or not all(isinstance(part, SIMPLE) for part in node.comparators[1:]):
            return node
        self.places += 1
        names = " ".join(NAMES[type(kind)] for kind in node.ops)
        return ast.copy_location(ast.Call(ast.Name(REPORT, ast.Load()), [
            ast.Constant(self.places), ast.Constant(names), node.left, *node.comparators], []), node)


def reporting(version: Version, focus: set[str]) -> Version | None:
    """The version with its comparisons reported; None when there is nothing to report."""
    source = version.source()
    tree = ast.parse(source)
    known = sources.definitions(tree)
    lines = {line for name in focus & known.keys() if not isinstance(known[name], ast.ClassDef)
             for line in sources.lines_of(known[name])}
    if sources.MODULE_LEVEL in focus:
        lines = set(range(1, len(source.splitlines()) + 1))
    changer = Reporting(lines)
    tree = ast.fix_missing_locations(changer.visit(tree))
    if not changer.places:
        return None
    code = compile(tree, version.path, "exec", dont_inherit=True)
    return dataclasses.replace(version, overlay={**version.overlay, version.path: Compiled(code, source)}, watch=False,
                               reports=True)


# ---- what can be turned in an input


def parts_of(recipe: tuple, way: tuple[int, ...] = ()) -> Iterator[tuple[tuple[int, ...], tuple]]:
    yield way, recipe
    for place, child in enumerate(children(recipe)[:12]):
        yield from parts_of(child, (*way, place))


def knobs(case: tuple) -> Iterator[Knob]:
    for index, step in enumerate(case):
        for place, top in enumerate(step_inputs(step)):
            for way, part in parts_of(top, (place,)):
                if part[0] == "v" and type(part[1]) in (int, float):
                    yield index, way, "number", 0
                elif part[0] == "v" and isinstance(part[1], (str, bytes)):
                    yield index, way, "text", 0
                    if isinstance(part[1], str):
                        yield from ((index, way, "number in text", n) for n in range(min(4, len(NUMBERS.findall(part[1])))))
                elif part[0] in SEQUENCES and part[1]:
                    yield index, way, "items", 0
        if index and uses(step) == {0}:
            yield index, (), "again", 0


def stretched(whole: Any, change: int, most: int) -> Any:
    if change < 0:
        return whole[:change] if -change <= len(whole) else None
    return whole + whole[-1:] * change if whole and change <= most else None


def turned_part(part: tuple, kind: str, number: int, change: float) -> tuple | None:
    value: Any = part[1]
    if kind == "number":
        return ("v", value + (int(change) if type(value) is int else change))
    if kind == "number in text":
        found = list(NUMBERS.finditer(value))[number]
        new = int(found[0]) + int(change)
        return ("v", f"{value[:found.start()]}{new}{value[found.end():]}") if new >= 0 else None
    longer = stretched(value, int(change), MOST_LONGER[kind])
    return None if longer is None else (part[0], longer)


def turned(case: tuple, knob: Knob, change: float) -> tuple | None:
    """The case with one thing changed by this much, or None when that cannot be."""
    index, way, kind, number = knob
    step = case[index]
    if kind == "again":
        if not 0 < change <= MOST_LONGER[kind]:
            return None
        more = (with_inputs(step, [numbered(recipe, n + 1) for recipe in step_inputs(step)]) for n in range(int(change)))
        return (*case[:index + 1], *more, *case[index + 1:]) if index == len(case) - 1 or \
            not any(uses(later) - {0} for later in case[index + 1:]) else None

    def change_at(recipe: tuple, rest: tuple[int, ...]) -> tuple | None:
        if not rest:
            return turned_part(recipe, kind, number, change)
        inner = children(recipe)
        new = change_at(inner[rest[0]], rest[1:])
        if new is None:
            return None
        inner[rest[0]] = new
        return with_children(recipe, inner)

    inputs = step_inputs(step)
    new = change_at(inputs[way[0]], way[1:])
    if new is None:
        return None
    inputs[way[0]] = new
    return (*case[:index], with_inputs(step, inputs), *case[index + 1:])


# ---- finding the edges


class Edges:
    """Works on one version; `gaps` is asked of a worker that runs the reporting copy."""

    def __init__(self, worker: Worker, search: Search, generator: Generator, until: float) -> None:
        self.worker, self.search, self.generator, self.until = worker, search, generator, until
        self.reached: collections.Counter[int] = collections.Counter()
        self.places: set[int] = set()

    def gaps(self, cases: list[tuple]) -> list[dict[int, float]]:
        return self.worker.ask_or([{} for _ in cases], "gaps", cases)

    def lead(self, enough: int) -> None:
        """Takes the inputs that came nearest to each edge, a few for each, and runs what lands on it."""
        cases = self.generator.corpus[-1200:]
        nearest: dict[int, list[tuple[float, int]]] = collections.defaultdict(list)
        for index, gaps in enumerate(self.gaps(cases)):
            for place, gap in gaps.items():
                nearest[place].append((abs(gap), index))
        self.places = set(nearest)
        turns = [[index for _, index in sorted(found)] for found in nearest.values()]
        for turn in range(EXAMPLES):
            for place, order in zip(nearest, turns, strict=True):
                if time.monotonic() > self.until or len(self.search.found) >= enough:
                    return
                spaced = order[turn * max(1, len(order) // (4 * EXAMPLES)):][:1]  # not only the nearest: they are alike
                if spaced:
                    self.run(self.landing(cases[spaced[0]], place), place)

    def landing(self, case: tuple, place: int) -> list[tuple]:
        """Changed copies of the case for which this comparison should stand on its edge or right next to it."""
        turns = list(dict.fromkeys(knobs(case)))
        if len(turns) > MOST_KNOBS:
            turns = self.generator.random.sample(turns, MOST_KNOBS)
        tried = [(knob, new) for knob in turns if (new := turned(case, knob, 1)) is not None]
        before, *after = self.gaps([case, *(new for _, new in tried)])
        start, found = before.get(place), []
        if start is None:
            return []
        for (knob, _), gaps in zip(tried, after, strict=False):
            slope = gaps.get(place, start) - start
            if not slope:
                continue
            exact = -start / slope
            for aside in AROUND:
                change = exact + aside if knob[2] == "number" else round(exact) + aside
                new = turned(case, knob, change if abs(change) < 1e15 else 0) if change else case
                if new is not None:
                    found.append(new)
        return list(dict.fromkeys(found))

    def run(self, cases: list[tuple], place: int) -> None:
        if not cases:
            return
        olds, _ = self.search.compare(cases)
        self.search.at_edges.update(cases)
        for case, old, gaps in zip(cases, olds, self.gaps(cases), strict=True):
            if abs(gaps.get(place, math.inf)) <= 1 and "l" not in old[1]:
                self.reached[place] += gaps[place] == 0
                self.generator.keep(case)
