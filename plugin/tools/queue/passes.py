"""Recorded passes: what a command used when it passed, so that a later run can tell whether anything it used is
different now.

A record holds the unit (a test file or a gate), its command, a digest of its environment and one fact per path it
used: the content of a file, that a file was not there, the names in a folder. A record counts only when its
signature is right, it is not too old, the environment is the same, and every fact is still true. A record is
never made when the run left a doubt (depwatch.py) or a file it used changed while it ran.

Records are signed (HMAC-SHA256) with the key in NONSLOP_PASS_KEY. Without that key none is made and none counts;
one that was edited, invented or signed with another key never counts. Whoever holds the key can forge a pass, so
open_store() takes it out of the environment and out of reach of the commands started from here, and does not use
it at all where that fails or where the code comes from a pull request.
"""

from __future__ import annotations

import contextlib
import ctypes
import gzip
import hashlib
import hmac
import json
import os
import platform
import re
import resource
import secrets
import stat
import subprocess
import sys
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from depwatch import Seen

HERE = Path(__file__).resolve().parent
# What a pass means depends on the code that watched and judged it, so another version of that code starts afresh.
VERSION = hashlib.sha256(b"\0".join((HERE / name).read_bytes() for name in (
    "depwatch.py", "passes.py", "testpick.py", "pywatch/sitecustomize.py"))).hexdigest()[:16]
KEEP = 6  # records kept per unit: enough for a few branches at a time
SHARED = 2  # of those, how many go to other machines
REF = "refs/nonslop/passes"
BIG = 400_000_000  # an unpacked record file above this is not read
KEY_NAME = "NONSLOP_PASS_KEY"
KEY_LENGTH = 32
KEY_HELP = (f"To set it, make a key once with `openssl rand -hex 32`, keep it in a password manager, and give it to this "
            f"one command: `{KEY_NAME}=$(<print the key>) nonslop queue test`; in CI, store it as a secret.")
# Set in the CI run of a pull request, whose code must not be able to vouch for itself
PULL_REQUEST = ("GITHUB_HEAD_REF", "CI_MERGE_REQUEST_IID", "CHANGE_ID", "CIRCLE_PULL_REQUEST", "TRAVIS_PULL_REQUEST",
                "BUILDKITE_PULL_REQUEST", "BITBUCKET_PR_ID", "SYSTEM_PULLREQUEST_PULLREQUESTID")
CLOCK_NS = 20_000_000  # file times are this much coarser than the clock at worst
# Named per session, shell or CI run and withheld from the tests, so they cannot matter and need not match.
WITHHELD = re.compile(
    r"(?:_|SHLVL|PWD|OLDPWD|WINDOWID|TERM_SESSION_ID|SSH_(?:CLIENT|CONNECTION|TTY|AUTH_SOCK)|XDG_SESSION_ID|"
    r"INVOCATION_ID|JOURNAL_STREAM|NONSLOP_PASS_KEY|NONSLOP_WATCH_\w+|CLAUDE_\w*SESSION_ID|CLAUDE_ENV_FILE|"
    r"GITHUB_(?:RUN_\w+|SHA|REF\w*|HEAD_REF|BASE_REF|EVENT_\w+|ENV|OUTPUT|PATH|STATE|STEP_SUMMARY|ACTION|ACTOR\w*|"
    r"TRIGGERING_ACTOR|JOB|WORKFLOW\w*)|RUNNER_(?:TEMP|TRACKING_ID|WORKSPACE)|STATS_\w+)$")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:32]


def git(args: list[str], cwd: Path, data: bytes | None = None, env: dict | None = None) -> tuple[int, bytes]:
    env = {**(os.environ if env is None else env), "GIT_OPTIONAL_LOCKS": "0"}  # looking must not rewrite the index
    result = subprocess.run(["git", *args], cwd=cwd, input=data, capture_output=True, check=False, env=env)
    return result.returncode, result.stdout


# ---------------------------------------------------------------- the code as it is now

