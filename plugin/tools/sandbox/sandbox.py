"""Runs a command from an untrusted project in a closed box: `run(cmd, workdir)`.

Inside, the command sees the work directory at /work, the machine's compilers and system libraries read-only, an empty
/tmp and a home directory of its own. It does not see the user's home, environment, sockets or other processes, and it
has no network. With `network=True` it can reach a list of package registries over HTTPS, still nothing else.

Three backends, the first that works is used: Docker, bubblewrap, plain Linux namespaces. NONSLOP_SANDBOX names one to
use instead. When none works, SandboxUnavailable is raised; nothing ever runs unboxed.

A fourth, "container", is never chosen by itself. It is for a program that already runs as root in a throwaway container
where the other three are blocked: the command runs as another user, cannot read this one's memory, environment or
private files, and is killed with everything it started. It shares the container's network.
"""
import functools
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import _enter
import proxy

WORK, HOME = "/work", "/home/sandbox"
PROXY_PORT = 3128
OUTPUT_LIMIT = 1_000_000
GB = 1 << 30
LIMITS = {"memory": int(os.environ.get("NONSLOP_SANDBOX_MEMORY_GB", "4")) * GB, "processes": 1024, "file": 4 * GB,
          "cpus": max(1, (os.cpu_count() or 1) - 1)}
BACKENDS = ("docker", "bwrap", "unshare")
BOX = Path("/nonslop-box")  # the container backend's fixed place: installed packages hold absolute paths
BOX_UID = 61234

# Read-only parts of the machine a build needs. /etc is picked apart because it also holds keys and password hashes.
SYSTEM_PATHS = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/opt", "/nix/store", "/gnu/store")
ETC_PATHS = ("alternatives", "ssl/certs", "ssl/openssl.cnf", "ca-certificates", "pki/tls/certs", "pki/ca-trust",
             "ld.so.cache", "ld.so.conf", "ld.so.conf.d", "localtime", "mime.types", "protocols", "services",
             "os-release", "fonts", "java*", "maven", "gradle", "php", "perl", "python3*", "R")
# Toolchains commonly installed in the home directory. Only these: ~/.cargo, ~/.npm and others also hold tokens.
HOME_TOOLCHAINS = (".cargo/bin", ".rustup", ".nvm/versions", ".volta/bin", ".volta/tools", ".pyenv", ".rbenv", ".rvm",
                   ".asdf/installs", ".asdf/shims", ".local/share/mise/installs", ".local/share/uv/python",
                   ".local/share/uv/tools", ".local/share/pnpm", ".local/bin", ".sdkman/candidates", ".bun/bin",
                   ".deno/bin", ".juliaup", ".dotnet", ".jdks")
CA_VARIABLES = ("SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS", "REQUESTS_CA_BUNDLE", "PIP_CERT", "CURL_CA_BUNDLE",
                "GIT_SSL_CAINFO", "CARGO_HTTP_CAINFO", "NIX_SSL_CERT_FILE", "HEX_CACERTS_PATH", "DENO_CERT")
# First match by marker file wins. `image=` overrides it.
IMAGES = (("Cargo.toml", "rust:1"), ("go.mod", "golang:1"), ("pom.xml", "maven:3-eclipse-temurin-21"),
          ("build.gradle", "gradle:8-jdk21"), ("build.gradle.kts", "gradle:8-jdk21"),
          ("package.json", "node:22"), ("Gemfile", "ruby:3"), ("composer.json", "composer:2"),
          ("mix.exs", "elixir:1"))
DEFAULT_IMAGE = "python:3.13"


class SandboxUnavailable(RuntimeError):
    """No backend works here, or the box could not be closed. The command was not started."""


@dataclass
class Result:
    code: int
    out: str
    err: str
    seconds: float
    timed_out: bool
    backend: str
    refused_hosts: tuple[str, ...] = ()  # hosts a network=True command asked for and did not get


