"""What the tests/test_service_*.py files share: counting checks and running a file's tests, each in a folder of its own.

Import it before service_fakes: without the `cryptography` package it says so and ends the run.
"""
import importlib.util
import os
import sys
from pathlib import Path

import harness

passed = failed = 0

if importlib.util.find_spec("cryptography") is None:
    print("SKIPPED: the service needs the `cryptography` package (service/requirements.txt)")
    # On CI a skipped file would pass for a tested one.
    sys.exit(1 if os.environ.get("CI") else 0)


def check(name: str, ok: object, detail: object = "") -> None:
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {name}{f': {detail}' if detail != '' else ''}")


def main(prefix: str, found: dict) -> int:
    """Runs the `test_` functions of a module, or only those whose name holds the first argument."""
    tests = [value for name, value in found.items() if name.startswith("test_") and
             (len(sys.argv) < 2 or sys.argv[1] in name)]

    def body(work: Path) -> None:
        for test in tests:
            folder = work / test.__name__
            folder.mkdir()
            test(folder)
    return harness.run(prefix, body, lambda: (passed, failed))
