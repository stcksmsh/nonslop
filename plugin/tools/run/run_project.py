"""The repository a run works on: its base branch, the config that judges it and the commands that test it.

A project with .nonslop.toml is judged by that file, read from its default branch. Any other repository gets the
same checks with a config made here: the test commands its own files name.
"""

import importlib
import itertools
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

import slice_cli
from gates import cannot_run, config_error
from nonslop_config import ConfigError, apply_profile, default_branch, git_out, load_config, main_root, state_dir
from run_pack import is_test
from session_start import exclude_scratch

PLAIN_PREFIX = "nonslop/"
USUAL_BASES = ("main", "master", "trunk", "develop")


class Stop(Exception):
    """The run cannot start or go on, and no answer to a question would change that."""


class NeedsPerson(Exception):
    """A decision that is the owner's. `kind` says what an answer to it does: see run_engine.ANSWERS."""

    def __init__(self, kind: str, text: str, options: list[str] | None = None) -> None:
        super().__init__(text)
        self.kind, self.text, self.options = kind, text, options or []


def other_tool(folder: str, module: str) -> ModuleType:
    """A module of another tool, looked for only once it is needed."""
    place = str(Path(__file__).resolve().parents[1] / folder)
    if place not in sys.path:
        sys.path.append(place)
    try:
        return importlib.import_module(module)
    except ImportError:
        raise Stop(f"this copy of nonslop is incomplete: {place}/{module}.py is missing") from None


@dataclass
class Rules:
    """What the default branch says, committed: the owner's word on gates and merging. The checkout is not asked,
    because whoever runs this can change it."""
    ref: str
    config: dict | None  # as it stands in the file, without a profile laid over it
    problem: str = ""    # why this may not be what the owner says now; nothing is merged then


@dataclass
class Project:
    main: Path
    config: dict            # where state and scratch live, and the slice settings
    trusted: dict | None    # what a branch is judged by; None: the branch's own config
    wired: bool
    base: str
    base_ref: str
    ruled_by: Rules
    prefix: str
    notes: list[str] = field(default_factory=list)
    optional: list[str] = field(default_factory=list)  # found gates that count only if they pass on the base
    checks: list[str] = field(default_factory=list)    # the owner's own commands, from --check

    @property
    def base_sha(self) -> str:
        return git_out(["rev-parse", "--verify", "-q", f"{self.base_ref}^{{commit}}"], self.main)[1]

    @property
    def log_dir(self) -> Path:
        """Where the checks of a slice write their logs and remember what passed."""
        folder = state_dir(self.config, self.main) / "verify"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def refresh(self) -> None:
        """Read the base and the rules again: other work may have been merged, or the rules changed, since the run started."""
        if self.base_ref.startswith("origin/"):
            slice_cli.fetch_base(self.main, self.base)
        self.ruled_by = read_rules(self.main, self.base_ref)
        if self.ruled_by.config is not None:
            self.wired, self.optional = True, []
            self.trusted = with_checks(judging(self.ruled_by), self.checks)

    @property
    def judged_by(self) -> dict:
        return self.config if self.trusted is None else self.trusted

    @property
    def gates(self) -> list[str]:
        return self.judged_by.get("verify", {}).get("run") or self.judged_by.get("done", {}).get("run", [])

    def commands(self) -> list[str]:
        table = self.judged_by.get("commands", {})
        return [str(table.get(name, "")) for name in self.gates]

    def rules(self) -> list[str]:
        found = self.config.get("rules", {})
        notes = found.get("notes", []) if isinstance(found, dict) else []
        return [note for note in notes if isinstance(note, str)]


