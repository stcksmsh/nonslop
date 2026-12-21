"""`nonslop doctor`'s advice on settings nonslop cannot set itself: a project's Gradle and cargo memory settings
against the size `nonslop heavy` reserves, and Claude Code's compaction settings.

Advice only. Nothing here writes a file, and nothing changes doctor's exit code: a file that cannot be read or
parsed gives one `note` naming its path. Output holds setting names, numbers and paths, never other content of a
file, since settings and properties files can hold credentials.
"""

import contextlib
import io
import json
import os
import re
import shlex
import sys
import tomllib
from pathlib import Path

import machine
from context_budget import positive_int
from nonslop_config import remote_session

WARN = "WARNING   "
NOTE = "note      "
INDENT = " " * len(NOTE)
MIB = 1024 ** 2
# Rules of thumb for how much memory one more worker or job takes, not limits either tool enforces.
GRADLE_WORKER_BYTES = 2 * machine.GB
CARGO_JOB_BYTES = machine.GB
MARKERS = {"gradle": ("gradlew", "build.gradle", "build.gradle.kts"), "cargo": ("Cargo.toml",)}
JVM_ARGS = ("org.gradle.jvmargs", "kotlin.daemon.jvmargs")
# Claude Code compacts about this far below the auto-compact window, and takes no window under MIN_WINDOW.
COMPACT_MARGIN = 33_000
MIN_WINDOW = 100_000
SUGGESTED_WINDOW = 250_000
ASSUMED_BUDGET = 150_000  # when [context] budget_tokens is not set
# No count, size or window is this long or large. A value that is counts as unset: converting or printing it can
# raise, and no file or variable may change doctor's exit code.
DIGITS = 15
WINDOW_ENV = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
PCT_ENV = "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"


def bounded(value: object) -> int | None:
    return value if type(value) is int and abs(value) < 10 ** DIGITS else None


def number(text: str) -> int | None:
    return int(text) if re.fullmatch(rf"-?[0-9]{{1,{DIGITS}}}", text) else None


def read_file(path: Path, parse, notes: list[str]) -> dict:
    """`parse(bytes)`; empty when the file is missing, and also, with a note, when it is unreadable or malformed."""
    try:
        return parse(path.read_bytes())
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except (OSError, TypeError, ValueError, RecursionError):
        notes.append(f"{NOTE}{path}: unreadable or malformed, so advice does not take it into account")
        return {}


def home_dir(variable: str, fallback: str) -> Path:
    return Path(os.environ.get(variable) or Path.home() / fallback)


# -- build memory ---------------------------------------------------------------------------------------------

def used_tools(root: Path, config: dict) -> set[str]:
    used = {tool for tool, names in MARKERS.items() if any((root / name).is_file() for name in names)}
    commands = config.get("commands", {})
    for table in (config.get("done", {}), config.get("verify", {})):
        for name in table.get("run", []) if isinstance(table, dict) else []:
            with contextlib.suppress(AttributeError, TypeError, ValueError):  # a gate that is not a command line
                used.add(machine.heavy_kind(shlex.split(commands.get(name, ""))))
    return used & MARKERS.keys()


def properties(data: bytes) -> dict[str, str]:
    """A Java .properties file: `key=value`, `key: value` or `key value`, `\\` continuing a line."""
    values = {}
    pending = ""
    # Only the line ends and blanks Java knows: splitlines() and strip() also take 0x85, a byte of many UTF-8
    # letters. The empty line at the end keeps a last line that ends in a continuation.
    for line in [*re.split(r"\r\n|\r|\n", data.decode("latin-1")), ""]:
        line = pending + line.lstrip(" \t\f")
        pending = ""
        if line.startswith(("#", "!")):
            continue
        if (len(line) - len(line.rstrip("\\"))) % 2:
            pending = line[:-1]
            continue
        if re.search(r"(?<!\\)(?:\\\\)*\\u(?![0-9a-fA-F]{4})", line):
            raise ValueError("malformed \\u escape")
        if match := re.match(r"((?:\\.|[^=:\s\\])+)\s*[=:]?\s*(.*)", line):
            values[re.sub(r"\\(.)", r"\1", match[1])] = re.sub(r"\\(.)", r"\1", match[2]).strip(" \t\f")
    return values


def max_heap(value: str) -> int | None:
    """The bytes of the last -Xmx in JVM arguments, as the JVM reads them; None without one."""
    found = re.findall(r"(?:^|[\s\"'])-Xmx(\d+)([kKmMgG]?)(?=$|[\s\"'])", value)
    if not found:
        return None
    digits, unit = found[-1]
    size = number(digits)
    return None if size is None else size * 1024 ** " kmg".index(unit.lower() or " ")


