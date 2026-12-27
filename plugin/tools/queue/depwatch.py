"""What a command uses while it runs: the files it opens or looks for, the folders it lists, the programs it
starts, the repository state it reads.

Two ways to watch, picked by `backend()`:

  strace   Linux with strace: the kernel calls of the command and of everything it starts, in any language.
  python   elsewhere: import and audit hooks (pywatch/sitecustomize.py) in every Python process, passed on to
           the Python processes it starts. Another program it starts, except a plain git call, cannot be seen.

Both give a `Seen`. What could not be seen, or can change without any file changing, is a doubt, and a command
with a doubt is never skipped: `blind` (something ran unwatched), `network`, `live` (the machine's state at that
moment). Reading the clock makes no kernel call and is not seen: a pass has a maximum age and full runs stay
scheduled for that (passes.py).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

HOOKS = Path(__file__).resolve().parent / "pywatch"
# Calls that carry an address: who is asked, or who answered
TALKS = {"connect", "bind", "getsockname", "sendto", "sendmsg", "sendmmsg", "recvfrom", "recvmsg", "recvmmsg", "accept",
         "accept4"}
# Calls after which the trace no longer tells what the command read
BLINDING = {"io_uring_setup", "open_by_handle_at", "name_to_handle_at", "pidfd_getfd", "process_vm_readv", "ptrace",
            "chroot", "pivot_root", "mount", "umount2", "unshare", "setns", "open_tree", "fsopen", "move_mount", "bpf",
            "socketcall"}
# Calls that ask the machine, not a file, and the name with which `[queue].trust` can answer for them
ASKS = {"sysinfo": "free-memory", "perf_event_open": "", "add_key": "", "request_key": "", "keyctl": "", "shmget": "",
        "semget": "", "msgget": "", "mq_open": "", "ipc": ""}
XATTRS = {"getxattr", "lgetxattr", "listxattr", "llistxattr"}
CHANGES = {"chmod", "fchmodat", "fchmodat2", "chown", "lchown", "fchownat", "truncate", "utime", "utimes", "utimensat",
           "futimesat"}
SYSCALLS = [*["execve", "execveat", "open", "openat", "openat2", "creat", "stat", "lstat", "newfstatat", "statx", "access", "faccessat", "faccessat2", "readlink", "readlinkat", "getdents", "getdents64", "chdir", "fchdir", "fork", "vfork", "clone", "clone3", "rename", "renameat", "renameat2", "mkdir", "mkdirat", "mknod", "mknodat", "link", "linkat", "symlink", "symlinkat", "statfs", "unlink", "unlinkat", "rmdir", "socket", "ioctl", "uname", "kill", "pidfd_open", "inotify_add_watch"],
            *sorted(TALKS | BLINDING | ASKS.keys() | XATTRS | CHANGES)]
GRACE_S = 5.0  # how long a process the command left behind may still run before the record is given up
# Reads that say nothing about the outcome: the process's own entries, devices without content, and the cpu and
# memory limits a runtime sizes its pools by (the ones that matter are in passes.system()).
QUIET = re.compile(r"/proc/(?:self|thread-self)(?:$|/(?!(?:task/\d+/)?(?:net(?:/|$)|(?:cwd|root|fd/\d+)/)))|"
                   r"/proc/(?:filesystems|version(?:_signature)?|mounts)$|"
                   r"/proc/sys/(?:kernel/(?:osrelease|ngroups_max|cap_last_cap|random/(?:boot_id|uuid))|"
                   r"vm/overcommit_memory|crypto/fips_enabled|net/core/somaxconn)$|"
                   r"/dev/(?:null|zero|full|u?random|tty|ptmx|pts|fd|stdin|stdout|stderr)(?:/|$)|/dev/(?:shm/?)?$|"
                   r"/sys/fs/cgroup(?:/.*)?/(?:cpu\.(?:cfs_\w+|max|weight|shares)|memory\.(?:max|high|\w*limit_in_bytes)"
                   r"|cgroup\.controllers)$|/sys/fs/cgroup(?:/[^.]*)?/?$|/sys/kernel/mm/transparent_hugepage/|"
                   r"/sys/devices/system/(?:cpu|node)(?:/|$)|/sys/fs/selinux(?:/|$)|/sys/?$")
LIVE = re.compile(r"/proc(?:/|$)|/sys(?:/|$)|/dev(?:/|$)")
SHARED_NAME = re.compile(r"/dev/shm/(?:sem\.mp-|psm_)")  # random names Python makes: looked for, then created
# git questions whose answer is where the repository is, not what it holds
WHERE_ONLY = {"--show-toplevel", "--git-dir", "--absolute-git-dir", "--git-common-dir", "--show-cdup", "--show-prefix",
              "--is-inside-work-tree", "--is-inside-git-dir", "--is-bare-repository", "--path-format=absolute"}
TRACERS = {"strace", "ltrace", "gdb", "lldb", "rr", "perf", "bpftrace"}
CACHED = re.compile(r"(.*/)__pycache__(?:/([^/]+?)\.[^/]*)?$")


@dataclass
class Seen:
    """Absolute paths by how they were used, and why the picture may not be complete."""
    files: set[str] = field(default_factory=set)   # opened, run or asked about, and there
    absent: set[str] = field(default_factory=set)  # looked for and not there
    listed: set[str] = field(default_factory=set)
    deep: set[str] = field(default_factory=set)    # listed by a call that also gives its files' sizes
    made: set[str] = field(default_factory=set)    # created by the command before it read them
    links: dict[str, str] = field(default_factory=dict)  # symbolic links the command made
    git: set[tuple[str, str]] = field(default_factory=set)  # (kind, path) inside a repository's own folder
    host: bool = False                             # asked for the name of the machine
    whole: bool = False                            # a git call read the working tree: which files is not known
    doubts: dict[str, str] = field(default_factory=dict)
    trust: tuple[str, ...] = ()                    # `[queue].trust`: addresses and live files the owner answers for
    trusted: set[str] = field(default_factory=set)
    pids: set[int] = field(default_factory=set)

    def doubt(self, kind: str, why: str, what: str = "") -> None:
        """`what` is the address or file `why` is about, when the owner can answer for it."""
        if not self.answered(what):
            self.doubts.setdefault(kind, why)

    def answered(self, what: str) -> bool:
        for name in self.trust:
            if what and (what == name or what.startswith((name.rstrip("/") + "/", name + ":"))):
                self.trusted.add(name)
                return True
        return False

    def ours(self, path: str) -> bool:
        """Whether the command made `path`, or a folder it is in."""
        while path not in self.made:
            parent = os.path.dirname(path)
            if parent == path:
                return False
            path = parent
        return True

    def through(self, path: str) -> str:
        """Where `path` leads when it goes through a symbolic link the command made."""
        for _ in range(20):
            link = next((link for link in self.links if path == link or path.startswith(link + "/")), None)
            if link is None:
                break
            path = joined(os.path.dirname(link), self.links[link] + path[len(link):])
        return path

    def add(self, kind: str, path: str) -> None:
        """Notes one use of `path`; kind is files, absent, listed or deep."""
        path = self.through(path) if self.links else path
        if self.ours(path):
            return
        if cached := CACHED.match(path):
            # Compiled Python stands for its source, which decides whether it is used at all.
            if cached[2] and kind == "files":
                self.files.add(f"{cached[1]}{cached[2]}.py")
            return
        if "/.git/" in path or path.endswith("/.git") and kind in ("listed", "deep"):
            self.git.add((kind, path))
        else:
            getattr(self, kind).add(path)

    def settle(self) -> Seen:
        """Turns reads of the machine's live state into doubts. The command's own processes are not that."""
        for paths in (self.files, self.listed, self.deep, self.absent):
            for path in sorted(path for path in paths if LIVE.match(path)):
                paths.discard(path)
                own = re.sub(r"^/proc/(\d+)(?=/|$)", lambda m: "/proc/self" if int(m[1]) in self.pids else m[0], path)
                if QUIET.match(own) or path == "/proc" and paths is not self.listed:
                    continue
                if not (paths is self.absent and SHARED_NAME.match(path) and self.ours(path)):
                    self.doubt("live", f"read the machine's live state in {path}", path)
        return self


def joined(place: str, path: str) -> str:
    full = path if path.startswith("/") else f"{place}/{path}" if path else place
    if "/../" in full or full.endswith("/.."):
        return os.path.realpath(full)  # `link/..` is the parent of what the link points at
    return os.path.normpath(full).replace("//", "/")


def interpreter(path: str) -> list[str]:
    """The program and argument of a script's `#!` line. The kernel opens it without a call to be seen."""
    try:
        with open(path, "rb") as handle:
            first = handle.readline(256)
    except OSError:
        return []
    return first[2:].decode(errors="replace").split()[:2] if first.startswith(b"#!") else []


