"""The pieces pages are made of: the frame, tiles, lists, forms and the words for each state. No scripts, no inline styles."""
import json
import re
import shlex
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from urllib.parse import quote, urlencode

from . import VERSION, auth
from .core import RECHECKS, dollars
from .render import outcome
from .web import Request, Safe, html

PLACEHOLDER = "Prices are placeholders until the operator has decided them."
NAME = "nonslop"
SAID = {
    "saved": "Saved.", "key": "The model key is saved.", "unchecked": "The model key is saved, but Anthropic could not "
    "be reached to check it.", "nokey": "The model key is removed.", "asked": "Asked for a new review. It shows up here "
    "in a few seconds.", "stopping": "Asked to stop. This takes a few seconds.", "alarm": "Marked as a false alarm. This "
    "bug is not reported in this repository again.", "noalarm": "Counted as a real bug again.", "seat": "Seat assigned.",
    "noseat": "Seat freed.", "seats": "The number of seats is changed at Stripe.", "leaving": "Deletion has started. The "
    "data is gone within a few minutes.", "kept": "The deletion is cancelled.", "out": "You are signed out."}
ERRORS = {400: "That did not work", 403: "Not allowed", 404: "Nothing here", 405: "Nothing here", 413: "Too large",
          421: "Wrong address", 500: "Something broke", 502: "GitHub did not answer", 503: "Not ready"}
HINTS = {404: "The page does not exist, or your GitHub account has no access to it. If you just got access on GitHub, sign "
              "out and in again.",
         500: "The error is in the service's log. Try again in a minute."}
REVIEW_STATES = {"queued": "Waiting", "running": "Running"}
CAUSES = {"opened": "pull request opened", "pushed": "new commit", "recheck": "new commit, earlier bugs only",
          "merge": "merged, earlier bugs only"}
CODE = re.compile(r"`([^`\n]+)`")


# The frame

def page(request: Request, title: str, *body: object, heading: object = None, refresh: bool = False) -> Safe:
    config = request.service.config
    return html("""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{refresh}<title>{title} - {name}</title>
<link rel="icon" href="/static/favicon.svg">
<link rel="stylesheet" href="/static/style.css?v={version}">
</head>
<body>
<a class="skip" href="#main">Skip to the content</a>
<header class="top"><a class="brand" href="/"><img src="/static/mark.svg" alt="" width="28" height="28">{name}</a>
{who}</header>
{tabs}<main id="main">
{said}<h1>{heading}</h1>
{body}
</main>
<footer>{links}</footer>
</body>
</html>
""", title=title, name=NAME, version=VERSION, heading=heading or title, body=body, who=who(request), tabs=tabs(request),
                said=said(request), refresh=Safe('<meta http-equiv="refresh" content="10">\n') if refresh else "",
                links=[html("<span>{text}</span>", text=text) for text in filter(None, [
                    config.operator and f"Run by {config.operator}",
                    config.terms_url and link(config.terms_url, "Terms"),
                    config.privacy_url and link(config.privacy_url, "Privacy"),
                    config.support_email and link(f"mailto:{config.support_email}", "Support"),
                    f"Version {VERSION}"])])


def who(request: Request) -> Safe:
    if request.user is None:
        return Safe("")
    operator = html('<a href="/operator">Operator</a>') if auth.is_operator(request.service, request.user) else ""
    return html('<div class="who">{operator}<span>{login}</span>{out}</div>', operator=operator,
                login=request.user["login"], out=button(request, "/logout", "Sign out", kind="plain"))


def tabs(request: Request) -> Safe:
    if request.account is None:
        return Safe("")
    base = home(request.account)
    names = [("", "Overview"), ("/reviews", "Reviews"), ("/bugs", "Bugs")]
    if request.owner:
        names += [("/usage", "Usage"), ("/team", "Team"), ("/settings", "Settings")]
        names += [] if request.service.config.self_hosted else [("/billing", "Billing")]
        names += [("/audit", "Audit log")]
    here = "/" + "/".join(request.path.split("/")[3:4]) if request.path.count("/") > 2 else ""
    return html('<nav aria-label="Account"><strong>{login}</strong><ul>{items}</ul></nav>\n',
                login=request.account["login"],
                items=[html('<li><a href="{to}"{now}>{text}</a></li>', to=base + path, text=text,
                            now=Safe(' aria-current="page"') if path == here else "") for path, text in names])


