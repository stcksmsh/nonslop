"""Runs a project's test files one by one, each watched, and leaves out those whose recorded pass still speaks for
the code as it is now (passes.py). Everything else runs, and so does everything that is not known.

A test that fails although nothing it uses had changed is a disagreement: it is reported, kept, and that test
always runs from then on.

The test gate (`gate`) is stricter, because the project's own test command decides there: see `Runner.lacking`.
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import depwatch
import passes
from nonslop_config import CONFIG_NAME, apply_profile, check_types, default_branch, git_out, state_dir
from nonslop_config import ConfigError as NonslopConfigError

EXAMPLE = """[queue]
tests = ["tests/test_*.py"]     # one entry per test file or pattern
run = "python3 {test}"          # how one of them is run
"""
TAIL_LINES = 40
WHOLE = "the whole test command"  # the unit that stands for [commands].tests
# Settings that say when and in what order tests run. All others change what a pass means, so they are part of it.
ONLY_WHEN = {"tests", "gate", "select", "reuse", "full_every_h", "max_age_h", "timeout_s", "jobs", "branch_prefix"}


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
    """`no_key` is why the store has no key (passes.open_store), for the report. `whole` is the project's own test
    command and its time limit, for the gate."""

    def __init__(self, root: Path, settings: Settings, store: passes.Store, scratch: str = "", no_key: str = "",
                 whole: tuple[str, float] = ("", 0)) -> None:
        self.root = Path(os.path.realpath(root))
        self.settings, self.store, self.scratch, self.no_key = settings, store, scratch.strip("/"), no_key
        self.whole, self.whole_s = whole
        self.backend = depwatch.backend() if store.key else "none"
        self.look()
        meaning = {name: value for name, value in vars(settings).items() if name not in ONLY_WHEN}
        self.meaning = store.keyed(json.dumps(meaning, sort_keys=True))[:24] if store.key else ""
        self.machine = {**passes.system(self.tree), "[queue] setting": self.meaning, "way of watching": self.backend}
        self.template = passes.child_env(settings.env, {**settings.set_env, "TMPDIR": "{tmp}"})
        self.digests = passes.env_digests(store, self.template, set()) if store.key else {}
        self.lock = threading.Lock()
        self.live: set[subprocess.Popen] = set()
        self.ending = False

    def look(self) -> None:
        self.tree = passes.Tree(self.root, self.scratch)

    def units(self) -> list[str]:
        return sorted({str(path.relative_to(self.root)) for pattern in self.settings.tests
                       for path in self.root.glob(pattern) if path.is_file()})

    def argv(self, unit: str) -> list[str]:
        if unit == WHOLE:
            return shlex.split(self.whole)
        return [word.replace("{test}", unit) for word in shlex.split(self.settings.run)]

    def limit(self, unit: str) -> float:
        return self.whole_s if unit == WHOLE else self.settings.timeout_s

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
                              self.settings.max_age_h * 3600, self.limit(unit)) for record in records]
        if records[0]["doubts"]:
            return found[0]
        usable = [verdict for verdict in found if verdict.kind != "run"]
        return min(usable, key=lambda verdict: verdict.kind != "same", default=found[0])

    def fresh(self, when: object) -> bool:
        """Whether a full run at that time is recent enough to leave tests out."""
        return isinstance(when, (int, float)) and 0 <= time.time() - when < self.settings.full_every_h * 3600

    def scope(self) -> str:
        """What a full run was a full run of: with other test files or settings, the next one is due."""
        return self.store.keyed(json.dumps([self.settings.tests, self.settings.run, self.meaning]))[:24]

    def plan(self, full: bool, units: list[str] | None = None) -> tuple[list[tuple[Result, float]], str]:
        """(what to do with each test, with its last duration; why everything runs, or ""). With `units` the caller
        has seen to the full runs."""
        always = self.store.note("always") or {}
        due = units is None and self.settings.on() and self.store.key and not self.fresh(
            (self.store.note("full") or {}).get(self.scope()))
        why_full = "everything was asked for" if full else "the scheduled run of everything" if due else ""
        out = []
        for unit in self.units() if units is None else units:
            records = self.store.load(unit)
            verdict = self.verdict(unit, records, always)
            one = Result(unit, why=verdict.why, predicted=verdict.kind != "run")
            if one.predicted:
                when = ago(verdict.record["when"])
                if why_full:
                    one.why = why_full
                elif verdict.kind == "same" and self.settings.reuse:
                    one.result, one.why = "skip", f"passed on exactly this code {when}"
                elif self.settings.select == "only":
                    one.result, one.why = "skip", f"nothing it uses changed since it passed {when}"
                else:
                    one.why = "nothing it uses changed, but this run leaves no such test out"
            out.append((one, records[0]["seconds"] if records else 0.0))
        return out, why_full

    def run(self, full: bool = False, log_dir: Path | None = None, say: Callable[[Result], None] = lambda _: None,
            deadline: float | None = None, units: list[str] | None = None) -> Report:
        parent = self.root / self.scratch if self.scratch else None
        if parent:  # before the first look, or the folder itself would count as a change made by the tests
            parent.mkdir(parents=True, exist_ok=True)
        started, ignored = time.monotonic(), self.tree.ignored()
        plan, why_full = self.plan(full, units)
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
        if not self.store.key:
            report.unrecorded = self.no_key
        elif reachable := passes.exposed(self.store):
            report.unrecorded = f"no pass was recorded, because {reachable}"
        else:
            self._record(report, seen, ignored)
            if units is None and report.ok and not report.count("skip"):
                stamps = self.store.note("full") or {}
                self.store.note("full", dict(sorted({**stamps, self.scope(): time.time()}.items(),
                                                    key=lambda item: item[1])[-8:]))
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
        one.result = "fail" if code else "pass"
        if code:
            if self.backend != "none" and not one.predicted:
                one.notes.append("if it fails only while it is watched, NONSLOP_WATCH_BACKEND=none runs every test unwatched")
            text = output.decode(errors="replace")
            one.log = "\n".join(text.splitlines()[-TAIL_LINES:])
            if log_dir:
                log_dir.mkdir(parents=True, exist_ok=True)
                path = log_dir / f"queue-{one.unit.replace('/', '_').replace(' ', '-')}.log"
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
        if unit == WHOLE:  # as without [queue]: with everything this process was given, but for the key
            env = {**{name: value for name, value in os.environ.items() if name != passes.KEY_NAME}, **env}
        for name in (*self.settings.set_env, "TMPDIR"):
            for mark, folder in folders.items():
                env[name] = env[name].replace(mark, folder)
        watch = depwatch.Watch(self.root, kind, tuple(self.settings.trust), folders.values())
        limit = self.limit(unit)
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
                  "facts": facts, "git": after.git_state() if uses_git else "", "env": self.digests,
                  "system": self.machine, "watched": self.backend}
        if one.unit == WHOLE:
            record["names"] = {folder: _entries(self.root / folder) for folder in map(after.name, found.listed | found.deep)
                               if not os.path.isabs(folder)}
        return self.store.sign(record), f"will run every time: {next(iter(doubts.values()))}" if doubts else ""

    # ------------------------------------------------------------ instead of the whole test command

    def lacking(self) -> str | None:
        """Why the test files run one by one cannot stand in for the project's own test command, "" when they can,
        or None when that is not known before those without a record have run.

        The command is run whole at least every `full_every_h`, and watched. In between, the test files stand in for
        it only while every file of this repository that it used is one that some of them, run alone, use too, or
        one that `[queue].trust` names (the script that starts the tests). A test file the pattern misses is a file
        that only the whole command uses. So is one that is new: it is a new name in a folder the command listed."""
        records = self.store.load(WHOLE)
        if not records:
            return "it has no recorded pass here"
        record = records[0]
        if not self.fresh(record["when"]):
            return f"its last whole run is older than {self.settings.full_every_h:g} h"
        if "blind" in record["doubts"]:
            return f"what it uses is not known: {record['doubts']['blind']}"
        if (record["command"], record["env"], record["system"]) != (self.command(WHOLE), self.digests, self.machine):
            return "its command, its environment or this machine changed"
        units = self.units()
        trusted = depwatch.Seen(trust=tuple(self.settings.trust))
        for folder, names in record["names"].items():
            for name in sorted(set(_entries(self.root / folder)) - set(names)):
                if (path := os.path.normpath(os.path.join(folder, name))) not in units:
                    return f"{path} is new in a folder it looks into, and is no test file that [queue].tests names"
        used = {fact[2:]: value for fact, value in record["facts"].items() if fact[0] == "f" and not os.path.isabs(fact[2:])
                and fact.split("/")[0] != "f:.git" and not value.startswith("dir ")}
        unknown, covered = [], set(units)
        for unit in units:
            newest = self.store.load(unit)[:1]
            unknown += [] if newest else [unit]
            covered |= {fact[2:] for one in newest for fact in one["facts"] if fact[0] == "f"}
        for path in sorted(used):
            now = self.tree.value("f:" + path)
            if used[path] == "-":
                if now != "-" and path not in units:
                    return f"{path} is new, and it looked for it"
            elif trusted.answered(path):
                if now != used[path]:
                    return f"{path} changed"
            elif path not in covered and not unknown:
                return (f"it uses {path}, which none of the test files uses when run alone. If that file only starts the "
                        "tests, name it in [queue].trust; if it is a test, add it to [queue].tests")
        if unknown:
            return None
        if not any(one.result == "skip" for one, _ in self.plan(False, units)[0]):
            return "no test file can be left out"
        return ""


def _entries(folder: Path) -> list[str]:
    with contextlib.suppress(OSError):
        return sorted(name for name in os.listdir(folder) if name != "__pycache__" and not name.endswith(".pyc"))
    return []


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


def has_origin(root: Path) -> bool:
    return git_out(["remote", "get-url", "origin"], root)[0] == 0


def main_branch(root: Path) -> str:
    """Its name, or "". With an `origin`, the main branch is origin's."""
    if has_origin(root):
        return default_branch(root)
    names = (name for name in ("main", "master") if git_out(["rev-parse", "-q", "--verify", f"refs/heads/{name}"], root)[0] == 0)
    return next(names, "")


