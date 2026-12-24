"""`nonslop machine` and `nonslop heavy`: one memory budget for every project on this machine.

  nonslop machine                  active profile, MemAvailable, memory pressure, running and waiting heavy jobs
  nonslop machine use <profile>    switch profile; running jobs keep running, the next admission uses it
  nonslop machine profiles         every profile, the active one marked
  nonslop machine init             write this machine's defaults to machine.toml when it does not exist
  nonslop heavy [--size <S> | --kind <k>] [--no-wait] -- <cmd...>

`heavy_kind` says which commands are heavy builds: project gates run those through `nonslop heavy` (gates.py), and
the Bash guard denies one run without it unless machine.toml sets `enforce = false` (guard.py).

Profiles and job sizes are in $XDG_CONFIG_HOME/nonslop/machine.toml (shipped defaults when it is missing,
overlaid key by key when present; some shipped sizes are smaller on a machine with little memory, see SCALED). The active profile's name and the reservations are in $XDG_STATE_HOME/nonslop/.
A heavy job of size S is admitted when fewer than max_heavy heavy jobs run, MemAvailable - S - the sizes of
running jobs admitted under FRESH seconds ago >= keep_free (a job that just started has not used its memory yet,
so MemAvailable still looks high), and memory PSI `some avg10` <= max_pressure when the profile sets one.
Linux only. Tests point PROC at a fake tree holding `meminfo` and `pressure/memory` with NONSLOP_MACHINE_PROC;
that variable is for tests only. Process liveness always reads the real /proc.
"""

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import NoReturn

from nonslop_config import usage_error

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools" / "slopstop"))
# the guard's own wrapper list, so `timeout 600 ./gradlew` reads the same everywhere
import shellcmd

PROC = Path(os.environ.get("NONSLOP_MACHINE_PROC") or "/proc")
GB = 1024 ** 3
FRESH = 120  # seconds a newly admitted job's whole size still counts against MemAvailable
POLL = 5.0
SAY_EVERY = 60.0
NO_WAIT_EXIT = 75  # EX_TEMPFAIL
DEFAULT_PROFILE = "all-in"
DEFAULTS = """\
# nonslop machine profiles: `nonslop machine use <name>` picks one; it applies to the next heavy job.
# keep_free: memory left free after a job's size is reserved. max_heavy: heavy jobs at once (0: none start).
# max_pressure (optional): highest memory PSI `some avg10` at which a job may start.
# enforce (top level, default true): false stops the Bash guard denying a build run without `nonslop heavy`.

[sizes]
gradle = "14G"
cargo = "4G"
default = "4G"

[profile.all-in]
keep_free = "3G"
max_heavy = 8

[profile.vm]
keep_free = "10G"
max_heavy = 1

[profile.shared]
keep_free = "8G"
max_heavy = 1

[profile.quiet]
max_heavy = 0
"""
# Shipped sizes in GB that shrink on a small machine, and the share of MemTotal each may take at most: a 14G
# Gradle job could never start on 16 GB. They never grow, and a value in machine.toml is not scaled.
SCALED = (("gradle", 14, 2), ("cargo", 4, 4), ("default", 4, 4), ("keep_free", 3, 8))
# Arguments with which gradle or maven only prints or stops a daemon; any other call builds.
INFO_ONLY = {"--stop", "--status", "--version", "-v", "-V", "--help", "-h", "-?"}
CARGO_HEAVY = {"build", "test", "check", "clippy", "run", "bench", "doc", "nextest"}
# cargo's options before the subcommand that take a value, which is not the subcommand
CARGO_VALUE = {"--manifest-path", "--color", "--config", "-Z", "-C", "--target-dir", "--lockfile-path", "--explain"}
# gradle's and maven's options that take a separate value, which is not a task; `-s` and `-c` differ between them
GRADLE_VALUE = {"-x", "--exclude-task", "-p", "--project-dir", "-b", "--build-file", "-c", "--settings-file",
                "--tests", "-P", "-D", "--init-script", "-I", "--console", "--warning-mode", "-g", "--gradle-user-home"}
