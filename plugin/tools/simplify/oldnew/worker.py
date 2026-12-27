"""One version of the project in its own process, and the caller's handle on that process.

Both sides speak in pickled messages over two pipes. A counter in shared memory tells which case a process was running
when it died or hung, so one bad case costs one restart and not the whole batch.
"""
import contextlib
import dataclasses
import gc
import hashlib
import importlib
import mmap
import os
import pickle
import resource
import select
import signal
import struct
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any

from . import controls, judge, plan
from .observe import CaseTimeout, Caught, Gaps
from .project import Project
from .recipes import children, from_value, step_inputs, walk, with_children, with_inputs
from .run import FAILED, Runner

HANGS_AFTER = 10.0  # seconds of wall time without finishing a case, for code that waits without using the processor
LIMIT = (b"limit", "l", False)
COLLECT_EVERY = 500
MOST_STUCK = 0.2


@dataclasses.dataclass
class Version:
    """What a worker needs to know to load and run one version."""
    root: str
    module: str
    path: str  # of the module's file, relative to root
    overlay: dict[str, Any]  # relative path -> source text or compiled code that replaces the file
    area: str
    also: tuple[str, ...] = ()
    limit: float = 0.2
    memory: int = 1 << 30
    every_word: bool = False
    digits: int | None = None
    ignore: tuple[str, ...] = ()
    watch: bool = True
    reports: bool = False  # the code tells how near its comparisons were to going the other way

    def source(self) -> str:
        text = self.overlay.get(self.path)
        return text if isinstance(text, str) else (Path(self.root) / self.path).read_text(encoding="utf-8")


class WorkerDied(Exception):
    """The process ended or hung; `case` is the index of the case it was running."""

    def __init__(self, case: int, why: str) -> None:
        super().__init__(why)
        self.case, self.why = case, why


class LoadError(Exception):
    """This version cannot be imported; the text says why."""


def write_message(fd: int, message: Any) -> None:
    data = pickle.dumps(message, protocol=5)
    view = memoryview(struct.pack("!Q", len(data)) + data)
    while view:
        view = view[os.write(fd, view):]


def read_bytes(fd: int, size: int) -> bytes:
    parts = []
    while size:
        part = os.read(fd, min(size, 1 << 20))
        if not part:
            raise EOFError
        parts.append(part)
        size -= len(part)
    return b"".join(parts)


def read_message(fd: int) -> Any:
    return pickle.loads(read_bytes(fd, struct.unpack("!Q", read_bytes(fd, 8))[0]))


