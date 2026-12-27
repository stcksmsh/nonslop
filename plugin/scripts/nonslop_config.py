"""Shared helpers for nonslop hook scripts. Stdlib only, Python 3.11+."""

# annotations stay unevaluated, so an older Python loads this far and the hooks can say it is too old
from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn
from urllib.parse import quote

try:
    import tomllib
except ImportError:  # Python < 3.11: hooks stay silent in an unwired project and say this line in a wired one
    tomllib = None
TOO_OLD = None if tomllib else f"nonslop needs Python 3.11+, found {sys.version_info[0]}.{sys.version_info[1]}"

CONFIG_NAME = ".nonslop.toml"


class ConfigError(ValueError):
    """.nonslop.toml is not valid TOML. A ValueError, so the hooks that fail safe on one still do."""


def _excepthook(kind, error, trace) -> None:
    if issubclass(kind, ConfigError):
        print(f"nonslop: {error}", file=sys.stderr)  # one line instead of a traceback; the exit code stays 1
    else:
        sys.__excepthook__(kind, error, trace)


sys.excepthook = _excepthook


def usage_error(usage: str, code: int = 2) -> NoReturn:
    """A mistyped call exits 2, not 1, so a script can tell it from a failure."""
    print(usage, file=sys.stderr)
    raise SystemExit(code)


_EARLY_INPUT: list[dict] = []  # the hook input too_old_hook already read from stdin


def read_hook_input() -> dict:
    """Parse the hook JSON that Claude Code writes to stdin."""
    if _EARLY_INPUT:
        return _EARLY_INPUT.pop()
    if sys.stdin.isatty():
        return {}
    raw = sys.stdin.read()
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {"_unparsed": raw}
    return data if isinstance(data, dict) else {}  # `[]` or `"x"` is no hook input; callers call .get on it


def start_dir(hook_input: dict) -> Path:
    """The folder a hook works from: the session's `cwd`, or the one wired repository directly below it.

    A cloud session starts in the home folder with the repository cloned one level down. When `cwd` has
    no .nonslop.toml up its tree and is not inside a repository, and exactly one repository directly
    below it holds .nonslop.toml, hooks work from that repository. A nonslop checkout beside it does not
    count when there are others. Two or more left: none is picked.
    """
    cwd = Path(hook_input.get("cwd") or os.getcwd())
    return wired_child(cwd) or cwd


def wired_child(cwd: Path) -> Path | None:
    if find_config(cwd) is not None or any((d / ".git").exists() for d in (cwd, *cwd.parents)):
        return None
    # slopstop's hooks apply the same rule; import it only on this rare path, slop.py is large
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools" / "slopstop"))
    return importlib.import_module("slop").wired_child(cwd)


def find_config(start: Path) -> Path | None:
    """Walk up from `start` to the nearest .nonslop.toml, but not out of the git repository.

    A repository nested in a wired one (a scratch clone, a vendored repo) is not wired by its parent.
    """
    for directory in (start, *start.parents):
        candidate = directory / CONFIG_NAME
        if candidate.is_file():
            return candidate
        if (directory / ".git").exists():  # a directory in worktrees, a file in linked worktrees
            return None
    return None


def wired_elsewhere(start: Path) -> str | None:
    """Where a linked worktree without .nonslop.toml is wired from: its main checkout or origin's default
    branch, whichever has the file. Deleting the worktree's copy must not switch the hooks off there.
    None outside a linked worktree, so an unwired repository costs no git call."""
    top = next((d for d in (start, *start.parents) if (d / ".git").exists()), None)
    if top is None or not (top / ".git").is_file():  # a directory in a main checkout, a file in a linked worktree
        return None
    main = main_root(start)
    if main is not None and (main / CONFIG_NAME).is_file():
        return f"the main checkout `{main}`"
    branch = default_branch(start)
    if git_out(["cat-file", "-e", f"origin/{branch}:{CONFIG_NAME}"], start)[0] == 0:
        return f"`origin/{branch}`"
    return None


def load_config(start: Path) -> tuple[dict, Path] | None:
    """Return (config, project_root), or None when the project is not wired.

    A project without .nonslop.toml gets no nonslop behaviour at all, so the
    plugin can be enabled user-wide without touching unrelated repos.
    """
    path = find_config(start)
    if path is None:
        return None
    return parse_config(path), path.parent


def load_checked_config(start: Path) -> tuple[dict, Path] | None:
    """load_config, then check_types: for the hooks that read the tables it covers. The slice commands
    tolerate a mistyped [done] or [commands] and report it themselves, so they keep load_config."""
    loaded = load_config(start)
    if loaded is not None:
        check_types(loaded[0])
    return loaded


