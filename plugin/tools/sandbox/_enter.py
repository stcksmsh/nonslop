"""Runs one command in fresh Linux namespaces. Started by sandbox.py as `python3 -I -S _enter.py <spec-fd> <status-fd>`.

Uses the standard library and raw system calls, so it needs no helper program and no root. It writes "ok" to the status
fd once the box is closed, or the reason it could not close it; the command never starts in the second case.

Also runs inside bubblewrap, as its first process, as `_enter.py inside <settings> <status-fd> -- <cmd...>`, and in a
container that allows no namespaces as `_enter.py container <settings> <uid> <status-fd> -- <cmd...>`.
"""
import ctypes
import json
import os
import re
import resource
import signal
import socket
import struct
import sys
import threading
from contextlib import suppress

LIBC = ctypes.CDLL(None, use_errno=True)
LIBC.syscall.restype = ctypes.c_long

NEWNS, NEWCGROUP, NEWUTS, NEWIPC = 0x20000, 0x2000000, 0x4000000, 0x8000000
NEWUSER, NEWPID, NEWNET = 0x10000000, 0x20000000, 0x40000000
MS_NOSUID, MS_NODEV, MS_NOEXEC, MS_BIND, MS_REC, MS_PRIVATE = 2, 4, 8, 4096, 16384, 1 << 18
MNT_DETACH = 2
RDONLY, NOSUID, NODEV = 1, 2, 4
PR_SET_PDEATHSIG, PR_CAPBSET_DROP, PR_SET_NO_NEW_PRIVS, PR_SET_SECCOMP = 1, 24, 38, 22
PR_SET_DUMPABLE, PR_SET_CHILD_SUBREAPER = 4, 36
PIVOT_ROOT = {"x86_64": 155, "aarch64": 41}
MOUNT_SETATTR = 442  # same number on every architecture

# Kernel surfaces no build or test needs: keyrings (not namespaced), eBPF, perf, userfaultfd, io_uring, kernel modules,
# file handles, and the mount and namespace calls.
DENIED = {
    "x86_64": (0xC000003E, 41, 56, [250, 248, 249, 321, 298, 323, 425, 426, 427, 246, 320, 175, 313, 304, 165, 166, 155,
                                308, 272, 428, 429, 430, 431, 432, 433, 442]),
    "aarch64": (0xC00000B7, 198, 220, [219, 217, 218, 280, 241, 282, 425, 426, 427, 104, 294, 105, 273, 265, 40, 39, 41,
                                  268, 97, 428, 429, 430, 431, 432, 433, 442]),
}
# Unix, IPv4, IPv6 and netlink. Others (vsock above all) are not confined by a network namespace.
SOCKET_FAMILIES = (1, 2, 10, 16)
SETUID, CREATES = 0o4000, 0o100 | 0x400000  # O_CREAT, and the bit that only O_TMPFILE has
# {call: argument with the file mode}, and the same for calls that read it only when their flags, the argument before
# it, say that they create a file.
MODE_CALLS = {"x86_64": ({90: 1, 91: 1, 268: 2, 452: 2, 85: 1, 133: 1, 259: 2}, {2: 2, 257: 3}),
              "aarch64": ({52: 1, 53: 2, 452: 2, 33: 2}, {56: 3})}
MEMFD_CREATE = {"x86_64": 319, "aarch64": 279}