class Service:
    """The worker's side: answers questions about one loaded version."""

    def __init__(self, version: Version, world: controls.World, progress: mmap.mmap) -> None:
        self.version, self.progress, self.ignore = version, progress, set(version.ignore)
        self.project = Project(version.root, version.module, version.overlay, watch=version.watch,
                               every_word=version.every_word, error_text="error text" not in self.ignore)
        self.project.coverage.board = progress
        self.near = Gaps()
        if version.reports:
            self.near.install()
        self.project.load()
        self.runner = Runner(self.project, world, version.digits, version.limit)
        self.count = 0

    def plan(self) -> plan.Plan:
        return plan.Planner(self.project, self.version.source(), set(self.version.also)).plan()

    def promises(self) -> dict[str, str]:
        return self.plan().promises

    def observed(self, case: tuple, look_often: bool) -> list[tuple[int, str, str]]:
        seen = self.runner.run(case, look_often)
        return [item for item in seen if item[1] not in self.ignore] if self.ignore else seen

    def run(self, cases: list[tuple], look_often: bool = False) -> list[tuple[bytes, str, bool]]:
        """Per case: a digest of all observations, one letter per step for how it went, and whether new code ran."""
        found = []
        started, stuck = time.process_time(), 0.0
        for index, case in enumerate(cases):
            self.progress[:8] = struct.pack("!Q", index)
            found.append(self.once(case, look_often))
            if "l" in found[-1][1]:
                stuck += self.runner.limit
                spent = time.process_time() - started
                if self.runner.limit <= self.version.limit and spent > 1 and stuck > spent * MOST_STUCK:
                    self.runner.limit = max(self.runner.limit / 2, self.version.limit / 8)  # most of them never end
                    started, stuck = time.process_time(), 0.0
        return found

    def set_patience(self, times: float) -> None:
        self.runner.limit = self.version.limit * times

    def once(self, case: tuple, look_often: bool = False) -> tuple[bytes, str, bool]:
        coverage = self.project.coverage
        coverage.begin()
        seen = self.observed(case, look_often)
        fresh = coverage.end()
        digest = hashlib.blake2b(repr(seen).encode("utf-8", "surrogatepass"), digest_size=8).digest()
        self.count += 1
        if self.count % COLLECT_EVERY == 0:
            gc.collect()
        return digest, "l" if self.project.limit else outcomes(seen), fresh

    def first_other(self, cases: list[tuple], digests: list[bytes]) -> int | None:
        """The index of the first case that does not give the expected digest."""
        for index, (case, digest) in enumerate(zip(cases, digests, strict=True)):
            self.progress[:8] = struct.pack("!Q", index)
            if self.once(case)[0] != digest:
                return index
        return None

    def see(self, case: tuple, look_often: bool = False, recursion: int = 1000) -> tuple[list, str]:
        """All observations of one case in full."""
        before = sys.getrecursionlimit()
        sys.setrecursionlimit(recursion)
        try:
            seen = self.observed(case, look_often)
        finally:
            sys.setrecursionlimit(before)
        return seen, "l" if self.project.limit else outcomes(seen)

    def resolved(self, cases: list[tuple]) -> list[tuple]:
        return [self.resolve(case) for case in cases]

    def resolve(self, case: tuple) -> tuple:
        """The case with every use of an earlier result replaced by what that result was."""
        if not any(part[0] == "var" for step in case for recipe in step_inputs(step) for part in walk(recipe)):
            return case
        results = self.runner.leave_results(case)
        known = {}
        for index, value in enumerate(results):
            plain = None if value is FAILED else from_value(value)
            known[index] = plain or (("made", type(value).__name__) if self.project.owns(type(value)) else
                                     ("made", "iterator" if hasattr(type(value), "__next__") else "other"))
        self.project.restore_state()
        return tuple(with_inputs(step, [replaced(recipe, known) for recipe in step_inputs(step)]) for step in case)

    def lines(self, cases: list[tuple]) -> list[set[int]]:
        """The lines of the module each case runs."""
        found, coverage = [], self.project.coverage
        for index, case in enumerate(cases):
            self.progress[:8] = struct.pack("!Q", index)
            coverage.record()
            coverage.begin()
            self.runner.run(case, False)
            coverage.end()
            found.append(coverage.recorded())
        return found

    def gaps(self, cases: list[tuple]) -> list[dict[int, float]]:
        """For each case, how near each reported comparison came to its edge."""
        found = []
        for index, case in enumerate(cases):
            self.progress[:8] = struct.pack("!Q", index)
            self.near.seen = {}
            self.runner.run(case, False)
            found.append(self.near.seen)
        return found

    def possible(self) -> set[int]:
        """The lines inside functions that could run."""
        return self.project.coverage.possible()

    def seconds(self, case: tuple, repeats: int) -> float | None:
        """The fastest of a few runs; None when the case does not finish or runs out of memory or stack."""
        gc.collect()
        times: list[float] = []
        with contextlib.suppress(CaseTimeout), Caught() as caught:
            times = [self.runner.seconds(case, 2.0) for _ in range(repeats)]
        return None if caught.error or not times else min(times)

    def contradictions(self, case: tuple) -> list[str]:
        """Where an object made by the case disagrees with itself, such as a length that is not the number of items."""
        objects = self.runner.leave_results(case)
        found = [text for index, value in enumerate(objects) if value is not FAILED and
                 self.project.owns(type(value)) for text in judge.contradictions(f"r{index + 1}", value, case)]
        self.project.restore_state()
        return found


