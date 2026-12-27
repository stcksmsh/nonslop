"""The pages of one account. Members see the repositories GitHub shows them; owners also see money, people and settings."""
import csv
import io
import json
import logging
import time
from datetime import UTC, datetime
from urllib.parse import quote

from . import auth, webhooks
from .api import Api, ApiError
from .billing import MAX_SEATS, PAYING, BillingProblem
from .core import Service, dollars, month_start
from .crypto import digest
from .db import settings_of
from .maintenance import export, keep_days
from .pages import install_url
from .views import (NAME, PLACEHOLDER, ago, badge, bug_state, button, cause, checkbox, count, day, empty,
                    error_page, folded, form,
                    hidden, home, labelled, link, page, pager, paragraphs, place, proof, pull_url, review_badge, review_row, row,
                    rows, select, submit, table, text_input, tiles)
from .web import Http, Request, Response, Safe, Site, html, redirect, route

log = logging.getLogger(__name__)
SIZE = 30
MONTHS = 12
FORMULA = ("=", "+", "-", "@", "\t", "\r")
FORKS = (("ask", "Only after someone with write access asks"), ("never", "Never"), ("always", "Yes, like any other"))
WHERE_BUGS = {"": "", "open": "state = 'open' AND false_alarm = 0", "fixed": "state = 'fixed' AND false_alarm = 0",
              "shipped": "state = 'shipped' AND false_alarm = 0", "alarms": "false_alarm = 1"}
NAMES_BUGS = {"": "All", "open": "Open", "fixed": "Fixed", "shipped": "Merged unfixed", "alarms": "False alarms"}


def open_site(service: Service) -> Site:
    """All pages: this module and the one it builds on have registered their routes by now."""
    return Site(service, error_page)


def back(request: Request, path: str, said: str) -> Response:
    return redirect(f"{home(account(request))}{path}{'&' if '?' in path else '?'}said={said}")


def account(request: Request) -> dict:
    if request.account is None:
        raise Http(404)
    return request.account


def number(text: str, least: float, most: float, what: str) -> float:
    try:
        value = float(text or 0)
    except ValueError as error:
        raise Http(400, f"{what}: {text[:40]!r} is not a number.") from error
    if not least <= value <= most:
        raise Http(400, f"{what} must be between {least:g} and {most:g}.")
    return value


def before(request: Request) -> float:
    return number(request.query["before"], 0, 1e12, "The page") if "before" in request.query else 1e12


def ours(request: Request) -> tuple[str, list[int]]:
    """SQL for the repositories the reader may see."""
    return f"({', '.join('?' * len(request.repos)) or 'NULL'})", list(request.repos)


# Reviews

def bugs_then(site: Site, request: Request, reviews: list[dict]) -> dict[str, list[dict]]:
    """For each review the bugs that were in the pull request when it ended, found by it or by an earlier one."""
    pulls: dict[tuple[int, int], list[dict]] = {}
    for one in {(review["repo_id"], review["pr"]) for review in reviews}:
        pulls[one] = [dict(bug) for bug in site.service.db.all(
            "SELECT * FROM bugs WHERE repo_id = ? AND pr = ? AND false_alarm = 0 ORDER BY created", *one)]
    return {review["id"]: [bug for bug in pulls[review["repo_id"], review["pr"]]
                           if review["finished"] and bug["created"] <= review["finished"]
                           and (bug["state"] != "fixed" or bug["resolved"] > review["finished"])] for review in reviews}


def review_list(site: Site, request: Request, reviews: list[dict]) -> Safe:
    found = bugs_then(site, request, reviews)
    return rows([review_row(request, one, request.repos[one["repo_id"]]["name"], len(found[one["id"]])) for one in reviews])


def reviews_of(site: Site, request: Request, size: int, repo: int | None = None) -> list[dict]:
    marks, ids = ours(request)
    only, args = (" AND repo_id = ?", [repo]) if repo else ("", [])
    return [dict(one) for one in site.service.db.all(
        f"SELECT * FROM reviews WHERE account_id = ? AND repo_id IN {marks}{only} AND created < ? "
        f"ORDER BY created DESC LIMIT {size}", account(request)["id"], *ids, *args, before(request))]