MAVEN_VALUE = {"-pl", "--projects", "-f", "--file", "-s", "--settings", "-P", "--activate-profiles", "-D", "-rf",
               "--resume-from", "-T", "--threads", "-gs", "--global-settings", "-t", "--toolchains", "-l", "--log-file"}
# Gradle tasks and maven goals that only report, and the options of those gradle tasks that take a value.
INFO_TASKS = {"tasks", "help", "projects", "properties", "dependencies", "dependencyInsight", "buildEnvironment"}
INFO_TASK_VALUE = {"--configuration", "--dependency", "--group", "--property", "--task"}
INFO_GOAL = re.compile(r"help:[\w-]+|dependency:(tree|list)")
LOOKUP = re.compile(r"-[A-Za-z]*[vV][A-Za-z]*")  # `command -v` / `-V` prints where a program is, runs nothing
# `command -v gradle` only prints where gradle is; the parser reads it as `gradle`
LOOKUP_COMMAND = re.compile(r"(?<![\w./-])command(?=[ \t]+-[A-Za-z]*[vV])")
HEAVY_USAGE = "usage: nonslop heavy [--size <S> | --kind <kind>] [--no-wait] -- <cmd...>"
MACHINE_USAGE = "usage: nonslop machine [use <profile> | profiles | init]"


def die(message: str) -> NoReturn:
    print(f"nonslop: {message}", file=sys.stderr)
    raise SystemExit(2)


def xdg(variable: str, fallback: str) -> Path:
    base = os.environ.get(variable, "")  # the spec says to ignore a relative path
    return Path(base) if os.path.isabs(base) else Path.home() / fallback


def config_path() -> Path:
    return xdg("XDG_CONFIG_HOME", ".config") / "nonslop" / "machine.toml"


def state_dir() -> Path:
    return xdg("XDG_STATE_HOME", ".local/state") / "nonslop"


def parse_size(text: object) -> int | None:
    """Bytes in a size such as "14G", "512M" or "1.5G" (binary units); None when it is not one."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([KMGT]?)", text.strip(), re.IGNORECASE) if isinstance(text, str) else None
    if not match:
        return None
    return int(float(match[1]) * 1024 ** " KMGT".index(match[2].upper() or " "))


def fmt(size: float) -> str:
    return f"{size / GB:.1f}G"


def mem_total() -> int | None:
    """MemTotal in bytes; None off Linux or when unreadable, without exiting as meminfo() does."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        text = (PROC / "meminfo").read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    match = re.search(r"^MemTotal:\s+(\d+)", text, re.MULTILINE)
    return int(match[1]) * 1024 if match else None


