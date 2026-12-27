"""Sets up comparisons: copies the project, runs the engine on the copy, in a sandbox unless told not to."""
import ast
import dataclasses
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Self

import simplify_js
import simplify_rank
from oldnew import harvest, sources

HERE = Path(__file__).resolve().parent
ENGINE = ("oldnew_engine.py", "jsdriver.mjs")
SECRET = re.compile(r"^\.env(?!.*(example|sample|template))|\.(pem|key|p12|pfx|jks)$|^id_[a-z0-9]+$|^\.(npmrc|pypirc|netrc)$")
MOST_FILE, MOST_COPY = 20 << 20, 400 << 20
MOST_LOOSE = 5000
TESTS_TIMEOUT = 1200.0
TESTS_READ, MOST_TEST = 40, 200_000
SETTINGS = ("seconds", "seed", "mutants", "min_caught", "max_slowdown", "processes", "strict")


class CannotRun(Exception):
    """The machine lacks something the comparison needs, or the command makes no sense; the text says what to do."""


@dataclasses.dataclass
class Options:
    seconds: float = 60.0
    seed: int = 1
    mutants: int = 120
    min_caught: float = 0.8
    max_slowdown: float = 2.0
    processes: int = 2
    strict: bool = False
    digits: int | None = None
    ignore: tuple[str, ...] = ()
    python: str | None = None
    image: str | None = None
    sandbox: bool = True


@dataclasses.dataclass
class Ran:
    code: int
    out: str
    err: str
    timed_out: bool


# ---- running things


def sibling(folder: str, name: str) -> types.ModuleType:
    """A module of another tool; its folder joins the path because it may import modules beside it."""
    place = str(HERE.parent / folder)
    if place not in sys.path:
        sys.path.append(place)
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as error:
        raise CannotRun(f"{HERE.parent / folder / name}.py is missing from this installation") from error


def in_sandbox(command: list[str], workdir: Path, timeout: float, env: dict[str, str], image: str | None) -> Ran:
    sandbox = sibling("sandbox", "sandbox")
    try:
        done = sandbox.run(command, workdir, image=image, timeout=timeout, network=False, env=env)
    except sandbox.SandboxUnavailable as error:
        raise CannotRun(f"no sandbox can be started here: {error}. Pass --no-sandbox to run the code directly on this "
                        "machine, if it is code you would run here anyway") from error
    return Ran(done.code or 124 * done.timed_out, done.out, done.err, done.timed_out)


