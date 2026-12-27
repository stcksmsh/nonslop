"""How good the generated inputs are on this very code: plants faults in the old version and counts those they notice."""
import collections
import dataclasses
import os
import select
import time
from collections.abc import Callable
from typing import Any

from . import mutants, sources
from .controls import World
from .generate import Generator
from .meant import LIKELY, UNUSUAL, Meant
from .plan import Plan
from .recipes import holds_nan
from .search import Search
from .worker import LoadError, Version, Worker, read_message, write_message

STAGE = 500


@dataclasses.dataclass
class Strength:
    planted: int = 0
    caught: int = 0
    kinds: dict[str, list[int]] = dataclasses.field(default_factory=dict)  # kind -> [caught, planted]
    owners: dict[str, list[int]] = dataclasses.field(default_factory=dict)
    survivors: list[mutants.Mutant] = dataclasses.field(default_factory=list)
    killers: list[tuple] = dataclasses.field(default_factory=list)

    def share(self) -> float:
        return self.caught / self.planted if self.planted else 0.0


@dataclasses.dataclass
class Pool:
    """Cases already run in the old version, with what it answered and which lines each one ran."""
    cases: list[tuple]
    digests: list[bytes]
    lines: list[set[int]]
    lost: int  # cases left out because the old version is too slow on them or changes its answer


def make_pool(cases: list[tuple], old: Worker, apart: Worker, meant: Meant | None) -> Pool:
    """Leaves out cases the old version does not finish or answers differently from one process to the next, those
    with a NaN, which can place a set in another order each time, and those whose differences would not count in the
    comparison either."""
    here, there = old.run(cases), apart.run(cases)
    keep = [index for index, (a, b) in enumerate(zip(here, there, strict=True)) if a[0] == b[0] and "l" not in a[1]]
    lost = len(cases) - len(keep)
    keep = [index for index in keep if not holds_nan(cases[index])]
    if meant:
        known = old.ask_or(None, "resolved", [cases[index] for index in keep]) or [cases[index] for index in keep]
        keep = [index for index, case in zip(keep, known, strict=True)
                if meant.grade(case) > (LIKELY if "c" in here[index][1] else UNUSUAL)]
    kept = [cases[index] for index in keep]
    lines = old.ask_or(None, "lines", kept) or [set() for _ in kept]
    return Pool(kept, [here[index][0] for index in keep], lines, lost)


def spread(count: int, processes: int, work: Callable[[], Callable[[int], Any]]) -> dict[int, Any]:
    """Runs work()(0) .. work()(count - 1) in forked processes that each take the next free number."""
    numbers, feeder = os.pipe()
    os.write(feeder, b"".join(index.to_bytes(4) for index in range(count)))
    os.close(feeder)
    children = {}
    for _ in range(min(processes, count)):
        reader, writer = os.pipe()
        pid = os.fork()
        if not pid:
            code = 1
            try:
                run = work()
                while number := os.read(numbers, 4):
                    write_message(writer, (int.from_bytes(number), run(int.from_bytes(number))))
                code = 0
            finally:
                os._exit(code)
        os.close(writer)
        children[reader] = pid
    os.close(numbers)
    found = {}
    while children:
        for reader in select.select(list(children), [], [])[0]:
            try:
                index, answer = read_message(reader)
                found[index] = answer
            except EOFError:
                os.close(reader)
                os.waitpid(children.pop(reader), 0)
    if len(found) < count:
        raise RuntimeError("a process that ran planted faults stopped early")
    return found


def measure(version: Version, world: World, focus: set[str], pool: Pool, plan: Plan, wanted: set[str], *, most: int,
            seconds: float, processes: int, seed: int,
            meant: Meant | None) -> Strength:
    source = version.source()
    started = time.monotonic()
    planted = mutants.planted(source, os.path.join(os.path.realpath(version.root), version.path), focus, most, seed)
    versions = [dataclasses.replace(version, overlay={**version.overlay, version.path: code}, watch=False)
                for _, code in planted]
    literals = sources.literals([source])

    def by_pool() -> Callable[[int], Any]:
        return lambda index: from_pool(versions[index], world, planted[index][0].line, pool, plan.promises)

    results = spread(len(planted), processes, by_pool)
    alive = [index for index, answer in sorted(results.items()) if answer == "alive"]
    left = seconds - (time.monotonic() - started)
    if alive and left > 0:
        each = min(12.0, max(1.0, left * processes / len(alive)))

        def by_hunt() -> Callable[[int], Any]:
            old = Worker(version, world)
            apart = Worker(version, world, apart=True) if pool.lost else None

            def hunt(number: int) -> Any:
                index = alive[number]
                if time.monotonic() - started > seconds * 1.5:
                    return "alive"
                near = [case for case, lines in zip(pool.cases, pool.lines, strict=True)
                        if planted[index][0].line in lines]
                generator = Generator(plan, literals, (near or pool.cases)[:60], seed + index, wanted)
                other = Worker(versions[index], world)
                try:
                    search = Search(old, other, apart, meant)
                    search.explore(generator, time.monotonic() + each, 1)
                    return next((d.case for d in search.found.values()), "alive")
                finally:
                    other.close()
            return hunt
        for number, answer in spread(len(alive), processes, by_hunt).items():
            results[alive[number]] = answer
    return tally([mutant for mutant, _ in planted], results)


def from_pool(version: Version, world: World, line: int, pool: Pool, promises: dict[str, str]) -> Any:
    """The first case of the pool that notices this fault, "promise" when a name or signature shows it, "alive", or None
    when the module does not even load."""
    try:
        worker = Worker(version, world)
    except LoadError:
        return None
    try:
        if worker.ask_or(None, "promises") != promises:
            return "promise"
        order = [index for index, lines in enumerate(pool.lines) if line in lines] or list(range(len(pool.cases)))
        for begin in range(0, len(order), STAGE):
            part = order[begin:begin + STAGE]
            index = worker.first_other([pool.cases[i] for i in part], [pool.digests[i] for i in part])
            if index is not None:
                return pool.cases[part[index]]
        return "alive"
    finally:
        worker.close()


def tally(planted: list[mutants.Mutant], results: dict[int, Any]) -> Strength:
    found = Strength()
    kinds: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    owners: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    for index, mutant in enumerate(planted):
        answer = results.get(index)
        if answer is None:
            continue
        caught = answer != "alive"
        found.planted += 1
        found.caught += caught
        for group in (kinds[mutant.kind], owners[mutant.owner]):
            group[0] += caught
            group[1] += 1
        if caught and answer != "promise":
            found.killers.append(answer)
        elif not caught:
            found.survivors.append(mutant)
    found.kinds, found.owners = dict(kinds), dict(owners)
    return found
