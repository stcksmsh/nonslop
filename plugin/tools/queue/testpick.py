"""Runs a project's test files one by one, each watched, and leaves out those whose recorded pass still speaks for
the code as it is now (passes.py). Everything else runs, and so does everything that is not known.

A test that fails although nothing it uses had changed is a disagreement: it is reported, kept, and that test
always runs from then on.
"""

from __future__ import annotations

import contextlib
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import depwatch
import passes

EXAMPLE = """[queue]
tests = ["tests/test_*.py"]     # one entry per test file or pattern
run = "python3 {test}"          # how one of them is run
"""
TAIL_LINES = 40


class ConfigError(Exception):
    pass


@dataclass
class Settings:
    """The [queue] table of .nonslop.toml."""
    tests: list[str] = field(default_factory=list)
    run: str = ""
    gate: str = "tests"           # the [commands] entry that these test files stand for
    select: str = "off"           # off: every test. first: affected tests first. only: affected tests alone
    reuse: bool = False           # skip a test that passed on exactly this code
    full_every_h: float = 24      # with `only`, everything still runs this often
    max_age_h: float = 168        # a pass older than this never counts
    timeout_s: float = 600
    jobs: int = 0                 # 0: one per CPU
    env: list[str] | None = None  # the only variables tests get, besides PATH and HOME; unset: all
    set_env: dict[str, str] = field(default_factory=dict)  # {tmp}, {scratch}: folders made for each test
    trust: list[str] = field(default_factory=list)    # addresses and live files the owner answers for
    depends: list[str] = field(default_factory=list)  # what tests use where they cannot be watched
    branch_prefix: str = "nonslop-queue/"

    @classmethod
    def of(cls, config: dict) -> Settings:
        table = config.get("queue", {})
        if not isinstance(table, dict):
            raise ConfigError("[queue] must be a table (see docs/tools/queue.md)")
        for name, value in table.items():
            if name not in VALID or not VALID[name](value):
                raise ConfigError(f"[queue].{name} = {value!r} is not a valid setting (see docs/tools/queue.md)")
        if passes.KEY_NAME in table.get("set_env", {}):
            raise ConfigError(f"[queue].set_env must not name {passes.KEY_NAME}: tests never get the signing key")
        found = cls(**table)
        if found.tests and "{test}" not in found.run:
            raise ConfigError('[queue].run must say how one test file is run, such as "python3 {test}"')
        return found

    def on(self) -> bool:
        return bool(self.tests) and (self.select != "off" or self.reuse)