# ---------------------------------------------------------------- strace

CALL = re.compile(r"(\d+)\s+(?:(\w+)\((.*)|<\.\.\. (\w+) resumed>(.*)|\+\+\+ (?:exited with|killed by|superseded by) .*)$")
STRING = re.compile(r'"((?:[^"\\]|\\.)*)"(\.\.\.)?')
PLACE = re.compile(r"\s*(?:AT_FDCWD|(-?\d+))(?:<((?:[^>\\]|\\.)*)>)?")
PLACES = re.compile(r"(?:AT_FDCWD|\b\d+)<((?:[^>\\]|\\.)*)>")
ESCAPE = re.compile(rb"\\(?:([0-7]{1,3})|x([0-9a-f]{2})|(.))")
PLAIN = {b"n": b"\n", b"t": b"\t", b"r": b"\r", b"v": b"\v", b"f": b"\f"}
RESULT = re.compile(r"\)\s*=\s*(-?\d+|\?)(?:<((?:[^>\\]|\\.)*)>)?(?:\s+(E\w+))?")
FORKS = {"fork", "vfork", "clone", "clone3"}
MISSING = {"ENOENT", "ENOTDIR"}
RELATIVE = {"openat", "openat2", "newfstatat", "statx", "faccessat", "faccessat2", "readlinkat", "mkdirat", "mknodat",
            "execveat", "unlinkat", "fchmodat", "fchmodat2", "fchownat", "utimensat", "futimesat"}
