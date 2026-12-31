"""Apply each patch of a directory in a disposable worktree, run the tests, and report caught or missed.

Run from anywhere in the repository:
    python3 run.py <directory of patches> [--rev origin/main] [--jobs 3] [--only 03,07] [--out result.json]

The unmodified code runs first; a file that fails there counts as catching a patch only when a check fails
that did not fail before. A catch is repeated once on the patched code, and one that does not repeat is
not counted ("flaky", with the file named), nor is a file stopped at its time limit ("unfinished"). The
likeliest test files run first and the first catch stops. With --out, patches already in that file are skipped.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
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


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


def normal(line: str) -> str:
    """A failure line without what differs between runs: times, temporary names, ids."""
    return re.sub(r"\d+(\.\d+)?|/\S+", "#", line).strip()[:200]


def run_test(tree: Path, name: str) -> tuple[bool, list[str], str]:
    """(passed, failure lines, whole output) of one test file, or of the slop selftest. TimeoutExpired at LIMIT."""
    scratch_root = tree / ".claude" / "tmp"
    scratch_root.mkdir(parents=True, exist_ok=True)
    scratch, temp = tempfile.mkdtemp(dir=scratch_root), tempfile.mkdtemp(prefix="mutant-")
    command = [sys.executable, "plugin/cli/nonslop", "slop", "selftest"] if name == SELFTEST else \
        [sys.executable, f"tests/{name}.py"]
    try:
        done = subprocess.run(command, cwd=tree, capture_output=True, text=True, timeout=LIMIT, errors="replace",
                              env={**os.environ, "NONSLOP_TEST_SCRATCH": scratch, "TMPDIR": temp}, check=False)
        output, ok = done.stdout + done.stderr, done.returncode == 0
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
        shutil.rmtree(temp, ignore_errors=True)
    return ok, [line.strip() for line in output.splitlines() if FAILED.search(line)], output


def order(tree: Path, touched: list[str]) -> list[str]:
    names = sorted(path.stem for path in (tree / "tests").glob("test_*.py"))
    first = [name for path in touched for name in LIKELY.get(Path(path).name, [])]
    rest = [n for n in [SELFTEST, *names] if n not in first and n not in LAST]
    return [n for n in dict.fromkeys([*first, *rest, *LAST]) if n == SELFTEST or n in names]


def new_failures(tree: Path, name: str, before: dict[str, list[str] | None]) -> list[str] | None:
    """The checks that fail now and did not on the unmodified code; None when nothing new fails."""
    ok, lines, output = run_test(tree, name)
    if ok:
        return None
    known = before.get(name)
    if known is None:  # the file passed before
        return lines or output.strip().splitlines()[-3:] or ["non-zero exit"]
    return [line for line in lines if normal(line) not in known] or None


def judge(tree: Path, patch: Path, before: dict[str, list[str] | None]) -> dict:
    touched = re.findall(r"^\+\+\+ b/(\S+)", patch.read_text(encoding="utf-8"), re.MULTILINE)
    originals = {path: (tree / path).read_bytes() for path in touched}
    flaky, unfinished = [], []
    try:
        git("apply", str(patch), cwd=tree)
        for name in order(tree, touched):
            try:
                if new_failures(tree, name, before) is None:
                    continue
                if (lines := new_failures(tree, name, before)) is None:
                    flaky.append(name)
                    continue
            except subprocess.TimeoutExpired:
                unfinished.append(name)
                continue
            return {"result": "caught", "by": name, "failures": lines[:4], "count": len(lines), "flaky": flaky,
                    "unfinished": unfinished}
        return {"result": "missed", "flaky": flaky, "unfinished": unfinished}
    finally:
        for path, data in originals.items():
            (tree / path).write_bytes(data)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directory", type=Path)
    parser.add_argument("--rev", default="origin/main")
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--only", default="", help="comma-separated patch numbers")
    parser.add_argument("--out", type=Path, help="write the results as JSON here after every patch")
    parser.add_argument("--baseline", type=Path, help="reuse the unmodified code's results from this file, or write them")
    args = parser.parse_args()
    patches = sorted(args.directory.resolve().glob("*.patch"))
    if args.only:
        patches = [p for p in patches if p.name.split("-")[0] in args.only.split(",")]
    results: dict[str, dict] = json.loads(args.out.read_text()) if args.out and args.out.exists() else {}
    patches = [p for p in patches if p.stem not in results]
    top = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=Path.cwd()).strip()).parent
    trees: Queue[Path] = Queue()
    made: list[Path] = []
    try:
        for i in range(max(1, args.jobs)):
            tree = top / ".claude" / "worktrees" / f"mutants-run-{os.getpid()}-{i}"
            git("worktree", "add", "-q", "--detach", str(tree), args.rev, cwd=top)
            made.append(tree)
            trees.put(tree)

        def in_a_tree(work, *rest):
            tree = trees.get()
            try:
                return work(tree, *rest)
            finally:
                trees.put(tree)

        with ThreadPoolExecutor(len(made)) as pool:
            names = order(made[0], [])
            saved = args.baseline and args.baseline.exists()
            before: dict[str, list[str] | None] = json.loads(args.baseline.read_text()) if saved else {}
            for name, (ok, lines, _) in () if saved else zip(
                    names, pool.map(lambda n: in_a_tree(run_test, n), names), strict=True):
                before[name] = None if ok else [normal(line) for line in lines]
            if args.baseline and not saved:
                args.baseline.write_text(json.dumps(before, indent=1), encoding="utf-8")
            print("fails unmodified:", ", ".join(n for n in names if before[n] is not None) or "nothing", flush=True)

            def one(patch: Path) -> None:
                found = in_a_tree(judge, patch, before)
                with SAY:
                    results[patch.stem] = found
                    print(f"{found['result']:7} {patch.stem}" + (f"  by {found['by']}" if "by" in found else "")
                          + "".join(f"  ({k}: {', '.join(found[k])})" for k in ("flaky", "unfinished") if found[k]),
                          flush=True)
                    if args.out:
                        args.out.write_text(json.dumps(results, indent=1), encoding="utf-8")

            list(pool.map(one, patches))
    finally:
        for tree in made:  # without --force: a tree that still holds a change is kept and named
            if subprocess.run(["git", "worktree", "remove", str(tree)], cwd=top, check=False).returncode:
                print(f"kept {tree}")
    missed = [name for name, found in results.items() if found["result"] == "missed"]
    print(f"{len(results) - len(missed)} caught, {len(missed)} missed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