def _texts(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _amount(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _command(value: object) -> bool:
    try:
        return isinstance(value, str) and bool(shlex.split(value))
    except ValueError:  # a quote without its pair
        return False


VALID: dict[str, Callable[[object], bool]] = {
    "tests": _texts, "trust": _texts, "depends": _texts, "env": _texts,
    "full_every_h": _amount, "max_age_h": _amount, "timeout_s": _amount, "jobs": _amount,
    "run": _command, "gate": _text, "branch_prefix": _text,
    "select": lambda value: value in ("off", "first", "only"),
    "reuse": lambda value: isinstance(value, bool),
    "set_env": lambda value: isinstance(value, dict) and all(isinstance(item, str) for item in value.values()),
}


@dataclass
class Result:
    unit: str
    result: str = ""  # pass, fail or skip
    why: str = ""     # why it ran, or why it did not
    seconds: float = 0
    predicted: bool = False  # its recorded pass said it would pass
    notes: list[str] = field(default_factory=list)
    log: str = ""


@dataclass
class Report:
    results: list[Result]
    full: str = ""  # why this was a run of everything, or ""
    disagreements: list[str] = field(default_factory=list)
    trusted: list[str] = field(default_factory=list)
    unrecorded: str = ""  # why no pass was recorded at all
    seconds: float = 0

    def count(self, result: str) -> int:
        return sum(one.result == result for one in self.results)

    @property
    def ok(self) -> bool:
        return bool(self.results) and not self.count("fail")

    def summary(self) -> str:
        if not self.results:
            return "no test file matches [queue].tests: nothing ran, which is not a pass"
        line = (f"{self.count('pass')} passed, {self.count('fail')} failed, {self.count('skip')} skipped, "
                f"in {self.seconds:.0f} s")
        return line + (f" ({self.full})" if self.full else "")


def ago(when: float) -> str:
    age = max(0.0, time.time() - when)
    for size, unit in ((86400, "d"), (3600, "h"), (60, "min")):
        if age >= size:
            return f"{age / size:.0f} {unit} ago"
    return "just now"


def cpus() -> int:
    return len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1


class Runner:
    """`no_key` is why the store has no key (passes.open_store), for the report."""

    def __init__(self, root: Path, settings: Settings, store: passes.Store, scratch: str = "", no_key: str = "") -> None:
        self.root = Path(os.path.realpath(root))
        self.settings, self.store, self.scratch, self.no_key = settings, store, scratch.strip("/"), no_key
        self.backend = depwatch.backend() if store.key else "none"
        self.tree = passes.Tree(self.root, self.scratch)
        self.machine = passes.system(self.tree)
        self.template = passes.child_env(settings.env, {**settings.set_env, "TMPDIR": "{tmp}"})
        self.digests = passes.env_digests(store, self.template, set()) if store.key else {}
        self.lock = threading.Lock()
        self.live: set[subprocess.Popen] = set()
        self.ending = False

    def units(self) -> list[str]:
        return sorted({str(path.relative_to(self.root)) for pattern in self.settings.tests
                       for path in self.root.glob(pattern) if path.is_file()})

    def argv(self, unit: str) -> list[str]:
        return [word.replace("{test}", unit) for word in shlex.split(self.settings.run)]

    def command(self, unit: str) -> str:
        """What a record names as its command, with the program it leads to: PATH can lead elsewhere later."""
        argv = self.argv(unit)
        return f"{shlex.join(argv)} [{shutil.which(argv[0], path=self.template.get('PATH')) or '?'}]"

    def verdict(self, unit: str, records: list[dict], always: dict) -> passes.Verdict:
        if unit in always:
            return passes.Verdict("run", f"it always runs: {always[unit]}")
        if not records:
            return passes.Verdict("run", "no recorded pass")
        found = [passes.judge(record, self.tree, self.command(unit), self.digests, self.machine,
                              self.settings.max_age_h * 3600, self.settings.timeout_s) for record in records]
        if records[0]["doubts"]:
            return found[0]
        usable = [verdict for verdict in found if verdict.kind != "run"]
        return min(usable, key=lambda verdict: verdict.kind != "same", default=found[0])

    def plan(self, full: bool) -> tuple[list[tuple[Result, float]], str]:
        """(what to do with each test, with its last duration; why everything runs, or "")."""
        always, last = self.store.note("always") or {}, self.store.note("full")
        due = not isinstance(last, (int, float)) or not 0 <= time.time() - last < self.settings.full_every_h * 3600
        why_full = ("everything was asked for" if full else "the scheduled run of everything"
                    if due and self.settings.select == "only" and self.store.key else "")
        out = []
        for unit in self.units():
            records = self.store.load(unit)
            verdict = self.verdict(unit, records, always)
            one = Result(unit, why=verdict.why, predicted=verdict.kind != "run")
            if one.predicted:
                when = ago(verdict.record["when"])
                if verdict.kind == "same" and self.settings.reuse and not full:
                    one.result, one.why = "skip", f"passed on exactly this code {when}"
                elif self.settings.select == "only" and not why_full:
                    one.result, one.why = "skip", f"nothing it uses changed since it passed {when}"
                else:
                    one.why = why_full or "nothing it uses changed, but this run leaves no such test out"
            out.append((one, records[0]["seconds"] if records else 0.0))
        return out, why_full

    def run(self, full: bool = False, log_dir: Path | None = None, say: Callable[[Result], None] = lambda _: None,
            deadline: float | None = None) -> Report:
        parent = self.root / self.scratch if self.scratch else None
        if parent:  # before the first look, or the folder itself would count as a change made by the tests
            parent.mkdir(parents=True, exist_ok=True)
        started, ignored = time.monotonic(), self.tree.ignored()
        plan, why_full = self.plan(full)
        report = Report([one for one, _ in plan], why_full)
        for one in report.results:
            if one.result:
                say(one)
        # The tests a change can affect go first; among equals the longest, so none is left to run alone at the end.
        todo = [one for one, _ in sorted(plan, key=lambda pair: (pair[0].predicted, -pair[1])) if not one.result]
        seen: dict[str, tuple[depwatch.Seen, int]] = {}
        with ThreadPoolExecutor(max_workers=int(self.settings.jobs) or cpus()) as pool:
            try:
                for _ in pool.map(lambda one: self._one(one, seen, log_dir, say, deadline), todo):
                    pass
            except BaseException:  # Ctrl-C or a signal: leaving the pool would wait for the tests to end
                self._end()
                raise
        report.seconds = time.monotonic() - started
        if self.store.key:
            self._record(report, seen, ignored)
        else:
            report.unrecorded = self.no_key
        return report

    def _end(self) -> None:
        with self.lock:
            self.ending, live = True, list(self.live)
        for process in live:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGINT)
        for process in live:
            stop(process)

    # ------------------------------------------------------------ one test

    def _one(self, one: Result, seen: dict, log_dir: Path | None, say: Callable[[Result], None],
             deadline: float | None) -> None:
        start = time.time_ns()
        code, output, one.seconds, found = self._execute(one.unit, self.backend, deadline)
        if code != 0 and self.backend != "none":
            # Watching slows a test down and can get in its way: only a failure without it counts.
            code, output, one.seconds, _ = self._execute(one.unit, "none", deadline)
            if code == 0:
                one.notes.append("not recorded: it failed while watched and passed without")
        one.result = "fail" if code else "pass"
        if code:
            text = output.decode(errors="replace")
            one.log = "\n".join(text.splitlines()[-TAIL_LINES:])
            if log_dir:
                log_dir.mkdir(parents=True, exist_ok=True)
                path = log_dir / f"queue-{one.unit.replace('/', '_')}.log"
                path.write_text(text, encoding="utf-8")
                one.notes.append(f"full output: {path}")
        with self.lock:
            if found is not None:
                seen[one.unit] = (found, start)
            say(one)

    def _execute(self, unit: str, kind: str, deadline: float | None) -> tuple[int, bytes, float, depwatch.Seen | None]:
        """(exit code, output, seconds, what it used when it passed)."""
        parent = self.root / self.scratch if self.scratch else None
        folders = {"{tmp}": os.path.realpath(tempfile.mkdtemp(prefix="nonslop-test-")),
                   "{scratch}": os.path.realpath(tempfile.mkdtemp(prefix="test-run-", dir=parent))}
        env = dict(self.template)
        for name in (*self.settings.set_env, "TMPDIR"):
            for mark, folder in folders.items():
                env[name] = env[name].replace(mark, folder)
        watch = depwatch.Watch(self.root, kind, tuple(self.settings.trust), folders.values())
        limit = self.settings.timeout_s
        if deadline is not None:
            limit = min(limit, max(0.0, deadline - time.monotonic()))
        start = time.monotonic()
        try:
            with tempfile.TemporaryFile() as out:
                with self.lock:  # so that _end() misses none
                    if self.ending:
                        return 130, b"not run: it was interrupted", 0.0, None
                    try:
                        process = subprocess.Popen(watch.wrap(self.argv(unit)), cwd=self.root, env=watch.env(env),
                                                   stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                                   start_new_session=True)
                    except OSError as error:
                        return 127, f"could not start: {error}".encode(), 0.0, None
                    self.live.add(process)
                code, extra = wait(process, limit)
                self.live.discard(process)
                seconds = time.monotonic() - start
                out.seek(0)
                return code, out.read() + extra, seconds, watch.finish(process.pid, self.root) if code == 0 else None
        finally:
            watch.close()
            for folder in folders.values():
                shutil.rmtree(folder, ignore_errors=True)

    # ------------------------------------------------------------ after the run

    def _record(self, report: Report, seen: dict[str, tuple[depwatch.Seen, int]], ignored: frozenset[bytes]) -> None:
        after = passes.Tree(self.root, self.scratch)
        wrong = [one for one in report.results if one.result == "fail" and one.predicted]
        if wrong:
            always = self.store.note("always") or {}
            for one in wrong:
                always[one.unit] = f"it failed on {time.strftime('%Y-%m-%d')} although nothing it uses had changed"
                report.disagreements.append(f"{one.unit}: {always[one.unit]}")
            self.store.note("always", always)
        if after.id != self.tree.id or after.git_state() != self.tree.git_state() or after.ignored() != ignored:
            left = sorted(after.new - self.tree.new) + sorted(map(os.fsdecode, after.ignored() - ignored))
            report.unrecorded = "files in the checkout changed while the tests ran" + (
                f" (new: {', '.join(left[:3])}{' and others' if left[3:] else ''})" if left else "") + ", so no pass was recorded"
            return
        records, trusted = [], set()
        by_unit = {one.unit: one for one in report.results}
        for unit, (found, start) in seen.items():
            record, note = self._make(by_unit[unit], found, start, after)
            trusted |= found.trusted
            by_unit[unit].notes += [note] if note else []
            records += [record] if record else []
        self.store.add(records)
        report.trusted = sorted(trusted)
        if report.ok and all(one.result == "pass" or one.why.startswith("passed on exactly") for one in report.results):
            self.store.note("full", time.time())

    def _make(self, one: Result, found: depwatch.Seen, start: int, after: passes.Tree) -> tuple[dict | None, str]:
        """(the signed record, or None; what to tell about it)."""
        facts, uses_git, why = passes.facts_of(found, after, start)
        if why:
            return None, f"not recorded: {why}"
        doubts = dict(found.doubts)
        if self.settings.depends and "blind" in doubts:
            del doubts["blind"]
            facts |= {f"g:{pattern}": after.value(f"g:{pattern}") for pattern in self.settings.depends}
        record = {"version": passes.VERSION, "unit": one.unit, "command": self.command(one.unit), "when": time.time(),
                  "seconds": round(one.seconds, 2), "tree": after.id, "head": after.head, "doubts": doubts,
                  "facts": {} if doubts else facts, "git": after.git_state() if uses_git else "", "env": self.digests,
                  "system": self.machine, "watched": self.backend}
        return self.store.sign(record), f"will run every time: {next(iter(doubts.values()))}" if doubts else ""


def wait(process: subprocess.Popen, limit: float) -> tuple[int, bytes]:
    """The exit code, after stopping the process and all it started at the time limit."""
    try:
        return process.wait(timeout=limit), b""
    except subprocess.TimeoutExpired:
        stop(process)
        return 124, f"\nnonslop: stopped at its time limit of {limit:.0f} s\n".encode()
    except BaseException:
        stop(process)
        raise


def stop(process: subprocess.Popen) -> None:
    for number in (signal.SIGINT, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, number)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=10)


