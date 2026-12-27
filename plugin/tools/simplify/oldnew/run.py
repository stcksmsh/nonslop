"""Runs one case in one version and returns what a caller would see, step by step."""
import collections
import copy
import itertools
import operator
import signal
import types
from typing import Any

from . import controls
from .observe import CaseTimeout, Caught, Encoder, settle
from .project import Project
from .recipes import Builder, step_inputs, uses

FAILED = type("Failed", (), {"__repr__": lambda self: "failed"})()


def set_item(owner: Any, key: Any, value: Any) -> None:
    owner[key] = value


BINARY = {f"__{name}__": getattr(operator, name) for name in (
    "eq", "ne", "lt", "le", "gt", "ge", "add", "sub", "mul", "truediv", "floordiv", "mod", "pow", "xor", "lshift",
    "rshift", "matmul", "iadd", "isub", "ior", "iand", "getitem", "delitem", "contains", "neg", "pos", "abs",
    "invert")}
BINARY |= {
    "__and__": operator.and_, "__or__": operator.or_, "__len__": len, "__iter__": iter, "__bool__": bool,
    "__hash__": hash, "__repr__": repr, "__str__": str, "__int__": int, "__float__": float, "__reversed__": reversed,
    "__next__": next, "__copy__": copy.copy, "__deepcopy__": copy.deepcopy, "__setitem__": set_item,
    "__radd__": lambda a, b: b + a, "__rsub__": lambda a, b: b - a, "__rmul__": lambda a, b: b * a,
    "__ror__": lambda a, b: b | a, "__call__": lambda a, *args, **kwargs: a(*args, **kwargs),
}
IN_PLACE = {"__iadd__", "__isub__", "__ior__", "__iand__"}


def operate(owner: Any, name: str, args: list, kwargs: dict) -> Any:
    if name in BINARY:
        return BINARY[name](owner, *args, **kwargs)
    if name.startswith("get "):
        return getattr(owner, name[4:])
    if name.startswith("set "):
        return setattr(owner, name[4:], args[0])
    return getattr(owner, name)(*args, **kwargs)


def special(name: str, args: list, module: types.ModuleType) -> Any:
    """Steps that act on the controlled world instead of the code: time passes, input arrives, a setting is switched."""
    if name == "!sleep":
        controls.guard.clock += args[0]
    elif name.startswith("!set "):
        setattr(module, name[5:], args[0])
    elif name == "!argv":
        controls.sys.argv = ["program", *map(str, args)]
    else:
        controls.sys.stdin = controls.io.StringIO(args[0])