@route("GET", "/a/{login}", "member")
def overview(site: Site, request: Request) -> Safe:
    service, mine, now = site.service, account(request), time.time()
    numbers = service.numbers(mine["id"], set(request.repos))
    reviews = reviews_of(site, request, 8)
    share = "-" if numbers["share"] is None else f"{numbers['share']:.0%}"
    body = [notice(site, request)]
    if reviews:
        spent = service.db.value("SELECT COALESCE(SUM(cost), 0) AS v FROM usage WHERE account_id = ? AND created >= ?",
                                 mine["id"], month_start(now))
        body += [
            tiles(("Open bugs", numbers["open"], "proven, in open pull requests"),
                  ("Proven bugs", numbers["bugs"], f"so far; {count(numbers['alarms'], 'false alarm')} not counted"),
                  ("Fixed before merge", share, f"{numbers['fixed']} of {numbers['settled']} in merged pull requests"
                   if numbers["settled"] else "no merged pull request with a bug yet"),
                  ("Model cost", dollars(spent), "this month, all repositories")),
            html("<section><h2>Latest reviews</h2>{found}</section>\n", found=review_list(site, request, reviews))]
    else:
        body.append(first_steps(site, request))
    busy = any(one["state"] in ("queued", "running") for one in reviews)
    return page(request, "Overview", *body, repositories(site, request), refresh=busy)


def first_steps(site: Site, request: Request) -> Safe:
    service, mine = site.service, account(request)
    lent = service.lends(mine)
    seen = [one for one in request.repos.values() if one["active"]]
    keyed = "The service brings its own." if lent else "Add an Anthropic API key in the settings; reviews are paid with it."
    steps = [
        (bool(mine["model_key"]) or lent, "A model key", "Yours is saved." if mine["model_key"] else keyed),
        (bool(seen), "Repositories", f"{count(len(seen), 'repository', 'repositories')} connected."
         if seen else "Choose them on GitHub."),
        (False, "A pull request", "Open one, or write /nonslop review as a comment on one that is open.")]
    return html("<section><h2>First steps</h2><ol class=\"steps\">{steps}</ol></section>\n", steps=[
        html("<li>{badge}<div><h3>{title}</h3><p>{text}</p></div></li>", badge=badge("Done", "good") if done else
             badge("To do"), title=title, text=text) for done, title, text in steps])


def repositories(site: Site, request: Request) -> Safe:
    marks = {False: "public", True: "private"}
    found = [row(link(f"{home(account(request))}/reviews?repo={one['id']}", one["name"]),
                 [marks[bool(one["private"])], "" if one["active"] else "no longer connected"])
             for one in request.repos.values()]
    return html('<section><h2>Repositories</h2>{found}<p><a class="button light" href="{to}">Change on GitHub</a></p>'
                "</section>\n", found=rows(found) if found else empty("None connected that you can see."),
                to=install_url(site) if site.service.github.app() else "/")


def notice(site: Site, request: Request) -> Safe:
    mine = account(request)
    if mine["delete_after"] is None:
        return Safe("")
    if mine["delete_after"] <= time.time():
        return html('<p class="said">This account is being deleted. The data is gone within a few minutes.</p>\n')
    return html('<div class="said"><p>The app was removed from this account, so all its data is deleted on {day}. Adding the '
                "app again stops that.</p>{keep}</div>\n", day=day(mine["delete_after"]),
                keep=button(request, f"{home(mine)}/keep", "Keep the data", kind="button light") if request.owner else "")


@route("GET", "/a/{login}/reviews", "member")
def reviews_page(site: Site, request: Request) -> Safe:
    chosen = request.query.get("repo", "")
    repo = int(chosen) if chosen.isascii() and chosen.isdigit() and int(chosen) in request.repos else None
    if chosen and repo is None:
        raise Http(404)
    found = reviews_of(site, request, SIZE, repo)
    to = f"{home(account(request))}/reviews"
    return page(request, "Reviews",
                html("<p>Only {repo}. {all}</p>\n", repo=request.repos[repo]["name"], all=link(to, "Show all")) if repo else "",
                review_list(site, request, found) if found else empty(
                    "No older ones." if "before" in request.query else
                    f"None yet. Open a pull request, or write /{NAME} review as a comment on one."),
                pager(to, {"repo": chosen}, found, SIZE), refresh=any(one["state"] in ("queued", "running") for one in found))


def review_of(site: Site, request: Request, review_id: str) -> dict:
    found = site.service.db.one("SELECT * FROM reviews WHERE id = ? AND account_id = ?", review_id, account(request)["id"])
    if found is None or found["repo_id"] not in request.repos:
        raise Http(404)
    return dict(found)


@route("GET", "/r/{review_id}", "user")
def short(site: Site, request: Request, review_id: str) -> Response:
    """The address in checks and comments: it stays right when an account is renamed."""
    owner = site.service.db.value("SELECT account_id AS v FROM reviews WHERE id = ?", review_id)
    for one in auth.accounts_of(site.service, request.user or {}):
        if one["id"] == owner:
            return redirect(f"{home(one)}/reviews/{quote(review_id)}")
    raise Http(404)


