"""The small web server under the pages: escaping, requests, routes, sign-in checks, and limits on what a stranger can tie up.

Every template value is escaped unless it is already `Safe`, and every route names who may open it. A page that needs an
account finds it through the reader's own memberships, so another tenant's id is simply not found.
"""
import hmac
import logging
import re
import socket
import string
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from html import escape
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

from . import auth
from .billing import load_billing
from .core import Service

log = logging.getLogger(__name__)
MB = 1 << 20
FORM_LIMIT = MB // 8
READ_SECONDS = 60  # for the whole request, however slowly it trickles in
IDLE_SECONDS = 15
THREADS = 16
WAITING = 64


# HTML

class Safe(str):
    """Text that is HTML already."""


def esc(value: object) -> Safe:
    if isinstance(value, Safe):
        return value
    if value is None or value is False:
        return Safe("")
    if isinstance(value, Iterable) and not isinstance(value, str):
        return Safe("".join(esc(one) for one in value))
    return Safe(escape(str(value)))


class Escaper(string.Formatter):
    def format_field(self, value: object, format_spec: str) -> str:
        return esc(format(value, format_spec) if format_spec else value)


def html(template: str, **values: object) -> Safe:
    """The only way to build markup: `{name}` is escaped, a list is joined, None and False are nothing."""
    return Safe(Escaper().vformat(template, (), values))


# Requests and answers

class Http(Exception):
    """An answer that is not the page: a status and a sentence for the reader."""

    def __init__(self, status: int, message: str = "") -> None:
        super().__init__(message)
        self.status, self.message = status, message


@dataclass
class Response:
    body: str | bytes = ""
    status: int = 200
    type: str = "text/html; charset=utf-8"
    headers: list[tuple[str, str]] = field(default_factory=list)


def redirect(to: str, *headers: tuple[str, str]) -> Response:
    return Response(status=303, headers=[("Location", to), *headers])


@dataclass
class Request:
    service: Service
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes = b""
    user: dict | None = None  # the signed-in person, with the session's csrf token
    account: dict | None = None  # the account of this page, with the reader's `role`
    repos: dict[int, dict] = field(default_factory=dict)  # those the reader may see, with `can_write`

    @property
    def form(self) -> dict[str, str]:
        if self.headers.get("content-type", "").split(";")[0].strip() != "application/x-www-form-urlencoded":
            return {}
        return fields(self.body.decode("utf-8", "replace"))

    @property
    def cookies(self) -> dict[str, str]:
        try:
            return {name: one.value for name, one in SimpleCookie(self.headers.get("cookie", "")).items()}
        except CookieError:
            return {}

    @property
    def owner(self) -> bool:
        return bool(self.account and self.account["role"] == "owner")


def fields(text: str) -> dict[str, str]:
    try:
        return {name: values[-1] for name, values in parse_qs(text, keep_blank_values=True, max_num_fields=500).items()}
    except ValueError:
        return {}


# Routes

Handler = Callable[..., Response | Safe]
ROUTES: list[tuple[str, re.Pattern, str, Handler]] = []
LEVELS = ("machine", "public", "user", "member", "owner", "operator")
SIZES = {"/webhooks/github": 25 * MB, "/webhooks/stripe": MB}


