"""Tests for the service's pages over HTTP: signing in, who sees what, forms from other sites, webhooks, and the set-up.

Run: python3 tests/test_service_web.py
"""
import json
import re
import sys
import time
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

from service_checks import check, main
from service_fakes import BROKEN, FINDING, GOOD, Browser, FakeGitHub, Site, ask

from service.nonslop_service.config import ConfigProblem

VOID = {"meta", "link", "input", "img", "br", "hr"}


class Page(HTMLParser):
    """Collects what is wrong with a page: tags left open, doubled ids, scripts, inline styles, fields without a label."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.wrong: list[str] = []
        self.open: list[str] = []
        self.ids: list[str] = []
        self.labels: list[str] = []
        self.fields: list[str] = []
        self.links: list[str] = []
        self.feed(text)
        self.wrong += [f"left open: {tag}" for tag in self.open]
        self.wrong += [f"twice: {one}" for one in set(self.ids) if self.ids.count(one) > 1]
        self.wrong += [f"no label: {one}" for one in self.fields if one not in self.labels]

    def handle_starttag(self, tag, attrs) -> None:
        has = dict(attrs)
        if tag not in VOID:
            self.open.append(tag)
        if tag in ("script", "style", "iframe") or "style" in has or any(name.startswith("on") for name in has):
            self.wrong.append(f"active: {tag} {has}")
        if "id" in has:
            self.ids.append(has["id"] or "")
        if tag == "label":
            self.labels.append(has.get("for") or "")
        if tag in ("input", "select", "textarea") and has.get("type") != "hidden":
            self.fields.append(has.get("id") or f"{tag} without an id")
        if tag == "a":
            self.links.append(has.get("href") or "")

    def handle_endtag(self, tag) -> None:
        if not self.open or self.open.pop() != tag:
            self.wrong.append(f"badly nested: {tag}")


def looks_right(name: str, person) -> None:
    page = Page(person.text)
    check(f"{name}: the page is sound", not page.wrong and "<h1" in person.text, page.wrong)


def everything(site, login: str, review: str) -> list[str]:
    return [f"/a/{login}{rest}" for rest in ("", "/reviews", f"/reviews/{review}", "/bugs", "/usage", "/team", "/settings",
                                             "/audit", "/export.json", "/audit.csv")]


def test_sign_in(work: Path) -> None:
    site = Site(work)
    _, pull = site.broken(private=True)
    site.drain()
    review = site.db.one("SELECT * FROM reviews")
    person = Browser(site)
    check("the front page is open to all", person.get("/") == 200 and "Sign in" in person.text)
    looks_right("front page", person)
    person.send("GET", f"/r/{review['id']}")
    check("a page of an account sends to the sign-in, and comes back", person.headers.get("location") ==
          f"/login?next=/r/{review['id']}", person.headers)
    person.send("GET", person.headers["location"])
    back = site.github.authorize(person.headers["location"], "olga").removeprefix(site.config.url)
    stranger = Browser(site)
    check("the way back works only in the browser that left", stranger.send("GET", back) == 400 and "session" not in stranger.cookies)
    check("a changed state is refused", person.send("GET", back[:-3] + "abc") == 400, person.status)
    check("signing in opens the page that was asked for", person.get(back) == 200 and pull["title"] in person.text, person.path)
    looks_right("review", person)
    check("the way back works once", Browser(site).send("GET", back) == 400)
    check("the session cookie is not readable by scripts and stays on this site", any(
        re.match(r"session=[^;]+; Path=/; HttpOnly; SameSite=Lax", line) for line in person.set), person.set)
    check("the database holds no session token", person.cookies["session"] not in str([dict(row) for row in site.db.all("SELECT * FROM sessions")]))
    for path in ("/login?next=https://evil.example/", "/login?next=//evil.example/", "/login?next=/%5Cevil.example"):
        other = Browser(site)
        other.send("GET", path)
        other.get(site.github.authorize(other.headers["location"], "olga").removeprefix(site.config.url))
        check(f"a sign-in never ends on another site ({path})", other.path.startswith("/a/olga"), other.path)
    token = person.cookies["session"]
    person.get("/a/olga")
    check("signing out ends the session, not only the cookie", person.post("/logout") == 200 and "session" not in person.cookies)
    person.cookies["session"] = token
    check("the old cookie opens nothing", person.send("GET", "/a/olga") == 303)
    late = Browser(site, "olga")
    site.db.run("UPDATE sessions SET expires = ?", time.time() - 1)
    check("a session ends by itself", late.send("GET", "/a/olga") == 303)
    refused = Browser(site)
    refused.send("GET", "/login")
    check("a person who says no at GitHub gets a page, not an error", refused.send("GET", "/login/done?error=access_denied") in (200, 303, 400)
          and refused.status != 500)
    site.close()


def test_other_tenants(work: Path) -> None:
    """Mallory has an account of her own and tries the ids of olga's in every page and form."""
    site = Site(work, billing=True)
    mine, mine_pull = site.broken(owner="olga", name="calc", private=True)
    theirs = site.project(owner="mallory", name="own")
    site.pull(theirs, author="mallory")
    site.drain()
    review, bug = (site.db.one(f"SELECT t.* FROM {table} t JOIN accounts a ON a.id = t.account_id WHERE a.login = 'olga'")
                   for table in ("reviews", "bugs"))
    olga, mallory = Browser(site, "olga"), Browser(site, "mallory")
    before = site.db.all("SELECT * FROM bugs"), site.db.all("SELECT * FROM jobs"), dict(site.account("olga"))
    for path in [*everything(site, "olga", review["id"]), "/a/olga/billing", f"/r/{review['id']}"]:
        check(f"mallory gets no {path}", mallory.get(path) == 404, mallory.status)
        check(f"its owner does: {path}", olga.get(path) == 200, olga.status)
    check("a review's id under the wrong account is not found", mallory.get(f"/a/mallory/reviews/{review['id']}") == 404)
    looks_right("not found", mallory)
    mallory.get("/a/mallory/settings")
    csrf = mallory.csrf()
    ids = {"review": review["id"], "bug": bug["id"]}
    for owner in ("olga", "mallory"):
        for path in ("reviews/{review}/again", "reviews/{review}/stop", "bugs/{bug}/false-alarm"):
            check(f"mallory cannot post /a/{owner}/{path}", mallory.post(f"/a/{owner}/{path.format(**ids)}", csrf, wrong="1") == 404,
                  mallory.status)
    for path in ("billing/checkout", "billing/portal", "billing/seats", "team/assign", "team/remove", "settings", "key",
                 "key/remove", "delete", "keep"):
        fields = {"plan": "team", "seats": "3", "login": "olga", "person": "1", "key": "sk-ant-api-mallory", "confirm": "olga"}
        check(f"mallory cannot post /a/olga/{path}", mallory.post(f"/a/olga/{path}", csrf, **fields) == 404, mallory.status)
    after = site.db.all("SELECT * FROM bugs"), site.db.all("SELECT * FROM jobs"), dict(site.account("olga"))
    check("nothing of olga's changed", [str([dict(r) for r in x]) if isinstance(x, list) else x for x in before] ==
          [str([dict(r) for r in x]) if isinstance(x, list) else x for x in after])
    check("the operator page is not for customers", mallory.get("/operator") == 404 and olga.get("/operator") == 200)
    looks_right("operator", olga)
    site.db.run("UPDATE jobs SET state = 'failed', error = 'GitHub: PATCH /repos/secret-name' WHERE kind = 'publish'")
    olga.get("/operator")
    check("an operator sees the errors of their own jobs", "secret-name" in olga.text, olga.text)
    site.db.run("DELETE FROM repo_access WHERE user_id = (SELECT id FROM users WHERE login = 'olga')")
    olga.get("/operator")
    check("of others only that one failed", "publish for olga" in olga.text and "secret-name" not in olga.text and "calc" not in olga.text, olga.text)
    site.close()