UNFINISHED = "<unfinished ...>"
# What a program sends can look like an address, so every string but an address's own is emptied first
PAYLOAD = re.compile(r'((?:inet_addr\(|inet_pton\(AF_INET6, |sun_path=@?)"(?:[^"\\]|\\.)*")|"(?:[^"\\]|\\.)*"(?:\.\.\.)?')
SOCKET = re.compile(r"\d+<[^>]*\[(\d+)\]")


def unescape(text: str) -> str:
    if "\\" not in text:
        return text
    raw = ESCAPE.sub(lambda m: bytes([int(m[1], 8) & 255]) if m[1] else bytes([int(m[2], 16)]) if m[2]
                     else PLAIN.get(m[3], m[3]), text.encode(errors="surrogateescape"))
    return os.fsdecode(raw)


class Strace:
    """Reads a strace log as it grows. `alive` holds the watched processes that have not ended."""

    def __init__(self, main: int, cwd: str, seen: Seen) -> None:
        self.seen = seen
        seen.pids.add(main)
        self.cwd: dict[int, list[str]] = {main: [cwd]}  # the threads of a process share one cell
        self.argv: dict[int, list[str]] = {}
        self.half: dict[int, str] = {}
        self.alive = {main}
        self.ended: set[int] = set()
        self.kinds: dict[str, str] = {}  # STREAM or DGRAM, by the socket's number
        self.own: set[str] = set()       # the ports and abstract names the command itself listens on
        self.forking: list[int] = []

    def where(self, pid: int) -> str:
        """The process's folder, or "" when it is not known yet. A child's first calls can be logged before
        its parent's fork returns; the parent is then one of the processes still inside a fork."""
        if pid not in self.cwd:
            places = {self.cwd[parent][0] for parent in self.forking if parent in self.cwd}
            if len(places) != 1:
                return ""
            self.cwd[pid] = [places.pop()]
        return self.cwd[pid][0]

    def place(self, pid: int, path: str, at: str = "") -> str:
        folder = at or self.where(pid)
        if not folder and not path.startswith("/"):
            self.seen.doubt("blind", "a process used a relative path before its parent was known")
            return "/"
        return joined(folder, path)

    def feed(self, lines: Iterable[str]) -> None:
        for line in lines:
            hit = CALL.match(line)
            if not hit:
                continue
            pid = int(hit[1])
            if hit[2]:
                name, rest = hit[2], hit[3]
                self.alive.add(pid)
                self.ended.discard(pid)
                if rest.endswith(UNFINISHED):
                    self.half[pid] = rest[:-len(UNFINISHED)]
                    if name in FORKS:
                        self.forking.append(pid)
                    continue
            elif hit[4]:
                name, rest = hit[4], self.half.pop(pid, "") + hit[5]
                if name in FORKS and pid in self.forking:
                    self.forking.remove(pid)
            else:
                self.alive.discard(pid)
                self.ended.add(pid)
                if pid in self.forking:
                    self.forking.remove(pid)
                continue
            results = list(RESULT.finditer(rest))
            if results:
                self.call(pid, name, rest[:results[-1].start()], results[-1])

    def call(self, pid: int, name: str, args: str, result: re.Match) -> None:
        seen, ok, error = self.seen, result[1].isdigit(), result[3]
        if name in FORKS:
            if "CLONE_UNTRACED" in args or "CLONE_NEW" in args:
                seen.doubt("blind", "a program started another in a place of its own, which cannot be followed")
            if ok and int(result[1]):
                self.forked(pid, int(result[1]), "CLONE_FS" in args)
        elif name in TALKS:
            self.talk(pid, name, args, ok, error)
        elif name == "socket":
            self.opened_socket(args, result)
        elif name in BLINDING:
            if ok:
                seen.doubt("blind", f"a program used {name}, after which its reads cannot be watched")
        elif name in ASKS:
            seen.doubt("live", f"asked the machine with {name}", ASKS[name])
        elif name == "uname":
            seen.host = seen.host or not seen.answered("host-name")
        elif name == "ioctl":
            if "SIOC" in args:
                seen.doubt("live", "asked for the network interfaces", "network-interfaces")
        elif name in ("kill", "pidfd_open"):
            target = re.match(r"\s*-?(\d+)", args)
            if target and int(target[1]) and int(target[1]) not in seen.pids:
                seen.doubt("live", "asked about a process it did not start")
        elif name in ("getdents", "getdents64", "fchdir"):
            place = PLACE.match(args)
            if ok and place and place[2]:
                path = unescape(place[2])
                if name == "fchdir":
                    self.cwd.setdefault(pid, [path])[0] = path
                else:
                    seen.add("listed", path)
        elif strings := STRING.findall(args):
            if any(cut for _, cut in strings[:2]) and not name.startswith("exec"):
                seen.doubt("blind", "a path was too long for the trace")
            if name in XATTRS and ok and int(result[1]):
                seen.doubt("live", "read extended attributes of a file, which are not compared")
            if name.startswith(("rename", "link", "symlink")):
                self.moved(pid, name, args, strings, ok)
                return
            at = PLACE.match(args) if name in RELATIVE else None
            path = self.place(pid, unescape(strings[0][0]), unescape(at[2]) if at and at[2] else "")
            self.path_call(pid, name, args, path, ok, result)

    def path_call(self, pid: int, name: str, args: str, path: str, ok: bool, result: re.Match) -> None:
        seen, error = self.seen, result[3]
        if not ok and error in MISSING:
            if not name.startswith("mkdir"):
                seen.add("absent", path)
        elif not ok and error is None:
            return  # cut off by the end of the process
        elif name.startswith(("mkdir", "mknod")) and ok:
            seen.made.add(path)
        elif name in ("open", "openat", "openat2", "creat"):
            fresh = name == "creat" or "O_TRUNC" in args or "O_EXCL" in args or path in seen.absent
            if ok and fresh and (name == "creat" or "O_CREAT" in args):
                seen.made.add(path)
                return
            seen.add("files", path)
            if result[2] and result[2].startswith("/"):  # the same file by its real name, after symbolic links
                seen.add("files", unescape(result[2]))
        elif name in ("unlink", "unlinkat", "rmdir"):
            return
        elif name == "statfs":
            if not LIVE.match(path):
                seen.doubt("live", "asked how much disk space is free", "free-space")
        else:  # stat, access, readlink, chdir, exec, chmod: it is there, also when this process may not use it
            seen.add("listed" if name == "inotify_add_watch" and os.path.isdir(path) else "files", path)
            if ok and name == "chdir":
                self.cwd.setdefault(pid, [path])[0] = path
            elif ok and name.startswith("exec"):
                self.started(path)

    def forked(self, pid: int, child: int, shared: bool) -> None:
        self.seen.pids.add(child)
        if child not in self.ended:  # a short child can end before its parent's fork returns
            self.alive.add(child)
        if shared:
            self.cwd[child] = self.cwd.setdefault(pid, [self.where(pid)])
        elif not self.cwd.get(child, [""])[0]:
            self.cwd[child] = [self.where(pid)]

    def started(self, path: str) -> None:
        if os.path.basename(path) in TRACERS:
            self.seen.doubt("tracer", f"started {os.path.basename(path)}, which cannot work inside a watched run")
        for _ in range(4):  # a script's interpreter can be a script
            found = interpreter(path)
            if not found:
                return
            path = found[0]
            self.seen.add("files", path)

    def moved(self, pid: int, name: str, args: str, strings: list, ok: bool) -> None:
        if len(strings) < 2:
            return
        places = [unescape(place) for place in PLACES.findall(args)] if name.endswith(("at", "at2")) else []
        source, to = unescape(strings[0][0]), self.place(pid, unescape(strings[1][0]), places[-1] if places else "")
        if name.startswith("symlink"):
            if ok:
                self.seen.links[to] = source
                self.seen.made.add(to)
            return
        self.seen.add("files" if ok else "absent", self.place(pid, source, places[0] if places else ""))
        if ok:
            self.seen.made.add(to)

    def opened_socket(self, args: str, result: re.Match) -> None:
        family = re.match(r"\s*(?:AF|PF)_(\w+), SOCK_(\w+)", args)
        if family and family[1] == "NETLINK":
            self.seen.doubt("live", "asked for the network interfaces", "network-interfaces")
        elif not family or family[1] not in ("INET", "INET6", "UNIX", "LOCAL") or family[2] == "RAW":
            self.seen.doubt("network", "used a kind of socket that cannot be watched")
        elif number := re.search(r"\[(\d+)\]", result[2] or ""):
            self.kinds[number[1]] = family[2]

    def talk(self, pid: int, name: str, args: str, ok: bool, error: str | None) -> None:
        """One call with an address. A refused one counts too: the refusal is an answer from outside."""
        args = PAYLOAD.sub(lambda found: found[1] or '""', args)
        number = SOCKET.match(args.strip())
        kind = self.kinds.get(number[1], "?") if number else "?"
        for address in re.findall(r"\{sa_family=[^{}]*\}", args):
            if re.match(r"\{sa_family=AF_(?:UNIX|LOCAL)\b", address):
                self.talk_unix(pid, name, address, ok, error)
                continue
            port, host = (re.search(pattern, address) for pattern in (
                r"sin6?_port=htons\((\d+)\)", r'(?:inet_addr\(|inet_pton\(AF_INET6, )"([0-9a-fA-F.:]+)"'))
            if not port or not host:  # AF_UNSPEC ends a connection; AF_NETLINK was a doubt when it was opened
                continue
            to, local = f"{host[1]}:{port[1]}", re.match(r"127\.|::1$|::ffff:127\.", host[1])
            if name in ("bind", "getsockname") and ok:
                self.own.add(f"{kind}:{port[1]}")
            elif name == "bind":
                self.seen.doubt("network", f"could not listen on {to}", to)
            elif name.startswith(("accept", "recv")):
                if not local:
                    self.seen.doubt("network", f"was reached from {to}", to)
            elif name != "getsockname" and not (local and f"{kind}:{port[1]}" in self.own):
                self.seen.doubt("network", f"connected to {to}", to)

    def talk_unix(self, pid: int, name: str, address: str, ok: bool, error: str | None) -> None:
        found = re.search(r'sun_path=(@?)"((?:[^"\\]|\\.)*)"', address)
        if not found or name.startswith(("accept", "recv", "getsockname")):
            return
        path = "@" + found[2] if found[1] else self.place(pid, unescape(found[2]))
        if name == "bind":
            self.own.add(path)
            if ok and not found[1]:
                self.seen.made.add(path)
        elif error in MISSING:
            self.seen.add("absent", path)
        elif path not in self.own:
            self.seen.doubt("network", f"talked to another program through {path}", path)


