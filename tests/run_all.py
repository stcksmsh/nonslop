"""Runs every tests/test_*.py as its own script, several at once. Run: python3 tests/run_all.py

Each file's output is held until that file ends and then printed whole, followed by `pass  <name>` or
`FAIL  <name>`; any failure makes the exit code 1, and the output ends with the failed checks of each
failed file, or the error that stopped it, then one line per file when several failed. Workers default
to the CPU count; NONSLOP_TEST_JOBS sets it, and NONSLOP_TEST_JOBS=1 runs the files one after another.
"""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TIMEOUT = 600
SUMMARY_LINES = 15  # at most this many closing lines for each failed file
# The longest files start first so none is left to run alone at the end; the rest follow in name order.
# test_hooks_chain_limits.py leads because its size-cap case has a 70 s budget and should get a core
# before the others load the machine. A file missing from this list only costs wall time.
SLOW_FIRST = ("test_hooks_chain_limits.py", "test_selftest_hermetic.py", "test_hooks_guard.py",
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


def stop_group(proc: subprocess.Popen) -> tuple[str, str]:
    """Interrupts the file's whole process group so its finally blocks run, then kills it if that is not enough."""
    for signal_number, grace in ((signal.SIGINT, 10), (signal.SIGKILL, None)):
        try:
            os.killpg(proc.pid, signal_number)
        except ProcessLookupError:
            pass
        try:
            return proc.communicate(timeout=grace)
        except subprocess.TimeoutExpired:
            continue
    return "", ""


def error_line(name: str, errors: list[str]) -> str:
    """The line of a file's stderr that says what stopped it. An exception's message can run over several lines,
    so after the file's own traceback it is the line that names the exception, not the last one. A child's traceback
    has no frame in the file, and what the file wrote after it is its own reason."""
    header = max((number for number, line in enumerate(errors) if "Traceback (most recent" in line), default=0)
    frames = [number for number in range(header, len(errors)) if errors[number].startswith("  File ")]
    if any(name in errors[number] for number in frames) and not errors[-1].startswith("run_all: "):
        return next((line for line in errors[frames[-1] + 1:] if not line[0].isspace()), errors[-1])
    return errors[-1]


def summary(name: str, status: int, stdout: str, stderr: str) -> list[str]:
    """What a failed file's closing lines say: its FAIL lines, what it wrote to stderr, and where it stopped when
    it crashed or was stopped, which no FAIL line tells. `status` is its exit status. Every line names the file,
    so any excerpt of the tail says whose it is."""
    found = [line for line in stdout.splitlines() if line.startswith("FAIL ")]
    # an ExceptionGroup's traceback has its frames and its name behind a margin
    errors = [line.removeprefix("  | ") for line in stderr.splitlines() if line.strip()]
    timed_out = bool(errors) and errors[-1].startswith("run_all: ")
    killed = status < 0 and not timed_out
    ending = []
    if killed or timed_out or not found or any("Traceback (most recent" in line for line in errors):
        passed = [rest for line in stdout.splitlines()
                  if line.startswith(("pass ", "ok ")) and (rest := line.partition(" ")[2].strip())]
        ending += [f"last passed check: {rest}" for rest in passed[-1:]]
        ending += [line.strip() for line in errors if line.lstrip().startswith("File ") and name in line][-1:]
    if errors:
        ending.append(error_line(name, errors))
    elif not found and not killed:
        ending += [line for line in stdout.splitlines() if line.strip()][-1:] or ["no output"]
    if killed:
        ending.append(f"killed by signal {-status}")
    room = SUMMARY_LINES - len(ending)
    if len(found) > room:
        found = found[:room - 1] + [f"... and {len(found) - room + 1} more failed checks"]
    return [f"FAIL  {name}: {line.removeprefix('FAIL ').strip()[:200]}" for line in found + ending]


def run_file(file: Path) -> tuple[list[str], str]:
    """Runs one file and prints its output. Returns the lines for the closing summary, none when it passed, and
    the one of them that stands for the file: its first failed check, or else what stopped it."""
    # Each file runs in a session of its own, so a timeout stops its grandchildren too, and with scratch dirs of
    # its own (harness.run and tempfile use them), so what a stopped file leaves behind is removed with them.
    scratch_root = ROOT / ".claude" / "tmp"
    scratch_root.mkdir(parents=True, exist_ok=True)
    scratch = tempfile.mkdtemp(dir=scratch_root, prefix=f"test-run-{file.stem}-")
    temp = tempfile.mkdtemp(prefix=f"nonslop-{file.stem}-")
    env = {**os.environ, "NONSLOP_TEST_SCRATCH": scratch, "TMPDIR": temp}
    try:
        proc = subprocess.Popen([sys.executable, str(file)], cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            stdout, stderr = proc.communicate(timeout=TIMEOUT)
            ok = proc.returncode == 0
        except subprocess.TimeoutExpired:
            stdout, stderr = stop_group(proc)
            ok = False
            stderr = text(stderr) + f"\nrun_all: {file.name} timed out after {TIMEOUT} s\n"
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
        shutil.rmtree(temp, ignore_errors=True)
    output = text(stdout) + text(stderr)
    with PRINT:
        sys.stdout.write(output if not output or output.endswith("\n") else output + "\n")
        print(f"{'pass' if ok else 'FAIL'}  {file.name}", flush=True)
    if ok:
        return [], ""
    lines = summary(file.name, proc.returncode, text(stdout), text(stderr))
    return lines, lines[0 if "\nFAIL " in f"\n{text(stdout)}" else -1]


def main() -> int:
    files = sorted((ROOT / "tests").glob("test_*.py"))
    if not files:
        print("run_all: no tests/test_*.py found")
        return 1
    files.sort(key=lambda file: SLOW_FIRST.index(file.name) if file.name in SLOW_FIRST else len(SLOW_FIRST))
    with ThreadPoolExecutor(max_workers=workers()) as pool:
        failures = [(lines, first) for lines, first in pool.map(run_file, files) if lines]
    for lines, _ in failures:
        print("\n".join(lines))
    # `nonslop gates` shows only the end of long output, so up to 12 failed files are each named once more there.
    if len(failures) > 1:
        print("\n".join(first for _, first in failures))
    return 1 if failures else 0


sys.exit(main())