def test_members_see_their_repositories(work: Path) -> None:
    """In an organization a member sees the repositories GitHub shows them, and no money, people or settings."""
    site = Site(work)
    site.claude.say = {"findings": [FINDING]}
    site.github.user("ann")
    site.github.user("acme", "Organization")
    site.github.admins.add(("acme", "olga"))
    open_repo, secret = (site.github.repo("acme", name, True) for name in ("shared", "secret"))
    for repo in (open_repo, secret):
        repo["base"] = site.github.commit(repo, {"calc.py": GOOD})
    site.deliver(*site.github.install_event("created", site.github.install("acme", open_repo, secret), "olga"))
    for repo in (open_repo, secret):
        site.pull(repo, author="olga")
    site.drain()
    site.github.access[open_repo["id"], "ann"] = "read"
    reviews = {row["repo_id"]: row["id"] for row in site.db.all("SELECT * FROM reviews")}
    bugs = {row["repo_id"]: row["id"] for row in site.db.all("SELECT * FROM bugs")}
    ann, olga = Browser(site, "ann"), Browser(site, "olga")
    for path in ("/a/acme", "/a/acme/reviews", "/a/acme/bugs"):
        check(f"a member sees only their repositories on {path}", ann.get(path) == 200 and "shared" in ann.text and
              "secret" not in ann.text, ann.status)
        check(f"an owner sees both on {path}", olga.get(path) == 200 and "shared" in olga.text and "secret" in olga.text)
    check("a review of a hidden repository is not found", ann.get(f"/a/acme/reviews/{reviews[secret['id']]}") == 404 and
          ann.get(f"/a/acme/reviews/{reviews[open_repo['id']]}") == 200)
    looks_right("a member's review", ann)
    for path in ("usage", "team", "settings", "audit", "export.json", "audit.csv"):
        check(f"/{path} is for owners", ann.get(f"/a/acme/{path}") == 403, ann.status)
    looks_right("owners only", ann)
    ann.get("/a/acme")
    csrf = ann.csrf()
    check("a false alarm needs write access", ann.post(f"/a/acme/bugs/{bugs[open_repo['id']]}/false-alarm", csrf, wrong="1") == 403,
          ann.status)
    check("and is not found in a hidden repository", ann.post(f"/a/acme/bugs/{bugs[secret['id']]}/false-alarm", csrf) == 404)
    check("nor is a review of one", ann.post(f"/a/acme/reviews/{reviews[secret['id']]}/again", csrf) == 404)
    site.github.access[open_repo["id"], "ann"] = "write"
    ann = Browser(site, "ann")
    ann.get(f"/a/acme/reviews/{reviews[open_repo['id']]}")
    check("with it, the bug is marked", ann.post(f"/a/acme/bugs/{bugs[open_repo['id']]}/false-alarm", wrong="1") == 200 and
          site.db.one("SELECT * FROM bugs WHERE id = ?", bugs[open_repo["id"]])["false_alarm"] == 1, ann.status)
    check("who did it is on record", "ann" in str([dict(row) for row in site.db.all("SELECT * FROM audit")]))
    del site.github.access[open_repo["id"], "ann"]
    gone = Browser(site, "ann")
    check("access that GitHub took away is gone at the next sign-in", gone.get("/a/acme") == 404 and gone.get(
        f"/r/{reviews[open_repo['id']]}") == 404)
    site.close()