def open_project(cwd: Path, base: str | None = None, checks: list[str] | None = None) -> Project:
    if shutil.which("git") is None:
        raise Stop("git is not installed")
    main = main_root(cwd)
    if main is None:
        raise Stop(f"{cwd} is not in a git repository. To start one: git init && git add <files> && git commit")
    if git_out(["rev-parse", "--verify", "-q", "HEAD"], main)[0] != 0:
        raise Stop("this repository has no commit yet. Make a first commit, so there is something to branch from")
    if git_out(["var", "GIT_AUTHOR_IDENT"], main)[0] != 0:
        raise Stop("git does not know who you are. Run: git config user.name '<name>' && git config user.email '<mail>'")
    try:
        loaded = load_config(cwd)
    except ConfigError as error:
        raise Stop(str(error)) from None
    rules = read_rules(main, base or "HEAD")
    notes = [f"{rules.problem}: going by the last copy, and nothing is merged"] if rules.problem else []
    wired = loaded is not None or rules.config is not None
    base = base or (rules.ref.removeprefix("origin/") if rules.ref.startswith("origin/") else local_base(main))
    base_ref = resolve_base(main, base, wired, notes)
    config = loaded[0] if loaded else settings(rules)
    trusted, optional = None, []
    if rules.config is not None:
        trusted = judging(rules)
    elif not wired:
        trusted, optional = guessed(main, config, base_ref)
    if checks:
        trusted = with_checks(config if trusted is None else trusted, checks, instead=not wired)
    if trusted is not None and (error := config_error(trusted)):
        raise Stop(error)
    project = Project(main, config, trusted, wired, base, base_ref, rules, slice_cli.prefix_of(config), notes, optional,
                      checks or [])
    if not project.gates and not project.wired:
        raise Stop("no test command found in this repository, so nothing could prove a change right. "
                   "Name one: --check '<command>' (for example --check 'python3 -m pytest -q')")
    for name in project.gates:
        table = project.judged_by
        if why := cannot_run(name, table.get("commands", {}).get(name), main, 1, {}):
            raise Stop(f"{why}. Install it, or name another command with --check")
    if dirty := git_out(["status", "--porcelain", "-uno"], main)[1]:
        notes.append(f"your uncommitted changes ({len(dirty.splitlines())} files) are not part of this run and stay as they are")
    # Plain repositories do not ignore these, and a run must not leave anything for `git add` to pick up.
    exclude_scratch(main, str(config.get("env", {}).get("scratch") or ".claude/tmp").strip("/"))
    exclude_scratch(main, ".claude/worktrees")
    return project


def has_origin(main: Path) -> bool:
    return git_out(["remote", "get-url", "origin"], main)[0] == 0


