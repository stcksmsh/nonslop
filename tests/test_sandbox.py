"""The sandbox: what a command inside sees and can change, its limits, the package-host proxy, and the refusals.
Runs every backend this machine has. Run: python3 tests/test_sandbox.py
"""
import importlib
import os
import socket
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "tools" / "sandbox"))
sandbox = importlib.import_module("sandbox")
proxy = importlib.import_module("proxy")

passed = failed = 0
DIAL = """import os, socket, sys
s = socket.create_server(('127.0.0.1', 0)); socket.create_connection(s.getsockname()); print('loopback')
try:
    socket.create_connection(('1.1.1.1', 443), 3); print('OUTSIDE')
except OSError: print('closed')
try:
    socket.socket(40, 1); print('VSOCK')
except OSError: print('no vsock')
for target in sys.argv[1:]:
    host, port = os.environ['HTTPS_PROXY'].split('//')[1].split(':')
    c = socket.create_connection((host, int(port)), 10)
    c.sendall(f'CONNECT {target} HTTP/1.1\\r\\n\\r\\n'.encode()); print(target, c.recv(99).split()[1].decode())
"""
# Starts copies of itself until the limit stops it, then says how many it had.
BOMB = """import os, sys, time
made = 0
for _ in range(5000):
    try:
        pid = os.fork()
    except OSError:
        break
    if pid == 0:
        time.sleep(60); os._exit(0)
    made += 1
print('stopped' if made < 500 else 'UNLIMITED')
"""


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:600]}")


def raises(kind: type[Exception], call: Callable[[], object]) -> str:
    try:
        call()
    except kind as e:
        return str(e) or "raised"
    return ""


def confinement(name: str, work: Path) -> None:
    project = work / f"{name} pro,ject:1"  # the characters an overlay mount option would trip on
    home = work / f"{name}-home"
    project.mkdir()
    home.mkdir()
    (project / "there.txt").write_text("there\n")

    def shell(script: str, **options):
        return sandbox.run(["sh", "-c", script], project, **options)

    os.environ["NONSLOP_TEST_KEY"] = "leaked-value"
    done = shell("pwd; cat there.txt; env; exit 7", env={"GIVEN": "yes"})
    check(f"{name}: runs in /work and gives the exit code", (done.code, done.out[:12]) == (7, "/work\nthere\n"), done)
    check(f"{name}: passes the given variables and none of the caller's",
          "GIVEN=yes" in done.out and "leaked-value" not in done.out, done.out)
    check(f"{name}: names the backend and the time", done.backend == name and done.seconds > 0, done)
    with tempfile.NamedTemporaryFile(prefix="nonslop-test-secret-") as secret:
        done = shell(f"ls {secret.name} {Path.home()}/.ssh {Path.home()}/.claude.json /var/run/docker.sock;"
                     " cat /etc/shadow; true")
    shadow = Path("/etc/shadow")  # a container image brings one of its own
    ours = shadow.read_text() if os.access(shadow, os.R_OK) else "unreadable"
    check(f"{name}: host files are not there", done.err.count("No such file") >= 4 and done.out != ours, done)
    done = shell("echo x > /usr/planted; echo x > /etc/planted; for f in core_pattern modprobe; do"
                 " (cat /proc/sys/kernel/$f > /proc/sys/kernel/$f) 2>/dev/null && echo WROTE; done; true")
    check(f"{name}: system files and kernel settings are read-only", "WROTE" not in done.out, done)
    check(f"{name}: nothing was planted", not Path("/usr/planted").exists() and not Path("/etc/planted").exists())
    done = shell("grep -E '^(CapEff|NoNewPrivs)' /proc/self/status")
    check(f"{name}: no capabilities, and none to gain",
          done.out.split() == ["CapEff:", "0" * 16, "NoNewPrivs:", "1"], done)
    check(f"{name}: other processes are not visible", int(shell("ls /proc | grep -c '^[0-9]'").out) < 12)

    shell("echo kept > made; echo kept > ~/made", home=home)
    check(f"{name}: writes to the project and the given home stay",
          (project / "made").read_text() == (home / "made").read_text() == "kept\n")
    done = shell("echo new > made; echo new > other; rm there.txt; mkdir d; ls; cat ~/made; echo x > ~/made; chmod 0 d",
                 home=home, discard=True)
    check(f"{name}: a throwaway run sees its own changes", done.out == "d\nmade\nother\nkept\n", done)
    check(f"{name}: and leaves none behind", sorted(p.name for p in project.iterdir()) == ["made", "there.txt"]
          and (project / "made").read_text() == (home / "made").read_text() == "kept\n")
    (project / "out").symlink_to(work / "outside")
    (work / "outside").write_text("host file")
    shell("echo changed > out")
    check(f"{name}: a link out of the project does not reach the host", (work / "outside").read_text() == "host file")
    (work / "outside").unlink()