def store_folder(config: dict, cwd: Path) -> Path:
    """Shared by all the worktrees of a repository."""
    from nonslop_config import state_dir
    return state_dir(config, cwd) / "queue"


def scratch_of(config: dict) -> str:
    return str(config.get("env", {}).get("scratch", ".claude/tmp"))


def gate(settings: Settings, config: dict, root: Path, log_dir: Path, deadline: float,
         store: passes.Store) -> str | None:
    """Stands in for the test gate (gates.py): the failure to report, or None when it passed. What it tells goes
    to stderr, because a hook that runs the gates answers on stdout."""
    report = Runner(root, settings, store, scratch_of(config)).run(log_dir=log_dir, deadline=deadline)
    lines = [f"nonslop: {settings.gate}: {report.summary()}"]
    lines += [f"  skipped {one.unit}: {one.why}" for one in report.results if one.result == "skip"]
    lines += [f"  {one.unit}: {note}" for one in report.results if one.result == "pass" for note in one.notes]
    lines += [f"  DISAGREEMENT {line}" for line in report.disagreements]
    lines += [f"  {report.unrecorded}"] if report.unrecorded else []
    print("\n".join(lines), file=sys.stderr)
    if report.ok:
        return None
    failed = [one for one in report.results if one.result == "fail"]
    if not failed:
        return f"gate '{settings.gate}' failed: {report.summary()}"
    shown = "\n".join(f"      {one.unit}: {'; '.join(one.notes)}\n{one.log}" for one in failed[:3])
    return f"gate '{settings.gate}' failed: {len(failed)} of {len(report.results)} test files\n{shown}"
