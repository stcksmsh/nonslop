"""The merge queue's part that talks to GitHub, over the REST API with `gh api`: which pull requests are approved,
testing a combination with the repository's own CI, and merging the pull requests of a tested group.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable

from ci_wait import BASE, GRACE, POLL_FAILURES, Unreadable, api, classify, pages
from mergeq import Change, Combiner, Outcome, QueueError, Repo, Run, drop, push
from nonslop_config import git_out

# Module-level so the tests can run the loop on a fake clock
clock = time.monotonic
sleep = time.sleep
INSIDERS = ("OWNER", "MEMBER", "COLLABORATOR")


def _list(path: str) -> list[dict]:
    items: list[dict] = []
    for page in range(1, 11):
        found = api(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
        if not isinstance(found, list):
            raise Unreadable(f"gh api {path}: the answer is not a list")
        items += found
        if len(found) < 100:
            return items
    raise Unreadable(f"gh api {path}: more than 1000 entries")


def _pull(number: int) -> dict:
    pull = api(f"{BASE}/pulls/{number}")
    if not isinstance(pull, dict) or not isinstance(pull.get("head"), dict) or not isinstance(pull.get("base"), dict):
        raise Unreadable(f"#{number}: the pull request answer has no head")
    return pull


def _state(pull: dict) -> str:
    return "merged" if pull.get("merged") or pull.get("merged_at") else str(pull.get("state"))


def change_of(repo: Repo, number: int) -> Change:
    """The pull request as it is now, with its commits fetched."""
    pull = _pull(number)
    if (state := _state(pull)) != "open":
        raise QueueError(f"#{number} is {state}")
    if pull.get("draft"):
        raise QueueError(f"#{number} is a draft")
    if pull["base"].get("ref") != repo.base:
        raise QueueError(f"#{number} goes into {pull['base'].get('ref')}, not {repo.base}")
    sha = str(pull["head"].get("sha"))
    if not repo.commit_of(sha) and git_out(["fetch", "-q", "origin", f"refs/pull/{number}/head"], repo.root, 120)[0] != 0:
        raise QueueError(f"cannot fetch #{number} from origin")
    if not repo.commit_of(sha):
        raise QueueError(f"#{number} got new commits just now: add it again")
    return Change(f"#{number}", sha, str(pull.get("title") or ""), number, str(pull["head"].get("ref") or ""))


def approved(number: int, sha: str) -> bool:
    """Whether one of the project's people approved exactly this commit, and none of them has a request for changes
    standing. On a public repository anybody can write an approval, so those of others do not count."""
    last: dict[str, dict] = {}
    for review in _list(f"{BASE}/pulls/{number}/reviews"):
        if review.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED") and review.get("author_association") in INSIDERS:
            last[str((review.get("user") or {}).get("login"))] = review
    states = {review["state"] for review in last.values()}
    return "CHANGES_REQUESTED" not in states and any(
        review["state"] == "APPROVED" and review.get("commit_id") == sha for review in last.values())


def approved_pulls(repo: Repo) -> list[int]:
    """The open pull requests into the main branch that are approved at their head, oldest first."""
    found = _list(f"{BASE}/pulls?state=open&base={repo.base}&sort=created&direction=asc")
    return [pull["number"] for pull in found if not pull.get("draft") and approved(pull["number"], pull["head"]["sha"])]


def refresh(changes: list[Change]) -> list[Change]:
    """Sets aside pull requests that are not what was added any more. Returns those merged meanwhile."""
    merged = []
    for change in changes:
        if not change.pr or change.aside:
            continue
        pull = _pull(change.pr)
        if (state := _state(pull)) == "merged":
            merged.append(change)
        elif state != "open":
            change.aside = "it was closed without merging"
        elif pull["head"].get("sha") != change.sha:
            change.aside = f"it has new commits since it was added: `nonslop queue add {change.name}` takes them"
    return merged


def ci_check(repo: Repo, prefix: str, timeout: float, interval: float, say: Callable[[str], None]) -> Callable[[str], Outcome]:
    """Tests a commit with the repository's CI, on a branch of its own that is deleted afterwards."""

    def check(commit: str) -> Outcome:
        branch = f"{prefix}ci-{time.time_ns()}"
        if why := push(repo, commit, branch):
            raise QueueError(f"cannot push the branch for CI: {why}")
        try:
            return _wait(commit, branch, timeout, interval, say)
        finally:
            git_out(["push", "-q", "origin", f":refs/heads/{branch}"], repo.root, 120)

    return check


def _wait(commit: str, branch: str, timeout: float, interval: float, say: Callable[[str], None]) -> Outcome:
    start, done, unread = clock(), False, 0
    while True:
        try:
            checks = classify(pages(f"{BASE}/commits/{commit}/check-runs", "check_runs"),
                              pages(f"{BASE}/commits/{commit}/status", "statuses"))
            unread = 0
        except Unreadable as error:
            unread += 1
            if error.fatal or unread >= POLL_FAILURES:
                raise
            sleep(interval)
            continue
        failed = [(name, url) for _, name, state, url in checks if state == "fail"]
        pending = [name for _, name, state, _ in checks if state == "pending"]
        if failed:
            return Outcome(False, f"check `{failed[0][0]}` failed in CI", failed[0][1])
        if checks and not pending:
            if done:  # seen twice: a second workflow can be created a moment after the first has ended
                if any(state == "pass" for _, _, state, _ in checks):
                    return Outcome(True)
                raise QueueError("CI skipped every check, which is not a pass")
            done = True
        else:
            done = False
        if not checks and clock() - start >= GRACE:
            raise QueueError(f"no CI check started within {GRACE} s of pushing {branch}: a workflow must run on pushes "
                             f"to {branch.rpartition('/')[0] or branch}/**")
        if clock() - start >= timeout:
            raise QueueError(f"CI did not finish within {timeout:g} s; still running: {', '.join(pending) or 'nothing yet'}")
        if pending:
            say(f"  CI: {len(pending)} check(s) running")
        sleep(interval)


def merge(repo: Repo, run: Run, combiner: Combiner) -> str:
    """Squashes the pull requests of a tested group one by one: "" when done, else why not. After each, the main
    branch must hold exactly the files that were tested up to there."""
    for count, change in enumerate(list(run.ready), 1):
        body = json.dumps({"sha": change.sha, "merge_method": "squash"})
        try:
            done = subprocess.run(["gh", "api", "-X", "PUT", f"{BASE}/pulls/{change.pr}/merge", "--input", "-"],
                                  cwd=repo.root, input=body, capture_output=True, text=True, timeout=120, check=False)
            refused = done.returncode != 0
            reason = done.stderr.strip()
        except (OSError, subprocess.TimeoutExpired) as error:
            refused, reason = True, str(error)
        if refused:
            return (f"GitHub did not merge {change.name}: {reason or 'no reason given'}"
                    + (f". Merged before it: {', '.join(one.name for one in run.ready[:count - 1])}" if count > 1 else ""))
        drop(repo, [change])
        now = repo.base_sha(fetch=True)
        expected = combiner.build(run.ready[:count])[0]
        if repo.git("rev-parse", f"{now}^{{tree}}") != repo.git("rev-parse", f"{expected}^{{tree}}"):
            return (f"{repo.base} does not hold the tested files after merging {change.name}: something else was merged at "
                    "the same time. The rest was not merged; run the queue again")
    run.landed = True
    return ""
