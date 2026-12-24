"""Checks the 12-file Scope In limit of `nonslop slice new`. Run: python3 tests/test_slice_size.py"""
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, run

BIN = PLUGIN / "cli" / "nonslop"
passed = failed = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{detail}")


def make_repo(work: Path, name: str, count: int = 14) -> Path:
    repo = work / name
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".nonslop.toml").write_text("", encoding="utf-8")
    (repo / ".gitignore").write_text(".claude/\n", encoding="utf-8")
    (repo / "src").mkdir()
    for i in range(count):
        (repo / "src" / f"f{i:02}.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"], cwd=repo, check=True)
    return repo


def new(repo: Path, slug: str, scope: str, *flags: str) -> subprocess.CompletedProcess:
    path = repo / f"{slug}.md"
    path.write_text(f"# {slug}\n\n## Task\nt\n\n## Branch\nclaude/{slug}\n\n## Scope\nIn: {scope}\n\n"
                    f"## Done means\n1. src/f00.py prints {slug} when run with python3\n", encoding="utf-8")
    return subprocess.run([sys.executable, str(BIN), "slice", "new", str(path), *flags], cwd=repo,
                          capture_output=True, text=True, check=False)


def listed(count: int) -> str:
    return ", ".join(f"src/f{i:02}.py" for i in range(count))


def body(work: Path) -> None:
    result = new(make_repo(work, "a"), "a", listed(12))
    check("12 files allowed", result.returncode == 0, result.stdout + result.stderr)
    result = new(make_repo(work, "b"), "b", listed(13))
    check("13 files refused with count, limit and advice",
          result.returncode != 0 and "covers 13 files" in result.stdout and "limit is 12" in result.stdout
          and "Split it into vertical slices" in result.stdout, result.stdout + result.stderr)
    result = new(make_repo(work, "c"), "c", "src/*.py")
    check("glob counts matched tracked files", result.returncode != 0 and "covers 14 files" in result.stdout, result.stdout)
    result = new(make_repo(work, "d"), "d", "src/*.py, src/f00.py, src/f01.py")
    check("duplicates count once", "covers 14 files" in result.stdout, result.stdout)
    result = new(make_repo(work, "e"), "e", listed(12) + ", src/new.py")
    check("a path that does not exist yet counts as one",
          result.returncode != 0 and "covers 13 files" in result.stdout, result.stdout)
    result = new(make_repo(work, "f"), "f", listed(12) + ", docs/*.md")
    check("a glob matching nothing counts none", result.returncode == 0, result.stdout + result.stderr)
    result = new(make_repo(work, "h"), "h", listed(12) + ", app/[id]/page.tsx")
    check("a route path that does not exist yet counts as one",
          result.returncode != 0 and "covers 13 files" in result.stdout, result.stdout + result.stderr)
    result = new(make_repo(work, "g"), "g", listed(13), "--force")
    check("--force passes 13 files and prints the size note",
          result.returncode == 0 and "note: Scope In covers 13 files" in result.stdout, result.stdout + result.stderr)


if __name__ == "__main__":
    sys.exit(run("test-slice-size-", body, lambda: (passed, failed)))