def seccomp_filter(machine: str, *, network: bool = True, hidden_memory: bool = True) -> bytes:
    """`network=False` leaves unix sockets only, for a box without a network namespace. `hidden_memory=False` refuses
    files in memory that no process shows as its own, for a box whose memory is only watched."""
    arch, socket_nr, clone_nr, denied = DENIED[machine]
    allow, eperm, nosys, nofamily = 0x7FFF0000, 0x00050001, 0x00050000 | 38, 0x00050000 | 97

    def stmt(code: int, k: int) -> bytes:
        return struct.pack("=HBBI", code, 0, 0, k)

    def jump(code: int, k: int, yes: int, no: int) -> bytes:
        return struct.pack("=HBBI", code, yes, no, k)

    load, equal, at_least, any_bit, ret = 0x20, 0x15, 0x35, 0x45, 0x06

    def refuse_bits(number: int, *tests: tuple[int, int]) -> list[bytes]:
        """Refuses the call when every (argument, bits) has one of its bits set."""
        body: list[bytes] = []
        for left, (argument, bits) in enumerate(reversed(tests)):
            body = [stmt(load, 16 + 8 * argument), jump(any_bit, bits, 0, 2 * left + 1)] + body
        return [jump(equal, number, 0, len(body) + 2), *body, stmt(ret, eperm), stmt(load, 0)]

    prog = [stmt(load, 4), jump(equal, arch, 1, 0), stmt(ret, eperm), stmt(load, 0),
            jump(at_least, 0x40000000, 0, 1), stmt(ret, eperm)]  # the x32 call numbers would bypass the list
    for number in denied:
        prog += [jump(equal, number, 0, 1), stmt(ret, eperm)]
    # clone3 and openat2 hide what they ask for behind a pointer. "No such call" makes programs use the older ones.
    for number in (435, 437) if hidden_memory else (435, 437, MEMFD_CREATE[machine]):
        prog += [jump(equal, number, 0, 1), stmt(ret, nosys)]
    # A new user namespace would hand back rights over the kernel.
    prog += refuse_bits(clone_nr, (0, NEWUSER))
    # What the box writes belongs to the user who started it, so a setuid file would let others act as that user.
    always, creating = MODE_CALLS[machine]
    for number, mode in always.items():
        prog += refuse_bits(number, (mode, SETUID))
    for number, mode in creating.items():
        prog += refuse_bits(number, (mode - 1, CREATES), (mode, SETUID))
    prog += [jump(equal, socket_nr, 1, 0), stmt(ret, allow), stmt(load, 16)]
    for family in SOCKET_FAMILIES if network else (1,):
        prog += [jump(equal, family, 0, 1), stmt(ret, allow)]
    prog.append(stmt(ret, nofamily))
    return b"".join(prog)


def check(result: int, what: str) -> None:
    if result != 0:
        err = ctypes.get_errno()
        raise OSError(err, f"{what}: {os.strerror(err)}")


def mount(source: str, target: str, kind: str | None, flags: int, data: str | None = None) -> None:
    check(LIBC.mount(source.encode(), target.encode(), kind.encode() if kind else None, ctypes.c_ulong(flags),
                     data.encode() if data else None), f"mount {target}")


def set_flags(target: str, flags: int, recursive: bool = True) -> None:
    attr = struct.pack("=QQQQ", flags, 0, 0, 0)
    check(LIBC.syscall(MOUNT_SETATTR, -100, target.encode(), 0x8000 if recursive else 0, attr, len(attr)),
          f"protect {target}")


