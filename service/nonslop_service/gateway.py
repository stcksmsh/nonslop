"""The only thing a review's container can reach: Claude's API with a real key it never sees, under a spending cap.

A container holds a random token that is worth one review. The gateway swaps in the key, lowers `max_tokens` to what the
budget still allows, and books the most a call can cost before it starts. Only the counts of a complete answer replace
that by the real cost: whatever breaks in between, and whoever breaks it, the call stays booked at its maximum.
"""
import http.client
import json
import logging
import secrets
import socketserver
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit

from .config import micros
from .core import Service, day_start, month_start
from .crypto import digest
from .db import new_id

log = logging.getLogger(__name__)
MAX_BODY = 40 * 1024 * 1024
MAX_CALLS = 256  # the relay lets each review have 16 of them
LEAST_OUTPUT = 1024
BYTES_PER_TOKEN = 3.5  # code and JSON run a little denser than prose
TOKEN_HOURS = 2
PASSED = ("anthropic-version", "anthropic-beta", "user-agent")
RETURNED = ("content-type", "request-id", "retry-after")
# These raise the price beyond the plans file, or let Anthropic's servers reach out for the container.
DROPPED = ("mcp_servers", "container", "speed", "inference_geo", "fallbacks")
REVIEW_CALLS = 24  # of one review at once; a caller that hung up still counts until the answer is complete
# Anthropic turned the call away before a model ran. After any other error one may have.
TURNED_AWAY = (*range(400, 500), 529)
CLIENT_TOOLS = ("custom", "bash_", "text_editor_", "memory_", "computer_", "tool_search_tool_")


class Refused(Exception):
    def __init__(self, status: int, kind: str, message: str) -> None:
        super().__init__(message)
        self.status, self.kind = status, kind


def issue_token(service: Service, review: str, account: str, source: str, model: str, cap: int) -> str:
    token = f"nsr_{secrets.token_urlsafe(32)}"
    service.db.insert("model_tokens", token_hash=digest(token), review_id=review, account_id=account,
                      key_source=source, model=model, cap=cap, expires=time.time() + TOKEN_HOURS * 3600)
    return token


def revoke_tokens(service: Service, review: str) -> None:
    service.db.run("DELETE FROM model_tokens WHERE review_id = ?", review)


def reaches_out(value: object) -> bool:
    """Whether a message makes Anthropic's servers load an address or a stored file, which would be a way out."""
    if isinstance(value, dict):
        source = value.get("source")
        if isinstance(source, dict) and source.get("type") in ("url", "file"):
            return True
        return any(map(reaches_out, value.values()))
    return isinstance(value, list) and any(map(reaches_out, value))