def _whole_number(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


# [table] -> key -> (what it must be, test): the keys the hooks read, outside the [commands], [done].run
# and [verify].run checks that gates.py makes itself.
TABLE_KEYS: dict[str, dict[str, tuple[str, Callable[[object], bool]]]] = {
    "commands": {},
    "merge": {},
    "env": {"scratch": ("a path string", lambda v: isinstance(v, str)),
            "audio_sink": ("a string", lambda v: isinstance(v, str))},
    "done": {"branch_prefix": ("a string", lambda v: isinstance(v, str)),
             "min_free_gb": ("a number", lambda v: _whole_number(v) or isinstance(v, float)),
             "require": ("a list of check names", _strings),
             "auto_clean": ("true or false", lambda v: isinstance(v, bool)),
             "plain": ("true or false", lambda v: isinstance(v, bool)),
             "stop_retries": ("a whole number", _whole_number)},
    "rules": {"notes": ("a list of strings", _strings)},
    "state": {"file": ("a path string", lambda v: isinstance(v, str))},
}


def check_types(config: dict) -> None:
    """ConfigError naming `[table]` or `[table].key` and what it must be, for a wrong type in a table the
    hooks read. An absent table or key is fine, and so is an empty table."""
    for table, keys in TABLE_KEYS.items():
        section = config.get(table, {})
        if not isinstance(section, dict):
            raise ConfigError(f"[{table}] must be a table")
        for key, (expected, valid) in keys.items():
            if key in section and not valid(section[key]):
                raise ConfigError(f"[{table}].{key} must be {expected}, got {section[key]!r}")


# Every table of .nonslop.toml the code reads, with its keys; None where the names are the project's own.
# The [slop] keys are slop.py's DEFAULTS, listed here because a session start must not import it.
KNOWN_KEYS: dict[str, frozenset[str] | None] = {name: None if keys is None else frozenset(keys.split()) for name, keys in {
    "commands": None,
    "slop": "base max_findings stop_retries exclude protected disable warn block jscpd_min_tokens "
            "allow_suppressions large_file_lines allow_suppress clone_min_lines",
    "slice": "max_in_flight max_review_rounds",
    "done": "branch_prefix require run gate_timeout_s plain auto_clean min_free_gb stop_retries expect",
    "verify": "run setup",
    "merge": "guard require allow_no_ci coordinator",
    "guard": "secret_read",
    "context": "budget_tokens cloud_base_tokens",
    "state": "file",
    "env": "scratch audio_sink",
    "docs": "index check header_exempt uncovered_ignore",
    "queue": "tests run gate select reuse full_every_h max_age_h timeout_s jobs env set_env trust depends branch_prefix",
    "commits": "check subject_max body",
    "rules": "notes self_fix no_attribution ci_polling",
}.items()}
TEXT_LIMIT = 80  # characters of one string out of the file
NAMES_SHOWN = 20
NOTES_LIMIT = 1000  # of all the notes at a session start: a cloned file must not push the rules out of it
ROOMS = (400, 200, 100, 50, 20)  # characters for one list of them, tried in this order until the notes fit


def _one_line(value: object, limit: int | None = TEXT_LIMIT) -> str:
    """`value` from a file that may not be the user's, as a piece of one line, cut at `limit` characters."""
    text = " ".join("".join(c if c.isprintable() else " " for c in str(value)).split()).replace("`", "'")
    return text if limit is None or len(text) <= limit else text[:limit - 3] + "..."


def _some(values: list, room: int | None, show: str = "{}") -> str:
    """`values` on one line. With `room`, about that many characters of them, never less than the first
    one, then "and N more"; without, all of them in full."""
    shown, used = [], 0
    for value in values:
        text = _one_line(value, None if room is None else min(room, TEXT_LIMIT))
        used += len(text) + 2
        if room is not None and shown and (used > room or len(shown) == NAMES_SHOWN):
            break
        shown.append(show.format(text))
    more = len(values) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more else "")


def _table(config: dict, name: str) -> dict:
    value = config.get(name)
    return value if isinstance(value, dict) else {}


def _unknown_in(tables: dict, profile: str = "") -> list[str]:
    found = []
    for name, value in tables.items():
        if name not in KNOWN_KEYS:
            found.append(f"{profile}.{name}" if profile else f"[{name}]" if isinstance(value, dict) else name)
        elif (known := KNOWN_KEYS[name]) is not None and isinstance(value, dict):
            table = f"{profile}.{name}." if profile else f"[{name}]."
            found.extend(table + key for key in value if key not in known)
    return found