def test_forms(work: Path) -> None:
    site = Site(work)
    site.broken()
    site.drain()
    bug = site.db.one("SELECT * FROM bugs")
    path = f"/a/olga/bugs/{bug['id']}/false-alarm"
    olga = Browser(site, "olga")
    olga.get("/a/olga/settings")
    csrf = olga.csrf()
    body = f"csrf={csrf}&wrong=1".encode()
    check("a form from another site is refused, even with the token", olga.send("POST", path, body, Origin="https://evil.example") == 403)
    check("so is one that hides where it comes from", olga.send("POST", path, body, Origin="null") == 403)
    check("and one without the token", olga.post(path, "") == 403 and olga.post(path, "x" * len(csrf)) == 403)
    looks_right("refused form", olga)
    check("JSON is not a form", olga.send("POST", path, json.dumps({"csrf": csrf}).encode(), Content_Type="application/json") == 403)
    check("a link does not change anything", olga.send("GET", path) == 405)
    other = Browser(site, "olga")
    other.get("/a/olga")
    check("a token of another session does not fit", olga.post(path, other.csrf()) == 403)
    check("no form got through", site.db.one("SELECT * FROM bugs")["false_alarm"] == 0)
    check("a large form is refused", olga.send("POST", path, b"a" * 200_000) == 413)
    check("another host name leads home", olga.send("GET", "/a/olga?x=1", Host="evil.example") in (302, 303, 307, 308) and
          olga.headers["location"] == f"{site.config.url}/a/olga?x=1", olga.headers)
    check("and takes no form", olga.send("POST", path, body, Host="evil.example") == 421)
    olga.get("/a/olga")
    policy = olga.headers["content-security-policy"]
    check("the browser is told to run nothing", "default-src 'none'" in policy and "script-src" not in policy and "unsafe" not in policy)
    site.close()