class Tree:
    """One checkout at one moment. Values are remembered, so make a new one after anything may have changed."""

    def __init__(self, root: Path, scratch: str = "") -> None:
        self.root = Path(os.path.realpath(root))
        self.scratch = scratch.strip("/")
        self.known: dict[str, str] = {}
        self.above = [str(parent) for parent in self.root.parents]
        code, out = git(["rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"], self.root)
        folders = os.fsdecode(out).splitlines() if code == 0 else []
        self.git_dirs = tuple(dict.fromkeys([str(self.root / ".git"), *folders]))
        self.linked = len(set(folders)) == 2
        # How a record names the repository's own folders, so that each worktree compares its own files in them
        self.git_names = {".git/commondir": folders[1], ".git": folders[0]} if self.linked else {}
        self.id, self.head = self._identity()

    def _identity(self) -> tuple[str, str]:
        """Digest of every file git does not ignore, and the commit. Empty outside a repository."""
        code, out = git(["rev-parse", "HEAD", "HEAD^{tree}"], self.root)
        self.new: frozenset[str] = frozenset()  # files git neither has nor ignores
        if code != 0:
            return "", ""
        head, tree = out.decode().split()
        _, changed = git(["-c", "diff.autoRefreshIndex=false", "diff", "HEAD", "--binary", "--no-ext-diff", "--no-textconv"], self.root)
        _, new = git(["ls-files", "--others", "--exclude-standard", "-z"], self.root)
        names = [os.fsdecode(name) for name in new.split(b"\0") if name and b"__pycache__" not in name]
        self.new = frozenset(names)
        if not changed and not names:
            return tree, head
        parts = [tree, digest(changed), *(f"{name}\0{self.value('f:' + name)}" for name in sorted(names))]
        return digest("\0".join(parts).encode(errors="surrogateescape")), head

    def ignored(self) -> frozenset[bytes]:
        """What git ignores here, folders not opened up, without caches of compiled Python."""
        _, out = git(["ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"], self.root)
        return frozenset(name for name in out.split(b"\0") if name and b"__pycache__" not in name)

    def git_state(self) -> str:
        """Digest of what git commands can say about this repository: commit, references, settings, hooks, index."""
        if "git" not in self.known:
            parts = [self.head.encode(), self.id.encode()]
            for args in (["symbolic-ref", "-q", "HEAD"], ["for-each-ref", "--format=%(refname) %(objectname) %(symref)"],
                         ["config", "--local", "--list", "-z"], ["ls-files", "-v", "--stage", "-z"],
                         ["worktree", "list", "--porcelain"]):
                lines = git(args, self.root)[1].split(b"\n")
                parts.append(b"\n".join(line for line in lines if not line.startswith(REF.encode())))
            # The rest of what the folder says: a merge or rebase under way, what was fetched, hooks, exclusions.
            # Read as they are, but for the index and the references (asked above) and the checkout's own address.
            for folder in [folder for folder in self.git_dirs if os.path.isdir(folder)]:
                for place in ("", "info/", "hooks/"):
                    with contextlib.suppress(OSError):
                        for name in sorted(os.listdir(f"{folder}/{place}")):
                            if not name.endswith((".sample", ".lock")) and (
                                    place or name not in ("index", "gitdir", "packed-refs")):
                                parts.append(f"{place}{name} {_file(f'{folder}/{place}{name}')}".encode(errors="surrogateescape"))
            self.known["git"] = digest(b"\0".join(parts))
        return self.known["git"]

    def name(self, path: str) -> str:
        """The path as a record names it: from the root when inside it, so another checkout can compare."""
        for shown, folder in reversed(self.git_names.items()):  # a worktree's own folder is inside the common one
            if path == folder or path.startswith(folder + "/"):
                return shown + path[len(folder):]
        root = str(self.root)
        return "." if path == root else path[len(root) + 1:] if path.startswith(root + "/") else path

    def where(self, name: str) -> str:
        """The path behind a name from name()."""
        for shown, folder in self.git_names.items():
            if name == shown or name.startswith(shown + "/"):
                return folder + name[len(shown):]
        return os.path.join(self.root, name)

    def value(self, fact: str) -> str:
        """What is true now of `f:PATH` (a file), `e:PATH` (a file named after its content: whether it is there),
        `l:PATH` or `d:PATH` (a folder's names, and sizes), `u:NAME` (NAME in each folder above the root), `h:` (the
        name of this machine) or `g:GLOB` (every file a declared pattern matches)."""
        if fact not in self.known:
            kind, name = fact[0], fact[2:]
            if kind == "u":
                found = [self.value(f"f:{parent.rstrip('/')}/{name}") for parent in self.above]
                self.known[fact] = " ".join(value for value in found if value != "-") or "-"
            elif kind == "g":
                files = sorted(path for path in self.root.glob(name) if path.is_file() and "__pycache__" not in path.parts)
                names = [self.name(str(path)) for path in files]
                pairs = [f"{name} {self.value('f:' + name)}" for name in names]
                self.known[fact] = digest("\n".join(pairs).encode(errors="surrogateescape"))
            elif kind == "h":
                self.known[fact] = digest(f"{platform.node()} {platform.version()}".encode())
            elif kind == "e":
                self.known[fact] = "there" if os.path.lexists(self.where(name)) else "-"
            else:
                path = self.where(name)
                self.known[fact] = _file(path) if kind == "f" else _names(path, kind == "d")
        return self.known[fact]

    def changed_since(self, fact: str, start_ns: int) -> bool:
        """Whether the file or folder behind a fact changed after `start_ns`. For a folder inside the root the
        runner compares git's view before and after, since compiled Python touches every folder it is written in."""
        name = fact[2:]
        if fact[0] == "e":
            return False
        try:
            info, link = (look(self.where(name)) for look in (os.stat, os.lstat))
        except OSError:
            return False
        if stat.S_ISDIR(info.st_mode):
            unseen = os.path.isabs(name) or ".git" in name.split("/")
            return fact[0] in "ld" and unseen and info.st_mtime_ns >= start_ns - CLOCK_NS
        return max(info.st_ctime_ns, link.st_ctime_ns) >= start_ns - CLOCK_NS