def committed(root: Path, commit: str) -> dict:
    """The settings that a commit has in it, {} when it has none. Raises when they cannot be read."""
    code, found = git_out(["ls-tree", "--name-only", commit, CONFIG_NAME], root)
    if code == 0 and not found:
        return {}
    code, text = git_out(["show", f"{commit}:./{CONFIG_NAME}"], root)
    if code != 0:
        raise ConfigError(f"git cannot read {CONFIG_NAME} there")
    try:
        config = apply_profile(tomllib.loads(text))
        check_types(config)
    except (tomllib.TOMLDecodeError, NonslopConfigError) as error:
        raise ConfigError(f"{CONFIG_NAME}: {error}") from None
    return config


def not_settled(config: dict, root: Path) -> str:
    """Why the gates may not go by this checkout's [queue], or "". It can leave tests out, so a branch or an edit nobody
    has approved must not bring its own: only the main branch's counts."""
    ref = f"refs/{'remotes/origin' if has_origin(root) else 'heads'}/{main_branch(root)}"
    try:
        same = committed(root, ref).get("queue") == config.get("queue")
    except ConfigError as error:
        return f"the main branch's [queue] cannot be read: {error}"
    return "" if same else f"[queue] in {CONFIG_NAME} is not what the main branch has"


def store_folder(config: dict, cwd: Path) -> Path:
    """Shared by all the worktrees of a repository."""
    return state_dir(config, cwd) / "queue"


