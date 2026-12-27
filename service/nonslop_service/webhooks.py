"""What GitHub tells the app: each signed delivery takes effect once, in one transaction with the record of it."""
import json
import logging
import re
import time

from .core import GRACE_DAYS, Service
from .crypto import digest

log = logging.getLogger(__name__)
COMMAND = re.compile(r"/nonslop\s+(review|stop|false-alarm|help)\b[ \t]*(\S*)")
MAX_WAITING_COMMANDS = 20  # for one repository
MAX_WAITING_EACH = 3  # for one person there
INSIDERS = ("OWNER", "MEMBER", "COLLABORATOR")
OPENS = ("opened", "reopened", "ready_for_review")
BY = "GitHub"


class BadPayload(Exception):
    """A signed delivery without the fields GitHub documents."""


def receive(service: Service, event: str, delivery: str, body: bytes | str) -> str:
    """Handles a delivery whose sender is already proven: `done`, `repeat` or `ignored`.

    GitHub's signature does not cover the delivery id, so a replay can carry a new one. The hash of the payload stops that,
    and is the same for a delivery that was pushed and one that `poll` fetched.
    """
    try:
        payload = json.loads(body)
    except ValueError as error:
        raise BadPayload("not JSON") from error
    db, mark = service.db, digest(json.dumps(payload, sort_keys=True))
    if event in HANDLERS:
        try:
            if installed := payload.get("installation"):
                named = [*(payload.get("repositories") or ()), *(payload.get("repositories_added") or ())]
                service.take_over(int(installed["id"]), named + [one for one in (payload.get("repository"),) if one])
        except (KeyError, TypeError, AttributeError, ValueError) as error:
            raise BadPayload(f"{event}: missing or wrong field {error}") from error
    with db.tx():
        if db.one("SELECT digest FROM deliveries WHERE digest = ? OR delivery = ?", mark, delivery):
            return "repeat"
        db.insert("deliveries", digest=mark, delivery=delivery, received=time.time())
        if event not in HANDLERS:
            return "ignored"
        try:
            HANDLERS[event](service, payload)
        except (KeyError, TypeError, AttributeError, ValueError) as error:
            raise BadPayload(f"{event}: missing or wrong field {error}") from error
    return "done"


def gone(installation: int) -> str:
    return f"gone:{installation}"


def known_account(service: Service, payload: dict) -> str | None:
    """The account a repository event belongs to. One we never heard of is added: its first delivery may have been lost."""
    installation = int(payload["installation"]["id"])
    row = service.db.one("SELECT account_id, state FROM installations WHERE id = ?", installation)
    if row:
        return row["account_id"] if row["state"] == "active" else None
    if service.db.get(gone(installation)):
        return None
    account = service.save_account(payload["repository"]["owner"])
    service.db.insert("installations", id=installation, account_id=account, state="active", created=time.time())
    return account


def known_repo(service: Service, payload: dict) -> int | None:
    account = known_account(service, payload)
    if account is None:
        return None
    service.save_repo(account, payload["repository"])
    return service.db.value("SELECT id AS v FROM repos WHERE id = ? AND account_id = ?", int(payload["repository"]["id"]),
                            account)


def on_installation(service: Service, payload: dict) -> None:
    db, action, installation = service.db, payload["action"], int(payload["installation"]["id"])
    row = db.one("SELECT account_id, state FROM installations WHERE id = ?", installation)
    if action in ("deleted", "suspend"):
        if row is None:
            if action == "deleted":  # what is said of it later happened before, and must not bring it back
                db.put(gone(installation), str(time.time()))
            return
        db.run("UPDATE installations SET state = ? WHERE id = ?", "deleted" if action == "deleted" else "suspended",
               installation)
        service.drop_all_repos(row["account_id"], "the app was removed from this account")
        if action == "deleted" and service.installation(row["account_id"]) is None:
            service.schedule_deletion(row["account_id"], BY, GRACE_DAYS)
        return
    if db.get(gone(installation)) or (row and row["state"] not in ("active", "suspended" if action == "unsuspend" else "")):
        return  # an old delivery: GitHub gives an app that is added again a new number
    account = service.save_account(payload["installation"]["account"])
    db.run("INSERT INTO installations (id, account_id, state, created) VALUES (?, ?, 'active', ?) "
           "ON CONFLICT (id) DO UPDATE SET state = 'active'", installation, account, time.time())
    if action == "created":
        service.audit(account, payload["sender"]["login"], "app installed")
    if (service.account(account)["delete_after"] or 0) > time.time():
        service.keep_account(account, payload["sender"]["login"])
    for repo in payload.get("repositories") or ():
        service.save_repo(account, repo)
    if action == "unsuspend":
        db.run("UPDATE repos SET active = 1 WHERE account_id = ?", account)


