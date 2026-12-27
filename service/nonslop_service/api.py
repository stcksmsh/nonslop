"""The only way this service calls out: fixed hosts from the configuration, no redirects, bounded answers."""
import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode, urlsplit

from . import VERSION

MAX_ANSWER = 20 * 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


class ApiError(Exception):
    """An answer that is not a success. `retry` tells the queue whether trying again can help."""

    def __init__(self, status: int, message: str, retry_after: float = 0) -> None:
        super().__init__(f"{status}: {message}" if status else message)
        self.status, self.retry_after = status, retry_after
        self.retry = status in (0, 408, 409, 425, 429) or status >= 500 or retry_after > 0


class Api:
    """One remote service. Paths are built by this package, never taken from a payload."""

    def __init__(self, base: str, headers: Mapping[str, str] | None = None, timeout: float = 30) -> None:
        self.base, self.headers, self.timeout = base.rstrip("/"), dict(headers or {}), timeout

    def call(self, method: str, path: str, *, body: object = None, form: Mapping | None = None,
             headers: Mapping[str, str] | None = None) -> Any:
        target = f"{self.base}{path}"
        if not path.startswith("/") or urlsplit(target).netloc != urlsplit(self.base).netloc or \
                any(ch <= " " or ch == "\\" for ch in path) or "/.." in path:
            raise ValueError(f"refused to call {path!r}")
        sent = {"User-Agent": f"nonslop-service/{VERSION}", "Accept": "application/json",
                **self.headers, **(headers or {})}
        data = None
        if form is not None:
            data = urlencode(form).encode()
            sent["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body).encode()
            sent["Content-Type"] = "application/json"
        request = urllib.request.Request(target, data=data, headers=sent, method=method)
        try:
            with OPENER.open(request, timeout=self.timeout) as answer:
                raw = answer.read(MAX_ANSWER + 1)
        except urllib.error.HTTPError as error:
            raise problem(error) from error
        except OSError as error:
            raise ApiError(0, f"no answer from {urlsplit(self.base).hostname}: {error}") from error
        if len(raw) > MAX_ANSWER:
            raise ApiError(502, "the answer is too large")
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError as error:
            raise ApiError(502, "the answer is not JSON") from error


def problem(error: urllib.error.HTTPError) -> ApiError:
    raw = error.read(20_000)
    try:
        parsed = json.loads(raw)
        message = parsed.get("message") or parsed.get("error") or ""
        message = message.get("message", "") if isinstance(message, dict) else str(message)
    except (ValueError, AttributeError):
        message = ""
    wait = error.headers.get("Retry-After", "")
    after = float(wait) if wait.isdecimal() else 0
    # GitHub answers 403 once the hourly budget is used up; that passes, a refused permission does not.
    if not after and error.headers.get("X-RateLimit-Remaining") == "0":
        after = 300
    return ApiError(error.code, message[:300] or "no message", after)
