"""`nonslop undo gateway`: requests programs really send are held. Run: python3 tests/test_undo_gateway.py

The API, its certificate and the network's own proxy are all made here; nothing leaves this computer.
"""
import contextlib
import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from harness import run
from undo_lab import PY, UNDO, Project

import undo_gateway
import undo_requests

passed = failed = 0
HOST = "api.example.test"       # the proxy below knows it; no name server does
RAW = r"""
import base64, http.client, os, socket, ssl
from urllib.parse import urlsplit
proxy = urlsplit(os.environ["http_proxy"])
login = "Basic " + base64.b64encode(f"{proxy.username}:{proxy.password}".encode()).decode()
KEY = f"Proxy-Authorization: {login}\r\n".encode()
def reach():
    return socket.create_connection(("127.0.0.1", proxy.port))
"""     # the start of the scripts that speak to the gateway byte by byte


def check(label: str, ok: bool, detail: object = "") -> None:
    global passed, failed
    passed += ok
    failed += not ok
    print(f"{'pass' if ok else 'FAIL'}  {label}" + (f"\n      {detail}" if not ok and detail != "" else ""))


class Api(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen: list[tuple[str, str, int]] = []

    def anything(self) -> None:
        if self.headers.get("Transfer-Encoding") == "chunked":
            size = 0
            while count := int(self.rfile.readline(), 16):
                size += len(self.rfile.read(count))
                self.rfile.readline()
            self.rfile.readline()
        else:
            size = len(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        Api.seen.append((self.command, self.path, size))
        if self.path in ("/open", "/cut"):      # an answer that lasts until the connection ends
            self.send_response(200)
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b"until the end")
            if self.path == "/open" and isinstance(self.connection, ssl.SSLSocket):
                with contextlib.suppress(OSError):
                    self.connection.unwrap()
            return
        body = b"x" * 3_000_000 if self.path == "/big" else f"{self.command} {self.path} {size}".encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = anything

    def log_message(self, *_: object) -> None:
        pass


class Net:
    """A company proxy with a login: it knows where the API is."""

    def __init__(self, ports: dict[int, int]) -> None:
        self.ports, self.logins, self.targets = ports, set(), []
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self) -> None:
        while True:
            conn = self.listener.accept()[0]
            threading.Thread(target=self.one, args=(conn,), daemon=True).start()

    def one(self, conn: socket.socket) -> None:
        with conn, contextlib.suppress(OSError):
            inlet = undo_gateway.Inlet(conn)
            request = inlet.request()
            self.logins.add(request.get("proxy-authorization"))
            self.targets.append(f"{request.method} {request.target}")
            if request.method == "CONNECT":
                with socket.create_connection(("127.0.0.1", self.ports[443])) as far:
                    conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                    undo_gateway.Gateway.both_ways(conn, far)
                return
            with socket.create_connection(("127.0.0.1", self.ports[80])) as far:
                target = "/" + request.target.split("/", 3)[3]
                head = "".join(f"{key}: {value}\r\n" for key, value in request.headers)
                far.sendall(f"{request.method} {target} HTTP/1.1\r\n{head}\r\n".encode() + inlet.rest)
                undo_gateway.Gateway.both_ways(conn, far)


class World:
    def __init__(self, work: Path, p: Project) -> None:
        self.p = p
        folder = work / "api"
        folder.mkdir()
        makes = undo_gateway.Authority(folder, shutil.which("openssl"))
        self.plain = ThreadingHTTPServer(("127.0.0.1", 0), Api)
        self.tls = ThreadingHTTPServer(("127.0.0.1", 0), Api)
        self.tls.socket = makes.context(HOST).wrap_socket(self.tls.socket, server_side=True)
        for server in (self.plain, self.tls):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        self.net = Net({80: self.plain.server_port, 443: self.tls.server_port})
        proxy = f"http://me:pa%40ss@127.0.0.1:{self.net.port}"
        for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            p.env[name] = proxy
        for name in undo_gateway.TRUST:
            p.env.pop(name, None)
        p.env["SSL_CERT_FILE"] = str(folder / "ca.pem")

    def start(self, *command: str, **env: str) -> subprocess.Popen:
        return subprocess.Popen([PY, str(UNDO / "undo_cli.py"), "gateway", *command], cwd=self.p.root,
                                env={**self.p.env, **env}, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL)

    def run(self, *command: str, say: str = "", **env: str) -> subprocess.CompletedProcess:
        """Runs a command to its end; a request that is held gets the answer `say`."""
        child = self.start(*command, **env)
        end = time.monotonic() + 30
        while say and time.monotonic() < end:
            waiting = [hold["id"] for hold in self.p.ask("holds")["holds"] if hold["state"] == "waiting"]
            if waiting:
                self.request = self.p.ask("holds")["holds"][0]["request"]
                self.p.ask(say, hold=waiting[0])
                break
            time.sleep(0.05)
        out, err = child.communicate(timeout=60)
        return subprocess.CompletedProcess(command, child.returncode, out, err)


