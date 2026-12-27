"""Makes one run of the code under test repeatable and harmless: clock, randomness, environment, output, files, effects.

install() patches the standard library once per process, before the project is imported. The patches do nothing until
`guard.active` is set, so the runner itself can go on using the real clock.
"""
import datetime
import errno
import io
import logging
import os
import random
import selectors
import shutil
import sys
import time
import uuid
import warnings
from typing import Any

START = 1_600_000_000.0
READS_BEFORE_TICK = 1000
ENVIRONMENT = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LANG": "C.UTF-8", "TZ": "UTC", "USER": "user"}
real_perf_counter = time.perf_counter
real_thread_time = time.thread_time  # process_time goes in steps of milliseconds while an ITIMER_PROF is running
real_datetime, real_date = datetime.datetime, datetime.date

PATH_EVENTS = {"os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.link", "os.symlink", "os.truncate", "os.chmod",
               "os.chown", "os.utime", "os.setxattr", "os.removexattr", "sqlite3.connect"}
OUTSIDE_EVENTS = {"subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.forkpty",
                  "os.kill", "os.killpg", "pty.spawn", "signal.pthread_kill", "socket.connect", "socket.bind",
                  "socket.sendto", "socket.sendmsg", "socket.getaddrinfo", "socket.gethostbyname",
                  "socket.gethostbyaddr", "socket.getnameinfo", "urllib.Request", "http.client.connect",
                  "ftplib.connect", "smtplib.connect", "imaplib.open", "poplib.connect", "telnetlib.Telnet.open",
                  "webbrowser.open"}
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


class BlockedEffect(PermissionError):
    """The code tried to reach something outside its own directory; the attempt is recorded instead."""


class WaitsForever(RuntimeError):
    """An event loop has nothing left to wait for."""


class Guard:
    """State of the controlled world for the case that runs now."""

    def __init__(self) -> None:
        self.active = False
        self.root = ""
        self.clock, self.reads = START, 0
        self.entropy = random.Random(0)
        self.effects: list[tuple] = []
        self.files_changed = False
        self.project_files: set[str] = set()
        self.own_files: set[int] = set()

    def now(self) -> float:
        self.reads += 1
        if self.reads > READS_BEFORE_TICK:
            self.clock += 1.0
        return self.clock

    def inside(self, path: Any) -> bool:
        if isinstance(path, bytes):
            path = os.fsdecode(path)
        if not isinstance(path, (str, os.PathLike)):
            return True
        full = os.path.realpath(path)
        return full == self.root or full.startswith(self.root + os.sep)

    def refuse(self, event: str, args: tuple) -> None:
        self.effects.append((event, *args))
        raise BlockedEffect(f"{event} is not run during a comparison")


guard = Guard()


def audit(event: str, args: tuple) -> None:
    if not guard.active:
        return
    if event == "open":
        path, _, flags = args
        if isinstance(path, int):
            if path in guard.own_files:  # reading the pipe of the comparison itself would wait forever
                raise OSError(errno.EBADF, os.strerror(errno.EBADF))
            return
        writes = isinstance(flags, int) and flags & WRITE_FLAGS
        if writes and guard.inside(path):
            guard.files_changed = True
        elif writes and os.fspath(path) not in ("/dev/null", b"/dev/null"):
            guard.refuse(event, (os.fspath(path), "write"))
        elif not writes and os.fsdecode(path).startswith(("/dev/", "/proc/")) and os.fsdecode(path) != "/dev/null":
            guard.refuse(event, (os.fspath(path), "read"))
    elif event in PATH_EVENTS:
        named = [a for a in args if isinstance(a, (str, bytes, os.PathLike)) and a != ":memory:"]
        if all(guard.inside(path) for path in named):
            guard.files_changed = True
        else:
            guard.refuse(event, tuple(os.fspath(path) for path in named))
    elif event in OUTSIDE_EVENTS:
        plain = tuple(a for a in args if isinstance(a, (str, bytes, int, float, tuple, list)))
        guard.refuse(event, (args[1],) if event == "subprocess.Popen" else plain)
    elif event == "os.chdir":
        guard.files_changed = True


