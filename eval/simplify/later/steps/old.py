"""Steps that need other steps to be done first."""
from collections.abc import Callable, Iterable, Iterator


class Circle(Exception):
    """Steps that wait for each other."""


class Plan:
    def __init__(self) -> None:
        self._needs: dict[str, list[str]] = {}
        self._done: set[str] = set()

    def add(self, name: str, needs: Iterable[str] = ()) -> None:
        if name == "":
            raise ValueError("a step needs a name")
        if name not in self._needs:
            self._needs[name] = []
        for other in needs:
            if other == name:
                raise Circle(f"{name} needs itself")
            if other not in self._needs[name]:
                self._needs[name].append(other)
            if other not in self._needs:
                self._needs[other] = []

    def finish(self, name: str) -> list[str]:
        """Marks a step as done; returns the steps that can start because of it."""
        if name not in self._needs:
            raise KeyError(name)
        before = []
        for step in self.ready():
            before.append(step)
        self._done.add(name)
        result = []
        for step in self.ready():
            if step not in before:
                result.append(step)
        return result

    def ready(self) -> Iterator[str]:
        for name in self._needs:
            if name in self._done:
                continue
            waiting = False
            for other in self._needs[name]:
                if other not in self._done:
                    waiting = True
            if not waiting:
                yield name

    def order(self) -> list[str]:
        """All steps, each after what it needs."""
        result: list[str] = []
        placed: set[str] = set()
        left = list(self._needs)
        while left:
            later = []
            for name in left:
                missing = False
                for other in self._needs[name]:
                    if other not in placed:
                        missing = True
                if missing:
                    later.append(name)
                else:
                    result.append(name)
                    placed.add(name)
            if len(later) == len(left):
                raise Circle("steps wait for each other: " + ", ".join(sorted(left)))
            left = later
        return result


def run_all(names: Iterable[str], work: Callable[[str], bool]) -> Iterator[tuple[str, bool]]:
    """Stops after the first step that fails."""
    for name in names:
        good = bool(work(name))
        if good:
            yield (name, True)
        else:
            yield (name, False)
            return


def depth(tree: list) -> int:
    """How deep lists are inside each other."""
    deepest = 0
    stack = [(tree, 1)]
    while len(stack) > 0:
        node, level = stack.pop()
        if level > deepest:
            deepest = level
        for item in node:
            if isinstance(item, list):
                stack.append((item, level + 1))
    return deepest