def unknown_keys(path: Path) -> list[str]:
    """The tables and keys of the file that nothing reads. Read without the profile laid over it, so a key
    of either side is named once and where it stands."""
    with path.open("rb") as handle:
        written = tomllib.load(handle)
    profiles = written.pop("profile", {})
    found = _unknown_in(written)
    for side_name, tables in profiles.items() if isinstance(profiles, dict) else ():
        if side_name in SIDES and isinstance(tables, dict):
            found += _unknown_in(tables, f"[profile.{side_name}]")
        else:
            found.append(f"[profile.{side_name}]")
    return found


def _values(value: object) -> list:
    return value if isinstance(value, list) else [value]


def _excludes_everything(exclude: object) -> list:
    """The entries that leave nothing to check; excluding a vendored folder is ordinary. The list is read as
    slop.py reads it, where a string counts as its characters, so "vendor/**" holds "*"."""
    entries = list(exclude) if isinstance(exclude, (str, list, dict)) else []
    return [entry for entry in entries if entry in ("*", "**", "**/*")]


def config_effects(config: dict, room: int | None = ROOMS[0]) -> str:
    """One line saying what the config runs at Stop and what it switches off, or "" when it does neither.
    Every switch is named by its key however little `room` its values get."""
    commands, done, slop = _table(config, "commands"), _table(config, "done"), _table(config, "slop")
    parts = []
    if isinstance(run := done.get("run"), list) and run:
        parts.append("runs at Stop: " + _some([commands.get(str(name)) or name for name in run], room, "`{}`"))
    if done.get("auto_clean") and (clean := commands.get("clean")):  # as done_check.auto_clean decides
        parts.append("runs when the finish checks pass: " + _some([clean], room, "`{}`"))
    off = []
    if done.get("plain", True) is not True:
        off.append("[done].plain = false")
    for key in ("disable", "warn"):
        if value := slop.get(key):
            off.append(f"[slop].{key} = {_some(_values(value), room)}")
    if slop.get("allow_suppressions"):
        off.append("[slop].allow_suppressions = true")
    if value := slop.get("allow_suppress"):
        off.append(f"[slop].allow_suppress = {_some(_values(value), room)}")
    if every := _excludes_everything(slop.get("exclude")):
        off.append(f"[slop].exclude = {_some(every, room)}")
    if not _table(config, "guard").get("secret_read", True):
        off.append("[guard].secret_read = false")
    if _table(config, "merge").get("guard", True) is False:
        off.append("[merge].guard = false")
    if off:
        parts.append("switches off: " + "; ".join(off))
    return f"nonslop: {CONFIG_NAME} " + ". It ".join(parts) if parts else ""


def _path(path: Path, room: int | None) -> str:
    """A path cut at the front, where it says least."""
    text = _one_line(path, None)
    limit = None if room is None else max(room, 60)
    return text if limit is None or len(text) <= limit else "..." + text[3 - limit:]


def misplaced_config(root: Path, room: int | None = ROOMS[0]) -> str:
    """A warning when the config's folder is below the git root, where only part of nonslop finds it."""
    top = next((d for d in (root, *root.parents) if (d / ".git").exists()), None)  # a file in a linked worktree
    if top is None or top == root:
        return ""
    return (f"WARNING: nonslop: {_path(root / CONFIG_NAME, room)} is below the git root, so parts of nonslop "
            f"are off: move it to the git root, {_path(top, room)}.")


def config_notes(config: dict, root: Path, full: bool = False) -> list[str]:
    """What the main session and `doctor` say about the config in `root`: one line each, none for a config
    with nothing to say. Together they stay within NOTES_LIMIT characters unless `full`."""
    unknown = unknown_keys(root / CONFIG_NAME)
    for room in (None,) if full else ROOMS:
        lines = [line for line in (
            misplaced_config(root, room),
            f"WARNING: nonslop: {CONFIG_NAME} has unknown tables or keys, which do nothing: {_some(unknown, room)}."
            if unknown else "",
            config_effects(config, room),
        ) if line]
        if len("\n".join(lines)) <= NOTES_LIMIT:
            break
    return lines


def parse_config(path: Path) -> dict:
    if tomllib is None:
        raise ConfigError(TOO_OLD)
    try:
        with path.open("rb") as handle:
            return apply_profile(tomllib.load(handle))
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{CONFIG_NAME}: {error}") from None