def directly(command: list[str], workdir: Path, timeout: float, env: dict[str, str]) -> Ran:
    """Hands over no variables of this shell but the ones programs need to start: others may hold secrets."""
    kept = {name: os.environ[name] for name in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT") if name in os.environ}
    with tempfile.TemporaryDirectory(prefix="simplify-home-") as home:
        try:
            done = subprocess.run(command, cwd=workdir, capture_output=True, text=True, errors="replace", check=False,
                                  timeout=timeout, env={**kept, "HOME": home, **env}, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return Ran(124, "", f"not finished after {timeout:.0f} s", True)
        except OSError as error:
            raise CannotRun(f"{command[0]} cannot be started: {error}") from error
    return Ran(done.returncode, done.stdout, done.stderr, False)


# ---- copying a project


def project_root(path: Path) -> Path:
    """The top of the git repository, or outside one the folder that Python would import the file from."""
    folder = path if path.is_dir() else path.parent
    found = subprocess.run(["git", "-C", str(folder), "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                           check=False)
    ignored = subprocess.run(["git", "-C", str(folder), "check-ignore", "-q", path.name], capture_output=True, check=False)
    if not found.returncode and ignored.returncode:  # an ignored file is no part of that repository
        return Path(found.stdout.strip())
    folder = folder.resolve()
    while path.is_file() and (folder / "__init__.py").exists():
        folder = folder.parent
    return folder


def project_files(root: Path) -> list[Path]:
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                            capture_output=True, text=True, check=False)
    if not listed.returncode and listed.stdout:
        return sorted({root / name for name in listed.stdout.split("\0") if name})
    found = []
    for folder, folders, names in os.walk(root):
        folders[:] = [name for name in folders if not name.startswith(".") and name not in (
            "node_modules", "venv", "__pycache__")]
        found += [Path(folder, name) for name in names]
        if len(found) > MOST_LOOSE:  # a home or temporary folder, not a project
            return sorted(path for path in root.iterdir() if path.is_file())
    return sorted(found)


def copy_project(root: Path, target: Path) -> list[str]:
    """Copies what belongs to the project; returns notes about what was left out."""
    left_out, copied = [], 0
    for path in project_files(root):
        name = path.relative_to(root)
        if path.is_symlink() or not path.is_file():
            continue
        size = path.stat().st_size
        if SECRET.search(path.name) or size > MOST_FILE or copied + size > MOST_COPY:
            left_out.append(str(name))
            continue
        copied += size
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target / name)
    target.mkdir(parents=True, exist_ok=True)
    return left_out


def virtualenv(root: Path) -> Path | None:
    return next((root / name for name in (".venv", "venv", "env") if (root / name / "pyvenv.cfg").is_file()), None)


def python_of(environment: Path) -> str | None:
    """The interpreter a virtual environment was made from: the sandbox shows that one, not the project's folder."""
    known = dict(re.findall(r"^\s*(\w+)\s*=\s*(.*?)\s*$", (environment / "pyvenv.cfg").read_text("utf-8"), re.MULTILINE))
    version = ".".join((known.get("version") or known.get("version_info") or "").split(".")[:2])
    program = Path(known.get("home", ""), f"python{version}")
    return str(program) if program.is_file() else None


def folder_size(folder: Path) -> int:
    return sum(path.stat().st_size for path in folder.rglob("*") if path.is_file() and not path.is_symlink())


class Workspace:
    """A copy of one or two versions of a project beside the engine, in which any number of comparisons run."""

    def __init__(self, root: Path, options: Options, note: Callable[[str], None], *, new_root: Path | None = None,
                 packages: Path | None = None) -> None:
        """`packages` is the folder with the virtual environment and node_modules, when it is not `root`."""
        self.options, self.note, self.new_root = options, note, new_root
        self.packages = packages or root
        self.kept = tempfile.TemporaryDirectory(prefix="simplify-")
        self.area = Path(self.kept.name)
        (self.area / "engine").mkdir()
        for name in ENGINE:
            shutil.copyfile(HERE / name, self.area / "engine" / name)
        shutil.copytree(HERE / "oldnew", self.area / "engine" / "oldnew", ignore=shutil.ignore_patterns("__pycache__"))
        left_out = copy_project(root, self.area / "old")
        if new_root:
            copy_project(new_root, self.area / "new")
        if left_out:
            more = f" and {len(left_out) - 5} more" if len(left_out) > 5 else ""
            note(f"not copied for the comparison (secret or very large): {', '.join(left_out[:5])}{more}")
        self.python = options.python or ("python3" if options.image else sys.executable)
        self.environment = self.bring_packages()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *error: object) -> None:
        self.kept.cleanup()

    def bring(self, source: Path, target: Path) -> bool:
        """Installed packages: a link is enough outside a sandbox, inside one they have to be copied."""
        if not self.options.sandbox:
            target.symlink_to(source.resolve())
            return True
        if folder_size(source) > MOST_COPY:
            self.note(f"{source} is too large to copy into the sandbox; use --image with a container image that has it")
            return False
        shutil.copytree(source, target, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
        return True

    def bring_packages(self) -> dict[str, str]:
        found = {}
        environment = virtualenv(self.packages)
        if environment and not self.options.image and not self.options.python:
            packages = next(environment.glob("lib/python*/site-packages"), None)
            if packages and self.bring(packages, self.area / "packages"):
                found["PYTHONPATH"] = "packages" if self.options.sandbox else str(self.area / "packages")
                self.python = python_of(environment) or self.python
        modules = self.packages / "node_modules"
        if modules.is_dir():
            self.bring(modules, self.area / "node_modules")  # node looks in every folder above the file
        return found

    def run(self, command: list[str], timeout: float) -> Ran:
        environment = dict(self.environment)
        if self.options.sandbox:
            return in_sandbox(command, self.area, timeout, environment, self.options.image)
        return directly(command, self.area, timeout, environment)

    def answer(self, job: dict, command: list[str]) -> dict:
        result = self.area / "result.json"
        result.unlink(missing_ok=True)
        (self.area / "job.json").write_text(json.dumps(job), encoding="utf-8")
        ran = self.run([*command, "job.json", "result.json"], self.options.seconds * 5 + 120)
        if ran.code or not result.is_file():
            said = (ran.err or ran.out).strip()[-1500:]
            return refused(job.get("path", ""), f"the comparison itself stopped with code {ran.code}: {said}")
        return json.loads(result.read_text(encoding="utf-8"))

    def settings(self) -> dict:
        return {name: getattr(self.options, name) for name in SETTINGS}

    def run_tests(self, command: str) -> Ran:
        """Runs the project's own tests in the copy of the old version, with the project's packages."""
        steps = ["cd old"]
        if self.environment:
            steps.append('export PYTHONPATH="../packages"')
        if self.environment or self.options.python:
            tools = self.area / "bin"
            tools.mkdir(exist_ok=True)
            for name in ("python", "python3"):
                if not (tools / name).is_symlink():
                    (tools / name).symlink_to(shutil.which(self.python) or self.python)
            steps.append('export PATH="$PWD/../bin:$PATH"')
        return self.run(["sh", "-c", " && ".join([*steps, command])], TESTS_TIMEOUT)

    # ---- one file

    def compare(self, path: str, new: str | None, focus: set[str] | None = None) -> dict:
        """Compares one file with its new text, or with the other tree when there is one. Without either it only
        measures how strong a comparison of `focus` would be."""
        try:
            old = (self.area / "old" / path).read_text(encoding="utf-8")
            if new is None and self.new_root:
                new = (self.area / "new" / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            return refused(path, f"the file cannot be read: {error}")
        compare = self.compare_python if Path(path).suffix == ".py" else self.compare_script
        started = compare(path, old, new, focus)
        return {**started, "path": path}

    def compare_python(self, path: str, old: str, new: str | None, focus: set[str] | None) -> dict:
        for text, which in ((old, "old"), (new, "new")):
            try:
                ast.parse(text or "")
            except (SyntaxError, ValueError) as error:
                return refused(path, f"the {which} version is not valid Python: {error}")
        result = {}
        for root, module in import_roots(self.area / "old", path):
            inside = str(Path(path).relative_to(root))
            side = {"root": str(Path("old", root)), "module": module, "path": inside}
            job = {**self.settings(), "digits": self.options.digits, "ignore": self.options.ignore, "old": side,
                   "tests": self.tests(module), "focus": sorted(focus or [])}
            if new is not None:
                job["new"] = {**side, "root": str(Path("new", root))} if self.new_root else \
                    {**side, "overlay": {inside: new}}
            result = self.answer(job, [self.python, "engine/oldnew_engine.py"])
            if "cannot be imported" not in result.get("reason", ""):
                break
        return result

    def tests(self, module: str) -> list[str]:
        found = harvest.test_files(self.area / "old", module)[:TESTS_READ]
        return [path.read_text(encoding="utf-8", errors="replace") for path in found
                if path.stat().st_size <= MOST_TEST]

    def compare_script(self, path: str, old: str, new: str | None, focus: set[str] | None) -> dict:
        try:
            job = simplify_js.job(old, new, path, focus, self.settings())
            flags = simplify_js.node_flags()
        except ValueError as error:
            return refused(path, str(error))
        job["old_root"] = "old"
        if new is not None:
            if not self.new_root and not (self.area / "new").exists():
                shutil.copytree(self.area / "old", self.area / "new")
            job["new_root"] = "new"
            (self.area / "new" / path).write_text(new, encoding="utf-8")
        try:
            return self.answer(job, ["node", *flags, "engine/jsdriver.mjs"])
        finally:
            if new is not None and not self.new_root:
                (self.area / "new" / path).write_text(old, encoding="utf-8")


def refused(path: str, reason: str) -> dict:
    return {"path": path, "verdict": "refused", "reason": reason, "differences": []}


def import_roots(top: Path, path: str) -> Iterator[tuple[Path, str]]:
    """(folder to import from, module name): first the folder above the package, then the project's own folder, for
    packages without __init__.py."""
    file = Path(path)
    folder = file.parent
    while folder != Path(".") and (top / folder / "__init__.py").exists():
        folder = folder.parent
    for root in dict.fromkeys((folder, Path(".") / "src" if file.parts[0] == "src" else folder, Path("."))):
        if root != Path(".") and root not in file.parents:
            continue
        parts = file.relative_to(root).with_suffix("").parts
        parts = parts[:-1] if parts[-1] == "__init__" else parts
        if parts and all(part.isidentifier() for part in parts):
            yield root, ".".join(parts)


# ---- two versions named on the command line


@dataclasses.dataclass
class Side:
    label: str
    root: Path
    path: str | None  # inside root; None for a whole tree


def git(folder: Path, *command: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(folder), *command], capture_output=True, check=False)


def side(spec: str, keep: Path) -> Side:
    """An existing file or folder, REVISION:PATH, or a git revision; the last two are written out below `keep`."""
    there = Path(spec)
    if there.is_dir():
        return Side(spec, there.resolve(), None)
    if there.is_file():
        root = project_root(there)
        return Side(spec, root, str(there.resolve().relative_to(root.resolve())))
    revision, _, inside = spec.partition(":")
    top = project_root(Path.cwd())
    if revision.startswith("-") or git(top, "rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}").returncode:
        raise CannotRun(f"{spec} is no file, no folder and no git revision here")
    archive = keep / "tree.tar"
    done = git(top, "archive", "--format=tar", "-o", str(archive), revision)
    if done.returncode:
        raise CannotRun(f"git cannot write out {revision}: {done.stderr.decode(errors='replace').strip()}")
    root = keep / "tree"
    with tarfile.open(archive) as packed:
        packed.extractall(root, filter="data")
    inside = inside.strip("/")
    if inside and not (root / inside).exists():
        raise CannotRun(f"{inside} does not exist in {revision}")
    if inside and (root / inside).is_dir():
        return Side(spec, root / inside, None)
    return Side(spec, root, inside or None)


def changed(path: str, old: str, new: str) -> bool:
    try:
        return bool(sources.changed(old, new) if path.endswith(".py") else simplify_js.changed(old, new))
    except (SyntaxError, ValueError):
        return True  # the comparison itself says what is wrong with it


def changed_files(old: Path, new: Path, note: Callable[[str], None]) -> tuple[list[str], list[str]]:
    """The source files that differ in code, and those the new version no longer has."""
    before, after = ({str(path.relative_to(root)) for path in simplify_rank.source_files(root, root)}
                     for root in (old, new))
    everything = [{str(path.relative_to(root)): path for path in project_files(root) if path.is_file()} for root in (old, new)]
    others = [name for name in everything[0].keys() & everything[1].keys() - (before & after)
              if everything[0][name].read_bytes() != everything[1][name].read_bytes()]
    for names, what in ((after - before, "only in the new version"), (others, "tests, generated files and other kinds of file "
                                                                              "that differ")):
        if names:
            shown = ", ".join(sorted(names)[:8]) + (f" and {len(names) - 8} more" if len(names) > 8 else "")
            note(f"{what}, not compared: {shown}")
    return [name for name in sorted(before & after) if changed(
        name, (old / name).read_text(encoding="utf-8", errors="replace"),
        (new / name).read_text(encoding="utf-8", errors="replace"))], sorted(before - after)


def check(old: str, new: str, options: Options, note: Callable[[str], None], progress: Callable[[str], None]) -> list[dict]:
    """Compares two versions of a file or of a tree; one result for each changed file."""
    with tempfile.TemporaryDirectory(prefix="simplify-old-") as a, tempfile.TemporaryDirectory(prefix="simplify-new-") as b:
        before, after = side(old, Path(a)), side(new, Path(b))
        if before.path is None and after.path is None:
            (paths, gone), given = changed_files(before.root, after.root, note), None
        elif before.path is None or after.path is None:
            raise CannotRun("compare a file with a file, or a folder with a folder")
        else:
            suffixes = {Path(before.path).suffix, Path(after.path).suffix}
            if not suffixes <= simplify_rank.PYTHON and not suffixes <= simplify_rank.SCRIPT:
                raise CannotRun("both files have to be Python, or both JavaScript or TypeScript; "
                                "for any other program use --run")
            paths, gone, given = [before.path], [], after.root / after.path
            if before.path == after.path and before.root != after.root:
                given = None  # the same file in two trees: each with the files around it
        results = []
        with Workspace(before.root, options, note, new_root=None if given else after.root) as space:
            for number, path in enumerate(paths, 1):
                progress(f"[{number}/{len(paths)}] {path}: about {options.seconds:.0f} s")
                text = given.read_text(encoding="utf-8") if given else None
                results.append(space.compare(path, text))
        return results + [refused(path, "the new version does not have this file") for path in gone]