@route("GET", "/a/{login}/reviews/{review_id}", "member")
def review_page(site: Site, request: Request, review_id: str) -> Safe:
    review = review_of(site, request, review_id)
    repo = request.repos[review["repo_id"]]
    bugs = bugs_then(site, request, [review])[review["id"]]
    alarms = [dict(one) for one in site.service.db.all("SELECT * FROM bugs WHERE review_id = ? AND false_alarm = 1",
                                                       review["id"])]
    pull = site.service.db.value("SELECT state AS v FROM pulls WHERE repo_id = ? AND number = ?", repo["id"], review["pr"])
    new = [one for one in bugs if one["review_id"] == review["id"]]
    old = [one for one in bugs if one["review_id"] != review["id"]]
    busy = review["state"] in ("queued", "running")
    guesses, notes = json.loads(review["unproven"]), json.loads(review["notes"])
    facts = [link(pull_url(request, repo["name"], review["pr"]), f"{repo['name']} #{review['pr']}"), f"by {review['author']}",
             f"commit {review['head_sha'][:7]}", cause(review), ago(review["created"]),
             f"took {round(review['seconds'] / 60) or 1} min" if review["seconds"] else "",
             f"model cost {dollars(review['cost'])}" if review["cost"] else ""]
    action = f"{home(account(request))}/reviews/{review['id']}"
    return page(
        request, review["title"] or f"Pull request {review['pr']}",
        html('<p class="meta">{badge}{facts}</p>\n', badge=review_badge(review, len(bugs)),
             facts=[html("<span>{one}</span>", one=one) for one in facts if one]),
        html("<p>{text}</p>\n", text=state_text(review)) if state_text(review) else "",
        [bug_block(request, one, pull) for one in new],
        section("Found earlier, still there", [bug_block(request, one, pull) for one in old]),
        section("False alarms", [bug_block(request, one, pull) for one in alarms]),
        section("Suspicions without proof", [
            html("<p>These could not be shown to fail, so they are not counted and not posted as comments.</p>"),
            *(folded(f"{one['title']} ({place(one)})", paragraphs(one["why"])) for one in guesses)] if guesses else []),
        section("Notes", [html("<p>{one}</p>", one=one) for one in notes]),
        html('<div class="actions">{one}</div>\n', one=button(request, f"{action}/stop", "Stop", kind="button light")
             if busy else button(request, f"{action}/again", "Review again") if pull == "open" else "")
        if repo["can_write"] and repo["active"] else "",
        html("<p>{text}</p>\n", text="This page reloads by itself until the review is done.") if busy else "",
        refresh=busy)


def state_text(review: dict) -> str:
    if review["state"] == "done":
        return f"This review did not finish: {review['reason']}. What is below was finished." if review["reason"] else ""
    if review["state"] == "cancelled":
        return f"This review was stopped: {review['reason']}."
    return {"queued": "It starts as soon as a worker is free.", "running": "The code is being read and suspicions are being "
            "tested. That usually takes several minutes."}.get(review["state"], review["reason"] or "")


def section(title: str, inside: list) -> Safe:
    return html("<section><h2>{title}</h2>{inside}</section>\n", title=title, inside=inside) if inside else Safe("")


def bug_block(request: Request, bug: dict, pull: str | None) -> Safe:
    write = request.repos[bug["repo_id"]]["can_write"]
    wrong = not bug["false_alarm"]
    return html(
        '<article id="{id}"><h2>{title}</h2><p class="meta">{badge}<span>{severity} severity</span>'
        '<span><code>{place}</code></span></p>\n{why}{proof}{alarm}</article>\n', id=bug["id"], title=bug["title"],
        badge=bug_state(bug, pull), severity=bug["severity"], place=place(bug), why=paragraphs(bug["why"]), proof=proof(bug),
        alarm=button(request, f"{home(account(request))}/bugs/{bug['id']}/false-alarm",
                     "This is a false alarm" if wrong else "It is a real bug after all", kind="button light",
                     wrong=int(wrong)) if write else "")


def ask(site: Site, request: Request, review_id: str, verb: str) -> dict:
    """Goes the way of a comment on GitHub, where the worker asks GitHub again whether this person may write."""
    review = review_of(site, request, review_id)
    repo = request.repos[review["repo_id"]]
    if not repo["can_write"]:
        raise Http(403, "Only people who can write to the repository can do that.")
    waiting = site.service.db.value("SELECT COUNT(*) AS v FROM jobs WHERE repo_id = ? AND kind = 'command' "
                                    "AND state = 'queued'", repo["id"])
    if waiting < webhooks.MAX_WAITING_COMMANDS and request.user:
        site.service.queue.add("command", account(request)["id"], repo["id"], review["pr"], verb=verb, word="",
                               login=request.user["login"])
    return review


@route("POST", "/a/{login}/reviews/{review_id}/again", "member")
def again(site: Site, request: Request, review_id: str) -> Response:
    ask(site, request, review_id, "review")
    return back(request, "/reviews", "asked")