def extra_files(name: str, work: Path) -> None:
    project = work / f"{name}-files"
    (project / "sub").mkdir(parents=True)
    (project / "sub" / "old.txt").write_text("old\n")
    (project / "link").symlink_to(work)
    done = sandbox.run(["sh", "-c", "cat sub/old.txt sub/new/x.txt; ls sub"], project, discard=True,
                       files={"sub/old.txt": "replaced\n", "sub/new/x.txt": "added\n"})
    check(f"{name}: given files are there for one run", done.out == "replaced\nadded\nnew\nold.txt\n", done)
    check(f"{name}: and not after it", (project / "sub" / "old.txt").read_text() == "old\n"
          and not (project / "sub" / "new").exists())
    for path in ("../out.txt", "/abs.txt", "sub/../../x"):
        check(f"{name}: a given file cannot be at {path}",
              "inside" in raises(ValueError, lambda path=path: sandbox.run(["true"], project, discard=True, files={path: ""})))
    with suppress(ValueError):  # refused, or written over the link in the throwaway layer
        sandbox.run(["true"], project, discard=True, files={"link/planted": "x"})
    check(f"{name}: nor behind a link", not (work / "planted").exists())
    check(f"{name}: files need a throwaway run",
          "discard" in raises(ValueError, lambda: sandbox.run(["true"], project, files={"a": ""})))


def in_container(work: Path) -> None:
    """The backend for a program that is itself in a container; started by `inside_docker`, in one."""
    os.environ["NONSLOP_SANDBOX"] = "container"
    project = work / "p"
    project.mkdir()
    (project / "there.txt").write_text("there\n")
    (work / "secret").write_text("private")
    (work / "secret").chmod(0o600)
    os.environ["NONSLOP_TEST_KEY"] = "leaked-value"
    script = (f"cat there.txt; id -u; env; cat {work}/secret; cat /proc/{os.getpid()}/environ /proc/1/environ;"
              " grep -E '^(CapEff|NoNewPrivs)' /proc/self/status; echo x > /usr/planted; echo kept > made;"
              " touch /tmp/left; (sleep 300 &) ; exit 7")
    done = sandbox.run(["sh", "-c", script], project)
    check("container: runs as another user and gives the exit code", done.out.startswith("there\n61234\n")
          and done.code == 7, done)
    check("container: cannot read this program's variables or files", "leaked-value" not in done.out
          and "private" not in done.out and done.err.count("Permission denied") >= 4, done)
    check("container: no capabilities, and none to gain", "0" * 16 in done.out and "NoNewPrivs:\t1" in done.out, done)
    left = subprocess.run(["sh", "-c", "cat /proc/[0-9]*/status | grep -c '^Uid:.61234'"], capture_output=True,
                          text=True, check=False).stdout
    check("container: nothing it started is left", left == "0\n" and not Path("/tmp/left").exists(), left)
    check("container: its writes to the project stay", (project / "made").read_text() == "kept\n")
    sandbox.run(["sh", "-c", "echo x > made"], project, discard=True)
    check("container: unless they are thrown away", (project / "made").read_text() == "kept\n")
    (project / "bomb.py").write_text(BOMB)
    usual = dict(sandbox.LIMITS)
    sandbox.LIMITS.update(processes=80)
    done = sandbox.run(["python3", "bomb.py"], project, timeout=60)
    sandbox.LIMITS.update(usual)
    check("container: a process bomb hits the limit", done.out == "stopped\n", done)
    extra_files("container", work)