def touch(path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a"):
        pass


def bind(source: str, target: str, writable: bool = False) -> None:
    if os.path.isdir(source):
        os.makedirs(target, exist_ok=True)
    else:
        touch(target)
    mount(source, target, None, MS_BIND | MS_REC)
    set_flags(target, NOSUID | NODEV | (0 if writable else RDONLY))


def write(path: str, text: str) -> None:
    with open(path, "w") as f:
        f.write(text)


def loopback_up() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        request = struct.pack("16sH14x", b"lo", 1 | 64)  # IFF_UP | IFF_RUNNING
        libc_ioctl = LIBC.ioctl
        check(libc_ioctl(s.fileno(), ctypes.c_ulong(0x8914), request), "bring up loopback")


def add_devices(root: str) -> None:
    for name in ("null", "zero", "full", "random", "urandom"):
        touch(f"{root}/dev/{name}")
        mount(f"/dev/{name}", f"{root}/dev/{name}", None, MS_BIND)
        # The node is the machine's own, and root's box is its owner. Writing to the device still works.
        set_flags(f"{root}/dev/{name}", NOSUID | RDONLY)
    os.makedirs(f"{root}/dev/pts")
    mount("devpts", f"{root}/dev/pts", "devpts", MS_NOSUID | MS_NOEXEC, "newinstance,ptmxmode=0666,mode=620")
    for link, target in (("ptmx", "pts/ptmx"), ("fd", "/proc/self/fd"), ("stdin", "/proc/self/fd/0"),
                         ("stdout", "/proc/self/fd/1"), ("stderr", "/proc/self/fd/2")):
        os.symlink(target, f"{root}/dev/{link}")


def add_throwaway(root: str, source: str, target: str, upper: str) -> None:
    """Lays a writable layer over `source` at `target`; the layer lives in `upper` and dies with it."""
    # The lower directory is bound to a fixed name first: a ':' or ',' in its path would split the options.
    lower, store = root + "/.lower", root + "/.upper"
    for path in (lower, store, target):
        os.makedirs(path, exist_ok=True)
    mount(source, lower, None, MS_BIND | MS_REC)
    mount(upper, store, None, MS_BIND)
    mount("overlay", target, "overlay", MS_NOSUID | MS_NODEV,
          f"lowerdir={lower},upperdir={store}/up,workdir={store}/work,userxattr")
    check(LIBC.umount2(store.encode(), MNT_DETACH), "detach the overlay store")
    check(LIBC.umount2(lower.encode(), MNT_DETACH), "detach the overlay source")


def add_proc(root: str) -> None:
    os.makedirs(root + "/proc", exist_ok=True)
    mount("proc", root + "/proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC)
    # Host root stays root for the machine's settings in here whatever the namespace says.
    set_flags(root + "/proc", RDONLY)


def cover(root: str, paths: list[str]) -> None:
    """Puts an empty file or directory over each path."""
    os.makedirs(root + "/.empty/dir")
    touch(root + "/.empty/file")
    for path in paths:
        mount(f"{root}/.empty/{'dir' if os.path.isdir(path) else 'file'}", root + path, None, MS_BIND)
        set_flags(root + path, NOSUID | NODEV | RDONLY)


def build_root(spec: dict) -> None:
    root = spec["root"]
    mount("none", "/", None, MS_REC | MS_PRIVATE)
    mount("tmpfs", root, "tmpfs", MS_NOSUID | MS_NODEV, "mode=755,size=16m")
    for path in spec["readonly"]:
        if os.path.islink(path):
            os.makedirs(os.path.dirname(root + path), exist_ok=True)
            os.symlink(os.readlink(path), root + path)
        else:
            bind(path, root + path)
    cover(root, spec["hidden"])
    for path, text in spec["files"].items():
        touch(root + path)
        write(root + path, text)
    add_devices(root)
    for path, size in (("/dev/shm", "512m"), ("/tmp", spec["tmp_size"]), ("/run", "16m"), ("/var/tmp", "512m")):
        os.makedirs(root + path, exist_ok=True)
        mount("tmpfs", root + path, "tmpfs", MS_NOSUID | MS_NODEV, f"mode=1777,size={size}")
    for item in spec["writable"]:
        if item.get("upper"):
            add_throwaway(root, item["source"], root + item["target"], item["upper"])
        else:
            bind(item["source"], root + item["target"], writable=True)
    for source, target in spec["locked"]:
        mount(source, root + target, None, MS_BIND | MS_REC)
        set_flags(root + target, NOSUID | NODEV | RDONLY)
    if spec.get("proxy_socket"):
        touch(root + "/run/nonslop.sock")
        mount(spec["proxy_socket"], root + "/run/nonslop.sock", None, MS_BIND)
    add_proc(root)
    set_flags(root, RDONLY, recursive=False)
    os.chdir(root)
    check(LIBC.syscall(PIVOT_ROOT[os.uname().machine], b".", b"."), "change root")
    check(LIBC.umount2(b".", MNT_DETACH), "leave the host's files")
    os.chdir("/")


def limit(kind: int, value: int) -> None:
    hard = resource.getrlimit(kind)[1]
    value = value if hard == resource.RLIM_INFINITY else min(value, hard)
    resource.setrlimit(kind, (value, value))


def set_limits(limits: dict[str, int]) -> None:
    os.nice(10)
    limit(resource.RLIMIT_CORE, 0)
    limit(resource.RLIMIT_FSIZE, limits["file"])
    limit(resource.RLIMIT_DATA, limits["memory"])
    limit(resource.RLIMIT_NPROC, limits["processes"])


def drop_rights(filter_bytes: bytes) -> None:
    for cap in range(64):
        LIBC.prctl(PR_CAPBSET_DROP, cap, 0, 0, 0)
    header = struct.pack("=Ii", 0x20080522, 0)
    check(LIBC.capset(header, struct.pack("=6I", *[0] * 6)), "drop capabilities")
    check(LIBC.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), "set no_new_privs")
    buffer = ctypes.create_string_buffer(filter_bytes, len(filter_bytes))
    program = struct.pack("@HP", len(filter_bytes) // 8, ctypes.addressof(buffer))
    check(LIBC.prctl(PR_SET_SECCOMP, 2, program, 0, 0), "install the call filter")


def relay(source: socket.socket, sink: socket.socket) -> None:
    try:
        while data := source.recv(65536):
            sink.sendall(data)
    except OSError:
        pass  # either side may hang up at any time
    finally:
        with suppress(OSError):  # already closed
            sink.shutdown(socket.SHUT_WR)


def forward(listener: socket.socket, path: str) -> None:
    """Carries connections to a local port over the unix socket of the download proxy outside."""
    while True:
        client = listener.accept()[0]
        outside = socket.socket(socket.AF_UNIX)
        try:
            outside.connect(path)
        except OSError:
            client.close()
            outside.close()
            continue
        for pair in ((client, outside), (outside, client)):
            threading.Thread(target=relay, args=pair, daemon=True).start()


def start_forwarder(path: str, port: int) -> int:
    listener = socket.create_server(("127.0.0.1", port), backlog=128)
    pid = os.fork()
    if pid == 0:
        null = os.open("/dev/null", os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        forward(listener, path)
        os._exit(0)
    listener.close()
    return pid


def execute(cmd: list[str], cwd: str, env: dict[str, str]) -> None:
    try:
        os.chdir(cwd)
        os.execvpe(cmd[0], cmd, env)
    except FileNotFoundError:
        os.write(2, f"{cmd[0]}: not found\n".encode())
        os._exit(127)
    except OSError as e:
        os.write(2, f"{cmd[0]}: {e.strerror}\n".encode())
        os._exit(126)


def exit_code(status: int) -> int:
    code = os.waitstatus_to_exitcode(status)
    return code if code >= 0 else 128 - code


def total(field: str, text: str) -> int:
    return sum(map(int, re.findall(rf"^{field}:\s*(\d+)", text, re.M)))


def usage() -> tuple[dict[str, int], int]:
    """({process: its bytes of memory}, number of processes and threads) of the whole box."""
    memory, count = {}, 0
    for pid in filter(str.isdigit, os.listdir("/proc")):
        with suppress(OSError):  # gone
            text = read(f"/proc/{pid}/status")
            count += total("Threads", text)
            memory[pid] = total("Rss(?:Anon|Shmem)", text) << 10
    return memory, count


def exact(memory: dict[str, int]) -> int:
    """The processes' memory with a page that several share counted once. Slower, so asked only near the limit."""
    shares = 0
    for pid, whole in memory.items():
        try:
            shares += total("Pss_(?:Anon|Shmem)", read(f"/proc/{pid}/smaps_rollup")) << 10
        except PermissionError:  # a process can close itself to this look, and then counts in full
            shares += whole
        except OSError:
            pass  # gone
    return shares


def in_files() -> int:
    """Memory held by files in the box's memory filesystems and by System V segments."""
    held = {}
    for path in ("/tmp", "/var/tmp", "/run", "/dev/shm"):
        there = os.statvfs(path)
        held[os.stat(path).st_dev] = (there.f_blocks - there.f_bfree) * there.f_frsize
    segments = [line.split() for line in read("/proc/sysvipc/shm").splitlines()[1:]]
    return sum(held.values()) + sum(int(fields[14]) for fields in segments)


def read(path: str) -> str:
    with open(path) as f:
        return f.read()


def exceeded(limits: dict[str, int], watch: list[str]) -> str:
    memory, count = usage()
    if "processes" in watch and count > limits["processes"]:
        return f"more than {limits['processes']} processes and threads"
    if "memory" in watch:
        files = in_files()
        if sum(memory.values()) + files > limits["memory"] and exact(memory) + files > limits["memory"]:
            return f"more than {limits['memory'] >> 20} MB of memory in all"
    return ""


def supervise(cmd: list[str], cwd: str, env: dict[str, str], limits: dict[str, int], watch: list[str]) -> None:
    """Process 1 of the box: starts the command, reaps, and takes every other process along when it ends. `watch` names
    the limits that no control group holds here; the box ends when it is found over one."""
    LIBC.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0)  # else the command, which is the same user, could stop or change this one
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGCHLD})
    main = os.fork()
    if main == 0:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGCHLD})
        os.setsid()
        execute(cmd, cwd, env)
    while True:
        while (ended := os.waitpid(-1, os.WNOHANG))[0]:
            if ended[0] == main:
                os._exit(exit_code(ended[1]))
        if not watch:
            signal.sigwait({signal.SIGCHLD})
        elif why := exceeded(limits, watch):
            os.kill(-1, signal.SIGKILL)
            os.write(2, f"\nsandbox: stopped, the command used {why}\n".encode())
            os._exit(137)
        else:
            signal.sigtimedwait({signal.SIGCHLD}, 0.1)


