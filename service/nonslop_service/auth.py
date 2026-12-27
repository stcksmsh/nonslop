"""Who is asking: sign-in through GitHub, sessions, and which accounts and repositories a person may see.

GitHub decides the access, and it is copied once per sign-in. The user's token is dropped right after, so a leaked database
opens nothing at GitHub. The price is that someone removed on GitHub keeps their access here until the session ends.
"""
import hashlib
import json
import secrets
import time

from .api import Api
from .core import Service
from .crypto import b64, digest
from .config import ConfigProblem
from .github import APP_ROW, OPERATOR_ROW
from .webhooks import gone

SESSION_SECONDS = 24 * 3600
LOGIN_SECONDS = 600
SETUP_SECONDS = 3600
SETUP_ROW = "setup"
SETUP_COMMAND = "docker compose -f service/compose.yaml exec web python3 -m nonslop_service setup-link"


# Cookies

def cookie(service: Service, name: str, value: str, seconds: int) -> tuple[str, str]:
    """`__Host-` makes browsers refuse one that a sibling domain has set."""
    secure = "; Secure" if service.config.secure else ""
    return ("Set-Cookie", f"{cookie_name(service, name)}={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={seconds}{secure}")


def cookie_name(service: Service, name: str) -> str:
    return f"__Host-{name}" if service.config.secure else name


def seal_cookie(service: Service, name: str, seconds: int, **values: str) -> tuple[str, str]:
    text = json.dumps(values | {"until": time.time() + seconds})
    return cookie(service, name, service.vault.seal(text, f"cookie:{name}"), seconds)


def open_cookie(service: Service, name: str, cookies: dict[str, str]) -> dict | None:
    try:
        values = json.loads(service.vault.open(cookies.get(cookie_name(service, name), ""), f"cookie:{name}"))
    except ConfigProblem:
        return None
    return values if values["until"] > time.time() else None


# First set-up

def setup_link(service: Service) -> str:
    """The address that creates the GitHub App. It works once and for an hour, and only its hash is kept.

    It goes to the terminal of whoever runs the command and never to a log, which more people can read.
    """
    if service.github.app():
        raise ConfigProblem(f"there is an app already: its owner signs in and opens {service.config.url}/setup to change it. "
                            "If GitHub no longer has the app, run forget-app first")
    token = secrets.token_urlsafe(24)
    service.db.put(SETUP_ROW, json.dumps({"hash": digest(token), "until": time.time() + SETUP_SECONDS}))
    return f"{service.config.url}/setup?token={token}"


def use_setup_link(service: Service, token: str) -> bool:
    db = service.db
    with db.tx():
        kept = json.loads(db.get(SETUP_ROW) or "null")
        if not kept or kept["hash"] != digest(token) or kept["until"] < time.time() or service.github.app():
            return False
        db.run("DELETE FROM kv WHERE name = ?", SETUP_ROW)
        return True


def may_set_up(service: Service, user: dict | None) -> bool:
    """Until there is an app, whoever has the set-up cookie. After that only its owner: a new app takes over the service."""
    return service.github.app() is None or (user is not None and is_operator(service, user))


def forget_app(service: Service) -> None:
    with service.db.tx():
        service.db.run("DELETE FROM kv WHERE name IN (?, ?)", APP_ROW, OPERATOR_ROW)
        service.audit(None, "operator", "app forgotten")


# Signing in

def local(path: str) -> str:
    """Where to go after the sign-in: a page of this site or the front page, never another site."""
    fine = path.startswith("/") and not path.startswith("//") and "\\" not in path and path.isprintable()
    return path if fine else "/"


def begin(service: Service, after: str) -> tuple[str, tuple[str, str]]:
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = b64(hashlib.sha256(verifier.encode()).digest())
    return (service.github.login_url(state, challenge),
            seal_cookie(service, "login", LOGIN_SECONDS, state=state, verifier=verifier, next=local(after)))


def finish(service: Service, code: str, verifier: str) -> str:
    """Trades GitHub's code for a session and returns its token."""
    api = service.github.user_api(code, verifier)
    me = api.call("GET", "/user")
    seen = read_access(service, api, me)
    token = secrets.token_urlsafe(32)
    for found, _, repos in seen:
        service.take_over(int(found["id"]), repos)
    with service.db.tx():
        user = save_user(service, me)
        save_access(service, user, me, seen)
        now = time.time()
        service.db.insert("sessions", token_hash=digest(token), user_id=user, csrf=secrets.token_urlsafe(24),
                          created=now, expires=now + SESSION_SECONDS)
    return token


