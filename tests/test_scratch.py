"""Per-agent scratch directories: made at SubagentStart, kept out of git, deleted only through
`nonslop scratch rm`, which never follows a symlink. Run: python3 tests/test_scratch.py"""
import json
import os
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, run
from test_verify_trust import CONFIG, branch, git, make_repo, nonslop

BIN = PLUGIN / "cli" / "nonslop"
PY = sys.executable
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{detail}")


def start(cwd: Path, mode: str = "", **payload: str) -> subprocess.CompletedProcess:
    hook_input = {"cwd": str(cwd), "session_id": "s", "source": "startup", **payload}
    return subprocess.run([PY, str(PLUGIN / "scripts" / "session_start.py"), *([mode] if mode else [])],
                          input=json.dumps(hook_input), capture_output=True, text=True, check=False)


def scratch_rm(cwd: Path, *paths: str) -> subprocess.CompletedProcess:
    return subprocess.run([PY, str(BIN), "scratch", "rm", *paths], cwd=cwd, capture_output=True, text=True, check=False)


def subagent_start(work: Path) -> None:
    repo = make_repo(work, "start", CONFIG)
    out = start(repo, "--subagent", agent_id="a1b2c3", agent_type="nonslop:builder")
    context = json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"] if out.stdout.strip() else ""
    scratch = repo / ".claude" / "tmp" / "a1b2c3"
    check("SubagentStart makes the agent's scratch directory", scratch.is_dir(), out.stderr)
    check("SubagentStart names the scratch path in the context", f"`{scratch}`" in context, context[-800:])
    check("the scratch section is inside the 8000-byte hook budget", len(context.encode()) <= 8000, len(context.encode()))
    check("the injected rules say scratch holds only what can be deleted without loss",
          "deleted at any time without loss" in context and "must survive goes in the repo or the state file" in context,
          context[:3000])
    start(repo, "--subagent", agent_id="a1b2c3", agent_type="nonslop:builder")
    start(repo, source="startup")
    exclude = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    check("the scratch root is written to .git/info/exclude, once", exclude.splitlines().count("/.claude/tmp/") == 1,
          exclude)
    check("session start makes the main session's scratch", (repo / ".claude" / "tmp" / "main").is_dir())

    tree = repo / ".claude" / "worktrees" / "wt"
    git(repo, "worktree", "add", "-q", "-b", "claude/wt", str(tree), "origin/main")
    out = start(tree, "--subagent", agent_id="d4e5", agent_type="nonslop:builder")
    check("from a linked worktree the agent's scratch is in the main checkout",
          (repo / ".claude" / "tmp" / "d4e5").is_dir() and not (tree / ".claude" / "tmp" / "d4e5").exists(), out.stdout)
    exclude = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    check("a linked worktree's start does not add the exclude twice", exclude.splitlines().count("/.claude/tmp/") == 1,
          exclude)
    out = start(repo, "--subagent", agent_id="../escape", agent_type="nonslop:builder")
    check("an agent id that is not a plain name makes no directory",
          not (repo / ".claude" / "escape").exists() and "not a plain name" in out.stdout, out.stdout[-400:])


def verify_scratch(work: Path) -> None:
    repo = make_repo(work, "verify", CONFIG)

    def add_scratch(tree: Path) -> None:
        (tree / ".claude" / "tmp").mkdir(parents=True)
        (tree / ".claude" / "tmp" / "x").write_text("x\n", encoding="utf-8")
        (tree / "src" / "s.py").write_text("S = 1\n", encoding="utf-8")
        git(tree, "add", "-f", ".claude/tmp/x")

    branch(repo, "s", "src/, .claude/", add_scratch)
    result = nonslop(repo, "slice", "verify", "claude/s")
    check("slice verify fails a branch that adds a file under the scratch directory",
          result.returncode == 1 and "under the scratch directory `.claude/tmp/`" in result.stdout
          and ".claude/tmp/x" in result.stdout, result.stdout + result.stderr)

    (repo / ".claude" / "tmp").mkdir(parents=True, exist_ok=True)
    (repo / ".claude" / "tmp" / "old").write_text("old\n", encoding="utf-8")
    git(repo, "add", "-f", ".claude/tmp/old")
    git(repo, "commit", "-qm", "old scratch")
    git(repo, "push", "-q", "origin", "main")
    branch(repo, "d", "src/, .claude/", lambda tree: git(tree, "rm", "-q", ".claude/tmp/old"))
    result = nonslop(repo, "slice", "verify", "claude/d")
    check("slice verify does not flag a branch that deletes a file under the scratch directory",
          "under the scratch directory" not in result.stdout, result.stdout + result.stderr)