def switched(real: Any, controlled: Any) -> Any:
    def call(*args: Any, **kwargs: Any) -> Any:
        return controlled(*args, **kwargs) if guard.active else real(*args, **kwargs)
    call.__name__ = call.__qualname__ = real.__name__
    return call


def install_clock() -> None:
    for name, zero in (("time", 0), ("monotonic", START), ("perf_counter", START), ("process_time", START),
                       ("thread_time", START)):
        setattr(time, name, switched(getattr(time, name), lambda zero=zero: guard.now() - zero))
        setattr(time, name + "_ns", switched(
            getattr(time, name + "_ns"), lambda zero=zero: round((guard.now() - zero) * 10**9)))

    def sleep(seconds: float) -> None:
        if seconds < 0:
            raise ValueError("sleep length must be non-negative")
        guard.clock += seconds
    os.times = switched(os.times, lambda: os.times_result((0.0, 0.0, 0.0, 0.0, guard.now())))
    time.sleep = switched(time.sleep, sleep)
    for name in ("localtime", "gmtime", "ctime"):
        real = getattr(time, name)
        setattr(time, name, switched(real, lambda seconds=None, real=real: real(
            guard.now() if seconds is None else seconds)))
    strftime, asctime = time.strftime, time.asctime
    time.strftime = switched(strftime, lambda form, t=None: strftime(form, t or time.localtime()))
    time.asctime = switched(asctime, lambda t=None: asctime(t or time.localtime()))


def install_dates() -> None:
    class DateMeta(type):
        real: type

        def __instancecheck__(cls, value: Any) -> bool:
            return isinstance(value, cls.real)

        def __subclasscheck__(cls, other: type) -> bool:
            return issubclass(other, cls.real)

        def __eq__(cls, other: object) -> bool:
            return other is cls or other is cls.real

        def __hash__(cls) -> int:
            return hash(cls.real)

    class date(real_date, metaclass=DateMeta):
        real = real_date

        @classmethod
        def today(cls) -> datetime.date:
            return cls.fromtimestamp(time.time())

        def __repr__(self) -> str:
            return "datetime." + super().__repr__()

    class datetime_(real_datetime, metaclass=DateMeta):
        real = real_datetime

        @classmethod
        def now(cls, tz: datetime.tzinfo | None = None) -> datetime.datetime:
            return cls.fromtimestamp(time.time(), tz)

        @classmethod
        def today(cls) -> datetime.datetime:
            return cls.fromtimestamp(time.time())

        @classmethod
        def utcnow(cls) -> datetime.datetime:
            return cls.fromtimestamp(time.time(), datetime.UTC).replace(tzinfo=None)

        def __repr__(self) -> str:
            return "datetime." + super().__repr__()

    datetime_.__name__ = datetime_.__qualname__ = "datetime"
    date.__qualname__ = "date"
    date.__module__ = datetime_.__module__ = "datetime"
    datetime.date, datetime.datetime = date, datetime_


def install_selector() -> None:
    """Waiting for a timeout moves the controlled clock instead of sleeping, so asyncio programs run at once."""
    class InstantSelector(selectors.DefaultSelector):
        def select(self, timeout: float | None = None) -> list:
            if not guard.active:
                return super().select(timeout)
            ready = super().select(0)
            if ready:
                return ready
            if timeout is None:
                raise WaitsForever("the event loop waits for something that cannot happen in a comparison")
            guard.clock += max(timeout, 0)
            return ready
    selectors.DefaultSelector = InstantSelector


def install_randomness() -> None:
    urandom = switched(os.urandom, lambda size: guard.entropy.randbytes(size))
    os.urandom = urandom
    random.__dict__.update(_urandom=urandom)

    class Random(random.Random):
        def seed(self, a: Any = None, version: int = 2) -> None:
            super().seed(guard.entropy.getrandbits(64) if a is None and guard.active else a, version)

    Random.__module__, Random.__qualname__ = "random", "Random"
    shared = Random()
    for name, value in list(vars(random).items()):
        if getattr(value, "__self__", None) is random._inst:
            setattr(random, name, getattr(shared, name))
    random.Random, random._inst = Random, shared
    uuid.__dict__.update(_generate_time_safe=None, _UuidCreate=None, _node=0x020000000001)