SIDES = ("laptop", "cloud")


def side() -> str:
    """Which swarm this process runs in: `NONSLOP_SIDE` when set to a side, else `cloud` in a Claude Code
    cloud session (`CLAUDE_CODE_REMOTE=true`), else `laptop`."""
    chosen = os.environ.get("NONSLOP_SIDE", "")
    if chosen in SIDES:
        return chosen
    return "cloud" if os.environ.get("CLAUDE_CODE_REMOTE") == "true" else "laptop"


def apply_profile(config: dict) -> dict:
    """Lay `[profile.<side>]` over the rest of the config, key by key inside each table.

    `[profile.cloud.commands] test = "..."` replaces only `[commands].test` in a cloud session; every other
    key keeps the file's value. A profile value that is not a table replaces the top-level key whole.
    """
    profiles = config.get("profile")
    overlay = profiles.get(side()) if isinstance(profiles, dict) else None
    if not isinstance(overlay, dict):
        return config
    for name, value in overlay.items():
        base = config.get(name)
        if isinstance(value, dict) and isinstance(base, dict):
            config[name] = {**base, **value}
        else:
            config[name] = value
    return config


# A Co-Authored-By trailer naming Claude or Anthropic's noreply address, a Claude-Session trailer, a line that is only a
# claude.ai/code session link, or a line that is only "Generated with/by Claude Code" (plain or as a link). The words "Claude Code" or a session link in
# ordinary prose are not attribution.
_SESSION_URL = r"https://claude\.ai/code/session_[^\s)>\]]*"
ATTRIBUTION = re.compile(r"^[ \t]*(?:co-authored-by:[^\n]*(?:\bclaude\b|noreply@anthropic\.com)[^\n]*"
                         r"|claude-session:[^\n]*"
                         rf"|<?{_SESSION_URL}>?[ \t]*"
                         rf"|\[[^\]\n]*\]\(<?{_SESSION_URL}>?\)[ \t]*"
                         r"|(?:\U0001F916[ \t]*)?[_*]*generated[ \t]+(?:with|by)[ \t]+(?:claude[ \t]+code|\[claude[ \t]+code\]\([^)\n]*\))[_*]*[ \t]*)$",
                         re.IGNORECASE | re.MULTILINE)


def attribution_lines(text: str) -> list[str]:
    """The lines of `text` that attribute the work to Claude."""
    return [hit.group(0).strip() for hit in ATTRIBUTION.finditer(text)]


def no_attribution(config: dict) -> bool:
    """`[rules] no_attribution`: true unless the project sets it to false. ConfigError when it is not a boolean."""
    rules = config.get("rules", {})
    value = rules.get("no_attribution", True) if isinstance(rules, dict) else True
    if not isinstance(value, bool):
        raise ConfigError(f"[rules].no_attribution must be true or false, got {value!r}")
    return value


def self_fix(config: dict) -> bool:
    """`[rules] self_fix`: true unless the project sets it to false. ConfigError when it is not a boolean."""
    rules = config.get("rules", {})
    value = rules.get("self_fix", True) if isinstance(rules, dict) else True
    if not isinstance(value, bool):
        raise ConfigError(f"[rules].self_fix must be true or false, got {value!r}")
    return value


def ci_polling(config: dict) -> bool:
    """`[rules] ci_polling`: true unless the project sets it to false. ConfigError when it is not a boolean."""
    rules = config.get("rules", {})
    value = rules.get("ci_polling", True) if isinstance(rules, dict) else True
    if not isinstance(value, bool):
        raise ConfigError(f"[rules].ci_polling must be true or false, got {value!r}")
    return value


def attribution_problem(info: dict, base: str, config: dict, repo: str) -> str | None:
    """Why a pull request whose title or body credits Claude may not merge, unless the project opts out."""
    try:
        if not no_attribution(config):
            return None
    except ConfigError as error:
        where = f"{repo}'s" if repo else "this project's"
        return f"{where} .nonslop.toml: {error}. Fix it and retry the merge."
    lines = attribution_lines(f"{info['title']}\n{info['body']}")
    if not lines:
        return None
    return (f"pull request #{info['number']} credits Claude in its title or body:\n- " + "\n- ".join(lines)
            + "\nRemove those lines: write the body without them to a file, run "
            f"`gh api -X PATCH {base}/pulls/{info['number']} -F body=@<file>` (or `-f title=...` for the title), "
            "and retry the merge.")