@route("POST", "/a/{login}/reviews/{review_id}/stop", "member")
def stop(site: Site, request: Request, review_id: str) -> Response:
    ask(site, request, review_id, "stop")
    return back(request, f"/reviews/{review_id}", "stopping")


# Bugs

@route("GET", "/a/{login}/bugs", "member")
def bugs_page(site: Site, request: Request) -> Safe:
    show = request.query.get("show", "")
    if show not in WHERE_BUGS:
        raise Http(404)
    marks, ids = ours(request)
    only = f"AND {WHERE_BUGS[show]}" if show else ""
    found = [dict(one) for one in site.service.db.all(
        f"SELECT * FROM bugs WHERE account_id = ? AND repo_id IN {marks} AND created < ? {only} "
        f"ORDER BY created DESC LIMIT {SIZE}", account(request)["id"], *ids, before(request))]
    base, db = home(account(request)), site.service.db
    pulls = {(one["repo_id"], one["pr"]): db.value("SELECT state AS v FROM pulls WHERE repo_id = ? AND number = ?",
                                                   one["repo_id"], one["pr"]) for one in found}
    filters = [html('<li><a href="{to}"{now}>{text}</a></li>', to=f"{base}/bugs{f'?show={key}' if key else ''}", text=text,
                    now=Safe(' aria-current="page"') if key == show else "") for key, text in NAMES_BUGS.items()]
    return page(request, "Bugs", html('<ul class="filters">{filters}</ul>\n', filters=filters), rows([
        row(link(f"{base}/reviews/{one['review_id']}#{one['id']}", one["title"]),
            [f"{request.repos[one['repo_id']]['name']} #{one['pr']}", html("<code>{at}</code>", at=place(one)),
             f"{one['severity']} severity", ago(one["created"])], bug_state(one, pulls[one["repo_id"], one["pr"]]))
        for one in found]) if found else empty("None here." if show or "before" in request.query else
                                               "No proven bugs yet. They show up here with the command that fails."),
        pager(f"{base}/bugs", {"show": show}, found, SIZE))


@route("POST", "/a/{login}/bugs/{bug_id}/false-alarm", "member")
def false_alarm(site: Site, request: Request, bug_id: str) -> Response:
    bug = site.service.db.one("SELECT * FROM bugs WHERE id = ? AND account_id = ?", bug_id, account(request)["id"])
    if bug is None or bug["repo_id"] not in request.repos or request.user is None:
        raise Http(404)
    if not request.repos[bug["repo_id"]]["can_write"]:
        raise Http(403, "Only people who can write to the repository can do that.")
    wrong = request.form.get("wrong") == "1"
    if bool(bug["false_alarm"]) != wrong:
        site.service.set_false_alarm(bug, request.user["login"], wrong)
    return back(request, f"/reviews/{bug['review_id']}", "alarm" if wrong else "noalarm")


# Money

def months(now: float) -> list[tuple[float, float]]:
    """Start and end of this month and the ones before it."""
    found, end = [], now + 1
    for _ in range(MONTHS):
        start = month_start(end - 1)
        found.append((start, end))
        end = start
    return found


@route("GET", "/a/{login}/usage", "owner")
def usage_page(site: Site, request: Request) -> Safe:
    service, mine, now = site.service, account(request), time.time()
    db, (cap, since) = service.db, service.budget(mine, now)
    spent = service.spent(mine["id"], since)
    lines = []
    for start, end in months(now):
        reviews = db.value("SELECT COUNT(*) AS v FROM reviews WHERE account_id = ? AND cost > 0 AND created >= ? "
                           "AND created < ?", mine["id"], start, end)
        cost = {one["key_source"]: int(one["cost"]) for one in db.all(
            "SELECT key_source, SUM(cost) AS cost FROM usage WHERE account_id = ? AND created >= ? AND created < ? "
            "GROUP BY key_source", mine["id"], start, end)}
        if reviews or cost:
            total = sum(cost.values())
            lines.append([datetime.fromtimestamp(start, UTC).strftime("%B %Y"), reviews, dollars(cost.get("account", 0)),
                          dollars(cost.get("service", 0)), dollars(round(total / reviews)) if reviews else "-"])
    models = db.all("SELECT model, COUNT(*) AS calls, SUM(cost) AS cost FROM usage WHERE account_id = ? AND created >= ? "
                    "GROUP BY model ORDER BY model", mine["id"], month_start(now))
    if mine["model_key"]:
        text = "Reviews run on your own key. Anthropic bills it; what is shown here is worked out from its list prices."
    elif not service.lends(mine):
        text = "There is no model key yet, so nothing is reviewed. Add one in the settings."
    elif cap is None:
        text = "Reviews run on the service's key, without a monthly limit."
    elif cap == 0:
        text = "No payment has arrived for the included model budget, so nothing is reviewed. Look under Billing."
    else:
        text = f"Reviews run on the service's key: {dollars(spent)} of {dollars(cap)} is used since {day(since)}."
    return page(request, "Usage", html("<p>{text}</p>\n", text=text),
                html('<meter min="0" max="{cap}" value="{spent}" aria-label="Used of the budget">{text}</meter>\n', cap=cap,
                     spent=min(spent, cap), text=text) if cap and not mine["model_key"] else "",
                html("<section><h2>By month</h2>{found}</section>\n", found=table(
                    ["Month", "Reviews", "On your key", "On the service's key", "Per review"], lines)
                    if lines else empty("Nothing used yet.")),
                html("<section><h2>By model, this month</h2>{found}</section>\n", found=table(
                    ["Model", "Calls", "Cost"], [[one["model"], one["calls"], dollars(int(one["cost"]))] for one in models]))
                if models else "")


