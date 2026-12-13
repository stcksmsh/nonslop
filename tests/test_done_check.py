"""done_check.py: which pull request a branch is, and whose retries a failing hand-back counts.

Run: python3 tests/test_done_check.py
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import test_stop_hooks
from harness import ROOT, run
from test_stop_hooks import CONFIG, check, git, make_repo, stop, worktree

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


def upstream_pr(work: Path) -> None:
    """A local branch named differently from the branch it pushed is looked up by its upstream."""
    repo = make_repo(work / "up")
    (repo / ".nonslop.toml").write_text(CONFIG.replace('["clean_tree", "pushed"]', '["clean_tree", "pushed", "pr"]'),
                                        encoding="utf-8")
    git(repo, "commit", "-qam", "require a PR")
    git(repo, "push", "-q")
    bin_dir = work / "up" / "fake-bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(f"#!{sys.executable}\n" + FAKE_GH, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    tree = repo / ".claude" / "worktrees" / "up"
    git(repo, "worktree", "add", "-q", "-b", "claude/local-name", str(tree), "origin/main")
    (tree / "u.py").write_text("U = 1\n", encoding="utf-8")
    git(tree, "add", "u.py")
    git(tree, "commit", "-qm", "u")
    git(tree, "push", "-q", "-u", "origin", "HEAD:claude/pushed-name")
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_HEAD": "claude/pushed-name",
           "FAKE_SHA": git(tree, "rev-parse", "HEAD")}
    payload = {"cwd": str(tree), "session_id": "up", "agent_id": "u1", "hook_event_name": "SubagentStop",
               "stop_hook_active": False, "last_assistant_message": "DONE 1 abc"}
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "done_check.py")], input=json.dumps(payload),
                            capture_output=True, text=True, check=False, env=env)
    check("done-check finds the pull request of a local branch by the upstream it pushed to",
          result.returncode == 0 and "no pull request" not in result.stderr, (result.returncode, result.stderr))


def interleaved_agents(work: Path) -> None:
    """Two agents handing back in turn on one branch each keep their own retry count."""
    repo = make_repo(work / "il")
    tree = worktree(repo, "il")
    codes = [stop("done_check.py", tree, f"il{n}", agent=agent)[0] for n, agent in enumerate(["a1", "a2", "a1", "a2"])]
    check("two interleaved agents on one branch are each released at their own retry limit",
          codes == [2, 2, 0, 0], codes)


def body(work: Path) -> None:
    (work / "up").mkdir()
    (work / "il").mkdir()
    upstream_pr(work)
    interleaved_agents(work)


if __name__ == "__main__":
    sys.exit(run("test-done-check-", body, lambda: (test_stop_hooks.passed, test_stop_hooks.failed)))
