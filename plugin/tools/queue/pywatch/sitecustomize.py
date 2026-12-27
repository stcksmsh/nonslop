"""Loaded by every Python process of a watched run (depwatch.py puts this folder on PYTHONPATH). Writes down
the files, folders, programs and connections the process uses, one JSON line each, and then runs the
sitecustomize this one hides, if there is one.

Audit hooks report opening, listing, importing and starting. Asking whether a file exists has no audit event,
so the functions of `os` that do it are wrapped. The hook must never change what the program sees: an error in
here becomes a doubt in the record.
"""

import os
import sys
import threading
import time

_FOLDER = os.environ.get("NONSLOP_WATCH_LOG", "")
_HERE = os.path.dirname(os.path.abspath(__file__))
_state = threading.local()
_seen: set = set()
_log = {"pid": 0, "fd": -1}
_LOOKS = ("stat", "lstat", "access", "readlink", "statvfs")
_real = {name: getattr(os, name) for name in (*_LOOKS, "open", "write", "getcwd", "getpid") if hasattr(os, name)}
_ROOTS = tuple(os.path.realpath(p) + os.sep for p in {sys.prefix, sys.base_prefix, sys.exec_prefix})
# What taking a note can meet: odd arguments, a full disk, an interpreter that is shutting down
_ERRORS = (OSError, ValueError, TypeError, AttributeError, LookupError, RuntimeError, MemoryError)
_BINARY = (".so", ".pyd", ".dylib")


def _put(kind, *rest):
    pid = _real["getpid"]()
    if _log["pid"] != pid:  # first use, or a fork
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_CLOEXEC", 0)
        _log.update(pid=pid, fd=_real["open"](os.path.join(_FOLDER, f"{pid}-{time.monotonic_ns()}.jsonl"), flags, 0o600))
    if kind in ("files", "absent", "listed", "deep"):
        key = (kind, rest)
        if key in _seen:
            return
        _seen.add(key)
    _real["write"](_log["fd"], (_line([time.monotonic_ns(), kind, *rest]) + "\n").encode())


def _line(event):
    """JSON without the json module, whose import would be seen as the program's own."""
    if isinstance(event, (list, tuple)):
        return "[" + ",".join(map(_line, event)) + "]"
    if isinstance(event, bool):
        return "true" if event else "false"
    if isinstance(event, int):
        return str(event)
    text = str(event)
    return '"' + "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else
                         f"\\u{ord(c):04x}" if ord(c) < 65536 else
                         f"\\u{0xD800 + ((ord(c) - 65536) >> 10):04x}\\u{0xDC00 + ((ord(c) - 65536) & 1023):04x}"
                         for c in text) + '"'


def _full(path, dir_fd=None):
    path = os.fsdecode(path)
    if not path.startswith("/") and dir_fd is not None:
        _put("doubt", "blind", "a path relative to an open folder")
    return os.path.normpath(path if os.path.isabs(path) else f"{_real['getcwd']()}/{path}") \
        if "/../" not in path and not path.startswith("../") else os.path.realpath(path)


def _there(path):
    try:
        _real["lstat"](path)
    except OSError:
        return False
    return True


def _note(path, dir_fd=None):
    full = _full(path, dir_fd)
    _put("files" if _there(full) else "absent", full)
    real = os.path.realpath(full)
    if real != full:
        _put("files" if _there(real) else "absent", real)


def _opened(path, flags):
    if isinstance(path, int):
        return
    full = _full(path)
    flags = flags if isinstance(flags, int) else 0
    if flags & os.O_CREAT and (flags & (os.O_TRUNC | os.O_EXCL) or not _there(full)):
        _put("made", full)
    else:
        _note(full)


def _program(args):
    executable, argv, cwd, env = args
    argv = [argv] if isinstance(argv, (str, bytes)) else list(argv)
    if executable is not None:
        argv = [executable, *argv[1:]]
    env_ok = env is None or (_get(env, "NONSLOP_WATCH_LOG") == _FOLDER
                             and _HERE in (_get(env, "PYTHONPATH") or "").split(os.pathsep))
    folder = _real["getcwd"]() if cwd is None else _full(cwd)
    env = os.environ if env is None else env
    for_git = [f"{name}={_get(env, name)}" for name in map(os.fsdecode, env)
               if name in ("HOME", "XDG_CONFIG_HOME") or name.startswith("GIT_")]
    _put("run", [os.fsdecode(word) for word in argv], folder, env_ok, for_git)


def _get(env, name):
    for key in (name, name.encode()):  # a dict given to Popen may have either; os.environ refuses bytes
        try:
            if (found := env.get(key)) is not None:
                return os.fsdecode(found)
        except TypeError:
            continue
    return None


def _connect(address):
    if isinstance(address, tuple):
        host = str(address[0])
        _put("connect", f"{host}:{address[1]}", host in ("localhost", "::1") or host.startswith("127."))
    else:
        _put("connect", os.fsdecode(address) if isinstance(address, (str, bytes)) else str(address), False)


