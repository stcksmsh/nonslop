"""Runs a command from an untrusted project in a closed box: `run(cmd, workdir)`.

Inside, the command sees the work directory at /work, the machine's compilers and system libraries read-only, an empty
/tmp and a home directory of its own. Of the user's home it sees only the toolchains listed in HOME_TOOLCHAINS, and
nothing in any of these places that other users of the machine may not read. It does not see the environment, sockets or
other processes, and it has no network. With `network=True` it can reach a list of package registries over HTTPS, still
nothing else.

The memory and process limits hold for everything the command starts together. Where the kernel's control groups are
not this user's to set, the box's first process checks both ten times a second instead and ends the box; `Result.notes`
says so, and names a limit that does not hold at all.

A project's `.git` is read-only unless the caller asks for `writable_git=True`, because git on the host runs programs
that the files in it name. No setuid or setgid file is left behind.

Three backends, the first that works is used: Docker, bubblewrap, plain Linux namespaces. NONSLOP_SANDBOX names one to
use instead. When none works, SandboxUnavailable is raised; nothing ever runs unboxed.

A fourth, "container", is never chosen by itself. It is for a program that already runs as root in a throwaway container
where the other three are blocked: the command runs as another user, cannot read this one's memory, environment or
private files, and is killed with everything it started. Without network it can open no sockets but unix ones, so not
even loopback works. It cannot be held to a list of hosts there, so `network=True` is refused unless
NONSLOP_SANDBOX_OPEN_NETWORK=1 says that the container's whole network may be used. One command runs at a time.
"""
import fcntl
import functools
import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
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
CGROUPS = Path("/sys/fs/cgroup")
BOX = Path("/nonslop-box")  # the container backend's fixed place: installed packages hold absolute paths
BOX_UID = 61234

# Read-only parts of the machine a build needs. /etc is picked apart because it also holds keys and password hashes.
SYSTEM_PATHS = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/opt", "/nix/store", "/gnu/store")
ETC_PATHS = ("alternatives", "ssl/certs", "ssl/openssl.cnf", "ca-certificates", "pki/tls/certs", "pki/ca-trust",
             "ld.so.cache", "ld.so.conf", "ld.so.conf.d", "localtime", "mime.types", "protocols", "services",
             "os-release", "fonts", "java*", "maven/m2.conf", "maven/logging", "php", "perl", "python3*", "R")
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
    notes: tuple[str, ...] = ()  # which promises hold only in part on this machine, and what was undone after the run


@dataclass
class _Job:
    """One run, as the backends get it."""
    cmd: list[str]
    pairs: list[tuple[Path, str]]  # (directory here, its place in the box)
    env: dict[str, str]
    timeout: float
    scratch: Path
    locked: list[Path] = field(default_factory=list)  # what git reads below pairs[0], to be shown read-only
    guard_git: bool = False  # nothing named .git may come out of the run that did not go in
    notes: list[str] = field(default_factory=list)
    disarmed: list[str] = field(default_factory=list)

    def locked_pairs(self) -> list[tuple[str, str]]:
        work = self.pairs[0][0]
        return [(str(path), f"{WORK}/{path.relative_to(work)}") for path in self.locked]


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
             afterwards: Callable[[], None] = lambda: None, **popen) -> tuple[int, str, str, float, bool]:
    """`afterwards` ends what may still hold the output open; the output is read to its end after that."""
    began = time.monotonic()
    # An ended pipe, not /dev/null: that would hand the box an open file of the machine's own device.
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True, **popen)
    proc.stdin.close()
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
        afterwards()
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


@functools.cache
def _private(paths: tuple[str, ...]) -> list[str]:
    """What other users of the machine may not read in `paths`: the box runs as this user, who may be root."""
    # A toolchain whose own directory is closed belongs to a user who closes everything, so it says nothing.
    open_ones = [path for path in paths if os.path.exists(path) and os.stat(path).st_mode & 0o004]
    done = subprocess.run(["find", *open_ones, "-type", "d", "!", "-perm", "-005", "-prune", "-print0", "-o",
                           "-type", "f", "!", "-perm", "-004", "-print0"], capture_output=True, check=False)
    return [os.fsdecode(path) for path in done.stdout.split(b"\0") if path]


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