def scratch_dir(config: dict, root: Path) -> Path:
    """Project-local scratch. Never the home directory or the plugin data dir."""
    relative = config.get("env", {}).get("scratch", ".claude/tmp")
    directory = root / relative / "nonslop"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def tree_state(cwd: Path) -> str:
    """Fingerprint of HEAD, uncommitted changes and untracked files (by size and mtime), the same from any
    directory of the checkout.

    Raises subprocess.TimeoutExpired once the git deadline passes (see git_deadline)."""
    digest = hashlib.sha256()
    for args in (["git", "rev-parse", "HEAD"], ["git", "diff", "HEAD", "--binary"]):
        digest.update(subprocess.run(args, cwd=cwd, capture_output=True, check=False, timeout=_git_timeout(None)).stdout)
    top = worktree_root(cwd) or cwd  # ls-files lists only what is below where it runs
    untracked = subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "-z"],
                               cwd=top, capture_output=True, check=False, timeout=_git_timeout(None)).stdout
    for name in sorted(filter(None, untracked.split(b"\0"))):
        try:
            stat = (top / os.fsdecode(name)).stat()
        except OSError:
            continue
        digest.update(name + f"\0{stat.st_size}\0{stat.st_mtime_ns}\0".encode())
    return digest.hexdigest()


def session_file(config: dict, root: Path, session_id: str, suffix: str) -> Path:
    """A per-session file in scratch: `.txt` the start record, `.late` the cloud rules marker,
    `.context` the context estimate (see context_budget.py), `.plain` what done-check's plain check last judged,
    `.start` what was uncommitted at the start and `.plain-slop` what slop-stop's plain check last judged."""
    return scratch_dir(config, root) / "sessions" / f"{re.sub(r'[^A-Za-z0-9_-]', '_', session_id)}{suffix}"


def _start_file(config: dict, root: Path, session_id: str) -> Path:
    return session_file(config, root, session_id, ".txt")


def remote_session() -> bool:
    """A Claude Code cloud session: no transcript on disk, and SessionStart context never reaches the model."""
    return os.environ.get("CLAUDE_CODE_REMOTE") == "true"


def file_mark(path: Path) -> list[int] | None:
    """Size and mtime, which tell a later look whether the file changed; None when there is no file."""
    try:
        stat = path.lstat()
    except OSError:
        return None
    return [stat.st_size, stat.st_mtime_ns]


def dirty_files(top: Path) -> dict[str, list[int] | None] | None:
    """Every modified or untracked file of the checkout at `top` with its file_mark, or None if git cannot say."""
    try:
        result = subprocess.run(["git", "--no-optional-locks", "status", "--porcelain", "-z", "--no-renames",
                                 "--untracked-files=all"], cwd=top, capture_output=True, check=False,
                                timeout=_git_timeout(20))
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    names = [os.fsdecode(entry[3:]) for entry in result.stdout.split(b"\0") if entry]
    return {name: file_mark(top / name) for name in names}


def _record_start_files(config: dict, root: Path, cwd: Path, session_id: str) -> None:
    """HEAD and the uncommitted files at the start, so slop-stop can tell a plain session's own changes."""
    since = int(time.time())
    top = worktree_root(cwd)
    files = dirty_files(top) if top else None
    if files is None:
        return
    code, head = git_out(["rev-parse", "-q", "--verify", "HEAD"], top)
    if code != 0 and git_out(["rev-parse", "--git-dir"], top)[0] != 0:  # out of time, not "no commit yet"
        return
    write_json(session_file(config, root, session_id, ".start"),
               {"top": str(top), "head": head if code == 0 else "", "since": since, "files": files})


def record_session_resume(config: dict, root: Path, cwd: Path, session_id: str) -> None:
    """Take the start data anew, so what changed between the sessions is not blamed on the resumed one.
    The old data goes first: when new data cannot be taken, there is no plain slop check."""
    with contextlib.suppress(OSError):  # an unwritable scratch dir: a hook of a resume says nothing
        session_file(config, root, session_id, ".start").unlink(missing_ok=True)
        _record_start_files(config, root, cwd, session_id)


def record_session_start(config: dict, root: Path, cwd: Path, session_id: str) -> None:
    if not session_id:
        return
    try:
        path = _start_file(config, root, session_id)
        if path.exists():  # SessionStart fires again on compaction; keep the state from the real start
            return
        try:
            state = tree_state(cwd)
        except (OSError, subprocess.TimeoutExpired):
            # no git, or out of time: the start is still recorded, and Stop, finding no fingerprint that
            # matches, checks the session as it would without a record
            state = ""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(state, encoding="utf-8")
        _record_start_files(config, root, cwd, session_id)
    except OSError:  # an unwritable scratch dir: the session goes on without a start record
        return


