"""Compares processor time of the two versions on the slowest cases found and on larger inputs."""
import dataclasses
import time

from .generate import Generator
from .worker import Worker

SHORTEST = 0.0002  # seconds; below this the clock says more about the machine than about the code
SIZES = (300, 3000)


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
        times = fastest(old, case, 3), fastest(new, case, 3)
        if None in times:
            continue
        found.cases += 1
        found.old += times[0]
        found.new += times[1]
        ratio = times[1] / max(times[0], SHORTEST)
        if ratio > max(found.worst, allowed) and times[1] > SHORTEST:
            ratio, times = confirmed(old, new, case)
        if ratio > found.worst:
            found.worst, found.case, found.times = ratio, case, times
    return found


def confirmed(old: Worker, new: Worker, case: tuple) -> tuple[float, tuple[float, float]]:
    """Takes turns, so that a busy moment of the machine cannot hit one side only."""
    rounds = [(fastest(old, case, 2), fastest(new, case, 2)) for _ in range(4)]
    times = tuple(min((r[side] for r in rounds if r[side] is not None), default=0.0) for side in (0, 1))
    return times[1] / max(times[0], SHORTEST), times


def grown_cases(generator: Generator, cases: list[tuple]) -> list[tuple]:
    """Large versions of small cases, for growth in time and in stack depth."""
    found = (generator.grown(case, size) for case in cases for size in SIZES)
    return list(dict.fromkeys(case for case in found if case is not None))
