"""Runs one command behind a proxy on this computer that holds requests nothing can take back.

The hook reads a command as it is written; this sees the requests a program really sends. It works for programs that
honour HTTP_PROXY and HTTPS_PROXY. HTTPS is opened with a certificate authority made for this one run, which only the
command and its children are told about; its key is deleted at the end.
"""
from __future__ import annotations

import contextlib
import ipaddress
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from base64 import b64encode
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple
from urllib.parse import unquote, urlsplit

import undo_hold

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

HEAD_MAX = 256 * 1024
PEEK = 64 * 1024                # how much of a body is read before the request is judged
IDLE = 600.0
CONNECT_WAIT = 30.0
HELD_FOR = 900.0                # then an unanswered request is refused
ASK_EVERY = 0.5
LINGER = 5.0
LOCAL_NAMES = "localhost,127.0.0.1,::1"
NOT_OPENED = ("anthropic.com", "claude.ai", "claude.com")   # Claude's own login is nobody's business, this proxy's neither
TRUST = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "GIT_SSL_CAINFO",
         "AWS_CA_BUNDLE", "PIP_CERT", "CARGO_HTTP_CAINFO", "DENO_CERT")
SECRET_HEADER = re.compile(r"auth|cookie|token|secret|key|password|signature", re.I)
SECRET_VALUE = re.compile(r"""((?:[\w-]*(?:token|secret|password|passwd|signature|credential|api[-_]?key|access[-_]?key))
                          ["']?\s*[=:]\s*["']?)[^&\s"',}]+""", re.I | re.X)
VERBS = r"(Delete|Terminate|Destroy|Purge|Deregister|Revoke|Remove|ScheduleKeyDeletion)"
PUBLISH = [("PUT", r"(^|\.)registry\.(npmjs\.org|yarnpkg\.com)$", "publishes to npm"),
           ("POST", r"^upload\.(test\.)?pypi\.org$", "publishes to PyPI"),
           ("PUT", r"^crates\.io$", "publishes to crates.io"),
           ("POST", r"^rubygems\.org$", "publishes to RubyGems")]


class Request(NamedTuple):
    method: str
    target: str     # as the client wrote it
    version: str
    headers: list[tuple[str, str]]

    def get(self, name: str) -> str:
        return next((value for key, value in self.headers if key.lower() == name), "")


class BadRequest(Exception):
    pass


def near(host: str) -> bool:
    return undo_hold.is_local(f"[{host}]" if ":" in host else host)


def closed_book(host: str) -> bool:
    return any(host == name or host.endswith("." + name) for name in NOT_OPENED)


def proxy_login(proxy: str) -> list[tuple[str, str]]:
    parts = urlsplit(proxy)
    if not parts.username:
        return []
    login = f"{unquote(parts.username)}:{unquote(parts.password or '')}"
    return [("Proxy-Authorization", f"Basic {b64encode(login.encode()).decode()}")]


def reason_to_hold(request: Request, host: str, body: bytes) -> str:
    """What this request does that cannot be taken back; empty when nothing known."""
    if near(host):
        return ""
    if "DELETE" in (request.method.upper(), request.get("x-http-method-override").upper()):
        return "sends a DELETE request"
    for method, name, reason in PUBLISH:
        if request.method == method and re.search(name, host):
            return reason
    if request.method != "POST":
        return ""
    text = body.decode("utf-8", "replace")
    if re.search(rf"\.{VERBS}", request.get("x-amz-target")) or re.search(rf"(^|&)Action={VERBS}", text):
        return "deletes in AWS"
    if re.search(r"[?&]delete(=|&|$)", request.target):
        return "deletes in storage"     # S3 removes many objects at once by POST ?delete
    if re.search(r"\bmutation\b.*\b(delete|remove|destroy|purge)[A-Z_]", text, re.S):
        return "deletes through GraphQL"
    return ""


def shown(request: Request, address: str, body: bytes, whole: bool) -> str:
    """The exact request, with the login data blacked out."""
    rows = [request.method + " " + SECRET_VALUE.sub(r"\1[hidden]", address)]
    rows += [f"{key}: {'[hidden]' if SECRET_HEADER.search(key) else value}" for key, value in request.headers]
    if body:
        rows += ["", SECRET_VALUE.sub(r"\1[hidden]", body[:undo_hold.SHOWN].decode("utf-8", "replace"))]
    if not whole or len(body) > undo_hold.SHOWN:
        rows.append("... (the body goes on)")
    return "\n".join(rows)


