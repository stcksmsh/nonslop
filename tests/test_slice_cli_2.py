"""Slice commands across a re-dispatch and under load: `slice new --force` keeps the review history,
`slice verify` waits on the machine gate and fails cleanly on a mistyped config table, and the
builder's hand-back check passes an owner-approved gate change. Run: python3 tests/test_slice_cli_2.py
"""
import contextlib
import importlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

from harness import ROOT, run

sys.path.insert(0, str(ROOT / "scripts"))
slices = importlib.import_module("slices")
slice_cli = importlib.import_module("slice_cli")
gate = importlib.import_module("gate")

BIN = ROOT / "cli" / "nonslop"
PY = sys.executable
CONFIG = f"[slice]\nmax_in_flight = 9\n[commands]\ntest = '{PY} -c pass'\n[verify]\nrun = ['test']\n"
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:800]}")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def cli(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([PY, str(BIN), *args], cwd=repo, capture_output=True, text=True, check=False)


def make_repo(work: Path, config: str = CONFIG) -> Path:
    origin, repo = work / "origin.git", work / "repo"
    work.mkdir(parents=True)
    git(work, "init", "-q", "--bare", "-b", "main", str(origin))
    git(work, "clone", "-q", str(origin), str(repo))
    files = {".gitignore": ".claude/\n", ".nonslop.toml": config, "src/app.py": "def app():\n    return 1\n",
             ".github/workflows/ci.yml": "on: push\n"}
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    git(repo, "add", *files)
    git(repo, "commit", "-qm", "base")
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "remote", "set-head", "origin", "main")
    return repo


def brief(repo: Path, slug: str, scope: str, gate_files: str = "") -> Path:
    path = repo / ".claude" / "briefs" / f"{slug}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {slug}\n\n## Task\nt\n\n## Branch\nclaude/{slug}\n\n## Scope\nIn: {scope}\n\n"
                    + (f"## Gate files\n{gate_files}\n\n" if gate_files else "")
                    + f"## Done means\n1. src/{slug}.py prints {slug} when run with python3\n", encoding="utf-8")
    return path


def worktree(repo: Path, slug: str) -> Path:
    tree = repo / ".claude" / "worktrees" / slug
    git(repo, "worktree", "add", "-q", "-b", f"claude/{slug}", str(tree), "origin/main")
    return tree


def commit(tree: Path, path: str, text: str, push: bool = True) -> str:
    (tree / path).parent.mkdir(parents=True, exist_ok=True)
    (tree / path).write_text(text, encoding="utf-8")
    git(tree, "add", path)
    git(tree, "commit", "-qm", f"change {path}")
    if push:
        git(tree, "push", "-q", "-u", "origin", "HEAD")
    return git(tree, "rev-parse", "HEAD")


def test_redispatch_keeps_reviews(work: Path) -> None:
    repo = make_repo(work)
    first = cli(repo, "slice", "new", str(brief(repo, "re", "src/re.py")))
    check("slice new: the first dispatch is recorded", first.returncode == 0, first.stdout + first.stderr)
    tree = worktree(repo, "re")
    for n in (1, 2):
        sha = commit(tree, "src/re.py", f"print({n})\n")
        cli(repo, "slice", "review", "claude/re", "must-fix", "--sha", sha)
    config = slice_cli.load_config(repo)[0]
    slices.touch(config, repo, "claude/re", verify={"sha": sha, "ok": False, "failures": ["x"], "notes": []})
    again = cli(repo, "slice", "new", str(brief(repo, "re", "src/re.py src/re_helper.py")), "--force")
    record = slices.load(config, repo, "claude/re")
    check("slice new --force on the open record: one line says the reviews were kept",
          again.returncode == 0 and "kept 2 review(s) (2 must-fix round(s))" in again.stdout, again.stdout + again.stderr)
    check("slice new --force: must-fix count, verify and dispatch count kept, scope replaced",
          slices.must_fix_rounds(record) == 2 and record.get("verify", {}).get("sha") == sha
          and record.get("dispatches") == 2 and record.get("scope_in") == ["src/re.py", "src/re_helper.py"], record)
    sha = commit(tree, "src/re.py", "print(3)\n")
    third = cli(repo, "slice", "review", "claude/re", "must-fix", "--sha", sha)
    check("a third must-fix after the re-dispatch escalates", "ESCALATE" in third.stdout, third.stdout + third.stderr)

    fresh = cli(repo, "slice", "new", str(brief(repo, "other", "src/other.py")), "--force")
    check("slice new --force with no record for the branch: a fresh record, no kept-reviews line",
          fresh.returncode == 0 and "kept" not in fresh.stdout
          and slices.load(config, repo, "claude/other").get("reviews") == [], fresh.stdout)


def verify_in_process(repo: Path, branch: str) -> tuple[int, str]:
    out, cwd = io.StringIO(), Path.cwd()
    try:
        os.chdir(repo)
        with contextlib.redirect_stdout(out):
            code = slice_cli.cmd_verify([branch])
    finally:
        os.chdir(cwd)
    return code, out.getvalue()


