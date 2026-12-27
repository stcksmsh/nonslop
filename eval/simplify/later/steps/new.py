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
        known = self._needs.setdefault(name, [])
        for other in needs:
            if other == name:
                raise Circle(f"{name} needs itself")
            if other not in known:
                known.append(other)
            self._needs.setdefault(other, [])

    def finish(self, name: str) -> list[str]:
        """Marks a step as done; returns the steps that can start because of it."""
        if name not in self._needs:
            raise KeyError(name)
        before = set(self.ready())
        self._done.add(name)
        return [step for step in self.ready() if step not in before]

    def ready(self) -> Iterator[str]:
        for name, needs in self._needs.items():
            if name not in self._done and self._done.issuperset(needs):
                yield name

    def order(self) -> list[str]:
        """All steps, each after what it needs."""
        placed: dict[str, None] = {}
        left = list(self._needs)
        while left:
            later = []
            for name in left:
                if all(other in placed for other in self._needs[name]):
                    placed[name] = None
                else:
                    later.append(name)
            if len(later) == len(left):
                raise Circle("steps wait for each other: " + ", ".join(sorted(left)))
            left = later
        return list(placed)


def run_all(names: Iterable[str], work: Callable[[str], bool]) -> Iterator[tuple[str, bool]]:
    """Stops after the first step that fails."""
    for name in names:
        good = bool(work(name))
        yield name, good
        if not good:
            return


def depth(tree: list) -> int:
    """How deep lists are inside each other."""
    level, deepest = [tree], 0
    while level:
        deepest += 1
        level = [item for node in level for item in node if isinstance(item, list)]
    return deepest
