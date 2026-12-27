"""The merge queue's part that talks to GitHub, over the REST API with `gh api`: which pull requests are approved,
and testing a combination with the repository's own CI. It never merges: the tested commit is pushed as it is.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from ci_wait import BASE, GRACE, POLL_FAILURES, Unreadable, api, classify, pages
from mergeq import MERGED, Change, Outcome, QueueError, Repo, push
from nonslop_config import git_out, read_json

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


def problem(repo: Repo, change: Change, approval: bool) -> str:
    """Why a pull request may not be merged as it was added, asked of GitHub at this moment, or ""."""
    pull = _pull(change.pr)
    if (state := _state(pull)) == "merged":
        return MERGED
    if state != "open":
        return "it was closed without merging"
    if pull.get("draft"):
        return "it is a draft"
    if pull["base"].get("ref") != repo.base:
        return f"it goes into {pull['base'].get('ref')}, not {repo.base}"
    if pull["head"].get("sha") != change.sha:
        return f"it has new commits since it was added: `nonslop queue add {change.pr}` takes them"
    if approval and not approved(change.pr, change.sha):
        return (f"GitHub has no approval of its newest commit by a member of the project, or a request for changes stands: "
                f"`nonslop queue add {change.pr}` once that is settled")
    return ""


def ci_check(repo: Repo, prefix: str, timeout: float, interval: float, say: Callable[[str], None]) -> Callable[[str], Outcome]:
    """Tests a commit with the repository's CI, on a branch of its own that is deleted afterwards."""
    for branch, commit in read_json(repo.results).get("ci", {}).items():
        _delete(repo, branch, commit)  # left by a run that was killed

    def check(commit: str) -> Outcome:
        branch = f"{prefix}ci-{time.time_ns()}"
        # Results the commit had before say nothing of this try: an earlier try, or what runs on the main branch.
        old = {_id(one) for one in (*_runs(commit), *_statuses(commit))}
        repo.note("ci", {**read_json(repo.results).get("ci", {}), branch: commit})
        try:
            if why := push(repo, commit, branch):
                raise QueueError(f"cannot push the branch for CI: {why}")
            return _wait(commit, branch, old, timeout, interval, say)
        finally:
            _delete(repo, branch, commit)

    return check


def _delete(repo: Repo, branch: str, commit: str) -> None:
    """Deletes a branch made for CI, unless somebody put another commit on it."""
    code, out = git_out(["ls-remote", "origin", f"refs/heads/{branch}"], repo.root, 120)
    there = code != 0 or out.split()[:1] == [commit]
    if there and git_out(["push", "-q", "origin", f":refs/heads/{branch}"], repo.root, 120)[0] != 0:
        return  # still noted, so the next run tries again
    repo.note("ci", {name: sha for name, sha in read_json(repo.results).get("ci", {}).items() if name != branch})


def _runs(commit: str) -> list[dict]:
    return pages(f"{BASE}/commits/{commit}/check-runs", "check_runs")


def _statuses(commit: str) -> list[dict]:
    return pages(f"{BASE}/commits/{commit}/status", "statuses")


def _id(one: dict) -> tuple[bool, object]:
    return "context" in one, one.get("id")


def _wait(commit: str, branch: str, old: set, timeout: float, interval: float, say: Callable[[str], None]) -> Outcome:
    start, done, unread = clock(), False, 0
    while True:
        try:
            checks = classify([one for one in _runs(commit) if _id(one) not in old],
                              [one for one in _statuses(commit) if _id(one) not in old])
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
