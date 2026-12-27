"""The only way out of the sandbox: an HTTPS tunnel that opens connections to a list of package hosts and nothing else.

Used in-process over a unix socket (Linux namespaces), or as a side container: `python3 proxy.py <port> <host,host,...>`.
"""
import base64
import ipaddress
import os
import re
import socket
import sys
import threading
import urllib.parse
import urllib.request

# Package registries, and the hosts their tools fetch archives, toolchains and wrappers from.
REGISTRIES = (
    "pypi.org", "files.pythonhosted.org",
    "registry.npmjs.org", "registry.yarnpkg.com", "repo.yarnpkg.com", "nodejs.org", "npm.jsr.io", "jsr.io",
    "proxy.golang.org", "sum.golang.org",
    "index.crates.io", "static.crates.io", "crates.io", "static.rust-lang.org",
    "repo.maven.apache.org", "repo1.maven.org", "plugins.gradle.org", "plugins-artifacts.gradle.org",
    "services.gradle.org", "downloads.gradle.org", "dl.google.com", "maven.google.com", "repo.spring.io",
    "rubygems.org", "index.rubygems.org",
    "repo.packagist.org", "packagist.org", "api.github.com",
    "api.nuget.org", "www.nuget.org",
    "hex.pm", "repo.hex.pm", "builds.hex.pm", "pub.dev",
    "github.com", "codeload.github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com",
    "raw.githubusercontent.com",
)


def _relay(source: socket.socket, sink: socket.socket) -> None:
    try:
        while data := source.recv(65536):
            sink.sendall(data)
    except OSError:
        pass  # either side may hang up at any time
    finally:
        try:
            sink.shutdown(socket.SHUT_WR)
        except OSError:
            pass  # already closed


def _read_head(conn: socket.socket) -> bytes:
    data = b""
    while b"\r\n\r\n" not in data and len(data) < 16384:
        chunk = conn.recv(1)  # one at a time: what follows the head belongs to the tunnel
        if not chunk:
            break
        data += chunk
    return data


def _direct(host: str) -> socket.socket:
    for family, _, _, _, address in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM):
        if ipaddress.ip_address(address[0]).is_global:
            conn = socket.socket(family, socket.SOCK_STREAM)
            conn.settimeout(30)
            try:
                conn.connect(address)
            except OSError:
                conn.close()
                continue
            return conn
    raise OSError(f"no public address answers for {host}")


def _through(upstream: str, host: str) -> socket.socket:
    url = urllib.parse.urlsplit(upstream if "://" in upstream else f"http://{upstream}")
    conn = socket.create_connection((url.hostname, url.port or 80), timeout=30)
    head = f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n"
    if url.username:
        login = f"{urllib.parse.unquote(url.username)}:{urllib.parse.unquote(url.password or '')}"
        head += f"Proxy-Authorization: Basic {base64.b64encode(login.encode()).decode()}\r\n"
    conn.sendall(f"{head}\r\n".encode())
    answer = _read_head(conn).split(b"\r\n")[0]
    if b" 200" not in answer:
        conn.close()
        raise OSError(f"the machine's own proxy answered {answer.decode('latin-1')!r} for {host}")
    return conn


class Proxy:
    def __init__(self, listener: socket.socket, hosts: tuple[str, ...], announce: bool = False) -> None:
        self.listener, self.announce = listener, announce
        self.hosts = {h.lower() for h in hosts}
        self.refused: set[str] = set()  # reported to the user, who may allow a host
        self.free = threading.Semaphore(256)  # the caller is untrusted and shares this process with the tool

    def start(self) -> None:
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self) -> None:
        while True:
            try:
                conn = self.listener.accept()[0]
            except OSError:
                return  # closed
            self.free.acquire()
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn: socket.socket) -> None:
        try:
            self._handle(conn)
        except OSError:
            conn.close()  # the caller left half-way
        finally:
            self.free.release()

    def _refuse(self, host: str) -> None:
        # Shown on the user's terminal, so nothing but a host name may pass.
        if re.fullmatch(r"[a-z0-9.:-]{1,253}", host) and host not in self.refused and len(self.refused) < 50:
            self.refused.add(host)
            if self.announce:
                print(host, flush=True)

    def _handle(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(60)
            method, _, rest = _read_head(conn).split(b"\r\n")[0].decode("latin-1").partition(" ")
            target = rest.split(" ")[0]
            if method != "CONNECT":
                host = (urllib.parse.urlsplit(target).hostname or "").lower()
            else:
                host = target.rpartition(":")[0].lower()
            if method != "CONNECT" or host not in self.hosts or not target.endswith(":443"):
                self._refuse(host)
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nX-Reason: not a package host\r\n\r\n")
                conn.close()
                return
            upstream = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
            if upstream and not urllib.request.proxy_bypass_environment(host):
                outside = _through(upstream, host)
            else:
                outside = _direct(host)
        except (OSError, ValueError, UnicodeError):
            try:
                conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass  # the caller already left
            conn.close()
            return
        conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        conn.settimeout(None)
        outside.settimeout(None)
        back = threading.Thread(target=_relay, args=(outside, conn), daemon=True)
        back.start()
        _relay(conn, outside)
        back.join()
        conn.close()
        outside.close()


if __name__ == "__main__":
    Proxy(socket.create_server(("0.0.0.0", int(sys.argv[1]))), tuple(sys.argv[2].split(",")), announce=True).serve()
