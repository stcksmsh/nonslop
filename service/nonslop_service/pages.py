"""The pages and endpoints that need no account: front page, prices, sign-in, first set-up, health and webhooks."""
import hmac
import json
import logging
import secrets
import time
from pathlib import Path
from urllib.parse import quote

from . import auth, webhooks
from .api import ApiError
from .config import ConfigProblem
from .core import Service, dollars
from .crypto import github_signature_ok, stripe_signature_ok
from .pulls import checked_name
from .views import NAME, PLACEHOLDER, ago, badge, code, count, empty, home, labelled, link, page, row, rows, table, text_input, tiles
from .web import Http, Request, Response, Safe, Site, html, redirect, route

log = logging.getLogger(__name__)
WORKER_SILENT = 600
STATIC = Path(__file__).parent / "static"
TYPES = {"style.css": "text/css; charset=utf-8", "favicon.svg": "image/svg+xml", "mark.svg": "image/svg+xml"}
JSON = "application/json"


def install_url(site: Site) -> str:
    return f"{site.service.config.github_url}/apps/{quote(site.service.github.need_app().slug)}/installations/new"


# Front page

@route("GET", "/", "public")
def front(site: Site, request: Request) -> Response | Safe:
    if site.service.github.app() is None:
        return page(request, "One step left", html(
            "<p>This service has no GitHub App yet. On the machine it runs on, this command prints the address of the "
            "set-up page. The address works once, and for an hour:</p>\n{command}", command=code(auth.SETUP_COMMAND)))
    if request.user is None:
        return welcome(site, request)
    accounts = auth.accounts_of(site.service, request.user)
    if len(accounts) == 1 and not request.query.get("all"):
        return redirect(home(accounts[0]))
    add = html('<p><a class="button" href="{to}">Add {name} on GitHub</a></p>\n', to=install_url(site), name=NAME)
    if not accounts:
        return page(request, "Pick your repositories", html(
            "<p>Nothing is connected yet. Add the app to your GitHub account or organization and choose the repositories "
            "it may read. It reviews pull requests in those and sees nothing else.</p>\n"), add,
            html("<p>Did somebody else add it already? Then your GitHub account cannot see any of the chosen repositories. "
                 "Access is read when you sign in, so sign out and in again after it changed.</p>\n"))
    return page(request, "Accounts", rows([
        row(link(home(one), one["login"]), ["Organization" if one["kind"] == "org" else "Personal account",
                                            "You are an owner" if one["role"] == "owner" else "Member"])
        for one in accounts]), add)


def welcome(site: Site, request: Request) -> Safe:
    selling = not site.service.config.self_hosted
    return page(
        request, NAME,
        html("<p>{name} reads each pull request, looks for bugs, and then has to prove them: it writes a test or a command "
             "and runs it on the old code and on the new code. A bug is reported as proven only when that command fails, "
             "and the command comes with the report.</p>\n"
             '<p class="actions"><a class="button" href="/login">Sign in with GitHub</a>{prices}</p>\n', name=NAME,
             prices=link("/pricing", "Prices") if selling else ""),
        html("<section><h2>What happens to your code</h2>\n<ul>\n"
             "<li>It is cloned for one review, into a container of its own, and deleted right after.</li>\n"
             "<li>Tests run in there without your keys and without the service's.</li>\n"
             "<li>The parts a review needs are sent to Anthropic's model, on your API key or the service's.</li>\n"
             "<li>Findings and the files of their proofs are kept until their time is up. An owner can export or delete "
             "everything at any time.</li>\n</ul></section>\n"),
        heading="Bugs, with the command that shows them")


