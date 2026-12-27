"""The branches and worktrees of a run. A worker edits files in a worktree of its own with a detached HEAD; the
program commits what may be committed and only then moves the branch, so a branch never holds half a step.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import slice_cli
from nonslop_config import git_out
from run_project import Stop

NOTHING = "0" * 40
DIFF_MAX = 120_000
CONFLICT = re.compile(r"^(<{7}|>{7}) ", re.MULTILINE)
# Changed by a tool and not by hand: named in a review, their text left out.
GENERATED = re.compile(r"(^|/)(package-lock\.json|pnpm-lock\.yaml|yarn\.lock|Cargo\.lock|poetry\.lock|uv\.lock|go\.sum)$"
                       r"|\.min\.(js|css)$|\.snap$")


def git(args: list[str], cwd: Path, stdin: str | None = None) -> tuple[int, str, str]:
    """Exit code, output as it is, and what git said went wrong."""
    try:
        done = subprocess.run(["git", "-c", "core.quotePath=false", *args], cwd=cwd, input=stdin, capture_output=True,
                              text=True, errors="replace", timeout=900, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, "", str(error)
    return done.returncode, done.stdout, (done.stderr.strip() + "\n" + done.stdout.strip()).strip()


def must(args: list[str], cwd: Path, stdin: str | None = None) -> str:
    code, out, error = git(args, cwd, stdin)
    if code != 0:
        raise Stop(f"git {' '.join(args[:3])} failed in {cwd}: {error[-600:]}")
    return out


def commit_of(cwd: Path, ref: str) -> str:
    """The commit `ref` names, or ""."""
    return git_out(["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], cwd)[1]


def tip(main: Path, branch: str) -> str:
    return commit_of(main, f"refs/heads/{branch}")


def contains(main: Path, whole: str, part: str) -> bool:
    return git_out(["merge-base", "--is-ancestor", part, whole], main)[0] == 0


def merged_into(main: Path, base: str, head: str) -> bool:
    """Whether merging `head` into `base` would change nothing, which also sees a squash merge."""
    if contains(main, base, head):
        return True
    code, tree = git_out(["merge-tree", "--write-tree", base, head], main, timeout=60)
    return code == 0 and tree == git_out(["rev-parse", f"{base}^{{tree}}"], main)[1]


def free_path(main: Path, name: str) -> Path:
    """Where a new worktree called `name` can go."""
    folder = main / ".claude" / "worktrees"
    return next(path for n in range(1, 10_000) if not (path := folder / f"run-{name}-{n}").exists())


def open_tree(main: Path, path: Path, at: str) -> None:
    """A worktree at `path` with commit `at` checked out and no branch."""
    must(["worktree", "add", "--detach", str(path), at], main)


def drop_tree(main: Path, path: str) -> None:
    """Remove a worktree this run made. Everything worth keeping in it is on the branch by now."""
    if not path or Path(path).parent != main / ".claude" / "worktrees" or not Path(path).name.startswith("run-"):
        return
    # Twice --force: one that was being made when the run was killed is still locked.
    git(["worktree", "remove", "--force", "--force", path], main)
    shutil.rmtree(path, ignore_errors=True)  # there only when git never came to know it
    git(["worktree", "prune"], main)


def unlock(tree: Path) -> None:
    """Take away the lock a killed git command left behind: nobody else works in this tree."""
    code, folder = git_out(["rev-parse", "--absolute-git-dir"], tree)
    if code == 0:
        (Path(folder) / "index.lock").unlink(missing_ok=True)


def changes(tree: Path) -> list[tuple[str, str]]:
    """(git's two status letters, path) of everything that differs from HEAD."""
    out = must(["status", "--porcelain=v1", "-z", "-uall", "--no-renames"], tree)
    return [(entry[:2], entry[3:]) for entry in out.split("\0") if entry]


def undo(tree: Path, state: str, path: str, merging: bool = False) -> None:
    """Put `path` back as it was. In a merge that is what the merge made of it, which is what git has staged."""
    if merging and state[0] not in " ?":
        must(["checkout", "-q", "--", path], tree)
    elif state == "??" or git_out(["cat-file", "-e", f"HEAD:{path}"], tree)[0] != 0:
        git(["reset", "-q", "--", path], tree)
        (tree / path).unlink(missing_ok=True)
    else:
        must(["checkout", "-q", "HEAD", "--", path], tree)


def allow_running(tree: Path, paths: list[str]) -> None:
    """A new script that names its interpreter is meant to be run, and a worker cannot say so by itself."""
    for path in paths:
        full = tree / path
        if full.is_file() and not full.is_symlink():
            with full.open("rb") as handle:
                starts = handle.read(2)
            if starts == b"#!":
                full.chmod(full.stat().st_mode | 0o111)


def commit(tree: Path, paths: list[str], message: str, empty: bool = False) -> str:
    """Commit these paths. Returns "" or what stopped it: usually one of the project's own git hooks."""
    error = ""
    for _ in range(2):  # a hook that formats files fails the first commit and leaves its work to be added
        if paths:
            must(["add", "-A", "--", *paths], tree)
        code, _, error = git(["commit", "-q", "-F", "-", *(["--allow-empty"] if empty else [])], tree, message)
        if code == 0:
            return ""
    return error


def move_branch(main: Path, branch: str, new: str, old: str) -> None:
    """Point `branch` at `new`, if it still is where this run left it and nobody has it open."""
    if at := next((e["path"] for e in slice_cli.worktree_entries(main) if e["branch"] == branch), None):
        raise Stop(f"`{branch}` is checked out in {at}, so it cannot be moved on. Switch that checkout to another "
                   "branch, then resume")
    must(["update-ref", "-m", "run", f"refs/heads/{branch}", new, old or NOTHING], main)


def merge(tree: Path, ref: str, message: str) -> list[str] | None:
    """Merge `ref` into the detached HEAD of `tree`. None when it went through, else the files in conflict."""
    code, _, error = git(["merge", "--no-ff", "-q", "-m", message, ref], tree)
    if code == 0:
        return None
    if files := conflicts(tree):
        return files
    raise Stop(f"{ref} could not be merged in {tree}: {error[-600:]}")


def conflicts(tree: Path) -> list[str]:
    return sorted(set(must(["diff", "--name-only", "--diff-filter=U"], tree).splitlines()))


def merging(tree: Path) -> bool:
    return bool(commit_of(tree, "MERGE_HEAD"))


def still_marked(tree: Path, paths: list[str]) -> list[str]:
    out = []
    for path in paths:
        full = tree / path
        if full.is_file() and CONFLICT.search(full.read_text(encoding="utf-8", errors="replace")):
            out.append(path)
    return out


def changed_paths(main: Path, base: str, head: str) -> list[str]:
    return must(["diff", "--name-only", "--no-renames", f"{base}...{head}"], main).splitlines()


def diff_text(main: Path, span: str, paths: list[str], limit: int = DIFF_MAX) -> tuple[str, list[str]]:
    """The diff of `paths` over `span`, whole files at a time, and the files that did not fit or are generated."""
    texts, left_out, size = [], [], 0
    for path in paths:
        text = "" if GENERATED.search(path) else must(["diff", span, "--", path], main)
        if not text or size + len(text) > limit:
            left_out.append(path)
            continue
        texts.append(text)
        size += len(text)
    return "".join(texts), left_out


def environment() -> None:
    """A run started from a git hook would otherwise aim every git command at that hook's repository, and GH_REPO
    every pull request at another one."""
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GH_REPO"):
        os.environ.pop(name, None)
