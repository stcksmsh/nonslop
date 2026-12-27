"""Compares processor time of the two versions on the slowest cases found and on larger inputs."""
import collections
import dataclasses
import time

from .generate import Generator
from .recipes import step_inputs, with_inputs
from .search import target_of
from .worker import Worker

SHORTEST = 0.0002  # seconds; below this the clock says more about the machine than about the code
SIZES = (300, 3000)
EXAMPLES = 4  # cases that each input of each function is grown in


@dataclasses.dataclass
class Speed:
    cases: int = 0
    old: float = 0.0
    new: float = 0.0
    worst: float = 0.0  # how many times slower the new version is on `case`
    case: tuple | None = None
    times: tuple[float, float] = (0.0, 0.0)


def fastest(worker: Worker, case: tuple, repeats: int) -> float | None:
    return worker.ask_or(None, "seconds", case, repeats)


def measure(old: Worker, new: Worker, cases: list[tuple], allowed: float, until: float) -> Speed:
    found = Speed()
    for case in cases:
        if time.monotonic() > until:
            break
        before, after = fastest(old, case, 3), fastest(new, case, 3)
        if before is None or after is None:
            continue
        found.cases += 1
        found.old += before
        found.new += after
        ratio, times = after / max(before, SHORTEST), (before, after)
        if ratio > max(found.worst, allowed) and after > SHORTEST:
            ratio, times = confirmed(old, new, case)
        if ratio > found.worst:
            found.worst, found.case, found.times = ratio, case, times
    return found


def confirmed(old: Worker, new: Worker, case: tuple) -> tuple[float, tuple[float, float]]:
    """Takes turns, so that a busy moment of the machine cannot hit one side only."""
    rounds = [(fastest(old, case, 2), fastest(new, case, 2)) for _ in range(4)]
    before, after = (min((seconds for seconds in side if seconds is not None), default=0.0) for side in zip(*rounds, strict=True))
    return after / max(before, SHORTEST), (before, after)


def grown_cases(generator: Generator, cases: list[tuple], wanted: set[str]) -> list[tuple]:
    """Large and deep versions of small cases. Every input of every function of interest gets its turn early, because one
    that never does could hide slower growth or recursion that runs out of stack."""
    spots: dict[tuple, dict[str, list[tuple]]] = {}
    for case in cases:
        for index, step in enumerate(case):
            target = target_of(case, index)
            if target not in wanted and target.split(".")[0] not in wanted:
                continue
            for place, recipe in enumerate(step_inputs(step)):
                kind = type(recipe[1]).__name__ if recipe[0] == "v" else recipe[0]
                spots.setdefault((target, place), {}).setdefault(kind, []).append((case, index, place))
    queues = [collections.deque() for _ in spots]
    for queue, kinds in zip(queues, spots.values(), strict=True):
        for size in reversed(SIZES):
            for turn in range(EXAMPLES):
                for case, index, place in (places[turn] for places in kinds.values() if turn < len(places)):
                    recipe = step_inputs(case[index])[place]
                    queue.extend(replaced(case, index, place, larger) for larger in generator.larger(recipe, size))
    queues.append(collections.deque(generator.repeated(case, SIZES[0]) for case in cases[:200] if len(case) > 2))
    found: dict[tuple, None] = {}
    while any(queues):
        found |= dict.fromkeys(queue.popleft() for queue in queues if queue)
    return list(found)


def replaced(case: tuple, index: int, place: int, recipe: tuple) -> tuple:
    inputs = step_inputs(case[index])
    inputs[place] = recipe
    return (*case[:index], with_inputs(case[index], inputs), *case[index + 1:])
