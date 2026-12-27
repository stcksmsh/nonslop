"""The rules of the service: which pull request gets a review, on whose model key, and what a result changes."""
import json
import time
from datetime import UTC, datetime

from .config import MICROS, Config, micros
from .crypto import Vault, load_vault
from .db import Database, new_id, settings_of
from .findings import SHOWN, Report
from .github import GitHub
from .jobs import Queue, still_open

DAY = 86400
GRACE_DAYS = 30
RENEWAL_DAYS = 3  # how long what is left of a paid period may still be used while its renewal is being paid
NEAR_LINES = 3
# Why a review runs. The last two only run the proofs of known bugs again, which costs no model call.
RECHECKS = ("recheck", "merge")
AUTOMATIC = ("opened", "pushed", *RECHECKS)
ASKED = "asked by "


class Refusal(Exception):
    """Why no review runs. `quiet` ones are choices of the account, which need no check on the pull request."""

    def __init__(self, reason: str, quiet: bool = False) -> None:
        super().__init__(reason)
        self.reason, self.quiet = reason, quiet


class NoAccess(Refusal):
    """The app may do nothing at all on this repository, not even say so."""


def from_fork(repo, pull: dict) -> bool:
    return (pull["head"].get("repo") or {}).get("id") != repo["id"]


def month_start(now: float) -> float:
    return datetime.fromtimestamp(now, UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()


def day_start(now: float) -> float:
    return now - now % DAY


def dollars(cost: int) -> str:
    return f"${cost / MICROS:,.2f}"


class Service:
    def __init__(self, config: Config, db: Database | None = None, vault: Vault | None = None) -> None:
        self.config = config
        self.db = db or Database(config.data / "service.db", config.database_url)
        self.vault = vault or load_vault(config)
        self.github = GitHub(config, self.db, self.vault)
        self.queue = Queue(config, self.db)

    def audit(self, account: str | None, actor: str, action: str, detail: str = "") -> None:
        self.db.insert("audit", id=new_id("aud"), account_id=account, actor=actor, action=action, detail=detail[:500],
                       created=time.time())

    # Accounts

    def account(self, account_id: str):
        return self.db.one("SELECT * FROM accounts WHERE id = ?", account_id)

    def save_account(self, owner: dict) -> str:
        kind = "org" if owner.get("type") == "Organization" else "user"
        self.db.run("INSERT INTO accounts (id, github_id, login, kind, created) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT (github_id) DO UPDATE SET login = excluded.login, kind = excluded.kind",
                    new_id("acc"), int(owner["id"]), str(owner["login"]), kind, time.time())
        return self.db.value("SELECT id AS v FROM accounts WHERE github_id = ?", int(owner["id"]))

    def save_repo(self, account_id: str, repo: dict) -> None:
        """Leaves one alone that belongs to another account: what says otherwise may be old. `take_over` asks GitHub."""
        with self.db.tx():
            if self.db.value("SELECT account_id AS v FROM repos WHERE id = ?", int(repo["id"])) not in (None, account_id):
                return
            self.db.run("INSERT INTO repos (id, account_id, name, private, active) VALUES (?, ?, ?, ?, 1) "
                        "ON CONFLICT (id) DO UPDATE SET name = excluded.name, private = excluded.private, active = 1",
                        int(repo["id"]), account_id, str(repo["full_name"]), int(bool(repo["private"])))

    def take_over(self, installation: int, repos: list[dict]) -> None:
        """Lets go of repositories that moved to the owner of this installation, once GitHub confirms it.

        They start empty there: the history belongs to the account they left, and is deleted. It asks GitHub, so it is
        called outside a transaction.
        """
        account = self.db.value("SELECT account_id AS v FROM installations WHERE id = ?", installation)
        for repo in {int(repo["id"]) for repo in repos}:
            old = self.db.value("SELECT account_id AS v FROM repos WHERE id = ?", repo)
            if old in (None, account) or not self.github.reaches(installation, repo):
                continue
            with self.db.tx():
                self.drop_repo(repo, "the repository moved to another owner")
                self.db.run("DELETE FROM repos WHERE id = ? AND account_id = ?", repo, old)

    def drop_repo(self, repo_id: int, reason: str) -> None:
        self.queue.cancel(repo_id, None, reason)
        self.db.run("UPDATE repos SET active = 0 WHERE id = ?", repo_id)

    def drop_all_repos(self, account_id: str, reason: str) -> None:
        for repo in self.db.all("SELECT id FROM repos WHERE account_id = ?", account_id):
            self.drop_repo(repo["id"], reason)

    def installation(self, account_id: str) -> int | None:
        return self.db.value("SELECT id AS v FROM installations WHERE account_id = ? AND state = 'active' "
                             "ORDER BY created DESC", account_id)

    def model_key(self, account) -> str | None:
        return self.vault.open(account["model_key"], f"model_key:{account['id']}") if account["model_key"] else None

    def lends(self, account) -> bool:
        return self.config.plan(account["plan"]).own_key_included and self.config.lends_key

    def budget(self, account, now: float) -> tuple[int | None, float]:
        """What the account may spend on the service's key, and since when its spending counts. None is no limit.

        With paid plans both follow the money: the budget is a share of what was received for the paid period."""
        plan = self.config.plan(account["plan"])
        if not self.lends(account):
            return 0, now
        if self.config.self_hosted:
            return micros(plan.monthly_cap) or None, month_start(now)
        paid = self.db.one("SELECT MIN(since) AS since, until, SUM(cents) AS cents FROM payments WHERE account_id = ? "
                           "AND until = (SELECT MAX(until) FROM payments WHERE account_id = ?) GROUP BY until",
                           account["id"], account["id"])
        if paid is None or paid["cents"] <= 0 or now > paid["until"] + RENEWAL_DAYS * DAY or not plan.seat_price:
            return 0, now
        return micros(plan.monthly_cap + plan.seat_cap * int(paid["cents"]) / (plan.seat_price * 100)), paid["since"]

    def lent(self, account, now: float) -> list[tuple[int, str]]:
        """What is left on the service's key, by each limit, and what to say when it is nothing."""
        cap, since = self.budget(account, now)
        found = []
        if cap is not None:
            found.append((cap - self.spent(account["id"], since),
                          "The model budget of this month is used up. Add your own Anthropic API key to go on."
                          if self.config.self_hosted or cap else
                          "No payment has arrived for the included model budget. Add your own Anthropic API key to go on."))
        if not self.config.self_hosted:
            today = day_start(now)
            found += [(micros(self.config.own_key_account_daily_cap) - self.spent(account["id"], today),
                       "This account has reached its part of the service's model budget for today. Reviews start again at "
                       "midnight UTC, or at once with your own Anthropic API key."),
                      (micros(self.config.own_key_daily_cap) - self.spent(None, today),
                       "The service has reached its model budget for today. Reviews start again at midnight UTC.")]
        return found

    def spent(self, account_id: str | None, since: float) -> int:
        """Spending on the service's own key, of one account or of all."""
        where, args = (" AND account_id = ?", (account_id,)) if account_id else ("", ())
        return int(self.db.value("SELECT COALESCE(SUM(cost), 0) AS v FROM usage WHERE key_source = 'service' "
                                 f"AND created >= ?{where}", since, *args))

    def key_source(self, account, now: float) -> str:
        if account["model_key"]:
            return "account"
        if not self.lends(account):
            raise Refusal("There is no model key. Add your Anthropic API key in the settings.")
        for left, reason in self.lent(account, now):
            if left <= 0:
                raise Refusal(reason)
        return "service"

    def check_seat(self, account, repo, author: dict) -> None:
        """Private repositories of an organization need a paid seat for the author; everything else is free."""
        if self.config.self_hosted or not repo["private"] or account["kind"] == "user":
            return
        if not self.config.plan(account["plan"]).private_org_repos or account["seats_paid"] < 1:
            raise Refusal("Reviews of an organization's private repositories need a paid plan.")
        if author.get("type") == "Bot":
            return
        # Seats beyond the paid number do not count, newest first, so a smaller plan takes effect by itself.
        taken = [row["github_id"] for row in self.db.all(
            "SELECT github_id FROM seats WHERE account_id = ? ORDER BY created, github_id", account["id"])]
        if author["id"] in taken[:account["seats_paid"]]:
            return
        if author["id"] in taken or len(taken) >= account["seats_paid"] or not settings_of(account)["auto_seat"]:
            raise Refusal(f"{author['login']} has no seat. An owner can assign one on the team page.")
        self.db.insert("seats", account_id=account["id"], github_id=author["id"], login=author["login"],
                       assigned_by="automatic", created=time.time())
        self.audit(account["id"], "service", "seat assigned", f"{author['login']}, on their first pull request")

    # Reviews

    def save_pull(self, repo_id: int, pull: dict) -> None:
        state = "merged" if pull.get("merged") or pull.get("merged_at") else pull["state"]
        self.db.run("INSERT INTO pulls (repo_id, number, title, author_id, author, state, head_sha, updated) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (repo_id, number) DO UPDATE SET "
                    "title = excluded.title, state = excluded.state, head_sha = excluded.head_sha, "
                    "updated = excluded.updated", repo_id, pull["number"], str(pull["title"])[:300],
                    pull["user"]["id"], pull["user"]["login"], state, pull["head"]["sha"], time.time())

    def approve(self, repo_id: int, pull: dict) -> None:
        """Someone with write access asked for a review of this commit, so its code may run. The next commit's may not."""
        with self.db.tx():
            self.save_pull(repo_id, pull)
            self.db.run("UPDATE pulls SET approved_sha = head_sha WHERE repo_id = ? AND number = ?", repo_id, pull["number"])

    def check_access(self, account, repo) -> int:
        """The installation that gives the app access to this repository."""
        if account["delete_after"] is not None:
            raise NoAccess("This account is being deleted.", quiet=True)
        installation = self.installation(account["id"])
        if not repo["active"] or installation is None:
            raise NoAccess("The app has no access to this repository.", quiet=True)
        return installation

    def admit(self, account, repo, pull: dict, cause: str, now: float) -> None:
        """Raises a Refusal unless this pull request may be reviewed now. The worker asks again before it starts."""
        self.check_access(account, repo)
        settings, asked = settings_of(account), cause.startswith(ASKED)
        if from_fork(repo, pull):  # another run of old proofs runs the fork's code just the same
            if settings["outside_forks"] == "never":
                raise Refusal("Pull requests from forks are not reviewed.", quiet=not asked)
            if settings["outside_forks"] == "ask" and self.db.value(
                    "SELECT approved_sha AS v FROM pulls WHERE repo_id = ? AND number = ?", repo["id"],
                    pull["number"]) != pull["head"]["sha"]:
                raise Refusal("This pull request comes from a fork. Someone with write access can start the review of this "
                              "commit with a comment that says `/nonslop review`.")
        if cause in RECHECKS:
            return
        if pull.get("draft") and not settings["drafts"] and not asked:
            raise Refusal("Drafts are not reviewed.", quiet=True)
        self.check_seat(account, repo, pull["user"])
        self.key_source(account, now)

    def check_day(self, account, now: float) -> None:
        limit = self.config.plan(account["plan"]).reviews_per_day
        today = self.db.value("SELECT COUNT(*) AS v FROM reviews WHERE account_id = ? AND created >= ? "
                              "AND state <> 'skipped' AND cause NOT IN (?, ?)", account["id"], day_start(now), *RECHECKS)
        if limit and today >= limit:
            raise Refusal(f"The plan's {limit} reviews for today are used up. They start again at midnight UTC.")

    def request_review(self, repo_id: int, pull: dict, cause: str, delay: float = 0) -> str | None:
        """Queues a review of the pull request's head, or records why there is none. `cause` is who or what asked."""
        now, head = time.time(), pull["head"]["sha"]
        with self.db.tx():
            repo = self.db.one("SELECT * FROM repos WHERE id = ?", repo_id)
            account = self.account(repo["account_id"])
            self.save_pull(repo_id, pull)
            same = self.db.one("SELECT id, state FROM reviews WHERE repo_id = ? AND pr = ? AND head_sha = ? "
                               "AND state IN ('queued', 'running', 'done') ORDER BY created DESC",
                               repo_id, pull["number"], head)
            if same and cause != "merge" and (same["state"] != "done" or cause in AUTOMATIC):
                return same["id"]
            self.queue.cancel(repo_id, pull["number"], "a newer review replaced this one")
            review = {"id": new_id("rev"), "account_id": account["id"], "repo_id": repo_id, "pr": pull["number"],
                      "title": str(pull["title"])[:300], "author": pull["user"]["login"], "head_sha": head,
                      "cause": cause, "created": now}
            try:
                self.admit(account, repo, pull, cause, now)
                if cause not in RECHECKS:
                    self.check_day(account, now)
            except NoAccess:
                return None
            except Refusal as refusal:
                if cause == "merge" or refusal.quiet and not self.open_bugs(repo_id, pull["number"]):
                    return None  # with an open bug the new commit needs a check too, or the bug would seem to be gone
                self.db.insert("reviews", **review, state="skipped", reason=refusal.reason, finished=now,
                               open_bugs=still_open(self.db, repo_id, pull["number"]))
                self.queue.add("publish", account["id"], repo_id, pull["number"], review["id"])
                self.recheck_instead(account, repo, pull, cause)
                return review["id"]
            self.db.insert("reviews", **review, state="queued")
            self.queue.add("review", account["id"], repo_id, pull["number"], review["id"], delay)
            return review["id"]

    def recheck_instead(self, account, repo, pull: dict, cause: str) -> None:
        """Without a key, a seat or budget there is no review, but a fixed bug must not keep the check failing for that."""
        if cause in RECHECKS or not self.open_bugs(repo["id"], pull["number"]):
            return
        try:
            self.admit(account, repo, pull, "recheck", time.time())
        except Refusal:
            return
        self.request_review(repo["id"], pull, "recheck", self.config.push_delay)

    def pushed(self, repo_id: int, pull: dict) -> None:
        """A new commit: a whole review, or with reviews on push turned off only another run of the open bugs' proofs."""
        with self.db.tx():
            self.queue.cancel(repo_id, pull["number"], "a newer commit was pushed")
            account = self.account(self.db.value("SELECT account_id AS v FROM repos WHERE id = ?", repo_id))
            if settings_of(account)["on_push"]:
                self.request_review(repo_id, pull, "pushed", self.config.push_delay)
            elif self.open_bugs(repo_id, pull["number"]):
                self.request_review(repo_id, pull, "recheck", self.config.push_delay)
            else:
                self.save_pull(repo_id, pull)

    def close_pull(self, repo_id: int, pull: dict) -> None:
        """A merge settles every open bug: one that is still there has shipped, after a last look at the merged head."""
        with self.db.tx():
            self.save_pull(repo_id, pull)
            self.queue.cancel(repo_id, pull["number"], "the pull request was closed")
            bugs = self.open_bugs(repo_id, pull["number"])
            if not pull.get("merged") or not bugs:
                return
            if all(bug["checked_sha"] == pull["head"]["sha"] for bug in bugs):
                self.ship(repo_id, pull["number"])
            else:
                self.request_review(repo_id, pull, "merge")

    def ship(self, repo_id: int, number: int) -> None:
        """What still fails on the merged commit has shipped. A proof that could not run there says nothing."""
        self.db.run("UPDATE bugs SET state = 'shipped', resolved = ? WHERE repo_id = ? AND pr = ? AND state = 'open' "
                    "AND checked_sha = (SELECT head_sha FROM pulls WHERE repo_id = ? AND number = ?)",
                    time.time(), repo_id, number, repo_id, number)

    def open_bugs(self, repo_id: int, number: int) -> list[dict]:
        rows = self.db.all("SELECT * FROM bugs WHERE repo_id = ? AND pr = ? AND state = 'open'", repo_id, number)
        return [dict(row) | {"proof": json.loads(row["proof"])} for row in rows]

    def bugs_then(self, reviews: list) -> dict[str, list[dict]]:
        """For each review the bugs that were in the pull request when it ended, found by it or by an earlier one.

        One from before the service kept that list shows the bugs it found itself."""
        pulls: dict[tuple[int, int], list[dict]] = {}
        for one in {(review["repo_id"], review["pr"]) for review in reviews}:
            pulls[one] = [dict(row) for row in self.db.all(
                "SELECT * FROM bugs WHERE repo_id = ? AND pr = ? AND false_alarm = 0 ORDER BY created", *one)]
        return {review["id"]: [bug for bug in pulls[review["repo_id"], review["pr"]]
                               if (bug["review_id"] == review["id"] if review["open_bugs"] is None
                                   else bug["id"] in json.loads(review["open_bugs"]))] for review in reviews}

    def apply_rechecks(self, repo_id: int, number: int, head: str, verdicts: dict[str, str]) -> None:
        """`fixed` when the proof passes on the new head. A proof that could not run leaves the bug as it was."""
        now = time.time()
        for bug, verdict in verdicts.items():
            if verdict == "fixed":
                self.db.run("UPDATE bugs SET state = 'fixed', checked_sha = ?, resolved = ? WHERE id = ? AND "
                            "repo_id = ? AND pr = ? AND state = 'open'", head, now, bug, repo_id, number)
            elif verdict == "open":
                self.db.run("UPDATE bugs SET checked_sha = ? WHERE id = ? AND repo_id = ? AND pr = ?",
                            head, bug, repo_id, number)

    def store_result(self, job, review, report: Report, verdicts: dict[str, str], seconds: float) -> bool:
        """Saves all a review found, queues its comments and ends its job in one step: a crash leaves all or nothing.

        False means the job was cancelled or given to another worker meanwhile, and nothing was saved.
        """
        now, head = time.time(), review["head_sha"]
        with self.db.tx():
            if not self.queue.beat(job):
                return False
            self.apply_rechecks(review["repo_id"], review["pr"], head, verdicts)
            muted = {row["fingerprint"] for row in self.db.all(
                "SELECT fingerprint FROM bugs WHERE repo_id = ? AND false_alarm = 1", review["repo_id"])}
            unproven = []
            for finding in report.found:
                if finding["fingerprint"] in muted:
                    continue
                if finding["proof"]["status"] in SHOWN:
                    self.save_bug(review, finding, now)
                else:
                    unproven.append({key: finding[key] for key in ("title", "severity", "file", "line", "why")})
            self.db.run("UPDATE reviews SET state = 'done', unproven = ?, notes = ?, reason = ?, seconds = ?, finished = ?, "
                        "open_bugs = ? WHERE id = ?", json.dumps(unproven), json.dumps(report.notes), report.stopped or None,
                        seconds, now, still_open(self.db, review["repo_id"], review["pr"]), review["id"])
            if review["cause"] == "merge":
                self.ship(review["repo_id"], review["pr"])
            self.queue.add("publish", review["account_id"], review["repo_id"], review["pr"], review["id"])
            self.queue.finish(job)
        return True

    def save_bug(self, review, finding: dict, now: float) -> None:
        """A bug the pull request already has, under this title or a new one on the same lines, is updated in place."""
        known = next((bug for bug in self.db.all(
            "SELECT * FROM bugs WHERE repo_id = ? AND pr = ? AND file = ?", review["repo_id"], review["pr"], finding["file"])
            if bug["fingerprint"] == finding["fingerprint"] or (
                bug["state"] == "open" and bug["line"] and finding["line"]
                and abs(bug["line"] - finding["line"]) <= NEAR_LINES)), None)
        fields = {"title": finding["title"], "severity": finding["severity"], "line": finding["line"],
                  "why": finding["why"], "fix": finding["fix"], "proof": json.dumps(finding["proof"]),
                  "state": "open", "checked_sha": review["head_sha"]}
        if known is None:
            self.db.insert("bugs", id=new_id("bug"), account_id=review["account_id"], repo_id=review["repo_id"],
                           pr=review["pr"], review_id=review["id"], fingerprint=finding["fingerprint"],
                           file=finding["file"], created=now, **fields)
        elif not known["false_alarm"]:
            # A bug that came back is news again, so this review comments on it.
            owner = review["id"] if known["state"] == "fixed" else known["review_id"]
            self.db.run(f"UPDATE bugs SET {', '.join(f'{name} = ?' for name in fields)}, resolved = NULL, review_id = ? "
                        "WHERE id = ?", *fields.values(), owner, known["id"])

    def set_false_alarm(self, bug, actor: str, wrong: bool) -> None:
        """Also has the check of the newest review updated, which may turn green."""
        with self.db.tx():
            self.db.run("UPDATE bugs SET false_alarm = ?, false_alarm_by = ? WHERE id = ?",
                        int(wrong), actor if wrong else None, bug["id"])
            self.audit(bug["account_id"], actor, "false alarm" if wrong else "false alarm taken back",
                       f"{bug['file']}: {bug['title']}")
            if latest := self.db.one("SELECT * FROM reviews WHERE repo_id = ? AND pr = ? AND finished IS NOT NULL "
                                     "AND cause <> 'merge' ORDER BY created DESC", bug["repo_id"], bug["pr"]):
                self.queue.add("publish", latest["account_id"], latest["repo_id"], latest["pr"], latest["id"])

    def numbers(self, account_id: str, repos: set[int]) -> dict:
        """The figures of the overview. Only merged pull requests count towards the share fixed before the merge."""
        rows = [row for row in self.db.all("SELECT repo_id, pr, state, false_alarm FROM bugs WHERE account_id = ?",
                                           account_id) if row["repo_id"] in repos]
        pulls = {(row["repo_id"], row["number"]): row["state"] for row in self.db.all(
            "SELECT repo_id, number, state FROM pulls JOIN repos ON repos.id = pulls.repo_id WHERE account_id = ?",
            account_id)}
        real = [row for row in rows if not row["false_alarm"]]
        merged = [row for row in real if pulls.get((row["repo_id"], row["pr"])) == "merged"]
        settled = [row for row in merged if row["state"] in ("fixed", "shipped")]
        still = [row for row in real if row["state"] == "open" and pulls.get((row["repo_id"], row["pr"])) == "open"]
        fixed = sum(row["state"] == "fixed" for row in settled)
        return {"bugs": len(real), "open": len(still), "alarms": len(rows) - len(real),
                "fixed": fixed, "settled": len(settled), "share": fixed / len(settled) if settled else None}

    # Leaving

    def schedule_deletion(self, account_id: str, actor: str, days: float) -> None:
        with self.db.tx():
            self.db.run("UPDATE accounts SET delete_after = ? WHERE id = ?", time.time() + days * DAY, account_id)
            self.drop_all_repos(account_id, "the account is being deleted")
            self.audit(account_id, actor, "deletion scheduled", f"in {days:g} days")

    def keep_account(self, account_id: str, actor: str) -> None:
        self.db.run("UPDATE accounts SET delete_after = NULL WHERE id = ?", account_id)
        self.audit(account_id, actor, "deletion cancelled")