def said(request: Request) -> Safe:
    """Only our own sentences, by name: a link cannot put words on the page."""
    text = SAID.get(request.query.get("said", ""))
    return html('<p class="said" role="status">{text}</p>\n', text=text) if text else Safe("")


def error_page(request: Request, status: int, message: str) -> Safe:
    title = ERRORS.get(status, "That did not work")
    text = message or HINTS.get(status, "")
    return page(request, title, html("<p>{text}</p>\n", text=text) if text else "",
                html('<p><a class="button" href="/">Go to the front page</a></p>'))


# Links and forms

def link(to: str, text: object) -> Safe:
    return html('<a href="{to}">{text}</a>', to=to, text=text)


def home(account: dict) -> str:
    return f"/a/{quote(account['login'], safe='')}"


def pull_url(request: Request, repo: str, number: int) -> str:
    return f"{request.service.config.github_url}/{quote(repo, safe='/')}/pull/{number}"


def form(request: Request, action: str, *inside: object, kind: str = "") -> Safe:
    return html('<form method="post" action="{action}" class="{kind}"><input type="hidden" name="csrf" value="{csrf}">'
                '{inside}</form>', action=action, kind=kind, inside=inside,
                csrf=request.user["csrf"] if request.user else "")


def button(request: Request, action: str, text: str, kind: str = "button", **values: object) -> Safe:
    """A form with nothing to fill in."""
    return form(request, action, hidden(**values), submit(text, kind), kind="inline")


def submit(text: str, kind: str = "button") -> Safe:
    return html('<button class="{kind}">{text}</button>', kind=kind, text=text)


def hidden(**values: object) -> list[Safe]:
    return [html('<input type="hidden" name="{name}" value="{value}">', name=name, value=value)
            for name, value in values.items()]


def labelled(name: str, label: str, control: Safe, hint: object = "") -> Safe:
    return html('<div class="field"><label for="{name}">{label}</label>{hint}{control}</div>', name=name, label=label,
                control=control, hint=html('<p class="hint" id="{name}-hint">{hint}</p>', name=name, hint=hint) if hint else "")


def text_input(name: str, value: object = "", kind: str = "text", **more: object) -> Safe:
    extra = [html(' {key}="{value}"', key=key, value=one) for key, one in more.items()]
    return html('<input id="{name}" name="{name}" type="{kind}" value="{value}"{extra}>', name=name, kind=kind,
                value=str(value), extra=extra)


def select(name: str, options: Iterable[tuple[str, str]], chosen: str) -> Safe:
    return html('<select id="{name}" name="{name}">{options}</select>', name=name, options=[
        html('<option value="{value}"{now}>{text}</option>', value=value, text=text,
             now=Safe(" selected") if value == chosen else "") for value, text in options])


def checkbox(name: str, label: str, on: bool, hint: str = "") -> Safe:
    return html('<div class="field check"><input type="checkbox" id="{name}" name="{name}" value="1"{now}>'
                '<label for="{name}">{label}</label>{hint}</div>', name=name, label=label,
                now=Safe(" checked") if on else "", hint=html('<p class="hint">{hint}</p>', hint=hint) if hint else "")


# Figures and lists

def ago(when: float | None) -> Safe:
    if when is None:
        return Safe("never")
    moment, past = datetime.fromtimestamp(when, UTC), time.time() - when
    if past < 90:
        text = "just now"
    elif past < 5400:
        text = f"{round(past / 60)} minutes ago"
    elif past < 36 * 3600:
        text = f"{round(past / 3600)} hours ago"
    else:
        text = day(when)
    return html('<time datetime="{iso}" title="{full}">{text}</time>', iso=moment.isoformat(timespec="seconds"),
                full=moment.strftime("%Y-%m-%d %H:%M UTC"), text=text)


def day(when: float) -> str:
    moment = datetime.fromtimestamp(when, UTC)
    return f"{moment.day} {moment:%B %Y}"


def count(number: int, thing: str, things: str = "") -> str:
    return f"{number:,} {thing if number == 1 else things or thing + 's'}"


def tiles(*found: tuple[str, object, object]) -> Safe:
    """Label, figure, and a line that says what the figure counts."""
    return html('<dl class="tiles">{tiles}</dl>\n', tiles=[
        html('<div><dt>{label}</dt><dd><b>{figure}</b><span>{note}</span></dd></div>', label=label, figure=figure, note=note)
        for label, figure, note in found])