# ---------------------------------------------------------------- python hooks

SAFE_GIT = {"add", "branch", "check-ignore", "check-ref-format", "config", "describe", "diff", "for-each-ref",
            "hash-object", "init", "log", "ls-files", "ls-tree", "merge-base", "remote", "rev-list", "rev-parse", "show",
            "show-ref", "status", "symbolic-ref", "tag", "update-ref", "var", "version", "--version", "write-tree"}
# Words that lead git to what passes.Tree.git_state() does not hold: the reference logs, an object by its number
BEYOND_STATE = re.compile(r"-g$|--walk-reflogs|--reflog|.*@\{|(?:.*[^0-9a-f])?[0-9a-f]{7,64}(?:$|[^0-9a-f])")
READS_TREE = {"add", "diff", "status", "ls-files", "hash-object", "check-ignore"}
# Settings with which git starts other programs
STARTS_PROGRAMS = re.compile(rb"hookspath|fsmonitor|textconv|sshcommand|\[\s*(?:filter|alias|include|includeif)\b|external|"
                             rb"gpg|editor|\bcommand\b|pager|helper", re.IGNORECASE)
# The same settings where a command names one, as in `git config alias.x` or `git -c alias.x=`
PROGRAM_KEY = re.compile(r"(filter|alias|include|includeif|gpg|credential|pager)\.|diff\..*(external|textconv|command)|"
                         r"merge\..*driver|core\.(hookspath|fsmonitor|sshcommand|editor|pager|worktree)", re.IGNORECASE)
