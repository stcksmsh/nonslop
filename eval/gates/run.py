"""Apply each patch of a directory in a disposable worktree, run the tests, and report caught or missed.

Run from anywhere in the repository:
    python3 run.py <directory of patches> [--rev origin/main] [--jobs 3] [--only 03,07] [--out result.json]
    python3 run.py --selfcheck [--rev origin/main] [--jobs 3]

A patch that does not apply to --rev stops the run before any test, with exit code 1. The unmodified code
runs first; a test file that fails or times out there is named and skipped for every patch, so it never counts
as a catch. A file that fails on the patched code is run once more, and it counts only when a check that
failed the first time fails again (see same_check). The likeliest test files run first and the first catch
stops. A patch no file caught is "missed", or "flaky" when a failure did not repeat, or "unfinished" when a
file was stopped at its time limit. With --out, the file records the commit, and patches already in it are
skipped, so a run stopped with Ctrl-C (SIGINT) can be resumed against that commit and no other.
"""
import argparse
import difflib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue

SELFTEST = "slop selftest"
LIKELY = {
    "guard.py": ["test_hooks_guard", "test_guard_push", "test_guard_writes", "test_guard_stdin", "test_hooks",
                 "test_pr_base", "test_attribution", "test_scratch"],
    "shellcmd.py": [SELFTEST, "test_shell_reader", "test_guard_push", "test_guard_writes", "test_hooks_guard",
                    "test_hooks", "test_guard_stdin"],
    "slop.py": [SELFTEST, "test_guard_writes", "test_hooks", "test_slop_markers", "test_plain_slop"],
    "slices.py": ["test_slice_cli_2", "test_slice_paths", "test_review_carries", "test_clean", "test_slices_lock",
                  "test_cli_gates", "test_pr_base", "test_verify_robust", "test_hooks"],
    "slice_cli.py": ["test_slice_cli_2", "test_verify_robust", "test_verify_trust", "test_clean", "test_cli_gates",
                     "test_pr_base", "test_slices_lock"],
    "done_check.py": ["test_done_check", "test_stop_hooks", "test_plain_finish", "test_done_check_host",
                      "test_cli_gates", "test_hooks", "test_hooks_handback"],
    "slop_stop.py": ["test_stop_hooks", "test_plain_slop", "test_hooks", "test_hooks_handback"],
    "gates.py": ["test_gate", "test_cli_gates", "test_verify_robust", "test_done_check", "test_plain_finish",
                 "test_hooks"],
}
LIMIT = 1500
LAST = ["test_selftest_hermetic", "test_hooks_chains", "test_hooks_chain_limits"]
FAILED = re.compile(r"^\s*(?:FAIL|FAILED|ERROR)\b|^\w*(?:Error|Exception)\b")
SAY = threading.Lock()
# Each test file runs in its own session, so that a time limit or an interrupt stops its grandchildren too. A
# grandchild that started a session of its own is found by the file's temp folders in its environment.
LIVE: dict[subprocess.Popen, tuple[str, str]] = {}
LIVE_LOCK = threading.RLock()  # the signal handler may interrupt a holder in its own thread
STOPPED = threading.Event()


class Stopped(Exception):
    """The run was interrupted; nothing may start or judge another test."""


def git(*args: str, cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    # In its own session, so that Ctrl-C does not reach git: a worktree add or remove always runs to its end.
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=check,
                          start_new_session=True)