class Inlet:
    """Reads requests from a client. Nothing is passed on that was not counted as part of the judged request."""

    def __init__(self, conn: socket.socket, rest: bytes = b"") -> None:
        self.conn, self.rest = conn, rest

    def more(self) -> bytes:
        part = self.conn.recv(65536)
        if not part:
            raise BadRequest("the client stopped in the middle")
        return part

    def line_end(self, mark: bytes, most: int) -> bytes:
        while (at := self.rest.find(mark)) < 0:
            if len(self.rest) > most:
                raise BadRequest("too long")
            self.rest += self.more()
        found, self.rest = self.rest[:at + len(mark)], self.rest[at + len(mark):]
        return found

    def request(self) -> Request | None:
        """The next request, or None when the client is done."""
        if not self.rest:
            self.rest = self.conn.recv(65536)
            if not self.rest:
                return None
        first, *rows = self.line_end(b"\r\n\r\n", HEAD_MAX).decode("latin-1").removesuffix("\r\n\r\n").split("\r\n")
        if re.search(r"[\r\n\0]", "".join([first, *rows])):     # some servers end a line there, and see another request
            raise BadRequest("a line break in the middle of a header")
        words = first.split(" ")
        headers = []
        for row in rows:
            name, colon, value = row.partition(":")
            if not colon or not re.fullmatch(r"[!#$%&'*+.^_`|~\w-]+", name):
                raise BadRequest("a header that cannot be read")
            headers.append((name, value.strip()))
        if len(words) != 3 or not words[2].startswith("HTTP/1."):
            raise BadRequest("not HTTP/1")
        return Request(*words, headers)

    def body(self, request: Request) -> Iterator[bytes]:
        """The body as it goes over the wire, chunk marks included, and not a byte more."""
        lengths = {value for key, value in request.headers if key.lower() == "content-length"}
        codings = [value.lower() for key, value in request.headers if key.lower() == "transfer-encoding"]
        chunked = ",".join(codings)
        if chunked and (chunked != "chunked" or lengths) or len(lengths) > 1 or not all(map(str.isdecimal, lengths)):
            raise BadRequest("a body whose length is not clear")
        if not chunked:
            yield from self.exactly(int(next(iter(lengths), 0)))
            return
        while True:
            size = self.line_end(b"\r\n", 4096)
            yield size
            digits = re.match(rb"([0-9A-Fa-f]{1,15})[ \t]*(;[^\r\n]*)?\r\n$", size)
            if not digits:
                raise BadRequest("a chunk that cannot be read")
            count = int(digits[1], 16)
            if count:
                yield from self.exactly(count + 2)
                continue
            while True:     # trailers
                row = self.line_end(b"\r\n", 4096)
                yield row
                if row == b"\r\n":
                    return

    def exactly(self, count: int) -> Iterator[bytes]:
        while count:
            part = self.rest or self.more()
            self.rest = part[count:]
            yield part[:count]
            count -= len(part[:count])


