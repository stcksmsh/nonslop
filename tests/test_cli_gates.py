"""Checks `nonslop gates` and tests/run_all.py. Run: python3 tests/test_cli_gates.py [path/to/bin/nonslop]"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "bin" / "nonslop"
PY = sys.executable


def make_repo(work: Path, name: str, toml: str) -> Path:
    repo = work / name
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".nonslop.toml").write_text(toml, encoding="utf-8")
    (repo / ".gitignore").write_text(".claude/\n", encoding="utf-8")
    subprocess.run(["git", "add", ".nonslop.toml", ".gitignore"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"], cwd=repo, check=True)
    return repo


def gates(repo: Path) -> subprocess.CompletedProcess:
    return subprocess.run([PY, str(BIN), "gates"], cwd=repo, capture_output=True, text=True, check=False)


def run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, check=False)


def main() -> None:
    scratch_root = ROOT / ".claude" / "tmp"
    scratch_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=scratch_root, prefix="test-gates-"))
    try:
        ok = f"ok = '{PY} -c pass'\n"
        bad = f"bad = '{PY} -c \"raise SystemExit(3)\"'\n"

        repo = make_repo(work, "pass", f"[commands]\n{ok}[done]\nrun = ['ok']\n")
        result = gates(repo)
        assert result.returncode == 0 and "gates passed" in result.stdout, result.stdout + result.stderr

        repo = make_repo(work, "fail", f"[commands]\n{ok}{bad}[done]\nrun = ['ok', 'bad']\n")
        result = gates(repo)
        assert result.returncode == 1 and "gate 'bad' failed" in result.stdout, result.stdout + result.stderr
        assert "gates passed" not in result.stdout

        repo = make_repo(work, "empty", f"[commands]\n{ok}[done]\nrun = []\n")
        result = gates(repo)
        assert result.returncode == 1 and "no gates configured" in result.stdout, result.stdout + result.stderr
        assert "gates passed" not in result.stdout

        # [verify].run wins: the failing gate is only in [done].run.
        repo = make_repo(work, "verify", f"[commands]\n{ok}{bad}[verify]\nrun = ['ok']\n[done]\nrun = ['bad']\n")
        result = gates(repo)
        assert result.returncode == 0, "[verify].run must be used over [done].run: " + result.stdout
        repo = make_repo(work, "done", f"[commands]\n{ok}{bad}[done]\nrun = ['bad']\n")
        assert gates(repo).returncode == 1, "[done].run must be the fallback"

        # A gate that passed once on this commit still runs again.
        counter = work / "count"
        counter.write_text("", encoding="utf-8")
        bump = work / "bump.py"
        bump.write_text(f"open({str(counter)!r}, 'a').write('x')\n", encoding="utf-8")
        repo = make_repo(work, "again", f"[commands]\nbump = '{PY} {bump}'\n[done]\nrun = ['bump']\n")
        assert gates(repo).returncode == 0 and gates(repo).returncode == 0
        assert counter.read_text(encoding="utf-8") == "xx", "a second call must run the gate again"

        # run_all.py: a failing file does not stop the files after it; no files is a failure.
        fake = work / "fake"
        (fake / "tests").mkdir(parents=True)
        shutil.copy(ROOT / "tests" / "run_all.py", fake / "tests" / "run_all.py")
        runner = [PY, str(fake / "tests" / "run_all.py")]
        assert run(runner).returncode == 1, "no test files must fail"
        (fake / "tests" / "test_a.py").write_text("pass\n", encoding="utf-8")
        (fake / "tests" / "test_b.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
        (fake / "tests" / "test_c.py").write_text(f"open({str(work / 'c-ran')!r}, 'w').close()\n", encoding="utf-8")
        result = run(runner)
        assert result.returncode == 1, result.stdout
        assert "FAIL  test_b.py" in result.stdout and "pass  test_a.py" in result.stdout, result.stdout
        assert (work / "c-ran").exists(), "files after a failing one must still run"
        (fake / "tests" / "test_b.py").write_text("pass\n", encoding="utf-8")
        assert run(runner).returncode == 0

        # Asking for help is not an error; no command or an unknown one still is.
        for ask in (["--help"], ["-h"], ["help"]):
            result = run([PY, str(BIN), *ask])
            assert result.returncode == 0 and "nonslop init" in result.stdout, (ask, result.returncode, result.stdout)
        for wrong in ([], ["bogus"]):
            result = run([PY, str(BIN), *wrong])
            assert result.returncode == 2 and "nonslop init" in result.stdout, (wrong, result.returncode, result.stdout)
    finally:
        shutil.rmtree(work, ignore_errors=True)


main()