def rows(found: Iterable[Safe]) -> Safe:
    return html('<ul class="rows">{rows}</ul>\n', rows=found)


def row(title: object, meta: Iterable[object], side: object = "") -> Safe:
    return html('<li><div><h3>{title}</h3><p class="meta">{meta}</p></div><div class="side">{side}</div></li>\n',
                title=title, side=side, meta=[html("<span>{part}</span>", part=part) for part in meta if part])


def badge(text: str, kind: str = "") -> Safe:
    return html('<span class="badge {kind}">{text}</span>', text=text, kind=kind)


def empty(text: object) -> Safe:
    return html('<p class="empty">{text}</p>\n', text=text)


def table(heads: list[str], lines: Iterable[Iterable[object]]) -> Safe:
    """The columns after the first are figures. It scrolls by itself on a narrow screen."""
    return html('<div class="wide" tabindex="0" role="region" aria-label="{label}"><table><thead><tr>{heads}</tr></thead>'
                "<tbody>{lines}</tbody></table></div>\n", label=heads[0],
                heads=[html('<th scope="col">{text}</th>', text=text) for text in heads],
                lines=[html("<tr>{cells}</tr>", cells=[html("<td>{cell}</td>", cell=cell) for cell in line])
                       for line in lines])


def pager(to: str, params: dict[str, str], found: list, size: int, column: str = "created") -> Safe:
    if len(found) < size:
        return Safe("")
    query = urlencode({name: value for name, value in params.items() if value} | {"before": repr(found[-1][column])})
    return html('<p><a class="button" href="{to}">Older</a></p>', to=f"{to}?{query}")


# Reviews and bugs

def busy(reviews: list[dict]) -> bool:
    return any(one["state"] in REVIEW_STATES for one in reviews)


def review_badge(review: dict, bugs: int) -> Safe:
    state = review["state"]
    if state in REVIEW_STATES:
        return badge(REVIEW_STATES[state], state)
    said = outcome(state, bugs, review["cause"] in RECHECKS, state == "done" and bool(review["reason"]))
    failed = state == "failed" or (state == "done" and review["reason"])
    return badge(said.title, {"failure": "bad", "success": "good"}.get(said.conclusion, "failed" if failed else ""))


def cause(review: dict) -> str:
    return CAUSES.get(review["cause"]) or review["cause"]


def review_row(request: Request, review: dict, repo: str, bugs: int) -> Safe:
    to = f"{home(request.account or {})}/reviews/{review['id']}"
    return row(link(to, review["title"] or f"Pull request {review['pr']}"),
               [f"{repo} #{review['pr']}", f"by {review['author']}", cause(review), ago(review["created"]),
                dollars(review["cost"]) if review["cost"] else ""], review_badge(review, bugs))


def bug_state(bug: dict, pull: str | None) -> Safe:
    if bug["false_alarm"]:
        return badge("False alarm")
    if bug["state"] == "fixed":
        return badge("Fixed", "good")
    if bug["state"] == "shipped":
        return badge("Merged unfixed", "bad")
    return badge("Closed unmerged") if pull == "closed" else badge("Open", "bad")


def place(bug: dict) -> str:
    return f"{bug['file']}:{bug['line']}" if bug["line"] else bug["file"]


def folded(title: str, *inside: object) -> Safe:
    return html("<details><summary>{title}</summary>{inside}</details>\n", title=title, inside=inside)


def code(text: str) -> Safe:
    return html('<pre tabindex="0">{text}</pre>\n', text=text)


def proof(bug: dict) -> list[Safe]:
    held = json.loads(bug["proof"])
    old = held["output_base"]
    return [
        html("<h4>{text}</h4>", text="Command that fails" if held["status"] == "proven" else
             "Command that fails here and passes with the suggested fix"),
        code(shlex.join(held["command"])),
        folded("What it printed", code(held["output_head"])) if held["output_head"] else Safe(""),
        folded("What it printed before this change", code(old)) if old else Safe(""),
        *(folded(f"File for the proof: {path}", code(body)) for path, body in held["files"].items()),
        folded("Suggested fix", code(bug["fix"])) if bug["fix"] else Safe("")]


def paragraphs(text: str) -> list[Safe]:
    return [html("<p>{part}</p>\n", part=[html("<code>{code}</code>", code=bit) if place % 2 else bit
                                         for place, bit in enumerate(CODE.split(part))])
            for part in text.split("\n\n") if part.strip()]