def defaults() -> str:
    """DEFAULTS with the sizes that apply on this machine; as shipped when its memory cannot be read."""
    text = DEFAULTS
    if (total := mem_total()) is None:
        return text
    for key, cap, share in SCALED:
        size = min(cap, total * 10 // share // GB / 10)  # rounded down to a tenth: never above the share
        text = text.replace(f'{key} = "{cap}G"', f'{key} = "{size:g}G"')
    return text


def load_config() -> tuple[dict[str, int], dict[str, dict]]:
    """(sizes in bytes by kind, profiles by name); a malformed machine.toml exits 2 naming the file."""
    path = config_path()
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError:
        data = {}
    except (OSError, tomllib.TOMLDecodeError) as error:
        die(f"{path}: {error}")
    shipped = tomllib.loads(defaults())
    if unknown := set(data) - {"sizes", "profile", "enforce"}:
        die(f"{path}: unknown table or key {sorted(unknown)} (expected enforce, [sizes] and [profile.<name>])")
    if not isinstance(data.get("enforce", True), bool):
        die(f"{path}: enforce must be true or false")
    tables = {}
    for name in ("sizes", "profile"):
        if not isinstance(data.get(name, {}), dict):
            die(f"{path}: {name} must be a table")
        tables[name] = {**shipped[name], **data.get(name, {})}
    sizes = {}
    for kind, text in tables["sizes"].items():
        sizes[kind] = parse_size(text)
        if sizes[kind] is None:
            die(f"{path}: sizes.{kind} = {text!r} is not a size such as \"4G\"")
    profiles = {}
    for name, table in tables["profile"].items():
        where = f"{path}: profile.{name}"
        if not isinstance(table, dict):
            die(f"{where} must be a table")
        if unknown := set(table) - {"keep_free", "max_heavy", "max_pressure"}:
            die(f"{where}: unknown key {sorted(unknown)}")
        keep_text = table.get("keep_free", "0")
        if (keep_free := parse_size(keep_text)) is None:
            die(f"{where}.keep_free = {keep_text!r} is not a size such as \"10G\"")
        heavy = table.get("max_heavy")
        if type(heavy) is not int or heavy < 0:
            die(f"{where}.max_heavy must be an integer >= 0 (0: no heavy job starts)")
        pressure = table.get("max_pressure")
        if pressure is not None and (type(pressure) not in (int, float) or pressure < 0):
            die(f"{where}.max_pressure must be a number >= 0")
        profiles[name] = {"keep_free": keep_free, "keep_text": keep_text, "max_heavy": heavy, "max_pressure": pressure}
    return sizes, profiles


def enforced() -> bool:
    """Whether the guard denies an unwrapped heavy build: false only when machine.toml says `enforce = false`.
    A missing or malformed file counts as true and says nothing; `nonslop heavy` reports the error itself."""
    try:
        with config_path().open("rb") as handle:
            return tomllib.load(handle).get("enforce") is not False
    except (OSError, tomllib.TOMLDecodeError):
        return True


def active(profiles: dict[str, dict]) -> str:
    path = state_dir() / "profile"
    try:
        name = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return DEFAULT_PROFILE
    except OSError as error:
        die(f"{path}: {error}")
    if name not in profiles:
        die(f"active profile {name!r} (in {path}) is not in {config_path()}; "
            f"run `nonslop machine use <name>` with one of: {', '.join(profiles)}")
    return name


def meminfo() -> tuple[int, int]:
    """(MemTotal, MemAvailable) in bytes; exits 2 when either is unreadable, since admission cannot be judged."""
    path = PROC / "meminfo"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        die(f"{path}: {error}")
    values = {}
    for line in text.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0] in ("MemTotal:", "MemAvailable:") and fields[1].isdigit():
            values[fields[0]] = int(fields[1]) * 1024
    if len(values) < 2:
        die(f"{path}: no MemTotal or MemAvailable")
    return values["MemTotal:"], values["MemAvailable:"]


def pressure() -> float | None:
    """Memory PSI `some avg10`, or None when unreadable (kernels without PSI)."""
    try:
        text = (PROC / "pressure" / "memory").read_text(encoding="utf-8")
    except OSError:
        return None
    match = re.search(r"^some .*\bavg10=([\d.]+)", text, re.MULTILINE)
    return float(match[1]) if match else None