def test_settings(work: Path) -> None:
    site = Site(work)
    site.broken()
    site.drain()
    olga = Browser(site, "olga")
    olga.get("/a/olga/settings")
    looks_right("settings", olga)
    check("a login token is not taken as a key", olga.post("/a/olga/key", key="sk-ant-oat01-abc") == 400, olga.status)
    looks_right("refused key", olga)
    olga.get("/a/olga/settings")
    check("a key that Anthropic refuses is not saved", olga.post("/a/olga/key", key="sk-ant-api03-" + "x" * 5 + "\r\nX: y") == 400
          and not site.account("olga")["model_key"], olga.status)
    olga.get("/a/olga/settings")
    key = "sk-ant-api03-" + "customer" * 5
    check("a good key is saved", olga.post("/a/olga/key", key=key) == 200, olga.text[-600:])
    row = site.account("olga")
    check("it is sealed, and no page shows it", key not in str(dict(row)) and row["model_key"].startswith("v1.") and
          key not in olga.text and row["model_key_hint"] in olga.text)
    held = b"".join(path.read_bytes() for path in site.config.data.glob("service.db*"))  # none on Postgres
    check("nor does the database file", key.encode() not in held and (held or site.config.database_url))
    olga.get("/a/olga/export.json")
    check("nor the export", key not in olga.text and row["model_key"] not in olga.text and json.loads(olga.text))
    site.github.user("mallory")
    site.project(owner="mallory", name="own")
    site.db.run("UPDATE accounts SET model_key = ? WHERE login = 'mallory'", row["model_key"])
    try:
        site.service.model_key(site.account("mallory"))
        moved = True
    except ConfigProblem:
        moved = False
    check("a sealed key copied to another account does not open", not moved)
    olga.get("/a/olga/settings")
    check("settings are saved", olga.post("/a/olga/settings", drafts="1", outside_forks="never", model="", review_cap="2.50",
                                           retention_days="30") == 200, olga.text[-500:])
    saved = json.loads(site.account("olga")["settings"])
    check("a box that is not ticked is off, and numbers arrive", saved["on_push"] is False and saved["drafts"] is True and
          saved["outside_forks"] == "never" and saved["review_cap"] == 2.5 and saved["retention_days"] == 30, saved)
    for wrong in ({"review_cap": "nan"}, {"review_cap": "1e9"}, {"retention_days": "-1"}, {"outside_forks": "maybe"},
                  {"model": "gpt-9"}, {"retention_days": "99999"}):
        fields = {"outside_forks": "ask", "model": "", "review_cap": "", "retention_days": ""} | wrong
        olga.get("/a/olga/settings")
        check(f"a wrong value is refused: {wrong}", olga.post("/a/olga/settings", **fields) == 400, olga.status)
    check("and leaves the settings alone", json.loads(site.account("olga")["settings"]) == saved)
    olga.get("/a/olga/settings")
    check("the key can be removed", olga.post("/a/olga/key/remove") == 200 and not site.account("olga")["model_key"])
    site.close()


def test_hostile_text(work: Path) -> None:
    """Titles, file names and the engine's words come from strangers; the pages show them as text."""
    site = Site(work)
    evil = '"><script>alert(1)</script><img src=x onerror=alert(2)>{user}{0}'
    site.claude.say = {"findings": [{**FINDING, "title": evil, "why": f"{evil}\n\n```\n</pre>{evil}"}]}
    repo = site.project()
    site.pull(repo, title=evil)
    site.drain()
    olga = Browser(site, "olga")
    review = site.db.value("SELECT id AS v FROM reviews")
    for path in ("", "/reviews", f"/reviews/{review}", "/bugs", "/audit"):
        check(f"hostile text on {path or '/'} stays text", olga.get(f"/a/olga{path}") == 200 and "<script" not in olga.text
              and "<img src=x" not in olga.text, olga.status)
        looks_right(f"hostile text on {path or '/'}", olga)
    olga.get(f"/a/olga/reviews/{review}")
    check("and is shown whole", "&lt;script&gt;alert(1)&lt;/script&gt;" in olga.text and "{user}{0}" in olga.text)
    site.db.run("UPDATE repos SET name = '=cmd|calc' WHERE id = ?", repo["id"])
    site.service.audit(site.account("olga")["id"], "=HYPERLINK(1)", "@SUM(1)", "+1")
    olga.get("/a/olga/audit.csv")
    check("the table file holds no formulas", not re.search(r'(^|,)"?[=+@-]', olga.text, re.M), olga.text)
    for path in ("/login?next=%0d%0aSet-Cookie:%20a=b", "/a/%0d%0aX:%20y", "/a/olga/reviews?page=-1", "/a/olga/reviews?page=x",
                 "/a/olga/bugs?show=%27", "/a/olga?said=%3Cscript%3E", "/static/..%2fconfig.py", "/static/../config.py", "//evil.example/x"):
        check(f"no trouble from {path}", olga.send("GET", path) < 500 and "x" not in [k for k in olga.headers if k == "x"]
              and "a=b" not in olga.headers.get("set-cookie", ""), olga.status)
    site.close()