def test_requests(w: World) -> None:
    curl = ["curl", "-sS", "--max-time", "30"]
    for scheme in ("http", "https"):
        url = f"{scheme}://{HOST}"
        done = w.run(*curl, f"{url}/items?a=1")
        check(f"{scheme}: a read goes through", done.stdout == "GET /items?a=1 0" and not done.stderr, done)
        done = w.run(*curl, "--data-binary", f"@{w.p.write('post', 'x' * 200_000)}", f"{url}/items", say="approve")
        check(f"{scheme}: a large post after a yes", done.stdout == "POST /items 200000", done)
        done = w.run(*curl, "-H", "Transfer-Encoding: chunked", "--data-binary", f"@{w.p.write('post', 'y' * 150_000)}", f"{url}/items", say="approve")
        check(f"{scheme}: and one in chunks", done.stdout == "POST /items 150000", done)
        done = w.run(*curl, "-o", str(w.p.root / "big"), "-w", "%{size_download}", f"{url}/big")
        check(f"{scheme}: and a large answer", done.stdout == "3000000", done)
        done = w.run(*curl, f"{url}/open")
        check(f"{scheme}: and one without a length", done.stdout == "until the end" and done.returncode == 0, done)
        Api.seen.clear()
        done = w.run(*curl, "-X", "DELETE", "-H", "Authorization: Bearer geheim", f"{url}/items/7?token=geheim2&b=1", say="refuse")
        check(f"{scheme}: a refused DELETE is not sent", "nobody allowed" in done.stdout and not Api.seen, (done, Api.seen))
        check(f"{scheme}: the person sees the exact request, without the login data",
              f"DELETE {url}/items/7?token=[hidden]&b=[hidden]" in w.request and "geheim" not in w.request + done.stderr, w.request)
        done = w.run(*curl, "-X", "DELETE", f"{url}/items/8", say="approve")
        check(f"{scheme}: an approved one is sent once", done.stdout == "DELETE /items/8 0"
              and Api.seen == [("DELETE", "/items/8", 0)], (done, Api.seen))
        Api.seen.clear()
        done = w.run(*curl, "-X", "PATCH", "-d", '{"private": false, "note": "geheim3"}', f"{url}/repos/a/b", say="refuse")
        check(f"{scheme}: a refused PATCH is not sent and shows its names only", not Api.seen and "nobody allowed" in done.stdout
              and "private" in w.request and "geheim" not in w.request + done.stderr, (done, w.request, Api.seen))
        done = w.run(*curl, "-d", '{"query": "{ shop { name } }"}', f"{url}/graphql")
        check(f"{scheme}: a post that is known to read goes through", done.stdout.startswith("POST /graphql"), done)
    strict = RAW + f"""
for path in ("/open", "/cut"):
    s = reach()
    s.sendall(b"CONNECT {HOST}:443 HTTP/1.1\\r\\n" + KEY + b"\\r\\n"); s.recv(9999)
    t = ssl.create_default_context().wrap_socket(s, server_hostname="{HOST}", suppress_ragged_eofs=False)
    t.sendall(("GET " + path + " HTTP/1.1\\r\\nHost: {HOST}\\r\\n\\r\\n").encode())
    try:
        while t.recv(9999): pass
        print(path, "complete")
    except ssl.SSLEOFError:
        print(path, "cut off")
"""
    done = w.run(PY, "-c", strict)
    check("an answer that was cut off is not passed on as complete", done.stdout == "/open complete\n/cut cut off\n", done)
    check("the network's own proxy got its login", w.net.logins == {"Basic bWU6cGFAc3M="}, w.net.logins)
    check("and plain requests the way a proxy wants them", f"GET http://{HOST}/items?a=1" in w.net.targets, w.net.targets[:3])


