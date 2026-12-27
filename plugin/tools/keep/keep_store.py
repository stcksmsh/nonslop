"""The record: one TOML file per behaviour and per request below .nonslop/keep, and what stays on this machine."""
import hashlib
import json
import os
import re
import subprocess
import tomllib
from datetime import date
from pathlib import Path

KEEP = ".nonslop/keep"
SETTINGS = f"{KEEP}/keep.toml"
# Settings that decide what runs, or where: one that came with the repository is not trusted, see `strangers`.
RUNNING = ("build", "serve", "python", "link", "env", "pass_env", "where", "image")
CALL = ("run", "request", "headers", "body", "python", "stdin")
KNOWN = {"build": str, "serve": str, "python": str, "where": str, "image": str, "link": list, "pass_env": list,
         "ignore": list, "programs": list, "env": dict, "port": int, "budget": int, "step_timeout": int,
         "serve_timeout": int, "build_timeout": int, "learn_prompts": bool, "ask_for_checks": bool}
ORDER = ("title", "from", "recorded", "proves", "timeout", "files", "step", "wrote", "exact", "shown_files", "changed",
         "retired")


class KeepError(Exception):
    """Something the user has to set right; its text is the whole message."""


def string(text: str) -> str:
    """`text` as a TOML string, over several lines when it has several, so that git diffs and merges it by line."""
    quoted = json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")
    one_line = "\n" not in text.rstrip("\n")
    if one_line and '"' not in text and "\\" not in text:
        return quoted
    if not re.search(r"[\x00-\x08\x0b-\x1f\x7f]|'''", text) and not text.endswith("'"):
        return f"'''\n{text}'''" if "\n" in text or "'" in text else f"'{text}'"
    if one_line:
        return quoted
    # a real line break for each \n that is not the end of an escaped backslash
    body = re.sub(r"\\(.)", lambda found: "\n" if found[1] == "n" else found[0], quoted[1:-1])
    return f'"""\n{body}"""'