def test_webhooks_over_http(work: Path) -> None:
    site = Site(work)
    repo = site.project()
    event, payload = site.github.pull_event("opened", repo, site.github.open_pull(
        repo, "olga", repo["base"], site.github.commit(repo, {"calc.py": BROKEN}, repo["base"])))
    raw = json.dumps(payload).encode()
    url = f"{site.config.url}/webhooks/github"
    good = {"X-GitHub-Event": event, "X-GitHub-Delivery": "one", "X-Hub-Signature-256": site.github.sign(raw),
            "Content-Type": "application/json", "Host": "10.0.0.1"}

    def jobs():
        return site.db.value("SELECT COUNT(*) AS v FROM jobs")

    for name, changes, body in (("no signature", {"X-Hub-Signature-256": ""}, raw), ("a wrong one", {"X-Hub-Signature-256": "sha256=" + "0" * 64}, raw),
                                ("a changed body", {}, raw + b" "), ("letters that are not ASCII", {"X-Hub-Signature-256": "sha256=\u00e4"}, raw)):
        status = ask(url, "POST", body, good | changes)[0]
        check(f"a webhook with {name} is refused", status in (400, 401, 403) and jobs() == 0, status)
    check("a signed one is taken", ask(url, "POST", raw, good)[0] in (200, 202) and jobs() == 1)
    check("the same one again changes nothing", ask(url, "POST", raw, good)[0] in (200, 202) and jobs() == 1)
    check("nor under another delivery number", ask(url, "POST", raw, good | {"X-GitHub-Delivery": "two"})[0] in (200, 202) and jobs() == 1)
    for body in (b"[]", b"null", b"{", b'{"action": 1}', b'{"action": "opened", "pull_request": [], "repository": 5, "installation": {"id": "x"}}'):
        status = ask(url, "POST", body, good | {"X-Hub-Signature-256": site.github.sign(body), "X-GitHub-Delivery": body.decode()[:9]})[0]
        check(f"a signed payload that makes no sense is no crash: {body[:20]!r}", status < 500, status)
    check("Stripe's address does not exist without billing", ask(f"{site.config.url}/webhooks/stripe", "POST", b"{}")[0] == 404)
    site.close()