# ---- the project's .git, and what a run leaves ----

def _git_places(workdir: Path) -> list[Path]:
    """Every .git below `workdir`, and the directories in it that a .git file or link leads to."""
    found = []
    for folder, folders, files in os.walk(workdir):
        for name in [*folders, *files]:
            if name.lower() == ".git":
                found.append(Path(folder) / name)
        folders[:] = [name for name in folders if name.lower() != ".git"]
    for path in list(found):
        real = path.resolve()
        if real.is_file():
            real = _named_in(real, "gitdir: ")
        for place in (real, _named_in(real / "commondir", "")):
            if place.is_relative_to(workdir) and place != workdir and place not in found and place.exists():
                found.append(place)
    return found


def _named_in(file: Path, prefix: str) -> Path:
    try:
        text = file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return file  # an ordinary .git directory has no commondir
    return (file.parent / text.removeprefix(prefix)).resolve() if "\0" not in text else file


def _identity(path: Path) -> tuple[int, int]:
    there = path.lstat()
    return there.st_dev, there.st_ino


def _everything(tree: Path) -> Iterator[tuple[str, os.stat_result]]:
    """All of a tree a stranger may have written, top included, with directories it closed opened again."""
    yield str(tree), tree.lstat()
    waiting = [str(tree)]
    while waiting:
        folder = waiting.pop()
        if os.lstat(folder).st_mode & 0o700 != 0o700:
            os.chmod(folder, 0o700)
        with os.scandir(folder) as entries:
            found = [(entry.path, entry.stat(follow_symlinks=False)) for entry in entries]
        for path, there in found:
            yield path, there
            if stat.S_ISDIR(there.st_mode) and os.path.lexists(path):
                waiting.append(path)


