"""Project gates: the commands a project declares must pass before work counts as done.

A gate is a key of [commands] in .nonslop.toml that is listed in [done].run.
Each one is run without a shell; its full output goes to a log file. What is reported is built to
be read in one glance: the lines that look like failures first, then the tail, so a failure that
scrolled past the end of a long build is not lost and a failing build never floods a context.

A gate that exits 0 is believed, with two exceptions. [done.expect] can name a pattern its output
must contain (`test = "\\d+ passed"`), which catches a command that "passed" by running nothing. And
a pass is remembered per (command, expect, timeout, commit): the same gate on the same clean commit is
not run twice.

All the gates of one run share DEADLINE_S: the done-check hook that runs them is killed at 1900 s
(hooks/hooks.json), and a killed hook lets the agent go unchecked.

A gate that is a heavy build (machine.heavy_kind) runs as `nonslop heavy -- <command>`, so it waits for its
memory reservation like every other build on this machine; the wait counts against its timeout. It runs
directly on CI (`CI` set: a runner has no machine.toml and too little memory for a gradle reservation) and
off Linux, where `heavy` reserves nothing.

[verify].setup names commands that prepare a fresh worktree (install dependencies, generate code). `slice
verify` runs them ahead of the gates, under the same rules, except that a pass is never remembered: the next
worktree is fresh again.

With `[queue]` in .nonslop.toml asking for it, the test gate runs its test files one by one through
tools/queue/testpick.py, which can leave out those whose recorded pass still speaks for the code. Without it, and
without a signing key for the passes, that gate runs whole like every other.
"""

import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import machine

CLI = Path(__file__).resolve().parent.parent / "cli" / "nonslop"
QUEUE = Path(__file__).resolve().parent.parent / "tools" / "queue"
PASS_KEY = "NONSLOP_PASS_KEY"  # signs recorded test passes: a gate that had it could sign its own
STOP_GRACE_S = 10  # a wrapped gate's build gets this long to stop on SIGTERM before it is killed
CLEAN_GRACE_S = 5  # an unwrapped gate gets this long to clean up before it is killed
# Quoted and escaped text is matched first, so only an operator outside it fills the group. A newline separates
# commands too.
SHELL_OPERATOR = re.compile(r"""\\.|'[^']*'|"(?:\\.|[^"\\])*"|(&&|\|\||[|&;<>\n])""", re.DOTALL)

TAIL_LINES = 12
FAILURE_LINES = 12
WIDTH = 200
DEADLINE_S = 1800  # all the gates of one run, below the done-check hook's 1900 s timeout
FAILURE = re.compile(r"\bFAIL(ED|URE)?\b|\bERROR\b|\berror(\[|:)|Error:|panicked at|AssertionError|Traceback \(most|✗|✖|not ok \d")


def _report(log: Path) -> str:
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    tail_start = max(0, len(lines) - TAIL_LINES)
    failures = [(n, line) for n, line in enumerate(lines[:tail_start]) if FAILURE.search(line)][:FAILURE_LINES]
    out = [f"      {n + 1}: {line[:WIDTH]}" for n, line in failures]
    if failures:
        out.append("      ...")
    out += [f"      {line[:WIDTH]}" for line in lines[tail_start:]]
    return "\n".join(out)


def _commit_key(name: str, command: str, cwd: Path, expect: str | None, timeout: int) -> str | None:
    """Identity of this gate on this exact tree, or None when the tree has uncommitted changes."""
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True, check=False)
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=cwd, capture_output=True, text=True, check=False)
    except OSError:
        return None
    if head.returncode != 0 or dirty.returncode != 0 or dirty.stdout.strip():
        return None
    return hashlib.sha256(f"{name}\0{command}\0{expect}\0{timeout}\0{head.stdout.strip()}".encode()).hexdigest()


def _passed_before(cache: Path, key: str | None) -> bool:
    if key is None:
        return False
    try:
        return key in json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False