class Gateway:
    def __init__(self, service: Service) -> None:
        self.service, self.config, self.db = service, service.config, service.db
        self.running: Counter[str] = Counter()
        self.lock = threading.Lock()

    @contextmanager
    def one_of_few(self, review: str) -> Iterator[None]:
        """Keeps one review from taking all of the MAX_CALLS that the others need too."""
        with self.lock:
            if self.running[review] >= REVIEW_CALLS:
                raise Refused(429, "rate_limit_error", "This review makes too many calls at once.")
            self.running[review] += 1
        try:
            yield
        finally:
            with self.lock:
                self.running[review] -= 1
                if not self.running[review]:
                    del self.running[review]

    def token(self, headers) -> dict:
        given = headers.get("x-api-key") or headers.get("authorization", "").removeprefix("Bearer ").strip()
        row = self.db.one("SELECT * FROM model_tokens WHERE token_hash = ? AND expires > ?", digest(given), time.time())
        if not given or row is None:
            raise Refused(401, "authentication_error", "This review has ended.")
        return dict(row)

    def checked(self, raw: bytes, token: dict) -> dict:
        try:
            body = json.loads(raw)
            model, tools, messages = body["model"], body.get("tools") or [], body["messages"]
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
            raise Refused(400, "invalid_request_error", "not a messages request") from error
        prices = self.config.prices
        if model not in self.config.models or prices[model].output > prices[token["model"]].output:
            raise Refused(400, "invalid_request_error", f"This review may not use the model {str(model)[:80]}.")
        for tool in tools:
            kind = tool.get("type") if isinstance(tool, dict) else ""
            if kind is not None and not str(kind).startswith(CLIENT_TOOLS):
                raise Refused(400, "invalid_request_error", f"This review may not use the tool type {str(kind)[:80]}.")
        if reaches_out(messages) or reaches_out(body.get("system")):
            raise Refused(400, "invalid_request_error", "Content must be sent in the request, not by address.")
        for name in DROPPED:
            body.pop(name, None)
        return body

    def left(self, token: dict) -> int:
        """What this call may cost, by the tightest cap. Read anew each time, so a smaller plan counts at once."""
        now, account = time.time(), self.service.account(token["account_id"])
        if account is None or account["delete_after"] is not None:
            raise Refused(401, "authentication_error", "This account is being deleted.")
        spent = self.db.value("SELECT COALESCE(SUM(cost), 0) AS v FROM usage WHERE review_id = ?", token["review_id"])
        rest = [token["cap"] - int(spent)]
        if token["key_source"] == "service":
            cap = self.service.month_cap(account)
            if cap is not None:
                rest.append(cap - self.service.spent(account["id"], month_start(now)))
            if not self.config.self_hosted:
                rest.append(micros(self.config.own_key_daily_cap) - self.service.spent(None, day_start(now)))
        return min(rest)

    def book(self, token: dict, body: dict, size: int) -> str:
        """Reserves the most the call can cost and lowers its output limit to what is left."""
        price = self.config.prices[body["model"]]
        write = price.cache_write_1h if '"1h"' in json.dumps(body.get("system", "")) + json.dumps(body["messages"][-2:]) \
            else price.cache_write
        asked = body.get("max_tokens")
        if type(asked) is not int or asked < 1:
            raise Refused(400, "invalid_request_error", "max_tokens is missing")
        with self.db.tx():
            prompt = round(size / BYTES_PER_TOKEN * max(price.input, write))
            affordable = int((self.left(token) - prompt) / price.output)
            allowed = min(asked, affordable)
            thinking = body.get("thinking")
            least = thinking.get("budget_tokens") if isinstance(thinking, dict) else 0
            if allowed < asked and allowed < max(LEAST_OUTPUT, (least if type(least) is int else 0) + 1):
                raise Refused(402, "billing_error", "The model budget of this review is used up.")
            body["max_tokens"] = allowed
            usage = new_id("use")
            self.db.insert("usage", id=usage, account_id=token["account_id"], review_id=token["review_id"],
                           key_source=token["key_source"], model=body["model"], settled=0, created=time.time(),
                           cost=prompt + round(allowed * price.output))
            self.total(token["review_id"])
        return usage

    def settle(self, usage: str, token: dict, model: str, tokens: dict[str, int]) -> None:
        with self.db.tx():
            self.db.run("UPDATE usage SET cost = ?, tokens = ?, settled = 1 WHERE id = ?",
                        self.config.prices[model].cost(tokens), json.dumps(tokens), usage)
            self.total(token["review_id"])

    def drop(self, usage: str, token: dict) -> None:
        with self.db.tx():
            self.db.run("DELETE FROM usage WHERE id = ?", usage)
            self.total(token["review_id"])

    def total(self, review: str) -> None:
        self.db.run("UPDATE reviews SET cost = (SELECT COALESCE(SUM(cost), 0) FROM usage WHERE review_id = ?) "
                    "WHERE id = ?", review, review)

    def key(self, token: dict) -> dict[str, str]:
        """The real credential as headers. An account that removed its key ends its running reviews too."""
        if token["key_source"] == "account":
            key = self.service.model_key(self.service.account(token["account_id"]))
        else:
            key = self.config.anthropic_key or self.config.claude_oauth
        if not key:
            raise Refused(401, "authentication_error", "The model key was removed.")
        return {"authorization": f"Bearer {key}"} if key.startswith("sk-ant-oat") else {"x-api-key": key}


