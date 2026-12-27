"""Runs the same cases in the old and the new version and collects the cases that end differently."""
import collections
import dataclasses
import re
import time
from collections.abc import Callable

from .generate import Generator
from .meant import UNUSUAL, Meant
from .recipes import drop_step, holds_nan, step_inputs, walk
from .worker import Worker

BATCH_SECONDS = 0.3
MOST_EXAMINED = 300
MOST_SET_ASIDE = 100
MOST_OUT_OF_TIME = 2000
A_WHILE = 0.03  # seconds; the counters of the system move on in steps of up to 16 ms
LOOKS = 20
PATIENCE = 20  # how many times the usual limit a case gets that is tried again
OUTCOME = re.compile(r"raises [\w.]+|limit|not run|nothing")
NUMBER = re.compile(r"\br\d+ ")
NO_MEMORY = "raises limit MemoryError"
VAST = 2**28  # building text or a list of this length fills the memory a case may use


@dataclasses.dataclass
class Difference:
    """One way in which the versions differ, with a case that shows it."""
    case: tuple
    step: int
    what: str
    texts: tuple[str, str]
    look_often: bool
    count: int = 1
    counts: bool = True  # False when the code does not seem to be meant for the input

    def signature(self) -> tuple:
        return *self.form(), self.counts

    def form(self) -> tuple:
        return NUMBER.sub("", self.what), target_of(self.case, self.step), *map(kind_of, self.texts)


def target_of(case: tuple, index: int) -> str:
    """The function, or class and operation, that a step calls."""
    if index >= len(case):
        return ""
    step = case[index]
    if step[0] == "call":
        return step[1]
    owner = target_of(case, step[1])
    return f"{owner.split('.')[0]}.{step[2]}"


def vast(recipe: tuple) -> bool:
    return any(part[0] == "v" and type(part[1]) in (int, float) and abs(part[1]) >= VAST for part in walk(recipe))


def kind_of(text: str) -> str:
    found = OUTCOME.match(text)
    return found[0] if found else "value"


def first_difference(old: list[tuple[int, str, str]], new: list[tuple[int, str, str]]) -> tuple[int, str, tuple] | None:
    """Observations are compared by step and kind; the earliest that differs explains the later ones."""
    left, right = ({(step, what): text for step, what, text in side} for side in (old, new))
    for key in sorted(left.keys() | right.keys(), key=lambda k: (k[1].endswith("in the end"), k[0], k[1] != "result")):
        texts = left.get(key, "nothing"), right.get(key, "nothing")
        if texts[0] != texts[1]:
            return *key, texts
    return None