# Variables of git that name no other program and no other repository
PLAIN_GIT = re.compile(r"GIT_((AUTHOR|COMMITTER)_(NAME|EMAIL|DATE)|TERMINAL_PROMPT|OPTIONAL_LOCKS|SSL_\w+|"
                       r"CONFIG_(GLOBAL|SYSTEM|NOSYSTEM))")


def git_call(seen: Seen, argv: list[str], cwd: str, root: str, env: dict[str, str]) -> None:
    """What a git call started by a watched Python process uses, or a doubt when that cannot be told."""
    odd = [name for name in env if name.startswith("GIT_") and not PLAIN_GIT.fullmatch(name)]
    if odd or any(PROGRAM_KEY.match(word) for word in argv[1:]):
        seen.doubt("blind", f"git was started with {odd[0]} set" if odd else "git was told to start another program")
    at, i, sub = cwd, 1, ""
    while i < len(argv):
        word = argv[i]
        if word == "-C" and i + 1 < len(argv):
            at, i = joined(at, argv[i + 1]), i + 2
        elif word == "-c" and i + 1 < len(argv):
            i += 2
        elif word in ("--no-pager", "--no-optional-locks", "--literal-pathspecs", "-P"):
            i += 1
        else:
            sub = word
            break
    if sub not in SAFE_GIT or any(word.startswith(("--git-dir=", "--work-tree=", "--exec", "--upload-pack", "--ext-diff",
                                                   "--no-index")) for word in argv):
        seen.doubt("blind", f"`git {sub}` can use files that cannot be watched here (strace can)")
        return
    top = at
    while not os.path.lexists(os.path.join(top, ".git")) and os.path.dirname(top) != top:
        top = os.path.dirname(top)
    if os.path.isfile(os.path.join(top, ".git")):
        seen.doubt("blind", "git was used in a linked worktree or submodule, whose settings are elsewhere")
    home = env.get("HOME") or "/"
    outside = [env["GIT_CONFIG_GLOBAL"]] if env.get("GIT_CONFIG_GLOBAL") else [
        os.path.join(home, ".gitconfig"),
        os.path.join(env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "git", "config")]
    if env.get("GIT_CONFIG_NOSYSTEM", "").lower() not in ("1", "true", "yes", "on"):
        outside.append(env.get("GIT_CONFIG_SYSTEM") or "/etc/gitconfig")
    for config in [os.path.join(top, ".git", "config"), *outside]:
        try:
            with open(config, "rb") as handle:
                text = handle.read()
        except OSError:
            seen.add("absent", config)
            continue
        seen.add("files", config)
        if STARTS_PROGRAMS.search(text):
            seen.doubt("blind", f"{config} lets git start other programs")
    if top == root or any(root in word for word in argv[1:]):
        words = {word for word in argv if word.startswith("--")}
        if any(BEYOND_STATE.match(word) for word in argv[i + 1:]):
            seen.doubt("blind", f"`git {sub}` asked for a reference log or an object by its number")
        if not (sub == "rev-parse" and words and words <= WHERE_ONLY):
            seen.git.add(("files", os.path.join(root, ".git", "HEAD")))
            seen.whole = seen.whole or sub in READS_TREE
    elif not seen.ours(top) and top != "/":
        seen.doubt("blind", f"git read another repository, {top}")