def _file(path: str) -> str:
    try:
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            real = os.path.realpath(path)
            return f"link {os.readlink(path)} " + ("loop" if os.path.islink(real) else _file(real))
        rights = f"{stat.S_IMODE(info.st_mode):o}" + (f" {info.st_uid}" if info.st_uid != os.geteuid() else "")
        if stat.S_ISDIR(info.st_mode):
            return f"dir {rights}"
        if not stat.S_ISREG(info.st_mode):
            return "unreadable: neither a file nor a folder"
        with open(path, "rb") as handle:
            return f"{hashlib.file_digest(handle, 'sha256').hexdigest()[:32]} {rights}"
    except (FileNotFoundError, NotADirectoryError):
        return "-"
    except OSError as error:
        return f"unreadable {error.errno}"


def _names(path: str, sizes: bool) -> str:
    found = []
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                if entry.name == "__pycache__" or entry.name.endswith(".pyc"):
                    continue
                size = f" {entry.stat().st_size}" if sizes and entry.is_file() else ""
                found.append(entry.name + ("/" if entry.is_dir() else "") + size)
    except (FileNotFoundError, NotADirectoryError):
        return "-"
    except OSError as error:
        return f"unreadable {error.errno}"
    return digest("\n".join(sorted(found)).encode(errors="surrogateescape"))


# ---------------------------------------------------------------- records

def child_env(names: list[str] | None, extra: dict[str, str]) -> dict[str, str]:
    """The environment a watched command gets: this one without what is named per session, or only `names`."""
    kept = {name: value for name, value in os.environ.items() if not WITHHELD.match(name)}
    if names is not None:
        kept = {name: value for name, value in kept.items() if name in names or name in ("PATH", "HOME")}
    return {**kept, **extra}


def system(tree: Tree) -> dict[str, str]:
    """What a test can ask the machine that is in no file and no variable."""
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    mask = os.umask(0o022)
    os.umask(mask)
    limits = {name: resource.getrlimit(getattr(resource, f"RLIMIT_{name}"))
              for name in ("AS", "CORE", "CPU", "DATA", "FSIZE", "NOFILE", "STACK")}
    powers = ""
    with contextlib.suppress(OSError):
        powers = " ".join(re.findall(r"^Cap(?:Eff|Bnd):\s*(\w+)", Path("/proc/self/status").read_text(), re.MULTILINE))
    return {"system": f"{platform.system()} {platform.machine()}", "kernel": platform.release(), "cpus": str(cpus),
            "user": str(os.getuid()), "groups": " ".join(map(str, sorted(os.getgroups()))), "powers": powers,
            "umask": oct(mask), "limits": " ".join(f"{name}={low}/{high}" for name, (low, high) in limits.items()),
            "checkout": "linked worktree" if tree.linked else "main checkout"}