def inside_docker() -> None:
    root = PLUGIN.parent
    done = subprocess.run(["docker", "run", "--rm", "--network", "none", "--memory", "2g", "--pids-limit", "300",
                           "--mount", f"type=bind,source={root},target=/repo,readonly", "--env", "NONSLOP_TEST_SCRATCH=/scratch",
                           "--entrypoint", "", "python:3.13", "python3", "-B", "/repo/tests/test_sandbox.py", "container"],
                          capture_output=True, text=True, check=False)
    print("\n".join(line for line in done.stdout.splitlines() if line.startswith(("ok", "FAIL"))))
    check("the container backend passes its tests in a container", done.returncode == 0, done.stdout[-300:] + done.stderr[-900:])


def limits(name: str, work: Path) -> None:
    project = work / f"{name}-limits"
    project.mkdir()
    done = sandbox.run(["sh", "-c", "sleep 30 & sleep 30"], project, timeout=1)
    check(f"{name}: stops at the time limit", done.timed_out and done.code == 124 and done.seconds < 15, done)
    done = sandbox.run(["no-such-program"], project)
    check(f"{name}: a missing program is 127", done.code == 127, done)
    done = sandbox.run(["sh", "-c", "head -c 3000000 /dev/zero | tr '\\0' y; echo; echo the end"], project)
    check(f"{name}: long output is cut in the middle", len(done.out) < 1_100_000 and "bytes left out" in done.out
          and done.out.endswith("the end\n"), len(done.out))
    done = sandbox.run(["sh", "-c", "kill -9 $$"], project)
    check(f"{name}: a killed command reads as 128 plus the signal", done.code == 137, done)
    usual = dict(sandbox.LIMITS)
    sandbox.LIMITS.update(processes=80, memory=300 << 20)
    try:
        (project / "bomb.py").write_text(BOMB)
        done = sandbox.run(["python3", "bomb.py"], project, timeout=60)
        check(f"{name}: a process bomb hits the limit", done.out == "stopped\n", done)
        done = sandbox.run(["python3", "-c", "x = bytearray(900 << 20); print('GOT IT')"], project, timeout=60)
        check(f"{name}: so does a memory hog", done.code != 0 and "GOT IT" not in done.out, done)
    finally:
        sandbox.LIMITS.update(usual)


def network(name: str, work: Path) -> None:
    project = work / f"{name}-net"
    project.mkdir()
    (project / "dial.py").write_text(DIAL)
    alone = "loopback\nclosed\nno vsock\n"
    done = sandbox.run(["python3", "dial.py"], project)
    check(f"{name}: only loopback without network", done.out == alone, done)
    done = sandbox.run(["python3", "dial.py", "example.com:443", "169.254.169.254:443", "pypi.org:22"], project,
                       network=True)
    check(f"{name}: with it, hosts that are not registries are refused", done.out == alone
          + "example.com:443 403\n169.254.169.254:443 403\npypi.org:22 403\n", done)
    check(f"{name}: and named", done.refused_hosts == ("169.254.169.254", "example.com", "pypi.org"), done)