def replaced(recipe: tuple, known: dict[int, tuple]) -> tuple:
    if recipe[0] == "var":
        return known.get(recipe[1], ("made", "other"))
    parts = children(recipe)
    return with_children(recipe, [replaced(part, known) for part in parts]) if parts else recipe


def outcomes(seen: list[tuple[int, str, str]]) -> str:
    """One letter per step: o returned, c wrong-type error, r other error, n not run."""
    letters = []
    for _, what, text in seen:
        if what == "result":
            letters.append("c" if text == "raises crash" or text.startswith("raises CannotBuild") else
                           "r" if text.startswith("raises") else "n" if text.startswith("not run") else "o")
    return "".join(letters)


def serve(version: Version, world: controls.World, orders: int, answers: int, progress: mmap.mmap) -> None:
    """The main loop of a worker process."""
    quiet = os.open(os.devnull, os.O_RDWR)
    for stream in (0, 1, 2):
        os.dup2(quiet, stream)
    resource.setrlimit(resource.RLIMIT_AS, (version.memory, version.memory))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    world.enter(os.path.join(version.area, f"run-{os.getpid()}"))
    gc.disable()
    service: Any = None
    with Caught() as caught:
        service = Service(version, world, progress)
    if caught.error:
        write_message(answers, ("cannot load", "".join(traceback.format_exception_only(caught.error)).strip()))
        return
    gc.freeze()
    write_message(answers, ("ready", None))
    while True:
        try:
            name, args = read_message(orders)
        except EOFError:
            return
        answer = None
        with Caught() as caught:
            answer = ("done", getattr(service, name)(*args))
        if caught.error:
            answer = ("failed", "".join(traceback.format_exception(caught.error)))
        write_message(answers, answer)