def start_time(pid: int) -> str | None:
    """Field 22 of /proc/<pid>/stat: with the pid it names one process, since a reused pid starts later."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return None
    # The command name (field 2) is in parentheses and may hold spaces; field 3 starts after the last ')'.
    fields = stat[stat.rfind(")") + 2:].split()
    return fields[19] if len(fields) > 19 else None


def alive(job: object) -> bool:
    return (isinstance(job, dict) and type(job.get("pid")) is int and isinstance(job.get("start"), str)
            and type(job.get("size")) is int and type(job.get("since")) in (int, float)
            and isinstance(job.get("running"), bool) and start_time(job["pid"]) == job["start"])


@contextlib.contextmanager
def locked_jobs() -> Iterator[dict[str, dict]]:
    """The reservations under an exclusive flock, dead ones pruned; written back when the block ends normally."""
    import fcntl  # Linux only, and the CLI imports this module on every OS

    path = state_dir() / "heavy.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    # The lock is on a file of its own: heavy.json is replaced on every write, and a flock on the inode it
    # replaces would no longer serialise the writers.
    with (state_dir() / "heavy.json.lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = ""
        except OSError as error:
            die(f"{path}: {error}")
        try:
            jobs = json.loads(text) if text.strip() else {}
        except ValueError as error:
            die(f"{path}: {error} (delete it when no `nonslop heavy` runs)")
        if not isinstance(jobs, dict):
            die(f"{path}: not a JSON object (delete it when no `nonslop heavy` runs)")
        jobs = {key: job for key, job in jobs.items() if alive(job)}
        yield jobs
        for stale in path.parent.glob("heavy.json.*.tmp"):  # left by a writer killed between write and rename
            pid = stale.name.split(".")[2]
            if not pid.isdigit() or start_time(int(pid)) is None:
                stale.unlink(missing_ok=True)
        # Written whole beside it and renamed over it, so a kill mid-write never leaves a truncated file.
        temp = path.with_name(f"heavy.json.{os.getpid()}.tmp")
        try:
            temp.write_text(json.dumps(jobs, indent=1), encoding="utf-8")
            os.replace(temp, path)
        except BaseException:  # ENOSPC, or the SIGINT/SIGTERM handler's SystemExit
            temp.unlink(missing_ok=True)
            raise


def refusal(profile: dict, size: int, others: list[dict], now: float) -> str | None:
    """Why a job of `size` bytes may not start now beside `others`, or None when it may."""
    running = [job for job in others if job["running"]]
    if len(running) >= profile["max_heavy"]:
        return f"{len(running)} heavy job(s) running, max_heavy {profile['max_heavy']}"
    _, available = meminfo()
    fresh = sum(job["size"] for job in running if now - job["since"] < FRESH)
    if available - size - fresh < profile["keep_free"]:
        return (f"MemAvailable {fmt(available)} - {fmt(size)} - {fmt(fresh)} reserved by jobs under {FRESH} s old "
                f"< keep_free {profile['keep_text']}")
    if profile["max_pressure"] is not None:
        psi = pressure()
        if psi is None:
            return f"memory PSI unreadable at {PROC / 'pressure' / 'memory'} and max_pressure is set"
        if psi > profile["max_pressure"]:
            return f"memory PSI some avg10 {psi:.2f} > max_pressure {profile['max_pressure']}"
    return None


def kind_of(program: str) -> str:
    name = Path(program).name
    return "gradle" if name in ("gradle", "gradlew") else "cargo" if name == "cargo" else "default"


def only_reports(maven: bool, args: list[str]) -> bool:
    """Whether a gradle or maven call builds nothing: it names no task and only prints or stops a daemon, or
    every task it names only reports. An argument the shell expands could name anything, so it may build."""
    if any("$" in arg or "`" in arg for arg in args):
        return False
    values = MAVEN_VALUE if maven else GRADLE_VALUE | INFO_TASK_VALUE
    tasks, i = [], 0
    while i < len(args):
        if args[i] in values:
            i += 1
        elif not args[i].startswith("-"):
            tasks.append(args[i])
        i += 1
    if not tasks:
        return bool(INFO_ONLY & set(args))
    if maven:
        return all(INFO_GOAL.fullmatch(task) for task in tasks)
    return all(task.rsplit(":", 1)[-1] in INFO_TASKS for task in tasks)


def heavy_kind(argv: list[str]) -> str | None:
    """The size kind of a heavy build command, None for any other: gradle, gradlew or mvn unless it
    only_reports, and cargo build, test, check, clippy, run, bench, doc or nextest.
    Leading assignments and wrappers (`env FOO=1`, `timeout 600`) are looked through; `command -v` is a lookup."""
    words = list(argv)
    while words and shellcmd.ASSIGN.match(words[0]):
        words.pop(0)
    program = shellcmd._unwrap(words, {})
    prefix = words[:len(words) - len(program)]
    names = [Path(word).name for word in prefix]
    if "command" in names and any(LOOKUP.fullmatch(word) for word in prefix[names.index("command") + 1:]):
        return None
    appends = "xargs" in names  # xargs adds words this cannot see, so no call through it only reports
    if not program:
        return None
    name, args = Path(program[0]).name, program[1:]
    if name in ("gradle", "gradlew", "mvn"):
        return None if not appends and only_reports(name == "mvn", args) else kind_of(name)
    if name == "cargo":
        i = cargo_sub(args)
        return "cargo" if i < len(args) and args[i] in CARGO_HEAVY else None
    return None


def cargo_sub(args: list[str]) -> int:
    """The index of cargo's subcommand in its arguments, past its own options and their values."""
    i = 0
    while i < len(args) and args[i].startswith(("-", "+")):
        i += 2 if args[i] in CARGO_VALUE else 1
    return i


