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
"""

import hashlib
import json
import re
import shlex
import subprocess
import time
from pathlib import Path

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


def run_gate(name: str, command: str, cwd: Path, log_dir: Path, timeout: int, expect: str | None = None,
             deadline: float | None = None, run: str = "") -> str | None:
    """Run one gate, for `timeout` seconds or until `deadline` (time.monotonic()), whichever comes first.
    Returns a failure description, or None when it passed. `run` names this run in the log file, so runs
    that share `log_dir` at the same time do not write over each other's log."""
    log = log_dir / (f"gate-{name}-{run}.log" if run else f"gate-{name}.log")
    cache = log_dir / "gate-passes.json"
    key = _commit_key(name, command, cwd, expect, timeout)
    if _passed_before(cache, key):
        return None
    left = timeout if deadline is None else min(timeout, deadline - time.monotonic())
    cut = left < timeout
    if left <= 0:
        return f"gate '{name}' not run: the gates' shared deadline of {DEADLINE_S} s has passed: `{command}`"
    try:
        with log.open("w", encoding="utf-8") as handle:
            result = subprocess.run(
                shlex.split(command), cwd=cwd, stdout=handle, stderr=subprocess.STDOUT,
                timeout=left, check=False,
            )
    except subprocess.TimeoutExpired:
        if cut:
            return (f"gate '{name}' cut off at the gates' shared deadline of {DEADLINE_S} s, after {left:.0f} s: "
                    f"`{command}` (log: {log})")
        return f"gate '{name}' timed out after {timeout} s: `{command}` (log: {log})"
    except (OSError, ValueError) as error:
        return f"gate '{name}' could not start: `{command}`: {error}"
    if result.returncode != 0:
        return f"gate '{name}' failed (exit {result.returncode}): `{command}`\n{_report(log)}\n      full log: {log}"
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


def config_error(config: dict) -> str | None:
    """The first wrong type among [commands], [done].run and [verify].run, naming the table and key."""
    for table in ("commands", "done", "verify"):
        if not isinstance(config.get(table, {}), dict):
            return f"[{table}] must be a table"
    for name, command in config.get("commands", {}).items():
        if not isinstance(command, str):
            return f"[commands].{name} must be a command string"
    for table in ("done", "verify"):
        run = config.get(table, {}).get("run", [])
        if not isinstance(run, list) or not all(isinstance(item, str) for item in run):
            return f"[{table}].run must be a list of command names"
    return None


def run_gates(config: dict, cwd: Path, log_dir: Path, names: list[str] | None = None, run: str = "") -> list[str]:
    """Run every gate in [done].run (or `names`), in order, stopping at the first failure. Together they
    get DEADLINE_S; each gets what is left of it when that is less than its own timeout."""
    if error := config_error(config):
        return [error]
    done = config.get("done", {})
    commands = config.get("commands", {})
    expect = done.get("expect", {})
    timeout = done.get("gate_timeout_s", 1800)
    deadline = time.monotonic() + DEADLINE_S
    label = "[verify].run" if names is not None and names == config.get("verify", {}).get("run") else "[done].run"
    for name in done.get("run", []) if names is None else names:
        command = commands.get(name)
        if not command:
            return [f"gate '{name}' is listed in {label} but [commands].{name} is empty"]
        if failure := run_gate(name, command, cwd, log_dir, timeout, expect.get(name), deadline, run):
            return [failure]
    return []