def scratch_of(config: dict) -> str:
    return str(config.get("env", {}).get("scratch", ".claude/tmp"))


def gate(settings: Settings, config: dict, root: Path, log_dir: Path, deadline: float,
         store: passes.Store, command: str, timeout: float) -> str | None:
    """Stands in for the test gate (gates.py), whose `command` is run whole unless `Runner.lacking` shows that the
    test files can stand in for it. Returns the failure to report, or None when it passed."""
    runner = Runner(root, settings, store, scratch_of(config), whole=(command, timeout))
    lacks = runner.lacking()
    if not lacks:
        failure = _tell(settings, runner.run(log_dir=log_dir, deadline=deadline, units=runner.units()))
        runner.look()
        if failure or lacks == "":
            return failure
        lacks = runner.lacking()
        if lacks in ("", "no test file can be left out"):  # all have just run and passed
            return None
        lacks = lacks or "a test file has no recorded pass"
    print(f"nonslop: {settings.gate}: runs whole: {lacks}", file=sys.stderr)
    return _tell(settings, runner.run(log_dir=log_dir, deadline=deadline, full=True, units=[WHOLE]))


def _tell(settings: Settings, report: Report) -> str | None:
    """Says what was run and left out, on stderr, because a hook that runs the gates answers on stdout. Returns the
    failure, or None."""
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
    if failed[0].unit == WHOLE:
        return f"gate '{settings.gate}' failed\n{shown}"
    return f"gate '{settings.gate}' failed: {len(failed)} of {len(report.results)} test files\n{shown}"