def build_name(argv: list[str]) -> str:
    """A build named by its program and subcommand or first task, `cargo test` or `./gradlew build`."""
    program, args = argv[0], argv[1:]
    if Path(program).name == "cargo":
        words = args[cargo_sub(args):][:1]
    else:
        value = MAVEN_VALUE if Path(program).name == "mvn" else GRADLE_VALUE
        i = 0
        while i < len(args) and args[i].startswith("-"):
            i += 2 if args[i] in value else 1
        words = args[i:i + 1]
    return " ".join([program, *words])


def find_runs(argv: list[str]) -> list[list[str]]:
    """The commands a `find` runs with `-exec`/`-execdir`/`-ok`/`-okdir`, each up to its `;` or `+`."""
    if not argv or Path(argv[0]).name != "find":
        return []
    runs = []
    for i, arg in enumerate(argv):
        if arg in ("-exec", "-execdir", "-ok", "-okdir"):
            end = next((j for j in range(i + 1, len(argv)) if argv[j] in (";", "+")), len(argv))
            runs.append(argv[i + 1:end])
    return runs


def scope_works() -> bool:
    if shutil.which("systemd-run") is None:
        return False
    try:  # no user manager (containers, ssh without lingering) fails here, and the command then runs directly
        return subprocess.run(["systemd-run", "--user", "--scope", "--quiet", "true"], capture_output=True,
                              timeout=10, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def oom_first() -> None:
    # Runs in the child before exec: the kernel OOM killer then picks the build before the desktop or a VM.
    # Raising one's own oom_score_adj needs no privilege.
    with contextlib.suppress(OSError):
        Path("/proc/self/oom_score_adj").write_text("500", encoding="utf-8")


def never_fits(size: int, total: int, name: str, profile: dict, knob: str) -> str:
    """Says what to change when a job is larger than the machine can ever give it; `knob` set the size."""
    path = os.path.realpath(config_path())
    missing = "" if os.path.exists(path) else ", which `nonslop machine init` creates"
    leave = f"or leave profile {name}: `nonslop machine use <profile>`"
    if profile["keep_free"] >= total:  # no size fits, so lowering the job's would not help
        return (f"a {fmt(size)} job can never start: keep_free {profile['keep_text']} (profile {name}) is at least "
                f"MemTotal {fmt(total)}. Lower profile.{name}.keep_free in {path}{missing}; {leave}")
    return (f"a {fmt(size)} job can never start: MemTotal {fmt(total)} - keep_free {profile['keep_text']} "
            f"(profile {name}) is smaller. Lower {knob}, or profile.{name}.keep_free in {path}{missing}; {leave}")


def admit(key: str, entry: dict, size: int, no_wait: bool, knob: str) -> bool:
    """Waits until the job may start and records it as running; False when refused under --no-wait."""
    said = None
    while True:
        _, profiles = load_config()  # each round: `machine use` applies to a job already waiting
        name = active(profiles)
        profile = profiles[name]
        total, _ = meminfo()
        if size > total - profile["keep_free"]:
            die(never_fits(size, total, name, profile, knob))
        now = time.time()
        with locked_jobs() as jobs:
            reason = refusal(profile, size, [job for other, job in jobs.items() if other != key], now)
            if reason is None:
                jobs[key] = {**entry, "running": True, "since": now}
                if said is not None:  # gates.py reads this to tell a build that hung from one that never started
                    print(f"heavy: admitted (profile {name})", file=sys.stderr, flush=True)
                return True
            if no_wait:
                jobs.pop(key, None)
                print(f"heavy: not admitted (profile {name}): {reason}", file=sys.stderr)
                return False
            jobs.setdefault(key, {**entry, "running": False, "since": now})
        if said is None or time.monotonic() - said >= SAY_EVERY:
            print(f"heavy: waiting (profile {name}): {reason}", file=sys.stderr, flush=True)
            said = time.monotonic()
        time.sleep(POLL)


def stop(signum: int, _frame: object) -> NoReturn:
    raise SystemExit(128 + signum)


def terminal_foreground(pid: int) -> bool:
    """Whether `pid` is in the foreground process group of this process's controlling terminal."""
    try:
        fd = os.open("/dev/tty", os.O_RDONLY | os.O_NOCTTY)
    except OSError:
        return False
    try:
        return os.tcgetpgrp(fd) == os.getpgid(pid)
    except OSError:
        return False
    finally:
        os.close(fd)


def run(argv: list[str], preexec=None) -> int:
    child = None

    def forward(signum: int, _frame: object) -> None:
        if child is None or child.poll() is not None:
            stop(signum, _frame)
        # A terminal's Ctrl-C already reaches the child when it is in the terminal's foreground process group,
        # so sending SIGINT again would interrupt it twice. Any other SIGINT (`kill -INT`, no terminal), and
        # SIGTERM, which is sent to this process alone, are passed on.
        if signum == signal.SIGTERM or not terminal_foreground(child.pid):
            child.send_signal(signum)  # the caller's finally releases the reservation once it exits

    signal.signal(signal.SIGINT, forward)
    signal.signal(signal.SIGTERM, forward)
    try:
        child = subprocess.Popen(argv, preexec_fn=preexec)
    except OSError as error:
        print(f"nonslop: {argv[0]}: {error.strerror}", file=sys.stderr)
        return 127
    code = child.wait()
    return 128 - code if code < 0 else code


def cmd_heavy(args: list[str]) -> int:
    if "--" not in args or args.index("--") == len(args) - 1:
        usage_error(HEAVY_USAGE)
    split = args.index("--")
    options, command = args[:split], args[split + 1:]
    size_text = kind = None
    no_wait = False
    while options:
        option = options.pop(0)
        if option == "--no-wait":
            no_wait = True
        elif option in ("--size", "--kind") and options and size_text is None and kind is None:
            value = options.pop(0)
            size_text, kind = (value, None) if option == "--size" else (None, value)
        else:
            usage_error(HEAVY_USAGE)
    if not sys.platform.startswith("linux"):
        print("nonslop heavy: Linux only; running the command without a memory reservation", file=sys.stderr)
        return run(command)
    sizes, _ = load_config()
    if size_text is not None:
        if (size := parse_size(size_text)) is None:
            usage_error(f"nonslop heavy: --size {size_text!r} is not a size such as \"4G\"\n{HEAVY_USAGE}")
        kind, knob = "default", "--size"
    else:
        kind = kind or heavy_kind(command) or kind_of(command[0])
        if kind not in sizes:
            die(f"unknown kind {kind!r}; [sizes] in {config_path()} has: {', '.join(sizes)}")
        size = sizes[kind]
        knob = f"sizes.{kind} in {os.path.realpath(config_path())}"
    pid = os.getpid()
    key = f"{pid}:{start_time(pid)}"
    entry = {"pid": pid, "start": start_time(pid), "size": size, "kind": kind, "cmd": " ".join(command)}
    signal.signal(signal.SIGINT, stop)  # the finally below releases the reservation, also while waiting
    signal.signal(signal.SIGTERM, stop)
    try:
        if not admit(key, entry, size, no_wait, knob):
            return NO_WAIT_EXIT
        if not scope_works():
            return run(command, oom_first)
        # MemoryMax caps the build in its own scope, so the kernel kills inside it instead of elsewhere.
        # ManagedOOMPreference=avoid is left out: it asks systemd-oomd to spare this scope, the opposite of what a
        # build should get. OOMScoreAdjust= is not accepted for a scope ("Unknown assignment" on systemd 255), so
        # oom_first sets oom_score_adj in the child instead; systemd-run --scope execs the command in that process.
        return run(["systemd-run", "--user", "--scope", "--quiet", "-p", f"MemoryMax={size * 5 // 4}", "--", *command],
                   oom_first)
    finally:
        with locked_jobs() as jobs:
            jobs.pop(key, None)


def show() -> int:
    _, profiles = load_config()
    name = active(profiles)
    profile = profiles[name]
    total, available = meminfo()
    psi = pressure()
    pressure_cap = "-" if profile["max_pressure"] is None else profile["max_pressure"]
    print(f"profile   {name}  keep_free {profile['keep_text']}  max_heavy {profile['max_heavy']}  "
          f"max_pressure {pressure_cap}")
    print(f"memory    MemAvailable {fmt(available)} of {fmt(total)}")
    print(f"pressure  {'unreadable' if psi is None else f'some avg10 {psi:.2f}'}")
    now = time.time()
    with locked_jobs() as jobs:
        running = [job for job in jobs.values() if job["running"]]
        waiting = len(jobs) - len(running)
    print(f"running   {len(running)}")
    for job in running:
        age = int(now - job["since"])
        print(f"  pid {job['pid']}  size {fmt(job['size'])}  age {age // 60}m{age % 60:02d}s  {job.get('cmd', '')}")
    print(f"waiting   {waiting}")
    return 0


def cmd_machine(args: list[str]) -> int:
    if not sys.platform.startswith("linux"):
        print("nonslop machine: Linux only; unsupported on this OS", file=sys.stderr)
        return 1
    if not args:
        return show()
    if args == ["profiles"]:
        _, profiles = load_config()
        current = active(profiles)
        for name, profile in profiles.items():
            pressure_cap = "" if profile["max_pressure"] is None else f"  max_pressure {profile['max_pressure']}"
            print(f"{'*' if name == current else ' '} {name:<8} keep_free {profile['keep_text']:<4} "
                  f"max_heavy {profile['max_heavy']}{pressure_cap}")
        return 0
    if args == ["init"]:
        path = config_path()
        if path.exists():
            print(f"  keep    {path} (already exists)")
            return 0
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(defaults(), encoding="utf-8")
        print(f"  create  {path}")
        return 0
    if len(args) == 2 and args[0] == "use":
        _, profiles = load_config()
        if args[1] not in profiles:
            print(f"nonslop: unknown profile {args[1]!r}; valid: {', '.join(profiles)}", file=sys.stderr)
            return 2
        state_dir().mkdir(parents=True, exist_ok=True)
        (state_dir() / "profile").write_text(args[1] + "\n", encoding="utf-8")
        print(f"profile {args[1]}: applies to the next heavy job; running jobs keep running")
        return 0
    usage_error(MACHINE_USAGE)