class Authority:
    """Makes a certificate for each host the command talks to."""

    def __init__(self, folder: Path, openssl: str) -> None:
        self.folder, self.openssl = folder, openssl
        self.lock = threading.Lock()
        self.contexts: dict[str, ssl.SSLContext] = {}
        self.run("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "30",
                 "-keyout", "ca.key", "-out", "ca.pem", "-subj", "/CN=nonslop undo gateway",
                 "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign")
        self.run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "leaf.key")

    def run(self, *args: str) -> None:
        done = subprocess.run([self.openssl, *args], cwd=self.folder, capture_output=True, text=True, check=False,
                              stdin=subprocess.DEVNULL)
        if done.returncode:
            raise OSError(f"openssl {args[0]} failed: {done.stderr.strip()[-300:]}")

    def context(self, host: str) -> ssl.SSLContext:
        with self.lock:
            if host in self.contexts:
                return self.contexts[host]
            if not re.fullmatch(r"[\w.:-]+", host):
                raise OSError(f"a host name that cannot be right: {host!r}")
            name = f"host{len(self.contexts)}"
            try:
                kind = f"IP:{ipaddress.ip_address(host)}"
            except ValueError:
                kind = f"DNS:{host}"
            (self.folder / f"{name}.ext").write_text(
                f"subjectAltName={kind}\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                "extendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n")
            self.run("req", "-new", "-key", "leaf.key", "-out", f"{name}.csr", "-subj", "/CN=nonslop undo gateway leaf")
            self.run("x509", "-req", "-in", f"{name}.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-days", "30",
                     "-set_serial", str(int.from_bytes(os.urandom(12), "big")), "-extfile", f"{name}.ext",
                     "-out", f"{name}.pem")
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(self.folder / f"{name}.pem", self.folder / "leaf.key")
            context.set_alpn_protocols(["http/1.1"])
            self.contexts[host] = context
            return context


def split_address(address: str, port: int) -> tuple[str, int]:
    parts = urlsplit(f"//{address}")
    try:
        return parts.hostname or "", parts.port or port
    except ValueError:
        raise BadRequest(f"no address: {address}") from None


def pump(source: socket.socket, sink: socket.socket) -> None:
    """Copies until the source ends, then tells the other side. An end that came too early stays recognisable as one."""
    with contextlib.suppress(OSError):
        while part := source.recv(65536):
            sink.sendall(part)
        if isinstance(sink, ssl.SSLSocket):
            sink.settimeout(1)      # the other side need not answer the goodbye
            sink.unwrap()
    with contextlib.suppress(OSError):
        sink.shutdown(socket.SHUT_WR)


class Gateway:
    def __init__(self, call: Callable[..., dict], say: Callable[[str], None], folder: Path) -> None:
        self.call, self.say = call, say
        self.held_for = float(os.environ.get("NONSLOP_UNDO_HELD_FOR") or HELD_FOR)
        found = {scheme: os.environ.get(f"{scheme}_proxy") or os.environ.get(f"{scheme.upper()}_PROXY") or ""
                 for scheme in ("http", "https")}
        self.upstream = {scheme: at if "://" in at or not at else f"http://{at}" for scheme, at in found.items()}
        self.outward = ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE") or None)
        self.outward.set_alpn_protocols(["http/1.1"])
        openssl = shutil.which("openssl")
        self.authority = Authority(folder, openssl) if openssl else None
        self.folder = folder
        self.closing = threading.Event()
        self.listener = socket.create_server(("127.0.0.1", 0), backlog=128)
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def close(self) -> None:
        self.closing.set()
        self.listener.close()

    def environment(self) -> dict[str, str]:
        """What the command needs to know to go through here."""
        here = f"http://127.0.0.1:{self.port}"
        given = {**os.environ, "NODE_USE_ENV_PROXY": "1"}
        for name in ("http_proxy", "https_proxy"):
            given[name] = given[name.upper()] = here
        # An exception for a remote host would lead around the gateway, so only this computer stays one.
        given["no_proxy"] = given["NO_PROXY"] = LOCAL_NAMES
        given.pop("all_proxy", None)
        given.pop("ALL_PROXY", None)
        if self.authority:
            known = os.environ.get("SSL_CERT_FILE") or ssl.get_default_verify_paths().cafile
            trusted = Path(known).read_bytes() if known and os.path.isfile(known) else "".join(
                map(ssl.DER_cert_to_PEM_cert, self.outward.get_ca_certs(binary_form=True))).encode()
            bundle = self.folder / "bundle.pem"
            bundle.write_bytes(trusted + b"\n" + (self.folder / "ca.pem").read_bytes())
            given |= dict.fromkeys(TRUST, str(bundle))
        return given

    def serve(self) -> None:
        while not self.closing.is_set():
            try:
                conn = self.listener.accept()[0]
            except OSError:
                return
            threading.Thread(target=self.client, args=(conn,), daemon=True).start()

    def client(self, conn: socket.socket) -> None:
        conn.settimeout(IDLE)
        try:
            with conn:
                if not self.first_is_connect(conn):
                    self.answer(Inlet(conn), "http", "", 80)
                    return
                try:
                    request = Inlet(conn).request()
                    host, port = split_address(request.target, 443)
                    if not host:
                        raise BadRequest("no host")
                except BadRequest as error:
                    turn_down(conn, 400, f"the undo gateway cannot read this request: {error}")
                    return
                self.tunnel(conn, host, port)
        except OSError as error:
            if not self.closing.is_set() and not isinstance(error, (ConnectionError, TimeoutError)):
                self.say(f"a connection failed: {error}")

    @staticmethod
    def first_is_connect(conn: socket.socket) -> bool:
        return conn.recv(8, socket.MSG_PEEK).startswith(b"CONNECT ")

    # HTTPS

    def tunnel(self, conn: socket.socket, host: str, port: int) -> None:
        if self.authority is None or closed_book(host):
            try:
                far = self.dial("https", host, port)
            except OSError as error:
                turn_down(conn, 502, f"{host} cannot be reached: {error}")
                return
            with far:
                conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                self.both_ways(conn, far)
            return
        conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        if conn.recv(1, socket.MSG_PEEK) != b"\x16":     # not TLS: plain HTTP to an odd port
            self.answer(Inlet(conn), "http", host, port)
            return
        try:
            inner = self.authority.context(host).wrap_socket(conn, server_side=True)
        except ssl.SSLError as error:
            self.say(f"the program did not accept the gateway's certificate for {host} ({error.reason}), so nothing was sent")
            return
        with inner:
            self.answer(Inlet(inner), "https", host, port)

    # one request

    def answer(self, inlet: Inlet, scheme: str, host: str, port: int) -> None:
        try:
            self.pass_on(inlet, scheme, host, port)
        except BadRequest as error:
            turn_down(inlet.conn, 400, f"the undo gateway cannot read this request: {error}")

    def pass_on(self, inlet: Inlet, scheme: str, host: str, port: int) -> None:
        """Judges one request and passes it on. The connection closes after it, so that the next one is judged too."""
        request = inlet.request()
        if request is None:
            return
        conn, target = inlet.conn, request.target
        if not host:
            parts = urlsplit(target)
            if parts.scheme != "http" or not parts.netloc:
                raise BadRequest("not a request for a proxy")
            host, port = split_address(parts.netloc.rpartition("@")[2], 80)
            target = parts._replace(scheme="", netloc="").geturl() or "/"
        if request.get("expect"):
            conn.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
        pieces, peeked, whole = inlet.body(request), b"", False
        if request.method in ("POST", "PUT", "DELETE"):
            while len(peeked) < PEEK:
                part = next(pieces, None)
                if part is None:
                    whole = True
                    break
                peeked += part
        address = f"{scheme}://{host}{'' if port in (80, 443) else f':{port}'}{target}"
        reason = reason_to_hold(request, host, peeked)
        if reason and not self.allowed(request, address, reason, peeked, whole):
            turn_down(conn, 403, f"nobody allowed this request; it {reason}, which undo cannot take back")
            return
        upgrade = bool(request.get("upgrade"))
        dropped = {"proxy-connection", "proxy-authorization", "expect"} | (set() if upgrade else {"connection", "keep-alive"})
        headers = [(key, value) for key, value in request.headers if key.lower() not in dropped]
        if scheme == "http" and self.upstream["http"] and not near(host):
            target = address
            headers += proxy_login(self.upstream["http"])
        try:
            far = self.dial(scheme, host, port)
        except OSError as error:
            turn_down(conn, 502, f"{host} cannot be reached: {error}")
            return
        with far:
            head = "".join(f"{key}: {value}\r\n" for key, value in headers) + ("" if upgrade else "Connection: close\r\n")
            far.sendall(f"{request.method} {target} HTTP/1.1\r\n{head}\r\n".encode("latin-1") + peeked)
            if upgrade:
                for part in pieces:
                    far.sendall(part)
                reply = Inlet(far)
                head = reply.line_end(b"\r\n\r\n", HEAD_MAX)
                conn.sendall(head + reply.rest)
                # Only a server that did switch gets what comes next: to any other it would be a request nobody judged.
                if head.split(b" ")[1:2] == [b"101"]:
                    self.both_ways(conn, far)
                else:
                    socket.socket.shutdown(far, socket.SHUT_WR)     # no more requests; SSLSocket's own would also stop reading
                    pump(far, conn)
                return
            back = threading.Thread(target=pump, args=(far, conn), daemon=True)
            back.start()
            with contextlib.suppress(ConnectionError):      # a server may answer and hang up before the body ends
                for part in pieces:
                    far.sendall(part)
            back.join()

    def allowed(self, request: Request, address: str, reason: str, body: bytes, whole: bool) -> bool:
        text = shown(request, address, body, whole)
        number = self.call("hold", request=text, reason=reason)["hold"]
        self.say(f"held, because it {reason}, which undo cannot take back:\n"
                 + "\n".join("    " + line for line in text.splitlines())
                 + f"\nIt waits for you: `nonslop undo approve {number}` or `nonslop undo refuse {number}` in another terminal.")
        waited = 0.0
        while waited < self.held_for and not self.closing.wait(ASK_EVERY):
            state = self.call("hold_state", hold=number)["state"]
            if state != "waiting":
                self.say(f"request {number} was {state}")
                return state == "approved"
            waited += ASK_EVERY
        self.say(f"nobody answered, so request {number} was not sent")
        self.call("refuse", hold=number)
        return False

    # connections outwards

    def dial(self, scheme: str, host: str, port: int) -> socket.socket:
        """A connection to the host, or to the proxy this computer already uses if there is one."""
        proxy = "" if near(host) else self.upstream[scheme]
        if not proxy:
            far = socket.create_connection((host, port), CONNECT_WAIT)
        else:
            parts = urlsplit(proxy)
            far = socket.create_connection((parts.hostname or "", parts.port or 80), CONNECT_WAIT)
            where = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
            login = "".join(f"{key}: {value}\r\n" for key, value in proxy_login(proxy))
            if scheme == "https":
                far.sendall(f"CONNECT {where} HTTP/1.1\r\nHost: {where}\r\n{login}\r\n".encode("latin-1"))
                status = Inlet(far).line_end(b"\r\n\r\n", HEAD_MAX).split(b"\r\n")[0].decode("latin-1")
                if " 200" not in status:
                    far.close()
                    raise OSError(f"the proxy {parts.hostname} answered: {status}")
        far.settimeout(IDLE)
        if scheme == "http" or self.authority is None or closed_book(host):
            return far
        try:
            return self.outward.wrap_socket(far, server_hostname=host, suppress_ragged_eofs=False)
        except OSError:
            far.close()
            raise

    @staticmethod
    def both_ways(one: socket.socket, two: socket.socket) -> None:
        back = threading.Thread(target=pump, args=(two, one), daemon=True)
        back.start()
        pump(one, two)
        back.join()


def turn_down(conn: socket.socket, code: int, text: str) -> None:
    """Answers instead of the server. What the client still sends is read and dropped: closing on it would lose the answer."""
    with contextlib.suppress(OSError):
        conn.sendall(refusal(code, text))
        conn.shutdown(socket.SHUT_WR)
        conn.settimeout(1)
        end = time.monotonic() + LINGER
        while time.monotonic() < end and conn.recv(65536):
            pass


def refusal(code: int, text: str) -> bytes:
    names = {400: "Bad Request", 403: "Forbidden", 502: "Bad Gateway"}
    body = f"nonslop undo: {text}\n".encode()
    return (f"HTTP/1.1 {code} {names[code]}\r\nContent-Type: text/plain; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode() + body


def gone(pid: int) -> bool:
    if os.name == "nt":
        return False    # signal 0 would end the process there; what a killed run left behind is useless, only untidy
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass
    return False


def run(command: list[str], call: Callable[..., dict], store: str) -> int:
    """Runs the command behind the gateway and returns its exit code."""
    lock = threading.Lock()

    def say(text: str) -> None:
        with lock:
            sys.stderr.write(f"\nnonslop undo: {text}\n")

    program = shutil.which(command[0])
    if program is None:
        say(f"there is no program {command[0]}")
        return 127
    for left in Path(store).glob("gateway-*"):
        if gone(int(left.name.split("-")[1])):
            shutil.rmtree(left, ignore_errors=True)
    folder = Path(tempfile.mkdtemp(prefix=f"gateway-{os.getpid()}-", dir=store))   # 0700
    try:
        gateway = Gateway(call, say, folder)
        if gateway.authority is None:
            say("openssl is not installed, so HTTPS requests pass without being looked at. Only plain HTTP is held.")
        # Ctrl-C is for the command. A handler, unlike SIG_IGN, is not passed on to it.
        old = signal.signal(signal.SIGINT, lambda *_: None)
        try:
            code = subprocess.Popen([program, *command[1:]], env=gateway.environment()).wait()
        finally:
            signal.signal(signal.SIGINT, old)
            gateway.close()
        return 128 - code if code < 0 else code
    finally:
        shutil.rmtree(folder, ignore_errors=True)