class Worker:
    """The caller's side. `apart` starts a new interpreter whose sets and dicts of strings hash differently."""

    def __init__(self, version: Version, world: controls.World, *, apart: bool = False) -> None:
        self.version, self.world, self.apart = version, world, apart
        self.pid = 0
        self.pending: tuple[list[tuple], bool] = ([], False)
        self.restarts = 0
        memory = os.memfd_create("progress")
        os.ftruncate(memory, mmap.PAGESIZE)
        self.memory, self.progress = memory, mmap.mmap(memory, mmap.PAGESIZE)
        self.start()

    def start(self) -> None:
        orders, self.orders = os.pipe()
        self.answers, answers = os.pipe()
        if self.apart:
            command = [sys.executable, "-P", "-s", str(Path(__file__).parent.parent / "oldnew_engine.py"), "--worker",
                       str(orders), str(answers), str(self.memory)]
            environment = {**os.environ, "PYTHONHASHSEED": "1"}
            self.process = subprocess.Popen(command, pass_fds=(orders, answers, self.memory), env=environment)
            self.pid = self.process.pid
            write_message(self.orders, self.version)
        else:
            self.pid = os.fork()
            if not self.pid:
                code = 1
                try:
                    os.close(self.orders)
                    os.close(self.answers)
                    serve(self.version, self.world, orders, answers, self.progress)
                    code = 0
                finally:
                    os._exit(code)
        os.close(orders)
        os.close(answers)
        state, what = self.receive()
        if state == "cannot load":
            self.stop()
            raise LoadError(what)

    def stop(self) -> None:
        if not self.pid:
            return
        with contextlib.suppress(ProcessLookupError):
            os.kill(self.pid, signal.SIGKILL)
        if self.apart:
            self.process.wait()
        else:
            os.waitpid(self.pid, 0)
        os.close(self.orders)
        os.close(self.answers)
        self.pid = 0

    def close(self) -> None:
        self.stop()
        self.progress.close()
        os.close(self.memory)

    def receive(self) -> tuple[str, Any]:
        """The next answer; a process that finishes no case for a long time is taken to hang."""
        at = None
        while not select.select([self.answers], [], [], HANGS_AFTER)[0]:
            now = self.progress[:8]
            if now == at:
                raise WorkerDied(struct.unpack("!Q", now)[0], "hangs")
            at = now
        try:
            return read_message(self.answers)
        except EOFError:
            raise WorkerDied(struct.unpack("!Q", self.progress[:8])[0], "the interpreter died") from None

    def ask(self, name: str, *args: Any) -> Any:
        write_message(self.orders, (name, args))
        state, answer = self.receive()
        if state == "failed":
            raise RuntimeError(f"comparison worker failed in {name}:\n{answer}")
        return answer

    def lines_run(self) -> set[int]:
        """Every line of the module that has run since the start, in all processes this worker has had."""
        return {index * 8 + bit for index, byte in enumerate(self.progress[64:]) if byte
                for bit in range(8) if byte >> bit & 1}

    def restart(self) -> None:
        self.stop()
        self.restarts += 1
        self.start()

    def begin_run(self, cases: list[tuple], look_often: bool) -> None:
        self.pending = (cases, look_often)
        self.progress[:8] = struct.pack("!Q", 0)
        write_message(self.orders, ("run", self.pending))

    def finish_run(self) -> list[tuple[bytes, str, bool]]:
        """The answers for every case of begin_run; a case that kills the process gets the answer `limit`."""
        (cases, look_often), found = self.pending, []
        while True:
            try:
                state, answer = self.receive()
                if state == "failed":
                    raise RuntimeError(f"comparison worker failed:\n{answer}")
                return found + answer
            except WorkerDied as death:
                self.restart()
                done = cases[:death.case]
                if done:
                    self.begin_run(done, look_often)
                    found += self.finish_run()
                found.append(LIMIT)
                cases = cases[death.case + 1:]
                if not cases:
                    return found
                self.begin_run(cases, look_often)

    def run(self, cases: list[tuple], look_often: bool = False) -> list[tuple[bytes, str, bool]]:
        if not cases:
            return []
        self.begin_run(cases, look_often)
        return self.finish_run()

    def first_other(self, cases: list[tuple], digests: list[bytes]) -> int | None:
        try:
            return self.ask("first_other", cases, digests)
        except WorkerDied as death:
            self.restart()
            return death.case

    def see(self, case: tuple, look_often: bool = False, recursion: int = 1000) -> tuple[list, str]:
        try:
            return self.ask("see", case, look_often, recursion)
        except WorkerDied as death:
            self.restart()
            return [(len(case) - 1, "result", f"limit: {death.why}")], "l"

    def ask_or(self, otherwise: Any, name: str, *args: Any) -> Any:
        """Like ask, for questions that may kill the process."""
        try:
            return self.ask(name, *args)
        except WorkerDied:
            self.restart()
            return otherwise


def imports_of(version: Version, world: controls.World) -> list[str]:
    """The standard library modules this version imports, so that they can be loaded once before forking workers."""
    reader, writer = os.pipe()
    pid = os.fork()
    if not pid:
        try:
            world.enter(os.path.join(version.area, "imports"))
            Project(version.root, version.module, version.overlay).load()
            found = [name for name in sys.modules if name.split(".")[0] in sys.stdlib_module_names]
            write_message(writer, found)
        finally:
            os._exit(0)
    os.close(writer)
    try:
        return read_message(reader)
    except EOFError:
        return []
    finally:
        os.close(reader)
        os.waitpid(pid, 0)


def preload(names: list[str]) -> None:
    for name in [*names, "asyncio", "doctest"]:
        if name != "__main__" and name not in sys.modules:
            with contextlib.suppress(ImportError):
                importlib.import_module(name)