@route("GET", "/a/{login}/billing", "owner")
def billing_page(site: Site, request: Request) -> Safe:
    mine, config = account(request), site.service.config
    if not site.billing.on:
        raise Http(404)
    if request.query.get("paid") == "1":
        try:
            site.billing.refresh(mine)  # the event from Stripe may still be on its way
        except ApiError as error:
            log.warning("after a payment: %s", error)
        mine = mine | dict(site.service.account(mine["id"]))
    base, paying = f"{home(mine)}/billing", mine["subscription_status"] in PAYING
    plan = config.plan(mine["plan"])
    parts = [html("<p>Plan: <strong>{plan}</strong>{seats}{until}</p>\n", plan=plan.name,
                  seats=f", {count(mine['seats_paid'], 'paid seat')}" if paying else "",
                  until=f", paid until {day(mine['period_end'])}" if paying and mine["period_end"] else "")]
    if request.query.get("paid") == "1" and not paying:
        parts.append(html('<p class="said">Stripe has not confirmed the payment yet. Reload this page in a minute.</p>\n'))
    if mine["subscription_status"] == "past_due":
        parts.append(html('<p class="said">The last payment failed. Update the card at Stripe to keep the seats.</p>\n'))
    if paying:
        parts.append(html("<section><h2>Seats</h2>{form}</section>\n", form=form(
            request, f"{base}/seats", labelled("seats", "Paid seats", text_input(
                "seats", mine["seats_paid"], "number", min=1, max=MAX_SEATS), "More seats are charged at once for the rest of "
                "the month; fewer give a credit on the next bill. With fewer seats, the ones assigned last stop counting."), submit("Change"))))
    else:
        for one in config.plans.values():
            if one.seat_price:
                parts.append(offer(request, one, base, config.prices_final))
    if mine["stripe_customer"]:
        parts.append(html("<section><h2>Card, invoices, cancelling</h2><p>Stripe keeps those.</p>{open}</section>\n",
                          open=button(request, f"{base}/portal", "Open at Stripe")))
    return page(request, "Billing", *parts)


def offer(request: Request, plan, base: str, final: bool) -> Safe:
    if not plan.stripe_price:
        return html("<section><h2>{name}</h2><p>Not for sale yet: the operator has not set the price.</p></section>\n",
                    name=plan.name)
    return html("<section><h2>{name}</h2><p>{price} per developer and month.{note}</p>{form}</section>\n", name=plan.name,
                price=dollars(round(plan.seat_price * 1_000_000)), note="" if final else f" {PLACEHOLDER}", form=form(
                    request, f"{base}/checkout", hidden(plan=plan.key), labelled(
                        "seats", "Seats", text_input("seats", 1, "number", min=1, max=MAX_SEATS),
                        "One for each developer who opens pull requests in private repositories."),
                    submit("Pay at Stripe")))


def seats_wanted(request: Request) -> int:
    return int(number(request.form.get("seats", ""), 1, MAX_SEATS, "The number of seats"))


def at_stripe(action, *args) -> object:
    try:
        return action(*args)
    except BillingProblem as problem:
        raise Http(400, str(problem)) from problem
    except ApiError as error:
        log.warning("Stripe: %s", error)
        raise Http(502, "Stripe did not answer as expected, and nothing was changed here. Try again in a minute.") from error


@route("POST", "/a/{login}/billing/checkout", "owner")
def checkout(site: Site, request: Request) -> Response:
    return redirect(str(at_stripe(site.billing.checkout, account(request), request.form.get("plan", ""),
                                  seats_wanted(request))))


@route("POST", "/a/{login}/billing/portal", "owner")
def portal(site: Site, request: Request) -> Response:
    return redirect(str(at_stripe(site.billing.portal, account(request))))


