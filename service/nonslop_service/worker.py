"""Takes jobs from the queue: runs reviews, posts what they found, answers comments, and does the daily chores."""
import json
import logging
import re
import shlex
import signal
import threading
import time

from . import findings, maintenance, render, webhooks
from .api import ApiError
from .billing import load_billing
from .config import micros
from .core import ASKED, RECHECKS, Refusal, Service
from .db import settings_of
from .gateway import issue_token, revoke_tokens
from .runner import RunFailed, Runner, Stopped

log = logging.getLogger(__name__)
IDLE = 1.5
CHECK = "nonslop"
BUG_ID = re.compile(r"[0-9a-f]{6,20}")
POLL_SECONDS, MISSED_SECONDS, SWEEP_SECONDS = 30, 600, 300
HELP = """**Commands** for people who can write to this repository:

- `/nonslop review` reviews the latest commit, also in a draft or a pull request from a fork
- `/nonslop stop` stops the running review
- `/nonslop false-alarm <id>` marks a bug as wrong, so it is not reported in this repository again"""


def short_id(bug: str) -> str:
    return bug.partition("_")[2][:8]


class Worker:
    def __init__(self, service: Service, runner: Runner | None = None) -> None:
        self.service, self.config, self.db = service, service.config, service.db
        self.queue, self.github = service.queue, service.github
        self.runner = runner or Runner(service.config)
        self.stopping, self.ready = threading.Event(), threading.Event()

    # The loop

    def work(self, job: dict) -> None:
        """Runs one job. Whatever goes wrong ends in a retry or in a review that says it could not run."""
        try:
            {"review": self.review, "publish": self.publish, "command": self.command}[job["kind"]](job)
            self.queue.finish(job)
        except Stopped:
            self.queue.retry(job, "the worker was stopped" if self.stopping.is_set() else "cancelled")
        except RunFailed as failed:
            self.queue.retry(job, f"{failed.reason} {failed.detail}".strip(), final=not failed.retry, reason=failed.reason)
        except findings.BadFindings as error:
            self.queue.retry(job, f"the engine's answer: {error}", final=True, reason="The review ended without a result.")
        except ApiError as error:
            if error.status == 401:  # GitHub ends tokens early, for example after a change of permissions
                self.github.forget_tokens()
            self.queue.retry(job, f"GitHub: {error}", wait=error.retry_after, final=not (error.retry or error.status == 401),
                             reason="GitHub did not accept a request.")
        except Exception as error:
            log.exception("%s job %s failed", job["kind"], job["id"])
            self.queue.retry(job, f"{type(error).__name__}: {error}", reason="The review could not run.")

    def loop(self, kinds: tuple[str, ...]) -> None:
        if kinds == ("review",):  # a host that cannot run reviews must not use up their attempts
            while not self.ready.wait(1) and not self.stopping.is_set():
                pass
        while not self.stopping.is_set():
            try:
                if job := self.queue.claim(kinds):
                    self.work(job)
                    continue
            except Exception:
                log.exception("the database is away; a lost lease brings its job back")
                self.db.close()
                self.stopping.wait(10)
            self.stopping.wait(IDLE)
        self.db.close()

    def run(self) -> None:
        """Until SIGTERM. A review that is still running then goes back into the queue."""
        for name in (signal.SIGTERM, signal.SIGINT):
            signal.signal(name, lambda *_: self.stopping.set())
        threads = [threading.Thread(target=self.loop, args=(("review",),)) for _ in range(self.config.workers)]
        threads += [threading.Thread(target=self.loop, args=(("publish", "command"),)), threading.Thread(target=self.chores)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    # Reviews

    def review(self, job: dict) -> None:
        review = self.db.one("SELECT * FROM reviews WHERE id = ?", job["review_id"])
        repo = self.db.one("SELECT * FROM repos WHERE id = ?", job["repo_id"])
        account = self.service.account(job["account_id"])
        if review is None or review["state"] not in ("queued", "running"):
            return
        rechecks = review["cause"] in RECHECKS
        try:
            installation = self.service.check_access(account, repo)
            reader = self.github.reader(installation, repo["id"])
            pull = self.github.pull(reader, repo["name"], review["pr"])
            if self.outdated(job, review, pull):
                return
            self.service.admit(account, repo, pull, review["cause"], time.time())
            source = "" if rechecks else self.service.key_source(account, time.time())
        except Refusal as refusal:
            self.queue.drop(job, "skipped", refusal.reason)
            return
        base, commits = self.github.merge_base(reader, repo["name"], pull["base"]["sha"], review["head_sha"])
        self.db.run("UPDATE reviews SET state = 'running', base_sha = ?, key_source = ? WHERE id = ? "
                    "AND state IN ('queued', 'running')", base, source or None, review["id"])
        if review["cause"] != "merge":
            api = self.github.repo(installation, repo["id"], checks="write")
            self.save_check(review, repo["name"], api, fresh=job["attempts"] == 1, status="in_progress", output={
                "title": "Review running", "summary": "Looking for bugs in this pull request and proving each with a test."})
        bugs = [{"id": bug["id"], "proof": {key: bug["proof"][key] for key in ("files", "command", "status")}}
                for bug in self.real_bugs(repo["id"], review["pr"])]
        if rechecks and not bugs:
            self.save(job, review, findings.Report([]), {}, 0)
            return
        source_code = {"url": f"{self.config.github_url}/{repo['name']}.git", "head": review["head_sha"], "base": base,
                       "depth": commits + 1, "token": self.github.token(installation, repo["id"], contents="read")}
        settings = settings_of(account)
        cap = settings["review_cap"] or self.config.review_cap
        if source == "service" and not self.config.self_hosted:
            cap = min(cap, self.config.review_cap)
        try:
            done = self.runner.run(job, source_code, bugs, [] if rechecks else self.engine(cap),
                                   {} if rechecks else self.model_env(review, settings, source, cap), settings["packages"],
                                   lambda: not self.stopping.is_set() and self.queue.beat(job))
        finally:
            revoke_tokens(self.service, review["id"])
        self.save(job, review, findings.Report([]) if rechecks else findings.parse(done.findings), done.verdicts, done.seconds)

    def save(self, job: dict, review, report: findings.Report, verdicts: dict[str, str], seconds: float) -> None:
        if not self.service.store_result(job, review, report, verdicts, seconds):
            raise Stopped()

    def outdated(self, job: dict, review, pull: dict) -> bool:
        """The webhook of a push or a merge may come late or never, so the pull request itself decides."""
        if review["cause"] == "merge":
            return False
        if pull["state"] != "open":
            self.queue.drop(job, "cancelled", "the pull request was closed")
            return True
        if pull["head"]["sha"] == review["head_sha"]:
            return False
        with self.db.tx():
            self.queue.drop(job, "cancelled", "a newer commit was pushed")
            self.service.request_review(review["repo_id"], pull, review["cause"])
        return True

    def engine(self, cap: float) -> list[str]:
        """The engine is told to end a little before the hard limits, so that a review they cut short still has a result."""
        minutes = max(1, self.config.job_timeout / 60 * 0.9)
        return [*shlex.split(self.config.engine), "--max-cost", f"{cap * 0.9:.2f}", "--max-minutes", f"{minutes:.0f}"]

    def model_env(self, review, settings: dict, source: str, cap: float) -> dict[str, str]:
        """All the engine gets: a token that is worth this one review, and where to spend it."""
        model = settings["model"] if settings["model"] in self.config.models else self.config.default_model
        token = issue_token(self.service, review["id"], review["account_id"], source, model, micros(cap))
        return {"ANTHROPIC_BASE_URL": f"http://{self.config.relay_address}", "ANTHROPIC_API_KEY": token,
                "NONSLOP_MODEL": model}

    # What a pull request shows

    def real_bugs(self, repo_id: int, number: int) -> list[dict]:
        return [bug for bug in self.service.open_bugs(repo_id, number) if not bug["false_alarm"]]

    def save_check(self, review, name: str, api, fresh: bool = False, **fields) -> None:
        """`fresh` is for the first try of a review: only a later one can have a check whose number was lost."""
        run = review["check_run"] or (None if fresh else self.github.found_check(api, name, review["head_sha"], review["id"]))
        run = self.github.save_check(api, name, run, name=CHECK, head_sha=review["head_sha"], external_id=review["id"],
                                     details_url=f"{self.config.url}/r/{review['id']}", **fields)
        self.db.run("UPDATE reviews SET check_run = ? WHERE id = ?", run, review["id"])

    def verdict(self, review, bugs: list[dict], fixed: int) -> tuple[str, str, str]:
        """The check's conclusion, title and text."""
        if review["state"] == "cancelled":
            return "cancelled", "Review stopped", f"This review was stopped: {review['reason']}."
        if review["state"] == "skipped":
            return "neutral", "Not reviewed", review["reason"]
        if review["state"] != "done":
            return "neutral", "The review could not run", \
                f"{review['reason']} This says nothing about the pull request. `/nonslop review` starts it again."
        if review["cause"] in RECHECKS:
            title = f"{render.count(len(bugs), 'earlier bug')} still there" if bugs else "No earlier bug is left"
            return ("failure" if bugs else "neutral"), title, \
                (f"{render.summary(bugs, [], fixed) if bugs else 'The proofs of the earlier bugs pass now.'}\n\nReviews on "
                 "every push are turned off, so nobody looked for new bugs. `/nonslop review` does.")
        stopped = review["reason"] or ""
        text = render.summary(bugs, json.loads(review["unproven"]), fixed, stopped, json.loads(review["notes"]))
        if stopped and not bugs:
            return "neutral", "The review did not finish", text
        return ("failure" if bugs else "success"), render.headline(bugs), text

    def publish(self, job: dict) -> None:
        """Brings the pull request in line with the database. Every step may be repeated, so a crash posts nothing twice."""
        review = self.db.one("SELECT * FROM reviews WHERE id = ?", job["review_id"])
        repo = self.db.one("SELECT * FROM repos WHERE id = ?", job["repo_id"])
        account = self.service.account(job["account_id"])
        if review is None or review["state"] in ("queued", "running") or review["cause"] == "merge":
            return
        try:
            installation = self.service.check_access(account, repo)
        except Refusal:
            return
        api = self.github.repo(installation, repo["id"], checks="write", pull_requests="write")
        bugs = self.real_bugs(repo["id"], review["pr"])
        fixed = len(self.db.all("SELECT id FROM bugs WHERE repo_id = ? AND pr = ? AND state = 'fixed' "
                                "AND false_alarm = 0", repo["id"], review["pr"]))
        conclusion, title, text = self.verdict(review, bugs, fixed)
        self.save_check(review, repo["name"], api, status="completed", conclusion=conclusion,
                        output={"title": title, "summary": render.cut(text, render.LIMIT)})
        mine = [bug for bug in bugs if bug["review_id"] == review["id"]]
        if review["state"] == "done" and mine:
            self.comment(job, review, repo["name"], api, mine)

    def comment(self, job: dict, review, name: str, api, bugs: list[dict]) -> None:
        marker = f"<!-- nonslop:review:{review['id']} -->"
        lines = self.github.commentable(api, name, review["pr"])
        text, inline = render.review(bugs, lines, marker, self.footer)
        if self.github.posted_review(api, name, review["pr"], marker) or not self.queue.beat(job):
            return
        try:
            self.github.post_review(api, name, review["pr"], text, review["head_sha"], inline)
        except ApiError as error:
            if error.status != 422 or not inline:
                raise
            # The line belongs to an older commit and is no longer part of the diff.
            self.github.post_review(api, name, review["pr"], render.review(bugs, {}, marker, self.footer)[0])

    def footer(self, bug: dict) -> str:
        return (f"[Details]({self.config.url}/r/{bug['review_id']}). Wrong? "
                f"Comment `/nonslop false-alarm {short_id(bug['id'])}`.")

    # Comments on a pull request

    def command(self, job: dict) -> None:
        """Strangers get no answer: on a public repository anyone could otherwise make the app post."""
        repo = self.db.one("SELECT * FROM repos WHERE id = ?", job["repo_id"])
        account, asked = self.service.account(job["account_id"]), job["payload"]
        try:
            installation = self.service.check_access(account, repo)
        except Refusal:
            return
        answer = ""
        reader = self.github.reader(installation, repo["id"])
        if not self.github.may_write(reader, repo["name"], asked["login"]):
            return
        if asked["verb"] == "review":
            pull = self.github.pull(reader, repo["name"], job["pr"])
            if pull["state"] == "open":
                self.service.request_review(repo["id"], pull, ASKED + asked["login"])
        elif asked["verb"] == "stop":
            self.queue.cancel(repo["id"], job["pr"], f"{asked['login']} stopped it")
        elif asked["verb"] == "false-alarm":
            answer = self.false_alarm(repo["id"], job["pr"], asked)
        else:
            answer = HELP
        if answer:
            api = self.github.repo(installation, repo["id"], issues="write", pull_requests="write")
            self.github.reply(api, repo["name"], job["pr"], answer, f"<!-- nonslop:command:{job['id']} -->")

    def false_alarm(self, repo_id: int, number: int, asked: dict) -> str:
        found = [bug for bug in self.db.all("SELECT * FROM bugs WHERE repo_id = ? AND pr = ?", repo_id, number)
                 if bug["id"].startswith(f"bug_{asked['word']}")] if BUG_ID.fullmatch(asked["word"]) else []
        if len(found) != 1:
            return "This pull request has no bug with that id. The id is in the last line of each bug's comment."
        if not found[0]["false_alarm"]:
            self.service.set_false_alarm(found[0], asked["login"], True)
        return f"Marked as a false alarm: {render.prose(found[0]['title'])}. It is not reported in this repository again."

    # Chores

    def due(self, name: str, every: float) -> bool:
        """Whether this chore's time has come. Of several workers only one gets a yes."""
        now = time.time()
        with self.db.tx():
            if now - float(self.db.get(f"chore:{name}") or 0) < every:
                return False
            self.db.put(f"chore:{name}", str(now))
        return True

    def chores(self) -> None:
        swept = float("-inf")
        while not self.stopping.is_set():
            try:
                if time.monotonic() - swept > SWEEP_SECONDS:  # each worker looks after its own Docker host
                    self.sweep()
                    self.look()
                    swept = time.monotonic() - (0 if self.ready.is_set() else SWEEP_SECONDS - 30)
                self.do_chores()
            except Exception:
                log.exception("a chore failed and is tried again")
                self.db.close()
                self.stopping.wait(30)
            self.stopping.wait(5)
        self.db.close()

    def look(self) -> None:
        """Checks the Docker host, and leaves what is wrong where the operator's page shows it."""
        found = self.runner.problems()
        for problem in found:
            log.error("reviews wait, because %s", problem)
        self.db.put("problems", json.dumps(found))
        if not found:
            self.ready.set()

    def do_chores(self) -> None:
        self.db.put("chore:heartbeat", str(time.time()))
        if self.github.app() and self.due("poll", POLL_SECONDS if self.config.webhook_mode == "poll" else MISSED_SECONDS):
            try:
                webhooks.poll(self.service)
            except ApiError as error:
                log.warning("GitHub's list of deliveries: %s", error)
        if self.due("deletions", 60):
            maintenance.delete_due(self.service, load_billing(self.service))
        if self.due("daily", 86400):
            try:
                maintenance.daily_backup(self.service)
                maintenance.refresh_plans(self.service, load_billing(self.service))
                maintenance.purge(self.service)
            except Exception:  # a full disk, say: again in an hour, not tomorrow
                self.db.put("chore:daily", str(time.time() - 86400 + 3600))
                raise

    def sweep(self) -> None:
        def running() -> set[str]:
            return {f"{row['id']}.{row['attempts']}" for row in
                    self.db.all("SELECT id, attempts FROM jobs WHERE state = 'running'")}

        try:
            self.runner.sweep(running)
        except RunFailed as failed:
            log.warning("cleaning up after stopped reviews: %s", failed.detail)
