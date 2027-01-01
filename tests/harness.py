"""Shared main() scaffolding for the tests/test_*.py scripts (run_all's glob does not match this file)."""
import os
import shlex
import shutil
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"


def guard_command(plugin: Path = PLUGIN, python: str = sys.executable) -> list[str]:
    """The command that starts the PreToolUse guard: $NONSLOP_GUARD when set, else <plugin>/scripts/guard.py."""
    override = shlex.split(os.environ.get("NONSLOP_GUARD", ""))
    return override or [python, str(plugin / "scripts" / "guard.py")]


def guard_env(plugin: Path) -> dict[str, str]:
    """What tells $NONSLOP_GUARD about a plugin folder other than this one, which its command does not name."""
    other = plugin != PLUGIN and shlex.split(os.environ.get("NONSLOP_GUARD", ""))
    return {"CLAUDE_PLUGIN_ROOT": str(plugin)} if other else {}


def run(prefix: str, body: Callable[[Path], None], totals: Callable[[], tuple[int, int]]) -> int:
    """Calls body with a scratch dir under .claude/tmp, removes it, prints the totals, returns the exit code.

    run_all.py sets NONSLOP_TEST_SCRATCH to a dir of the file's own there, which it removes if the file is stopped.
    """
    scratch_root = Path(os.environ.get("NONSLOP_TEST_SCRATCH") or ROOT / ".claude" / "tmp")
    scratch_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=scratch_root, prefix=prefix))
    try:
        body(work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    passed, failed = totals()
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0