def route(method: str, path: str, level: str) -> Callable[[Handler], Handler]:
    """`machine` routes prove themselves by signature. Every other POST needs the csrf token of a signed-in session."""
    if level not in LEVELS:
        raise ValueError(level)
    pattern = re.compile(re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", path))

    def keep(handler: Handler) -> Handler:
        ROUTES.append((method, pattern, level, handler))
        return handler
    return keep


def find(method: str, path: str) -> tuple[str, Handler, dict[str, str]]:
    known = False
    for allowed, pattern, level, handler in ROUTES:
        if match := pattern.fullmatch(path):
            if allowed == method:
                return level, handler, {name: unquote(value) for name, value in match.groupdict().items()}
            known = True
    raise Http(405 if known else 404)


def check_post(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is not None and origin != request.service.config.url:
        raise Http(403, "This form was sent from another site.")
    wanted = request.user["csrf"] if request.user else ""
    if not wanted or not hmac.compare_digest(request.form.get("csrf", "").encode(), wanted.encode()):
        raise Http(403, "This page was open too long, or you signed in again since. Go back, reload it and try once more.")


def check_level(request: Request, level: str, values: dict[str, str]) -> None:
    if level in ("machine", "public"):
        return
    if request.user is None:
        if request.method != "GET":
            raise Http(403, "You are signed out. Sign in and try again.")
        raise SignIn
    if level == "operator":
        if not auth.is_operator(request.service, request.user):
            raise Http(404)
    elif level != "user":
        request.account = auth.account_of(request.service, request.user, values.pop("login"))
        if request.account is None:
            raise Http(404)
        request.repos = auth.repos_of(request.service, request.user, request.account)
        if level == "owner" and not request.owner:
            raise Http(403, "Only owners of this account can open this page.")


class SignIn(Exception):
    """The page needs a signed-in reader."""


def security_headers(service: Service) -> list[tuple[str, str]]:
    config = service.config
    found = [
        ("Content-Security-Policy", "default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; "
         f"frame-ancestors 'none'; form-action 'self' {config.github_url} https://checkout.stripe.com "
         "https://billing.stripe.com"),
        ("Referrer-Policy", "same-origin"), ("X-Content-Type-Options", "nosniff"),
        ("Cross-Origin-Opener-Policy", "same-origin"), ("Cache-Control", "no-store")]
    return found + ([("Strict-Transport-Security", "max-age=31536000")] if config.secure else [])


class Site:
    """Turns a request into an answer. Knows nothing of sockets, so tests can call it directly."""

    def __init__(self, service: Service, error_page: Callable[[Request, int, str], str]) -> None:
        self.service, self.error_page = service, error_page
        self.billing = load_billing(service)
        self.host = urlsplit(service.config.url).netloc

    def answer(self, request: Request) -> Response:
        try:
            return self.checked(request)
        except SignIn:
            return redirect(f"/login?next={quote(request.path, safe='/')}")
        except Http as stop:
            return Response(self.error_page(request, stop.status, stop.message), stop.status)
        except Exception:
            log.exception("%s %s failed", request.method, request.path)
            return Response(self.error_page(request, 500, ""), 500)

    def checked(self, request: Request) -> Response:
        level, handler, values = find(request.method, request.path)
        if level != "machine":
            # One name only: another one could be a page of someone else's that points here.
            if request.headers.get("host", "").lower() != self.host.lower():
                if request.method == "GET":
                    query = f"?{urlencode(request.query)}" if request.query else ""
                    return redirect(self.service.config.url + quote(request.path, safe="/%") + query)
                raise Http(421, f"This service answers at {self.service.config.url}.")
            request.user = auth.session_user(self.service, request.cookies)
            check_level(request, level, values)
            if request.method == "POST":
                check_post(request)
        found = handler(self, request, **values)
        return found if isinstance(found, Response) else Response(found)


# The server

class Web(HTTPServer):
    """A fixed number of threads. Connections beyond the waiting room are closed, and slow senders are cut off."""

    daemon_threads = True
    request_queue_size = 128

    def __init__(self, address: tuple[str, int], site: Site) -> None:
        super().__init__(address, Connection)
        self.site = site
        self.pool = ThreadPoolExecutor(THREADS, thread_name_prefix="web")
        self.room = threading.BoundedSemaphore(THREADS + WAITING)
        self.reading: dict[Any, float] = {}
        self.stopped = threading.Event()
        threading.Thread(target=self.reap, daemon=True).start()

    def process_request(self, request, client_address) -> None:
        if not self.room.acquire(blocking=False):
            self.shutdown_request(request)
            return
        self.reading[request] = time.monotonic() + READ_SECONDS
        self.pool.submit(self.process, request, client_address)

    def process(self, request, client_address) -> None:
        try:
            self.finish_request(request, client_address)
        except OSError as error:
            log.debug("a connection broke: %s", error)
        except Exception:
            log.exception("a connection failed")
        finally:
            self.reading.pop(request, None)
            self.shutdown_request(request)
            self.room.release()

    def reap(self) -> None:
        while not self.stopped.wait(2):
            now = time.monotonic()
            for connection, until in list(self.reading.items()):
                if until < now:
                    try:
                        connection.shutdown(socket.SHUT_RDWR)
                    except OSError as error:
                        log.debug("a slow connection was gone already: %s", error)

    def server_close(self) -> None:
        self.stopped.set()
        super().server_close()
        self.pool.shutdown(wait=True, cancel_futures=True)


class Connection(BaseHTTPRequestHandler):
    timeout = IDLE_SECONDS
    server_version, sys_version = "web", ""

    @property
    def web(self) -> Web:
        if not isinstance(self.server, Web):
            raise TypeError("a Connection belongs to a Web server")
        return self.server

    def do_GET(self) -> None:
        self.serve("GET")

    def do_HEAD(self) -> None:
        self.serve("GET")

    def do_POST(self) -> None:
        self.serve("POST")

    def serve(self, method: str) -> None:
        site = self.web.site
        target = urlsplit(self.path if self.path.startswith("/") else "/")
        request = Request(site.service, method, target.path, fields(target.query),
                          {name.lower(): value for name, value in self.headers.items()})
        try:
            request.body = self.read_body(method, target.path)
        except Http as stop:
            self.send(site, Response(site.error_page(request, stop.status, stop.message), stop.status))
            return
        self.web.reading.pop(self.connection, None)
        self.send(site, site.answer(request))

    def read_body(self, method: str, path: str) -> bytes:
        if "Transfer-Encoding" in self.headers:
            raise Http(411, "Send a Content-Length.")
        text = self.headers.get("Content-Length") or "0"
        length = int(text) if text.isascii() and text.isdigit() and len(text) < 12 else -1
        if length < 0:
            raise Http(400, "That is not a length.")
        if length > SIZES.get(path, FORM_LIMIT) or (length and method != "POST"):
            raise Http(413, "That is too large.")
        body = self.rfile.read(length)
        if len(body) < length:
            raise ConnectionError("the request was cut short")
        return body

    def send(self, site: Site, response: Response) -> None:
        body = response.body.encode() if isinstance(response.body, str) else response.body
        self.send_response(response.status)
        mine = {name for name, _ in response.headers}
        for name, value in (("Content-Type", response.type), ("Content-Length", str(len(body))),
                            *security_headers(site.service)):
            if name not in mine:
                self.send_header(name, value)
        for name, value in response.headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Without the query: it can hold a sign-in code."""
        log.info("%s %s", self.command, urlsplit(getattr(self, "path", "")).path)

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        log.info("%s %s %s", self.command, urlsplit(self.path).path, int(code) if isinstance(code, HTTPStatus) else code)
