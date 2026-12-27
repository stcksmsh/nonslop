"""File change notices without administrator rights: inotify, FSEvents, ReadDirectoryChangesW.

All three give the same thing: `drain()` returns the paths that may have changed since the last call, or None when
notices were lost and everything has to be looked at again. A notice is only a hint; the caller compares the file.
A watcher that cannot promise it saw everything says None.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import errno
import os
import struct
import sys
import threading
import time
from collections import deque

MARK = ".nonslop-undo-mark-"


class Unavailable(Exception):
    """This system has no change notices the tool can use."""


class ScanOnly:
    """No notices: every checkpoint looks at every file."""
    name = "full scan"
    per_directory = False

    def fileno(self) -> int:
        return -1

    def add_root(self, root: str) -> None:
        """Nothing to register."""

    def drain(self) -> set[str] | None:
        return None

    def close(self) -> None:
        """Nothing to release."""


IN_MODIFY, IN_ATTRIB, IN_CLOSE_WRITE = 0x2, 0x4, 0x8
IN_MOVED_FROM, IN_MOVED_TO, IN_CREATE, IN_DELETE, IN_DELETE_SELF = 0x40, 0x80, 0x100, 0x200, 0x400
IN_Q_OVERFLOW, IN_IGNORED, IN_ONLYDIR, IN_DONT_FOLLOW, IN_EXCL_UNLINK = 0x4000, 0x8000, 0x1000000, 0x2000000, 0x4000000
IN_ISDIR = 0x40000000
IN_MASK = (IN_MODIFY | IN_ATTRIB | IN_CLOSE_WRITE | IN_MOVED_FROM | IN_MOVED_TO | IN_CREATE | IN_DELETE
           | IN_DELETE_SELF | IN_ONLYDIR | IN_DONT_FOLLOW | IN_EXCL_UNLINK)
IN_HEAD = struct.Struct("iIII")


class Inotify:
    """One watch per directory. The kernel queues a notice before the writing call returns, so when a command has
    ended everything it did is already readable here: no waiting and no marker file is needed."""
    name = "inotify"
    per_directory = True

    def __init__(self) -> None:
        self.libc = ctypes.CDLL(None, use_errno=True)
        try:
            self.libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
            self.fd = self.libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        except AttributeError as error:
            raise Unavailable("the C library has no inotify") from error
        if self.fd < 0:
            raise Unavailable(os.strerror(ctypes.get_errno()))
        self.paths: dict[int, str] = {}
        self.ids: dict[str, int] = {}
        self.unwatched: set[str] = set()  # directories over the user's watch limit: looked at every time

    def fileno(self) -> int:
        return self.fd

    def add_root(self, root: str) -> None:
        """The scan adds every directory, the root included."""

    def add(self, directory: str) -> None:
        wd = self.libc.inotify_add_watch(self.fd, os.fsencode(directory), IN_MASK)
        if wd < 0:
            if ctypes.get_errno() not in (errno.ENOENT, errno.ENOTDIR, errno.EACCES, errno.ELOOP):
                self.unwatched.add(directory)
            return
        old = self.paths.get(wd)
        if old is not None and old != directory:
            self.ids.pop(old, None)
        self.paths[wd] = directory
        self.ids[directory] = wd
        self.unwatched.discard(directory)

    def has(self, directory: str) -> bool:
        return directory in self.ids

    def forget(self, directory: str) -> None:
        self.unwatched.discard(directory)
        wd = self.ids.pop(directory, None)
        if wd is not None and self.paths.get(wd) == directory:
            del self.paths[wd]
            self.libc.inotify_rm_watch(self.fd, wd)

    def forget_below(self, top: str) -> None:
        if top not in self.ids and top not in self.unwatched:
            return
        below = top + os.sep
        for directory in [d for d in self.ids if d == top or d.startswith(below)]:
            self.forget(directory)
        self.unwatched = {d for d in self.unwatched if d != top and not d.startswith(below)}

    def drain(self) -> set[str] | None:
        changed: set[str] = set(self.unwatched)
        lost = False
        while True:
            try:
                data = os.read(self.fd, 1 << 20)
            except BlockingIOError:
                return None if lost else changed
            pos, end = 0, len(data)
            while pos < end:
                wd, mask, _, length = IN_HEAD.unpack_from(data, pos)
                name = data[pos + 16:pos + 16 + length].rstrip(b"\0")
                pos += 16 + length
                if mask & IN_Q_OVERFLOW:
                    lost = True
                    continue
                directory = self.paths.get(wd)
                if directory is None:
                    continue
                if mask & IN_IGNORED:
                    if self.ids.get(directory) == wd:
                        del self.ids[directory]
                    del self.paths[wd]
                    changed.add(directory)
                    continue
                if not name:
                    changed.add(directory)
                    continue
                path = os.path.join(directory, os.fsdecode(name))
                changed.add(path)
                if mask & IN_ISDIR and mask & (IN_MOVED_FROM | IN_MOVED_TO | IN_CREATE | IN_DELETE):
                    # A watch follows a renamed directory; the path kept for it here would be the old one.
                    self.forget_below(path)

    def close(self) -> None:
        os.close(self.fd)


class Threaded:
    """A system thread hands paths over. `drain` first writes a marker file and waits for its own notice, so that
    every notice still on its way before it has arrived."""
    per_directory = False
    MARK_WAIT = 1.0

    def __init__(self, marks: str) -> None:
        self.marks = marks
        self.queue: deque[str | None] = deque()
        self.arrived = threading.Condition(threading.RLock())
        self.serial = 0

    def fileno(self) -> int:
        return -1

    def push(self, paths: list[str | None]) -> None:
        with self.arrived:
            self.queue.extend(paths)
            self.arrived.notify_all()

    def mark_dirs(self) -> list[str]:
        return [self.marks]

    def drain(self) -> set[str] | None:
        waiting = set()
        for directory in self.mark_dirs():
            self.serial += 1
            mark = os.path.join(os.path.realpath(directory), f"{MARK}{os.getpid()}-{self.serial}")
            try:
                with open(mark, "wb"):
                    waiting.add(mark)
                os.unlink(mark)
            except OSError:
                return self.take(lost=True)
        end = time.monotonic() + self.MARK_WAIT
        with self.arrived:
            while not waiting <= set(self.queue):
                left = end - time.monotonic()
                if left <= 0:
                    return self.take(lost=True)
                self.arrived.wait(left)
            return self.take(lost=False)

    def take(self, lost: bool) -> set[str] | None:
        with self.arrived:
            found = set(self.queue)
            self.queue.clear()
        if lost or None in found:
            return None
        return {path for path in found if path and MARK not in path}

    def close(self) -> None:
        """The threads are daemons and end with the process."""


class FSEvents(Threaded):
    """macOS. One stream over all roots and the marker folder, so the marker comes after earlier changes."""
    name = "FSEvents"
    FLAGS = 0x2 | 0x4 | 0x10  # no defer, watch the root itself, one notice per file
    LOST = 0x1 | 0x2 | 0x4 | 0x20  # must scan below, dropped by user or kernel, root changed

    def __init__(self, marks: str) -> None:
        super().__init__(marks)
        services = ctypes.util.find_library("CoreServices")
        foundation = ctypes.util.find_library("CoreFoundation")
        if not services or not foundation:
            raise Unavailable("CoreServices is missing")
        self.cs, self.cf = ctypes.CDLL(services), ctypes.CDLL(foundation)
        self.roots = [os.path.realpath(marks)]
        self.stream = None
        pointer = ctypes.c_void_p
        self.cf.CFStringCreateWithCString.restype = pointer
        self.cf.CFStringCreateWithCString.argtypes = [pointer, ctypes.c_char_p, ctypes.c_uint32]
        self.cf.CFArrayCreate.restype = pointer
        self.cf.CFArrayCreate.argtypes = [pointer, ctypes.POINTER(pointer), ctypes.c_long, pointer]
        self.cf.CFRunLoopGetCurrent.restype = pointer
        self.cs.FSEventStreamCreate.restype = pointer
        self.callback_type = ctypes.CFUNCTYPE(None, pointer, pointer, ctypes.c_size_t, ctypes.POINTER(ctypes.c_char_p),
                                              ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint64))
        self.cs.FSEventStreamCreate.argtypes = [pointer, self.callback_type, pointer, pointer, ctypes.c_uint64,
                                                ctypes.c_double, ctypes.c_uint32]
        self.cs.FSEventStreamScheduleWithRunLoop.argtypes = [pointer, pointer, pointer]
        for name in ("FSEventStreamStart", "FSEventStreamStop", "FSEventStreamInvalidate", "FSEventStreamRelease"):
            getattr(self.cs, name).argtypes = [pointer]
        self.callback = self.callback_type(self.on_events)
        self.restart()

    def on_events(self, _stream, _info, count, paths, flags, _ids) -> None:
        self.push([None if flags[i] & self.LOST else os.fsdecode(paths[i]) for i in range(count)])

    def add_root(self, root: str) -> None:
        if root not in self.roots:
            self.roots.append(root)
            self.restart()

    def restart(self) -> None:
        old = self.stream
        self.stream = None
        ready = threading.Event()
        threading.Thread(target=self.serve, args=(list(self.roots), ready), daemon=True).start()
        if not ready.wait(5) or self.stream is None:
            raise Unavailable("FSEvents did not start")
        if old is not None:
            self.cs.FSEventStreamStop(old)
            self.cs.FSEventStreamInvalidate(old)
            self.cs.FSEventStreamRelease(old)
        self.push([None])  # what happened between the two streams is unknown

    def serve(self, roots: list[str], ready: threading.Event) -> None:
        utf8 = 0x08000100
        texts = [self.cf.CFStringCreateWithCString(None, os.fsencode(root), utf8) for root in roots]
        array = self.cf.CFArrayCreate(None, (ctypes.c_void_p * len(texts))(*texts), len(texts), None)
        since_now = 0xFFFFFFFFFFFFFFFF
        stream = self.cs.FSEventStreamCreate(None, self.callback, None, array, since_now, 0.0, self.FLAGS)
        if stream:
            mode = ctypes.c_void_p.in_dll(self.cf, "kCFRunLoopDefaultMode")
            self.cs.FSEventStreamScheduleWithRunLoop(stream, self.cf.CFRunLoopGetCurrent(), mode)
            if self.cs.FSEventStreamStart(stream):
                self.stream = stream
        started = self.stream is not None
        ready.set()
        if started:
            self.cf.CFRunLoopRun()


class ReadDirectoryChanges(Threaded):
    """Windows. One recursive handle per root, each with a queue of its own, so each root gets a marker. It goes into
    .git where there is one, so that a build watching the project does not see it."""
    name = "ReadDirectoryChangesW"

    def __init__(self, marks: str) -> None:
        super().__init__(marks)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateFileW.restype = ctypes.c_void_p
        self.kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        self.kernel.ReadDirectoryChangesW.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p, ctypes.c_void_p]
        self.roots: list[str] = []

    def mark_dirs(self) -> list[str]:
        return [git if os.path.isdir(git := os.path.join(root, ".git")) else root for root in self.roots]

    def add_root(self, root: str) -> None:
        if root in self.roots:
            return
        list_directory, share_all, open_existing, backup_semantics = 0x1, 0x7, 3, 0x02000000
        handle = self.kernel.CreateFileW(root, list_directory, share_all, None, open_existing, backup_semantics, None)
        if handle in (None, ctypes.c_void_p(-1).value):
            raise Unavailable(f"cannot watch {root}: error {ctypes.get_last_error()}")
        self.roots.append(root)
        threading.Thread(target=self.serve, args=(root, handle), daemon=True).start()
        self.push([None])  # the kernel's queue starts with the thread's first read

    def serve(self, root: str, handle: int) -> None:
        # names, attributes, size, last write, creation, security
        what = 0x1 | 0x2 | 0x4 | 0x8 | 0x10 | 0x40 | 0x100
        size = 64 * 1024
        buffer = ctypes.create_string_buffer(size)
        got = ctypes.c_uint32()
        while self.kernel.ReadDirectoryChangesW(handle, buffer, size, 1, what, ctypes.byref(got), None, None):
            if not got.value:
                self.push([None])
                continue
            found: list[str | None] = []
            pos = 0
            while True:
                step, _action, length = struct.unpack_from("<III", buffer, pos)
                name = buffer[pos + 12:pos + 12 + length].decode("utf-16-le", "surrogatepass")
                found.append(os.path.join(root, name))
                if not step:
                    break
                pos += step
            self.push(found)
        self.push([None])


def open_watcher(marks: str):
    """The best watcher this system has. NONSLOP_UNDO_WATCH=scan turns notices off."""
    if os.environ.get("NONSLOP_UNDO_WATCH") == "scan":
        return ScanOnly()
    try:
        if sys.platform.startswith("linux"):
            return Inotify()
        if sys.platform == "darwin":
            return FSEvents(marks)
        if os.name == "nt":
            return ReadDirectoryChanges(marks)
    except (Unavailable, OSError, AttributeError) as error:
        print(f"undo: no change notices ({error}); every checkpoint scans the project", file=sys.stderr, flush=True)
    return ScanOnly()
