"""Checks the [slice] max_in_flight limit of `nonslop slice new`. Run: python3 tests/test_slice_limit.py"""
import json
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
import slices
from nonslop_config import load_config, state_dir

BIN = PLUGIN / "cli" / "nonslop"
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
    check("no [slice] section: default limit 1, second refused naming max_in_flight",
          [r.returncode == 0 for r in results] == [True, False, False] and "max_in_flight" in results[1].stdout, "\n".join(r.stdout for r in results))

    zero = make_repo(work, "zero", "[slice]\nmax_in_flight = 0\n")
    results = [new(zero, slug) for slug in ("a", "b", "c")]
    errors = sum(r.stdout.count("max_in_flight must be") for r in results[2:])
    check("max_in_flight = 0: limit 1, one config error on the refusing call",
          [r.returncode == 0 for r in results] == [True, False, False] and errors == 1,
          "\n".join(r.stdout for r in results))

    scalar = make_repo(work, "scalar", "slice = 3\n")
    result = new(scalar, "a")
    check("[slice] not a table: one error line, slice accepted",
          result.returncode == 0 and result.stdout.count("max_in_flight must be") == 1, result.stdout + result.stderr)

    word = make_repo(work, "word", '[slice]\nmax_in_flight = "two"\n')
    result = new(word, "a")
    check("max_in_flight = \"two\": one error line, slice accepted",
          result.returncode == 0 and result.stdout.count("max_in_flight must be") == 1, result.stdout)

    parked(work)
    prose_scope(work)


def parked(work: Path) -> None:
    """Blocked and released slices free their max_in_flight slot but still hold their scope."""
    repo = make_repo(work, "parked", "[slice]\nmax_in_flight = 1\n")
    config, root = load_config(repo)
    for status in ("released", "blocked"):
        slug = f"x{status}"
        check(f"{status}: first slice accepted", new(repo, slug).returncode == 0)
        slices.touch(config, root, f"claude/{slug}", status=status)
    result = new(repo, "fresh")
    check("released and blocked slices: a non-overlapping slice is accepted under limit 1",
          result.returncode == 0, result.stdout + result.stderr)
    result = new(repo, "other")
    check("then one open slice: the next is refused", result.returncode != 0 and "limit is 1: claude/fresh" in result.stdout,
          result.stdout + result.stderr)
    nonslop(repo, "slice", "close", "claude/fresh", "closed")
    path = repo / "overlap.md"
    path.write_text("# o\n\n## Task\nt\n\n## Branch\nclaude/overlap\n\n## Scope\nIn: src/xreleased.py\n\n"
                    "## Done means\n1. src/xreleased.py prints o when run with python3\n", encoding="utf-8")
    result = nonslop(repo, "slice", "new", path)
    check("a released slice still refuses an overlapping scope",
          result.returncode != 0 and "overlaps" in result.stdout and "claude/xreleased" in result.stdout,
          result.stdout + result.stderr)


def prose_brief(repo: Path, slug: str, scope: str, extra: str = "") -> subprocess.CompletedProcess:
    path = repo / f"{slug}.md"
    path.write_text(f"# {slug}\n\n## Task\nt\n\n## Branch\nclaude/{slug}\n\n## Scope\n{scope}\n\n"
                    f"## Done means\n1. src/{slug}.py prints {slug} when run with python3\n{extra}", encoding="utf-8")
    return nonslop(repo, "slice", "new", path)


def prose_scope(work: Path) -> None:
    repo = make_repo(work, "prose", "[slice]\nmax_in_flight = 9\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "t.py").write_text("", encoding="utf-8")
    (repo / "Makefile").write_text("", encoding="utf-8")
    result = prose_brief(repo, "p1", "In: scripts/x.py (only to factor the Windows path)")
    check("scope prose: In words refused and named",
          result.returncode != 0 and "only, to, factor, the, Windows, path" in result.stdout, result.stdout)
    result = prose_brief(repo, "p2", "In: tests, Makefile, scripts/*.py, (docs/)")
    record = json.loads(next((repo / ".claude").rglob("claude_p2.json")).read_text(encoding="utf-8"))
    check("scope prose: existing bare names, globs and (docs/) accepted as scope_in",
          result.returncode == 0 and record["scope_in"] == ["tests", "Makefile", "scripts/*.py", "docs/"],
          result.stdout + str(record))
    result = prose_brief(repo, "p3", "In: src/a.py\nOut: everything else, and claude/x is working there")
    check("scope prose: Out prose accepted", result.returncode == 0, result.stdout)
    result = prose_brief(repo, "p4", "In: src/b.py\nOut:")
    check("scope prose: empty Out accepted", result.returncode == 0, result.stdout)
    result = prose_brief(repo, "p5", "In: src/a.py", "\n## Gate files\nLICENSE hooks/x.json\n")
    check("scope prose: Gate files word refused, bare new file named",
          result.returncode != 0 and "`## Gate files` holds words that are not paths: LICENSE;" in result.stdout,
          result.stdout)

    status_stale(work)


def status_stale(work: Path) -> None:
    """`status` lists a failing finish check only while its branch exists locally or as an origin ref."""
    repo = make_repo(work, "stale", "")
    for branch in ("claude/local", "local"):
        subprocess.run(["git", "branch", branch], cwd=repo, check=True)
    subprocess.run(["git", "update-ref", "refs/remotes/origin/claude/remote", "HEAD"], cwd=repo, check=True)
    check("status: no done-check.json, no failing line",
          "finish checks" not in nonslop(repo, "status", "--no-remote").stdout)
    config, root = load_config(repo)
    path = state_dir(config, root) / "done-check.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    failing = {"failures": ["x"]}
    keys = ("claude/gone", "gone:offbranch", "claude/local", "claude/remote", "local:offbranch")
    path.write_text(json.dumps({key: failing for key in keys}), encoding="utf-8")
    line = next((x for x in nonslop(repo, "status", "--no-remote").stdout.splitlines() if "finish checks" in x), "")
    check("status: keeps local, origin-only and :offbranch entries of live branches, drops gone ones",
          line.endswith(": claude/local, claude/remote, local:offbranch"), line)
    path.write_text(json.dumps({"claude/gone": failing, "gone:offbranch": failing}), encoding="utf-8")
    check("status: only gone entries print no line", "finish checks" not in nonslop(repo, "status", "--no-remote").stdout)
    check("status: leaves done-check.json as it was", "claude/gone" in path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    sys.exit(run("test-slice-limit-", body, lambda: (passed, failed)))