def test_verify_waits_on_gate(work: Path) -> None:
    repo = make_repo(work)
    cli(repo, "slice", "new", str(brief(repo, "busy", "src/busy.py")))
    commit(worktree(repo, "busy"), "src/busy.py", "print(1)\n")
    codes: list[int] = []

    def fake_evaluate(_path: Path) -> int:
        code = codes.pop(0) if codes else 1
        print("memory  ok    MemAvailable 9.0 GB (need >= 8 GB)" if code == 0 else
              "memory  FAIL  MemAvailable 1.0 GB (need >= 8 GB)")
        return code

    real = gate.evaluate, slice_cli.GATE_INTERVAL_S, slice_cli.GATE_TIMEOUT_S
    try:
        gate.evaluate, slice_cli.GATE_INTERVAL_S, slice_cli.GATE_TIMEOUT_S = fake_evaluate, 0.01, 5
        codes[:] = [1, 1, 0]
        code, out = verify_in_process(repo, "claude/busy")
        check("verify waits on a failing machine gate, says so once, then runs the gates",
              code == 0 and not codes and out.count("waiting for the machine gate") == 1
              and "MemAvailable 1.0 GB" in out and "ok  claude/busy verified" in out, out)
        slice_cli.GATE_TIMEOUT_S = 0.05
        code, out = verify_in_process(repo, "claude/busy")
        check("verify fails with the gate's message when the gate never passes",
              code == 1 and "FAIL machine gate: memory  FAIL  MemAvailable 1.0 GB (need >= 8 GB)" in out, out)
    finally:
        gate.evaluate, slice_cli.GATE_INTERVAL_S, slice_cli.GATE_TIMEOUT_S = real


def test_verify_bad_table(work: Path) -> None:
    for table in ("verify", "done"):
        repo = make_repo(work / table)
        cli(repo, "slice", "new", str(brief(repo, "bad", "src/bad.py")))
        tree = worktree(repo, "bad")
        commit(tree, "src/bad.py", "print(1)\n")
        # The default branch's config judges the branch: make that one mistyped.
        (repo / ".nonslop.toml").write_text(f"{table} = 5\n" + CONFIG.split("[verify]")[0], encoding="utf-8")
        git(repo, "commit", "-qam", "mistype")
        git(repo, "push", "-q", "origin", "main")
        git(tree, "pull", "-q", "--no-rebase", "origin", "main")
        git(tree, "push", "-q", "origin", "HEAD")
        result = cli(repo, "slice", "verify", "claude/bad")
        check(f"`[{table}] = 5`: slice verify fails with config_error's message, no traceback",
              result.returncode == 1 and f"FAIL .nonslop.toml: [{table}] must be a table" in result.stdout
              and "Traceback" not in result.stderr, result.stdout + result.stderr)


def test_handback_approved_gate(work: Path) -> None:
    repo = make_repo(work)
    cli(repo, "slice", "new", str(brief(repo, "gates", "src/gates.py .nonslop.toml .github/workflows/ci.yml",
                                        gate_files=".nonslop.toml")))
    config = slice_cli.load_config(repo)[0]
    check("the record holds the brief's gate files",
          slices.load(config, repo, "claude/gates").get("gate_files") == [".nonslop.toml"])
    tree = worktree(repo, "gates")
    commit(tree, ".nonslop.toml", CONFIG + "# approved\n", push=False)

    def stop(session: str) -> subprocess.CompletedProcess:
        payload = {"cwd": str(tree), "session_id": session, "hook_event_name": "SubagentStop", "agent_id": session,
                   "stop_hook_active": False, "last_assistant_message": "DONE 1 abc"}
        return subprocess.run([PY, str(ROOT / "scripts" / "slop_stop.py")], input=json.dumps(payload),
                              capture_output=True, text=True, check=False, env={**os.environ, "SLOP_ALL": "0"})

    result = stop("g1")
    check("hand-back with only an approved gate change: exit 0 with the note",
          result.returncode == 0 and "owner-approved gate change: .nonslop.toml" in result.stdout,
          (result.returncode, result.stdout, result.stderr))
    commit(tree, ".github/workflows/ci.yml", "on: [push, pull_request]\n", push=False)
    result = stop("g2")
    check("hand-back that also changes an unapproved gate path still blocks on it",
          result.returncode == 2 and ".github/workflows/ci.yml" in result.stderr, (result.returncode, result.stderr))


def body(work: Path) -> None:
    test_redispatch_keeps_reviews(work / "redispatch")
    test_verify_waits_on_gate(work / "gate")
    test_verify_bad_table(work / "table")
    test_handback_approved_gate(work / "handback")


def main() -> int:
    return run("slice-cli-2-", body, lambda: (passed, failed))


if __name__ == "__main__":
    sys.exit(main())
