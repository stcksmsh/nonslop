"""Runs every tests/test_*.py as its own script. Run: python3 tests/run_all.py"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    files = sorted((ROOT / "tests").glob("test_*.py"))
    if not files:
        print("run_all: no tests/test_*.py found")
        return 1
    failed = 0
    for file in files:
        ok = subprocess.run([sys.executable, str(file)], cwd=ROOT, check=False).returncode == 0
        print(f"{'pass' if ok else 'FAIL'}  {file.name}", flush=True)
        failed += not ok
    return 1 if failed else 0


sys.exit(main())