@route("GET", "/pricing", "public")
def pricing(site: Site, request: Request) -> Safe:
    config = site.service.config
    if config.self_hosted:
        raise Http(404)
    plans = [plan for plan in config.plans.values() if plan.key != "self"]
    unset = any(plan.seat_price and not plan.stripe_price for plan in plans)

    def price(plan) -> str:
        if not plan.seat_price:
            return "$0"
        return f"{dollars(round(plan.seat_price * 1_000_000))} per developer and month" if plan.stripe_price else "Not for sale yet"

    def limits(plan) -> list[str]:
        covers = "Public and private repositories, organizations too" if plan.private_org_repos else \
            "Public repositories, and private ones of a personal account"
        key = "Your own Anthropic API key"
        if plan.own_key_included and plan.seat_cap:
            key += f", or ours up to {dollars(round(plan.seat_cap * 1_000_000))} of model use per developer and month"
        return [covers, key, f"{plan.reviews_per_day} reviews a day" if plan.reviews_per_day else "No daily limit",
                f"{count(plan.concurrent, 'review')} at the same time", f"Results kept for {plan.retention_days} days"]

    return page(request, "Prices", html('<div class="plans">{plans}</div>\n', plans=[
        html("<section><h2>{name}</h2><p><strong>{price}</strong></p><ul>{limits}</ul></section>", name=plan.name,
             price=price(plan), limits=[html("<li>{one}</li>", one=one) for one in limits(plan)]) for plan in plans]),
        html("<p>A developer is somebody whose pull requests are reviewed in a private repository of an organization. "
             "Reading reports needs no seat.</p>\n"),
        html("<p>{text}</p>\n", text=PLACEHOLDER)
        if not config.prices_final else "",
        html("<p>The operator has not set the price of every plan yet.</p>\n") if unset else "",
        html('<p><a class="button" href="/login">Sign in with GitHub</a></p>\n') if request.user is None else "")


# Signing in

def sign_in(site: Site, after: str) -> Response:
    if site.service.github.app() is None:
        return redirect("/")
    to, cookie = auth.begin(site.service, after)
    return redirect(to, cookie)


@route("GET", "/login", "public")
def login(site: Site, request: Request) -> Response:
    return sign_in(site, request.query.get("next", "/"))


@route("GET", "/login/done", "public")
def login_done(site: Site, request: Request) -> Response:
    began = auth.open_cookie(site.service, "login", request.cookies)
    if began is None or not hmac.compare_digest(began["state"].encode(), request.query.get("state", "").encode()):
        raise Http(400, "This sign-in is too old or was started somewhere else. Start again from the front page.")
    if "code" not in request.query:
        raise Http(400, "GitHub did not sign you in. You can start again from the front page.")
    try:
        token = auth.finish(site.service, request.query["code"], began["verifier"])
    except ApiError as error:
        log.warning("sign-in: %s", error)
        raise Http(502, "GitHub did not complete the sign-in. Try again in a minute.") from error
    auth.end(site.service, request.cookies)
    return redirect(auth.local(began["next"]), auth.cookie(site.service, "session", token, auth.SESSION_SECONDS),
                    auth.cookie(site.service, "login", "", 0))


@route("POST", "/logout", "user")
def logout(site: Site, request: Request) -> Response:
    auth.end(site.service, request.cookies)
    return redirect("/?said=out", auth.cookie(site.service, "session", "", 0))


@route("GET", "/installed", "public")
def installed(site: Site, request: Request) -> Response | Safe:
    """GitHub sends people here after they add the app. What the address says is not trusted: the sign-in tells the rest."""
    if request.query.get("setup_action") == "request":
        return page(request, "Waiting for an owner", html(
            "<p>GitHub has asked the owners of that organization to approve the app. Come back once one of them did.</p>\n"))
    return sign_in(site, "/")


# First set-up

NOT_YOURS = "This service has its GitHub App. Only the owner of that app can change it, after signing in."


def began_setup(service: Service) -> tuple[str, str]:
    return auth.seal_cookie(service, "setup", auth.SETUP_SECONDS, state=secrets.token_urlsafe(24))


