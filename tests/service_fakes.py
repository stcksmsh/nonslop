"""Stand-ins for GitHub, Stripe, Claude's API and Docker, and a whole service on top of them, for tests/test_service_*.py.

The fakes refuse what the real ones refuse: a token without the permission, a repository it was not made for, a comment
on a line outside the diff. run_all's glob does not match this file.
"""
import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

from harness import ROOT

sys.path.insert(0, str(ROOT))

HERE = Path(__file__).resolve().parent


def sh(*words: str, **env: str) -> str:
    return subprocess.run(words, env={**os.environ, **env}, capture_output=True, text=True, check=True).stdout.strip()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Fake:
    """An HTTP server on a free port. `trouble` maps `METHOD path-pattern` to a status, or to `drop` / `lose`."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.trouble: dict[str, list] = {}
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:
                """Quiet."""

            def serve(self) -> None:
                fake.serve(self)

            do_GET = do_POST = do_PATCH = do_DELETE = serve

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def planned(self, line: str):
        for pattern, plans in self.trouble.items():
            if plans and re.search(pattern, line):
                return plans.pop(0)
        return None

    def serve(self, request) -> None:
        raw = request.rfile.read(int(request.headers.get("content-length") or 0))
        parts = urlsplit(request.path)
        self.calls.append((request.command, request.path))
        plan = self.planned(f"{request.command} {request.path}")
        if plan == "drop":
            request.close_connection = True
            return
        if isinstance(plan, int):
            self.answer(request, plan, {"message": "planned trouble"})
            return
        query = dict(parse_qsl(parts.query))
        if self.raw(request, parts, raw):
            return
        kind = request.headers.get("content-type") or ""
        body = dict(parse_qsl(raw.decode())) if "form" in kind else json.loads(raw) if raw else {}
        status, value = self.handle(request.command, parts.path, query, body, request.headers)
        if plan == "lose":  # it happened, but the caller never hears of it
            request.close_connection = True
            return
        self.answer(request, status, value)

    def answer(self, request, status: int, value: object) -> None:
        raw = b"" if value is None else json.dumps(value).encode()
        request.send_response(status)
        request.send_header("Content-Type", "application/json")
        request.send_header("Content-Length", str(len(raw)))
        request.end_headers()
        request.wfile.write(raw)

    def raw(self, request, parts, body: bytes) -> bool:
        return False

    def handle(self, method: str, path: str, query: dict, body: dict, headers) -> tuple[int, object]:
        raise NotImplementedError

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class FakeGitHub(Fake):
    """Serves the REST calls the service makes, sign-in, and git over http."""

    WEBHOOK_SECRET = "hook-secret-of-the-fake"

    def __init__(self, work: Path) -> None:
        super().__init__()
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        self.work = work
        self.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.pem = self.private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                              serialization.NoEncryption()).decode()
        self.next, self.bot = 1000, "nonslop-test[bot]"
        self.users: dict[str, dict] = {}
        self.repos: dict[int, dict] = {}
        self.installations: dict[int, dict] = {}
        self.tokens: dict[str, dict] = {}
        self.codes: dict[str, dict] = {}
        self.pulls: dict[tuple[int, int], dict] = {}
        self.access: dict[tuple[int, str], str] = {}
        self.admins: set[tuple[str, str]] = set()
        self.checks: dict[int, dict] = {}
        self.reviews: dict[tuple[int, int], list[dict]] = {}
        self.comments: dict[tuple[int, int], list[dict]] = {}
        self.kept: list[dict] = []
        self.uninstalled: list[int] = []

    def new(self) -> int:
        self.next += 1
        return self.next

    # What a test sets up

    def user(self, login: str, kind: str = "User") -> dict:
        return self.users.setdefault(login, {"id": self.new(), "login": login, "type": kind})

    def repo(self, owner: str, name: str, private: bool = False) -> dict:
        path = self.work / "git" / owner / f"{name}.git"
        path.mkdir(parents=True)
        sh("git", "init", "--quiet", "--bare", str(path))
        for setting in ("uploadpack.allowReachableSHA1InWant", "uploadpack.allowAnySHA1InWant"):
            sh("git", "-C", str(path), "config", setting, "true")
        made = {"id": self.new(), "name": name, "full_name": f"{owner}/{name}", "private": private,
                "owner": self.users[owner], "path": path}
        self.repos[made["id"]] = made
        return made

    def install(self, owner: str, *repos: dict) -> int:
        number = self.new()
        self.installations[number] = {"id": number, "account": self.users[owner], "repos": [repo["id"] for repo in repos]}
        return number

    def commit(self, repo: dict, files: dict[str, str | None], parent: str = "", message: str = "change") -> str:
        """Commits `files` on top of `parent`; None removes a file."""
        index, git = self.work / f"index-{self.new()}", ("git", "-C", str(repo["path"]))
        env = {"GIT_INDEX_FILE": str(index), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
        if parent:
            sh(*git, "read-tree", parent, **env)
        for path, body in files.items():
            if body is None:
                sh(*git, "update-index", "--force-remove", path, **env)
                continue
            blob = subprocess.run([*git, "hash-object", "-w", "--stdin"], input=body, text=True, capture_output=True,
                                  check=True).stdout.strip()
            sh(*git, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", **env)
        tree = sh(*git, "write-tree", **env)
        made = sh(*git, "commit-tree", tree, "-m", message, *(("-p", parent) if parent else ()), **env)
        sh(*git, "update-ref", f"refs/heads/c-{made[:12]}", made)
        return made

    def open_pull(self, repo: dict, author: str, base: str, head: str, fork: bool = False, draft: bool = False,
                  title: str = "Change the sum") -> dict:
        number = 1 + sum(key[0] == repo["id"] for key in self.pulls)
        pull = {"number": number, "title": title, "state": "open", "draft": draft, "merged": False, "merged_at": None,
                "user": self.users[author], "base": {"sha": base, "repo": self.public(repo)},
                "head": {"sha": head, "repo": {"id": self.new() if fork else repo["id"]}}}
        self.pulls[repo["id"], number] = pull
        return pull

    def public(self, repo: dict) -> dict:
        return {key: value for key, value in repo.items() if key != "path"}

    # What GitHub sends

    def event(self, repo: dict, sender: str, **fields) -> dict:
        number = next(key for key, one in self.installations.items() if repo["id"] in one["repos"])
        return {"repository": self.public(repo), "installation": {"id": number}, "sender": self.users[sender], **fields}

    def pull_event(self, action: str, repo: dict, pull: dict) -> tuple[str, dict]:
        return "pull_request", self.event(repo, pull["user"]["login"], action=action, number=pull["number"],
                                          pull_request=json.loads(json.dumps(pull)))

    def install_event(self, action: str, number: int, sender: str) -> tuple[str, dict]:
        one = self.installations[number]
        return "installation", {"action": action, "installation": {"id": number, "account": one["account"]},
                                "sender": self.users[sender],
                                "repositories": [{key: self.repos[repo][key] for key in ("id", "name", "full_name", "private")}
                                                 for repo in one["repos"]]}

    def comment_event(self, repo: dict, pull: dict, login: str, body: str) -> tuple[str, dict]:
        return "issue_comment", self.event(repo, login, action="created", comment={
            "id": self.new(), "body": body, "author_association": "NONE" if self.may(repo["id"], login) == "none" else "MEMBER"},
                                           issue={"number": pull["number"], "pull_request": {"url": "x"}})

    def keep(self, event: str, payload: dict) -> str:
        """Puts a delivery on the list GitHub keeps for apps that ask for it later."""
        guid = f"guid-{self.new()}"
        self.kept.insert(0, {"id": self.new(), "guid": guid, "event": event, "payload": payload})
        return guid

    def sign(self, raw: bytes, secret: str = WEBHOOK_SECRET) -> str:
        return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()

    # The server

    def jwt_ok(self, token: str) -> bool:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        try:
            head, body, signature = token.split(".")
            self.private.public_key().verify(base64.urlsafe_b64decode(signature + "=="), f"{head}.{body}".encode(),
                                             padding.PKCS1v15(), hashes.SHA256())
            claims = json.loads(base64.urlsafe_b64decode(body + "=="))
        except (ValueError, InvalidSignature):
            return False
        return claims["iss"] == "77" and claims["iat"] <= time.time() < claims["exp"] <= time.time() + 600

    def raw(self, request, parts, body: bytes) -> bool:
        if ".git/" not in parts.path:
            return False
        name = parts.path.split(".git/")[0].strip("/")
        repo = next((one for one in self.repos.values() if one["full_name"] == name), None)
        given = request.headers.get("authorization", "").removeprefix("Basic ")
        token = self.tokens.get(base64.b64decode(given).decode().partition(":")[2], {})
        if repo is None or repo["id"] not in token.get("repos", ()) or "contents" not in token["permissions"]:
            self.answer(request, 401 if not token else 404, {"message": "Repository not found."})
            return True
        env = {"PATH": os.environ["PATH"], "GIT_PROJECT_ROOT": str(self.work / "git"), "GIT_HTTP_EXPORT_ALL": "1",
               "PATH_INFO": parts.path, "QUERY_STRING": parts.query, "REQUEST_METHOD": request.command,
               "CONTENT_TYPE": request.headers.get("content-type") or "", "REMOTE_USER": "app",
               "GIT_PROTOCOL": request.headers.get("git-protocol") or "", "CONTENT_LENGTH": str(len(body)),
               "HTTP_CONTENT_ENCODING": request.headers.get("content-encoding") or ""}
        done = subprocess.run(["git", "http-backend"], input=body, env=env, capture_output=True)
        head, _, out = done.stdout.partition(b"\r\n\r\n")
        headers = dict(line.split(": ", 1) for line in head.decode().splitlines())
        request.send_response(int(headers.pop("Status", "200").split()[0]))
        for key, value in {**headers, "Content-Length": str(len(out))}.items():
            request.send_header(key, value)
        request.end_headers()
        request.wfile.write(out)
        return True

    def handle(self, method, path, query, body, headers):
        given = (headers.get("authorization") or "").removeprefix("Bearer ")
        if path == "/login/oauth/access_token":
            return self.sign_in(body)
        if match := re.fullmatch(r"/app-manifests/([^/]+)/conversions", path):
            if match[1] != "good-code":
                return 404, {"message": "Not Found"}
            return 201, {"id": 77, "slug": "nonslop-test", "client_id": "Iv1.test", "client_secret": "client-secret",
                         "webhook_secret": self.WEBHOOK_SECRET, "pem": self.pem, "owner": self.users["olga"]}
        if path.startswith("/app/"):
            return self.app(method, path, body) if self.jwt_ok(given) else (401, {"message": "A JSON web token is needed"})
        token = self.tokens.get(given)
        if token is None:
            return 401, {"message": "Bad credentials"}
        if path.startswith("/user"):
            return self.user_call(path, query, token) if "login" in token else (403, {"message": "Not for installations"})
        match = re.fullmatch(r"/repos/([^/]+/[^/]+)/(.+)", path)
        repo = next((one for one in self.repos.values() if match and one["full_name"] == match[1]), None)
        if match is None or repo is None or repo["id"] not in token["repos"]:
            return 404, {"message": "Not Found"}
        return self.repo_call(method, match[2], query, body, repo, token["permissions"])

    def sign_in(self, body: dict) -> tuple[int, dict]:
        found = self.codes.pop(body.get("code", ""), None)
        proof = base64.urlsafe_b64encode(hashlib.sha256(body.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
        if found is None or body.get("client_secret") != "client-secret" or proof != found["challenge"]:
            return 200, {"error": "bad_verification_code", "error_description": "The code passed is incorrect or expired."}
        token = f"ghu_{self.new()}"
        self.tokens[token] = {"login": found["login"]}
        return 200, {"access_token": token, "token_type": "bearer"}

    def authorize(self, url: str, login: str) -> str:
        """What the person's browser does at GitHub: returns the address GitHub sends it back to."""
        query = {key: value[0] for key, value in parse_qs(urlsplit(url).query).items()}
        code = f"code-{self.new()}"
        self.codes[code] = {"login": login, "challenge": query["code_challenge"]}
        return f"{query['redirect_uri']}?code={code}&state={query['state']}"

    def app(self, method: str, path: str, body: dict) -> tuple[int, object]:
        if path == "/app/hook/deliveries":
            return 200, [{key: one[key] for key in ("id", "guid", "event")} for one in self.kept[:100]]
        if match := re.fullmatch(r"/app/hook/deliveries/(\d+)", path):
            one = next(one for one in self.kept if one["id"] == int(match[1]))
            return 200, one | {"request": {"payload": one["payload"]}}
        match = re.fullmatch(r"/app/installations/(\d+)(/access_tokens)?", path)
        one = self.installations.get(int(match[1])) if match else None
        if one is None:
            return 404, {"message": "Not Found"}
        if method == "DELETE":
            self.uninstalled.append(one["id"])
            del self.installations[one["id"]]
            return 204, None
        if not set(body["repository_ids"]) <= set(one["repos"]):
            return 422, {"message": "There is at least one repository that does not exist or is not accessible"}
        token = f"ghs_{self.new()}"
        self.tokens[token] = {"repos": body["repository_ids"], "permissions": body["permissions"]}
        return 201, {"token": token, "expires_at": "x"}

    def user_call(self, path: str, query: dict, token: dict) -> tuple[int, object]:
        login = token["login"]
        if path == "/user":
            return 200, self.users[login]
        sees = {number: [repo for repo in one["repos"] if (repo, login) in self.access or
                         one["account"]["login"] == login or (one["account"]["login"], login) in self.admins]
                for number, one in self.installations.items()}
        if path == "/user/installations":
            return 200, {"installations": [{"id": number, "account": self.installations[number]["account"]}
                                           for number, repos in sees.items() if repos]}
        if match := re.fullmatch(r"/user/installations/(\d+)/repositories", path):
            return 200, {"repositories": [
                self.public(self.repos[repo]) | {"permissions": {"pull": True, "push": self.may(repo, login) != "read"}}
                for repo in sees.get(int(match[1]), ())]}
        org = path.rpartition("/")[2]
        if (org, login) in self.admins:
            return 200, {"role": "admin", "state": "active"}
        return 404, {"message": "Not Found"}

    def may(self, repo: int, login: str) -> str:
        owner = self.repos[repo]["owner"]["login"]
        if login == owner or (owner, login) in self.admins:
            return "admin"
        return self.access.get((repo, login), "none")

    def repo_call(self, method, rest, query, body, repo, may) -> tuple[int, object]:
        def need(name: str, level: str = "read") -> bool:
            return may.get(name) == "write" or may.get(name) == level

        refused = 403, {"message": "Resource not accessible by integration"}
        git = ("git", "-C", str(repo["path"]))
        if match := re.fullmatch(r"pulls/(\d+)", rest):
            return (200, self.pulls[repo["id"], int(match[1])]) if need("pull_requests") else refused
        if match := re.fullmatch(r"compare/(\w+)\.\.\.(\w+)", rest):
            base = sh(*git, "merge-base", match[1], match[2])
            ahead = sh(*git, "rev-list", "--count", f"{base}..{match[2]}")
            return (200, {"merge_base_commit": {"sha": base}, "ahead_by": int(ahead)}) if need("contents") else refused
        if match := re.fullmatch(r"pulls/(\d+)/files", rest):
            return (200, self.files(repo, int(match[1]))) if need("pull_requests") else refused
        if match := re.fullmatch(r"collaborators/([^/]+)/permission", rest):
            level = self.may(repo["id"], match[1])
            return 200, {"permission": level, "role_name": level}
        if match := re.fullmatch(r"commits/(\w+)/check-runs", rest):
            return 200, {"check_runs": [run for run in self.checks.values() if run["head_sha"] == match[1]]}
        if rest.startswith("check-runs"):
            return self.check_call(method, rest, body) if need("checks", "write") else refused
        if match := re.fullmatch(r"pulls/(\d+)/reviews", rest):
            return self.post(self.reviews, method, repo, int(match[1]), body) if need("pull_requests") else refused
        if match := re.fullmatch(r"pulls/(\d+)/comments", rest):
            posted = self.reviews.get((repo["id"], int(match[1])), [])
            return 200, [{"user": review["user"], **one} for review in posted for one in review.get("comments") or ()]
        if match := re.fullmatch(r"issues/(\d+)/comments", rest):
            return self.post(self.comments, method, repo, int(match[1]), body) if need("issues") else refused
        return 404, {"message": f"the fake has no {method} {rest}"}

    def files(self, repo: dict, number: int) -> list[dict]:
        pull = self.pulls[repo["id"], number]
        git = ("git", "-C", str(repo["path"]))
        base = sh(*git, "merge-base", pull["base"]["sha"], pull["head"]["sha"])
        found = []
        for name in sh(*git, "diff", "--name-only", base, pull["head"]["sha"]).splitlines():
            patch = sh(*git, "diff", base, pull["head"]["sha"], "--", name)
            found.append({"filename": name, "patch": patch[patch.index("@@"):] if "@@" in patch else None})
        return found

    def check_call(self, method: str, rest: str, body: dict) -> tuple[int, dict]:
        if method == "POST":
            run = {"id": self.new(), **body}
            self.checks[run["id"]] = run
            return 201, run
        run = self.checks[int(rest.rpartition("/")[2])]
        run.update(body)
        return 200, run

    def post(self, where: dict, method: str, repo: dict, number: int, body: dict) -> tuple[int, object]:
        found = where.setdefault((repo["id"], number), [])
        if method == "GET":
            return 200, found
        if where is self.reviews and body.get("comments"):
            diff = {file["filename"]: file["patch"] or "" for file in self.files(repo, number)}
            for comment in body["comments"]:
                if not self.in_diff(diff.get(comment["path"], ""), comment["line"]):
                    return 422, {"message": "Unprocessable Entity: line must be part of the diff"}
        found.append({"id": self.new(), "user": {"login": self.bot, "type": "Bot"}, **body})
        return 201, found[-1]

    @staticmethod
    def in_diff(patch: str, line: int) -> bool:
        spans = [(int(start), int(size or 1)) for start, size in re.findall(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@", patch)]
        return any(start <= line < start + size for start, size in spans)


class FakeClaude(Fake):
    """Streams `say` as the answer, or what `say` returns when it is a function."""

    KEY = "sk-ant-api-fake-service-key"

    def __init__(self) -> None:
        super().__init__()
        self.say: object = {"findings": []}
        self.usage = {"input_tokens": 10_000, "output_tokens": 2_000, "cache_read_input_tokens": 50_000}
        self.seen: list[tuple[dict, dict]] = []
        self.cut = 0  # how many bytes of an answer arrive before the connection breaks; 0 is all of them

    def raw(self, request, parts, body: bytes) -> bool:
        if parts.path == "/v1/models":  # how the settings page asks whether a customer's key works
            good = request.headers.get("x-api-key", "").startswith("sk-ant-api")
            self.answer(request, 200 if good else 401, {"data": []})
            return True
        asked = json.loads(body)
        self.seen.append((dict(request.headers), asked))
        said = self.say(asked) if callable(self.say) else self.say
        text = said if isinstance(said, str) else json.dumps(said)
        if not asked.get("stream"):
            raw = json.dumps({"type": "message", "content": [{"type": "text", "text": text}], "usage": self.usage}).encode()
            self.send(request, "application/json", raw)
            return True
        events = [("message_start", {"message": {"usage": self.usage | {"output_tokens": 1}}}),
                  *(("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": text[at:at + 500]}})
                    for at in range(0, len(text), 500)),
                  ("message_delta", {"delta": {"stop_reason": "end_turn"},
                                     "usage": {"output_tokens": self.usage["output_tokens"]}}), ("message_stop", {})]
        raw = "".join(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n" for kind, data in events).encode()
        self.send(request, "text/event-stream", raw)
        return True

    def send(self, request, kind: str, raw: bytes) -> None:
        request.send_response(200)
        request.send_header("Content-Type", kind)
        request.send_header("Content-Length", str(len(raw)))
        request.end_headers()
        request.wfile.write(raw[:self.cut or None])
        request.close_connection = bool(self.cut)


class FakeStripe(Fake):
    """Customers, payment pages, subscriptions and prices, and the signed events a payment causes."""

    KEY, SECRET, PRICE = "sk_test_fake", "whsec_fake", "price_team"

    def __init__(self) -> None:
        super().__init__()
        self.next = 0
        self.customers: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.subscriptions: dict[str, dict] = {}
        self.invoices: dict[str, dict] = {}
        self.answers: dict[str, tuple[int, object]] = {}
        self.declined = False  # the card is refused

    def new(self, prefix: str) -> str:
        self.next += 1
        return f"{prefix}_{self.next}"

    def handle(self, method, path, query, body, headers):
        if headers.get("authorization") != f"Bearer {self.KEY}":
            return 401, {"error": {"message": "Invalid API Key provided"}}
        once = headers.get("idempotency-key")
        if method == "POST" and once in self.answers:
            return self.answers[once]
        done = self.act(method, path, query, body)
        if once:
            self.answers[once] = done
        return done

    def act(self, method: str, path: str, query: dict, body: dict) -> tuple[int, object]:
        missing = 404, {"error": {"message": f"No such object: {path}"}}
        words = path.strip("/").split("/")[1:]
        listed = {"subscriptions": self.subscriptions, "invoices": self.invoices, "checkout/sessions": self.sessions}.get(
            "/".join(words))
        if method == "GET" and listed is not None:
            return 200, self.page(listed, query)
        if words == ["customers"]:
            made = {"id": self.new("cus"), **body}
            self.customers[made["id"]] = made
            return 200, made
        if words == ["checkout", "sessions"]:
            made = {"object": "checkout.session", "id": self.new("cs"), "status": "open", "subscription": None, **body}
            made["url"] = f"https://checkout.stripe.com/c/pay/{made['id']}"
            self.sessions[made["id"]] = made
            return 200, made
        if words[:2] == ["checkout", "sessions"] and words[-1] == "expire":
            self.sessions[words[2]]["status"] = "expired"
            return 200, self.sessions[words[2]]
        if words[0] == "billing_portal":
            return 200, {"url": f"https://billing.stripe.com/p/{body['customer']}"}
        if words[0] == "prices":
            return (200, {"id": self.PRICE, "unit_amount": 2400, "currency": "usd", "recurring": {"interval": "month"}}) \
                if words[1] == self.PRICE else missing
        if words[0] == "charges":
            found = [one["charge"] for one in self.invoices.values() if one["charge"] and one["charge"]["id"] == words[1]]
            return (200, found[0]) if found else missing
        one = self.subscriptions.get(words[1])
        if one is None:
            return missing
        if method == "DELETE":
            one["status"] = "canceled"
        elif method == "POST":
            item, wanted = one["items"]["data"][0], int(body["items[0][quantity]"])
            if body["proration_behavior"] == "always_invoice":
                paid = not self.declined
                self.invoice(one, wanted - item["quantity"], time.time(), paid=paid)
                if not paid and body.get("payment_behavior") == "pending_if_incomplete":
                    return 200, one | {"pending_update": {"expires_at": time.time() + 80_000}}
            item["quantity"] = wanted
        return 200, one

    def page(self, listed: dict[str, dict], query: dict) -> dict:
        """One page of a list, newest first. Without `status`, Stripe leaves out cancelled subscriptions."""
        found = [one for one in reversed(listed.values()) if one["customer"] == query["customer"]
                 and (query.get("status") in ("all", one["status"]) or ("status" not in query and one["status"] != "canceled"))]
        if after := query.get("starting_after"):
            found = found[[one["id"] for one in found].index(after) + 1:]
        limit = min(int(query.get("limit", 10)), 100)
        return {"data": found[:limit], "has_more": len(found) > limit}

    def invoice(self, subscription: dict, seats: int, since: float, paid: bool = True) -> dict:
        """The bill for some seats from a moment to the end of the period, with 20% tax on top."""
        until = subscription["current_period_end"]
        net = round(2400 * seats * min(1, (until - since) / (30 * 86400)))
        made = {"object": "invoice", "id": self.new("in"), "customer": subscription["customer"], "subscription": subscription["id"],
                "status": "paid" if paid else "open", "amount_paid": round(net * 1.2) if paid else 0, "total_excluding_tax": net,
                "lines": {"data": [{"period": {"start": since, "end": until}}]},
                "charge": {"object": "charge", "id": self.new("ch"), "customer": subscription["customer"], "amount_refunded": 0,
                           "disputed": False, "dispute": None} if paid else None}
        self.invoices[made["id"]] = made
        return made

    def renew(self, subscription: dict, paid: bool = True) -> dict:
        """The next period starts; returns the event of its bill."""
        since = subscription["current_period_end"]
        subscription |= {"current_period_end": since + 30 * 86400, "status": "active" if paid else "past_due"}
        made = self.invoice(subscription, subscription["items"]["data"][0]["quantity"], since, paid)
        return self.event("invoice.paid" if paid else "customer.subscription.updated", made if paid else subscription)

    def pay(self, url: str) -> dict:
        """The customer pays on Stripe's page; returns the event Stripe sends."""
        session = self.sessions[url.rpartition("/")[2]]
        if session["status"] != "open":
            raise AssertionError("this payment page has expired")
        made = {"object": "subscription", "id": self.new("sub"), "customer": session["customer"], "status": "active",
                "current_period_end": time.time() + 30 * 86400,
                "items": {"data": [{"id": self.new("si"), "price": {"id": session["line_items[0][price]"]},
                                    "quantity": int(session["line_items[0][quantity]"])}]}}
        self.subscriptions[made["id"]] = made
        self.invoice(made, made["items"]["data"][0]["quantity"], time.time())
        session |= {"status": "complete", "subscription": made["id"]}
        self.sessions[session["id"]] = session
        return self.event("checkout.session.completed", session)

    def event(self, kind: str, item: dict) -> dict:
        return {"id": self.new("evt"), "type": kind, "livemode": False, "data": {"object": json.loads(json.dumps(item))}}

    def sign(self, raw: bytes, at: float | None = None, secret: str = SECRET) -> str:
        stamp = str(int(at or time.time()))
        return f"t={stamp},v1={hmac.new(secret.encode(), f'{stamp}.'.encode() + raw, hashlib.sha256).hexdigest()}"


# The repository the reviews are about: the change breaks `add` for negative numbers, and the proof shows it.
GOOD = "def add(a, b):\n    return a + b\n\n\ndef double(a):\n    return add(a, a)\n"
BROKEN = "def add(a, b):\n    return a + abs(b)\n\n\ndef double(a):\n    return add(a, a)\n"
PROOF = "import calc\nassert calc.add(1, -1) == 0, 'add(1, -1) is not 0'\n"
FINDING = {"id": "f1", "title": "Adding a negative number gives the wrong sum", "severity": "high", "file": "calc.py",
           "line": 2, "why": "`abs(b)` drops the sign.", "fix": "return a + b",
           "proof": {"files": {"proof_add.py": PROOF}, "command": ["python3", "proof_add.py"], "status": "proven",
                     "output_head": "AssertionError: add(1, -1) is not 0", "output_base": ""}}


class Site:
    """A service with its gateway, on fakes. Reviews run through the real runner and entry.py on a fake docker."""

    def __init__(self, work: Path, billing: bool = False, **changes) -> None:
        from service.nonslop_service import config, gateway, github
        from service.nonslop_service.core import Service
        from service.nonslop_service.dashboard import open_site
        from service.nonslop_service.web import Web
        from service.nonslop_service.worker import Worker
        self.work = work
        self.github, self.claude, self.stripe = FakeGitHub(work), FakeClaude(), FakeStripe()
        self.docker = work / "docker"
        self.docker.mkdir()
        self.port, relay = free_port(), free_port()
        plans = work / "plans.toml"
        text = config.DEFAULT_PLANS.read_text(encoding="utf-8")
        head, _, tail = text.partition("[plans.team]")
        plans.write_text(f"{head}[plans.team]{tail.replace('stripe_price = \"\"', 'stripe_price = \"price_team\"', 1)}")
        env = {"NONSLOP_URL": f"http://127.0.0.1:{self.port}", "NONSLOP_DATA": str(work / "data"),
               "NONSLOP_PLANS": str(plans), "NONSLOP_WEBHOOKS": "push", "NONSLOP_GITHUB_URL": self.github.url,
               "NONSLOP_GITHUB_API": self.github.url, "NONSLOP_ANTHROPIC_API": self.claude.url,
               "NONSLOP_STRIPE_API": self.stripe.url, "NONSLOP_ANTHROPIC_API_KEY": FakeClaude.KEY,
               "NONSLOP_DOCKER": shlex.join([sys.executable, str(HERE / "service_docker.py"), str(self.docker)]),
               "NONSLOP_RELAY": "test-relay-1", "NONSLOP_PACKAGES": "test-packages-1",
               "NONSLOP_RELAY_ADDRESS": f"127.0.0.1:{relay}", "NONSLOP_PUSH_DELAY": "0", "NONSLOP_JOB_DISK": "64m",
               "NONSLOP_ENGINE": shlex.join([sys.executable, str(HERE / "service_engine.py"), "--json"])}
        if server := os.environ.get("NONSLOP_TEST_POSTGRES"):  # a server's address without a database; each site makes its own
            from service.nonslop_service.db import Database
            name = f"site_{os.urandom(6).hex()}"
            Database(url=f"{server}/postgres").run(f"CREATE DATABASE {name}")
            env["NONSLOP_DATABASE_URL"] = f"{server}/{name}"
        if billing:
            env |= {"NONSLOP_BILLING": "stripe", "STRIPE_SECRET_KEY": FakeStripe.KEY,
                    "STRIPE_WEBHOOK_SECRET": FakeStripe.SECRET}
        env |= {key: value for key, value in changes.items() if key.isupper()}
        (work / "data").mkdir()
        self.config = replace(config.load(env), **{key: value for key, value in changes.items() if not key.isupper()})
        self.service = Service(self.config)
        self.db = self.service.db
        self.db.migrate()
        self.github.user("olga")
        self.service.github.save_app(github.App("77", "nonslop-test", "Iv1.test", "client-secret",
                                                FakeGitHub.WEBHOOK_SECRET, self.github.pem))
        self.db.put(github.OPERATOR_ROW, str(self.github.users["olga"]["id"]))
        self.gateway = gateway.Server(("127.0.0.1", relay), self.service)  # the relay only copies bytes to it
        self.web = Web(("127.0.0.1", self.port), open_site(self.service))
        for server in (self.gateway, self.web):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        self.worker = Worker(self.service)

    def deliver(self, event: str, payload: object, delivery: str = "") -> str:
        from service.nonslop_service import webhooks
        return webhooks.receive(self.service, event, delivery or f"d-{self.github.new()}", json.dumps(payload))

    def drain(self, most: int = 50, later: float = 0) -> list[str]:
        """Runs the jobs that are due, and with `later` those that will be, until none is left."""
        ran = []
        while len(ran) < most and (job := self.service.queue.claim(now=time.time() + later)):
            ran.append(job["kind"])
            self.worker.work(job)
        return ran

    def claim(self, later: float = 0) -> dict:
        job = self.service.queue.claim(("review",), now=time.time() + later)
        if job is None:
            raise AssertionError("no review is due")
        return job

    def project(self, owner: str = "olga", name: str = "calc", private: bool = False, kind: str = "User") -> dict:
        """A repository with one good commit and the app installed on it."""
        self.github.user(owner, kind)
        repo = self.github.repo(owner, name, private)
        repo["base"] = self.github.commit(repo, {"calc.py": GOOD})
        number = self.github.install(owner, repo)
        self.deliver(*self.github.install_event("created", number, "olga"))
        return repo

    def pull(self, repo: dict, author: str = "olga", files: dict | None = None, **more) -> dict:
        self.github.user(author)
        head = self.github.commit(repo, files or {"calc.py": BROKEN}, repo["base"])
        pull = self.github.open_pull(repo, author, repo["base"], head, **more)
        self.deliver(*self.github.pull_event("opened", repo, pull))
        return pull

    def broken(self, **more) -> tuple[dict, dict]:
        """A project with a pull request in which the engine finds the bug."""
        self.claude.say = {"findings": [FINDING]}
        repo = self.project(**more)
        if not self.config.self_hosted:  # the free plan has no model key of its own
            self.give_key(repo["owner"]["login"])
        return repo, self.pull(repo)

    def give_key(self, login: str, key: str = "sk-ant-api-customer-key") -> None:
        account = self.account(login)["id"]
        self.db.run("UPDATE accounts SET model_key = ?, model_key_hint = '...-key' WHERE id = ?",
                    self.service.vault.seal(key, f"model_key:{account}"), account)

    def push(self, repo: dict, pull: dict, files: dict) -> None:
        pull["head"]["sha"] = self.github.commit(repo, files, pull["head"]["sha"])
        self.deliver(*self.github.pull_event("synchronize", repo, pull))

    def check(self, pull: dict) -> dict:
        """The newest check on the pull request's head, or one without a status when there is none."""
        found = [run for run in self.github.checks.values() if run["head_sha"] == pull["head"]["sha"]]
        return found[-1] if found else {"status": None, "conclusion": None, "output": {"title": "", "summary": ""}}

    def account(self, login: str):
        return self.db.one("SELECT * FROM accounts WHERE login = ?", login)

    def ran(self) -> list[list[str]]:
        """The docker commands so far."""
        log = self.docker / "log"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    def close(self) -> None:
        for server in (self.gateway, self.web):
            server.shutdown()
            server.server_close()
        for fake in (self.github, self.claude, self.stripe):
            fake.close()
        self.db.close()


def ask(url: str, method: str = "GET", body: bytes = b"", headers: dict | None = None) -> tuple[int, dict, bytes]:
    """One request, redirects not followed."""
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname or "", parts.port, timeout=30)
    try:
        conn.request(method, f"{parts.path or '/'}{'?' + parts.query if parts.query else ''}", body or None, headers or {})
        answer = conn.getresponse()
        return answer.status, {key.lower(): value for key, value in answer.getheaders()}, answer.read()
    finally:
        conn.close()