def remove(work: Path) -> None:
    repo = make_repo(work, "rm", CONFIG)
    root = repo / ".claude" / "tmp"
    outside = work / "outside"
    (outside / "keep").mkdir(parents=True)
    (outside / "keep" / "f").write_text("f\n", encoding="utf-8")
    (root / "nonslop" / "slices").mkdir(parents=True)
    (root / "a" / "t" / "deep").mkdir(parents=True)
    (root / "a" / "t" / "deep" / "f").write_text("f\n", encoding="utf-8")
    (root / "lk").symlink_to(outside, target_is_directory=True)
    (root / "b" / "sub").mkdir(parents=True)
    (root / "b" / "sub" / "out").symlink_to(outside, target_is_directory=True)
    (root / "c").mkdir()

    out = scratch_rm(repo, ".claude/tmp/a/t")
    check("scratch rm deletes a tree", out.returncode == 0 and not (root / "a" / "t").exists(), out.stdout + out.stderr)
    refusals = {
        "src": "is outside the scratch directory",
        ".claude/tmp": "is the scratch directory itself",
        ".claude/tmp/": "is the scratch directory itself",
        ".claude/tmp/nonslop": "is nonslop's own state",
        ".claude/tmp/nonslop/slices": "is nonslop's own state",
        ".claude/tmp/lk/keep": "symlink",
        ".claude/tmp/lk/": "symlink",
        ".claude/tmp/lk/../c": "symlink",
        ".claude/tmp/b": "inside it is a symlink",
        str(work / "outside" / "keep"): "is outside the scratch directory",
    }
    for raw, reason in refusals.items():
        out = scratch_rm(repo, raw, ".claude/tmp/c")
        check(f"scratch rm refuses `{raw}`, names it and why, and deletes nothing",
              out.returncode == 1 and f"`{raw}`" in out.stderr and reason in out.stderr and "nothing deleted" in out.stderr
              and (root / "c").is_dir() and (outside / "keep" / "f").is_file(), out.stdout + out.stderr)
    check("a refused tree holding a symlink is left whole, its link still in place",
          (root / "b" / "sub" / "out").is_symlink() and (root / "nonslop" / "slices").is_dir())
    out = scratch_rm(repo, ".claude/tmp/none")
    check("scratch rm of a missing path exits 0 and says there is nothing to remove",
          out.returncode == 0 and "nothing to remove" in out.stdout, out.stdout + out.stderr)
    (root / "a" / "g").mkdir()
    out = scratch_rm(root / "a", "g", "../c")
    check("scratch rm resolves a relative path against the cwd, `..` included",
          out.returncode == 0 and not (root / "a" / "g").exists() and not (root / "c").exists(), out.stdout + out.stderr)

    linked = make_repo(work, "linked", CONFIG)
    real = work / "real-scratch"
    (real / "x").mkdir(parents=True)
    (linked / ".claude").mkdir()
    (linked / ".claude" / "tmp").symlink_to(real, target_is_directory=True)
    out = scratch_rm(linked, ".claude/tmp/x")
    check("a symlinked scratch root refuses every scratch rm",
          out.returncode == 1 and "symlink" in out.stderr and (real / "x").is_dir(), out.stdout + out.stderr)
    out = start(linked, "--subagent", agent_id="z9", agent_type="nonslop:builder")
    check("SubagentStart warns when the scratch root is a symlink", "WARNING" in out.stdout and "symlink" in out.stdout,
          out.stdout[-600:])
    out = start(linked, source="startup")
    check("session start warns when the scratch root is a symlink", "WARNING" in out.stdout, out.stdout[-600:])


def settings(work: Path) -> None:
    """The scratch root comes from the default branch's config, and one that is not a scratch directory
    inside the checkout refuses every path."""
    repo = make_repo(work, "own", CONFIG)
    tree = repo / ".claude" / "worktrees" / "wt"
    git(repo, "worktree", "add", "-q", "-b", "claude/wt", str(tree), "origin/main")
    for value in ("", ".", "src"):
        (tree / ".nonslop.toml").write_text(CONFIG + f"[env]\nscratch = {value!r}\n", encoding="utf-8")
        out = scratch_rm(tree, "src/app.py")
        check(f"a worktree's own `scratch = {value!r}` does not make its files scratch",
              out.returncode == 1 and "is outside the scratch directory" in out.stderr and (tree / "src" / "app.py").is_file(),
              out.stdout + out.stderr)
    for name, value in {"empty": "", "dot": ".", "up": "..", "upsub": "../x", "abs": str(work / "abs"),
                        "tracked": "src", "git": ".git", "gitsub": ".git/x", "gitcase": ".GIT.", "gitshort": "git~1/x",
                        "nestedgit": "sub/.git/tmp"}.items():
        repo = make_repo(work, f"bad-{name}", CONFIG + f"[env]\nscratch = {value!r}\n")
        (work / "abs").mkdir(exist_ok=True)
        out = scratch_rm(repo, "src/app.py")
        check(f"the default branch's `scratch = {value!r}` refuses every path and deletes nothing",
              out.returncode == 1 and "refused every path" in out.stderr and (repo / "src" / "app.py").is_file(),
              out.stdout + out.stderr)
        if name.endswith("git") or name.startswith("git"):
            check(f"`scratch = {value!r}` is refused as git's own data",
                  "git's own data" in out.stderr and (repo / ".git" / "HEAD").is_file(), out.stderr)


def swapped(work: Path) -> None:
    """remove_scratch opens every directory without following symlinks: a parent swapped for a symlink
    after the checks makes it fail, not delete the link's target."""
    sys.path.insert(0, str(PLUGIN / "scripts"))
    import slices
    target = work / "swap-target"
    (target / "t").mkdir(parents=True)
    (work / "swap").symlink_to(target, target_is_directory=True)
    error = slices.remove_scratch(Path(os.path.realpath(work)) / "swap" / "t")
    check("remove_scratch through a swapped-in symlink fails and deletes nothing",
          bool(error) and (target / "t").is_dir(), error)
    (work / "plain" / "t" / "d").mkdir(parents=True)
    error = slices.remove_scratch(Path(os.path.realpath(work)) / "plain" / "t")
    check("remove_scratch deletes a plain tree", not error and not (work / "plain" / "t").exists(), error)


def body(work: Path) -> None:
    subagent_start(work)
    verify_scratch(work)
    remove(work)
    settings(work)
    swapped(work)


if __name__ == "__main__":
    sys.exit(run("test-scratch-", body, lambda: (passed, failed)))