def _delete(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        remove_tree(path)
    else:
        path.unlink()


def _strip_setid(tree: Path) -> None:
    """Takes setuid and setgid off every file: a run writes as this user, and either would lend that user's rights."""
    for name, there in _everything(tree):
        if stat.S_ISREG(there.st_mode) and there.st_mode & 0o6000:
            os.chmod(name, there.st_mode & 0o1777)


def _disarm(path: Path) -> None:
    """Gives a .git a name that git does not look for. Renamed, not deleted: it may hold somebody's work."""
    path.rename(path.with_name(f"{path.name}.made-in-sandbox-{uuid.uuid4().hex[:6]}"))


def _disarm_new(tree: Path, known: Callable[[Path, os.stat_result], bool]) -> list[str]:
    """Disarms every .git in `tree` that is not known. Returns their paths."""
    new = [Path(name) for name, there in _everything(tree)
           if os.path.basename(name).lower() == ".git" and not known(Path(name), there)]
    for path in reversed(new):  # one inside another first
        _disarm(path)
    return [os.path.relpath(path, tree) for path in new]


# ---- plain namespaces ----

@contextmanager
def _cgroups(notes: list[str]) -> Iterator[tuple[list[str], list[str]]]:
    """([groups to join], [limits the box has to watch itself]). Groups hold a limit over the whole box, but usually
    only root may make them."""
    root, made, held = CGROUPS, [], set()
    name = f"nonslop-{uuid.uuid4().hex[:12]}"
    memory, processes, cpu = str(LIMITS["memory"]), str(LIMITS["processes"]), LIMITS["cpus"] * 100_000
    if (root / "cgroup.controllers").exists():
        wanted = [(root / name, {"memory": ("memory.max", memory), "processes": ("pids.max", processes),
                                 "cpu": ("cpu.max", f"{cpu} 100000"), "swap": ("memory.swap.max", "0")})]
    else:
        wanted = [(root / "memory" / name, {"memory": ("memory.limit_in_bytes", memory),
                                            "swap": ("memory.memsw.limit_in_bytes", memory)}),
                  (root / "pids" / name, {"processes": ("pids.max", processes)}),
                  (root / "cpu" / name, {"cpu": ("cpu.cfs_quota_us", str(cpu))})]
    for path, values in wanted:
        with suppress(OSError):  # not ours to make
            path.mkdir()
            made.append(path)
            for limit, (key, value) in values.items():
                with suppress(OSError):  # a controller this machine does not hand out
                    (path / key).write_text(value)
                    held.add(limit)
    watch = [limit for limit in ("memory", "processes") if limit not in held]
    if watch:
        notes.append(f"no control group could be made for the {' and '.join(watch)} limit, so it is checked ten times "
                     "a second and can be passed for a moment")
    if "cpu" not in held:
        notes.append("the CPU limit does not hold here; the box only runs at a lower priority")
    try:
        yield [str(p) for p in made], watch
    finally:
        for path in made:
            for _ in range(20):  # the kernel frees the group shortly after its last process
                try:
                    path.rmdir()
                    break
                except OSError:
                    time.sleep(0.05)


def _boxed(argv: Callable[[int], list[str]], job: _Job, what: str, **popen) -> tuple[int, str, str, float, bool]:
    """Runs a box that says "ok" on a pipe of its own once it is closed. Nothing the command prints counts as that."""
    reader, status = os.pipe()
    keep = popen.pop("pass_fds", ())
    try:
        result = _execute(argv(status), job.timeout, pass_fds=(*keep, status), **popen)
    finally:
        os.close(status)
        with os.fdopen(reader, "rb") as f:
            os.set_blocking(reader, False)  # a process that got away may hold the other end
            said = (f.read() or b"").decode("utf-8", "replace")
    if said != "ok" and not result[4]:
        raise SandboxUnavailable(f"{what} could not be closed: {said or result[2].strip()[-300:] or 'no reason given'}")
    return result


def _run_unshare(job: _Job, socket_path: Path | None, discard: bool,
                 files: dict[str, str] | None = None) -> tuple[int, str, str, float, bool]:
    readonly = _readonly_paths()
    ca_env, ca_files = _certificates(readonly)
    writable = []
    for number, (source, target) in enumerate(job.pairs):
        item = {"source": str(source), "target": target}
        if discard:
            upper = job.scratch / f"upper{number}"
            (upper / "up").mkdir(parents=True)
            (upper / "work").mkdir()
            item["upper"] = str(upper)
            if target == WORK:
                _place(files or {}, upper / "up", source)
        writable.append(item)
    root = job.scratch / "root"
    root.mkdir()
    full_env = _host_env(readonly) | ca_env
    if socket_path:
        java = full_env.get("JAVA_TOOL_OPTIONS", "")
        full_env |= _proxy_env(f"127.0.0.1:{PROXY_PORT}")
        full_env["JAVA_TOOL_OPTIONS"] += f" {java}"
    spec = {"cmd": job.cmd, "cwd": WORK, "env": full_env | job.env, "root": str(root), "readonly": readonly,
            "hidden": _private(tuple(readonly)), "locked": job.locked_pairs(),
            "files": _etc_files() | ca_files, "writable": writable, "tmp_size": "2g", "limits": LIMITS,
            "proxy_socket": str(socket_path) if socket_path else None, "proxy_port": PROXY_PORT}
    with _cgroups(job.notes) as (groups, watch):
        spec |= {"cgroups": groups, "watch": watch}
        spec_file = job.scratch / "spec.json"
        spec_file.write_text(json.dumps(spec))
        fd = os.open(spec_file, os.O_RDONLY)
        try:
            return _boxed(lambda status: [sys.executable, "-I", "-S", str(HERE / "_enter.py"), str(fd), str(status)],
                          job, "the namespace sandbox", pass_fds=(fd,), env={})
        finally:
            os.close(fd)


# ---- bubblewrap ----

@functools.cache
def _bwrap_sizes() -> bool:
    """--size came with 0.7.0. Without it a memory filesystem still counts towards the memory limit."""
    said = subprocess.run(["bwrap", "--version"], capture_output=True, text=True, check=False).stdout
    return tuple(map(int, re.findall(r"\d+", said)[:2])) >= (0, 7)


def _run_bwrap(job: _Job, socket_path: Path | None) -> tuple[int, str, str, float, bool]:
    readonly = _readonly_paths()
    ca_env, ca_files = _certificates(readonly)
    full_env = _host_env(readonly) | ca_env
    argv = ["bwrap", "--unshare-all", "--as-pid-1", "--die-with-parent", "--new-session", "--clearenv", "--uid", "1000",
            "--gid", "1000", "--hostname", "sandbox", "--proc", "/proc", "--remount-ro", "/proc", "--dev", "/dev"]
    if os.getuid() == 0:
        # Bubblewrap shows the machine's own device nodes, whose owner root's box is, and cannot make them read-only.
        (job.scratch / "dev").mkdir()
        for name in ("null", "zero", "full", "random", "urandom", "tty"):
            node = job.scratch / "dev" / name
            os.mknod(node, stat.S_IFCHR, os.stat(f"/dev/{name}").st_rdev)
            node.chmod(0o666)
            argv += ["--dev-bind", str(node), f"/dev/{name}"]
    for path, megabytes in (("/tmp", 2048), ("/run", 16), ("/var/tmp", 512), ("/dev/shm", 512)):
        argv += [*(["--size", str(megabytes << 20)] if _bwrap_sizes() else []), "--tmpfs", path]
    for path in readonly:
        argv += ["--symlink", os.readlink(path), path] if os.path.islink(path) else ["--ro-bind", path, path]
    empty = job.scratch / "empty"
    empty.touch()
    for path in _private(tuple(readonly)):
        argv += ["--tmpfs", path, "--remount-ro", path] if os.path.isdir(path) else ["--ro-bind", str(empty), path]
    etc = job.scratch / "etc"
    etc.mkdir()
    for path, text in (_etc_files() | ca_files).items():
        (etc / Path(path).name).write_text(text)
        argv += ["--ro-bind", str(etc / Path(path).name), path]
    for source, target in job.pairs:
        argv += ["--bind", str(source), target]
    for source, target in job.locked_pairs():
        argv += ["--ro-bind", source, target]
    if socket_path:
        java = full_env.get("JAVA_TOOL_OPTIONS", "")
        full_env |= _proxy_env(f"127.0.0.1:{PROXY_PORT}")
        full_env["JAVA_TOOL_OPTIONS"] += f" {java}"
        argv += ["--ro-bind", str(socket_path), "/run/nonslop.sock"]
    argv += ["--ro-bind", str(HERE / "_enter.py"), "/run/enter.py", "--remount-ro", "/dev", "--remount-ro", "/"]
    for name, value in (full_env | job.env).items():
        argv += ["--setenv", name, value]
    with tempfile.TemporaryFile(dir=job.scratch) as seccomp, _cgroups(job.notes) as (groups, watch):
        seccomp.write(_enter.seccomp_filter(os.uname().machine, hidden_memory="memory" not in watch))
        seccomp.seek(0)
        settings = {"limits": LIMITS, "watch": watch, "port": PROXY_PORT if socket_path else 0}
        argv += ["--seccomp", str(seccomp.fileno()), "--chdir", WORK, "--",
                 os.path.realpath(sys.executable), "-I", "-S", "/run/enter.py", "inside", json.dumps(settings)]
        env = {"PATH": os.environ.get("PATH", "")}
        join = "".join(f"echo $$ > {place} || exit 1; "
                       for place in ("/proc/self/oom_score_adj", *(f"{group}/cgroup.procs" for group in groups)))
        join = join.replace("$$", "1000", 1)
        return _boxed(lambda status: ["/bin/sh", "-c", f'{join}exec "$@"', "sh", *argv, str(status), "--", *job.cmd],
                      job, "the bubblewrap sandbox", pass_fds=(seccomp.fileno(),), env=env)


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
def _docker_name() -> Iterator[str]:
    """A name for a container, its proxy and its network. All three are removed at the end, also when this program is
    killed: a waiting shell does it when the pipe to it closes."""
    name = f"nonslop-{uuid.uuid4().hex[:12]}"
    script = 'cat; docker rm --force "$1" "$1-proxy"; docker network rm "$1"'
    remover = subprocess.Popen(["sh", "-c", script, "sh", name],
                               stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=True)
    try:
        yield name
    finally:
        remover.stdin.close()
        with suppress(subprocess.TimeoutExpired):  # it goes on by itself
            remover.wait(60)


@contextmanager
def _docker_network(name: str, hosts: tuple[str, ...],
                    notes: list[str]) -> Iterator[tuple[dict[str, str], Callable[[], set[str]]]]:
    """An internal network whose only other member is the download proxy, which also stands on the open network."""
    _have_image("python:3.13-alpine")
    proxy_name = f"{name}-proxy"
    # The last option keeps this machine's own address off the network; older versions of Docker ignore it.
    steps = [("network", "create", "--internal", "--opt", "com.docker.network.bridge.inhibit_ipv4=true", name),
             ("create", "--name", proxy_name, "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
              "--read-only", "--memory", "256m", *_mount(HERE, "/nonslop", "readonly"),
              *_upstream_flags(), "python:3.13-alpine", "python3", "-I", "-B", "/nonslop/proxy.py", str(PROXY_PORT),
              ",".join(hosts)),
             ("network", "connect", "--alias", "nonslop-proxy", name, proxy_name),
             ("start", proxy_name)]
    for step in steps:
        done = _docker(*step)
        if done.returncode != 0:
            raise SandboxUnavailable(f"cannot start the download proxy: {done.stderr.strip()[-300:]}")
    deadline = time.monotonic() + 30
    while "listening" not in (said := _docker("logs", proxy_name).stderr):
        if time.monotonic() > deadline:
            raise SandboxUnavailable(f"the download proxy did not start: {said.strip()[-300:]}")
        time.sleep(0.1)
    gateway = _docker("network", "inspect", "--format", "{{range .IPAM.Config}}{{.Gateway}}{{end}}", name).stdout
    if _is_ours(gateway.strip()):
        notes.append("this version of Docker lets the command reach services of this machine that listen on every "
                     "address, while it downloads")
    yield _proxy_env(f"nonslop-proxy:{PROXY_PORT}"), lambda: set(_docker("logs", proxy_name).stdout.split())


def _is_ours(address: str) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind((address, 0))
    except OSError:
        return False
    return bool(address)


def _upstream_flags() -> list[str]:
    """The machine's own proxy, reached from a container. One that listens on loopback only cannot be."""
    upstream = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if not upstream:
        return []
    upstream = re.sub(r"//(127\.0\.0\.1|localhost)\b", "//host.docker.internal", upstream)
    return ["-e", f"HTTPS_PROXY={upstream}", "-e", f"NO_PROXY={os.environ.get('NO_PROXY', '')}",
            "--add-host", "host.docker.internal:host-gateway"]


def _run_docker(job: _Job, image: str, name: str, network: str | None,
                network_env: dict[str, str]) -> tuple[int, str, str, float, bool]:
    _have_image(image)
    argv = ["create", "--init", "--name", name, "--network", network or "none", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--pids-limit", str(LIMITS["processes"]),
            "--cpus", str(LIMITS["cpus"]), "--cpu-shares", "512",
            "--memory", str(LIMITS["memory"]), "--memory-swap", str(LIMITS["memory"]), "--read-only",
            "--tmpfs", "/tmp:exec,mode=1777,size=2g", "--tmpfs", "/var/tmp:exec,mode=1777,size=512m",
            "--shm-size", "512m", "--ulimit", "core=0", "--ulimit", f"fsize={LIMITS['file']}",
            "--hostname", "sandbox", "--entrypoint", "", *_docker_user(), "--workdir", WORK]
    for source, target in job.pairs:
        argv += _mount(source, target)
    for source, target in job.locked_pairs():
        argv += _mount(Path(source), target, "readonly")
    ca_env, ca_files = _certificates([])
    for path, text in ca_files.items():
        kept = job.scratch / Path(path).name
        kept.write_text(text)
        argv += _mount(kept, path, "readonly")
    # PATH and toolchain homes stay the image's own.
    for key, value in (_base_env() | ca_env | network_env | job.env).items():
        argv += ["--env", f"{key}={value}"]
    made = _docker(*argv, image, *job.cmd)
    if made.returncode != 0:
        raise SandboxUnavailable(f"Docker could not make the sandbox: {made.stderr.strip()[-300:]}")
    notes = [line for line in made.stderr.splitlines() if "limit" in line.lower()]  # "Your kernel does not support ..."
    job.notes.extend(notes)
    result = _execute(["docker", "start", "--attach", name], job.timeout,
                      on_timeout=lambda: _docker("kill", name) and None)
    # Its own word on whether the command started; the exit code and the output are the command's to choose.
    state = _docker("inspect", "--format", "{{.State.StartedAt}}", name)
    if state.returncode != 0 or state.stdout.startswith("0001-"):
        raise SandboxUnavailable(f"Docker could not start the sandbox: {result[2].strip()[-300:]}")
    return result


# ---- inside a container already ----

@contextmanager
def _box() -> Iterator[None]:
    """The box's one place and one user, for this run alone: other programs' runs wait too."""
    BOX.mkdir(mode=0o755, exist_ok=True)
    with open(BOX / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        kept = BOX / "from.txt"
        if kept.exists():
            raise SandboxUnavailable(f"an earlier run was killed and left the project it worked on in {BOX}. Move it "
                                     f"back, then delete {kept}: {kept.read_text(encoding='utf-8')}")
        yield


def _own(tree: Path, owners: dict[tuple[int, int], tuple[int, int]]) -> None:
    """Hands a tree to the box's user and notes in `owners` who had each file."""
    for name, there in _everything(tree):
        owners[there.st_dev, there.st_ino] = there.st_uid, there.st_gid
        os.lchown(name, BOX_UID, BOX_UID)


def _give_back(tree: Path, owners: dict[tuple[int, int], tuple[int, int]], ran: bool) -> None:
    """Undoes `_own`, which was cut short if nothing ran. New files go to the owner of the top directory."""
    first = tree.lstat()
    default = owners.get((first.st_dev, first.st_ino), (first.st_uid, first.st_gid))
    for name, there in _everything(tree):
        if there.st_uid == BOX_UID:
            os.lchown(name, *owners.get((there.st_dev, there.st_ino), default))
        elif ran and not stat.S_ISDIR(there.st_mode):
            os.unlink(name)  # a second name for somebody else's file, which the next run would make the box's own


def _put_back(original: Path, place: Path, top: Path) -> None:
    """Moves `original` to `place` below `top`, where the box may have left a link or nothing on the way."""
    folder = top
    for part in place.relative_to(top).parts[:-1]:
        folder /= part
        if folder.is_symlink() or not folder.is_dir():
            if os.path.lexists(folder):
                folder.unlink()
            folder.mkdir()
    if os.path.lexists(place):
        _delete(place)
    shutil.move(original, place)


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
            _delete(path)


def _run_container(job: _Job, proxy_port: int | None) -> tuple[int, str, str, float, bool]:
    places = {WORK: BOX / "work", HOME: BOX / "home"}
    full_env = _base_env() | {name: os.environ[name] for name in CA_VARIABLES if name in os.environ}
    full_env |= {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": str(places[HOME]),
                 "TMPDIR": str(BOX / "tmp")}
    if proxy_port:
        full_env |= _proxy_env(f"127.0.0.1:{proxy_port}")
        job.notes.append("the command could use the container's whole network (NONSLOP_SANDBOX_OPEN_NETWORK is set)")
    job.notes.append("in a container without namespaces the memory limit is per process; the container's own limits "
                     "are the only total")
    _enter.adopt_orphans()
    work, kept = job.pairs[0][0], BOX / "git"
    settings = json.dumps({"limits": LIMITS, "network": bool(proxy_port)})
    try:
        with _box():
            ran = False
            moved: list[tuple[Path, Path, dict]] = []
            aside: list[tuple[Path, Path]] = []
            (BOX / "from.txt").write_text("".join(f"{place} was {source}\n" for source, place in
                                                  ((source, places[target]) for source, target in job.pairs)),
                                          encoding="utf-8")
            (BOX / "tmp").mkdir(mode=0o700)
            os.chown(BOX / "tmp", BOX_UID, BOX_UID)
            kept.mkdir(mode=0o700)
            try:
                # Nothing can be mounted here, so the box gets a copy of each .git and the real one waits elsewhere.
                for number, path in enumerate(job.locked):
                    if any(path.is_relative_to(other) for other, _ in aside):
                        continue  # inside one that is already kept
                    shutil.move(path, kept / str(number))
                    aside.append((path, kept / str(number)))
                    subprocess.run(["cp", "-a", str(kept / str(number)), str(path)], check=True, capture_output=True)
                for source, target in job.pairs:
                    shutil.move(source, places[target])
                    moved.append((source, places[target], {}))
                    _own(places[target], moved[-1][2])
                ran = True
                enter = [sys.executable, "-I", "-S", str(HERE / "_enter.py"), "container", settings, str(BOX_UID)]
                result = _boxed(lambda status: [*enter, str(status), "--", *job.cmd], job, "the container sandbox",
                                cwd=places[WORK], env=full_env | job.env, afterwards=_sweep)
            finally:
                _sweep()
                if ran and job.guard_git:
                    replaced = {places[WORK] / path.relative_to(work) for path, _ in aside}
                    job.disarmed += _disarm_new(places[WORK], lambda path, _: path in replaced or path.is_symlink())
                for source, place, owners in moved:
                    _give_back(place, owners, ran)
                    shutil.move(place, source)
                for path, original in aside:
                    _put_back(original, path, work)
                remove_tree(BOX / "tmp")
                remove_tree(kept)
                (BOX / "from.txt").unlink()
    except (OSError, subprocess.CalledProcessError) as e:
        raise SandboxUnavailable(f"the container sandbox could not be set up: {e}") from None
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
            done = _dispatch(name, ["/bin/sh", "-c", "echo closed"], Path(folder), None, 30, False, {}, None, False, (),
                             {}, False)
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
              files: dict[str, str], writable_git: bool) -> Result:
    if name == "container" and network and os.environ.get("NONSLOP_SANDBOX_OPEN_NETWORK") != "1":
        raise SandboxUnavailable("this command needs to download packages, and inside this container it cannot be held "
                                 "to package registries: it could use the container's whole network. If that is all "
                                 "right, set NONSLOP_SANDBOX_OPEN_NETWORK=1")
    refused: set[str] = set()
    guard_git = not discard and not writable_git
    git = _git_places(workdir) if guard_git else []
    known_git = {_identity(path) for path in git}
    links = {path: os.readlink(path) for path in git if path.is_symlink()}
    with tempfile.TemporaryDirectory(prefix="nonslop-box-", ignore_cleanup_errors=True) as folder:
        scratch = Path(folder)
        kept_home = home
        if home is None:
            home = scratch / "home"
            home.mkdir()
        # A link cannot be made read-only. What it leads to is, and the link itself is checked after the run.
        job = _Job(cmd, [(workdir, WORK), (home, HOME)], env, timeout, scratch,
                   [path for path in git if path not in links], guard_git)
        try:
            overlay = discard and name == "unshare" and _overlay_works()
            if discard and not overlay:
                job.pairs = _copied(job.pairs, scratch)
                _place(files, job.pairs[0][0], workdir)
            if name == "docker":
                chosen = image or image_for(workdir)
                with _docker_name() as own_name:
                    if network:
                        with _docker_network(own_name, hosts, job.notes) as (net_env, asked):
                            done = _run_docker(job, chosen, own_name, own_name, net_env)
                            refused = asked()
                    else:
                        done = _run_docker(job, chosen, own_name, None, {})
            elif name == "container":
                if network:
                    with _served(socket.create_server(("127.0.0.1", 0)), hosts) as gate:
                        done = _run_container(job, gate.listener.getsockname()[1])
                    refused = gate.refused
                else:
                    done = _run_container(job, None)
            else:
                runner = (functools.partial(_run_unshare, discard=overlay, files=files) if name == "unshare"
                          else _run_bwrap)
                if network:
                    listener = socket.socket(socket.AF_UNIX)
                    listener.bind(str(scratch / "proxy.sock"))
                    listener.listen(128)
                    with _served(listener, hosts) as gate:
                        done = runner(job, scratch / "proxy.sock")
                    refused = gate.refused
                else:
                    done = runner(job, None)
        finally:
            if not discard:
                _strip_setid(workdir)
                if kept_home:
                    _strip_setid(kept_home)
            if guard_git:
                if name != "container":  # there the real ones were never in the box
                    job.disarmed += _disarm_new(workdir, lambda _, there: (there.st_dev, there.st_ino) in known_git)
                for path, target in links.items():
                    if os.path.lexists(path) and not (path.is_symlink() and os.readlink(path) == target):
                        _disarm(path)
                    if not os.path.lexists(path) and path.parent.resolve() == path.parent and path.parent.is_dir():
                        path.symlink_to(target)
                if job.disarmed:
                    job.notes.append(f"the command made {', '.join(job.disarmed[:5])}; renamed, because git on this "
                                     "machine would run programs that it names")
            remove_tree(scratch)
            scratch.mkdir(exist_ok=True)  # TemporaryDirectory expects to remove it
    return Result(*done, name, tuple(sorted(refused)), tuple(job.notes))


@functools.cache
def _overlay_works() -> bool:
    """Whether a throwaway layer can be laid over a directory here. Not when /tmp is itself such a layer."""
    with tempfile.TemporaryDirectory(prefix="nonslop-probe-", ignore_cleanup_errors=True) as folder:
        base = Path(folder)
        for part in ("work", "home", "box"):
            (base / part).mkdir()
        pairs = [(base / "work", WORK), (base / "home", HOME)]
        job = _Job(["/bin/sh", "-c", "echo x > made"], pairs, {}, 30, base / "box")
        try:
            done = _run_unshare(job, None, True)
        except (SandboxUnavailable, OSError):
            return False
        finally:
            remove_tree(base / "box")
        return done[0] == 0 and not (base / "work" / "made").exists()


def run(cmd: list[str], workdir: Path, *, image: str | None = None, timeout: float = 300, network: bool = False,
        env: dict[str, str] | None = None, home: Path | None = None, discard: bool = False,
        allow_hosts: tuple[str, ...] = (), files: dict[str, str] | None = None,
        writable_git: bool = False) -> Result:
    """Runs `cmd` with `workdir` as /work, its current directory. Raises SandboxUnavailable rather than run unboxed.

    image       container image (Docker only); default by the project's marker file, or NONSLOP_SANDBOX_IMAGE
    network     reach package registries (proxy.REGISTRIES plus `allow_hosts`) over HTTPS; without it loopback still
                works, except in the "container" backend
    env         added to a clean environment; the caller's own variables are never passed on
    home        a directory kept as the home directory between runs, for caches; default an empty throwaway one
    discard     throw away every change the command makes to `workdir` and `home`
    files       {relative path: text} to add to or replace in the work directory; only with `discard`
    writable_git  let the command change the project's .git, which git on this machine will then trust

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
                     proxy.REGISTRIES + tuple(allow_hosts), files or {}, writable_git)