@dataclass
class Verdict:
    """`kind`: `same` (the very same code), `unaffected` (the code differs, nothing the unit uses does) or `run`."""
    kind: str
    why: str
    record: dict = field(default_factory=dict)


class Store:
    """The records of one repository on this machine."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.key = os.environ.get(KEY_NAME, "").strip().encode()

    def keyed(self, text: str) -> str:
        """A digest nobody without the key can test guesses against: values of variables can be secrets."""
        return hmac.new(self.key, text.encode(errors="surrogateescape"), hashlib.sha256).hexdigest()

    def sign(self, record: dict) -> dict:
        if not self.key:
            raise ValueError(f"{KEY_NAME} is not set")
        body = {name: value for name, value in record.items() if name != "sig"}
        return {**body, "sig": self.keyed("record\0" + json.dumps(body, sort_keys=True))}

    def genuine(self, record: object) -> bool:
        if not self.key or not isinstance(record, dict) or record.get("version") != VERSION:
            return False
        return hmac.compare_digest(self.sign(record)["sig"].encode(), str(record.get("sig")).encode(errors="replace"))

    def path(self, unit: str) -> Path:
        return self.folder / "units" / f"{digest(unit.encode(errors='surrogateescape'))}.json.gz"

    def load(self, unit: str) -> list[dict]:
        """The genuine records of `unit`, newest first."""
        with contextlib.suppress(OSError):
            return self.read(self.path(unit).read_bytes(), unit)[0]
        return []

    def read(self, packed: bytes, unit: str | None = None) -> tuple[list[dict], int]:
        """The genuine records in a packed file, newest first, and how many others it held."""
        try:
            opened = zlib.decompressobj(wbits=31)
            text = opened.decompress(packed, BIG)
            found = None if opened.unconsumed_tail else json.loads(text)
        except (zlib.error, ValueError, RecursionError):
            found = None
        if not isinstance(found, list):
            return [], 1
        good = [record for record in found if self.genuine(record) and "unit" in record]
        wanted = [record for record in good if unit in (None, record["unit"])]
        return sorted(wanted, key=lambda record: -record["when"]), len(found) - len(good)

    def add(self, records: list[dict]) -> int:
        """Files genuine records under their units, newest KEEP each. Returns how many were not there yet."""
        import slices  # its lock serves here too
        fresh = 0
        for unit in sorted({record["unit"] for record in records}):
            path = self.path(unit)
            path.parent.mkdir(parents=True, exist_ok=True)
            with slices.locked(path):
                old = self.load(unit)
                known = {record["sig"] for record in old}
                new = [record for record in records if record["unit"] == unit and record["sig"] not in known]
                # A record of the same code and facts replaces the one it repeats
                both = {json.dumps([record["tree"], record["git"], record["facts"], record["env"], record["system"]],
                                   sort_keys=True): record
                        for record in sorted(old + new, key=lambda record: record["when"])}
                kept = sorted(both.values(), key=lambda record: -record["when"])[:KEEP]
                fresh += sum(record["sig"] not in known for record in kept)
                replace(path, pack(kept))
        return fresh

    def all(self) -> list[dict]:
        found = []
        for path in sorted((self.folder / "units").glob("*.json.gz")):
            with contextlib.suppress(OSError):
                found += self.read(path.read_bytes())[0]
        return found

    def note(self, name: str, value: object = None) -> Any:
        """Reads, or with `value` writes, one signed fact about the store: when everything last ran, which units
        must always run."""
        path = self.folder / f"{name}.json"
        if value is not None:
            replace(path, json.dumps(self.sign({"version": VERSION, "note": name, "value": value})).encode())
            return value
        with contextlib.suppress(OSError, ValueError):
            found = json.loads(path.read_bytes())
            if self.genuine(found) and found.get("note") == name:
                return found["value"]
        return None


_opened: dict[Path, tuple[Store, str]] = {}


def open_store(folder: Path, runs_tests: bool = True) -> tuple[Store, str]:
    """The records in `folder`, and why there is no usable key, or "". Takes the key out of the environment. A
    caller that starts no test may use the key where a test could reach it."""
    if folder not in _opened:
        value, why = os.environ.get(KEY_NAME), ""
        if value is None:
            why = f"{KEY_NAME} is not set"
        elif not value.strip():
            why = f"{KEY_NAME} is empty"
        elif len(value.strip()) < KEY_LENGTH:
            why = f"{KEY_NAME} is shorter than {KEY_LENGTH} characters, so it is not used"
        why = why and f"{why}: {NOTHING_COUNTS}. {KEY_HELP}"
        store = Store(folder)
        _forget_key()
        # Also where the key is not going to be used: it stays in this process's memory all the same
        unsealed = _seal() if value and runs_tests else ""
        if not why and runs_tests:
            reachable = _pull_request() or unsealed or exposed(store)
            why = reachable and f"{KEY_NAME} is not used, because {reachable}: {NOTHING_COUNTS}."
        if why:
            store.key = b""
        _opened[folder] = store, why
    return _opened[folder]


NOTHING_COUNTS = "no pass is recorded or counted, and everything runs"


def _pull_request() -> str:
    """Whether CI says that this is the code of a pull request. A push to a branch has none of these."""
    if os.environ.get("GITHUB_EVENT_NAME", "").startswith("pull_request") or any(
            os.environ.get(name, "false") not in ("", "false") for name in PULL_REQUEST):
        return "this CI run tests a pull request, whose code could vouch for itself"
    return ""


def _forget_key() -> None:
    """Out of the environment that children inherit, and out of the copy of it that /proc shows of this process."""
    if KEY_NAME in os.environ:
        with contextlib.suppress(OSError, AttributeError, TypeError):  # not everywhere; exposed() looks at the result
            libc = ctypes.CDLL(None)
            libc.getenv.restype = ctypes.c_void_p
            if place := libc.getenv(KEY_NAME.encode()):
                ctypes.memset(place, 0, len(os.environb[KEY_NAME.encode()]))
        del os.environ[KEY_NAME]


def _seal() -> str:
    """Closes this process's memory to the programs it starts. Returns why that is not possible here, or ""."""
    if not sys.platform.startswith("linux") or not os.path.isdir("/proc/self"):
        return "this system lets a test read it from the program that started it"
    libc = ctypes.CDLL(None, use_errno=True)
    # From root, a child could read everything by a power that it can only lose here, before it is started.
    libc.prctl(24, 19, 0, 0, 0)  # PR_CAPBSET_DROP, CAP_SYS_PTRACE; refused without root, where it is not needed
    if libc.prctl(4, 0, 0, 0, 0):  # PR_SET_DUMPABLE
        return "this process could not be closed to the tests it starts"
    return ""


