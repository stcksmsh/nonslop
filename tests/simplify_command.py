"""The simplify command as its tests start it, and the count of their checks."""
import contextlib
import importlib
import io
import os
import sys
from pathlib import Path

from harness import PLUGIN

sys.path.insert(0, str(PLUGIN / "tools" / "simplify"))
simplify_cli = importlib.import_module("simplify_cli")


class Checks:
    def __init__(self) -> None:
        self.passed = self.failed = 0

    def __call__(self, name: str, condition: object, detail: object = "") -> None:
        if condition:
            self.passed += 1
        else:
            self.failed += 1
        print(f"{'ok  ' if condition else 'FAIL'} {name}{'' if condition else f': {detail}'}")

    def counts(self) -> tuple[int, int]:
        return self.passed, self.failed


def tool(folder: Path, *argv: str) -> tuple[int, str, str]:
    """Runs the command as if typed in `folder`."""
    before, out, err = Path.cwd(), io.StringIO(), io.StringIO()
    os.chdir(folder)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = simplify_cli.cmd_simplify(list(argv))
    finally:
        os.chdir(before)
    return code, out.getvalue(), err.getvalue()