def first_process(spec: dict, status_fd: int) -> None:
    LIBC.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
    try:
        loopback_up()
        LIBC.sethostname(b"sandbox", 7)
        build_root(spec)
        set_limits(spec["limits"])
        drop_rights(seccomp_filter(os.uname().machine, hidden_memory="memory" not in spec["watch"]))
        if spec.get("proxy_socket"):
            start_forwarder("/run/nonslop.sock", spec["proxy_port"])
    except (OSError, KeyError) as e:
        os.write(status_fd, str(e).encode())
        os._exit(1)
    os.write(status_fd, b"ok")
    os.close(status_fd)
    supervise(spec["cmd"], spec["cwd"], spec["env"], spec["limits"], spec["watch"])


def inside_bubblewrap(settings: dict, status_fd: int, cmd: list[str]) -> None:
    try:
        set_limits(settings["limits"])
        if settings["port"]:
            start_forwarder("/run/nonslop.sock", settings["port"])
    except OSError as e:
        os.write(status_fd, str(e).encode())
        os._exit(1)
    os.write(status_fd, b"ok")
    os.close(status_fd)
    supervise(cmd, os.getcwd(), dict(os.environ), settings["limits"], settings["watch"])


def adopt_orphans() -> None:
    """Processes whose parent died become this one's, to be reaped. Many containers have no init that does it."""
    LIBC.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)