class _Capture(threading.Thread):
    """Reads a stream to its end and keeps the first and last half megabyte, so endless output cannot fill memory."""

    def __init__(self, stream) -> None:
        super().__init__(daemon=True)
        self.stream, self.first, self.last, self.dropped = stream, b"", b"", 0
        self.start()

    def run(self) -> None:
        half = OUTPUT_LIMIT // 2
        while chunk := self.stream.read1(65536):
            room = half - len(self.first)
            self.first += chunk[:room]
            joined = self.last + chunk[room:] if room > 0 else self.last + chunk
            self.last = joined[-half:]
            self.dropped += len(joined) - len(self.last)

    def text(self) -> str:
        self.join(timeout=10)
        if not self.is_alive():  # else a process that got away still holds the pipe, and closing would wait for it
            self.stream.close()
        cut = f"\n[... {self.dropped} bytes left out ...]\n".encode() if self.dropped else b""
        return (self.first + cut + self.last).decode("utf-8", "replace")


_running: dict[int, Callable[[], None] | None] = {}


def stop_all() -> None:
    """Ends every command other threads of this program are running now; their `run` returns as for a killed one."""
    for pid, on_timeout in list(_running.items()):
        if on_timeout:
            on_timeout()
        with suppress(ProcessLookupError):
            os.killpg(pid, signal.SIGKILL)