@route("POST", "/a/{login}/billing/seats", "owner")
def change_seats(site: Site, request: Request) -> Response:
    at_stripe(site.billing.set_seats, account(request), seats_wanted(request))
    return back(request, "/billing", "seats")


# People

def candidates(site: Site, account_id: str) -> dict[int, str]:
    """People a seat can go to: those who opened pull requests, and those who signed in."""
    db = site.service.db
    found = db.all("SELECT DISTINCT author_id AS id, author AS login FROM pulls JOIN repos ON repos.id = pulls.repo_id "
                   "WHERE account_id = ?", account_id)
    found += db.all("SELECT github_id AS id, login FROM users JOIN memberships ON memberships.user_id = users.id "
                    "WHERE account_id = ?", account_id)
    return {one["id"]: one["login"] for one in found if not one["login"].endswith("[bot]")}


@route("GET", "/a/{login}/team", "owner")
def team_page(site: Site, request: Request) -> Safe:
    mine, db = account(request), site.service.db
    people = db.all("SELECT users.login, users.last_login, role FROM memberships JOIN users ON users.id = memberships.user_id "
                    "WHERE account_id = ? ORDER BY lower(users.login)", mine["id"])
    parts = [html("<section><h2>Signed in</h2><p>Access follows GitHub: who can see a repository there can see its reviews "
                  "here, and owners of the organization are owners here. It is read at each sign-in.</p>{people}</section>\n",
                  people=rows([row(one["login"], [f"last sign-in {day(one['last_login'])}"],
                                   badge("Owner" if one["role"] == "owner" else "Member")) for one in people]))]
    if site.billing.on and mine["kind"] == "org":
        parts.insert(0, seats_block(site, request, mine))
    return page(request, "Team", *parts)


def seats_block(site: Site, request: Request, mine: dict) -> Safe:
    seats = site.service.db.all("SELECT * FROM seats WHERE account_id = ? ORDER BY created, github_id", mine["id"])
    held = {one["github_id"] for one in seats}
    free = sorted(((str(key), login) for key, login in candidates(site, mine["id"]).items() if key not in held),
                  key=lambda one: one[1].lower())
    base = f"{home(mine)}/team"
    lines = [row(one["login"], [f"assigned {day(one['created'])}", "automatically" if one["assigned_by"] == "automatic" else f"by {one['assigned_by']}"], [
        "" if place < mine["seats_paid"] else badge("Not paid for", "bad"),
        button(request, f"{base}/remove", "Free the seat", kind="plain", github_id=one["github_id"])])
        for place, one in enumerate(seats)]
    return html(
        "<section><h2>Seats</h2><p>{used} of {paid} in use. A seat lets the pull requests of one developer be reviewed in "
        "private repositories.</p>{lines}{assign}</section>\n", used=len(seats), paid=count(mine["seats_paid"], "paid seat"),
        lines=rows(lines) if lines else "",
        assign=form(request, f"{base}/assign", labelled("github_id", "Give a seat to", select("github_id", free, "")),
                    submit("Assign")) if free and len(seats) < mine["seats_paid"] else html(
            "<p>{text}</p>", text="Everybody known has a seat. New developers appear after their first pull request."
            if not free else "All paid seats are in use. Free one, or change the number under Billing."))


@route("POST", "/a/{login}/team/assign", "owner")
def assign(site: Site, request: Request) -> Response:
    mine, service = account(request), site.service
    people = candidates(site, mine["id"])
    chosen = next((key for key in people if str(key) == request.form.get("github_id")), None)
    if chosen is None or request.user is None:
        raise Http(400, "Nobody by that id has opened a pull request or signed in here.")
    with service.db.tx():
        paid = service.account(mine["id"])["seats_paid"]
        held = [one["github_id"] for one in service.db.all("SELECT github_id FROM seats WHERE account_id = ?", mine["id"])]
        if chosen not in held:
            if len(held) >= paid:
                raise Http(400, "All paid seats are in use.")
            service.db.insert("seats", account_id=mine["id"], github_id=chosen, login=people[chosen],
                              assigned_by=request.user["login"], created=time.time())
            service.audit(mine["id"], request.user["login"], "seat assigned", people[chosen])
    return back(request, "/team", "seat")


@route("POST", "/a/{login}/team/remove", "owner")
def remove(site: Site, request: Request) -> Response:
    mine, db = account(request), site.service.db
    chosen = request.form.get("github_id", "")
    for one in db.all("SELECT * FROM seats WHERE account_id = ?", mine["id"]):
        if str(one["github_id"]) == chosen and request.user:
            with db.tx():
                db.run("DELETE FROM seats WHERE account_id = ? AND github_id = ?", mine["id"], one["github_id"])
                site.service.audit(mine["id"], request.user["login"], "seat freed", one["login"])
    return back(request, "/team", "noseat")