def become(uid: int) -> None:
    os.setgroups([])
    os.setresgid(uid, uid, uid)
    os.setresuid(uid, uid, uid)


def in_container(settings: dict, uid: int, status_fd: int, cmd: list[str]) -> None:
    try:
        for cap in range(64):
            LIBC.prctl(PR_CAPBSET_DROP, cap, 0, 0, 0)
        become(uid)
        LIBC.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
        set_limits(settings["limits"])
        drop_rights(seccomp_filter(os.uname().machine, network=settings["network"]))
    except (OSError, KeyError) as e:
        os.write(status_fd, str(e).encode())
        os._exit(1)
    os.write(status_fd, b"ok")
    os.close(status_fd)
    execute(cmd, os.getcwd(), dict(os.environ))


def main() -> None:
    if sys.argv[1] == "container":
        in_container(json.loads(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), sys.argv[6:])
    if sys.argv[1] == "sweep":
        become(int(sys.argv[2]))
        with suppress(ProcessLookupError):  # nothing was left running
            os.kill(-1, signal.SIGKILL)  # everything this user may signal, in one step a fork bomb cannot outrun
        os._exit(0)
    if sys.argv[1] == "inside":
        inside_bubblewrap(json.loads(sys.argv[2]), int(sys.argv[3]), sys.argv[5:])
    with os.fdopen(int(sys.argv[1])) as f:
        spec = json.load(f)
    status_fd = int(sys.argv[2])
    os.set_inheritable(status_fd, False)
    LIBC.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
    try:
        write("/proc/self/oom_score_adj", "1000")
        for group in spec["cgroups"]:
            write(f"{group}/cgroup.procs", str(os.getpid()))
        uid, gid = os.getuid(), os.getgid()
        LIBC.syscall({"x86_64": 250, "aarch64": 219}[os.uname().machine], 1, 0, 0, 0, 0)  # leave the session keyring
        check(LIBC.unshare(NEWUSER | NEWNS | NEWPID | NEWNET | NEWIPC | NEWUTS | NEWCGROUP), "create namespaces")
        write("/proc/self/setgroups", "deny")
        write("/proc/self/uid_map", f"1000 {uid} 1")
        write("/proc/self/gid_map", f"1000 {gid} 1")
    except (OSError, KeyError) as e:
        os.write(status_fd, str(e).encode())
        os._exit(1)
    child = os.fork()
    if child == 0:
        first_process(spec, status_fd)
    os.close(status_fd)
    os._exit(exit_code(os.waitpid(child, 0)[1]))


if __name__ == "__main__":
    main()