def _remember(cache: Path, key: str | None) -> None:
    if key is None:
        return
    try:
        known = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        known = []
    try:
        cache.write_text(json.dumps((known + [key])[-200:]), encoding="utf-8")
    except OSError:
        pass


def wraps(argv: list[str]) -> bool:
    """Whether this gate runs through `nonslop heavy`: a heavy build, on Linux, and not on CI."""
    return bool(machine.heavy_kind(argv)) and sys.platform.startswith("linux") and not os.environ.get("CI")


def _ask_to_end(group: int) -> None:
    """SIGTERM to each process of the gate's group, or SIGINT to one that catches that and not SIGTERM. Sending
    both would end a process that catches only one of them before it cleaned up. Without /proc: SIGINT to all."""
    found = False
    for status in Path("/proc").glob("[0-9]*/status"):
        with contextlib.suppress(OSError):  # it ended meanwhile
            pid = int(status.parent.name)
            if os.getpgid(pid) != group:
                continue
            caught = re.search(r"^SigCgt:\s*(\w+)", status.read_text(errors="replace"), re.MULTILINE)
            mask = int(caught[1], 16) if caught else 0
            only_int = mask >> (signal.SIGINT - 1) & 1 and not mask >> (signal.SIGTERM - 1) & 1
            os.kill(pid, signal.SIGINT if only_int else signal.SIGTERM)
            found = True
    if not found:
        with contextlib.suppress(OSError):
            os.killpg(group, signal.SIGINT)


def stop_gate(proc: subprocess.Popen, wrapped: bool) -> None:
    """Stops a gate and every process it started (test workers), which share its process group. They are asked
    to end first, so they can clean up, and killed after a grace period. `heavy` alone gets the SIGTERM of a
    wrapped gate: it passes it on to the build before it releases its reservation, which killing it outright
    would leave behind."""
    try:
        if wrapped:
            proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=STOP_GRACE_S)
        elif hasattr(os, "killpg"):
            _ask_to_end(proc.pid)
            until = time.monotonic() + CLEAN_GRACE_S
            with contextlib.suppress(OSError):  # signal 0 raises once the group is empty
                while time.monotonic() < until:
                    proc.poll()
                    os.killpg(proc.pid, 0)
                    time.sleep(0.05)
    finally:  # also when a second Ctrl-C ends the grace period
        with contextlib.suppress(OSError):  # the group is already gone
            if hasattr(os, "killpg"):
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        proc.wait()


@contextlib.contextmanager
def ending_signals():
    """A gate in its own process group is not reached by what ends this process, so SIGTERM and SIGHUP raise
    here and the gate is stopped on the way out. A handler or an ignore already set is left alone."""
    names = (getattr(signal, name, None) for name in ("SIGTERM", "SIGHUP"))
    taken = [number for number in names if number and signal.getsignal(number) == signal.SIG_DFL]
    for number in taken:
        signal.signal(number, lambda signum, _frame: sys.exit(128 + signum))
    try:
        yield
    finally:
        for number in taken:
            signal.signal(number, signal.SIG_DFL)


def waiting_line(log: Path) -> str | None:
    """`heavy`'s last "waiting" line when it was still waiting for admission, None once it admitted the build."""
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    heavy = [line for line in lines if line.startswith(("heavy: waiting", "heavy: admitted"))]
    return heavy[-1] if heavy and heavy[-1].startswith("heavy: waiting") else None


