"""Run test_hooks.test_guard as its own file so run_all.py can run it in parallel.

The cases live in test_hooks.py; this file only gives them their own process.
"""
import sys
from pathlib import Path

import test_hooks as t
from harness import run
from test_hooks import make_repo, test_guard


def run_tests(work: Path):
    test_guard(make_repo(work))


def main():
    return run("test-hooks-guard-", run_tests, lambda: (t.passed, t.failed))


if __name__ == "__main__":
    sys.exit(main())