def key(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else json.dumps(name, ensure_ascii=False).replace(
        "\x7f", "\\u007f")


def value(item: bool | int | str | dict | list) -> str:
    if isinstance(item, bool):
        return "true" if item else "false"
    if isinstance(item, int):
        return str(item)
    if isinstance(item, str):
        return string(item)
    if isinstance(item, dict):
        return "{ " + ", ".join(f"{key(name)} = {value(part)}" for name, part in item.items()) + " }"
    if len(item) > 3:
        return "[\n" + "".join(f"  {value(part)},\n" for part in item) + "]"
    return "[" + ", ".join(map(value, item)) + "]"


def is_tables(item: object) -> bool:
    return isinstance(item, list) and bool(item) and isinstance(item[0], dict)


def dump(data: dict) -> str:
    """TOML for the shapes the record has: plain values, tables of strings, and lists of tables."""
    lines = [f"{key(name)} = {value(item)}" for name, item in data.items()
             if not isinstance(item, dict) and not is_tables(item)]
    for name, item in data.items():
        if isinstance(item, dict):
            lines += ["", f"[{key(name)}]", *(f"{key(part)} = {value(inner)}" for part, inner in item.items())]
        elif is_tables(item):
            for table in item:
                lines += ["", f"[[{key(name)}]]", *(f"{key(part)} = {value(inner)}" for part, inner in table.items())]
    return "\n".join(lines).lstrip("\n") + "\n"


def sides(text: str) -> tuple[str, str] | None:
    """Both versions of a file that git left with conflict markers, None when it holds none."""
    if not re.search(r"^<{7} ", text, re.MULTILINE):
        return None
    ours, theirs, now = [], [], "both"
    for line in text.split("\n"):
        if re.match(r"<{7} |\|{7}|={7}$|>{7} ", line):
            now = {"<": "ours", "|": "old", "=": "theirs", ">": "both"}[line[0]]
            continue
        if now in ("both", "ours"):
            ours.append(line)
        if now in ("both", "theirs"):
            theirs.append(line)
    return "\n".join(ours), "\n".join(theirs)


def call_of(check: dict) -> list:
    """What the check does, without what it expects."""
    return [check.get("files", {}), [{name: step[name] for name in CALL if name in step} for step in check["step"]]]


def digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def slug(text: str, room: int = 40) -> str:
    words = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return words[:room].rsplit("-", 1)[0] if len(words) > room else words


def first_line(text: str) -> str:
    head = text.strip().split("\n")[0]
    return head if head == text.strip() and len(head) <= 100 else head[:97] + "..."


def name_step(step: dict) -> str:
    return first_line(step.get("run") or step.get("request") or step["python"])


def title(check: dict) -> str:
    """The check in one line: what its last step that counts does."""
    names = [name_step(step) for step in check["step"] if not step.get("quiet")] or [name_step(check["step"][-1])]
    return names[-1] if len(names) == 1 else f"{names[-1]}  (after {len(names) - 1} more)"


def check_id(check: dict) -> str:
    last = title(check).split("  (after")[0]
    call = call_of(check)
    if any(step.get("quiet") for step in check["step"]):
        call.append([step.get("quiet", False) for step in check["step"]])
    name = slug(re.sub(r"\bpython3?\b|\bnode\b|\S*/|\.(?:py|js|rb|sh|ts)\b", " ", last)) or slug(last)
    return f"{name or 'check'}-{digest(call)[:6]}"


def git(args: list[str], cwd: Path) -> str | None:
    try:
        done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.rstrip("\n") if done.returncode == 0 else None


def find_root(start: Path) -> Path:
    """The project a command run in `start` is about: the nearest folder with a record, else the repository."""
    start = start.resolve()
    return next((folder for folder in (start, *start.parents)
                 if (folder / KEEP).is_dir() or (folder / ".git").exists()), start)


def well_formed(check: object) -> bool:
    if not isinstance(check, dict) or not isinstance(check.get("step"), list) or not check["step"]:
        return False
    return all(isinstance(step, dict) and any(isinstance(step.get(kind), str) for kind in ("run", "request", "python"))
               for step in check["step"])


class Local:
    """What keep remembers on this machine about the project at `root`, outside the record."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def local(self) -> Path:
        """The folder: in the repository's own .git, so every worktree shares it."""
        common = git(["rev-parse", "--path-format=absolute", "--git-common-dir"], self.root)
        if common:
            return Path(common) / "nonslop-keep"
        state = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
        return Path(state) / "nonslop" / "keep" / digest(str(self.root))[:16]

    def on_branch(self, name: str) -> str:
        """The state `name` of the branch that is checked out: what the program does on one says nothing about another."""
        return self._of_branch(name, git(["symbolic-ref", "-q", "HEAD"], self.root) or str(self.root))

    def merged(self, name: str) -> list[dict]:
        """The states `name` of the branches whose work is in this one."""
        branches = git(["for-each-ref", "--merged=HEAD", "--format=%(refname)", "refs/heads"], self.root) or ""
        return [self.state(self._of_branch(name, branch)) for branch in branches.split()]

    @staticmethod
    def _of_branch(name: str, branch: str) -> str:
        return f"{name}-{digest(branch)[:12]}"

    def state(self, name: str) -> dict:
        try:
            found = json.loads((self.local() / f"{name}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    def files(self) -> dict[str, str]:
        """A digest of the text of each check's file."""
        return {path.stem: digest(path.read_text(encoding="utf-8", errors="replace"))
                for path in sorted((self.root / KEEP / "checks").glob("*.toml"))}

    def by_hand(self, before: dict[str, str]) -> list[str]:
        """The checks whose files changed since `before`, or are gone, without a keep command having done it."""
        now, known = self.files(), self._trusted()
        return [name for name, mark in before.items()
                if now.get(name) != mark and (now.get(name) or digest(["removed", name])) not in known]

    def _trusted(self) -> set[str]:
        path = self.local() / "trusted"
        return set(path.read_text(encoding="utf-8").split()) if path.is_file() else set()

    def save_state(self, name: str, data: dict) -> None:
        path = self.local() / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        fresh = path.with_suffix(f".{os.getpid()}")
        fresh.write_text(json.dumps(data), encoding="utf-8")
        fresh.replace(path)


class Store(Local):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.folder = root / KEEP
        self.checks: dict[str, dict] = {}
        self.requests: dict[str, dict] = {}
        self.others: dict[str, dict] = {}  # the other side of a check whose file holds a merge conflict
        self.conflicts: list[str] = []
        self.broken: list[str] = []
        self.settings = self._settings()
        for path in sorted((self.folder / "checks").glob("*.toml")):
            self._load_check(path)
        for path in sorted((self.folder / "requests").glob("*.toml")):
            self._load_request(path)

    def _settings(self) -> dict:
        path = self.root / SETTINGS
        if not path.is_file():
            return {}
        try:
            settings = tomllib.loads(path.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
            raise KeepError(f"{SETTINGS} cannot be read: {error}") from error
        for name, item in settings.items():
            if name not in KNOWN:
                raise KeepError(f"{SETTINGS}: `{name}` is no setting. Settings: {', '.join(sorted(KNOWN))}")
            if type(item) is not KNOWN[name]:
                raise KeepError(f"{SETTINGS}: `{name}` must be a {KNOWN[name].__name__}")
        return settings

    def _read(self, path: Path) -> list[dict]:
        """The versions the file holds: one, or both sides of a merge conflict; none when it cannot be read."""
        try:
            text = path.read_text(encoding="utf-8")
            both = sides(text)
            if both:
                self.conflicts.append(path.relative_to(self.root).as_posix())
            return [tomllib.loads(one) for one in both or (text,)]
        except (tomllib.TOMLDecodeError, UnicodeDecodeError, OSError) as error:
            self.broken.append(f"{path.relative_to(self.root).as_posix()} cannot be read: {error}")
            return []

    def _load_check(self, path: Path) -> None:
        versions = self._read(path)
        if not all(map(well_formed, versions)):
            self.broken.append(f"{path.relative_to(self.root).as_posix()} holds no check: it needs a [[step]] with "
                               "run, request or python")
            return
        for version, place in zip(versions, (self.checks, self.others), strict=False):
            place[path.stem] = {**version, "id": path.stem}

    def _load_request(self, path: Path) -> None:
        for request in reversed(self._read(path)):  # both sides of a conflict number their requirements alike: ours win
            self.requests[path.stem] = {"requirement": [], **request, "name": path.stem}

    # -- writing

    def save_settings(self, **changes: object) -> None:
        self.settings.update(changes)
        self._write(self.root / SETTINGS, self.settings)
        self.trust([self.settings_digest()])

    def save_check(self, check: dict) -> None:
        self.checks[check["id"]] = check
        self.others.pop(check["id"], None)
        text = self._write(self.folder / "checks" / f"{check['id']}.toml",
                           {name: check[name] for name in ORDER if check.get(name)})
        self.trust([digest(call_of(check)), digest(text)])

    def remove_check(self, name: str) -> None:
        del self.checks[name]
        (self.folder / "checks" / f"{name}.toml").unlink()
        self.trust([digest(["removed", name])])

    def save_request(self, request: dict) -> None:
        self.requests[request["name"]] = request
        self._write(self.folder / "requests" / f"{request['name']}.toml",
                    {name: item for name, item in request.items() if name != "name" and item != ""})

    @staticmethod
    def _write(path: Path, data: dict) -> str:
        text = dump(data)
        tomllib.loads(text)  # never leave a file behind that cannot be read back
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return text

    # -- reading

    def active(self) -> dict[str, dict]:
        return {name: check for name, check in self.checks.items() if "retired" not in check}

    def requirements(self) -> dict[str, dict]:
        """Every requirement by its full id, REQUEST#N."""
        return {f"{name}#{one['id']}": {**one, "request": name}
                for name, request in self.requests.items() for one in request["requirement"]}

    def unproven(self) -> dict[str, dict]:
        """The requirements in force that no check in force is tied to."""
        proven = {one for check in self.active().values() for one in check.get("proves", [])}
        return {name: one for name, one in self.requirements().items()
                if name not in proven and not {"retired", "replaced"} & one.keys()}

    def find(self, name: str) -> str:
        """The full id of the check or requirement that `name` is, or is the start of."""
        known = [*self.checks, *self.requirements()]
        found = [name] if name in known else [one for one in known if one.startswith(name)]
        if not found:
            raise KeepError(f"no check or requirement is called {name}; `nonslop keep list` shows them")
        if len(found) > 1:
            raise KeepError(f"{name} fits {len(found)} records: {', '.join(found[:6])}")
        return found[0]

    # -- what stays on this machine

    def settings_digest(self) -> str:
        return digest({name: self.settings[name] for name in RUNNING if name in self.settings})

    def trust(self, digests: list[str]) -> None:
        known = self._trusted()
        new = [one for one in digests if one not in known]
        if new:
            path = self.local() / "trusted"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:  # appended, so two sessions cannot lose each other's
                handle.write("".join(one + "\n" for one in new))

    def strangers(self, checks: list[dict]) -> set[str]:
        """The ids of checks that were not made on this machine; all of them when the settings were not.

        A record that is not committed was written here, by hand or by the agent, unless a merge is under way.
        """
        known = self._trusted()
        wanted = {check["id"]: digest(call_of(check)) for check in checks}
        settings = self.settings_digest() if any(name in self.settings for name in RUNNING) else ""
        missing = {name for name, mark in wanted.items() if mark not in known}
        foreign = bool(settings) and settings not in known
        if not missing and not foreign:
            return set()
        merging = git(["rev-parse", "-q", "--verify", "MERGE_HEAD"], self.root)
        status = None if merging else git(["status", "--porcelain", "-z", "--untracked-files=all", "--", KEEP], self.root)
        here = {entry[3:] for entry in (status or "").split("\0")}
        prefix = git(["rev-parse", "--show-prefix"], self.root) or ""
        made = {name for name in missing if f"{prefix}{KEEP}/checks/{name}.toml" in here}
        if f"{prefix}{SETTINGS}" in here:
            foreign = False
            self.trust([settings])
        self.trust([wanted[name] for name in made])
        return set(wanted) if foreign else missing - made


def today() -> str:
    return date.today().isoformat()
