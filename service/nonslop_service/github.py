"""GitHub as a GitHub App: installation tokens, pull requests, checks, review comments, sign-in, app creation."""
import json
import re
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import quote, urlencode

from .api import Api, ApiError
from .config import Config, ConfigProblem
from .crypto import Vault, app_jwt
from .db import Database

NAME = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
HUNK = re.compile(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
PERMISSIONS = {"checks": "write", "contents": "read", "issues": "write", "members": "read", "metadata": "read",
               "pull_requests": "write"}
EVENTS = ["check_run", "check_suite", "issue_comment", "pull_request", "repository"]
CAN_WRITE = ("admin", "maintain", "write")
APP_ROW = "github_app"
OPERATOR_ROW = "operator"  # the GitHub id of the person or organization that owns the app
PAGE = 100


@dataclass(frozen=True)
class App:
    id: str
    slug: str
    client_id: str
    client_secret: str = field(repr=False)
    webhook_secret: str = field(repr=False)
    pem: str = field(repr=False)


def checked_name(name: str) -> str:
    if not NAME.fullmatch(name) or {".", ".."} & set(name.split("/")):
        raise ValueError(f"not a repository name: {name!r}")
    return name


def checked_sha(sha: str) -> str:
    if not SHA.fullmatch(sha):
        raise ValueError(f"not a commit id: {sha!r}")
    return sha


def new_lines(patch: str) -> set[int]:
    """The line numbers on the new side of a diff, which are the only lines GitHub takes a comment on."""
    lines, number = set(), 0
    for text in patch.splitlines():
        if match := HUNK.match(text):
            number = int(match[1])
        elif text[:1] in ("+", " ", ""):
            lines.add(number)
            number += 1
    return lines


class GitHub:
    def __init__(self, config: Config, db: Database, vault: Vault) -> None:
        self.config, self.db, self.vault = config, db, vault
        self.tokens: dict[tuple, tuple[str, float]] = {}
        self.lock = threading.Lock()

    # The app itself

    def app(self) -> App | None:
        sealed = self.db.get(APP_ROW)
        return App(**json.loads(self.vault.open(sealed, APP_ROW))) if sealed else None

    def need_app(self) -> App:
        app = self.app()
        if app is None:
            raise ConfigProblem("the GitHub App does not exist yet: open the setup page")
        return app

    def save_app(self, app: App) -> None:
        self.db.put(APP_ROW, self.vault.seal(json.dumps(vars(app)), APP_ROW))

    def manifest(self, name: str) -> dict:
        """What GitHub's create-an-app page needs; without a public address GitHub only keeps the deliveries for us."""
        hook = f"{self.config.url}/webhooks/github" if self.config.webhook_mode == "push" else "https://nonslop.invalid/"
        return {"name": name, "url": self.config.url, "public": not self.config.self_hosted,
                "hook_attributes": {"url": hook, "active": True},
                "redirect_url": f"{self.config.url}/setup/done", "callback_urls": [f"{self.config.url}/login/done"],
                "setup_url": f"{self.config.url}/installed", "setup_on_update": True,
                "request_oauth_on_install": False, "default_permissions": PERMISSIONS, "default_events": EVENTS}

    def finish_manifest(self, code: str) -> App:
        made = Api(self.config.github_api, HEADERS).call("POST", f"/app-manifests/{quote(code, safe='')}/conversions")
        app = App(id=str(made["id"]), slug=made["slug"], client_id=made["client_id"],
                  client_secret=made["client_secret"], webhook_secret=made["webhook_secret"], pem=made["pem"])
        self.save_app(app)
        self.db.put(OPERATOR_ROW, str(made["owner"]["id"]))
        return app

    def as_app(self) -> Api:
        app = self.need_app()
        return Api(self.config.github_api, HEADERS | {"Authorization": f"Bearer {app_jwt(app.id, app.pem)}"})

    def deliveries(self) -> list[dict]:
        return self.as_app().call("GET", f"/app/hook/deliveries?per_page={PAGE}")

    def delivery(self, delivery_id: int) -> dict:
        return self.as_app().call("GET", f"/app/hook/deliveries/{int(delivery_id)}")

    # One repository

    def token(self, installation: int, repo: int, **permissions: str) -> str:
        """A token for one repository with only the named permissions; kept in memory until five minutes before its end."""
        key = (installation, repo, *sorted(permissions.items()))
        with self.lock:
            token, expires = self.tokens.get(key, ("", 0))
        if expires > time.time():
            return token
        made = self.as_app().call("POST", f"/app/installations/{int(installation)}/access_tokens",
                                  body={"repository_ids": [repo], "permissions": permissions})
        with self.lock:
            self.tokens[key] = (made["token"], time.time() + 55 * 60)
        return made["token"]

    def forget_tokens(self) -> None:
        with self.lock:
            self.tokens.clear()

    def repo(self, installation: int, repo: int, **permissions: str) -> Api:
        token = self.token(installation, repo, **permissions)
        return Api(self.config.github_api, HEADERS | {"Authorization": f"Bearer {token}"})

    def reader(self, installation: int, repo: int) -> Api:
        return self.repo(installation, repo, contents="read", pull_requests="read", metadata="read")

    def pull(self, api: Api, name: str, number: int) -> dict:
        return api.call("GET", f"/repos/{checked_name(name)}/pulls/{int(number)}")

    def merge_base(self, api: Api, name: str, base: str, head: str) -> tuple[str, int]:
        """The commit the pull request left from, and how many commits it has since."""
        found = api.call("GET", f"/repos/{checked_name(name)}/compare/{checked_sha(base)}...{checked_sha(head)}?per_page=1")
        return checked_sha(found["merge_base_commit"]["sha"]), int(found["ahead_by"])

    def commentable(self, api: Api, name: str, number: int) -> dict[str, set[int]]:
        lines: dict[str, set[int]] = {}
        for page in range(1, 31):
            files = api.call("GET", f"/repos/{checked_name(name)}/pulls/{int(number)}/files?per_page={PAGE}&page={page}")
            lines.update({file["filename"]: new_lines(file.get("patch") or "") for file in files})
            if len(files) < PAGE:
                break
        return lines

    def may_write(self, api: Api, name: str, login: str) -> bool:
        try:
            found = api.call("GET", f"/repos/{checked_name(name)}/collaborators/{quote(login, safe='')}/permission")
        except ApiError as error:
            if error.status == 404:
                return False
            raise
        return found.get("role_name") in CAN_WRITE or found.get("permission") in CAN_WRITE

    def found_check(self, api: Api, name: str, head: str, external_id: str) -> int | None:
        """The check run of a review whose number was lost when the worker stopped right after making it."""
        found = api.call("GET", f"/repos/{checked_name(name)}/commits/{checked_sha(head)}/check-runs?filter=all&per_page={PAGE}")
        return next((run["id"] for run in found["check_runs"] if run.get("external_id") == external_id), None)

    def save_check(self, api: Api, name: str, run: int | None, /, **fields) -> int:
        path = f"/repos/{checked_name(name)}/check-runs"
        if run:
            return api.call("PATCH", f"{path}/{int(run)}", body=fields)["id"]
        return api.call("POST", path, body=fields)["id"]

    def holds(self, api: Api, path: str, marker: str) -> bool:
        """Whether a review or comment with this marker is there already: a retry must not post twice."""
        page = 1
        while True:
            found = api.call("GET", f"{path}?per_page={PAGE}&page={page}")
            if any(marker in (item.get("body") or "") for item in found):
                return True
            if len(found) < PAGE:
                return False
            page += 1

    def posted_review(self, api: Api, name: str, number: int, marker: str) -> bool:
        return self.holds(api, f"/repos/{checked_name(name)}/pulls/{int(number)}/reviews", marker)

    def post_review(self, api: Api, name: str, number: int, body: str, head: str = "",
                    comments: list[dict] | None = None) -> None:
        """Comments on lines need the commit they are about; a review without them goes to the pull request as it is."""
        lines = {"commit_id": checked_sha(head), "comments": comments} if comments else {}
        api.call("POST", f"/repos/{checked_name(name)}/pulls/{int(number)}/reviews",
                 body={"event": "COMMENT", "body": body, **lines})

    def reply(self, api: Api, name: str, number: int, body: str, marker: str) -> None:
        path = f"/repos/{checked_name(name)}/issues/{int(number)}/comments"
        if not self.holds(api, path, marker):
            api.call("POST", path, body={"body": f"{body}\n\n{marker}"})

    # Sign-in

    def login_url(self, state: str, challenge: str) -> str:
        return f"{self.config.github_url}/login/oauth/authorize?" + urlencode(
            {"client_id": self.need_app().client_id, "redirect_uri": f"{self.config.url}/login/done", "state": state,
             "code_challenge": challenge, "code_challenge_method": "S256"})

    def user_api(self, code: str, verifier: str) -> Api:
        """Trades the sign-in code for a user token. It is used for this one sign-in and never stored."""
        app = self.need_app()
        got = Api(self.config.github_url).call("POST", "/login/oauth/access_token", form={
            "client_id": app.client_id, "client_secret": app.client_secret, "code": code, "code_verifier": verifier,
            "redirect_uri": f"{self.config.url}/login/done"})
        if not got or not got.get("access_token"):
            raise ApiError(400, str((got or {}).get("error_description") or "GitHub did not accept the sign-in"))
        return Api(self.config.github_api, HEADERS | {"Authorization": f"Bearer {got['access_token']}"})

    def listed(self, api: Api, path: str, key: str) -> list[dict]:
        found: list[dict] = []
        for page in range(1, 21):
            batch = api.call("GET", f"{path}?per_page={PAGE}&page={page}")[key]
            found += batch
            if len(batch) < PAGE:
                break
        return found

    def is_org_admin(self, api: Api, org: str) -> bool:
        try:
            found = api.call("GET", f"/user/memberships/orgs/{quote(org, safe='')}")
        except ApiError as error:
            if error.status in (403, 404):
                return False
            raise
        return found.get("role") == "admin" and found.get("state") == "active"
