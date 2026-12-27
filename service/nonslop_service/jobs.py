"""The durable queue: a table, leases, retries with growing pauses, limits per account, cancellation."""
import json
import logging
import time

from .config import Config
from .db import Database, new_id

log = logging.getLogger(__name__)
LEASE = 120
# A review is retried only when the machinery around the engine failed, so a retry rarely pays for the model twice.
ATTEMPTS = {"review": 3, "publish": 9, "command": 5}


class Queue:
    """A claimed job is known by its id and attempt, so a worker that lost its lease can no longer change the job."""

    def __init__(self, config: Config, db: Database) -> None:
        self.config, self.db = config, db

    def add(self, kind: str, account: str, repo: int, pr: int, review: str | None = None, delay: float = 0,
            **payload) -> str:
        job, now = new_id("job"), time.time()
        self.db.insert("jobs", id=job, kind=kind, account_id=account, repo_id=repo, pr=pr, review_id=review,
                       payload=json.dumps(payload), state="queued", run_after=now + delay, created=now)
        return job

    def claim(self, kinds: tuple[str, ...] = tuple(ATTEMPTS), now: float | None = None) -> dict | None:
        """The next job of these kinds that may run now. Jobs of a stopped worker come back first.

        An account runs as many reviews at once as its plan allows. A pull request is posted to by one job at a time:
        two would both find that nothing is posted yet.
        """
        now = now or time.time()
        with self.db.tx():
            for row in self.db.all("SELECT * FROM jobs WHERE state = 'running' AND lease < ?", now):
                self.retry(row, "the worker stopped in the middle", now=now)
            busy = {row["account_id"]: row["n"] for row in self.db.all(
                "SELECT account_id, COUNT(*) AS n FROM jobs WHERE state = 'running' AND kind = 'review' "
                "GROUP BY account_id")}
            posting = {(row["repo_id"], row["pr"]) for row in self.db.all(
                "SELECT repo_id, pr FROM jobs WHERE state = 'running' AND kind = 'publish'")}
            waiting = self.db.all(
                "SELECT jobs.*, accounts.plan FROM jobs JOIN accounts ON accounts.id = jobs.account_id "
                "WHERE jobs.state = 'queued' AND run_after <= ? ORDER BY run_after, jobs.created", now)
            for row in waiting:
                full = {"review": busy.get(row["account_id"], 0) >= self.config.plan(row["plan"]).concurrent,
                        "publish": (row["repo_id"], row["pr"]) in posting}
                if row["kind"] not in kinds or full.get(row["kind"]):
                    continue
                self.db.run("UPDATE jobs SET state = 'running', attempts = attempts + 1, lease = ?, started = ? "
                            "WHERE id = ?", now + LEASE, now, row["id"])
                return dict(row) | {"payload": json.loads(row["payload"]), "attempts": row["attempts"] + 1}
        return None

    def beat(self, job) -> bool:
        """Keeps the lease; False means the job was cancelled or taken away and the worker must stop."""
        return self.db.run("UPDATE jobs SET lease = ? WHERE id = ? AND attempts = ? AND state = 'running' "
                           "AND cancel = 0", time.time() + LEASE, job["id"], job["attempts"]).rowcount == 1

    def finish(self, job, state: str = "done", error: str | None = None) -> bool:
        return self.db.run("UPDATE jobs SET state = ?, error = ?, finished = ?, lease = NULL WHERE id = ? "
                           "AND attempts = ? AND state IN ('queued', 'running')", state, error and error[:500],
                           time.time(), job["id"], job["attempts"]).rowcount == 1

    def retry(self, job, error: str, wait: float = 0, now: float | None = None, final: bool = False,
              reason: str = "") -> str:
        """Queues a failed job again, or gives up on it: `queued`, `cancelled`, `failed`, or `lost` to another worker.

        `error` is for the operator, `reason` for the pull request when it may not show the error itself.
        """
        now = now or time.time()
        with self.db.tx():
            row = self.db.one("SELECT * FROM jobs WHERE id = ? AND attempts = ? AND state = 'running'",
                              job["id"], job["attempts"])
            if row is None:
                return "lost"
            if not row["cancel"] and not final and row["attempts"] < ATTEMPTS[row["kind"]]:
                pause = min(max(wait, 20 * 3 ** (row["attempts"] - 1)), 7200)
                self.db.run("UPDATE jobs SET state = 'queued', error = ?, run_after = ?, lease = NULL WHERE id = ?",
                            error[:500], now + pause, row["id"])
                return "queued"
            state = "cancelled" if row["cancel"] else "failed"
            self.finish(row, state, row["error"] if row["cancel"] else error)
            if state == "failed":
                log.warning("%s job %s is given up: %s", row["kind"], row["id"], error)
            if row["kind"] == "review":
                self.close_review(row, state, reason or error)
                if row["cancel"]:  # the worker may have opened the check after the cancellation closed it
                    self.add("publish", row["account_id"], row["repo_id"], row["pr"], row["review_id"])
            return state

    def drop(self, job, state: str, reason: str) -> None:
        """Ends a review job that will not run after all; its review becomes `skipped` or `cancelled`."""
        with self.db.tx():
            if self.finish(job, "cancelled", reason):
                self.close_review(job, state, reason)

    def close_review(self, row, state: str, reason: str) -> None:
        """Ends a review that has no result and has its check updated, so the pull request never waits for nothing."""
        changed = self.db.run("UPDATE reviews SET state = ?, reason = ?, finished = ? WHERE id = ? "
                              "AND state IN ('queued', 'running')", state, reason[:500], time.time(), row["review_id"])
        if changed.rowcount:
            self.add("publish", row["account_id"], row["repo_id"], row["pr"], row["review_id"])

    def cancel(self, repo: int, pr: int | None, reason: str) -> int:
        """Stops the reviews of a pull request, or of a whole repository; what is ready to post is still posted."""
        where, args = ("repo_id = ? AND pr = ?", (repo, pr)) if pr is not None else ("repo_id = ?", (repo,))
        with self.db.tx():
            rows = self.db.all(f"SELECT * FROM jobs WHERE {where} AND kind = 'review' "
                               "AND state IN ('queued', 'running') AND cancel = 0", *args)
            for row in rows:
                if row["state"] == "queued":
                    self.finish(row, "cancelled", reason)
                else:
                    self.db.run("UPDATE jobs SET cancel = 1, error = ? WHERE id = ?", reason, row["id"])
                self.close_review(row, "cancelled", reason)
        return len(rows)