def exists(main: Path, ref: str) -> bool:
    return git_out(["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], main)[0] == 0


def read_rules(main: Path, otherwise: str = "HEAD", fetch: bool = True) -> Rules:
    """The default branch's rules: origin's, freshly fetched, where there is an origin. Without one it is the first usual
    main branch, or `otherwise`."""
    if not has_origin(main):
        ref = next((name for name in USUAL_BASES if slice_cli.branch_exists(name, main)), otherwise)
        return Rules(ref, committed(main, ref))
    branch, problem = default_branch(main), ""
    if fetch:
        # Origin is asked itself: what this clone remembers as its default branch is a setting anyone here can change.
        code, text = git_out(["ls-remote", "--symref", "origin", "HEAD"], main, timeout=60)
        found = re.match(r"ref: refs/heads/(\S+)\tHEAD", text)
        branch = found[1] if found else branch
        if code != 0 or (found and not slice_cli.fetch_base(main, branch)):
            problem = "origin could not be read"
        elif not found:
            problem = "origin does not say which branch is its default"
    ref = f"origin/{branch}" if exists(main, f"origin/{branch}") else otherwise
    return Rules(ref, committed(main, ref), problem)


def committed(main: Path, ref: str) -> dict | None:
    """The config committed at `ref`. One that is there and cannot be read is never taken for none."""
    try:
        found = slice_cli.committed_config(main, ref)
    except ConfigError as error:
        raise Stop(str(error)) from None
    if found is None and exists(main, ref) and git_out(["ls-tree", "--name-only", ref, "--", ".nonslop.toml"], main) != (0, ""):
        raise Stop(f"{ref}:.nonslop.toml could not be read")
    return found


def judging(rules: Rules) -> dict:
    config = apply_profile({**(rules.config or {})})
    if error := config_error(config):
        raise Stop(f"{rules.ref}: {error}")
    return config


def settings(rules: Rules) -> dict:
    """Where state lives and how branches are named, for a checkout without a config."""
    return judging(rules) if rules.config is not None else {"done": {"branch_prefix": PLAIN_PREFIX}}


def local_base(main: Path) -> str:
    """Without an origin: the usual main branch if there is one, else the branch checked out."""
    current = git_out(["symbolic-ref", "--short", "-q", "HEAD"], main)[1]
    if current in USUAL_BASES:
        return current
    for name in USUAL_BASES:
        if slice_cli.branch_exists(name, main):
            return name
    if not current:
        raise Stop("no branch is checked out. Name the branch to build on with --base <branch>")
    return current


def resolve_base(main: Path, base: str, wired: bool, notes: list[str]) -> str:
    """The ref new branches start from: origin's copy, unless the project lives on this machine alone or its own copy
    is ahead."""
    local = slice_cli.branch_exists(base, main)
    if not has_origin(main):
        if not local:
            raise Stop(f"there is no branch `{base}` here")
        return base
    fetched = slice_cli.fetch_base(main, base)
    if not exists(main, f"refs/remotes/origin/{base}"):
        if local and not wired:
            notes.append(f"`{base}` is not on origin: building on the local branch")
            return base
        raise Stop(f"origin has no branch `{base}`, or it cannot be read")
    if not fetched:
        notes.append(f"origin could not be read: building on the last copy of origin/{base}")
    ahead = git_out(["rev-list", "--count", f"origin/{base}..{base}"], main)[1] if local else "0"
    behind = git_out(["rev-list", "--count", f"{base}..origin/{base}"], main)[1] if local else "0"
    if ahead not in ("", "0"):
        if not wired and behind == "0":
            notes.append(f"your `{base}` is {ahead} commit(s) ahead of origin: building on yours")
            return base
        notes.append(f"your `{base}` has {ahead} commit(s) that are not on origin: they are not part of this run")
    return f"origin/{base}"


def guessed(main: Path, config: dict, base_ref: str) -> tuple[dict, list[str]]:
    """What branches of a project without config are judged by, and which of its gates may be dropped."""
    commands, setup, optional = detect(main, base_ref)
    # `unittest discover` passes when it finds nothing, so its output has to show that something ran.
    expect = {"unittest": r"Ran [1-9]"} if "unittest" in commands else {}
    return {**config, "docs": {"check": False}, "commands": commands,
            "verify": {"run": [name for name in commands if name not in setup], "setup": setup},
            "done": {**config["done"], "expect": expect}}, optional


def with_checks(config: dict, checks: list[str], instead: bool = False) -> dict:
    """`--check` adds gates; it never replaces the ones a project has set. Only the ones guessed for a project without
    config are the owner's to put a command `instead` of."""
    if not checks:
        return config
    free = (name for number in itertools.count(1) if (name := f"check{number}") not in config.get("commands", {}))
    named = dict(zip(free, checks, strict=False))
    verify = config.get("verify", {})
    before = [] if instead else verify.get("run") or config.get("done", {}).get("run", [])
    return {**config, "commands": {**config.get("commands", {}), **named}, "verify": {**verify, "run": [*before, *named]}}


# ---------------------------------------------------------------- commands of a project without config

def detect(main: Path, ref: str) -> tuple[dict[str, str], list[str], list[str]]:
    """The commands the files at `ref` name: {name: command}, which of them are setup, and which only count if they
    pass on the base. A Makefile's test target knows best and stands alone."""
    files = set(git_out(["-c", "core.quotePath=false", "ls-tree", "-r", "--name-only", ref], main, timeout=60)[1]
                .splitlines())

    def read(path: str) -> str:
        return git_out(["show", f"{ref}:{path}"], main)[1]

    makefile = next((name for name in ("Makefile", "makefile", "GNUmakefile") if name in files), None)
    if makefile:
        text = read(makefile)
        for target in ("test", "tests", "check"):
            if re.search(rf"^{target}\s*:(?!=)", text, re.MULTILINE):
                return {"test": f"make {target}"}, [], []
    commands: dict[str, str] = {}
    setup: list[str] = []
    optional: list[str] = []
    if "package.json" in files:
        node(read, files, commands, setup, optional)
    if "Cargo.toml" in files:
        commands["cargo"] = "cargo test --quiet"
    if "go.mod" in files:
        commands["go"] = "go test ./..."
    for marker, command in (("mvnw", "./mvnw -q test"), ("pom.xml", "mvn -q test"), ("gradlew", "./gradlew test")):
        if marker in files and "java" not in commands:
            commands["java"] = command
    python(main, read, files, commands)
    return commands, setup, optional


def node(read: Callable[[str], str], files: set[str], commands: dict, setup: list[str], optional: list[str]) -> None:
    try:
        package = json.loads(read("package.json"))
    except json.JSONDecodeError:
        return
    scripts = package.get("scripts") if isinstance(package, dict) else None
    if not isinstance(scripts, dict) or not scripts.get("test") or "no test specified" in str(scripts["test"]):
        return
    manager, install = next(((name, how) for lock, name, how in (
        ("pnpm-lock.yaml", "pnpm", "pnpm install --frozen-lockfile"),
        ("yarn.lock", "yarn", "yarn install --frozen-lockfile"),
        ("package-lock.json", "npm", "npm ci --no-audit --no-fund")) if lock in files),
        ("npm", "npm install --no-package-lock --no-audit --no-fund"))
    if package.get("dependencies") or package.get("devDependencies"):
        commands["install"] = install
        setup.append("install")
    commands["test"] = f"env CI=1 {manager} test"  # CI=1: test runners that watch for changes run once and end
    for name in ("lint", "typecheck"):
        if scripts.get(name):
            commands[name] = f"env CI=1 {manager} run {name}"
            optional.append(name)


def python(main: Path, read: Callable[[str], str], files: set[str], commands: dict) -> None:
    tests = [path for path in files if path.endswith(".py") and is_test(path)]
    if not tests:
        return
    interpreter = next((str(main / path) for path in (".venv/bin/python", "venv/bin/python")
                        if (main / path).is_file()), "python3")
    # The environment may have the project installed from the main checkout; the branch's own code must win.
    prefix = "env PYTHONPATH=src " if any(path.startswith("src/") for path in files) else ""
    named = "\n".join(read(path) for path in files
                      if re.fullmatch(r"pyproject\.toml|setup\.(cfg|py)|tox\.ini|[\w./-]*requirements[\w-]*\.txt", path))
    texts = [read(path) for path in sorted(tests)[:60]]
    if ("pytest" in named or {"pytest.ini", "conftest.py", "tests/conftest.py"} & files
            or any(re.search(r"^\s*(import|from) pytest|^def test_", text, re.MULTILINE) for text in texts)):
        if not imports(interpreter, "pytest"):
            raise Stop(f"the tests look like pytest tests, but `{interpreter}` has no pytest. Install it, or name the "
                       "test command with --check '<command>'")
        commands["pytest"] = f"{prefix}{interpreter} -m pytest -q"
    elif any("unittest" in text for text in texts):
        folder = sorted(path.split("/")[0] for path in tests if "/" in path)
        where = f" -s {folder[0]}" + (" -t ." if f"{folder[0]}/__init__.py" in files else "") if folder else ""
        commands["unittest"] = f"{prefix}{interpreter} -m unittest discover{where}"


def imports(interpreter: str, module: str) -> bool:
    try:
        return subprocess.run([interpreter, "-c", f"import {module}"], capture_output=True, timeout=60,
                              check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