def install_output() -> tuple[io.TextIOWrapper, io.TextIOWrapper]:
    streams = [io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="backslashreplace", newline="",
                                write_through=True) for _ in range(2)]

    def show(message: Warning | str, category: type, filename: str, lineno: int, *_: Any) -> None:
        frame = sys._getframe()
        while frame and frame.f_code.co_filename in (__file__, warnings.__file__):
            frame = frame.f_back
        if frame and frame.f_code.co_filename in guard.project_files:
            guard.effects.append(("warning", category.__name__, str(message)))
    warnings.simplefilter("always")
    warnings.showwarning = show

    class Records(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            guard.effects.append(("log", record.levelname, record.name, record.getMessage()))
    logging.getLogger().addHandler(Records())
    return streams[0], streams[1]


def written(stream: io.TextIOWrapper) -> str:
    """What the code printed since the last call."""
    buffer: Any = stream.buffer  # the BytesIO of install_output
    if not buffer.tell():
        return ""
    text = buffer.getvalue().decode("utf-8", "backslashreplace")
    stream.seek(0)
    stream.truncate(0)
    return text


class World:
    """One controlled world per process; begin() starts a case, end() cleans up after it."""

    def __init__(self) -> None:
        time.tzset()
        install_clock()
        install_dates()
        install_randomness()
        install_selector()
        self.out, self.err = install_output()
        self.real_streams = sys.stdin, sys.stdout, sys.stderr
        sys.addaudithook(audit)

    def enter(self, root: str) -> None:
        """From here on the code sees the controlled streams and environment, and `root` as its own directory."""
        os.makedirs(root, exist_ok=True)
        guard.root = os.path.realpath(root)
        guard.own_files = {int(name) for name in os.listdir("/proc/self/fd")} if os.path.isdir("/proc/self/fd") \
            else {0, 1, 2}
        os.environ.clear()
        os.environ.update(ENVIRONMENT)
        time.tzset()
        sys.stdout, sys.stderr = self.out, self.err
        os.chdir(guard.root)

    def begin(self, seed: int) -> None:
        guard.clock, guard.reads = START, 0
        guard.entropy.seed(seed)
        random.seed(seed)
        self.following = random.random()
        random.seed(seed)
        guard.effects = []
        sys.stdin, sys.argv = io.StringIO(""), ["program"]
        guard.active = True

    def next_step(self) -> None:
        guard.clock, guard.reads = guard.clock + 1.5, 0

    def output(self) -> tuple[str, str]:
        return written(self.out), written(self.err)

    def end(self) -> tuple:
        """Stops the case; returns the files and environment changes it left behind, and removes them."""
        guard.active = False
        if sys.stdout is not self.out or sys.stderr is not self.err:
            sys.stdout, sys.stderr = self.out, self.err
            guard.effects.append(("sys.stdout or sys.stderr left replaced",))
        left = ()
        if guard.files_changed:
            guard.files_changed = False
            os.chdir(guard.root)
            left = tuple(sorted(tree(guard.root)))
            for name in os.listdir(guard.root):
                path = os.path.join(guard.root, name)
                shutil.rmtree(path) if os.path.isdir(path) and not os.path.islink(path) else os.remove(path)
        if len(os.environ) != len(ENVIRONMENT) or dict(os.environ) != ENVIRONMENT:
            left += tuple(("environment", *item) for item in sorted(os.environ.items()) if item not in
                          ENVIRONMENT.items())
            os.environ.clear()
            os.environ.update(ENVIRONMENT)
        following = random.random()  # tells code that uses up shared random numbers from code that does not
        return left if following == self.following else (*left, ("next shared random number", following))


def tree(root: str) -> list[tuple]:
    """Every file below root with its content, for comparing what two runs left behind."""
    found = []
    for folder, folders, files in os.walk(root):
        for name in folders:
            found.append((os.path.relpath(os.path.join(folder, name), root), "directory"))
        for name in files:
            path = os.path.join(folder, name)
            if os.path.islink(path) or not os.path.isfile(path):
                found.append((os.path.relpath(path, root), "special"))
                continue
            with open(path, "rb") as handle:
                found.append((os.path.relpath(path, root), handle.read(100_000)))
    return found