def kill(proc: subprocess.Popen, folders: tuple[str, str]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    for environ in Path("/proc").glob("[0-9]*/environ"):  # Linux only
        try:
            if any(folder.encode() in environ.read_bytes() for folder in folders):
                os.kill(int(environ.parent.name), signal.SIGKILL)
        except OSError:  # it ended meanwhile, or is another user's
            pass


def stop(*_: object) -> None:
    """The SIGINT handler. It raises nothing, so no clean-up is ever cut short, whenever and however often."""
    with LIVE_LOCK:
        STOPPED.set()
        for proc, folders in LIVE.items():
            kill(proc, folders)


def run_test(tree: Path, name: str) -> tuple[bool, list[str], str]:
    """(passed, failure lines, whole output) of one test file, or of the slop selftest. TimeoutExpired at LIMIT."""
    scratch_root = tree / ".claude" / "tmp"
    scratch_root.mkdir(parents=True, exist_ok=True)
    scratch, temp = tempfile.mkdtemp(dir=scratch_root), tempfile.mkdtemp(prefix="mutant-")
    # The CLI's file has no suffix, and its name is the plugin's.
    command = [sys.executable, "plugin/cli/nonslop", "slop", "selftest"] if name == SELFTEST else \
        [sys.executable, f"tests/{name}.py"]
    env = {**os.environ, "NONSLOP_TEST_SCRATCH": scratch, "TMPDIR": temp}
    try:
        with LIVE_LOCK:
            if STOPPED.is_set():
                raise Stopped
            proc = subprocess.Popen(command, cwd=tree, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, errors="replace", start_new_session=True)
            LIVE[proc] = (scratch, temp)
        try:
            out, err = proc.communicate(timeout=LIMIT)
        finally:
            kill(proc, (scratch, temp))
            proc.wait()
            with LIVE_LOCK:
                LIVE.pop(proc, None)
        if STOPPED.is_set():  # a killed test is not a failed test
            raise Stopped
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
        shutil.rmtree(temp, ignore_errors=True)
    output = out + err
    lines = [line.strip() for line in output.splitlines() if FAILED.search(line)]
    return proc.returncode == 0, lines, output


def order(tree: Path, touched: list[str]) -> list[str]:
    names = sorted(path.stem for path in (tree / "tests").glob("test_*.py"))
    first = [name for path in touched for name in LIKELY.get(Path(path).name, [])]
    rest = [n for n in [SELFTEST, *names] if n not in first and n not in LAST]
    return [n for n in dict.fromkeys([*first, *rest, *LAST]) if n == SELFTEST or n in names]


def failures(tree: Path, name: str) -> list[str] | None:
    """What a test file that passes on the unmodified code reports now; None when it still passes."""
    ok, lines, output = run_test(tree, name)
    if ok:
        return None
    return lines or output.strip().splitlines()[-3:] or ["non-zero exit"]


def same_check(line: str) -> str:
    """A failure line without what changes between two runs: paths, commit ids and numbers. The tests print a
    check's name and its detail on one line with nothing to tell them apart, so the rest is compared whole."""
    return re.sub(r"\S*/\S*|\b[0-9a-f]{7,40}\b|\d+", "_", line)


def judge(tree: Path, patch: Path, broken: list[str]) -> dict:
    text = patch.read_text(encoding="utf-8")
    touched = re.findall(r"^\+\+\+ b/(\S+)", text, re.MULTILINE)
    originals = {path: (tree / path).read_bytes() for path in touched}
    flaky, unfinished = [], []
    try:
        if text.strip():
            git("apply", str(patch), cwd=tree)
        for name in order(tree, touched):
            if name in broken:
                continue
            try:
                if (first := failures(tree, name)) is None:
                    continue
                seen = {same_check(line) for line in first}
                lines = [line for line in failures(tree, name) or [] if same_check(line) in seen]
                if not lines:
                    flaky.append(name)
                    continue
            except subprocess.TimeoutExpired:
                unfinished.append(name)
                continue
            return {"result": "caught", "by": name, "failures": lines[:4], "count": len(lines), "flaky": flaky,
                    "unfinished": unfinished}
        result = "unfinished" if unfinished else "flaky" if flaky else "missed"
        return {"result": result, "flaky": flaky, "unfinished": unfinished}
    finally:
        for path, data in originals.items():
            (tree / path).write_bytes(data)


def does_not_apply(tree: Path, patches: list[Path]) -> list[str]:
    """The patches git cannot apply to the tree as it is. An empty patch changes nothing and always applies."""
    return [patch.name for patch in patches if patch.read_text(encoding="utf-8").strip()
            and git("apply", "--check", str(patch), cwd=tree, check=False).returncode]


def baseline(trees: Queue, pool: ThreadPoolExecutor, names: list[str], saved: Path | None) -> list[str]:
    """The test files that fail or time out on the unmodified code."""
    if saved and saved.exists():
        return json.loads(saved.read_text(encoding="utf-8"))

    def passes(name: str) -> bool:
        tree = trees.get()
        try:
            return run_test(tree, name)[0]
        except subprocess.TimeoutExpired:
            return False
        finally:
            trees.put(tree)

    broken = [name for name, ok in zip(names, pool.map(passes, names), strict=True) if not ok]
    if saved:
        saved.write_text(json.dumps(broken, indent=1), encoding="utf-8")
    return broken


def patch_of(path: str, old: list[str], new: list[str]) -> str:
    return "".join(difflib.unified_diff(old, new, f"a/{path}", f"b/{path}"))


def selfcheck(args: argparse.Namespace) -> int:
    """Runs known cases through this process, so that one Ctrl-C reaches everything, and compares."""
    guard = "plugin/scripts/guard.py"
    code = git("show", f"{args.rev}:{guard}", cwd=Path.cwd()).stdout.splitlines(keepends=True)
    absent = [f"a line that is not in the file {i}\n" for i in range(3)]
    with tempfile.TemporaryDirectory(prefix="mutant-selfcheck-") as temp:
        good, bad, fickle = Path(temp, "good"), Path(temp, "bad"), Path(temp, "fickle")
        for directory in (good, bad, fickle / "tests"):
            directory.mkdir(parents=True)
        (good / "01-empty.patch").write_text("", encoding="utf-8")
        (good / "02-syntax-error.patch").write_text(patch_of(guard, code, [*code, "def (\n"]), encoding="utf-8")
        (bad / "03-absent-line.patch").write_text(patch_of(guard, absent, absent[:2]), encoding="utf-8")
        # A stand-in tree whose one test file fails one check on its first run and another on its second, and
        # leaves a process in a session of its own behind.
        (fickle / "tests" / "test_fickle.py").write_text(
            "import pathlib, subprocess, sys\nran = pathlib.Path('ran')\n"
            "left = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True,\n"
            "                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            "pathlib.Path('left').write_text(str(left.pid))\n"
            "print('FAIL the second check' if ran.exists() else 'FAIL the first check')\n"
            "ran.touch()\nsys.exit(1)\n", encoding="utf-8")

        def against(directory: Path, out: Path | None = None) -> int:
            return run(argparse.Namespace(**{**vars(args), "directory": directory, "only": "", "out": out}))

        refused = against(bad)
        print(f"03-absent-line: exit code {refused}", flush=True)
        try:
            flaky = judge(fickle, good / "01-empty.patch", [SELFTEST])["result"]
        except Stopped:
            return 130
        print(f"a different check on the repeat: {flaky}", flush=True)
        stray = Path("/proc", (fickle / "left").read_text(), "cmdline")
        time.sleep(0.2)
        gone = not stray.exists() or not stray.read_bytes()  # a killed process nobody reaped has no command
        print(f"a test's process in its own session: {'killed' if gone else 'ALIVE'}", flush=True)
        out = Path(temp, "out.json")
        out.write_text(json.dumps({"commit": "0" * 40}), encoding="utf-8")
        resumed = against(good, out)
        print(f"resume of another commit's results: exit code {resumed}", flush=True)
        out.unlink()
        ran = against(good, out)
        if STOPPED.is_set():
            return 130
        found = {name: result["result"] for name, result in json.loads(out.read_text(encoding="utf-8")).items()
                 if name != "commit"} if ran == 0 else {}
    ok = (refused, flaky, resumed, gone) == (1, "flaky", 1, True) and found == {"01-empty": "missed", "02-syntax-error": "caught"}
    print(f"selfcheck {'passed' if ok else 'FAILED'}: {found}, exit code for the absent line {refused}, "
          f"different check {flaky}, exit code for the other commit {resumed}")
    return 0 if ok else 1


def run(args: argparse.Namespace) -> int:
    """Judges the patches of one directory, and leaves no worktree behind, also when interrupted."""
    patches = sorted(args.directory.resolve().glob("*.patch"))
    if args.only:
        patches = [p for p in patches if p.name.split("-")[0] in args.only.split(",")]
    if not patches:
        print("no patches to run")
        return 2
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=Path.cwd()).stdout
    top = Path(common.strip()).parent
    commit = git("rev-parse", f"{args.rev}^{{commit}}", cwd=top).stdout.strip()
    print("commit:", commit, flush=True)
    results: dict = {"commit": commit}
    if args.out and args.out.exists():
        results = json.loads(args.out.read_text(encoding="utf-8"))
        if results.get("commit") != commit:
            print(f"refused: {args.out} holds results for commit {results.get('commit', '(not recorded)')}, not "
                  f"{commit}. Pass that commit as --rev, or another --out file.")
            return 1
    trees: Queue[Path] = Queue()
    made: list[Path] = []

    def add_tree() -> Path:
        tree = top / ".claude" / "worktrees" / f"mutants-run-{os.getpid()}-{len(made)}"
        made.append(tree)  # before the add, so that an interrupt during it still removes the tree
        git("worktree", "add", "-q", "--detach", str(tree), commit, cwd=top)
        trees.put(tree)
        return tree

    def one(patch: Path, broken: list[str]) -> None:
        tree = trees.get()
        try:
            found = judge(tree, patch, broken)
        finally:
            trees.put(tree)
        with SAY:
            results[patch.stem] = found
            print(f"{found['result']:10} {patch.stem}" + (f"  by {found['by']}" if "by" in found else "")
                  + "".join(f"  ({k}: {', '.join(found[k])})" for k in ("flaky", "unfinished") if found[k]),
                  flush=True)
            if args.out:
                args.out.write_text(json.dumps(results, indent=1, sort_keys=True) + "\n", encoding="utf-8")

    try:
        if refused := does_not_apply(add_tree(), patches):
            print("\n".join(f"does not apply: {name}" for name in refused))
            return 1
        patches = [p for p in patches if p.stem not in results]
        while patches and len(made) < args.jobs and not STOPPED.is_set():
            add_tree()
        if patches:
            with ThreadPoolExecutor(len(made)) as pool:
                broken = baseline(trees, pool, order(made[0], []), args.baseline)
                print("fails unmodified:", ", ".join(broken) or "nothing", flush=True)
                list(pool.map(one, patches, [broken] * len(patches)))
    except Stopped:
        pass
    finally:
        for tree in made:  # the runner's own disposable trees: forced, and also one that was never finished
            git("worktree", "remove", "--force", "--force", str(tree), cwd=top, check=False)
            shutil.rmtree(tree, ignore_errors=True)
    if STOPPED.is_set():
        print("interrupted", flush=True)
        return 130
    total = Counter(found["result"] for name, found in results.items() if name != "commit")
    print(", ".join(f"{total[kind]} {kind}" for kind in ("caught", "missed", "flaky", "unfinished")))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directory", type=Path, nargs="?")
    parser.add_argument("--rev", default="origin/main")
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--only", default="", help="comma-separated patch numbers")
    parser.add_argument("--out", type=Path, help="write the results as JSON here after every patch")
    parser.add_argument("--baseline", type=Path, help="reuse the unmodified code's results from this file, or write them")
    parser.add_argument("--selfcheck", action="store_true", help="show that the runner judges known cases")
    args = parser.parse_args()
    signal.signal(signal.SIGINT, stop)  # also undoes the ignored SIGINT of a background shell
    if args.selfcheck:
        return selfcheck(args)
    if args.directory is None:
        parser.error("a directory of patches is required")
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