@route("GET", "/setup", "public")
def setup(site: Site, request: Request) -> Response | Safe:
    service = site.service
    if "token" in request.query:
        if not auth.use_setup_link(service, request.query["token"]):
            raise Http(403, "This set-up address was used already, is too old, or was replaced by a newer one.")
        return redirect("/setup", began_setup(service))
    if not auth.may_set_up(service, request.user):
        raise Http(403, NOT_YOURS)
    began = auth.open_cookie(service, "setup", request.cookies)
    if began is None:
        if service.github.app():
            return redirect("/setup", began_setup(service))
        raise Http(403, "Open the address that the setup-link command prints. The front page shows the command.")
    organization = request.query.get("organization", "").strip()
    try:
        path = f"/organizations/{checked_name(f'{organization}/x')[:-2]}" if organization else ""
    except ValueError as error:
        raise Http(400, "That is not the name of a GitHub organization.") from error
    manifest = json.dumps(service.github.manifest(f"{NAME}-{secrets.token_hex(3)}"))
    app = service.github.app()
    body = page(
        request, "Create your GitHub App",
        html('<p class="said">There is an app already: {slug}. A new one takes its place, and the app has to be added to the '
             "repositories again.</p>\n", slug=app.slug) if app else "",
        html("<p>The button opens GitHub with everything filled in. Confirm there and GitHub sends you back; the keys of the "
             "app are stored encrypted on this machine. After that you pick the repositories.</p>\n"
             '<form method="post" action="{to}/settings/apps/new?state={state}">'
             '<input type="hidden" name="manifest" value="{manifest}"><button class="button">Create the app {where}</button>'
             "</form>\n", to=service.config.github_url + path, state=began["state"], manifest=manifest,
             where=f"for {organization}" if organization else "on GitHub"),
        html("<section><h2>What it may do</h2>\n<ul>\n<li>Read the code and pull requests of the repositories you pick.</li>\n"
             "<li>Write checks, review comments, and answers to commands.</li>\n"
             "<li>It cannot push code, merge, or change settings.</li>\n</ul></section>\n"),
        html('<section><h2>For an organization</h2>\n<form method="get" action="/setup">{name}'
             '<button class="button light">Use this organization</button></form></section>\n', name=labelled(
                 "organization", "Name on GitHub", text_input("organization", organization, maxlength=39),
                 "Only needed if the app should belong to an organization instead of to you.")))
    # GitHub sees which site sent the form; the address itself holds nothing secret any more.
    return Response(body, headers=[("Referrer-Policy", "strict-origin")])


@route("GET", "/setup/done", "public")
def setup_done(site: Site, request: Request) -> Response:
    began = auth.open_cookie(site.service, "setup", request.cookies)
    if began is None or not hmac.compare_digest(began["state"].encode(), request.query.get("state", "").encode()):
        raise Http(403, "This set-up was not started here. Start again from the front page.")
    if not auth.may_set_up(site.service, request.user):
        raise Http(403, NOT_YOURS)
    try:
        app = site.service.github.finish_manifest(request.query.get("code", ""))
    except ApiError as error:
        log.warning("set-up: %s", error)
        raise Http(502, "GitHub did not hand over the new app. Open /setup again.") from error
    site.service.audit(None, "setup", "app created", app.slug)
    return redirect(install_url(site), auth.cookie(site.service, "setup", "", 0))


# The operator

