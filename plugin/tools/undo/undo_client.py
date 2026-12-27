"""Finds a project's undo store and talks to the keeper process that serves it.

Every hook call imports this file, so it imports only what is cheap: argparse, json, re and subprocess stay out.
A message is `<verb> <length> <protocol> <build> <deadline>\\n` and that many bytes. The answer is a line with `ok` and
everything after it up to the end of the stream; `other` stands for a keeper of another version, which then ends. After
the deadline, on the clock all processes share, nobody waits for the answer any more. `post` and `start` are
acknowledged when they arrive, the others when the work is done.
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
PROTOCOL = "2"          # goes up with every change of the messages or the ledger
BUILD = f"{crc32(HERE.encode('utf-8', 'surrogateescape')):08x}"     # an updated plugin lies in another folder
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


def read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def main_folder(directory: str, git_file: str) -> str | None:
    """The main folder of the repository whose `.git` file lies in `directory`; None for a submodule, which belongs
    to the project around it. Where git's own folder is not a `.git` in a checkout, the checkout stands alone."""
    text = read_text(git_file)
    own = os.path.realpath(os.path.join(directory, text[7:].strip())) if text.startswith("gitdir:") else ""
    common = own and read_text(os.path.join(own, "commondir"))
    if common:
        common = os.path.realpath(os.path.join(own, common))
        # core.worktree: the checkout of this git folder is somewhere else, and what is around it is not ours
        if os.path.basename(common) == ".git" and "worktree =" not in read_text(os.path.join(common, "config")):
            return os.path.dirname(common)
    elif f"{os.sep}.git{os.sep}modules{os.sep}" in own:
        return None
    return directory


def checkout_of(cwd: str) -> tuple[str, str] | None:
    """(the checkout `cwd` is in, the main folder of its repository). All worktrees of a repository share one store,
    because they share refs and stashes. A folder with a .nonslop.toml of its own is a project, whatever is around
    it: an undo must never reach above the project."""
    directory = cwd
    while True:
        git = os.path.join(directory, ".git")
        if os.path.isdir(git):
            return directory, directory
        main = main_folder(directory, git) if os.path.isfile(git) else None
        if main:
            return directory, main
        if os.path.isfile(os.path.join(directory, ".nonslop.toml")):
            return directory, directory
        parent = os.path.dirname(directory)
        if parent == directory:
            return None
        directory = parent


def under(path: str, top: str) -> bool:
    return path == top or path.startswith(top.rstrip(os.sep) + os.sep)


def find_root(cwd: str) -> str:
    """The folder whose store covers `cwd`: the session's project, or the project `cwd` is in when that is another
    one. A command that only went to some folder outside does not make a project of it."""
    cwd = os.path.realpath(cwd)
    found = checkout_of(cwd)
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if project:
        project = os.path.realpath(project)
        owner = checkout_of(project)
        top = owner[1] if owner else project
        if under(cwd, top) or not is_wired(cwd) or (found and under(top, found[1])):
            return top
    return found[1] if found else cwd


def store_above(root: str) -> str:
    """The nearest folder above that has a store, to name it to a person: it is never used without being asked for."""
    directory = os.path.dirname(root)
    while not os.path.exists(os.path.join(store_dir(directory), "ledger.db")):
        parent = os.path.dirname(directory)
        if parent == directory:
            return ""
        directory = parent
    return directory


def too_broad(root: str) -> bool:
    """A whole home folder, disk or temp folder is never watched, nor anything around one."""
    broad = [os.path.expanduser("~"), "/tmp", "/var/tmp", "/home", "/Users", "/root", os.environ.get("TEMP") or "/tmp"]
    return any(under(os.path.realpath(path), root) for path in broad)


def is_wired(cwd: str) -> bool:
    """Whether a .nonslop.toml applies here: without one the hooks do nothing."""
    found = checkout_of(os.path.realpath(cwd))
    return found is not None and any(os.path.isfile(os.path.join(folder, ".nonslop.toml")) for folder in found)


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
    """Sends one message. With `wait` False only its arrival is waited for."""
    store = store_dir(root)
    for _ in range(3):
        conn = reach(root, store, timeout) if start else connect(store, timeout)
        if conn is None:
            raise NoKeeper("the undo process is not running")
        try:
            head = f"{verb} {len(body)} {PROTOCOL} {BUILD} {time.monotonic() + timeout:.3f}\n"
            conn.sendall(head.encode("ascii") + body)
            parts = []
            while True:
                part = conn.recv(65536 if wait else 6)
                parts.append(part)
                if not part or not wait:
                    break
        except OSError as error:
            raise NoKeeper(f"the undo process did not answer: {error or 'time is up'}") from error
        finally:
            conn.close()
        status, _, answer = b"".join(parts).partition(b"\n")
        if status == b"ok":
            return answer
        if status != b"other":
            break
        time.sleep(0.05)    # it is on its way out
    raise NoKeeper("the undo process broke off, or is one of another version")