def _import(name, path):
    """A compiled extension from outside the standard library can open files that no hook sees."""
    if name in ("multiprocessing.popen_spawn_posix", "multiprocessing.popen_forkserver"):
        _put("doubt", "blind", "started processes with multiprocessing, which cannot be counted here (strace can)")
    if path and path.endswith(_BINARY) and ("-packages" in path or not os.path.realpath(path).startswith(_ROOTS)):
        _put("doubt", "blind", f"the compiled module {name} cannot be watched here (strace can)")


def _event(event, args):
    if event == "open":
        _opened(args[0], args[2])
    elif event in ("os.listdir", "os.scandir"):
        if not isinstance(args[0], int):
            _put("deep" if event == "os.scandir" else "listed", _full(args[0] if args[0] is not None else "."))
        else:
            _put("doubt", "blind", "listed a folder by its number")
    elif event == "import":
        _import(args[0], args[1])
    elif event == "subprocess.Popen":
        _program(args)
    elif event in ("os.exec", "os.posix_spawn", "os.system", "pty.spawn"):
        _put("doubt", "blind", f"started a program with {event}, which cannot be followed here (strace can)")
    elif event in ("os.mkdir", "os.link"):
        path = _full(args[0] if event == "os.mkdir" else args[1])
        if event == "os.link":
            _note(args[0])
        _put("files" if _there(path) else "made", path)
    elif event == "os.symlink":
        _put("link", _full(args[1]), os.fsdecode(args[0]))
    elif event == "os.rename":
        _note(args[0])
        _put("made", _full(args[1]))
    elif event == "os.chdir":
        _note(args[0]) if not isinstance(args[0], int) else None
    elif event == "socket.bind":
        _put("listen")
    elif event == "socket.connect":
        _connect(args[1])
    elif event == "ctypes.dlopen" and args[0]:
        _put("doubt", "blind", "called native code through ctypes, which cannot be watched here (strace can)")
    elif event == "sqlite3.connect":
        _note(args[0]) if args[0] and args[0] != ":memory:" else None


_WANTED = {"open", "os.listdir", "os.scandir", "import", "subprocess.Popen", "os.exec", "os.posix_spawn", "os.system",
           "pty.spawn", "os.mkdir", "os.link", "os.symlink", "os.rename", "os.chdir", "socket.bind", "socket.connect",
           "ctypes.dlopen", "sqlite3.connect"}


def _guarded(function, *args):
    """Runs a note-taking function so that neither its own file use nor its errors reach the program."""
    if getattr(_state, "busy", False):
        return
    _state.busy = True
    try:
        function(*args)
    except _ERRORS as error:
        try:
            _put("doubt", "blind", f"the hooks failed: {type(error).__name__}: {error}")
        except _ERRORS:
            os.environ["NONSLOP_WATCH_LOG"] = ""  # nothing can be written: a child must not look watched
    finally:
        _state.busy = False


def _audit(event, args):
    if event in _WANTED:
        _guarded(_event, event, args)


def _wrap(name):
    real = _real[name]

    def looked(path, *args, **kwargs):
        if not isinstance(path, int):
            if name == "statvfs":
                _guarded(_put, "doubt", "live", f"asked for the free space of {path}", "free-space")
            else:
                _guarded(_note, path, kwargs.get("dir_fd"))
        return real(path, *args, **kwargs)
    looked.__name__ = looked.__qualname__ = name
    looked.__doc__ = real.__doc__
    looked.__module__ = real.__module__
    for group in ("supports_dir_fd", "supports_fd", "supports_follow_symlinks", "supports_effective_ids"):
        if real in getattr(os, group, ()):
            getattr(os, group).add(looked)
    setattr(os, name, looked)


def _chain():
    """Runs the sitecustomize that this file hides."""
    here = [entry for entry in sys.path if os.path.abspath(entry or ".") != _HERE]
    for entry in here:
        path = os.path.join(entry, "sitecustomize.py")
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as handle:
                exec(compile(handle.read(), path, "exec"), {"__name__": "sitecustomize", "__file__": path})
            break


def _before():
    """What the interpreter read before this file ran: modules, and the .pth files of the package folders."""
    _put("start", _real["getpid"]())
    for module in list(sys.modules.values()):
        path = getattr(module, "__file__", None)
        if path and not path.startswith(_HERE):
            _note(path)
    _note(sys.executable)
    for prefix in {sys.prefix, os.path.dirname(os.path.abspath(sys.executable))}:
        _note(os.path.join(prefix, "pyvenv.cfg"))
    for folder in sys.path:
        if folder.endswith("-packages") and os.path.isdir(folder):
            _put("listed", folder)
            for name in os.listdir(folder):
                if name.endswith(".pth"):
                    _note(os.path.join(folder, name))


if _FOLDER and os.path.isdir(_FOLDER):
    _guarded(_before)
    for _name in _LOOKS:
        if _name in _real:
            _wrap(_name)
    sys.addaudithook(_audit)
    if hasattr(os, "register_at_fork"):
        os.register_at_fork(after_in_child=lambda: _guarded(_put, "forked", os.getpid()))
    _chain()