class Browser:
    """One person's browser: it keeps cookies, follows redirects inside the service, and sends forms as a browser does."""

    def __init__(self, site: Site, login: str = "") -> None:
        self.site, self.base = site, site.config.url
        self.cookies: dict[str, str] = {}
        self.status, self.path, self.text = 0, "", ""
        self.headers: dict[str, str] = {}
        self.set: list[str] = []
        if login:
            self.sign_in(login)

    def send(self, method: str, path: str, body: bytes = b"", **headers: str) -> int:
        """One request, and the answer to it even when that is a redirect."""
        sent = {"Cookie": "; ".join(f"{name}={value}" for name, value in self.cookies.items())} if self.cookies else {}
        if method == "POST":
            sent |= {"Origin": self.base, "Content-Type": "application/x-www-form-urlencoded"}
        sent |= {name.replace("_", "-"): value for name, value in headers.items()}
        conn = http.client.HTTPConnection("127.0.0.1", self.site.port, timeout=30)
        try:
            conn.request(method, path, body or None, {name: value for name, value in sent.items() if value})
            answer = conn.getresponse()
            self.status, self.path, self.text = answer.status, path, answer.read().decode()
            self.headers = {key.lower(): value for key, value in answer.getheaders()}
            self.set += answer.headers.get_all("Set-Cookie") or []
            for line in answer.headers.get_all("Set-Cookie") or ():
                name, _, value = line.partition(";")[0].partition("=")
                self.cookies[name] = value
                if "Max-Age=0" in line:
                    del self.cookies[name]
        finally:
            conn.close()
        return self.status

    def get(self, path: str) -> int:
        self.send("GET", path)
        while self.status in (302, 303) and (to := self.headers["location"].removeprefix(self.base)).startswith("/"):
            self.send("GET", to)
        return self.status

    def csrf(self) -> str:
        found = re.search(r'name="csrf" value="([^"]+)"', self.text)
        return found[1] if found else ""

    def post(self, path: str, csrf: str | None = None, **fields: object) -> int:
        """Sends a form of the page that is open, then goes where the answer leads."""
        token = self.csrf() if csrf is None else csrf
        self.send("POST", path, urlencode({"csrf": token, **fields}).encode())
        if self.status == 303 and self.headers["location"].removeprefix(self.base).startswith("/"):
            self.get(self.headers["location"].removeprefix(self.base))
        return self.status

    def sign_in(self, login: str) -> int:
        self.send("GET", "/login")
        back = self.site.github.authorize(self.headers["location"], login)
        return self.get(back.removeprefix(self.base))