def is_python(program: str) -> bool:
    return re.fullmatch(r"python(?:3(?:\.\d+)?)?(?:\.exe)?", os.path.basename(program)) is not None


def hooked(argv: list[str], env_ok: bool) -> bool:
    """Whether a child Python loads the hooks: it does not under -I, -E or -S, or without our variables."""
    for word in argv[1:]:
        if not word.startswith("-") or word in ("-c", "-m", "-"):
            break
        if not word.startswith("--") and set(word[1:]) & set("IES"):
            return False
    return env_ok


def child_call(seen: Seen, argv: list[str], cwd: str, env_ok: bool, root: str, env: dict[str, str]) -> int:
    """Notes a program that a watched Python process started. Returns how many more watched processes to expect."""
    program = shutil.which(argv[0]) or joined(cwd, argv[0])
    seen.add("files", program)
    chain = [program, *argv[1:]]
    for _ in range(4):
        found = interpreter(chain[0])
        if found and os.path.basename(found[0]) == "env" and len(found) > 1:
            found = [shutil.which(found[1]) or found[1]]
        if not found:
            break
        chain = [*found, *chain]
        seen.add("files", chain[0])
    if is_python(chain[0]) and hooked(chain, env_ok):
        return 1
    if os.path.basename(argv[0]) == "git":
        git_call(seen, argv, cwd, root, env)
    else:
        seen.doubt("blind", f"started `{os.path.basename(argv[0])}`, which cannot be watched here (strace can)")
    return 0