def _execute(argv: list[str], timeout: float, on_timeout: Callable[[], None] | None = None,
             **popen) -> tuple[int, str, str, float, bool]:
    began = time.monotonic()
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True, **popen)
    _running[proc.pid] = on_timeout
    out, err = _Capture(proc.stdout), _Capture(proc.stderr)
    timed_out = False
    try:
        proc.wait(timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        if proc.returncode is None:  # timed out, or the user pressed Ctrl-C
            if on_timeout:
                on_timeout()
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        del _running[proc.pid]
    code = 124 if timed_out or proc.returncode is None else proc.returncode
    return code, out.text(), err.text(), time.monotonic() - began, timed_out


# ---- what the box contains ----

def _home_toolchains() -> list[Path]:
    home = Path.home()
    return [home / part for part in HOME_TOOLCHAINS if (home / part).exists()]


def _readonly_paths() -> list[str]:
    paths = [Path(p) for p in SYSTEM_PATHS]
    for pattern in ETC_PATHS:
        paths += sorted(Path("/etc").glob(pattern))
    paths += _home_toolchains()
    base = Path(sys.base_prefix)
    if not any(base.is_relative_to(p) for p in paths):
        paths.append(base)
    return [str(p) for p in paths if os.path.lexists(p)]


def _path_variable(readonly: list[str]) -> str:
    seen = [f"{HOME}/.local/bin"]
    for part in [*os.environ.get("PATH", "").split(":"), "/usr/local/bin", "/usr/bin", "/bin"]:
        inside = any(part == p or part.startswith(p + "/") for p in readonly)
        if inside and part not in seen and os.path.isdir(part):
            seen.append(part)
    return ":".join(seen)


def _base_env() -> dict[str, str]:
    """Built from nothing: the caller's environment may hold keys."""
    return {"HOME": HOME, "USER": "sandbox", "LOGNAME": "sandbox", "SHELL": "/bin/sh", "LANG": "C.UTF-8", "TZ": "UTC",
            "TMPDIR": "/tmp", "CI": "1", "NO_COLOR": "1", "TERM": "dumb"}


def _host_env(readonly: list[str]) -> dict[str, str]:
    env = _base_env() | {"PATH": _path_variable(readonly)}
    rustup = Path.home() / ".rustup"
    if rustup.exists():
        env["RUSTUP_HOME"] = str(rustup)
    return env


def _proxy_env(address: str) -> dict[str, str]:
    host, port = address.split(":")
    url = f"http://{address}"
    java = f"-Dhttps.proxyHost={host} -Dhttps.proxyPort={port} -Dhttp.proxyHost={host} -Dhttp.proxyPort={port}"
    return {"HTTPS_PROXY": url, "https_proxy": url, "HTTP_PROXY": url, "http_proxy": url, "ALL_PROXY": url,
            "npm_config_https_proxy": url, "YARN_HTTPS_PROXY": url, "NO_PROXY": "localhost,127.0.0.1,::1",
            "no_proxy": "localhost,127.0.0.1,::1", "JAVA_TOOL_OPTIONS": java}


def _certificates(readonly: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    """The machine's own CA files (an office or cloud proxy may re-sign TLS): (environment, {file in box: text})."""
    env, files = {}, {}
    for name in CA_VARIABLES:
        source = os.environ.get(name)
        if source and os.path.isfile(source):
            env[name] = "/etc/nonslop-ca.crt"
            files["/etc/nonslop-ca.crt"] = Path(source).read_text(encoding="utf-8", errors="replace")
    trust = re.findall(r"-Djavax\.net\.ssl\.trustStore\w*=\S+", os.environ.get("JAVA_TOOL_OPTIONS", ""))
    store = next((t.split("=", 1)[1] for t in trust if ".trustStore=" in t), "")
    real = os.path.realpath(store) if store else ""
    if real and any(real.startswith(os.path.realpath(p) + "/") for p in readonly):
        env["JAVA_TOOL_OPTIONS"] = " ".join(trust)
    return env, files


def _etc_files() -> dict[str, str]:
    return {"/etc/passwd": f"root:x:0:0:root:/:/bin/sh\nsandbox:x:1000:1000:sandbox:{HOME}:/bin/sh\n",
            "/etc/group": "root:x:0:\nsandbox:x:1000:\n",
            "/etc/hosts": "127.0.0.1 localhost sandbox\n::1 localhost\n",
            "/etc/nsswitch.conf": "passwd: files\ngroup: files\nhosts: files dns\n",
            "/etc/resolv.conf": "", "/etc/machine-id": "0" * 32 + "\n"}


# ---- directories ----

def remove_tree(path: Path) -> None:
    """Deletes a tree an untrusted command wrote, including directories it made unreadable."""
    def unlock(_function, name, _error) -> None:
        parent = os.path.dirname(name)
        os.chmod(parent, 0o700, follow_symlinks=True)
        if os.path.isdir(name) and not os.path.islink(name):
            os.chmod(name, 0o700)
            shutil.rmtree(name, ignore_errors=True)
        else:
            os.unlink(name)
    if path.exists():
        # onexc is new in 3.12; onerror has the same first two arguments.
        shutil.rmtree(path, onerror=unlock)


def copy_tree(source: Path, target: Path) -> None:
    """Copies a tree as it is, sharing blocks where the filesystem can."""
    target.mkdir(parents=True, exist_ok=True)
    flags = ["-a", "--reflink=auto"] if sys.platform == "linux" else ["-a"]
    done = subprocess.run(["cp", *flags, f"{source}/.", str(target)], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise OSError(f"cannot copy {source}: {done.stderr.strip()[-500:]}")


def _place(files: dict[str, str], root: Path, original: Path) -> None:
    """Writes `files` below `root`, a tree a stranger may have filled with links to elsewhere. A file that replaces one
    of `original` can be executed as that one could."""
    for name, text in files.items():
        parts = Path(name).parts
        if not parts or Path(name).is_absolute() or ".." in parts:
            raise ValueError(f"{name!r} is not a path inside the work directory")
        folder = root
        for part in parts[:-1]:
            folder /= part
            if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
                raise ValueError(f"{name!r} goes through {part!r}, which is not a directory")
            folder.mkdir(exist_ok=True)
        target = folder / parts[-1]
        if target.is_symlink():
            target.unlink()
        target.write_text(text, encoding="utf-8", newline="")
        if (original / name).is_file():
            target.chmod((original / name).stat().st_mode & 0o777)


def _copied(pairs: list[tuple[Path, str]], scratch: Path) -> list[tuple[Path, str]]:
    copies = []
    for number, (source, target) in enumerate(pairs):
        copy_tree(source, scratch / f"copy{number}")
        copies.append((scratch / f"copy{number}", target))
    return copies


# ---- plain namespaces ----

@contextmanager
def _cgroups() -> Iterator[list[str]]:
    """Memory and process limits over the whole box, where this user may set them (root). Others get per-process limits."""
    root, made = Path("/sys/fs/cgroup"), []
    name = f"nonslop-{uuid.uuid4().hex[:12]}"
    if (root / "cgroup.controllers").exists():
        wanted = [(root / name, {"memory.max": LIMITS["memory"], "pids.max": LIMITS["processes"],
                                 "cpu.max": f"{LIMITS['cpus'] * 100_000} 100000"})]
    else:
        wanted = [(root / "memory" / name, {"memory.limit_in_bytes": LIMITS["memory"]}),
                  (root / "pids" / name, {"pids.max": LIMITS["processes"]}),
                  (root / "cpu" / name, {"cpu.cfs_quota_us": LIMITS["cpus"] * 100_000})]
    for path, values in wanted:
        try:
            path.mkdir()
        except OSError:
            continue  # not ours to set
        made.append(path)
        for key, value in values.items():
            with suppress(OSError):  # a controller this machine does not hand out
                (path / key).write_text(str(value))
    try:
        yield [str(p) for p in made]
    finally:
        for path in made:
            for _ in range(20):  # the kernel frees the group shortly after its last process
                try:
                    path.rmdir()
                    break
                except OSError:
                    time.sleep(0.05)


def _run_unshare(cmd: list[str], pairs: list[tuple[Path, str]], env: dict[str, str], timeout: float,
                 scratch: Path, socket_path: Path | None, discard: bool,
                 files: dict[str, str] | None = None) -> tuple[int, str, str, float, bool]:
    readonly = _readonly_paths()
    ca_env, ca_files = _certificates(readonly)
    writable = []
    for number, (source, target) in enumerate(pairs):
        item = {"source": str(source), "target": target}
        if discard:
            upper = scratch / f"upper{number}"
            (upper / "up").mkdir(parents=True)
            (upper / "work").mkdir()
            item["upper"] = str(upper)
            if target == WORK:
                _place(files or {}, upper / "up", source)
        writable.append(item)
    root = scratch / "root"
    root.mkdir()
    full_env = _host_env(readonly) | ca_env
    if socket_path:
        java = full_env.get("JAVA_TOOL_OPTIONS", "")
        full_env |= _proxy_env(f"127.0.0.1:{PROXY_PORT}")
        full_env["JAVA_TOOL_OPTIONS"] += f" {java}"
    spec = {"cmd": cmd, "cwd": WORK, "env": full_env | env, "root": str(root), "readonly": readonly,
            "files": _etc_files() | ca_files, "writable": writable, "tmp_size": "2g", "limits": LIMITS,
            "proxy_socket": str(socket_path) if socket_path else None, "proxy_port": PROXY_PORT}
    with _cgroups() as groups:
        spec["cgroups"] = groups
        spec_file = scratch / "spec.json"
        spec_file.write_text(json.dumps(spec))
        fd = os.open(spec_file, os.O_RDONLY)
        reader, status = os.pipe()
        try:
            result = _execute([sys.executable, "-I", "-S", str(HERE / "_enter.py"), str(fd), str(status)], timeout,
                              pass_fds=(fd, status), env={})
        finally:
            os.close(fd)
            os.close(status)
            with os.fdopen(reader, "rb") as f:
                said = f.read().decode("utf-8", "replace")
    if said != "ok" and not result[4]:
        raise SandboxUnavailable(f"the namespace sandbox could not be closed: {said or result[2].strip()[-300:]}")
    return result


# ---- bubblewrap ----

def _run_bwrap(cmd: list[str], pairs: list[tuple[Path, str]], env: dict[str, str], timeout: float,
               scratch: Path, socket_path: Path | None) -> tuple[int, str, str, float, bool]:
    readonly = _readonly_paths()
    ca_env, ca_files = _certificates(readonly)
    full_env = _host_env(readonly) | ca_env
    argv = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv", "--uid", "1000",
            "--gid", "1000", "--hostname", "sandbox", "--proc", "/proc", "--dev", "/dev",
            "--tmpfs", "/tmp", "--tmpfs", "/run", "--tmpfs", "/var/tmp"]
    for path in readonly:
        argv += ["--symlink", os.readlink(path), path] if os.path.islink(path) else ["--ro-bind", path, path]
    etc = scratch / "etc"
    etc.mkdir()
    for path, text in (_etc_files() | ca_files).items():
        (etc / Path(path).name).write_text(text)
        argv += ["--ro-bind", str(etc / Path(path).name), path]
    for source, target in pairs:
        argv += ["--bind", str(source), target]
    if os.getuid() == 0:
        # Host root stays root for these files whatever the namespace says, and bubblewrap leaves them writable then.
        for path in ("/proc/sys", "/proc/sysrq-trigger", "/proc/irq", "/proc/bus"):
            argv += ["--ro-bind-try", path, path]
    if socket_path:
        java = full_env.get("JAVA_TOOL_OPTIONS", "")
        full_env |= _proxy_env(f"127.0.0.1:{PROXY_PORT}")
        full_env["JAVA_TOOL_OPTIONS"] += f" {java}"
        argv += ["--ro-bind", str(socket_path), "/run/nonslop.sock"]
    tail = [os.path.realpath(sys.executable), "-I", "-S", "/run/enter.py", "inside", json.dumps(LIMITS),
            str(PROXY_PORT) if socket_path else "-", "--", *cmd]
    argv += ["--ro-bind", str(HERE / "_enter.py"), "/run/enter.py"]
    for name, value in (full_env | env).items():
        argv += ["--setenv", name, value]
    with tempfile.TemporaryFile(dir=scratch) as seccomp, _cgroups() as groups:
        seccomp.write(_enter.seccomp_filter(os.uname().machine))
        seccomp.seek(0)
        argv += ["--seccomp", str(seccomp.fileno()), "--chdir", WORK, "--", *tail]
        join = "".join(f"echo $$ > {group}/cgroup.procs; " for group in groups)
        result = _execute(["/bin/sh", "-c", f'{join}exec "$@"', "sh", *argv], timeout, pass_fds=(seccomp.fileno(),),
                          env={"PATH": os.environ.get("PATH", "")})
    if result[0] == 1 and result[2].startswith("bwrap: "):
        raise SandboxUnavailable(f"bubblewrap could not close the sandbox: {result[2].strip()[-300:]}")
    return result


# ---- Docker ----

def image_for(workdir: Path) -> str:
    chosen = os.environ.get("NONSLOP_SANDBOX_IMAGE")
    if chosen:
        return chosen
    return next((image for marker, image in IMAGES if (workdir / marker).is_file()), DEFAULT_IMAGE)


def _docker(*args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, check=False)


def _mount(source: Path, target: str, *flags: str) -> list[str]:
    path = str(source).replace('"', '""')  # the option is one line of CSV, and a path may hold commas
    return ["--mount", ",".join(["type=bind", f'"source={path}"', f"target={target}", *flags])]


def _have_image(image: str) -> None:
    if _docker("image", "inspect", image).returncode != 0:
        pulled = _docker("pull", "--quiet", image, timeout=1800)
        if pulled.returncode != 0:
            raise SandboxUnavailable(f"cannot get the container image {image}: {pulled.stderr.strip()[-300:]}")


@functools.cache
def _docker_user() -> list[str]:
    rootless = "rootless" in _docker("info", "--format", "{{.SecurityOptions}}").stdout
    if rootless or sys.platform != "linux":
        return []  # the container's root is already this user
    return ["--user", f"{os.getuid()}:{os.getgid()}"]


@contextmanager
def _docker_network(hosts: tuple[str, ...]) -> Iterator[tuple[str, dict[str, str], Callable[[], set[str]]]]:
    """An internal network whose only other member is the download proxy, which also stands on the open network."""
    name = f"nonslop-{uuid.uuid4().hex[:12]}"
    _have_image("python:3.13-alpine")
    try:
        steps = [("network", "create", "--internal", name),
                 ("create", "--name", name, "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                  "--read-only", "--memory", "256m", *_mount(HERE, "/nonslop", "readonly"),
                  *_upstream_flags(), "python:3.13-alpine", "python3", "-I", "-B", "/nonslop/proxy.py", str(PROXY_PORT),
                  ",".join(hosts)),
                 ("network", "connect", "--alias", "nonslop-proxy", name, name),
                 ("start", name)]
        for step in steps:
            done = _docker(*step)
            if done.returncode != 0:
                raise SandboxUnavailable(f"cannot start the download proxy: {done.stderr.strip()[-300:]}")
        yield name, _proxy_env(f"nonslop-proxy:{PROXY_PORT}"), lambda: set(_docker("logs", name).stdout.split())
    finally:
        _docker("rm", "--force", name)
        _docker("network", "rm", name)


def _upstream_flags() -> list[str]:
    """The machine's own proxy, reached from a container. One that listens on loopback only cannot be."""
    upstream = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if not upstream:
        return []
    upstream = re.sub(r"//(127\.0\.0\.1|localhost)\b", "//host.docker.internal", upstream)
    return ["-e", f"HTTPS_PROXY={upstream}", "-e", f"NO_PROXY={os.environ.get('NO_PROXY', '')}",
            "--add-host", "host.docker.internal:host-gateway"]


def _run_docker(cmd: list[str], pairs: list[tuple[Path, str]], env: dict[str, str], timeout: float, scratch: Path,
                image: str, network: str | None, network_env: dict[str, str]) -> tuple[int, str, str, float, bool]:
    _have_image(image)
    name = f"nonslop-{uuid.uuid4().hex[:12]}"
    argv = ["docker", "run", "--rm", "--init", "--name", name, "--network", network or "none", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--pids-limit", str(LIMITS["processes"]),
            "--cpus", str(LIMITS["cpus"]), "--cpu-shares", "512",
            "--memory", str(LIMITS["memory"]), "--memory-swap", str(LIMITS["memory"]), "--read-only",
            "--tmpfs", "/tmp:exec,mode=1777,size=2g", "--tmpfs", "/var/tmp:exec,mode=1777,size=512m",
            "--shm-size", "512m", "--ulimit", "core=0", "--ulimit", f"fsize={LIMITS['file']}",
            "--hostname", "sandbox", "--entrypoint", "", *_docker_user(), "--workdir", WORK]
    for source, target in pairs:
        argv += _mount(source, target)
    ca_env, ca_files = _certificates([])
    for path, text in ca_files.items():
        kept = scratch / Path(path).name
        kept.write_text(text)
        argv += _mount(kept, path, "readonly")
    # PATH and toolchain homes stay the image's own.
    for key, value in (_base_env() | ca_env | network_env | env).items():
        argv += ["--env", f"{key}={value}"]
    result = _execute([*argv, image, *cmd], timeout, on_timeout=lambda: _docker("kill", name) and None)
    if result[0] == 125:
        raise SandboxUnavailable(f"Docker could not start the sandbox: {result[2].strip()[-300:]}")
    return result


# ---- inside a container already ----

_box_lock = threading.Lock()


def _own(tree: Path) -> None:
    """Hands a tree to the box's user. One it already owns is left alone: its files came out of the box."""
    if tree.lstat().st_uid != BOX_UID:
        for folder, _, names in os.walk(tree):
            for path in [folder, *(os.path.join(folder, name) for name in names)]:
                os.lchown(path, BOX_UID, BOX_UID)


def _sweep() -> None:
    """Ends what the box's user still runs and removes what it left in the shared temporary directories."""
    subprocess.run([sys.executable, "-I", "-S", str(HERE / "_enter.py"), "sweep", str(BOX_UID)], check=False)
    for entry in Path("/proc").glob("[0-9]*"):
        with suppress(OSError):  # gone, or another program's child
            if entry.stat().st_uid == BOX_UID:
                os.waitpid(int(entry.name), 0)
    for shared in ("/tmp", "/var/tmp", "/dev/shm"):
        for path in Path(shared).iterdir():
            if path.lstat().st_uid != BOX_UID:
                continue
            if path.is_dir() and not path.is_symlink():
                remove_tree(path)
            else:
                path.unlink()


def _run_container(cmd: list[str], pairs: list[tuple[Path, str]], env: dict[str, str], timeout: float,
                   proxy_port: int | None) -> tuple[int, str, str, float, bool]:
    places = {WORK: BOX / "work", HOME: BOX / "home"}
    full_env = _base_env() | {name: os.environ[name] for name in CA_VARIABLES if name in os.environ}
    full_env |= {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": str(places[HOME]),
                 "TMPDIR": str(BOX / "tmp")}
    if proxy_port:
        full_env |= _proxy_env(f"127.0.0.1:{proxy_port}")
    _enter.adopt_orphans()
    with _box_lock:
        moved = []
        try:
            BOX.mkdir(mode=0o755, exist_ok=True)
            (BOX / "tmp").mkdir(mode=0o700)
            os.chown(BOX / "tmp", BOX_UID, BOX_UID)
            for source, target in pairs:
                shutil.move(source, places[target])
                moved.append((source, places[target]))
                _own(places[target])
            result = _execute([sys.executable, "-I", "-S", str(HERE / "_enter.py"), "container", json.dumps(LIMITS),
                               str(BOX_UID), "--", *cmd], timeout, cwd=places[WORK], env=full_env | env)
        except OSError as e:
            raise SandboxUnavailable(f"the container sandbox could not be set up: {e}") from None
        finally:
            _sweep()
            for source, place in moved:
                shutil.move(place, source)
            remove_tree(BOX / "tmp")
    if result[0] == 125 and result[2].startswith("container sandbox: "):
        raise SandboxUnavailable(result[2].strip())
    return result


# ---- choosing and running ----

def _probe(name: str) -> str:
    """Empty when the backend works here, else why not."""
    if name == "container" and (os.getuid() != 0 or not (Path("/.dockerenv").exists()
                                                         or Path("/run/.containerenv").exists())):
        return "this program is not running as root in a container"
    if name == "docker":
        if not shutil.which("docker"):
            return "docker is not installed"
        try:
            done = _docker("version", "--format", "{{.Server.Os}}", timeout=10)
        except subprocess.TimeoutExpired:
            return "docker does not answer"
        if done.returncode != 0:
            return "the docker service is not running"
        return "" if done.stdout.strip() == "linux" else "docker runs Windows containers"
    if sys.platform != "linux":
        return f"{name} needs Linux"
    if name == "bwrap" and not shutil.which("bwrap"):
        return "bubblewrap is not installed"
    try:
        with tempfile.TemporaryDirectory(prefix="nonslop-probe-", ignore_cleanup_errors=True) as folder:
            done = _dispatch(name, ["/bin/sh", "-c", "echo closed"], Path(folder), None, 30, False, {}, None, False, (), {})
    except (SandboxUnavailable, OSError, KeyError) as e:
        return str(e)
    return "" if done.out == "closed\n" else f"{name} failed: {done.err.strip()[-200:]}"


@functools.cache
def backend() -> str:
    """The backend `run` uses here. Raises SandboxUnavailable, with what to install, when there is none."""
    forced = os.environ.get("NONSLOP_SANDBOX")
    if forced and forced not in (*BACKENDS, "container"):
        raise SandboxUnavailable(f"NONSLOP_SANDBOX={forced!r} is not one of {', '.join(BACKENDS)}, container")
    reasons = []
    for name in [forced] if forced else BACKENDS:
        why = _probe(name)
        if not why:
            return name
        reasons.append(f"{name}: {why}")
    raise SandboxUnavailable("no sandbox works on this machine, so nothing was run. Install and start Docker, or on "
                             f"Linux install bubblewrap. ({'; '.join(reasons)})")


@contextmanager
def _served(listener: socket.socket, hosts: tuple[str, ...]) -> Iterator[proxy.Proxy]:
    with listener:
        gate = proxy.Proxy(listener, hosts)
        gate.start()
        yield gate


def _dispatch(name: str, cmd: list[str], workdir: Path, image: str | None, timeout: float, network: bool,
              env: dict[str, str], home: Path | None, discard: bool, hosts: tuple[str, ...],
              files: dict[str, str]) -> Result:
    refused: set[str] = set()
    with tempfile.TemporaryDirectory(prefix="nonslop-box-", ignore_cleanup_errors=True) as folder:
        scratch = Path(folder)
        if home is None:
            home = scratch / "home"
            home.mkdir()
        pairs = [(workdir, WORK), (home, HOME)]
        try:
            overlay = discard and name == "unshare" and _overlay_works()
            if discard and not overlay:
                pairs = _copied(pairs, scratch)
                _place(files, pairs[0][0], workdir)
            if name == "docker":
                chosen = image or image_for(workdir)
                if network:
                    with _docker_network(hosts) as (net, net_env, asked):
                        done = _run_docker(cmd, pairs, env, timeout, scratch, chosen, net, net_env)
                        refused = asked()
                else:
                    done = _run_docker(cmd, pairs, env, timeout, scratch, chosen, None, {})
            elif name == "container":
                if network:
                    with _served(socket.create_server(("127.0.0.1", 0)), hosts) as gate:
                        done = _run_container(cmd, pairs, env, timeout, gate.listener.getsockname()[1])
                    refused = gate.refused
                else:
                    done = _run_container(cmd, pairs, env, timeout, None)
            else:
                runner = (functools.partial(_run_unshare, discard=overlay, files=files) if name == "unshare"
                          else _run_bwrap)
                if network:
                    listener = socket.socket(socket.AF_UNIX)
                    listener.bind(str(scratch / "proxy.sock"))
                    listener.listen(128)
                    with _served(listener, hosts) as gate:
                        done = runner(cmd, pairs, env, timeout, scratch, scratch / "proxy.sock")
                    refused = gate.refused
                else:
                    done = runner(cmd, pairs, env, timeout, scratch, None)
        finally:
            remove_tree(scratch)
            scratch.mkdir(exist_ok=True)  # TemporaryDirectory expects to remove it
    return Result(*done, name, tuple(sorted(refused)))


@functools.cache
def _overlay_works() -> bool:
    """Whether a throwaway layer can be laid over a directory here. Not when /tmp is itself such a layer."""
    with tempfile.TemporaryDirectory(prefix="nonslop-probe-", ignore_cleanup_errors=True) as folder:
        base = Path(folder)
        for part in ("work", "home", "box"):
            (base / part).mkdir()
        try:
            done = _run_unshare(["/bin/sh", "-c", "echo x > made"], [(base / "work", WORK), (base / "home", HOME)], {},
                                30, base / "box", None, True)
        except (SandboxUnavailable, OSError):
            return False
        finally:
            remove_tree(base / "box")
        return done[0] == 0 and not (base / "work" / "made").exists()


def run(cmd: list[str], workdir: Path, *, image: str | None = None, timeout: float = 300, network: bool = False,
        env: dict[str, str] | None = None, home: Path | None = None, discard: bool = False,
        allow_hosts: tuple[str, ...] = (), files: dict[str, str] | None = None) -> Result:
    """Runs `cmd` with `workdir` as /work, its current directory. Raises SandboxUnavailable rather than run unboxed.

    image       container image (Docker only); default by the project's marker file, or NONSLOP_SANDBOX_IMAGE
    network     reach package registries (proxy.REGISTRIES plus `allow_hosts`) over HTTPS; loopback always works
    env         added to a clean environment; the caller's own variables are never passed on
    home        a directory kept as the home directory between runs, for caches; default an empty throwaway one
    discard     throw away every change the command makes to `workdir` and `home`
    files       {relative path: text} to add to or replace in the work directory; only with `discard`

    A command that is not found gives code 127, as in a shell; one stopped at `timeout` gives 124 and timed_out.
    """
    workdir = Path(workdir).resolve(strict=True)
    if not cmd or not all(isinstance(part, str) and "\0" not in part for part in cmd):
        raise ValueError("cmd must be a list of strings without NUL characters")
    if workdir == Path("/") or Path.home().resolve().is_relative_to(workdir):
        raise ValueError(f"{workdir} holds the home directory; give the project's own directory")
    if files and not discard:
        raise ValueError("files would stay in the work directory; give discard=True")
    return _dispatch(backend(), list(cmd), workdir, image, timeout, network, dict(env or {}),
                     Path(home).resolve(strict=True) if home else None, discard,
                     proxy.REGISTRIES + tuple(allow_hosts), files or {})