# Run as a test would be, with what a test may do: looks for the key wherever a test could find it. It is given a
# digest, so that it does not carry the key about itself.
PROBE = """
import hashlib, os, sys
wanted, parent = sys.argv[1], sys.argv[2]
try:
    open(f"/proc/{parent}/mem", "rb").close()
    sys.exit(print(parent))
except OSError:
    pass
for pid in filter(str.isdigit, os.listdir("/proc")):
    for name in ("environ", "cmdline"):
        try:
            words = open(f"/proc/{pid}/{name}", "rb").read().split(b"\\0")
        except OSError:
            continue
        for word in words:
            for text in (word, word.partition(b"=")[2]):
                if hashlib.sha256(text.strip()).hexdigest() == wanted:
                    sys.exit(print(pid))
print("no")
"""


def exposed(store: Store) -> str:
    """Why a test started from here could read the key, or ""."""
    try:
        found = subprocess.run([sys.executable, "-I", "-S", "-c", PROBE, hashlib.sha256(store.key).hexdigest(),
                                str(os.getpid())], capture_output=True, text=True, timeout=60, check=False).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        found = ""
    if found == "no":
        return ""
    if not found:
        return "it could not be shown that a test cannot read it"
    name = "?"
    with contextlib.suppress(OSError):
        name = Path(f"/proc/{found}/comm").read_text(errors="replace").strip()
    return (f"a test could read it from process {found} ({name}), which has it in its environment. Give it to this one "
            "command only, not to the shell or program that starts it")