def from_hooks(folder: Path, root: str, seen: Seen) -> Seen:
    """Reads what the hooks of all the Python processes wrote."""
    expected, started, events = 1, 0, []
    own: set[str] = set()           # what the command itself listens on
    talks: list[tuple] = []
    asked: set[int] = set()
    for log in sorted(folder.glob("*.jsonl")):
        for line in log.read_text(encoding="utf-8", errors="surrogateescape").splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                seen.doubt("blind", "a watched process was cut off while writing its record")
    for _, kind, *rest in sorted(events, key=lambda event: event[0]):
        if kind in ("start", "forked"):
            started += kind == "start"
            seen.pids.add(rest[0])
        elif kind == "made":
            seen.made.add(rest[0])
        elif kind == "link":
            seen.made.add(rest[0])
            seen.links[rest[0]] = rest[1]
        elif kind in ("files", "absent", "listed", "deep"):
            seen.add(kind, rest[0])
        elif kind == "listen":
            own.add(rest[0])
        elif kind == "connect":
            talks.append(tuple(rest))
        elif kind == "asked":
            asked.add(rest[0])
        elif kind == "host":
            seen.host = seen.host or not seen.answered("host-name")
        elif kind == "doubt":
            seen.doubt(*rest)
        elif kind == "run":
            argv, cwd, env_ok, for_git = rest
            expected += child_call(seen, argv, cwd, env_ok, root, dict(pair.split("=", 1) for pair in for_git))
    for to, local, port in talks:
        if not (local and port in own or to in own):
            to = to.replace("\0", "@")  # how strace writes an address that is no file
            seen.doubt("network", f"connected to {to}", to)
    if asked - seen.pids - {0}:
        seen.doubt("live", "asked about a process it did not start")
    if started < expected:
        seen.doubt("blind", f"{expected - started} Python process(es) ran without the hooks")
    return seen