def read_access(service: Service, api: Api, me: dict) -> list[tuple[dict, str, list[dict]]]:
    """Each installation the person can reach, their role in it, and the repositories they can see there."""
    seen = []
    for found in service.github.listed(api, "/user/installations", "installations"):
        owner = found["account"]
        if found.get("suspended_at") or "login" not in owner:
            continue
        if owner["type"] == "Organization":
            role = "owner" if service.github.is_org_admin(api, owner["login"]) else "member"
        else:
            role = "owner" if owner["id"] == me["id"] else "member"
        repos = service.github.listed(api, f"/user/installations/{int(found['id'])}/repositories", "repositories")
        seen.append((found, role, repos))
    return seen


def save_user(service: Service, me: dict) -> str:
    now = time.time()
    service.db.run("INSERT INTO users (id, github_id, login, created, last_login) VALUES (?, ?, ?, ?, ?) "
                   "ON CONFLICT (github_id) DO UPDATE SET login = excluded.login, last_login = excluded.last_login",
                   f"usr_{secrets.token_hex(10)}", int(me["id"]), str(me["login"]), now, now)
    return service.db.value("SELECT id AS v FROM users WHERE github_id = ?", int(me["id"]))


def save_access(service: Service, user: str, me: dict, seen: list[tuple[dict, str, list[dict]]]) -> None:
    """Replaces what the person may see. Adds accounts whose installation event has not come yet, so nobody waits for it."""
    db = service.db
    db.run("DELETE FROM memberships WHERE user_id = ?", user)
    db.run("DELETE FROM repo_access WHERE user_id = ?", user)
    for found, role, repos in seen:
        row = db.one("SELECT account_id, state FROM installations WHERE id = ?", int(found["id"]))
        if row is None and db.get(gone(int(found["id"]))):
            continue
        account = service.save_account(found["account"])
        if row is None:
            db.insert("installations", id=int(found["id"]), account_id=account, state="active", created=time.time())
            service.audit(account, str(me["login"]), "app installed")
        leaving = service.account(account)["delete_after"] is not None
        grant(service, user, account, role)
        for repo in repos:
            if not leaving and (row is None or row["state"] == "active"):
                service.save_repo(account, repo)
            if db.one("SELECT id FROM repos WHERE id = ? AND account_id = ?", int(repo["id"]), account):
                write = bool((repo.get("permissions") or {}).get("push"))
                db.run("INSERT INTO repo_access (user_id, repo_id, can_write) VALUES (?, ?, ?) "
                       "ON CONFLICT DO NOTHING", user, int(repo["id"]), int(write))
    # Their own account stays theirs after the app is gone, so they can still export or delete what is kept.
    if own := db.value("SELECT id AS v FROM accounts WHERE github_id = ? AND kind = 'user'", int(me["id"])):
        grant(service, user, own, "owner")
        db.run("DELETE FROM repo_access WHERE user_id = ? AND repo_id IN (SELECT id FROM repos WHERE account_id = ?)",
               user, own)
        db.run("INSERT INTO repo_access (user_id, repo_id, can_write) SELECT ?, id, 1 FROM repos WHERE account_id = ?",
               user, own)


def grant(service: Service, user: str, account: str, role: str) -> None:
    service.db.run("INSERT INTO memberships (user_id, account_id, role) VALUES (?, ?, ?) "
                   "ON CONFLICT (user_id, account_id) DO UPDATE SET role = excluded.role", user, account, role)


def end(service: Service, cookies: dict[str, str]) -> None:
    if token := cookies.get(cookie_name(service, "session")):
        service.db.run("DELETE FROM sessions WHERE token_hash = ?", digest(token))


# What the signed-in person may see

def session_user(service: Service, cookies: dict[str, str]) -> dict | None:
    token = cookies.get(cookie_name(service, "session"))
    row = token and service.db.one("SELECT users.*, sessions.csrf FROM sessions JOIN users ON users.id = sessions.user_id "
                                   "WHERE token_hash = ? AND expires > ?", digest(token), time.time())
    return dict(row) if row else None


def accounts_of(service: Service, user: dict) -> list[dict]:
    return [dict(row) for row in service.db.all(
        "SELECT accounts.*, memberships.role FROM accounts JOIN memberships ON memberships.account_id = accounts.id "
        "WHERE user_id = ? ORDER BY lower(login)", user["id"])]


def account_of(service: Service, user: dict, login: str) -> dict | None:
    return next((one for one in accounts_of(service, user) if one["login"].lower() == login.lower()), None)


def repos_of(service: Service, user: dict, account: dict) -> dict[int, dict]:
    return {row["id"]: dict(row) for row in service.db.all(
        "SELECT repos.*, repo_access.can_write FROM repos JOIN repo_access ON repo_access.repo_id = repos.id "
        "WHERE user_id = ? AND account_id = ? ORDER BY lower(name)", user["id"], account["id"])}


def is_operator(service: Service, user: dict) -> bool:
    """The owner of the GitHub App: a person, or the owners of the organization it belongs to."""
    operator = service.db.get(OPERATOR_ROW)
    return operator is not None and (str(user["github_id"]) == operator or any(
        str(one["github_id"]) == operator and one["role"] == "owner" for one in accounts_of(service, user)))