def started_here(config: dict, root: Path, session_id: str) -> bool:
    """Did SessionStart (or a late start, see session_start.py --late) already run for this session here?"""
    return bool(session_id) and _start_file(config, root, session_id).exists()


def unchanged_since_start(config: dict, root: Path, cwd: Path, session_id: str) -> bool:
    """True when this session has changed nothing yet; its Stop must not judge work done before it."""
    if not session_id:
        return False
    try:
        recorded = _start_file(config, root, session_id).read_text(encoding="utf-8")
    except OSError:  # no recorded start (resumed session, subagent worktree): check as before
        return False
    return recorded == tree_state(cwd)


_GIT_DEADLINE: list[float] = []  # time.monotonic() by which this process's git calls must end


def git_deadline(seconds: float) -> None:
    """End every later git call of this process within `seconds` from now. A hook killed at its timeout
    loses all it has not printed, so a hook sets this to fit its git calls inside its own timeout."""
    _GIT_DEADLINE[:] = [time.monotonic() + seconds]


def _git_timeout(timeout: float | None) -> float | None:
    if not _GIT_DEADLINE:
        return timeout
    left = max(_GIT_DEADLINE[0] - time.monotonic(), 0.0)
    return left if timeout is None else min(timeout, left)


def git_out(args: list[str], cwd: Path, timeout: float = 20) -> tuple[int, str]:
    """Run git, return (exit code, stripped stdout). A git that cannot run, or runs past the git
    deadline, reads as exit 1."""
    timeout = _git_timeout(timeout)
    if timeout <= 0:
        return 1, ""
    try:
        result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""
    return result.returncode, result.stdout.strip()


def main_root(cwd: Path) -> Path | None:
    """The main checkout this directory belongs to, also from inside a linked worktree."""
    code, common = git_out(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd)
    if code != 0 or not common:
        return None
    path = Path(common)
    return path.parent if path.name == ".git" else path


def worktree_root(cwd: Path) -> Path | None:
    code, top = git_out(["rev-parse", "--show-toplevel"], cwd)
    return Path(top) if code == 0 and top else None


def default_branch(cwd: Path) -> str:
    """Name of the remote's default branch, without `origin/`."""
    code, ref = git_out(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], cwd)
    if code == 0 and ref.startswith("origin/"):
        return ref.removeprefix("origin/")
    for name in ("main", "master"):
        if git_out(["rev-parse", "--verify", "-q", f"origin/{name}"], cwd)[0] == 0:
            return name
    return "main"


# A Stop block makes the agent write one more message, and the user reads that one instead of the report before it.
FINAL_REPORT = ("The user reads your last message: when you finish, give your full final report again, brought up "
                "to date, not only a note about this finding.")


def missing_base(cwd: Path, against: str = "", head: str = "HEAD") -> str:
    """Why `head` cannot be compared with `origin/<against>` (the default branch if none), so that its changes
    would read as none, or "". Without an origin or a commit there is nothing to compare."""
    if git_out(["remote", "get-url", "origin"], cwd)[0] != 0 or git_out(["rev-parse", "--verify", "-q", head], cwd)[0] != 0:
        return ""
    name = against or default_branch(cwd)
    if git_out(["merge-base", f"origin/{name}", head], cwd)[0] == 0:
        return ""
    if git_out(["rev-parse", "--is-shallow-repository"], cwd)[1] == "true":
        fix = "This clone is shallow: run `git fetch --unshallow`"
    else:
        fix = "Run `git fetch origin`, then `git remote set-head origin -a`"
    return (f"cannot tell what changed, so it was not checked: `origin/{name}` is not in this clone or shares no "
            f"history with it. {fix}")


def state_dir(config: dict, cwd: Path) -> Path:
    """Where nonslop keeps what must outlive one worktree: the main checkout's scratch.

    A builder's worktree has its own (ignored, empty) scratch; slice records written there would be
    invisible to the coordinator and to the next builder.
    """
    root = main_root(cwd) or worktree_root(cwd) or cwd
    return scratch_dir(config, root)