def run_gate(name: str, command: str, cwd: Path, log_dir: Path, timeout: int, expect: str | None = None,
             deadline: float | None = None, run: str = "", cached: bool = True) -> str | None:
    """Run one gate, for `timeout` seconds or until `deadline` (time.monotonic()), whichever comes first.
    Returns a failure description, or None when it passed. `run` names this run in the log file, so runs
    that share `log_dir` at the same time do not write over each other's log. `cached=False` runs it even if
    it passed on this commit before."""
    log = log_dir / (f"gate-{name}-{run}.log" if run else f"gate-{name}.log")
    cache = log_dir / "gate-passes.json"
    key = _commit_key(name, command, cwd, expect, timeout) if cached else None
    if _passed_before(cache, key):
        return None
    left = timeout if deadline is None else min(timeout, deadline - time.monotonic())
    cut = left < timeout
    if left <= 0:
        return f"gate '{name}' not run: the gates' shared deadline of {DEADLINE_S} s has passed: `{command}`"
    try:
        argv = shlex.split(command)
        wrapped = wraps(argv)
        if wrapped:
            argv = [sys.executable, str(CLI), "heavy", "--", *argv]
        with log.open("w", encoding="utf-8") as handle, ending_signals():
            env = {name: value for name, value in os.environ.items() if name != PASS_KEY}
            proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=handle, stderr=subprocess.STDOUT,
                                    start_new_session=True)
            try:
                code = proc.wait(timeout=left)
            except BaseException:  # the time limit, Ctrl-C or a signal
                stop_gate(proc, wrapped)
                raise
    except subprocess.TimeoutExpired:
        waited = waiting_line(log) if wrapped else None
        why = f" while waiting for memory, before the build started ({waited}; see `nonslop machine`)" if waited else ""
        if cut:
            return (f"gate '{name}' cut off at the gates' shared deadline of {DEADLINE_S} s, after {left:.0f} s{why}: "
                    f"`{command}` (log: {log})")
        return f"gate '{name}' timed out after {timeout} s{why}: `{command}` (log: {log})"
    except (OSError, ValueError) as error:
        return f"gate '{name}' could not start: `{command}`: {error}"
    if code != 0:
        return f"gate '{name}' failed (exit {code}): `{command}`\n{_report(log)}\n      full log: {log}"
    if expect:
        try:
            shown = re.search(expect, log.read_text(encoding="utf-8", errors="replace"))
        except re.error as error:
            return f"[done.expect].{name} is not a valid pattern: {error}"
        if not shown:
            return (f"gate '{name}' exited 0 but its output does not show `{expect}`: `{command}` may have run "
                    f"nothing\n{_report(log)}\n      full log: {log}")
    _remember(cache, key)
    return None


def cannot_run(name: str, command: str | None, cwd: Path, timeout: object, expects: object) -> str | None:
    """Why run_gate could not judge this gate, or None. For a caller that must tell that apart from a failure:
    `heavy` reports a missing executable as an ordinary exit 127, after the wait for memory, and a wrongly typed
    value raises. `expects` is the [done.expect] table."""
    why = ""
    pattern = expects.get(name) if isinstance(expects, dict) else None
    try:
        argv = shlex.split(command or "")
        if not argv:
            why = f"[commands].{name} is empty"
        elif not (isinstance(timeout, (int, float)) and timeout > 0):
            why = f"[done].gate_timeout_s must be a number above 0, not {timeout!r}"
        elif not isinstance(expects, dict):
            why = "[done.expect] must be a table"
        elif pattern and not isinstance(pattern, str):
            why = f"[done.expect].{name} must be a pattern string, not {pattern!r}"
        elif not shutil.which(str(cwd / argv[0]) if os.sep in argv[0] else argv[0]):
            why = f"`{argv[0]}` is not an executable that can be found"
        elif pattern:
            re.compile(pattern)
    except re.error:
        pass  # run_gate says so after the gate has run, so a failing exit still counts
    except (ValueError, OverflowError, RecursionError) as error:
        why = f"`{command}`: {error}"
    return f"gate '{name}' could not be run: {why}" if why else None


def shell_error(command: str) -> str | None:
    """What is wrong with a command that holds shell syntax, to go after `[commands].<name> `."""
    found = SHELL_OPERATOR.finditer(command.strip())
    if not (operator := next((match[1] for match in found if match[1]), None)):
        return None
    shown = "a newline" if operator == "\n" else f"`{operator}`"
    return f"holds {shown}, and commands are run without a shell: put it in a script or `bash -c '...'`"