class Meter:
    """Reads the token counts out of an answer while it passes through."""

    def __init__(self) -> None:
        self.tokens: dict[str, int] = {}
        self.rest, self.ended = b"", False

    def count(self, usage: dict) -> None:
        written = usage.get("cache_creation_input_tokens") or 0
        long = (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
        found = {"input": usage.get("input_tokens"), "cache_read": usage.get("cache_read_input_tokens"),
                 "output": usage.get("output_tokens")}
        if written:
            found |= {"cache_write": max(written - long, 0), "cache_write_1h": long}
        for name, value in found.items():  # the counts only grow while an answer streams
            if type(value) is int:
                self.tokens[name] = max(self.tokens.get(name, 0), value)

    def feed(self, chunk: bytes) -> None:
        *lines, self.rest = (self.rest + chunk).split(b"\n")
        for line in lines:
            if not line.startswith(b"data:"):
                continue
            try:
                event = json.loads(line[5:])
            except ValueError:
                continue
            if event.get("type") == "message_start":
                self.count(event["message"].get("usage") or {})
            elif event.get("type") == "message_delta":
                self.count(event.get("usage") or {})
            elif event.get("type") == "message_stop":
                self.end()

    def whole(self, raw: bytes) -> None:
        """An answer that was not streamed; half of one is no JSON and leaves the price unknown."""
        try:
            self.count(json.loads(raw).get("usage") or {})
        except (ValueError, AttributeError):
            return
        self.end()

    def end(self) -> None:
        self.ended = {"input", "output"} <= self.tokens.keys()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60
    gateway: Gateway

    def log_message(self, format: str, *args: object) -> None:
        """Nothing: requests hold customers' code."""

    def refuse(self, error: Refused) -> None:
        self.answer(error.status, json.dumps({"type": "error", "error": {"type": error.kind, "message": str(error)}}))

    def answer(self, status: int, text: str) -> None:
        self.close_connection = True
        raw = text.encode()
        self.send_response(status)
        for name, value in (("Content-Type", "application/json"), ("Content-Length", len(raw)), ("Connection", "close")):
            self.send_header(name, str(value))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def do_GET(self) -> None:
        ready = self.path == "/healthz"
        self.answer(200 if ready else 404, json.dumps({"ok": ready}))

    do_HEAD = do_GET

    def do_POST(self) -> None:
        try:
            self.forward()
        except Refused as error:
            self.refuse(error)
        except OSError:
            self.close_connection = True  # the container is gone
        finally:
            self.gateway.db.close()

    def forward(self) -> None:
        path, gateway = self.path.split("?")[0], self.gateway
        if path not in ("/v1/messages", "/v1/messages/count_tokens"):
            raise Refused(404, "not_found_error", "not available to reviews")
        length = self.headers.get("content-length", "")
        if self.headers.get("transfer-encoding") or not length.isdecimal() or int(length) > MAX_BODY:
            raise Refused(413, "request_too_large", "the request needs a Content-Length below 40 MB")
        token = gateway.token(self.headers)
        body = gateway.checked(self.rfile.read(int(length)), token)
        headers = {name: self.headers[name] for name in PASSED if self.headers[name]}
        headers |= gateway.key(token) | {"content-type": "application/json", "accept-encoding": "identity"}
        if "authorization" in headers and "oauth-" not in headers.get("anthropic-beta", ""):
            headers["anthropic-beta"] = ",".join(filter(None, [headers.get("anthropic-beta"), "oauth-2025-04-20"]))
        with gateway.one_of_few(token["review_id"]):
            if path.endswith("count_tokens"):
                self.relay(self.connect(), path, headers, body, Meter())
                return
            usage, meter = gateway.book(token, body, int(length)), Meter()
            try:
                upstream = self.connect()
            except Refused:
                gateway.drop(usage, token)
                raise
            status = self.relay(upstream, path, headers, body, meter)
            if meter.ended:
                gateway.settle(usage, token, body["model"], meter.tokens)
            elif status in TURNED_AWAY:
                gateway.drop(usage, token)
            else:
                log.warning("review %s: a call without a price (status %s) stays booked at its maximum", token["review_id"], status)

    def connect(self) -> http.client.HTTPConnection:
        """Apart from sending, because a call that never left is the only failure that is surely free."""
        base = urlsplit(self.gateway.config.anthropic_api)
        kind = http.client.HTTPSConnection if base.scheme == "https" else http.client.HTTPConnection
        upstream = kind(base.hostname or "", base.port, timeout=600)
        try:
            upstream.connect()
        except OSError as error:
            raise Refused(502, "api_error", "Claude's API does not answer.") from error
        return upstream

    def relay(self, upstream: http.client.HTTPConnection, path: str, headers: dict, body: dict, meter: Meter) -> int:
        """Sends the call on and streams the answer back as it comes. It reads to the end even when the caller has left,
        because the price comes last."""
        try:
            try:
                upstream.request("POST", urlsplit(self.gateway.config.anthropic_api).path + path, json.dumps(body).encode(),
                                 headers)
                answer = upstream.getresponse()
            except (OSError, http.client.HTTPException) as error:
                raise Refused(502, "api_error", "Claude's API does not answer.") from error
            self.close_connection = True
            self.send_response(answer.status)
            for name in RETURNED:
                if answer.headers[name]:
                    self.send_header(name, answer.headers[name])
            self.send_header("Connection", "close")
            listening = self.passed_on(self.end_headers)
            streamed = "event-stream" in (answer.headers["content-type"] or "")
            whole = b""
            try:
                while chunk := answer.read1(65536):
                    if streamed:
                        meter.feed(chunk)
                    else:
                        whole += chunk
                    listening = listening and self.passed_on(self.wfile.write, chunk)
            except (OSError, http.client.HTTPException) as error:
                log.warning("Claude's API broke off: %s", error)
            if not streamed and answer.status == 200:
                meter.whole(whole)
            return answer.status
        finally:
            upstream.close()

    def passed_on(self, write: Callable[..., object], *args: bytes) -> bool:
        try:
            write(*args)
        except OSError:
            return False
        return True


class Server(socketserver.ThreadingMixIn, HTTPServer):
    """Threads, but never more than MAX_CALLS: whoever connects runs untrusted code."""
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, address: tuple[str, int], service: Service) -> None:
        self.free = threading.BoundedSemaphore(MAX_CALLS)
        super().__init__(address, type("Bound", (Handler,), {"gateway": Gateway(service)}))

    def process_request(self, request, client_address) -> None:
        self.free.acquire()
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.free.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.free.release()

    def handle_error(self, request, client_address) -> None:
        """A connection that broke is the container's business; anything else must be seen."""
        if not isinstance(sys.exc_info()[1], OSError):
            log.exception("a model call broke")