class Runner:
    """Runs cases in the loaded version. `limit` is processor time in seconds, so a busy machine changes nothing."""

    def __init__(self, project: Project, world: controls.World, digits: int | None = None, limit: float = 0.2) -> None:
        self.project, self.world, self.digits, self.limit = project, world, digits, limit
        self.armed = self.late = False
        signal.signal(signal.SIGPROF, self.ring)
        self.modules = {"": project.module}
        self.targets: dict[str, Any] = {}

    def target(self, name: str) -> Any:
        found = self.targets.get(name)
        if found is None:
            found = self.project.module
            for part in name.split("."):
                found = getattr(found, part)
            self.targets[name] = found
        return found

    def ring(self, *_: Any) -> None:
        if self.armed:
            self.late = True
            raise CaseTimeout

    def arm(self, limit: float | None = None) -> None:
        """Rings again and again, because the code under test may swallow the first."""
        self.late, self.armed = False, True
        signal.setitimer(signal.ITIMER_PROF, limit or self.limit, 0.05)

    def disarm(self) -> None:
        self.armed = False
        signal.setitimer(signal.ITIMER_PROF, 0)

    def run(self, case: tuple, look_often: bool) -> list[tuple[int, str, str]]:
        """Observations as (step, what, text). `look_often` also looks at each object after every operation."""
        self.project.limit = False
        seen: list[tuple[int, str, str]] = []
        self.world.begin(len(case))
        results: list[Any] = []
        try:
            self.arm()
            build = Builder(self.modules, results)
            later = set().union(*(uses(step) for step in case)) if len(case) > 1 else ()
            for index, step in enumerate(case):
                self.world.next_step()
                results.append(self.step(index, step, build, seen, index in later))
                self.side_effects(index, seen)
                if look_often and step[0] == "op" and results[step[1]] is not FAILED:
                    self.look(index, f"r{step[1] + 1} after", results[step[1]], seen, True)
            for index in later:
                if results[index] is not FAILED:
                    self.look(index, f"r{index + 1} in the end", results[index], seen)
            self.disarm()
        except CaseTimeout:
            self.disarm()
        if self.late:
            self.project.limit = True
            seen.append((len(results), "result", "limit time"))
        left = self.world.end()
        if left:
            seen.append((len(case), "files and environment left", repr(left)))
        self.project.restore_state()
        return seen

    def step(self, index: int, step: tuple, build: Builder, seen: list, needed: bool) -> Any:
        encoder = Encoder(self.project, self.digits)
        values, result, name = [], FAILED, step[1] if step[0] == "call" else step[2]
        text, before = "", 0
        with Caught() as caught:
            values = [build(recipe) for recipe in step_inputs(step)]
            split = len(step[-2])
            args = values[:split]
            kwargs = {name: value for (name, _), value in zip(step[-1], values[split:], strict=True)}
            if FAILED in [v for v in args if v is FAILED] or (step[0] == "op" and build.results[step[1]] is FAILED):
                seen.append((index, "result", "not run, an earlier step failed"))
                return FAILED
            if name.startswith("!"):
                special(name, args, self.project.module)
                return None
            before = len(build.calls)
            if step[0] == "op":
                result = operate(build.results[step[1]], name, args, kwargs)
            elif name.startswith("="):
                result = self.target(name[1:])
            else:
                result = self.target(name)(*args, **kwargs)
            if name in IN_PLACE:
                build.results[step[1]] = result
            if build.calls or build.pulled or any(value[0] in ("fn", "iter") for value in step_inputs(step)):
                result = self.pull_first(index, result, build, seen)
            text = "kept for later" if needed and not isinstance(result, (str, int, float, tuple, types.NoneType)) \
                else settle(result, encoder)
        if caught.error:
            text = "raises " + self.project.error_text(caught.error, encoder)
            result, before = FAILED, 0
        seen.append((index, "result", text))
        changeable = [value for value in values if type(value) not in (str, int, float, bool, bytes, types.NoneType)]
        if changeable:
            seen.append((index, "arguments after", encoder.text(tuple(changeable))))
        if len(build.calls) > before:
            seen.append((index, "calls to callbacks", encoder.text(build.calls[before:])))
        return result

    def pull_first(self, index: int, result: Any, build: Builder, seen: list) -> Any:
        """Notes how much work a returned iterator does before it is read, and for its first item."""
        if not hasattr(type(result), "__next__") or self.project.owns(type(result)):
            return result
        before = (len(build.calls), build.pulled)
        first = list(itertools.islice(result, 1))
        seen.append((index, "laziness", f"{before} then {(len(build.calls), build.pulled)}"))
        return itertools.chain(first, result)

    def look(self, index: int, label: str, value: Any, seen: list, peek: bool = False) -> None:
        encoder = Encoder(self.project, self.digits, peek=peek)
        with Caught() as caught:
            seen.append((index, label, encoder.text(value)))
        if caught.error:
            seen.append((index, label, "raises " + self.project.error_text(caught.error, encoder)))

    def seconds(self, case: tuple, limit: float) -> float:
        """Processor time of the calls alone, results that are read piece by piece included, up to the first error."""
        self.world.begin(len(case))
        results: list[Any] = []
        build, spent = Builder(self.modules, results), 0.0
        try:
            self.arm(limit)
            for step in case:
                values = [build(recipe) for recipe in step_inputs(step)]
                name, split = step[1] if step[0] == "call" else step[2], len(step[-2])
                kwargs = {key: value for (key, _), value in zip(step[-1], values[split:], strict=True)}
                result: Any = None
                started = controls.real_thread_time()
                with Caught() as caught:
                    if name.startswith(("!", "=")):
                        result = special(name, values, self.project.module) if name[0] == "!" else self.target(name[1:])
                    elif step[0] == "op":
                        result = operate(results[step[1]], name, values[:split], kwargs)
                    else:
                        result = self.target(name)(*values[:split], **kwargs)
                    if hasattr(type(result), "__next__"):
                        collections.deque(result, maxlen=0)
                spent += controls.real_thread_time() - started
                if isinstance(caught.error, (MemoryError, RecursionError)):
                    raise caught.error
                if caught.error:
                    break
                results.append(result)
            self.disarm()
        finally:
            self.disarm()
            self.world.end()
            self.world.output()
            self.project.restore_state()
        return spent

    def leave_results(self, case: tuple) -> list[Any]:
        """Runs the case and gives the results themselves, for a closer look at objects."""
        self.world.begin(len(case))
        results: list[Any] = []
        build = Builder(self.modules, results)
        try:
            self.arm()
            for index, step in enumerate(case):
                self.world.next_step()
                results.append(self.step(index, step, build, [], True))
            self.disarm()
        except CaseTimeout:
            self.disarm()
        self.world.output()
        self.world.end()
        return results

    def side_effects(self, index: int, seen: list) -> None:
        out, err = self.world.output()
        for label, text in (("printed", out), ("printed to stderr", err)):
            if text:
                seen.append((index, label, Encoder(self.project).clean(text)))
        if controls.guard.effects:
            found, controls.guard.effects = controls.guard.effects, []
            seen.append((index, "effects", Encoder(self.project).clean(repr(found))))