# Settings

@route("GET", "/a/{login}/settings", "owner")
def settings_page(site: Site, request: Request) -> Safe:
    mine, config = account(request), site.service.config
    now, plan, base = settings_of(mine), config.plan(mine["plan"]), f"{home(mine)}/settings"
    lent = site.service.lends(mine)
    key = [html("<p>In use: <code>{hint}</code>. It is stored encrypted and never shown again.</p>",
                hint=mine["model_key_hint"]),
           button(request, f"{home(mine)}/key/remove", "Remove it", kind="button light")] if mine["model_key"] else \
        html("<p>{text}</p>", text="The service's key is used. With a key of your own, you pay Anthropic directly."
             if lent else "Reviews need an Anthropic API key. You pay Anthropic for what they use.")
    models = [("", f"The default ({config.default_model})"), *((one, one) for one in config.models)]
    return page(
        request, "Settings", notice(site, request),
        html("<section><h2>Model key</h2>{now}{form}</section>\n", now=key, form=form(
            request, f"{home(mine)}/key", labelled("key", "New API key" if mine["model_key"] else "API key", text_input(
                "key", "", "password", autocomplete="off", placeholder="sk-ant-api...", required="required"),
                html("Make one at {to} and give it a spending limit there.",
                     to=link("https://platform.claude.com/settings/keys", "platform.claude.com"))),
            submit("Save the key"))),
        html("<section><h2>Reviews</h2>{form}</section>\n", form=form(
            request, base,
            checkbox("on_push", "Review again after each push", now["on_push"], "Without it, a push only runs the commands "
                     "of the open bugs again. A new review then starts with a comment that says /nonslop review."),
            checkbox("drafts", "Review drafts", now["drafts"]),
            labelled("outside_forks", "Pull requests from forks", select("outside_forks", FORKS, now["outside_forks"]),
                     "Strangers can open those on public repositories, and each review costs money."),
            checkbox("packages", "Let reviews download packages", now["packages"], "Tests often need them. A review "
                     "then reaches the package registries and nothing else."),
            "" if config.self_hosted or mine["kind"] == "user" else
            checkbox("auto_seat", "Give unused seats to new developers automatically", now["auto_seat"]),
            labelled("model", "Model", select("model", models, now["model"])),
            labelled("review_cap", "Most one review may cost, in dollars", text_input(
                "review_cap", f"{now['review_cap'] or config.review_cap:g}", "number", min=0, max=100, step="any"),
                "A review that reaches it stops and says so."),
            labelled("retention_days", "Keep results for this many days", text_input(
                "retention_days", keep_days(site.service, mine), "number", min=1, max=plan.retention_days),
                f"Your plan keeps them for {plan.retention_days} days at most."),
            submit("Save"))),
        html("<section><h2>Your data</h2><p>Everything the service holds about this account, as one JSON file.</p>"
             '<p><a class="button light" href="{base}/export.json">Download</a></p></section>\n', base=home(mine)),
        html("<section><h2>Delete the account</h2><p>This removes the app from GitHub{plan} and deletes all "
             "reviews, bugs, keys and settings. It cannot be undone. Backups forget them after {days} days.</p>{form}"
             "</section>\n", days=config.backup_keep, plan=", ends a paid plan at once" if site.billing.on else "", form=form(
                 request, f"{home(mine)}/delete", labelled("name", f"Type {mine['login']} to confirm", text_input(
                     "name", "", autocomplete="off", required="required")), submit("Delete everything", "button danger"))))


@route("POST", "/a/{login}/settings", "owner")
def save_settings(site: Site, request: Request) -> Response:
    mine, sent, config = account(request), request.form, site.service.config
    plan = config.plan(mine["plan"])
    if sent.get("outside_forks") not in dict(FORKS) or sent.get("model") not in ("", *config.models):
        raise Http(400, "That choice does not exist.")
    cap = number(sent.get("review_cap", ""), 0, 100, "The cost of one review")
    days = int(number(sent.get("retention_days", ""), 0, plan.retention_days, "The number of days"))
    chosen = {name: sent.get(name) == "1" for name in ("on_push", "drafts", "packages")}
    if "auto_seat" in sent or not (config.self_hosted or mine["kind"] == "user"):
        chosen["auto_seat"] = sent.get("auto_seat") == "1"
    chosen |= {"outside_forks": sent["outside_forks"], "model": sent["model"],
               "review_cap": 0 if cap == config.review_cap else cap, "retention_days": 0 if days == plan.retention_days else days}
    old = settings_of(mine)
    changed = [f"{name}: {old[name]} -> {value}" for name, value in chosen.items() if old[name] != value]
    if changed and request.user:
        with site.service.db.tx():
            site.service.db.run("UPDATE accounts SET settings = ? WHERE id = ?", json.dumps(old | chosen), mine["id"])
            site.service.audit(mine["id"], request.user["login"], "settings changed", ", ".join(changed))
    return back(request, "/settings", "saved")