def test_programs(w: World) -> None:
    """The call the hook cannot see, because it is inside a program."""
    w.p.write("clean_up.py", f"""
import urllib.request, urllib.error
for number in range(3):
    urllib.request.urlopen("https://{HOST}/before").read()
try:
    print(urllib.request.urlopen(urllib.request.Request("https://{HOST}/volumes/1", method="DELETE")).read())
except urllib.error.HTTPError as error:
    print(error.code, error.read().decode())
""")
    Api.seen.clear()
    done = w.run(PY, "clean_up.py", say="refuse")
    check("a DELETE inside a Python script is held", "403" in done.stdout and len(Api.seen) == 3
          and "DELETE" not in str(Api.seen), (done, Api.seen))
    done = w.run(PY, "clean_up.py", say="approve")
    check("and sent after a yes", "DELETE /volumes/1" in done.stdout, done)
    keep = RAW + f"""
c = http.client.HTTPConnection("127.0.0.1", proxy.port)
c.request("GET", "http://{HOST}/one", headers={{"Proxy-Authorization": login}}); print(c.getresponse().read())
c.sock and c.sock.sendall(b"DELETE http://{HOST}/two HTTP/1.1\\r\\nHost: {HOST}\\r\\n" + KEY + b"\\r\\n")
raw = reach()
raw.sendall(b"GET http://{HOST}/three HTTP/1.1\\r\\nHost: {HOST}\\r\\n" + KEY + b"\\r\\nDELETE http://{HOST}/four HTTP/1.1\\r\\nHost: {HOST}\\r\\n" + KEY + b"\\r\\n")
while raw.recv(9999): pass
raw = reach()
raw.sendall(b"POST http://{HOST}/five HTTP/1.1\\r\\n" + KEY + b"Content-Length: 3\\r\\nTransfer-Encoding: chunked\\r\\n\\r\\n0\\r\\n\\r\\n")
print(raw.recv(9999))
"""
    Api.seen.clear()
    done = w.run(PY, "-c", keep)
    check("a second request behind the first one is not sent unseen", "DELETE" not in str(Api.seen)
          and [path for _, path, _ in Api.seen] == ["/one", "/three"], (done, Api.seen))
    check("a body of unclear length is refused, and the program is told", "400 Bad Request" in done.stdout
          and "length is not clear" in done.stdout, done)
    Api.seen.clear()
    sneaky = RAW + f"""
def send(raw):
    s = reach()
    s.sendall(raw); s.shutdown(socket.SHUT_WR)
    got = b""
    while part := s.recv(9999): got += part
    print(got)
hidden = b"DELETE http://{HOST}/six HTTP/1.1\\r\\nHost: {HOST}\\r\\n" + KEY + b"\\r\\n"
send(b"GET http://{HOST}/up HTTP/1.1\\r\\n" + KEY + b"Host: {HOST}\\r\\nUpgrade: x\\r\\nConnection: upgrade\\r\\n\\r\\n" + hidden)
send(b"GET http://{HOST}/lf HTTP/1.1\\r\\n" + KEY + b"A: b\\n\\n" + hidden)
send(b"POST http://{HOST}/size HTTP/1.1\\r\\n" + KEY + b"Transfer-Encoding: chunked\\r\\n\\r\\n0x0\\r\\n\\r\\n" + hidden)
"""
    done = w.run(PY, "-c", sneaky)
    check("nor behind an upgrade the server ignores, a bare line break or an odd chunk size", "DELETE" not in str(Api.seen)
          and "GET /up" in done.stdout and done.stdout.count("400 Bad Request") == 2, (done, Api.seen))


def test_strangers(w: World) -> None:
    """Another user of this computer who finds the port."""
    Api.seen.clear()
    w.net.targets.clear()
    done = w.run(PY, "-c", RAW + f"""
for wrong in (b"", b"Proxy-Authorization: Basic bm9uc2xvcDp4\\r\\n", KEY[:-6] + b"\\r\\n"):
    for ask in (b"CONNECT {HOST}:443", b"GET http://{HOST}/stranger"):
        s = reach(); s.sendall(ask + b" HTTP/1.1\\r\\n" + wrong + b"\\r\\n")
        print(s.recv(9999).decode().splitlines()[0])
""")
    check("without this run's own key nobody gets through", done.stdout == "HTTP/1.1 407 Proxy Authentication Required\n" * 6
          and not Api.seen and not w.net.targets, (done, w.net.targets))


