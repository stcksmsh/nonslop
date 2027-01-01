"""Shared main() scaffolding for the tests/test_*.py scripts (run_all's glob does not match this file)."""
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

import guard_diff

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
TALLY: list[Path] = []  # while `run` runs: the file that notes what each compared guard call came to


def guard_command(plugin: Path = PLUGIN, python: str = sys.executable) -> list[str]:
    """The command that starts the PreToolUse guard: $NONSLOP_GUARD when set, else <plugin>/scripts/guard.py.

    With NONSLOP_GUARD_DIFF=<Go binary>, each call is also given to that binary and compared: see guard_diff.py.
    """
    override = shlex.split(os.environ.get("NONSLOP_GUARD", ""))
    command = override or [python, str(plugin / "scripts" / "guard.py")]
    if binary := os.environ.get("NONSLOP_GUARD_DIFF"):
        # -I: what a test puts into PYTHONPATH is for the guard only
        return [sys.executable, "-I", guard_diff.__file__, str(TALLY[-1]), binary, *command]
    return command


def guard_env(plugin: Path) -> dict[str, str]:
    """What tells a guard that is no file of a plugin about a plugin folder other than this one."""
    other = plugin != PLUGIN and (shlex.split(os.environ.get("NONSLOP_GUARD", "")) or os.environ.get("NONSLOP_GUARD_DIFF"))
    return {"CLAUDE_PLUGIN_ROOT": str(plugin)} if other else {}


def run(prefix: str, body: Callable[[Path], None], totals: Callable[[], tuple[int, int]]) -> int:
    """Calls body with a scratch dir under .claude/tmp, removes it, prints the totals, returns the exit code.

    run_all.py sets NONSLOP_TEST_SCRATCH to a dir of the file's own there, which it removes if the file is stopped.
    """
    scratch_root = Path(os.environ.get("NONSLOP_TEST_SCRATCH") or ROOT / ".claude" / "tmp")
    scratch_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=scratch_root, prefix=prefix))
    # A repository of its own, or git finds the real checkout around a test project that is none, and the guard
    # writes into the real log.
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    TALLY.append(work.with_name(f"{work.name}.tally"))  # guard_diff.py tells the place of work from it
    same = True
    try:
        body(work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        tally = TALLY.pop()
        if tally.exists():
            same = guard_diff.report(tally)
            tally.unlink()
    passed, failed = totals()
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed or not same else 0
