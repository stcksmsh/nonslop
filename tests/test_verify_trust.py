"""A branch cannot pass `nonslop slice verify` by switching off or hiding what verify checks, and a
review verdict names the commit it judged. Run: python3 tests/test_verify_trust.py"""
import contextlib
import importlib
import io
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
import slices

BIN = PLUGIN / "cli" / "nonslop"
PY = sys.executable
passed = failed = 0

CONFIG = f"[slice]\nmax_in_flight = 9\n[commands]\ntest = '{PY} -c pass'\n[verify]\nrun = ['test']\n[commits]\ncheck = false\n"


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{detail}")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


# `slice verify` first waits on this host's machine gate (memory, load, power, disk), which a container
# or a busy CI runner fails for up to half an hour. These tests judge verify, not the host, so the CLI
# runs with the gate's evaluate passing; test_slice_cli_2 covers the wait itself.
OPEN_GATE = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); import gate; gate.evaluate = lambda path: 0; "
             "sys.argv = sys.argv[2:]; runpy.run_path(sys.argv[0], run_name='__main__')")


def nonslop(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([PY, "-c", OPEN_GATE, str(PLUGIN / "scripts"), str(BIN), *args], cwd=repo,
                          capture_output=True, text=True, check=False)


def make_repo(work: Path, name: str, config: str | None) -> Path:
    """A clone of a bare origin whose main holds `config` as .nonslop.toml (None: main is not wired yet)."""
    origin = work / f"{name}.git"
    git(work, "init", "-q", "--bare", "-b", "main", str(origin))
    repo = work / name
    git(work, "clone", "-q", str(origin), str(repo))
    files = {".gitignore": ".claude/\n", "src/app.py": "def app():\n    return 1\n",
             "tests/test_m.py": "from src.app import app\n\n\ndef test_m():\n    assert app() == 1\n",
             ".github/workflows/ci.yml": "on: push\n"}
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    git(repo, "add", *files)
    if config is not None:
        (repo / ".nonslop.toml").write_text(config, encoding="utf-8")
        git(repo, "add", ".nonslop.toml")
    git(repo, "commit", "-qm", "base")
    git(repo, "push", "-q", "-u", "origin", "main")
    if config is None:  # the coordinator's checkout is wired; the default branch is not, yet
        (repo / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    return repo


def branch(repo: Path, slug: str, scope: str | None, change) -> Path:
    """Register a slice (unless scope is None), apply `change` in its worktree, commit and push it."""
    if scope is not None:
        brief = repo / ".claude" / "briefs" / f"{slug}.md"
        brief.parent.mkdir(parents=True, exist_ok=True)
        brief.write_text(f"# {slug}\n\n## Task\nt\n\n## Branch\nclaude/{slug}\n\n## Scope\nIn: {scope}\n\n"
                         f"## Done means\n1. src/{slug}.py prints {slug} when run with python3\n", encoding="utf-8")
        result = nonslop(repo, "slice", "new", str(brief), "--force")
        assert result.returncode == 0, result.stdout + result.stderr
    tree = repo / ".claude" / "worktrees" / slug
    git(repo, "worktree", "add", "-q", "-b", f"claude/{slug}", str(tree), "origin/main")
    change(tree)
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", slug)
    git(tree, "push", "-q", "-u", "origin", f"claude/{slug}")
    return tree


def head_config_switches_checks_off(work: Path) -> None:
    repo = make_repo(work, "own", CONFIG)

    def change(tree: Path) -> None:
        (tree / ".nonslop.toml").write_text("[slop]\ndisable = ['*']\n[verify]\nrun = []\n", encoding="utf-8")
        (tree / "tests" / "test_m.py").unlink()

    branch(repo, "own", "src/, tests/, .nonslop.toml", change)
    result = nonslop(repo, "slice", "verify", "claude/own")
    check("a branch config that disables slop checks and empties [verify].run still fails on its findings",
          result.returncode == 1 and "test-deleted" in result.stdout and "gate-tampered" in result.stdout
          and "no gates configured" not in result.stdout, result.stdout + result.stderr)

    wiring = make_repo(work, "wiring", None)
    branch(wiring, "wire", "src/, .nonslop.toml", lambda tree: (tree / ".nonslop.toml").write_text(CONFIG, encoding="utf-8"))
    result = nonslop(wiring, "slice", "verify", "claude/wire")
    check("a default branch without .nonslop.toml verifies with the branch's config, and says so",
          "note: origin/main has no .nonslop.toml: verified with the branch's own config" in result.stdout
          and "no gates configured" not in result.stdout, result.stdout + result.stderr)


def hidden_deletes(work: Path) -> None:
    repo = make_repo(work, "hidden", CONFIG)
    branch(repo, "ci", "src/, .github/", lambda tree: (tree / ".github" / "workflows" / "ci.yml").unlink())
    result = nonslop(repo, "slice", "verify", "claude/ci")
    check("deleting the CI workflow is gate-tampered",
          result.returncode == 1 and ".github/workflows/ci.yml:1  [gate-tampered]" in result.stdout, result.stdout + result.stderr)

    tree = branch(repo, "mv", "tests/m_disabled.txt", lambda t: git(t, "mv", "tests/test_m.py", "tests/m_disabled.txt"))
    result = nonslop(repo, "slice", "verify", "claude/mv")
    check("a test moved to a non-test name is test-deleted",
          result.returncode == 1 and "tests/test_m.py:1  [test-deleted]" in result.stdout, result.stdout + result.stderr)
    check("the old path of a move counts for scope",
          "changed outside the slice's scope: tests/test_m.py" in result.stdout, result.stdout)
    done_check = importlib.import_module("done_check")
    check("done-check sees the old path of a move", "tests/test_m.py" in done_check.changed_files(tree),
          done_check.changed_files(tree))


def review_sha(work: Path) -> None:
    repo = make_repo(work, "review", CONFIG)
    tree = branch(repo, "rev", "src/", lambda t: (t / "src" / "app.py").write_text("def app():\n    return 2\n",
                                                                                   encoding="utf-8"))
    head = git(tree, "rev-parse", "HEAD")
    for args in ((), ("--sha", head[:3])):
        result = nonslop(repo, "slice", "review", "claude/rev", "clean", *args)
        check(f"review {' '.join(args) or 'without --sha'} is a usage error and records nothing",
              result.returncode == 2 and "--sha" in result.stderr and not slices.load({}, repo, "claude/rev").get("reviews"),
              (result.returncode, result.stdout, result.stderr))
    result = nonslop(repo, "slice", "review", "claude/rev", "clean", "--sha", head[:7].upper())
    check("review with 7 hex characters of the head records the verdict",
          result.returncode == 0 and slices.load({}, repo, "claude/rev").get("reviews", [{}])[-1].get("sha") == head,
          result.stdout + result.stderr)


def undecodable(work: Path) -> None:
    repo = make_repo(work, "latin", CONFIG)
    branch(repo, "latin", "src/", lambda t: (t / "src" / "notes.txt").write_bytes(b"caf\xe9\n"))
    result = nonslop(repo, "slice", "verify", "claude/latin")
    check("a Latin-1 byte in a changed file verifies without a traceback",
          result.returncode == 0 and "Traceback" not in result.stdout + result.stderr, result.stdout + result.stderr)

    crash = work / "crash.py"
    crash.write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    tree = repo / ".claude" / "worktrees" / "latin"
    slop_stop = importlib.import_module("slop_stop")
    real_slop, slices.SLOP = slices.SLOP, crash
    try:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = slop_stop.check({"cwd": str(tree), "session_id": "", "agent_id": "b1"}, False, {}, repo, [])
        check("slop-stop blocks when slopstop crashes, and names the crash",
              code == 2 and "slopstop crashed (exit 1): RuntimeError: boom" in err.getvalue(), (code, err.getvalue()))
        out = io.StringIO()
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(out):
            code = slop_stop.check({"cwd": str(tree), "session_id": "", "agent_id": "b1", "stop_hook_active": True},
                                   False, {}, repo, [])
    finally:
        slices.SLOP = real_slop
    check("slop-stop releases a crash that recurs after a block, and names it",
          code == 0 and "systemMessage" in out.getvalue() and "RuntimeError: boom" in out.getvalue(),
          (code, out.getvalue()))


def crash_in_stop(work: Path) -> None:
    """A base ref that does not exist makes the checks fail inside `slop hook stop`."""
    repo = make_repo(work, "nobase", CONFIG + "[slop]\nbase = 'origin/develop'\n")
    tree = branch(repo, "nobase", "src/", lambda t: (t / "src" / "app.py").write_text("def app():\n    return 4\n",
                                                                                      encoding="utf-8"))
    codes, outputs = [], []
    for active in (False, True, True, True, True):
        result = subprocess.run([PY, str(PLUGIN / "tools" / "slopstop" / "slop.py"), "hook", "stop"], cwd=tree,
                                input=f'{{"cwd": "{tree}", "session_id": "s1", "stop_hook_active": {str(active).lower()}}}',
                                capture_output=True, text=True, check=False)
        codes.append(result.returncode)
        outputs.append(result.stdout + result.stderr)
        if result.returncode != 2:
            break
    check("slop hook stop blocks on its own crash first",
          codes[0] == 2 and "slop-crashed" in outputs[0] and "origin/develop" in outputs[0], (codes, outputs))
    check("a crash that recurs is released with a message naming it within stop_retries",
          codes[-1] == 0 and 2 <= len(codes) <= 4 and "systemMessage" in outputs[-1] and "slop-crashed" in outputs[-1],
          (codes, outputs))


def head_config_invalid(work: Path) -> None:
    """The head's .nonslop.toml is not read when the default branch has one."""
    repo = make_repo(work, "badtoml", CONFIG)
    branch(repo, "badtoml", "src/, .nonslop.toml",
           lambda t: (t / ".nonslop.toml").write_text("[slice\nnot toml\n", encoding="utf-8"))
    result = nonslop(repo, "slice", "verify", "claude/badtoml")
    out = result.stdout + result.stderr
    check("verify ignores an unparsable head config when the default branch has one",
          "Traceback" not in out and '"failures": 1' in out and ".nonslop.toml:1  [gate-tampered]" in out,
          out)


def no_record(work: Path) -> None:
    repo = make_repo(work, "norecord", CONFIG)
    branch(repo, "bare", None, lambda t: (t / "src" / "app.py").write_text("def app():\n    return 3\n", encoding="utf-8"))
    result = nonslop(repo, "slice", "verify", "claude/bare")
    check("verify without a slice record fails and writes none",
          result.returncode == 1 and "no slice record: run `nonslop slice new <brief>` first" in result.stderr
          and not slices.load({}, repo, "claude/bare"), result.stdout + result.stderr)


def body(work: Path) -> None:
    head_config_switches_checks_off(work)
    hidden_deletes(work)
    review_sha(work)
    undecodable(work)
    crash_in_stop(work)
    head_config_invalid(work)
    no_record(work)


if __name__ == "__main__":
    sys.exit(run("test-verify-trust-", body, lambda: (passed, failed)))
