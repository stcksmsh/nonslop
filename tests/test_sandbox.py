"""The sandbox: what a command inside sees and can change, its limits, the package-host proxy, and the refusals.
Runs every backend this machine has. Run: python3 tests/test_sandbox.py
"""
import importlib
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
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
# Every way to make a file that runs with its owner's rights, and one that looks like it and is not.
SETUID = """import os, ctypes
def attempt(name, make):
    try: make()
    except OSError as e: print(name, e.strerror)
    else: print(name, 'DONE' if name != 'plain' else 'done')
open('a', 'w').close()
fd = os.open('a', os.O_RDWR)
attempt('chmod', lambda: os.chmod('a', 0o4755))
attempt('fchmod', lambda: os.fchmod(fd, 0o4755))
attempt('chmodat', lambda: os.chmod('a', 0o6755, dir_fd=os.open('.', os.O_RDONLY)))
attempt('open', lambda: os.open('b', os.O_CREAT | os.O_WRONLY, 0o4755))
attempt('mknod', lambda: os.mknod('c', 0o104755))
attempt('capability', lambda: os.setxattr('a', 'security.capability', bytes.fromhex('0100000280000000000000000000000000000000')))
attempt('plain', lambda: os.chmod('a', 0o755) or os.open('a', os.O_RDONLY, 0o4000))
os.mkdir('closed'); open('closed/d', 'w').close()
for path in ('closed/d', 'a'):
    try: os.chmod(path, 0o2755)
    except OSError: pass
os.chmod('closed', 0)
"""
HOG = """import os, sys, time
for _ in range(6):
    if os.fork() == 0:
        x = bytearray(100 << 20); time.sleep(30); os._exit(0)
time.sleep(20); print('GOT IT')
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
    # Opened for writing and closed again: nothing is written even where the box fails to refuse it.
    done = shell("echo x > /usr/planted; echo x > /etc/planted; for f in sys/kernel/core_pattern sys/kernel/modprobe"
                 " sysrq-trigger self/oom_score_adj; do (: >> /proc/$f) 2>/dev/null && echo OPENED $f; done; true")
    check(f"{name}: system files and kernel settings are read-only",
          "OPENED" not in done.out.replace("OPENED self/oom_score_adj", "" if name == "docker" else "OPENED"), done)
    done = shell("cat /proc/sys/kernel/pid_max")
    check(f"{name}: and no limit of the machine is lowered from inside", int(done.out) >= int(Path("/proc/sys/kernel/pid_max").read_text()), done)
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


def host_is_safe(name: str, work: Path) -> None:
    """What a command leaves on the host, or changes there, when its writes are kept."""
    project = work / f"{name}-safe"
    project.mkdir()

    def shell(script: str, **options):
        return sandbox.run(["sh", "-c", script], project, **options)

    if name != "docker":  # which has device nodes of its own
        # To the mode they have, so that a box that fails to refuse it changes nothing but the time of the last change.
        nodes = [Path("/dev", node) for node in ("null", "zero", "full", "random", "urandom", "tty")]
        before = [node.stat().st_ctime_ns for node in nodes]
        done = shell("for d in null zero full random urandom tty; do chmod $(stat -c %a /dev/$d) /dev/$d; done 2>/dev/null;"
                     " chmod 666 /proc/self/fd/0; echo x > /dev/null && head -c 9 /dev/zero | wc -c")
        check(f"{name}: the machine's device nodes can be used, not changed", done.out == "9\n"
              and before == [node.stat().st_ctime_ns for node in nodes], done)
    (project / "setid.py").write_text(SETUID)
    done = sandbox.run(["python3", "setid.py"], project)
    check(f"{name}: no setuid file while it runs", "plain done" in done.out and (name == "docker" or "DONE" not in done.out),
          done)
    left = [path for path in project.rglob("*") if path.is_file() and path.stat().st_mode & 0o6000]
    check(f"{name}: and no setuid or setgid file after it", left == [] and (project / "closed" / "d").exists(), left)
    done = shell("echo 'bwrap: no'  >&2; exit 1")
    check(f"{name}: a command cannot pass for a broken sandbox", done.code == 1, done)
    check(f"{name}: nor with Docker's code for one", shell("exit 125").code == 125)
    private = work / f"{name}-tool"
    (private / "keys").mkdir(parents=True)
    (private / "keys").chmod(0o700)
    (private / "token").write_text("hidden-value")
    (private / "token").chmod(0o600)
    (private / "program").write_text("shown")
    if name != "docker":  # which shows none of the machine's own directories
        work.chmod(0o711)  # the "container" backend has no view of its own, so its user must get past this one
        usual = sandbox.SYSTEM_PATHS
        sandbox.SYSTEM_PATHS = (*usual, str(private))
        done = shell(f"cat {private}/program {private}/token; ls -A {private}/keys; echo x > {private}/token")
        sandbox.SYSTEM_PATHS = usual
        check(f"{name}: a toolchain's private files are hidden", done.out == "shown" and done.code != 0, done)


def git_is_safe(name: str, work: Path) -> None:
    top = work / f"{name}-git"
    for folder in (".git/hooks", "sub/.git", "linked", ".store/hooks", "away"):
        (top / folder).mkdir(parents=True)
    (top / ".git" / "config").write_text("[core]\n")
    (top / "sub" / ".git" / "config").write_text("[core]\n")
    (top / "linked" / ".git").write_text("gitdir: ../.store\n")
    (top / "away" / ".git").symlink_to("../.store")
    script = ("for f in .git sub/.git .store; do echo x >> $f/config; echo x > $f/hooks/post-checkout; done; cat .git/config;"
              " echo x > linked/.git; rm -rf .git; mv .git old; mv sub moved; mkdir -p sub/.git new/.GIT;"
              " echo x > sub/.git/config; rm away/.git; mkdir away/.git; echo ok > made; true")
    done = sandbox.run(["sh", "-c", script], top)
    moved = top / "sub" if name == "container" else top / "moved"
    texts = [(path / "config").read_text() for path in (top / ".git", moved / ".git")]
    check(f"{name}: git's own files can be read, not changed", texts == ["[core]\n"] * 2
          and done.out == ("[core]\nx\n" if name == "container" else "[core]\n")  # there it changes a copy
          and not list(top.rglob("post-checkout")) and (top / "linked" / ".git").read_text() == "gitdir: ../.store\n"
          and os.readlink(top / "away" / ".git") == "../.store", (texts, done, sorted(map(str, top.rglob("*git*")))))
    new = [path for path in top.rglob("*") if path.name.lower() == ".git"]
    check(f"{name}: a new .git is renamed, and that is said", len(new) == 4 and "renamed" in " ".join(done.notes)
          and (top / "made").exists(), (new, done.notes))
    done = sandbox.run(["sh", "-c", "echo '[user]' >> .git/config"], top, writable_git=True)
    check(f"{name}: unless the caller allows it", (top / ".git" / "config").read_text() == "[core]\n[user]\n", done)


def watched_limits(name: str, work: Path) -> None:
    """The same limits where no control group can be made, as for a user who is not root."""
    project = work / f"{name}-watched"
    project.mkdir()
    (project / "hog.py").write_text(HOG)
    (project / "bomb.py").write_text(BOMB)
    usual, groups = dict(sandbox.LIMITS), sandbox.CGROUPS
    sandbox.CGROUPS = work / "no-groups"
    sandbox.LIMITS.update(processes=80, memory=300 << 20)
    try:
        done = sandbox.run(["true"], project)
        check(f"{name}: without control groups, the result says which limits are only watched",
              done.code == 0 and "memory and processes" in done.notes[0] and "CPU" in done.notes[1], done)
        done = sandbox.run(["python3", "hog.py"], project, timeout=60)
        check(f"{name}: there the memory of all processes together is held", done.code == 137 and "memory" in done.err
              and "GOT IT" not in done.out, done)
        done = sandbox.run(["sh", "-c", "head -c 400000000 /dev/zero > /tmp/x; sleep 5; echo GOT IT"], project, timeout=60)
        check(f"{name}: with files in memory", done.code == 137 and "GOT IT" not in done.out, done)
        done = sandbox.run(["python3", "-c", "import os; os.memfd_create('x')"], project)
        check(f"{name}: and files in memory without a name cannot be made", "Function not implemented" in done.err, done)
        done = sandbox.run(["python3", "bomb.py"], project, timeout=60)
        check(f"{name}: there a process bomb is stopped", "UNLIMITED" not in done.out, done)
        done = sandbox.run(["sh", "-c", "kill -9 1; kill -STOP 1; cat /proc/1/environ && echo READ; echo alive"], project)
        check(f"{name}: and the watching process is out of reach", done.out == "alive\n", done)
    finally:
        sandbox.LIMITS.update(usual)
        sandbox.CGROUPS = groups


def docker_leaves_nothing(work: Path) -> None:
    project = work / "docker-killed"
    project.mkdir()

    def boxes() -> set[str]:
        return {kind[0] + line for kind in (["ps", "--all", "--format", "{{.Names}}"], ["network", "ls", "--format", "{{.Name}}"])
                for line in sandbox._docker(*kind).stdout.split() if line.startswith("nonslop-")}

    before = boxes()
    script = ("import sys; sys.path.insert(0, sys.argv[1]); import sandbox\nfrom pathlib import Path\n"
              "sandbox.run(['sleep', '100'], Path(sys.argv[2]), network=True)")
    program = subprocess.Popen([sys.executable, "-c", script, str(PLUGIN / "tools" / "sandbox"), str(project)],
                               env=os.environ | {"NONSLOP_SANDBOX": "docker"})
    for _ in range(300):
        if len(boxes() - before) == 3 or program.poll() is not None:
            break
        time.sleep(0.2)
    made = len(boxes() - before)
    program.send_signal(signal.SIGKILL)
    program.wait()
    for _ in range(100):
        if boxes() <= before:
            break
        time.sleep(0.3)
    check("docker: nothing is left when this program is killed", made == 3 and boxes() <= before, (made, boxes()))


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
    os.chown(project / "there.txt", 1234, 1234)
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
    owners = [(project / name).stat().st_uid for name in (".", "there.txt", "made")]
    check("container: and the owners are as before", owners == [0, 1234, 0], owners)
    (project / "dial.py").write_text(DIAL.replace("s = socket.create_server", "try: s = socket.create_server").replace(
        "print('loopback')\n", "print('loopback')\nexcept OSError: print('no loopback')\n"))
    done = sandbox.run(["python3", "dial.py"], project)
    check("container: no network at all by default", done.out == "no loopback\nclosed\nno vsock\n", done)
    refused = raises(sandbox.SandboxUnavailable, lambda: sandbox.run(["touch", "ran"], project, network=True))
    check("container: a download is refused until the whole network is accepted", "NONSLOP_SANDBOX_OPEN_NETWORK=1" in refused
          and not (project / "ran").exists(), refused)
    os.environ["NONSLOP_SANDBOX_OPEN_NETWORK"] = "1"
    done = sandbox.run(["sh", "-c", "echo $HTTPS_PROXY"], project, network=True)
    del os.environ["NONSLOP_SANDBOX_OPEN_NETWORK"]
    check("container: and is then said in the result", "127.0.0.1" in done.out and "whole network" in done.notes[0], done)
    script = ("import sys; sys.path.insert(0, sys.argv[1]); import sandbox\nfrom pathlib import Path\n"
              "print(sandbox.run(['sh', '-c', 'sleep 1; echo done; cat word'], Path(sys.argv[2])).out)")
    both = []
    for number in ("1", "2"):
        (work / number).mkdir()
        (work / number / "word").write_text(f"word {number}")
        both.append(subprocess.Popen([sys.executable, "-c", script, str(PLUGIN / "tools" / "sandbox"), str(work / number)],
                                     stdout=subprocess.PIPE, text=True))
    said = [program.communicate()[0] for program in both]
    check("container: two programs can use it at the same time", said == ["done\nword 1\n", "done\nword 2\n"], said)
    os.link(work / "secret", project / "planted-link")  # as a command could where the kernel does not forbid it
    sandbox.run(["true"], project)
    check("container: a second name for another file does not make it the box's", (work / "secret").stat().st_uid == 0)
    sandbox.run(["sh", "-c", "echo x > made"], project, discard=True)
    check("container: unless they are thrown away", (project / "made").read_text() == "kept\n")
    (project / "bomb.py").write_text(BOMB)
    usual = dict(sandbox.LIMITS)
    sandbox.LIMITS.update(processes=80)
    done = sandbox.run(["python3", "bomb.py"], project, timeout=60)
    sandbox.LIMITS.update(usual)
    check("container: a process bomb hits the limit", done.out == "stopped\n", done)
    extra_files("container", work)
    host_is_safe("container", work)
    git_is_safe("container", work)
    (sandbox.BOX / "from.txt").write_text("work was /somewhere\n")
    refused = raises(sandbox.SandboxUnavailable, lambda: sandbox.run(["true"], project))
    check("container: a killed run's project is not touched, and its place is named", "/somewhere" in refused
          and project.exists(), refused)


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
    broken = {name: sandbox._probe(name) for name in sandbox.BACKENDS}
    working = [name for name, why in broken.items() if not why]
    for name, why in broken.items():
        if why:
            print(f"SKIP {name}: not one of its checks was run, {why}")
    if "docker" not in working:
        print("SKIP container: not one of its checks was run, they need Docker")
    print(f"tested here: {', '.join(working) or 'NO BACKEND'}")
    check("at least one backend was tested", bool(working), "install Docker or bubblewrap, or allow user namespaces")
    for name in working:
        os.environ["NONSLOP_SANDBOX"] = name
        sandbox.backend.cache_clear()
        confinement(name, work)
        limits(name, work)
        network(name, work)
        extra_files(name, work)
        host_is_safe(name, work)
        git_is_safe(name, work)
        if name != "docker":
            watched_limits(name, work)
    if "docker" in working:
        docker_leaves_nothing(work)
        inside_docker()


if __name__ == "__main__":
    sys.exit(run("sandbox-", in_container if sys.argv[1:] == ["container"] else body, lambda: (passed, failed)))