def on_installation_repositories(service: Service, payload: dict) -> None:
    row = service.db.one("SELECT account_id FROM installations WHERE id = ? AND state = 'active'",
                         int(payload["installation"]["id"]))
    if row is None:
        return
    for repo in payload.get("repositories_added") or ():
        service.save_repo(row["account_id"], repo)
    for repo in payload.get("repositories_removed") or ():
        if service.db.one("SELECT id FROM repos WHERE id = ? AND account_id = ?", int(repo["id"]), row["account_id"]):
            service.drop_repo(int(repo["id"]), "the app was removed from this repository")


def on_repository(service: Service, payload: dict) -> None:
    repo = known_repo(service, payload)
    if repo is not None and payload["action"] == "deleted":
        service.drop_repo(repo, "the repository was deleted")


def on_pull_request(service: Service, payload: dict) -> None:
    action, pull = payload["action"], payload["pull_request"]
    if action not in (*OPENS, "synchronize", "closed"):
        return
    repo = known_repo(service, payload)
    if repo is None:
        return
    if action == "closed":
        service.close_pull(repo, pull)
    elif action == "synchronize":
        service.pushed(repo, pull)
    else:
        service.request_review(repo, pull, "opened")


def ask(service: Service, repo: int | None, number: int, login: str, verb: str, word: str = "", insider: bool = True) -> None:
    """Queues what a person asked for. The worker asks GitHub whether they may write to the repository first.

    `insider` is false for people GitHub does not count to the repository. They have a limit of their own, so that they
    cannot take the place of those who may ask.
    """
    if repo is None:
        return
    waiting = [json.loads(row["payload"]) for row in service.db.all(
        "SELECT payload FROM jobs WHERE repo_id = ? AND kind = 'command' AND state = 'queued'", repo)]
    if sum(one["login"] == login for one in waiting) >= MAX_WAITING_EACH or \
            sum(one["insider"] == insider for one in waiting) >= MAX_WAITING_COMMANDS:
        return
    seen = service.db.value("SELECT head_sha AS v FROM pulls WHERE repo_id = ? AND number = ?", repo, int(number))
    account = service.db.value("SELECT account_id AS v FROM repos WHERE id = ?", repo)
    service.queue.add("command", account, repo, int(number), verb=verb, word=word[:60], login=login, insider=insider, head=seen)


def on_issue_comment(service: Service, payload: dict) -> None:
    issue, sender = payload["issue"], payload["sender"]
    if payload["action"] != "created" or not issue.get("pull_request") or sender.get("type") == "Bot":
        return
    if match := COMMAND.match(str(payload["comment"]["body"]).lstrip()):
        ask(service, known_repo(service, payload), issue["number"], sender["login"], match[1], match[2],
            payload["comment"].get("author_association") in INSIDERS)


def on_check(service: Service, payload: dict) -> None:
    """Someone pressed Re-run on GitHub. A fork's pull request is not listed there and needs the comment instead."""
    if payload["action"] != "rerequested":
        return
    app = service.github.app()
    check = payload.get("check_run") or payload["check_suite"]
    if app and str(check["app"]["id"]) == app.id:
        repo = known_repo(service, payload)
        for pull in check["pull_requests"][:MAX_WAITING_EACH]:
            ask(service, repo, pull["number"], payload["sender"]["login"], "review")


def on_authorization(service: Service, payload: dict) -> None:
    if payload["action"] == "revoked":
        service.db.run("DELETE FROM sessions WHERE user_id IN (SELECT id FROM users WHERE github_id = ?)",
                       int(payload["sender"]["id"]))


HANDLERS = {"installation": on_installation, "installation_repositories": on_installation_repositories,
            "repository": on_repository, "pull_request": on_pull_request, "issue_comment": on_issue_comment,
            "check_run": on_check, "check_suite": on_check, "github_app_authorization": on_authorization}


def poll(service: Service) -> int:
    """For a host GitHub cannot reach: fetches the deliveries GitHub kept and handles the new ones, oldest first."""
    handled = 0
    for item in reversed(service.github.deliveries()):
        if service.db.one("SELECT digest FROM deliveries WHERE delivery = ?", str(item["guid"])):
            continue
        full = service.github.delivery(item["id"])
        body = json.dumps(full["request"]["payload"], sort_keys=True)
        try:
            receive(service, str(item["event"]), str(item["guid"]), body)
        except BadPayload as error:
            service.db.insert("deliveries", digest=digest(body), delivery=str(item["guid"]), received=time.time())
            log.warning("skipped a delivery from GitHub: %s", error)
        handled += 1
    return handled
