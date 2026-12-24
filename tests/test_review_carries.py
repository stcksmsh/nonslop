"""A review survives a clean merge of the slice's base and nothing else: the merge guard, `status` and
session start agree on it. Run: python3 tests/test_review_carries.py
"""
import importlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
slices = importlib.import_module("slices")
based = importlib.import_module("test_pr_base")  # a wired clone, its bare origin, a fake gh and the guard

passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    passed, failed = passed + condition, failed + (not condition)
    print(f"pass  {name}" if condition else f"FAIL  {name}\n{detail}")


git = based.git


def blockers(project: object, slug: str, head: str, need: str = "review") -> list[str]:
    return slices.merge_blockers(slices.load({}, project.repo, f"claude/{slug}"), head, [need])


def reviewed(project: object, slug: str, verdict: str = "clean") -> tuple[Path, str]:
    """A pushed slice with a verdict and a passing verify at its head."""
    tree, head = project.slice(slug, "", {f"src/{slug}.py": "A = 1\n"})
    result = project.nonslop("slice", "review", f"claude/{slug}", verdict, "--sha", head)
    assert result.returncode == 0, result.stdout + result.stderr
    slices.touch({}, project.repo, f"claude/{slug}", verify={"sha": head, "ok": True, "failures": []})
    return tree, head


def merge(project: object, tree: Path, ref: str = "origin/main", *args: str) -> str:
    git(project.repo, "fetch", "-q", "origin")
    git(tree, "merge", "-q", "--no-edit", *args, ref)
    git(tree, "push", "-q", "origin", "HEAD")
    return git(tree, "rev-parse", "HEAD")


def again(problems: list[str], sha: str) -> bool:
    return len(problems) == 1 and problems[0].startswith(f"reviewed at {sha[:9]}") and "review again" in problems[0]


def lines_for(text: str, branch: str) -> str:
    return "\n".join(line for line in text.splitlines() if branch in line)


def status_and_session_start(project: object, slug: str) -> tuple[str, str]:
    status = project.nonslop("status", "--no-remote").stdout
    hook = subprocess.run([based.PY, str(PLUGIN / "scripts" / "session_start.py")], capture_output=True, text=True,
                          input=json.dumps({"cwd": str(project.repo), "session_id": "s"}), check=False,
                          env=project.env).stdout
    return lines_for(status, f"claude/{slug} @"), lines_for(hook, f"claude/{slug}:")


def clean_merges(project: object) -> None:
    tree, at = reviewed(project, "clean")
    project.advance("main", "Move main", {"other/one.txt": "1\n"})
    head = merge(project, tree)
    check("reviewed, then a clean merge of the base: the review holds", blockers(project, "clean", head) == [],
          blockers(project, "clean", head))
    project.advance("main", "Move main again", {"other/two.txt": "2\n"})
    head = merge(project, tree)
    check("and after a second one", blockers(project, "clean", head) == [], blockers(project, "clean", head))
    verify = blockers(project, "clean", head, "verify")
    check("a verify at the earlier commit still blocks after a clean merge",
          len(verify) == 1 and verify[0].startswith(f"verified at {at[:9]}") and "verify again" in verify[0], verify)
    project.pull("clean", "main")
    out = project.merge(head)
    check("the guard asks for the verify only", "verified at" in out and "reviewed at" not in out, out)
    slices.touch({}, project.repo, "claude/clean", verify={"sha": head, "ok": True, "failures": []})
    out = project.merge(head)
    check("verified at the merged head, the guard lets the merge through", out == "", out)
    status, start = status_and_session_start(project, "clean")
    check("status shows the verdict, not stale", "review clean" in status, status)
    check("session start says the review holds", f"review clean {at[:9]} (holds at head)" in start, start)

    old_git(project, head, at)

    git(tree, "commit", "-q", "--allow-empty", "-m", "Say nothing")
    check("a commit that changes no file leaves it holding",
          blockers(project, "clean", git(tree, "rev-parse", "HEAD")) == [])
    (tree / "src" / "clean.py").write_text("A = 2\n", encoding="utf-8")
    git(tree, "commit", "-qam", "Change after the merge")
    git(tree, "push", "-q")
    head = git(tree, "rev-parse", "HEAD")
    check("a clean merge, then another commit: review again", again(blockers(project, "clean", head), at),
          blockers(project, "clean", head))
    status, start = status_and_session_start(project, "clean")
    check("status calls it stale", "review stale" in status, status)
    check("session start calls it stale", f"review clean {at[:9]} (stale)" in start, start)


