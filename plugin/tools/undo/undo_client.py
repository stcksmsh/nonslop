"""Finds a project's undo store and talks to the keeper process that serves it.

Every hook call imports this file, so it imports only what is cheap: argparse, json, re and subprocess stay out.
A message is `<verb> <length>\\n` and that many bytes; the answer is everything up to the end of the stream.
"""
import os
import sys
import time
from binascii import crc32

try:
    import _socket as raw_socket  # the plain C module: `socket` costs 4 ms more per call
except ImportError:
    import socket as raw_socket

HERE = os.path.dirname(os.path.abspath(__file__))
START_WAIT = 5.0
SOCKET_PATH_MAX = 100  # the kernel's limit is 104 to 108 bytes


class NoKeeper(Exception):
    """The keeper of this project cannot be reached or started."""


def state_home() -> str:
    chosen = os.environ.get("NONSLOP_UNDO_HOME")
    if chosen:
        return os.path.abspath(chosen)
    if os.name == "nt":
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "nonslop", "undo")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/nonslop/undo")
    return os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "nonslop", "undo")


def common_dir(git_file: str) -> str | None:
    """The shared git directory a linked worktree's `.git` file leads to; None for a submodule or a broken link."""
    try:
        with open(git_file, encoding="utf-8", errors="surrogateescape") as handle:
            text = handle.read().strip()
        if not text.startswith("gitdir:"):
            return None
        own = os.path.join(os.path.dirname(git_file), text[len("gitdir:"):].strip())
        with open(os.path.join(own, "commondir"), encoding="utf-8", errors="surrogateescape") as handle:
            return os.path.realpath(os.path.join(own, handle.read().strip()))
    except OSError:
        return None


def checkout_of(cwd: str) -> tuple[str, str] | None:
    """(the checkout `cwd` is in, the main folder of its repository). All worktrees of a repository share one store,
    because they share refs and stashes. A submodule belongs to the project around it."""
    directory = cwd
    while True:
        git = os.path.join(directory, ".git")
        if os.path.isdir(git):
            return directory, directory
        if os.path.isfile(git):
            common = common_dir(git)
            if common is not None:
                return directory, os.path.dirname(common) if os.path.basename(common) == ".git" else common
        parent = os.path.dirname(directory)
        if parent == directory:
            return None
        directory = parent


def under(path: str, top: str) -> bool:
    return path == top or path.startswith(top.rstrip(os.sep) + os.sep)


def find_root(cwd: str) -> str:
    """The folder whose store covers `cwd`: the session's project when `cwd` is in it, else the repository."""
    cwd = os.path.realpath(cwd)
    found = checkout_of(cwd)
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if project:
        project = os.path.realpath(project)
        owner = checkout_of(project)
        top = owner[1] if owner else project
        if under(cwd, top) or (found and found[1] == top):
            return top
    return found[1] if found else cwd


def find_store_root(cwd: str) -> str:
    """As find_root, for a person's shell: a folder above that already has a store comes first."""
    cwd = os.path.realpath(cwd)
    directory = cwd
    while True:
        if os.path.exists(os.path.join(store_dir(directory), "ledger.db")):
            return directory
        parent = os.path.dirname(directory)
        if parent == directory:
            return find_root(cwd)
        directory = parent


def too_broad(root: str) -> bool:
    """A whole home folder, disk or temp folder is never watched."""
    if os.path.dirname(root) == root:
        return True
    broad = [os.path.expanduser("~"), "/tmp", "/var/tmp", "/home", "/Users", "/root", os.environ.get("TEMP") or "/tmp"]
    return any(root == os.path.realpath(path) for path in broad)


def is_wired(cwd: str) -> bool:
    """Whether a .nonslop.toml applies here: without one the hooks do nothing."""
    directory = os.path.realpath(cwd)
    while True:
        if os.path.isfile(os.path.join(directory, ".nonslop.toml")):
            return True
        if os.path.exists(os.path.join(directory, ".git")) or os.path.dirname(directory) == directory:
            return False
        directory = os.path.dirname(directory)


def store_dir(root: str) -> str:
    name = "".join(c if c.isalnum() and c.isascii() else "-" for c in os.path.basename(root))[:24] or "root"
    raw = os.fsencode(root)
    return os.path.join(state_home(), f"{name}-{crc32(raw):08x}{crc32(raw[::-1] + b'/'):08x}")


def private_dir(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)
    if os.name != "nt":
        info = os.lstat(path)
        if info.st_uid != os.getuid():
            raise NoKeeper(f"{path} belongs to another user")
        if info.st_mode & 0o077:
            os.chmod(path, 0o700)


def connect(store: str, timeout: float):
    """An open connection to the keeper of `store`, or None when none is listening."""
    path = os.path.join(store, "sock")
    if hasattr(raw_socket, "AF_UNIX") and len(os.fsencode(path)) < SOCKET_PATH_MAX:
        conn = raw_socket.socket(raw_socket.AF_UNIX, raw_socket.SOCK_STREAM)
        try:
            conn.settimeout(timeout)
            conn.connect(path)
            return conn
        except OSError:
            conn.close()
    try:
        with open(os.path.join(store, "port"), encoding="ascii") as handle:
            port, token = handle.read().split()
    except (OSError, ValueError):
        return None
    conn = raw_socket.socket(raw_socket.AF_INET, raw_socket.SOCK_STREAM)
    try:
        conn.settimeout(timeout)
        conn.connect(("127.0.0.1", int(port)))
        conn.sendall(f"token {token}\n".encode("ascii"))
        return conn
    except OSError:
        conn.close()
        return None


def spawn(root: str, store: str) -> None:
    import subprocess  # only when a keeper has to be started

    private_dir(state_home())
    private_dir(store)
    flags: dict = {"start_new_session": True}
    if os.name == "nt":
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        flags = {"creationflags": 0x00000008 | 0x00000200 | 0x08000000}
    with os.fdopen(os.open(os.path.join(store, "keeper.log"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab") as log:
        subprocess.Popen([sys.executable, os.path.join(HERE, "undo_keeper.py"), root, store], cwd=store,
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True, **flags)


def reach(root: str, store: str, timeout: float):
    """A connection to the keeper, started first when it is not running."""
    conn = connect(store, timeout)
    if conn is not None:
        return conn
    spawn(root, store)
    end = time.monotonic() + min(START_WAIT, timeout)
    while time.monotonic() < end:
        time.sleep(0.01)
        conn = connect(store, timeout)
        if conn is not None:
            return conn
    raise NoKeeper(f"the undo process did not start; see {os.path.join(store, 'keeper.log')}")


def ask(root: str, verb: str, body: bytes, timeout: float, start: bool = True, wait: bool = True) -> bytes:
    """Sends one message. With `wait` False the answer is not waited for."""
    store = store_dir(root)
    conn = reach(root, store, timeout) if start else connect(store, timeout)
    if conn is None:
        raise NoKeeper("the undo process is not running")
    try:
        conn.sendall(f"{verb} {len(body)}\n".encode("ascii") + body)
        parts = []
        while wait:
            part = conn.recv(65536)
            if not part:
                break
            parts.append(part)
        return b"".join(parts)
    except OSError as error:
        raise NoKeeper(f"the undo process did not answer: {error or 'time is up'}") from error
    finally:
        conn.close()