def pack(records: list[dict]) -> bytes:
    return gzip.compress(json.dumps(records, sort_keys=True).encode(), 6, mtime=0)


def replace(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(3)}.tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def facts_of(seen: Seen, tree: Tree, start_ns: int) -> tuple[dict[str, str], bool, str]:
    """(facts, whether git state was used, why no record can be made or "")."""
    facts: dict[str, str] = {}
    uses_git = bool(seen.whole)
    scratch = str(tree.root / tree.scratch) if tree.scratch else ""
    wanted: list[tuple[str, str, bool | None]] = [("f", path, True) for path in seen.files]
    wanted += [("f", path, False) for path in seen.absent]
    wanted += [("l", path, None) for path in seen.listed] + [("d", path, None) for path in seen.deep]
    for kind, path in seen.git:
        uses_git = uses_git or path.startswith(tuple(folder + "/" for folder in tree.git_dirs)) or path in tree.git_dirs
        # Objects are named after their content and never change, and there can be very many
        short = "e" if kind in ("files", "absent") and "/.git/objects/" in path else {"listed": "l", "deep": "d"}.get(kind, "f")
        wanted.append((short, path, {"files": True, "absent": False}.get(kind)))
    for kind, path, there in wanted:
        if path in tree.git_dirs and kind == "f":
            continue
        # The folders above the root exist wherever it is checked out, and the runner makes the scratch folder.
        if kind == "f" and there and (path == str(tree.root) or path in tree.above or path == scratch
                                      or scratch.startswith(path + "/")):
            continue
        shown = tree.name(path)
        fact = f"{kind}:{shown}"
        value = tree.value(fact)
        if (there is not None and there == (value == "-")) or tree.changed_since(fact, start_ns):
            return {}, uses_git, f"{shown} changed while it ran"
        if "unreadable" in value:
            return {}, uses_git, f"{shown} cannot be read, so a change in it would not be noticed"
        facts[fact] = value
        parent = next((above for above in tree.above if path.startswith(above.rstrip("/") + "/")), None)
        if kind == "f" and parent and os.path.isabs(shown):
            rest = path[len(parent.rstrip("/")) + 1:]
            # A tool that looks upward from the root meets other folders in another checkout.
            if parent != "/" or "/" not in rest or rest.startswith((".", "node_modules/")):
                facts["u:" + rest] = tree.value("u:" + rest)
    if seen.host:
        facts["h:"] = tree.value("h:")
    return facts, uses_git, ""


def env_digests(store: Store, env: dict[str, str], skip: set[str]) -> dict[str, str]:
    return {name: store.keyed(f"env\0{name}\0{value}")[:24] for name, value in sorted(env.items()) if name not in skip}


def judge(record: dict, tree: Tree, command: str, env: dict[str, str], machine: dict[str, str], max_age_s: float,
          timeout: float) -> Verdict:
    """Whether one genuine record speaks for the code as it is now."""
    age = time.time() - record["when"]
    if record["command"] != command:
        return Verdict("run", "its command changed")
    if age < -300:
        return Verdict("run", "its last pass is dated in the future")
    if age > max_age_s:
        return Verdict("run", f"its last pass is {age / 86400:.0f} days old")
    if record["doubts"]:
        return Verdict("run", next(iter(record["doubts"].values())))
    if record["seconds"] > timeout:
        return Verdict("run", "its last pass took longer than the time limit")
    before = record["system"]
    for name in sorted({*machine, *before}):
        if machine.get(name) != before.get(name):
            shown = "" if name == "[queue] setting" else f": {before.get(name)}, now {machine.get(name)}"
            return Verdict("run", f"it last passed with another {name}{shown}")
    changed = sorted(name for name in {*env, *record["env"]} if env.get(name) != record["env"].get(name))
    if changed:
        return Verdict("run", f"environment variable {changed[0]} is different" + _more(changed))
    if record["git"] and record["git"] != tree.git_state():
        return Verdict("run", "it reads the repository's git state, which is different")
    changed = sorted((fact for fact, value in record["facts"].items() if tree.value(fact) != value),
                     key=lambda fact: (os.path.isabs(fact[2:]), fact[0] in "ldu", fact))
    if changed:
        return Verdict("run", _difference(changed[0], record["facts"][changed[0]], tree) + _more(changed))
    return Verdict("same" if tree.id and record["tree"] == tree.id else "unaffected", "", record)


