"""done_check.py: which pull request a branch is, and whose retries a failing hand-back counts.

Run: python3 tests/test_done_check.py
"""
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import test_stop_hooks
from harness import PLUGIN, run
from test_stop_hooks import CONFIG, check, git, make_repo, stop, worktree

done_check = importlib.import_module("done_check")

# Lists an open pull request only for the head branch named in FAKE_HEAD.
FAKE_GH = """\
import json, os, sys
if sys.argv[1:2] == ["api"] and "/pulls?head=" in sys.argv[2]:
    head = sys.argv[2].split("head=", 1)[1].split("&", 1)[0].split(":", 1)[1]
    print(json.dumps([{"number": 1, "state": "open", "merged_at": None,
                       "head": {"ref": head, "sha": os.environ["FAKE_SHA"]}}] if head == os.environ["FAKE_HEAD"] else []))
else:
    sys.exit(1)
"""


def github_origin(repo: Path, bare: Path) -> None:
    """origin reads as a github.com URL, so the pull request check runs; git still talks to `bare`."""
    git(repo, "remote", "set-url", "origin", "https://github.com/o/r.git")
    git(repo, "config", f"url.{bare}.insteadOf", "https://github.com/o/r.git")


def upstream_pr(work: Path) -> None:
    """The pull request is looked up by the branch's upstream, then by its local name."""
    repo = make_repo(work / "up")
    (repo / ".nonslop.toml").write_text(CONFIG.replace('["clean_tree", "pushed"]', '["clean_tree", "pushed", "pr"]'),
                                        encoding="utf-8")
    git(repo, "commit", "-qam", "require a PR")
    git(repo, "push", "-q")
    github_origin(repo, work / "up" / "origin.git")
    bin_dir = work / "up" / "fake-bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(f"#!{sys.executable}\n" + FAKE_GH, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)

    def pr_stop(local: str, pushed: str, *push: str) -> tuple[int, str]:
        tree = repo / ".claude" / "worktrees" / local.replace("/", "-")
        git(repo, "worktree", "add", "-q", "-b", local, str(tree), "origin/main")
        (tree / f"{tree.name}.py").write_text("U = 1\n", encoding="utf-8")
        git(tree, "add", f"{tree.name}.py")
        git(tree, "commit", "-qm", "u")
        git(tree, "push", "-q", *push)
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_HEAD": pushed,
               "FAKE_SHA": git(tree, "rev-parse", "HEAD")}
        payload = {"cwd": str(tree), "session_id": tree.name, "agent_id": "u1", "hook_event_name": "SubagentStop",
                   "stop_hook_active": False, "last_assistant_message": "DONE 1 abc"}
        result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "done_check.py")], input=json.dumps(payload),
                                capture_output=True, text=True, check=False, env=env)
        return result.returncode, result.stderr

    code, err = pr_stop("claude/local-name", "claude/pushed-name", "-u", "origin", "HEAD:claude/pushed-name")
    check("done-check finds the pull request of a local branch by the upstream it pushed to",
          code == 0 and "no pull request" not in err, (code, err))
    # Created off origin/main, so it tracks main; pushed without -u, so it still does.
    _, err = pr_stop("claude/off-main", "claude/off-main", "origin", "HEAD")
    check("done-check finds the pull request of a branch whose upstream is still the default branch",
          "pull request" not in err, err)
    git(repo, "init", "-q", "--bare", str(work / "up" / "fork.git"))
    git(repo, "remote", "add", "team/fork", str(work / "up" / "fork.git"))
    code, err = pr_stop("claude/forked-local", "claude/x", "-u", "team/fork", "HEAD:claude/x")
    check("done-check resolves an upstream of team/fork/claude/x on a remote named with a slash to claude/x",
          code == 0 and "pull request" not in err, (code, err))


def interleaved_agents(work: Path) -> None:
    """Each agent on a branch keeps its own retry count; a pass clears them all; an old-format entry is reset."""
    repo = make_repo(work / "il")
    tree = worktree(repo, "il")
    codes = [stop("done_check.py", tree, f"il{n}", agent=agent)[0] for n, agent in enumerate(["a1", "a2", "a1", "a2"])]
    check("two interleaved agents on one branch are each released at their own retry limit",
          codes == [2, 2, 0, 0], codes)

    state_file = test_stop_hooks.nonslop_config.state_dir({}, repo) / "done-check.json"
    tree = worktree(repo, "ps")
    codes = [stop("done_check.py", tree, f"ps{n}", agent=agent)[0] for n, agent in enumerate(["a1", "a2"])]
    git(tree, "add", "open.txt")
    git(tree, "commit", "-qm", "save")
    git(tree, "push", "-q", "-u", "origin", "claude/ps")
    codes.append(stop("done_check.py", tree, "ps2", agent="a3")[0])
    cleared = "claude/ps" not in test_stop_hooks.nonslop_config.read_json(state_file)
    (tree / "open.txt").write_text("unsaved again\n", encoding="utf-8")
    codes += [stop("done_check.py", tree, f"ps{n}", agent=agent)[0] for n, agent in ((3, "a1"), (4, "a2"))]
    check("a pass on the branch clears every agent's retry count", codes == [2, 2, 0, 2, 2] and cleared,
          (codes, cleared))

    tree = worktree(repo, "of")
    stop("done_check.py", tree, "of0", agent="a1")
    entry = test_stop_hooks.nonslop_config.read_json(state_file)["claude/of"]
    digest = next(iter(entry["agents"]["a1"]))
    state = test_stop_hooks.nonslop_config.read_json(state_file)
    state["claude/of"] = {"counts": {digest: 5}, "failures": entry["failures"], "agent": "a1"}
    state_file.write_text(json.dumps(state), encoding="utf-8")
    code, _ = stop("done_check.py", tree, "of1", agent="a1")
    entry = test_stop_hooks.nonslop_config.read_json(state_file)["claude/of"]
    check("an old-format retry entry reads as empty and is rewritten in the new format",
          code == 2 and entry == {"agents": {"a1": {digest: 1}}, "failures": entry["failures"]}, (code, entry))


def quoted_paths(work: Path) -> None:
    """git quotes non-ASCII paths unless told not to; the changed-file list must hold the real names."""
    repo = make_repo(work / "qp")
    tree = worktree(repo, "qp")
    for name in ("é.py", "a b.py"):
        (tree / name).write_text("U = 1\n", encoding="utf-8")
        git(tree, "add", name)
    git(tree, "commit", "-qm", "u")
    changed = sorted(done_check.changed_files(tree))
    check("done-check lists é.py and `a b.py` by their names, unquoted", changed == ["a b.py", "é.py"], changed)


def body(work: Path) -> None:
    (work / "up").mkdir()
    (work / "il").mkdir()
    (work / "qp").mkdir()
    upstream_pr(work)
    interleaved_agents(work)
    quoted_paths(work)


if __name__ == "__main__":
    sys.exit(run("test-done-check-", body, lambda: (test_stop_hooks.passed, test_stop_hooks.failed)))