def key_works(site: Site, key: str) -> bool | None:
    """None when Anthropic could not be asked."""
    try:
        Api(site.service.config.anthropic_api, {"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=10).call(
            "GET", "/v1/models?limit=1")
    except ApiError as error:
        return False if error.status in (401, 403) else None
    return True


@route("POST", "/a/{login}/key", "owner")
def save_key(site: Site, request: Request) -> Response:
    mine, key, service = account(request), request.form.get("key", "").strip(), site.service
    if key.startswith("sk-ant-oat"):
        raise Http(400, "That is a token of a Claude subscription, which is for its owner's own use. Reviews for others need "
                        "an API key, which starts with sk-ant-api.")
    if not key.startswith("sk-ant-api") or not key.isascii() or not key.isprintable() or not 20 <= len(key) <= 300:
        raise Http(400, "That is not an Anthropic API key. It starts with sk-ant-api.")
    works = key_works(site, key)
    if works is False:
        raise Http(400, "Anthropic does not accept this key.")
    with service.db.tx():
        service.db.run("UPDATE accounts SET model_key = ?, model_key_hint = ? WHERE id = ?",
                       service.vault.seal(key, f"model_key:{mine['id']}"), f"sk-ant-api...{key[-4:]}", mine["id"])
        service.audit(mine["id"], (request.user or {})["login"], "model key saved", f"fingerprint {digest(key)[:8]}")
    return back(request, "/settings", "key" if works else "unchecked")


@route("POST", "/a/{login}/key/remove", "owner")
def remove_key(site: Site, request: Request) -> Response:
    mine, service = account(request), site.service
    with service.db.tx():
        service.db.run("UPDATE accounts SET model_key = NULL, model_key_hint = NULL WHERE id = ?", mine["id"])
        service.audit(mine["id"], (request.user or {})["login"], "model key removed")
    return back(request, "/settings", "nokey")


@route("GET", "/a/{login}/export.json", "owner")
def export_file(site: Site, request: Request) -> Response:
    mine = account(request)
    site.service.audit(mine["id"], (request.user or {})["login"], "data exported")
    held = export(site.service, site.service.account(mine["id"]))
    return Response(json.dumps(held, indent=1), type="application/json",
                    headers=[("Content-Disposition", f'attachment; filename="{NAME}-{quote(mine["login"])}.json"')])


@route("POST", "/a/{login}/delete", "owner")
def delete(site: Site, request: Request) -> Response:
    mine = account(request)
    if request.form.get("name", "").strip().lower() != mine["login"].lower():
        raise Http(400, f"Nothing was deleted: the name you typed is not {mine['login']}.")
    site.service.schedule_deletion(mine["id"], (request.user or {})["login"], 0)
    return back(request, "/settings", "leaving")


@route("POST", "/a/{login}/keep", "owner")
def keep(site: Site, request: Request) -> Response:
    mine = account(request)
    if mine["delete_after"] and mine["delete_after"] > time.time():
        site.service.keep_account(mine["id"], (request.user or {})["login"])
    return back(request, "", "kept")


# Audit log

@route("GET", "/a/{login}/audit", "owner")
def audit_page(site: Site, request: Request) -> Safe:
    base, size = f"{home(account(request))}/audit", 50
    found = [dict(one) for one in site.service.db.all(
        f"SELECT * FROM audit WHERE account_id = ? AND created < ? ORDER BY created DESC LIMIT {size}",
        account(request)["id"], before(request))]
    return page(request, "Audit log",
                rows([row(one["action"], [one["actor"], one["detail"], ago(one["created"])]) for one in found])
                if found else empty("Nothing yet."),
                pager(base, {}, found, size),
                html('<p><a class="button light" href="{base}.csv">Download as CSV</a></p>\n', base=base) if found else "")


@route("GET", "/a/{login}/audit.csv", "owner")
def audit_file(site: Site, request: Request) -> Response:
    out = io.StringIO()
    sheet = csv.writer(out)
    sheet.writerow(["time", "actor", "action", "detail"])
    for one in site.service.db.all("SELECT * FROM audit WHERE account_id = ? ORDER BY created", account(request)["id"]):
        cells = [datetime.fromtimestamp(one["created"], UTC).isoformat(timespec="seconds"), one["actor"], one["action"],
                 one["detail"]]
        sheet.writerow([f"'{cell}" if cell.startswith(FORMULA) else cell for cell in cells])
    return Response(out.getvalue(), type="text/csv; charset=utf-8",
                    headers=[("Content-Disposition", 'attachment; filename="audit.csv"')])

