"""Runs every tests/test_*.py as its own script, several at once. Run: python3 tests/run_all.py

Each file's output is held until that file ends and then printed whole, followed by `pass  <name>` or
`FAIL  <name>`; any failure makes the exit code 1. Workers default to the CPU count; NONSLOP_TEST_JOBS
sets it, and NONSLOP_TEST_JOBS=1 runs the files one after another.
"""
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TIMEOUT = 600
# The longest files, slowest first as measured on 4 cores, start first so none is left to run alone at
# the end; the rest follow in name order. A file missing from this list only costs wall time.
SLOW_FIRST = ("test_selftest_hermetic.py", "test_hooks_chain_limits.py", "test_hooks_guard.py",
              "test_hooks_handback.py", "test_verify_robust.py", "test_hooks.py", "test_guard_writes.py",
              "test_hooks_chains.py", "test_docs_check.py", "test_guard_push.py", "test_session_start.py",
              "test_slice_cli_2.py", "test_commit_format.py", "test_clean.py")
PRINT = threading.Lock()


def workers() -> int:
    raw = os.environ.get("NONSLOP_TEST_JOBS", "").strip()
    try:
        count = int(raw) if raw else os.cpu_count() or 1
    except ValueError:
        print(f"run_all: NONSLOP_TEST_JOBS={raw!r} is not a number, using 1")
        count = 1
    return max(1, count)


def text(stream: str | bytes | None) -> str:
    return stream.decode(errors="replace") if isinstance(stream, bytes) else stream or ""


def run_file(file: Path) -> bool:
    try:
        result = subprocess.run([sys.executable, str(file)], cwd=ROOT, check=False, capture_output=True,
                                text=True, timeout=TIMEOUT)
        ok, output = result.returncode == 0, result.stdout + result.stderr
    except subprocess.TimeoutExpired as hung:
        ok = False
        output = text(hung.stdout) + text(hung.stderr) + f"\nrun_all: {file.name} timed out after {TIMEOUT} s\n"
    with PRINT:
        sys.stdout.write(output if not output or output.endswith("\n") else output + "\n")
        print(f"{'pass' if ok else 'FAIL'}  {file.name}", flush=True)
    return ok


def main() -> int:
    files = sorted((ROOT / "tests").glob("test_*.py"))
    if not files:
        print("run_all: no tests/test_*.py found")
        return 1
    files.sort(key=lambda file: SLOW_FIRST.index(file.name) if file.name in SLOW_FIRST else len(SLOW_FIRST))
    with ThreadPoolExecutor(max_workers=workers()) as pool:
        results = list(pool.map(run_file, files))
    return 0 if all(results) else 1


sys.exit(main())
