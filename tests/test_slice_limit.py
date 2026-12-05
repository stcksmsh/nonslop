"""Checks the [slice] max_in_flight limit of `nonslop slice new`. Run: python3 tests/test_slice_limit.py"""
import subprocess
import sys
from pathlib import Path

from harness import ROOT, run

BIN = ROOT / "bin" / "nonslop"
PY = sys.executable
passed = failed = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{detail}")


def make_repo(work: Path, name: str, toml: str) -> Path:
    repo = work / name
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".nonslop.toml").write_text(toml, encoding="utf-8")
    (repo / ".gitignore").write_text(".claude/\n", encoding="utf-8")
    subprocess.run(["git", "add", ".nonslop.toml", ".gitignore"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"], cwd=repo, check=True)
    return repo


def brief(repo: Path, slug: str) -> Path:
    path = repo / f"{slug}.md"
    path.write_text(f"# {slug}\n\n## Task\nDo {slug}.\n\n## Branch\nclaude/{slug}\n\n## Scope\nIn: src/{slug}.py\n\n"
                    f"## Done means\n1. src/{slug}.py prints {slug} when run with python3\n", encoding="utf-8")
    return path


def nonslop(repo: Path, *args: object) -> subprocess.CompletedProcess:
    return subprocess.run([PY, str(BIN), *map(str, args)], cwd=repo, capture_output=True, text=True, check=False)


def new(repo: Path, slug: str, *flags: str) -> subprocess.CompletedProcess:
    return nonslop(repo, "slice", "new", brief(repo, slug), *flags)


def body(work: Path) -> None:
    one = make_repo(work, "one", "[slice]\nmax_in_flight = 1\n")
    result = new(one, "a")
    check("limit 1: first slice accepted", result.returncode == 0, result.stdout + result.stderr)
    result = new(one, "b")
    check("limit 1: second slice refused, names the open one",
          result.returncode != 0 and "claude/a" in result.stdout and "max_in_flight" in result.stdout,
          result.stdout + result.stderr)
    result = new(one, "b", "--force")
    check("limit 1: --force does not pass the limit, and the refusal says why",
          result.returncode != 0 and "limit is 1: claude/a" in result.stdout and "max_in_flight" in result.stdout
          and "--force does not pass" in result.stdout, result.stdout + result.stderr)
    check("limit 1: refused slice left no record", nonslop(one, "slice", "show", "claude/b").returncode != 0
          or "open" not in nonslop(one, "slice", "show", "claude/b").stdout)
    result = new(one, "a", "--force")
    check("limit 1: re-registering the open branch passes", result.returncode == 0, result.stdout + result.stderr)
    nonslop(one, "slice", "close", "claude/a", "merged")
    result = new(one, "b")
    check("limit 1: after close merged a new slice is accepted", result.returncode == 0, result.stdout + result.stderr)

    none = make_repo(work, "none", "")
    results = [new(none, slug) for slug in ("a", "b", "c")]
    check("no [slice] section: two accepted, third refused",
          [r.returncode == 0 for r in results] == [True, True, False], "\n".join(r.stdout for r in results))

    zero = make_repo(work, "zero", "[slice]\nmax_in_flight = 0\n")
    results = [new(zero, slug) for slug in ("a", "b", "c")]
    errors = sum(r.stdout.count("max_in_flight must be") for r in results[2:])
    check("max_in_flight = 0: limit 2, one config error on the refusing call",
          [r.returncode == 0 for r in results] == [True, True, False] and errors == 1,
          "\n".join(r.stdout for r in results))

    scalar = make_repo(work, "scalar", "slice = 3\n")
    result = new(scalar, "a")
    check("[slice] not a table: one error line, slice accepted",
          result.returncode == 0 and result.stdout.count("max_in_flight must be") == 1, result.stdout + result.stderr)

    word = make_repo(work, "word", '[slice]\nmax_in_flight = "two"\n')
    result = new(word, "a")
    check("max_in_flight = \"two\": one error line, slice accepted",
          result.returncode == 0 and result.stdout.count("max_in_flight must be") == 1, result.stdout)


if __name__ == "__main__":
    sys.exit(run("test-slice-limit-", body, lambda: (passed, failed)))