# ---------------------------------------------------------------- running

def backend() -> str:
    """`strace` where it works, else `python`. NONSLOP_WATCH_BACKEND picks one, or `none`."""
    chosen = os.environ.get("NONSLOP_WATCH_BACKEND", "")
    if chosen in ("strace", "python", "none"):
        return chosen
    if sys.platform.startswith("linux") and shutil.which("strace"):
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):  # a container can forbid tracing
            tried = subprocess.run(["strace", "-qq", "-f", "-o", os.devnull, "true"], stdin=subprocess.DEVNULL,
                                   capture_output=True, timeout=10, check=False)
            if tried.returncode == 0:
                return "strace"
    return "python"


def gone(pid: int) -> bool:
    """Whether the process has ended. strace can leave out the last line of one that was killed."""
    try:
        return Path(f"/proc/{pid}/stat").read_text(errors="replace").rpartition(")")[2].split()[0] in "ZX"
    except OSError:
        return True


class Watch:
    """One watched run: start `wrap(argv)` with `env(...)`, wait for it, then call `finish(pid, cwd)`."""

    def __init__(self, root: Path, kind: str, trust: tuple[str, ...] = (), made: Iterable[str] = ()) -> None:
        self.root, self.kind = root, kind
        self.seen = Seen(trust=trust, made=set(made))
        self.folder = Path(tempfile.mkdtemp(prefix="nonslop-watch-"))
        self.seen.made.add(str(self.folder))
        self.log = self.folder / "strace.log"

    def wrap(self, argv: list[str]) -> list[str]:
        if self.kind != "strace":
            return argv
        # -DD: the watcher is neither the command's parent nor in its process group, so exit codes, signals and
        # `killpg` behave as without it. Reads through io_uring cannot be seen, so it is reported as not available,
        # as in most containers; Node.js, which asks for it at every start, then does without.
        return ["strace", "-DD", "-f", "-q", "-y", "-s", "4096", "--seccomp-bpf", "-e", "signal=none", "-e",
                "trace=" + ",".join("?" + name for name in SYSCALLS), "-e", "inject=?io_uring_setup:error=ENOSYS",
                "-o", str(self.log), "--", *argv]

    def env(self, env: dict[str, str]) -> dict[str, str]:
        if self.kind != "python":
            return env
        path = os.pathsep.join(filter(None, (str(HOOKS), env.get("PYTHONPATH"))))
        return {**env, "PYTHONPATH": path, "NONSLOP_WATCH_LOG": str(self.folder)}

    def finish(self, pid: int, cwd: Path) -> Seen:
        """What the ended command `pid`, started in `cwd`, used."""
        if self.kind == "python":
            from_hooks(self.folder, str(self.root), self.seen)
        elif self.kind == "strace":
            self._read_trace(Strace(pid, str(cwd), self.seen))
        else:
            self.seen.doubt("blind", "nothing watched the run (NONSLOP_WATCH_BACKEND=none)")
        return self.seen.settle()

    def _read_trace(self, reader: Strace) -> None:
        until, rest, quiet = time.monotonic() + GRACE_S, "", 0
        try:
            with self.log.open(encoding="utf-8", errors="surrogateescape") as handle:
                while reader.alive:
                    if chunk := handle.read(1 << 22):
                        lines = (rest + chunk).split("\n")
                        rest = lines.pop()
                        reader.feed(lines)
                        quiet = 0
                    elif quiet > 10:
                        reader.alive = {pid for pid in reader.alive if not gone(pid)}
                        quiet = 0
                    elif time.monotonic() > until:
                        self.seen.doubt("blind", f"{len(reader.alive)} process(es) still ran after the command ended")
                        break
                    else:
                        quiet += 1
                        time.sleep(0.02)
        except OSError as error:
            self.seen.doubt("blind", f"no trace was written: {error}")

    def close(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)