def tunnel() -> None:
    """The proxy's own logic, with a local server in the place of the machine's upstream proxy."""
    seen: list[bytes] = []

    def upstream(server: socket.socket) -> None:
        for _ in range(2):
            with server.accept()[0] as conn:
                seen.append(conn.recv(4096))
                if b"pypi.org" in seen[-1]:
                    conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                    conn.sendall(b"echo:" + conn.recv(4096))
                else:
                    conn.sendall(b"HTTP/1.1 407 No\r\n\r\n")

    def ask(address: tuple[str, int], request: bytes) -> bytes:
        data = b""
        with socket.create_connection(address, 10) as conn:
            conn.sendall(request)
            while chunk := conn.recv(4096):
                data += chunk
        return data

    with socket.create_server(("127.0.0.1", 0)) as server, socket.create_server(("127.0.0.1", 0)) as listener:
        threading.Thread(target=upstream, args=(server,), daemon=True).start()
        saved = {k: os.environ.pop(k, None) for k in ("HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy")}
        os.environ["HTTPS_PROXY"] = f"http://user:p%40ss@127.0.0.1:{server.getsockname()[1]}"
        gate = proxy.Proxy(listener, ("pypi.org", "npmjs.org"))
        gate.start()
        try:
            replies = [ask(listener.getsockname(), request) for request in (
                b"CONNECT PyPI.org:443 HTTP/1.1\r\n\r\nhello", b"CONNECT npmjs.org:443 HTTP/1.1\r\n\r\n",
                b"GET http://pypi.org/ HTTP/1.1\r\n\r\n", b"CONNECT \x1b[2Jevil:443 HTTP/1.1\r\n\r\n", b"\r\n\r\n")]
        finally:
            for key, value in saved.items():
                os.environ.pop(key, None)
                if value is not None:
                    os.environ[key] = value
    check("proxy: tunnels to an allowed host, through the machine's proxy with its login",
          replies[0].startswith(b"HTTP/1.1 200") and replies[0].endswith(b"echo:hello")
          and b"Proxy-Authorization: Basic dXNlcjpwQHNz\r\n" in seen[0], (replies[0], seen))
    check("proxy: an upstream refusal is a 502", replies[1].startswith(b"HTTP/1.1 502"), replies[1])
    check("proxy: plain HTTP and garbage are refused", all(r.startswith(b"HTTP/1.1 403") for r in replies[2:]), replies)
    check("proxy: only host names are reported", gate.refused == {"pypi.org"}, gate.refused)
    refused = raises(OSError, lambda: proxy._direct("localhost"))
    check("proxy: never connects to a private address", "no public address" in refused, refused)


def refusals(work: Path) -> None:
    project = work / "refuse"
    project.mkdir()
    check("the home directory is refused as a work directory",
          "home directory" in raises(ValueError, lambda: sandbox.run(["true"], Path.home())))
    check("an empty command is refused", bool(raises(ValueError, lambda: sandbox.run([], project))))
    script = ("import sys; sys.path.insert(0, sys.argv[1]); import sandbox\nfrom pathlib import Path\n"
              "sandbox._probe = lambda name: 'broken'\n"
              "try: sandbox.run(['touch', 'ran'], Path(sys.argv[2]))\n"
              "except sandbox.SandboxUnavailable as e: print(e)")
    missing = subprocess.run([sys.executable, "-c", script, str(PLUGIN / "tools" / "sandbox"), str(project)],
                             capture_output=True, text=True, check=False,
                             env={k: v for k, v in os.environ.items() if k != "NONSLOP_SANDBOX"})
    check("without a backend nothing runs, and the message says what to install", "Docker" in missing.stdout
          and "bubblewrap" in missing.stdout and not (project / "ran").exists(), missing)
    (project / "go.mod").write_text("module x\n")
    check("the container image follows the project's marker file", sandbox.image_for(project) == "golang:1")


def body(work: Path) -> None:
    tunnel()
    refusals(work)
    os.environ.setdefault("NONSLOP_SANDBOX_IMAGE", "python:3.13")
    working = [name for name in sandbox.BACKENDS if not sandbox._probe(name)]
    print(f"backends here: {', '.join(working) or 'none'}")
    for name in working:
        os.environ["NONSLOP_SANDBOX"] = name
        sandbox.backend.cache_clear()
        confinement(name, work)
        limits(name, work)
        network(name, work)
        extra_files(name, work)
    if "docker" in working:
        inside_docker()


if __name__ == "__main__":
    sys.exit(run("sandbox-", in_container if sys.argv[1:] == ["container"] else body, lambda: (passed, failed)))
