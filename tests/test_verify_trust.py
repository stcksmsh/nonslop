"""A branch cannot pass `nonslop slice verify` by switching off or hiding what verify checks, and a
review verdict names the commit it judged. Run: python3 tests/test_verify_trust.py"""
import contextlib
import importlib
import io
import subprocess
import sys
from pathlib import Path

from harness import ROOT, run

sys.path.insert(0, str(ROOT / "scripts"))
import slices

BIN = ROOT / "cli" / "nonslop"
PY = sys.executable
passed = failed = 0

CONFIG = f"[slice]\nmax_in_flight = 9\n[commands]\ntest = '{PY} -c pass'\n[verify]\nrun = ['test']\n"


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


def nonslop(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([PY, str(BIN), *args], cwd=repo, capture_output=True, text=True, check=False)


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
    slop_stop.SLOP = crash
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        code = slop_stop.check({"cwd": str(tree), "session_id": ""}, False, {}, repo, [])
    check("slop-stop blocks when slopstop crashes, and names the crash",
          code == 2 and "slopstop crashed (exit 1): RuntimeError: boom" in err.getvalue(), (code, err.getvalue()))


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
    no_record(work)


if __name__ == "__main__":
    sys.exit(run("test-verify-trust-", body, lambda: (passed, failed)))