def write_json(path: Path, data: object) -> None:
    """Replace `path` in one step, so a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


BUILDER = "nonslop:builder"
# Claude Code asks a subagent to retry a denied SubagentHandback up to three times and then ends it
# without delivering its report. The finish checks stop denying before that, so a report is never lost.
HANDBACK_DENIALS = 2
FINISH_CHECKS = ("slop-stop", "done-check")
RELEASE_WAIT = 120  # seconds done-check waits for slop-stop's verdict on the same hand-back
RELEASE_LINES = 40


def handback_report(hook_input: dict) -> str | None:
    """The report in the SubagentHandback call a PreToolUse hook fired on, or None for any other event."""
    if hook_input.get("hook_event_name") != "PreToolUse" or hook_input.get("tool_name") != "SubagentHandback":
        return None
    tool_input = hook_input.get("tool_input")
    return str(tool_input.get("message") or "") if isinstance(tool_input, dict) else ""


def last_handback(hook_input: dict) -> str:
    """At SubagentStop: the tool_use id of the SubagentHandback call that delivered the subagent's report, or "".

    The payload does not say whether the report already went out through SubagentHandback; the
    subagent's transcript does. Only its tail is read: the hand-back is the last tool call. A hand-back
    counts only when its result shows delivery: one a PreToolUse hook denied delivered nothing, and the
    builder may end its turn with plain text after it.
    """
    path = hook_input.get("agent_transcript_path")
    if not path:
        return ""
    try:
        with open(os.path.expanduser(path), "rb") as handle:
            handle.seek(max(0, handle.seek(0, os.SEEK_END) - 1_000_000))
            lines = handle.read().splitlines()
    except OSError:
        return ""
    last, delivered = "", False
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:  # also the line the seek cut in half
            continue
        if not isinstance(record, dict) or not isinstance(record.get("message"), dict):
            continue
        content = record["message"].get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if record.get("type") == "assistant" and block.get("type") == "tool_use":
                last = str(block.get("id") or "") if block.get("name") == "SubagentHandback" else ""
                delivered = False
            elif (record.get("type") == "user" and block.get("type") == "tool_result" and last
                  and block.get("tool_use_id") == last):
                result = record.get("toolUseResult")
                delivered = (not block.get("is_error") and isinstance(result, dict)
                             and result.get("success") is True)
    return last if delivered else ""


def _handback_file(config: dict, cwd: Path, hook: str, agent: str) -> Path:
    return state_dir(config, cwd) / "handback" / f"{re.sub(r'[^A-Za-z0-9_-]', '_', agent)}.{hook}.json"


def handback_denials(config: dict, cwd: Path, agent: str, hooks: tuple[str, ...] = FINISH_CHECKS,
                     current: str = "") -> int:
    """Earlier SubagentHandback calls in this agent's current turn that one of `hooks` denied.

    Both hooks run on the same call at the same time, so the other one may already have recorded a
    denial of `current`, the call being judged; it is not an earlier call and is not counted. Each hook
    writes only its own file, and write_json replaces it in one step, so a read never sees half a file."""
    denied: set[str] = set()
    for hook in hooks:
        denied.update(read_json(_handback_file(config, cwd, hook, agent)).get("denied", []))
    denied.discard(current)
    return len(denied)


def note_handback(config: dict, cwd: Path, hook: str, hook_input: dict, denied: bool,
                  started: float = 0.0, released: str = "") -> float:
    """Remember what `hook` decided on this SubagentHandback call, for the next call and for SubagentStop.

    Each hook keeps its own file: both run on the same call at the same time. `released` holds the
    findings when `hook` let this call through as a release; `started` is when this run of `hook` began,
    which identifies the call when the payload carries no tool_use_id. Returns when `hook`'s run on the
    previous call began, 0 if there was none."""
    path = _handback_file(config, cwd, hook, hook_input.get("agent_id", ""))
    state = read_json(path)
    previous = state.get("last") if isinstance(state.get("last"), dict) else {}
    state["last"] = {"call": hook_input.get("tool_use_id") or "", "started": started, "released": released}
    # Without an id every call would look like the same one and the release would never come.
    tool_use = hook_input.get("tool_use_id") or f"no-id-{uuid.uuid4().hex}"
    if denied:
        state["denied"] = sorted({*state.get("denied", []), tool_use})
    else:
        state["checked"] = tool_use
    write_json(path, state)
    return _number(previous.get("started"))


def _number(value: object) -> float:
    """A time read back from a hook's state file; 0 when it is missing or not a number."""
    return float(value) if isinstance(value, (int, float)) else 0.0


