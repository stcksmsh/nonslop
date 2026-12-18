"""Run test_hooks.test_chain_limits as its own file so run_all.py can run it in parallel.

The cases live in test_hooks.py; this file only gives them their own process.
test_chains used to call test_chain_limits on its own worktree; the same
worktree setup is done here.
"""
import sys
from pathlib import Path

import test_hooks as t
from harness import run
from test_hooks import git, make_repo, test_chain_limits


def run_tests(work: Path):
    repo = make_repo(work)
    tree = repo / ".claude" / "worktrees" / "chain"
    git(repo, "worktree", "add", "-q", "-b", "claude/chain", str(tree), "origin/main")
    test_chain_limits(repo, tree)


def main():
    return run("test-hooks-chain-limits-", run_tests, lambda: (t.passed, t.failed))


if __name__ == "__main__":
    sys.exit(main())