def test_setup(work: Path) -> None:
    from service.nonslop_service import auth, github
    from service.nonslop_service.config import ConfigProblem
    site = Site(work)
    site.db.run("DELETE FROM kv")
    site.github.users.clear()
    site.github.user("olga")
    owner = Browser(site)
    check("before the app exists the front page says what to do", owner.get("/") == 200 and "nonslop_service setup-link" in owner.text)
    looks_right("front page without an app", owner)
    check("the set-up is closed without its link", owner.get("/setup") in (403, 404) and owner.get("/setup?token=wrong") in (403, 404), owner.status)
    looks_right("closed set-up", owner)
    old, link = (auth.setup_link(site.service).partition("token=")[2] for _ in range(2))
    check("a new link ends the one before it", Browser(site).get(f"/setup?token={old}") == 403)
    check("the link is stored as a hash only", link not in str([dict(row) for row in site.db.all("SELECT * FROM kv")]))
    check("its link opens it and leaves the address bar", owner.get(f"/setup?token={link}") == 200 and owner.path == "/setup")
    check("the link works once", Browser(site).get(f"/setup?token={link}") == 403)
    late, late_link = Browser(site), auth.setup_link(site.service).partition("token=")[2]
    soon, auth.SETUP_SECONDS = auth.SETUP_SECONDS, -1
    stale = auth.setup_link(site.service).partition("token=")[2]
    auth.SETUP_SECONDS = soon
    check("and not after its hour", late.get(f"/setup?token={stale}") == 403 and late.get(f"/setup?token={late_link}") == 403)
    late.get(f"/setup?token={auth.setup_link(site.service).partition('token=')[2]}")
    check("a second person with a link got in before there was an app", late.status == 200, late.status)
    late_state = late.text.partition("/settings/apps/new?state=")[2].partition('"')[0]
    looks_right("set-up", owner)
    state = owner.text.partition("/settings/apps/new?state=")[2].partition('"')[0]
    asked = json.loads(unescape(owner.text.partition('name="manifest" value="')[2].partition('"')[0]))
    check("the form asks GitHub for a private app with these rights", asked.get("public") is False and
          asked["default_permissions"] == github.PERMISSIONS, asked)
    check("a stranger cannot finish it", Browser(site).get(f"/setup/done?code=good-code&state={state}") in (400, 403, 404))
    check("nor a wrong state", owner.send("GET", "/setup/done?code=good-code&state=x") in (400, 403))
    owner.send("GET", f"/setup/done?code=good-code&state={state}")
    check("GitHub's answer creates the app and leads to its installation", owner.status == 303 and
          owner.headers["location"].endswith("/installations/new") and site.service.github.app(), (owner.status, owner.headers))
    stored = str([dict(row) for row in site.db.all("SELECT * FROM kv")])
    check("its secrets are sealed", "PRIVATE KEY" not in stored and FakeGitHub.WEBHOOK_SECRET not in stored)
    check("a set-up that was open meanwhile cannot replace the app", late.get("/setup") == 403 and
          late.send("GET", f"/setup/done?code=good-code&state={late_state}") == 403, late.status)
    try:
        auth.setup_link(site.service)
        check("no more links once an app exists", False)
    except ConfigProblem as problem:
        check("no more links once an app exists", "already" in str(problem))
    site.github.user("mallory")
    check("a signed-in stranger cannot change the app", Browser(site, "mallory").get("/setup") == 403)
    olga = Browser(site, "olga")
    check("the operator can", olga.get("/setup") == 200 and "There is an app already" in olga.text, olga.status)
    looks_right("changing the app", olga)
    state = olga.text.partition("/settings/apps/new?state=")[2].partition('"')[0]
    check("and finish it", olga.send("GET", f"/setup/done?code=good-code&state={state}") == 303, olga.status)
    site.close()


def test_health(work: Path) -> None:
    site = Site(work)
    url = site.config.url
    check("alive", ask(f"{url}/healthz")[0] == 200)
    check("not ready while no worker reports", ask(f"{url}/readyz")[0] == 503)
    site.worker.do_chores()
    check("ready with one", ask(f"{url}/readyz", headers={"Host": "10.0.0.7"})[0] == 200, ask(f"{url}/readyz"))
    olga = Browser(site, "olga")
    site.db.put("problems", json.dumps(["the image nonslop-runner is missing"]))
    check("the operator sees what is wrong", olga.get("/operator") == 200 and "nonslop-runner is missing" in olga.text)
    site.close()


def test_plain_reader(work: Path) -> None:
    """Every link on every page leads somewhere, for an account with everything and for an empty one."""
    site = Site(work, billing=True)
    site.broken()
    site.drain()
    site.project(owner="nina", name="empty")
    for login in ("olga", "nina"):
        person = Browser(site, login)
        seen, todo = set(), [f"/a/{login}", "/", "/pricing"]
        while todo:
            path = todo.pop()
            if path in seen or not path.startswith("/"):
                continue
            seen.add(path)
            check(f"{login}: {path} opens", person.get(path) == 200, person.status)
            if person.headers.get("content-type", "").startswith("text/html"):
                looks_right(f"{login}: {path}", person)
                todo += [link.partition("#")[0] for link in Page(person.text).links if not link.startswith("/login")]
        check(f"{login}: the walk covered the pages", len(seen) > 8, seen)
    site.close()


if __name__ == "__main__":
    sys.exit(main("service-web-", globals()))