@route("GET", "/operator", "operator")
def operator(site: Site, request: Request) -> Safe:
    service, now = site.service, time.time()
    db, config = service.db, service.config
    jobs = {(one["kind"], one["state"]): one["n"] for one in db.all(
        "SELECT kind, state, COUNT(*) AS n FROM jobs WHERE created > ? GROUP BY kind, state", now - 86400)}
    waiting = db.value("SELECT COUNT(*) AS v FROM jobs WHERE state = 'queued'")
    failed = db.all("SELECT jobs.*, repos.name, accounts.login FROM jobs JOIN repos ON repos.id = jobs.repo_id "
                    "JOIN accounts ON accounts.id = jobs.account_id WHERE jobs.state = 'failed' "
                    "ORDER BY jobs.created DESC LIMIT 20")
    mine = {one["repo_id"] for one in db.all("SELECT repo_id FROM repo_access WHERE user_id = ?",
                                             request.user["id"] if request.user else "")}
    told = db.all("SELECT * FROM audit WHERE account_id IS NULL ORDER BY created DESC LIMIT 20")
    today = service.spent(None, now - now % 86400)
    accounts = db.all("SELECT accounts.*, (SELECT COUNT(*) FROM reviews WHERE account_id = accounts.id) AS reviews "
                      "FROM accounts ORDER BY created DESC LIMIT 100")
    heard = float(db.get("chore:heartbeat") or 0)
    problems = json.loads(db.get("problems") or "[]")
    if now - heard > WORKER_SILENT:
        problems = ["The worker has not been heard from. Nothing is reviewed until it runs.", *problems]
    done = sum(number for (kind, state), number in jobs.items() if kind == "review" and state == "done")
    return page(
        request, "Operator",
        html("<section><h2>Problems</h2><ul>{found}</ul></section>\n",
             found=[html("<li>{one}</li>", one=one) for one in problems]) if problems else "",
        tiles(("Waiting jobs", waiting, "of every kind"), ("Reviews done", done, "in the last 24 hours"),
              ("Own key today", dollars(today), "no daily limit when self-hosted" if config.self_hosted else
               f"of {dollars(round(config.own_key_daily_cap * 1_000_000))}, then reviews stop until midnight UTC"),
              ("Worker", ago(heard or None), "last sign of life"),
              ("Backup", ago(float(db.get("chore:daily") or 0) or None), "last daily run")),
        html("<section><h2>Failed jobs</h2>{found}</section>\n", found=rows([
            row(f"{one['kind']}: {one['name']} #{one['pr']}" if one["repo_id"] in mine else f"{one['kind']} for {one['login']}",
                [one["error"] if one["repo_id"] in mine else f"its error is in the worker's log under {one['id']}",
                 count(one["attempts"], "attempt"), ago(one["created"])]) for one in failed])
             if failed else empty("None.")),
        html("<section><h2>Service log</h2>{found}</section>\n", found=rows([
            row(one["action"], [one["detail"], one["actor"], ago(one["created"])]) for one in told])
             if told else empty("Nothing yet.")),
        html("<section><h2>Accounts</h2>{found}</section>\n", found=table(
            ["Account", *([] if config.self_hosted else ["Plan", "Paid seats"]), "Reviews", "Since"],
            [[one["login"], *([] if config.self_hosted else [config.plan(one["plan"]).name, one["seats_paid"]]),
              one["reviews"], ago(one["created"])] for one in accounts]) if accounts else empty("None yet.")),
        html("<p>{badge} Reviews and findings of other accounts are not shown here.</p>\n", badge=badge("Private")))


# Machines

@route("GET", "/healthz", "machine")
def healthz(site: Site, request: Request) -> Response:
    return Response("ok\n", type="text/plain")


@route("GET", "/readyz", "machine")
def readyz(site: Site, request: Request) -> Response:
    """For monitoring: the database answers and a worker is alive."""
    heard = float(site.service.db.get("chore:heartbeat") or 0)
    ready = time.time() - heard < WORKER_SILENT
    return Response(json.dumps({"database": True, "worker": ready}), 200 if ready else 503, JSON)


@route("GET", "/static/{name}", "machine")
def static(site: Site, request: Request, name: str) -> Response:
    if name not in TYPES:
        raise Http(404)
    return Response((STATIC / name).read_bytes(), type=TYPES[name],
                    headers=[("Cache-Control", "public, max-age=86400")])


@route("POST", "/webhooks/github", "machine")
def github_hook(site: Site, request: Request) -> Response:
    try:
        secret = site.service.github.need_app().webhook_secret
    except ConfigProblem as error:
        raise Http(404) from error
    if not github_signature_ok(secret, request.body, request.headers.get("x-hub-signature-256", "")):
        raise Http(401, "The signature is wrong.")
    body = request.form.get("payload") or request.body  # an app can be set to send either form
    try:
        result = webhooks.receive(site.service, request.headers.get("x-github-event", ""),
                                  request.headers.get("x-github-delivery", ""), body)
    except webhooks.BadPayload as error:
        raise Http(400, str(error)) from error
    except ApiError as error:  # nothing is recorded, so the delivery is fetched again later
        raise Http(503, "GitHub could not be asked about this delivery.") from error
    return Response(json.dumps({"result": result}), type=JSON)


@route("POST", "/webhooks/stripe", "machine")
def stripe_hook(site: Site, request: Request) -> Response:
    if not site.billing.on:
        raise Http(404)
    if not stripe_signature_ok(site.service.config.stripe_webhook_secret, request.body,
                               request.headers.get("stripe-signature", ""), time.time()):
        raise Http(400, "The signature is wrong.")
    try:
        return Response(json.dumps({"result": site.billing.receive(request.body)}), type=JSON)
    except ApiError as error:  # Stripe sends the event again
        raise Http(503, "Stripe could not be asked.") from error