def xmx(size: int) -> str:
    mib = max(1, size // MIB)
    return f"-Xmx{mib // 1024}g" if mib % 1024 == 0 else f"-Xmx{mib}m"


def gradle_lines(root: Path, size: int, notes: list[str]) -> list[str]:
    files = [root / "gradle.properties", home_dir("GRADLE_USER_HOME", ".gradle") / "gradle.properties"]
    values = {}
    for path in files:  # the user file is read last: it wins
        values.update({key: (value, path) for key, value in read_file(path, properties, notes).items()})
    raise_it = f"or raise sizes.gradle in {machine.config_path()}"
    lines = []
    heaps = {key: (heap, values[key][1]) for key in JVM_ARGS
             if key in values and (heap := max_heap(values[key][0])) is not None}
    total = sum(heap for heap, _ in heaps.values())
    if total > size:
        parts = " + ".join(f"{machine.fmt(heap)} ({key})" for key, (heap, _) in heaps.items())
        lines.append(f"{WARN}gradle: -Xmx {parts} = {machine.fmt(total)} is above the gradle size "
                     f"{machine.fmt(size)}; change -Xmx to the following and keep the other arguments, {raise_it}")
        lines += [f"{INDENT}{key}={xmx(heap * size // total)}  (in {path})" for key, (heap, path) in heaps.items()]
    text = values.get("org.gradle.workers.max", ("", None))[0]
    workers = number(text)
    workers = workers if workers and workers > 0 else None
    count = workers or os.cpu_count() or 1
    limit = max(1, size // GRADLE_WORKER_BYTES)
    if count > limit:
        source = "org.gradle.workers.max" if workers else "org.gradle.workers.max is unset, so the CPU count"
        lines.append(f"{WARN}gradle: {source} = {count} workers is above {limit} for the gradle size "
                     f"{machine.fmt(size)} (about {machine.fmt(GRADLE_WORKER_BYTES)} each); set this in "
                     f"gradle.properties, {raise_it}")
        lines.append(f"{INDENT}org.gradle.workers.max={limit}")
    return lines


def job_count(value: object, cpus: int) -> int | None:
    """cargo's `jobs`: a positive number, a negative one counting down from the CPUs, or "default" for all."""
    if value == "default":
        return cpus
    if not (value := bounded(value)):
        return None
    return value if value > 0 else max(1, cpus + value)


def cargo_config(data: bytes) -> dict:
    build = tomllib.loads(data.decode("utf-8")).get("build")
    return build if isinstance(build, dict) else {}


def cargo_lines(root: Path, size: int, notes: list[str]) -> list[str]:
    cpus = os.cpu_count() or 1
    text = os.environ.get("CARGO_BUILD_JOBS", "").strip()
    jobs = job_count("default" if text == "default" else number(text), cpus)
    source = "CARGO_BUILD_JOBS" if jobs else None
    if jobs is None:
        for path in (root / ".cargo" / "config.toml", home_dir("CARGO_HOME", ".cargo") / "config.toml"):
            jobs = job_count(read_file(path, cargo_config, notes).get("jobs"), cpus)
            if jobs:
                source = f"[build] jobs in {path}"
                break
    limit = max(1, size // CARGO_JOB_BYTES)
    if (jobs or cpus) <= limit:
        return []
    override = "; CARGO_BUILD_JOBS overrides the file, so unset it too" if source == "CARGO_BUILD_JOBS" else ""
    warning = (f"{WARN}cargo: {jobs or cpus} jobs ({source or 'unset, so the CPU count'}) is above {limit} for the "
               f"cargo size {machine.fmt(size)} (about {machine.fmt(CARGO_JOB_BYTES)} each); put this in "
               f".cargo/config.toml or pass `-j {limit}`{override}, or raise sizes.cargo in {machine.config_path()}")
    return [warning, f"{INDENT}[build]", f"{INDENT}jobs = {limit}"]


def build_lines(root: Path, config: dict) -> list[str]:
    if not sys.platform.startswith("linux") or not (used := used_tools(root, config)):
        return []
    path = machine.config_path()
    try:
        with contextlib.redirect_stderr(io.StringIO()):  # machine's own errors exit; here they are one note
            sizes, profiles = machine.load_config()
            path = machine.state_dir() / "profile"
            name = machine.active(profiles)
            path = machine.PROC / "meminfo"
            total, _ = machine.meminfo()
    except (SystemExit, ArithmeticError, RecursionError, ValueError):
        return [(f"{NOTE}{path}: unreadable or malformed, so there is no build memory advice "
                 "(`nonslop machine` says why)")]
    profile = profiles[name]
    lines = []
    for tool, check in (("gradle", gradle_lines), ("cargo", cargo_lines)):
        if tool not in used:
            continue
        size = sizes[tool]
        if not profile["max_heavy"] or size > total - profile["keep_free"]:
            why = ("max_heavy is 0" if not profile["max_heavy"] else
                   f"sizes.{tool} {machine.fmt(size)} is above MemTotal {machine.fmt(total)} - keep_free "
                   f"{machine.fmt(profile['keep_free'])}")
            lines.append(f"{WARN}{tool}: a {tool} build cannot start under profile {name}: {why}; switch with "
                         f"`nonslop machine use <profile>` or change {machine.config_path()}")
        lines += check(root, size, lines)
    return lines


# -- compaction -----------------------------------------------------------------------------------------------

def settings(data: bytes) -> dict:
    value = json.loads(data.decode("utf-8-sig"))
    if not isinstance(value, dict):
        raise TypeError("not an object")
    return value


def env_window(text: str) -> int | None:
    """The window Claude Code takes from the variable: `250000` or `250k`, at least MIN_WINDOW."""
    match = re.fullmatch(r"([0-9]+)([kKmM]?)", text.strip())
    if not match or not (count := number(match[1])):
        return None
    return max(MIN_WINDOW, count * {"": 1, "k": 1000, "m": 1_000_000}[match[2].lower()])


def set_window(value: object) -> int | None:
    """A settings file's window; Claude Code takes none under MIN_WINDOW."""
    tokens = bounded(value)
    return tokens if tokens and tokens >= MIN_WINDOW else None


def windows(data: dict) -> list[tuple[str, int | None]]:
    """(setting name, tokens or None for "auto") for the windows one settings file sets. /autocompact saves one
    per model under modelSettings; the model's name is not printed, since it is content of the file."""
    found = []
    models = data.get("modelSettings")
    for model in models.values() if isinstance(models, dict) else []:
        value = model.get("autoCompactWindow") if isinstance(model, dict) else None
        if set_window(value) or value == "auto":
            found.append(("modelSettings autoCompactWindow", set_window(value)))
    if value := set_window(data.get("autoCompactWindow")):
        found.append(("autoCompactWindow", value))
    return found


def variable(files: list[tuple[Path, dict]], name: str) -> tuple[str, object]:
    """(value, where) as a session would see it: a settings `env` entry replaces the shell's."""
    for path, data in files:
        table = data.get("env")
        if isinstance(table, dict) and isinstance(table.get(name), str):
            return table[name].strip(), path
    return os.environ.get(name, "").strip(), "the environment"


def switch_lines(files: list[tuple[Path, dict]]) -> list[str]:
    """The two settings that change whether compaction works at all."""
    found = []
    value, where = variable(files, PCT_ENV)
    if value:
        found.append(f"{WARN}compaction: {PCT_ENV} is set in {where}; it also compacts subagents early, so remove it")
    for path, data in files:
        if isinstance(enabled := data.get("autoCompactEnabled"), bool):
            if not enabled:
                found.append(f"{WARN}compaction: autoCompactEnabled is false in {path}; nothing compacts a long "
                             "coordinator session")
            break
    return found


def set_windows(files: list[tuple[Path, dict]]) -> list[tuple[str, int | None, object]]:
    """(setting name, tokens or None for "auto", where) from the source that decides the window."""
    value, where = variable(files, WINDOW_ENV)
    if window := env_window(value):
        return [(WINDOW_ENV, window, where)]
    for path, data in files:
        if found := [(name, window, path) for name, window in windows(data)]:
            return found
    return []


def low_window(config: dict, found: list[tuple[str, int | None, object]]) -> list[str]:
    context = config.get("context", {})
    budget = context.get("budget_tokens") if isinstance(context, dict) else None
    budget = positive_int(bounded(ASSUMED_BUDGET if budget is None else budget))  # 0 turns the budget off
    numbers = [item for item in found if item[1] is not None]
    if not budget or not numbers:
        return []
    name, window, where = min(numbers, key=lambda item: item[1])
    if window - COMPACT_MARGIN > budget:
        return []
    return [(f"{WARN}compaction: {name} {window} in {where} compacts near {window - COMPACT_MARGIN}, before "
             f"nonslop's save-the-state note at {budget} tokens; set at least "
             f"{max(MIN_WINDOW, budget + COMPACT_MARGIN + 1)}")]


def compaction_lines(root: Path, config: dict) -> list[str]:
    if remote_session():
        return []
    user = home_dir("CLAUDE_CONFIG_DIR", ".claude") / "settings.json"
    project = root / ".claude"
    notes: list[str] = []
    # Highest precedence first.
    files = [(path, read_file(path, settings, notes))
             for path in (project / "settings.local.json", project / "settings.json", user)]
    found = set_windows(files)
    advice = switch_lines(files) + low_window(config, found)
    if not found and not notes:  # a file that could not be read may set one
        advice.append(f"{NOTE}compaction: no auto-compact window is set; add \"autoCompactWindow\": "
                      f"{SUGGESTED_WINDOW} to {user}, or run `/autocompact {SUGGESTED_WINDOW // 1000}k`")
    return notes + advice


def lines(root: Path, config: dict) -> list[str]:
    return build_lines(root, config) + compaction_lines(root, config)