class Search:
    """`apart` runs the old version with other string hashes: a case it answers differently there proves nothing."""

    def __init__(self, old: Worker, new: Worker, apart: Worker | None,
                 meant: Meant | None = None) -> None:
        self.old, self.new, self.apart, self.meant = old, new, apart, meant
        self.found: dict[tuple, Difference] = {}
        self.unusual: dict[tuple, Difference] = {}  # those that do not count
        self.examined = self.set_aside = self.ran = self.steps = self.limited = self.unstable = 0
        self.outcomes: collections.Counter = collections.Counter()
        self.targets: collections.Counter = collections.Counter()
        self.unstable_what: collections.Counter = collections.Counter()
        self.slow: list[tuple] = []
        self.out_of_time: dict[tuple, None] = {}  # the old version did not finish these
        self.at_edges: set[tuple] = set()  # cases made to land on the edge of a comparison
        self.size = 60
        self.seen: set[int] = set()

    def both(self, cases: list[tuple], look_often: bool = False) -> tuple[list, list]:
        self.old.begin_run(cases, look_often)
        self.new.begin_run(cases, look_often)
        return self.old.finish_run(), self.new.finish_run()

    def compare(self, cases: list[tuple], look_often: bool = False) -> tuple[list, list]:
        """Runs the cases on both sides and looks closely at those that differ."""
        if not cases:
            return [], []
        olds, news = self.both(cases, look_often)
        budget = 40
        for case, old, new in zip(cases, olds, news, strict=True):
            self.ran += 1
            self.steps += len(case)
            self.outcomes.update(old[1])
            self.targets.update({target_of(case, index) for index in range(len(case))})
            if "l" in old[1]:
                self.limited += 1
                if len(self.out_of_time) < MOST_OUT_OF_TIME:
                    self.out_of_time[case] = None
            elif old[0] != new[0] and budget and self.examined < MOST_EXAMINED and self.worth_a_look(case):
                budget -= self.examine(case, look_often)
        return olds, news

    def worth_a_look(self, case: tuple) -> bool:
        return self.set_aside < MOST_SET_ASIDE or self.meant is None or self.meant.grade(case) != UNUSUAL

    def look(self, case: tuple, look_often: bool) -> Difference | None:
        """The difference this case shows, or None when there is none that counts."""
        old, letters = self.old.see(case, look_often)
        if "l" in letters:
            return None
        new, new_letters = self.new.see(case, look_often)
        found = first_difference(old, new)
        if found is None:
            return None
        if "l" in new_letters and not self.fair_limit(case, found[2][1]):
            return None
        return Difference(case, *found, look_often, counts=self.counts(case, *found))

    def counts(self, case: tuple, step: int, what: str, texts: tuple[str, str]) -> bool:
        """Later steps have no part in a difference, unless it shows only in the end."""
        if self.meant is None:
            return True
        if texts[1] == NO_MEMORY and any(vast(recipe) for step in case for recipe in step_inputs(step)):
            return False
        until = case if what.endswith("in the end") else case[:step + 1]
        return self.meant.counts(self.old.ask_or([until], "resolved", [until])[0], what, texts)

    def fair_limit(self, case: tuple, text: str) -> bool:
        """The new version ran out of time or stack: it counts only when the old one was not close to that itself."""
        if "Recursion" in text:
            return "l" not in self.old.see(case, False, 700)[1]
        spent = self.old.ask_or(None, "seconds", case, 1)
        if spent is not None and spent > 0.05:
            self.slow.append(case)
            return False
        if self.new.ask_or(None, "seconds", case, 1) is not None:  # it does finish; the speed test has the last word
            self.slow.append(case)
            return False
        return True

    def steady(self, case: tuple, look_often: bool) -> bool:
        """Whether the old version gives the same answers a little later, in another process with other string hashes."""
        if holds_nan(case) and self.same_at_times(case, look_often):
            self.unstable += 1
            self.unstable_what[target_of(case, len(case) - 1)] += 1
            return False
        if self.apart is None:
            return True
        before = self.old.see(case, look_often)[0]
        time.sleep(A_WHILE)
        found = first_difference(before, self.apart.see(case, look_often)[0])
        if found:
            self.unstable += 1
            self.unstable_what[target_of(case, found[0])] += 1
        return found is None

    def same_at_times(self, case: tuple, look_often: bool) -> bool:
        """Whether both versions can give the same answer: the place of a NaN in a set depends on its address."""
        answers = [self.old.see(case, look_often)[0] for _ in range(LOOKS)]
        return any(self.new.see(case, look_often)[0] in answers for _ in range(LOOKS))

    def examine(self, case: tuple, look_often: bool) -> bool:
        """Notes the difference, if any; False when the case is set aside as one the code is not meant for."""
        difference = self.look(case, look_often)
        if difference and not difference.counts:
            difference = self.without_the_rest(difference)
        counts = difference is None or difference.counts
        self.examined += counts
        self.set_aside += not counts
        if difference:
            self.note(difference, self.found if counts else self.unusual)
        return counts

    def without_the_rest(self, difference: Difference) -> Difference:
        """Drops steps the difference does not need: an odd input there says nothing about the one that shows it."""
        for index in range(difference.step - 1, -1, -1):
            less = drop_step(difference.case, index)
            found = self.look(less, difference.look_often) if less else None
            if found and found.form() == difference.form():
                difference = found
                if found.counts:
                    break
        return difference

    def note(self, difference: Difference, found: dict[tuple, Difference]) -> None:
        case, look_often = difference.case, difference.look_often
        known = found.get(difference.signature())
        if known:
            known.count += 1
            if len(case) < len(known.case):
                difference.count = known.count
                if self.steady(case, look_often):
                    found[difference.signature()] = difference
        elif self.steady(case, look_often):
            found[difference.signature()] = difference

    def explore(self, generator: Generator, until: float, enough: int) -> None:
        """Generated cases until the time is up or enough kinds of difference have been found."""
        while time.monotonic() < until and len(self.found) < enough and self.examined < MOST_EXAMINED:
            started, made = time.monotonic(), []
            for _ in range(self.size):
                case, chosen = generator.case()
                mark = hash(case)
                if mark not in self.seen:
                    self.seen.add(mark)
                    made.append((case, chosen))
            if not made:
                generator.corpus = generator.corpus[-20:]
                self.size += 50
                if self.size > 5000:  # the function takes so few inputs that all of them have been tried
                    return
                continue
            olds, news = self.compare([case for case, _ in made])
            for (case, chosen), old, new in zip(made, olds, news, strict=True):
                generator.learn(chosen, old[1])
                if (old[2] or new[2]) and "l" not in old[1]:
                    generator.keep(case)
            spent = time.monotonic() - started
            self.size = max(10, min(2000, int(self.size * min(2.0, BATCH_SECONDS / max(spent, 0.01)))))

    def try_again(self, cases: list[tuple], until: float) -> None:
        """Gives cases that the old version did not finish much more time, one by one."""
        sides = [side for side in (self.old, self.new, self.apart) if side]
        for side in sides:
            side.ask("set_patience", PATIENCE)
        for case in cases:
            if time.monotonic() > until or self.found:
                break
            self.out_of_time.pop(case, None)
            self.limited -= 1
            self.ran -= 1
            self.compare([case])
        for side in sides:
            side.ask("set_patience", 1)

    def still(self, difference: Difference, end: float) -> Callable[[list[tuple]], tuple | None]:
        """For shrinking: the first of the given cases that shows the same kind of difference."""
        wanted = difference.signature()

        def first(cases: list[tuple]) -> tuple | None:
            olds, news = self.both(cases, difference.look_often)
            for case, old, new in zip(cases, olds, news, strict=True):
                if time.monotonic() > end:
                    return None
                close = old[0] != new[0] and "l" not in old[1] and self.look(case, difference.look_often)
                if close and close.signature() == wanted:
                    return case
            return None
        return first
