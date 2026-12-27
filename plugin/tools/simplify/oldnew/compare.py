"""The comparison from start to verdict: a job goes in, a result comes out, both plain JSON data."""
import ast
import dataclasses
import os
import random
import tempfile
import time

from . import controls, edges, harvest, judge, sources, speed, strength
from .generate import Generator
from .meant import UNUSUAL, Meant
from .plan import Plan
from .recipes import show_case, step_inputs, walk
from .script import reproducer
from .search import Difference, Search, target_of
from .shrink import shortest
from .worker import LoadError, Version, Worker, imports_of, preload

ENOUGH_DIFFERENCES = 6
MOST_UNUSUAL = 3
POOL_RANDOM = 3000
MENDED = 40  # ordinary inputs made from each unusual one that shows a difference
MOST_UNSTABLE = 0.2


class Refused(Exception):
    """The versions cannot be compared well enough; the text says why."""


@dataclasses.dataclass
class Settings:
    seconds: float = 60.0
    seed: int = 1
    mutants: int = 120
    min_caught: float = 0.8
    max_slowdown: float = 2.0
    processes: int = 2
    limit: float = 0.2
    strict: bool = False
    digits: int | None = None
    ignore: tuple[str, ...] = ()


class Comparison:
    def __init__(self, job: dict, area: str) -> None:
        known = {field.name for field in dataclasses.fields(Settings)}
        self.settings = Settings(**{name: value for name, value in job.items() if name in known})
        self.job, self.started = job, time.monotonic()
        self.old_version = self.version(job["old"], area, "old")
        self.both = bool(job.get("new"))  # without a new version the old one stands in, to see how well it can be checked
        self.new_version = self.version(job["new"], area, "new") if self.both else self.old_version
        self.old_source, self.new_source = self.old_version.source(), self.new_version.source()
        self.workers: list[Worker] = []
        self.strength: strength.Strength | None = None
        self.result: dict = {"module": job["old"]["module"], "path": job["old"]["path"]}
        self.world = controls.World()
        preload(imports_of(self.old_version, self.world))

    def version(self, side: dict, area: str, name: str) -> Version:
        settings = self.settings
        larger = 3 if name == "new" else 1
        root = os.path.abspath(side["root"])  # workers change the folder
        return Version(root, side["module"], side["path"], side.get("overlay", {}), os.path.join(area, name),
                       tuple(self.job.get("also", ())), settings.limit * larger, (1 << 30) + (larger - 1) * (1 << 28),
                       settings.strict, settings.digits, tuple(settings.ignore))

    def at(self, share: float) -> float:
        """The moment when this share of the time is used."""
        return self.started + self.settings.seconds * share

    def until(self, share: float, least: float) -> float:
        """Like `at`, but never less than `least` of the time from now, so that no phase is squeezed out by another."""
        return max(self.at(share), time.monotonic() + self.settings.seconds * least)

    def worker(self, version: Version, *, apart: bool = False) -> Worker:
        made = Worker(version, self.world, apart=apart)
        self.workers.append(made)
        return made

    # ---- what to compare

    def set_focus(self) -> None:
        old, new = self.old_source, self.new_source
        if self.both:
            focus = sources.changed(old, new)
        else:
            focus = set(self.job.get("focus") or sources.codes(old).keys() - {sources.MODULE_LEVEL})
        if not focus:
            raise Refused("the two versions have the same code; only comments, docstrings or layout differ")
        self.focus = focus
        self.plan: Plan = self.old.ask("plan")
        self.wanted = self.reachable()
        in_both = set(sources.codes(old)) & set(sources.codes(new))
        direct = {name.split(".")[0] for name in focus} & in_both
        if not self.wanted and direct:  # only private names changed and nothing public leads to them
            self.old_version, self.new_version = (
                dataclasses.replace(version, also=(*version.also, *sorted(direct)))
                for version in (self.old_version, self.new_version))
            self.old.version = self.old_version
            self.old.restart()
            self.plan = self.old.ask("plan")
            self.wanted = self.reachable()
        if not self.wanted:
            raise Refused("nothing that can be called in this module leads to the changed code: "
                          + ", ".join(sorted(focus)))
        self.result |= {"changed": sorted(focus), "called": sorted(self.wanted)}

    def reachable(self) -> set[str]:
        """What can be called and leads to the changed code, in either version."""
        reach = sources.reaching(self.old_source, self.focus) | sources.reaching(self.new_source, self.focus)
        return {name for name in reach if name in self.plan.functions or name.split(".")[0] in self.plan.classes}

    def prepare(self) -> None:
        try:
            self.old = self.worker(self.old_version)
        except LoadError as error:
            raise Refused(f"the old version cannot be imported: {error}") from error
        self.set_focus()
        self.apart = self.worker(self.old_version, apart=True)
        tests = self.job.get("tests", [])
        seeds, self.expected = harvest.harvest(self.plan, [self.old_source], tests)
        tops = {name.split(".")[0] for name in self.wanted}
        self.seeds = [case for case in seeds
                      if {target_of(case, index).split(".")[0] for index in range(len(case))} & tops]
        known = list(dict.fromkeys((self.old_source, self.new_source)))
        attributes = {f"{top}.{name}" for source in known for top in tops & self.plan.classes.keys()
                      for name in sources.mentioned_in(source, self.focus)}
        self.generator = Generator(self.plan, sources.literals([*known, *tests[:5]]), [], self.settings.seed,
                                   self.wanted | attributes)
        self.meant = None if self.settings.strict else Meant(self.plan, seeds)
        self.new = self.worker(self.new_version) if self.both else self.old

    def promises(self) -> list[dict]:
        """Names, signatures and values that other code may rely on."""
        old, new = self.plan.promises, self.new.ask("promises")
        self.result["new_public_names"] = sorted(new.keys() - old.keys())
        return [{"input": f"m.{name}", "what": "name, signature or value", "old": old[name],
                 "new": new.get(name, "not there"), "side": "unclear", "times_seen": 1, "target": name,
                 "why": "other code may rely on this name as it was"}
                for name in sorted(old) if old.get(name) != new.get(name)]

    # ---- comparing

    def explore(self) -> None:
        self.search = Search(self.old, self.new, self.apart, self.meant)
        olds, _ = self.search.compare(self.seeds)
        for case, old in zip(self.seeds, olds, strict=True):
            if "l" not in old[1]:
                self.generator.keep(case)
        self.search.explore(self.generator, self.at(0.28), ENOUGH_DIFFERENCES)
        self.go_to_the_edges()
        if self.both:
            self.search.compare(self.generator.corpus[-1500:], look_often=True)

    def mend_unusual(self) -> None:
        """What differs on an input the code is not meant for often differs on an ordinary one of the same form too."""
        if self.search.found or self.meant is None:
            return
        cases = [difference.case for difference in self.search.unusual.values()]
        for case, known in zip(cases, self.old.ask_or(cases, "resolved", cases), strict=True):
            self.search.compare(list(dict.fromkeys(
                self.meant.mended(case, known, self.generator.argument) for _ in range(MENDED))))

    def go_to_the_edges(self) -> None:
        """In both versions: a comparison may be only in one of them."""
        for version, share in ((self.old_version, 0.36), (self.new_version, 0.42))[:1 + self.both]:
            copy = edges.reporting(version, self.focus) if len(self.search.found) < ENOUGH_DIFFERENCES else None
            if copy:
                edges.Edges(self.worker(copy), self.search, self.generator, self.until(share, 0.04)).lead(ENOUGH_DIFFERENCES)

    def measure_strength(self) -> None:
        fresh = [self.generator.case()[0] for _ in range(POOL_RANDOM)]
        cases = list(dict.fromkeys([*self.generator.corpus, *fresh]))
        if len(cases) > 2 * POOL_RANDOM:
            cases = random.Random(self.settings.seed).sample(cases, 2 * POOL_RANDOM)
        pool = strength.make_pool(cases, self.old, self.apart, self.meant)
        if self.both:
            self.search.compare(pool.cases)
        if pool.lost > len(cases) * MOST_UNSTABLE:
            raise Refused(f"on {pool.lost} of {len(cases)} inputs the old version does not finish in time or answers "
                          "differently from one run to the next, so a real difference could not be told from noise")
        self.strength = strength.measure(
            self.old_version, self.world, self.focus & sources.codes(self.old_source).keys(), pool, self.plan,
            self.wanted, most=self.settings.mutants, seconds=max(self.at(0.8) - time.monotonic(), 5.0),
            processes=self.settings.processes, seed=self.settings.seed, meant=self.meant)
        for case in self.strength.killers:
            self.generator.keep(case)
        if self.both:
            self.search.compare(self.strength.killers)

    def likely(self, cases: list[tuple]) -> list[tuple]:
        """The cases the code seems to be meant for."""
        if self.meant is None:
            return cases
        resolved = self.old.ask_or(cases, "resolved", cases)
        return [case for case, known in zip(cases, resolved, strict=True) if self.meant.grade(known) != UNUSUAL]

    def try_slow_ones_again(self) -> None:
        """Without this, a mistake that needs a slow input would never show and the result would not say so."""
        cases = list(self.search.out_of_time)
        random.Random(self.settings.seed).shuffle(cases)
        self.search.try_again(sorted(cases, key=lambda case: (
            self.meant is not None and self.meant.grade(case) == UNUSUAL, case not in self.search.at_edges)),
            self.until(0.95, 0.05))

    def measure_speed(self) -> None:
        """Large inputs show slower growth and recursion that runs out of stack; the slowest small ones are timed too."""
        corpus = self.generator.corpus
        shuffled = random.Random(self.settings.seed).sample(corpus, len(corpus))
        varied = shuffled[:40]
        small = self.likely(shuffled)
        ends = dict(zip(small, self.old.run(small), strict=True))
        small.sort(key=lambda case: (ends[case][1].strip("o") != "", len(case)))  # an error would end a large one early
        grown = speed.grown_cases(self.generator, small, self.wanted)
        ran = 0
        until = self.until(0.9, 0.15)
        while ran < len(grown) and time.monotonic() < until:
            self.search.compare(grown[ran:ran + 40])
            ran += 40
        grown = grown[:ran]
        slow = list(dict.fromkeys(self.search.slow))[:10]
        timing = speed.measure(self.old, self.new, [*slow, *grown, *varied], self.settings.max_slowdown,
                               self.until(1.0, 0.05))
        self.result["speed"] = {
            "cases": timing.cases, "large_inputs": len(grown), "old_seconds": round(timing.old, 5),
            "new_seconds": round(timing.new, 5), "worst_ratio": round(timing.worst, 2),
            "worst_times": [round(seconds, 6) for seconds in timing.times],
            "worst_input": shorten(show_case(timing.case)) if timing.case else "",
            "worst_size": largest(timing.case) if timing.case else 0}

    # ---- reporting

    def describe(self, difference: Difference, until: float) -> dict:
        case, step = difference.case, difference.step
        expected = self.expected.get(case) if step == len(case) - 1 else None
        side, why = judge.verdict(difference.what, difference.texts, expected, None, ([], []))
        if expected is None or side == "unclear":
            until = max(until, time.monotonic() + 1)
            case = shortest(case, self.search.still(difference, until), until)
            again = self.search.look(case, difference.look_often)
            if again and self.search.steady(case, difference.look_often):
                difference = dataclasses.replace(again, count=difference.count)
            case, step = difference.case, difference.step
            broken = self.old.ask_or([], "contradictions", case), self.new.ask_or([], "contradictions", case)
            returns = self.plan.returns.get(target_of(case, step)) if difference.what == "result" else None
            side, why = judge.verdict(difference.what, difference.texts, None, returns, broken)
        return {"input": show_case(case), "step": step + 1, "steps": len(case), "what": difference.what,
                "old": in_words(difference.texts[0]), "new": in_words(difference.texts[1]), "side": side, "why": why,
                "times_seen": difference.count, "target": target_of(case, step),
                "script": reproducer(case, self.old_version.module)}

    def missed_lines(self, worker: Worker, source: str, other: str = "") -> list[list]:
        """Lines of the changed definitions that no input has run; those that `other` has too are left out."""
        known, text = sources.definitions(ast.parse(source)), source.splitlines()
        inside = {line for name in self.focus if name in known and not isinstance(known[name], ast.ClassDef)
                  for line in sources.lines_of(known[name])}
        missed = [[line, text[line - 1].strip()] for line in
                  sorted((worker.ask("possible") - worker.lines_run()) & inside)]
        present = {line.strip() for line in other.splitlines()}
        return [found for found in missed if found[1] not in present]

    def facts(self) -> None:
        """What was tried, whatever the verdict."""
        search = self.search
        self.result |= {
            "inputs": search.ran, "calls": search.steps, "inputs_from_tests": len(self.seeds),
            "outcomes": {name: search.outcomes[letter] for name, letter in (
                ("returned", "o"), ("raised", "r"), ("wrong_type", "c"))},
            "calls_by_name": {name: count for name, count in search.targets.most_common() if name[:1] not in "=!"},
            "skipped_too_slow_in_old": search.limited, "skipped_changing_answers": search.unstable,
            "old_lines_never_run": self.missed_lines(self.old, self.old_source)}
        if self.both:
            self.result["new_lines_never_run"] = self.missed_lines(self.new, self.new_source, self.old_source)
        found = self.strength
        if found:
            self.result["strength"] = {
                "planted": found.planted, "caught": found.caught, "share": round(found.share(), 4),
                "by_kind": found.kinds, "by_definition": found.owners,
                "not_caught": [{"line": m.line, "in": m.owner, "kind": m.kind, "before": m.before, "after": m.after}
                               for m in found.survivors]}

    def weaknesses(self) -> list[str]:
        """Every reason why "no difference found" would claim too much."""
        reasons, found, minimum = [], self.strength or strength.Strength(), self.settings.min_caught
        if not found.planted:
            reasons.append("no fault could be planted in the changed code, so nothing shows how strong the inputs are")
        elif found.share() < minimum:
            reasons.append(f"the inputs notice only {found.caught} of {found.planted} faults planted in the old code "
                           f"({found.share():.0%}, and {minimum:.0%} is needed)")
        missed = self.result.get("new_lines_never_run")
        if missed:
            reasons.append("no input runs these changed lines of the new version: "
                           + ", ".join(str(line) for line, _ in missed[:8]))
        if not self.result["outcomes"]["returned"]:
            reasons.append("no generated call returned normally")
        return reasons

    def compare(self) -> None:
        promised = self.promises()
        self.explore()
        self.mend_unusual()
        if not self.search.found and not promised:
            self.measure_strength()
            self.mend_unusual()
        if not self.search.found and not promised:
            self.search.explore(self.generator, self.until(0.82, 0.05), 1)
            self.mend_unusual()
            self.measure_speed()
            self.try_slow_ones_again()
        self.result["differences"] = promised + self.described(self.search.found, ENOUGH_DIFFERENCES, 0.4)
        counted = {report["input"] for report in self.result["differences"]}
        self.result["on_unusual_inputs"] = [report for report in self.described(self.search.unusual, MOST_UNUSUAL, 0.1)
                                            if report["input"] not in counted]
        self.facts()

    def described(self, differences: dict[tuple, Difference], most: int, share: float) -> list[dict]:
        found = sorted(differences.values(), key=lambda d: (len(d.case), -d.count))[:most]
        each, reports = max(2.0, self.settings.seconds * share / max(1, len(found))), {}
        for difference in found:
            report = self.describe(difference, time.monotonic() + each)
            reports.setdefault((report["input"], report["what"]), report)
        return list(reports.values())

    def verdict(self) -> str:
        if self.result["differences"]:
            return "different"
        timing = self.result["speed"]
        if timing["worst_ratio"] > self.settings.max_slowdown:
            self.result["reason"] = (f"the new version takes {timing['worst_ratio']} times as long on some input "
                                     f"({self.settings.max_slowdown} is allowed)")
            return "slower"
        weak = self.weaknesses()
        if weak:
            self.result["reason"] = "no difference found, but that says too little: " + "; ".join(weak)
            return "refused"
        return "no difference found"

    def run(self) -> dict:
        try:
            self.prepare()
            if self.both:
                self.compare()
                self.result["verdict"] = self.verdict()
            else:
                self.explore()
                self.measure_strength()
                self.facts()
                weak = self.weaknesses()
                self.result |= {"verdict": "refused" if weak else "strong enough", "reason": "; ".join(weak)}
        except Refused as error:
            self.result |= {"verdict": "refused", "reason": str(error)}
        except LoadError as error:
            self.result |= {"verdict": "different", "differences": [{
                "input": f"import {self.new_version.module}", "what": "import", "old": "works", "new": str(error),
                "side": "new", "why": "the new version cannot be imported", "times_seen": 1, "target": ""}]}
        finally:
            for worker in self.workers:
                worker.close()
        self.result["seconds"] = round(time.monotonic() - self.started, 1)
        return self.result


def in_words(text: str) -> str:
    return text.replace("raises crash", "raises TypeError or AttributeError")


def largest(case: tuple) -> int:
    return max((len(part[1]) for step in case for recipe in step_inputs(step) for part in walk(recipe)
                if len(part) > 1 and hasattr(part[1], "__len__")), default=0)


def shorten(text: str, most: int = 300) -> str:
    return text if len(text) <= most else f"{text[:most - 60]} ... {text[-40:]}"


def run_job(job: dict) -> dict:
    memory = "/dev/shm"  # code that writes files runs many more inputs per second there
    place = memory if os.path.isdir(memory) and os.access(memory, os.W_OK) else job.get("area")
    with tempfile.TemporaryDirectory(prefix="oldnew-", dir=place) as area:
        return Comparison(job, area).run()