def old_git(project: object, head: str, at: str) -> None:
    """git before 2.38 knows no `merge-tree --write-tree`."""
    bin_dir = project.repo.parent / "old-git"
    bin_dir.mkdir()
    (bin_dir / "git").write_text(f"#!/bin/sh\nfor a in \"$@\"; do [ \"$a\" = --write-tree ] && exit 129; done\n"
                                 f"exec {shutil.which('git')} \"$@\"\n", encoding="utf-8")
    (bin_dir / "git").chmod(0o755)
    with mock.patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}):
        problems = blockers(project, "clean", head)
    check("a git without `merge-tree --write-tree`: review again", again(problems, at), problems)


def edited_merges(project: object) -> None:
    tree, at = reviewed(project, "extra")
    project.advance("main", "Move main for the edit", {"other/three.txt": "3\n"})
    git(project.repo, "fetch", "-q", "origin")
    git(tree, "merge", "-q", "--no-commit", "origin/main")
    (tree / "src" / "extra.py").write_text("A = 2\n", encoding="utf-8")
    git(tree, "add", "src/extra.py")
    git(tree, "commit", "-qm", "Merge main")
    head = git(tree, "rev-parse", "HEAD")
    check("a merge commit with an extra edit: review again", again(blockers(project, "extra", head), at),
          blockers(project, "extra", head))

    tree, at = reviewed(project, "conflict")
    project.advance("main", "Add the same file", {"src/conflict.py": "A = 3\n"})
    git(project.repo, "fetch", "-q", "origin")
    try:
        git(tree, "merge", "-q", "origin/main")
    except subprocess.CalledProcessError:
        pass
    (tree / "src" / "conflict.py").write_text("A = 1\n", encoding="utf-8")  # resolved to the reviewed side
    git(tree, "add", "src/conflict.py")
    git(tree, "commit", "-qm", "Merge main")
    head = git(tree, "rev-parse", "HEAD")
    check("a merge with a resolved conflict: review again", again(blockers(project, "conflict", head), at),
          blockers(project, "conflict", head))


def other_branch(project: object) -> None:
    project.advance("claude/other", "Add another file", {"src/other.py": "B = 1\n"}, start="origin/main")
    tree, at = reviewed(project, "foreign")
    head = merge(project, tree, "origin/claude/other", "--no-ff")
    check("a merge of another branch than the base: review again", again(blockers(project, "foreign", head), at),
          blockers(project, "foreign", head))


def must_fix(project: object) -> None:
    tree, _ = reviewed(project, "fix", "must-fix")
    project.advance("main", "Move main for the verdict", {"other/four.txt": "4\n"})
    head = merge(project, tree)
    check("a must-fix verdict stays a blocker after a merge",
          blockers(project, "fix", head) == ["the last review verdict is must-fix"], blockers(project, "fix", head))


def unknown_commit(project: object) -> None:
    _, head = reviewed(project, "unknown")
    slices.touch({}, project.repo, "claude/unknown", reviews=[{"sha": "0" * 40, "verdict": "clean"}])
    check("a reviewed commit git does not have: review again", again(blockers(project, "unknown", head), "0" * 40),
          blockers(project, "unknown", head))


def body(work: Path) -> None:
    project = based.Project(work, "carries")
    for test in (clean_merges, edited_merges, other_branch, must_fix, unknown_commit):
        test(project)


def main() -> int:
    return run("review-carries-", body, lambda: (passed, failed))


if __name__ == "__main__":
    sys.exit(main())