def _more(changed: list[str]) -> str:
    return f", and {len(changed) - 1} more" if changed[1:] else ""


def _difference(fact: str, before: str, tree: Tree) -> str:
    kind, name = fact[0], fact[2:]
    if kind in "ld":
        return f"the files in {name}/ are different"
    if kind == "u":
        return f"{name} above the checkout is different"
    if kind == "g":
        return f"a file matching {name} changed"
    if kind == "h":
        return "it asks for the name of this machine, which is different"
    return f"{name} was added" if before == "-" else f"{name} was deleted" if tree.value(fact) == "-" else f"{name} changed"


# ---------------------------------------------------------------- sharing

def newest(records: list[dict]) -> dict[str, list[dict]]:
    """What is worth sending: the newest passes without doubts, by unit."""
    out: dict[str, list[dict]] = {}
    for record in sorted(records, key=lambda record: -record["when"]):
        group = out.setdefault(record["unit"], [])
        if not record["doubts"] and len(group) < SHARED:
            group.append(record)
    return {unit: group for unit, group in out.items() if group}


def export_file(store: Store, path: Path) -> int:
    records = [record for group in newest(store.all()).values() for record in group]
    replace(path, pack(records))
    return len(records)


def import_file(store: Store, path: Path) -> tuple[int, int]:
    """(records added, records refused because their signature is wrong)."""
    good, bad = store.read(path.read_bytes())
    return store.add(good), bad


class ShareError(Exception):
    pass


def _fetch(root: Path, remote: str) -> str:
    """The commit the remote's shared passes are at, or "" when it has none."""
    code, out = git(["ls-remote", remote, REF], root)
    if code != 0:
        raise ShareError(f"cannot read {remote}")
    if not out.strip():
        return ""
    if git(["fetch", "-q", "--no-tags", "--no-write-fetch-head", remote, REF], root)[0] != 0:
        raise ShareError(f"cannot fetch {REF} from {remote}")
    return out.split()[0].decode()


def pull_ref(store: Store, root: Path, remote: str) -> tuple[int, int, str]:
    """(added, refused, the commit read)."""
    sha = _fetch(root, remote)
    if not sha:
        return 0, 0, ""
    records, bad = [], 0
    for line in git(["ls-tree", "-z", sha], root)[1].split(b"\0"):
        if line and line.split()[1] == b"blob":
            good, refused = store.read(git(["cat-file", "blob", line.split()[2].decode()], root)[1])
            records, bad = records + good, bad + refused
    return store.add(records), bad, sha


def push_ref(store: Store, root: Path, remote: str) -> int:
    """Adds this machine's passes to the remote's, on top of what is there. Never replaces its history."""
    who = {"NAME": "nonslop", "EMAIL": "nonslop@localhost"}
    env = {**os.environ, **{f"GIT_{role}_{what}": value for role in ("AUTHOR", "COMMITTER") for what, value in who.items()}}
    for _ in range(5):
        parent = pull_ref(store, root, remote)[2]
        lines, count = [], 0
        for unit, group in newest(store.all()).items():
            blob = git(["hash-object", "-w", "--stdin"], root, pack(group))[1].decode().strip()
            lines.append(f"{store.path(unit).name}\t100644 blob {blob}")
            count += len(group)
        if not lines:
            return 0
        listing = "".join("{1}\t{0}\n".format(*line.split("\t")) for line in sorted(lines))
        tree = git(["mktree"], root, listing.encode())[1].decode().strip()
        if parent and git(["rev-parse", f"{parent}^{{tree}}"], root)[1].decode().strip() == tree:
            return count
        parents = ["-p", parent] if parent else []
        commit = git(["-c", "commit.gpgsign=false", "commit-tree", tree, *parents, "-m", "nonslop: recorded passes"],
                     root, b"", env)[1].decode().strip()
        if commit and git(["push", "-q", remote, f"{commit}:{REF}"], root)[0] == 0:
            return count
    raise ShareError(f"{remote} did not take the passes: it refuses pushes to {REF}, or others kept pushing at the same time")