def released_by(config: dict, cwd: Path, hook: str, hook_input: dict, started: float, previous: float,
                wait: float = RELEASE_WAIT) -> str | None:
    """The findings `hook` released this SubagentHandback call with ("" when it did not release it), or
    None when `hook` noted nothing for this call within `wait` seconds.

    Claude Code does not document how it combines updatedInput from several hooks on one call, so only
    done-check rewrites the report, and it reads slop-stop's verdict on the same call from here.
    `started` and `previous` are when the caller's runs on this call and the previous one began. Without
    a tool_use_id the call is told apart by start time: both hooks start on a call together, so a note
    that began nearer `started` than `previous` is this call's. When `hook` has noted no hand-back of this
    agent yet it is not waited for: it cannot have released a first call, and may not be installed."""
    path = _handback_file(config, cwd, hook, hook_input.get("agent_id", ""))
    if not path.exists():
        return None
    call = hook_input.get("tool_use_id") or ""
    deadline = time.monotonic() + wait
    while True:
        last = read_json(path).get("last")
        if isinstance(last, dict) and last.get("call", "") == call and (
                call or _number(last.get("started")) > (started + previous) / 2):
            return str(last.get("released") or "")
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.1)


def with_findings(tool_input: dict, findings: list[str]) -> dict:
    """`tool_input` of a released hand-back with the open findings appended to its report, so they reach the
    coordinator with it. Past RELEASE_LINES lines the rest is cut and counted."""
    lines = [line for line in findings if line.strip()]
    if len(lines) > RELEASE_LINES:
        cut = len(lines) - RELEASE_LINES
        lines = [*lines[:RELEASE_LINES], f"... {cut} more line{'s' if cut != 1 else ''} cut"]
    message = str(tool_input.get("message") or "").rstrip()
    block = "nonslop: released with open finish-check findings:\n" + "\n".join(lines)
    return {**tool_input, "message": f"{message}\n\n{block}" if message else block}


def handback_checked(config: dict, cwd: Path, hook: str, agent: str, tool_use: str) -> bool:
    """At SubagentStop: True when `hook` already ran on the hand-back `tool_use`. The turn is over, so
    what was noted during it is dropped."""
    path = _handback_file(config, cwd, hook, agent)
    state = read_json(path)
    path.unlink(missing_ok=True)
    return bool(tool_use) and state.get("checked") == tool_use


def branch_pulls_path(base: str, owner: str, branch: str) -> str:
    """REST path listing a branch's pull requests, open or not. `gh pr` uses GraphQL, which cloud sessions refuse."""
    return f"{base}/pulls?head={owner}:{quote(branch, safe='/')}&state=all&per_page=100"


def pull_from_rest(found: object) -> dict | None:
    """number, headRefName, headRefOid, baseRefName ("" when the answer names none), state (OPEN, CLOSED or
    MERGED), title and body of a REST pull request, or a REST list of a branch's pull requests (its open one
    first, else the newest). None when the shape is off."""
    if isinstance(found, list):
        pulls = [p for p in found if isinstance(p, dict)]
        found = next((p for p in pulls if p.get("state") == "open"), pulls[0] if pulls else None)
    if not isinstance(found, dict):
        return None
    try:
        head, number = found["head"], int(found["number"])
        info = {"number": number, "headRefName": head["ref"], "headRefOid": head["sha"],
                "state": "MERGED" if found.get("merged_at") else str(found["state"]).upper(),
                "baseRefName": ref if isinstance(into := found.get("base"), dict)
                               and isinstance(ref := into.get("ref"), str) else "",
                **{key: text if isinstance(text := found.get(key), str) else "" for key in ("title", "body")}}
    except (KeyError, TypeError, ValueError):
        return None
    ok = isinstance(info["headRefName"], str) and isinstance(info["headRefOid"], str)
    return info if ok and re.fullmatch(r"[0-9a-f]{40}", info["headRefOid"]) else None


HOOK_SCRIPTS = {"guard.py", "session_start.py", "pre_compact.py", "slop_stop.py", "done_check.py",
                "context_budget.py", "log_event.py"}


def too_old_hook() -> None:
    """On Python < 3.11 a hook in an unwired project exits 0 here, before it imports modules that may not
    load on that Python: a failing hook blocks every tool call, in every repository. A wired project's
    hook goes on, and its input is kept for read_hook_input."""
    script = Path(sys.argv[0])
    if script.name not in HOOK_SCRIPTS or script.resolve().parent != Path(__file__).resolve().parent:
        return
    hook_input = read_hook_input()
    start = start_dir(hook_input)
    if find_config(start) is None and wired_elsewhere(start) is None:
        sys.exit(0)
    _EARLY_INPUT.append(hook_input)


if TOO_OLD:
    too_old_hook()