def test_rules() -> None:
    def judged(method: str, host: str, target: str = "/", body: bytes = b"", **headers: str) -> bool:
        named = [(key.replace("_", "-"), value) for key, value in headers.items()]
        return bool(undo_requests.change(method, f"https://{f'[{host}]' if ':' in host else host}{target}", body, named))

    held = [("DELETE", "a.example"), ("DELETE", "2001:db8::1"), ("PUT", "registry.npmjs.org", "/x"), ("POST", "upload.pypi.org", "/legacy/"),
            ("PUT", "crates.io", "/api/v1/crates/new"), ("POST", "b.s3.amazonaws.com", "/?delete="),
            ("POST", "ec2.amazonaws.com", "/", b"Action=TerminateInstances&InstanceId.1=i-1"),
            ("POST", "api.example", "/graphql", b'{"query":"mutation($id: ID!) { deleteVolume(id: $id) { ok } }"}'),
            ("POST", "api.shop.example", "/graphql", b'{"query":"mutation { productDelete(id:1) { ok } }"}'),
            ("POST", "api.stripe.com", "/v1/refunds", b"charge=ch_1"), ("POST", "slack.com", "/api/chat.delete", b"ts=1"),
            ("POST", "api.sendgrid.com", "/v3/mail/send", b"{}"), ("PATCH", "api.github.com", "/repos/a/b", b'{"private":false}'),
            ("DELETE", "127.db.example.com", "/x"), ("DELETE", "localhost.example.com"), ("POST", "x.example", "/api/users/1/delete"),
            ("GET", "slack.com", "/api/chat.delete?ts=1"), ("PURGE", "cdn.example", "/x"), ("POST", "x.example", "/unseen", None)]
    free = [("DELETE", "localhost"), ("DELETE", "::1"), ("DELETE", "127.0.0.1"), ("GET", "registry.npmjs.org"),
            ("POST", "ec2.amazonaws.com", "/", b"Action=DescribeInstances"), ("POST", "api.example", "/graphql", b'{"query":"{ deleted }"}')]
    wrong = [case for case in held if not judged(*case)] + [case for case in free if judged(*case)]
    wrong += [] if judged("POST", "dynamodb.amazonaws.com", X_Amz_Target="DynamoDB_20120810.DeleteTable") else ["DeleteTable"]
    check("which requests are held", not wrong, wrong)
    text = undo_requests.shown("POST", "https://me:S0@h.example/x?key=S1&sig=S2", [("Authorization", "S3"), ("X-Thing", "S4")],
                               b'{"client_secret_value":"S5","pass":"S6","secret_key":"S7","private_key":["S8"],"token":"S9"}', True)
    check("a held request is shown with its names and none of its values", all(name in text for name in
          ("h.example/x", "key", "sig", "client_secret_value", "private_key", "token")) and not re.search(r"S\d", text), text)


def test_ends(work: Path, w: World) -> None:
    done = w.run("sh", "-c", "exit 7")
    check("the command's exit code comes back", done.returncode == 7, done)
    done = w.run("curl", "-sS", "-X", "DELETE", f"https://{HOST}/late", NONSLOP_UNDO_HELD_FOR="1")
    check("nobody answers: it is not sent", "nobody allowed" in done.stdout and "nobody answered" in done.stderr, done)
    check("and nothing stays waiting", "waiting" not in [hold["state"] for hold in w.p.ask("holds")["holds"]])
    check("a program that is not there", w.run("no-such-program-x").returncode == 127)
    check("no command", w.run().returncode == 2)
    child = w.start("sh", "-c", "kill -9 $PPID; sleep 0.2")
    child.communicate(timeout=30)
    left = len(list(w.p.store.glob("gateway-*")))
    w.run("true")
    check("the certificates go with the run, and those a kill -9 left go with the next one",
          child.returncode == -signal.SIGKILL and left == 1 and not list(w.p.store.glob("gateway-*")), left)
    # a server whose certificate is not trusted stays not trusted
    done = w.run("curl", "-sS", f"https://{HOST}/x", SSL_CERT_FILE=ssl.get_default_verify_paths().cafile or "/etc/ssl/certs/ca-certificates.crt")
    check("a certificate that is not trusted is not waved through", "502" in done.stdout + done.stderr
          or "cannot be reached" in done.stdout, done)
    bare = work / "bare-bin"
    bare.mkdir()
    for name in ("curl", "git", "sh"):
        (bare / name).symlink_to(shutil.which(name))
    done = w.run("curl", "-sS", "--cacert", w.p.env["SSL_CERT_FILE"], f"https://{HOST}/x", PATH=str(bare))
    check("without openssl it says that HTTPS is not looked at", done.stdout == "GET /x 0" and "openssl is not installed" in done.stderr, done)


def body(work: Path) -> None:
    test_rules()
    if shutil.which("openssl") is None or shutil.which("curl") is None:
        print("note  openssl or curl is not installed here: only the rules were tried")
        return
    with Project(work, "gateway") as p:
        p.step("echo 1 > a.txt")
        world = World(work, p)
        test_requests(world)
        test_programs(world)
        test_strangers(world)
        test_ends(work, world)
        text = json.dumps(p.ask("holds"))
        check("no login data in the store", "geheim" not in text, text)


if __name__ == "__main__":
    os.environ.pop("NONSLOP_UNDO_HELD_FOR", None)
    sys.exit(run("test-undo-gateway-", body, lambda: (passed, failed)))