def config_error(config: dict, syntax: bool = True) -> str | None:
    """The first fault among [commands], [done].run, [verify].run and [verify].setup, naming the table and key:
    a wrong type, or (unless `syntax` is off) shell syntax in a command that one of those lists runs."""
    for table in ("commands", "done", "verify"):
        if not isinstance(config.get(table, {}), dict):
            return f"[{table}] must be a table"
    commands = config.get("commands", {})
    for name, command in commands.items():
        if not isinstance(command, str):
            return f"[commands].{name} must be a command string"
    for table, key in (("done", "run"), ("verify", "run"), ("verify", "setup")):
        names = config.get(table, {}).get(key, [])
        if not isinstance(names, list) or not all(isinstance(item, str) for item in names):
            return f"[{table}].{key} must be a list of command names"
        for name in names:
            if syntax and (problem := shell_error(commands.get(name, ""))):
                return f"[commands].{name} {problem}"
    return None


def run_chosen(name: str, command: str, config: dict, cwd: Path, log_dir: Path, timeout: float,
               deadline: float) -> tuple[bool, str | None]:
    """(whether [queue] served this gate, the failure if there was one)."""
    table = config.get("queue", {})
    if table == {} or isinstance(table, dict) and table.get("select", "off") == "off" and not table.get("reuse"):
        return False, None
    if str(QUEUE) not in sys.path:
        sys.path.append(str(QUEUE))
    import passes  # not loaded, and so not able to change anything, unless [queue] asks for it
    import testpick
    try:
        settings = testpick.Settings.of(config)
    except testpick.ConfigError as error:
        return True, f"gate '{name}' could not be run: {error}"
    if name != settings.gate or not settings.on():
        return False, None
    # The whole gate is what [done.expect] judges, and what `heavy` holds memory for.
    try:
        heavy = wraps(shlex.split(command)) or wraps(shlex.split(settings.run))
    except ValueError:
        return False, None  # run_gate says what is wrong with the command
    if name in config.get("done", {}).get("expect", {}) or heavy:
        print(f"nonslop: '{name}' runs whole: [queue] does not serve a gate with [done.expect] or a heavy build",
              file=sys.stderr)
        return False, None
    store, no_key = passes.open_store(testpick.store_folder(config, cwd))
    if why := no_key or testpick.not_settled(config, cwd):
        print(f"nonslop: {why if no_key else f'{name} runs whole: {why}'}", file=sys.stderr)
        return False, None
    with ending_signals():
        return True, testpick.gate(settings, config, cwd, log_dir, deadline, store, command, timeout)


def run_gates(config: dict, cwd: Path, log_dir: Path, names: list[str] | None = None, run: str = "",
              setup: list[str] | None = None) -> list[str]:
    """Run `setup`, then every gate in [done].run (or `names`), in order, stopping at the first failure. Together
    they get DEADLINE_S; each gets what is left of it when that is less than its own timeout."""
    if error := config_error(config):
        return [error]
    done = config.get("done", {})
    commands = config.get("commands", {})
    expect = done.get("expect", {})
    timeout = done.get("gate_timeout_s", 1800)
    deadline = time.monotonic() + DEADLINE_S
    label = "[verify].run" if names is not None and names == config.get("verify", {}).get("run") else "[done].run"
    steps = [("setup", name, "[verify].setup") for name in setup or []]
    steps += [("gate", name, label) for name in (done.get("run", []) if names is None else names)]
    for kind, name, listed in steps:
        command = commands.get(name)
        if not command:
            return [f"{kind} '{name}' is listed in {listed} but [commands].{name} is empty"]
        chosen, failure = False, None
        if kind == "gate":
            chosen, failure = run_chosen(name, command, config, cwd, log_dir, timeout, deadline)
        if not chosen:
            failure = run_gate(name, command, cwd, log_dir, timeout, expect.get(name), deadline, run,
                               cached=kind == "gate")
        if failure:
            return [f"{kind} {failure.removeprefix('gate ')}" if failure.startswith("gate ") else failure]
    return []
