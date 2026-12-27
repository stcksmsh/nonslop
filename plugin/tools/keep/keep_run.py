"""Decides where checks run, on this machine or in the sandbox, and runs them.

A command that this machine's user typed or said yes to (see keep_trust) runs here, in a throwaway copy of the project
with a home directory of its own and without the caller's environment: it needs the toolchain installed here, and it has
to be quick. Every other command runs in the sandbox, without anything of the user's, or not at all.

The two kinds never share a run, and what a run gave is judged here, not in the sandbox: a program in it can only spoil
the results of the commands that ran along with it.
"""
import base64
import binascii
import importlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zlib
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import keep_replay  # noqa: E402
from keep_marks import line_matches, settle  # noqa: E402
from keep_store import KEEP, KeepError, Store, git  # noqa: E402
from keep_trust import ask_user, can_ask, settings_trusted, untrusted  # noqa: E402

LINKED = (".venv", "venv", "node_modules", "vendor")
TIMES = 5  # runs of a new check: enough to see most of what changes, still under a second for a small program
SECRET_FILES = re.compile(r"(?:.*/)?(?:\.env(?:\..*)?|\.envrc|\.netrc|\.npmrc|\.pypirc|id_\w+"
                          r"|(?:credentials?|secrets?)(?:\.(?:json|toml|ya?ml|ini|txt|cfg|conf))?|[^/]*\.(?:pem|key|p12|pfx))")
SHIPPED = ("keep_replay.py", "keep_marks.py", "keep_python.py")


def ignored(root: Path) -> bool:
    """Whether the project is a folder that the repository around it ignores, so git says nothing of its files."""
    return git(["check-ignore", "-q", "."], root) is not None


def listed_files(root: Path, *which: str) -> set[str]:
    """The files git tracks (`--cached`) or would track (`--others`), or all when git does not know the folder."""
    done = subprocess.run(["git", "ls-files", "-z", *which, "--exclude-standard"], cwd=root, capture_output=True,
                          check=False)
    if done.returncode == 0 and not ignored(root):
        names = [os.fsdecode(name) for name in done.stdout.split(b"\0") if name]
    else:
        names = [name for name, mark in keep_replay.snapshot(root, LINKED).items() if mark is not None]
    return {name for name in names if not name.startswith((KEEP + "/", ".claude/tmp/"))}


def data_files(root: Path, written: set[str]) -> set[str]:
    """Files the program keeps its data in: written by a check and not under version control. What the user has in
    them today is no part of the program, so checks start without them."""
    loose = listed_files(root, "--others")
    masks = [name for name in written if "<<" in name]
    return {name for name in loose if name in written or any(line_matches(mask, name) for mask in masks)}


def secret_files(root: Path) -> set[str]:
    """The files that usually hold secrets and are not under version control."""
    return set(filter(SECRET_FILES.fullmatch, listed_files(root, "--others")))


def without_secrets(_folder: str, names: list[str]) -> set[str]:
    return {name for name in names if name == ".git" or SECRET_FILES.fullmatch(name)}


def copy_project(root: Path, target: Path, leave_out: set[str], deadline: float, also: Iterable[str] = ()) -> None:
    target.mkdir(parents=True)
    made = {target}
    for name in sorted({*listed_files(root, "--cached", "--others"), *also} - leave_out):
        if time.monotonic() > deadline:
            raise keep_replay.OutOfTime
        source, copy = root / name, target / name
        if copy.parent not in made:
            copy.parent.mkdir(parents=True, exist_ok=True)
            made.add(copy.parent)
        if source.is_dir() and not source.is_symlink():  # a submodule or a repository inside this one
            shutil.copytree(source, copy, symlinks=True, ignore=without_secrets, dirs_exist_ok=True,
                            copy_function=keep_replay.timely(deadline))
        elif os.path.lexists(source):  # a file deleted but not yet committed is still listed
            shutil.copy2(source, copy, follow_symlinks=False)


def copy_revision(root: Path, revision: str, target: Path) -> None:
    done = subprocess.run(["git", "archive", "--format=tar", revision, "--", "."], cwd=root, capture_output=True,
                          check=False)
    if done.returncode:
        raise KeepError(f"git has no version {revision}: {done.stderr.decode(errors='replace').strip()}")
    target.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
        archive.extractall(target, filter="data")
    shutil.rmtree(target / KEEP, ignore_errors=True)


@contextmanager
def workshop() -> Iterator[Path]:
    top = Path(tempfile.mkdtemp(prefix="nonslop-keep-")).resolve()
    try:
        yield top
    finally:
        shutil.rmtree(top, ignore_errors=True)


def job_settings(store: Store, own: bool) -> dict:
    """What the replay needs of the settings. A stranger's check gets none of the user's variables."""
    names = ("build", "serve", "python", "port", "step_timeout", "serve_timeout", "build_timeout", "ignore")
    settings = {name: store.settings[name] for name in names if name in store.settings}
    passed = {name: os.environ[name] for name in store.settings.get("pass_env", ()) if own and name in os.environ}
    named = store.settings.get("secret_files", ()) if own else ()
    return {**settings, "env": {**passed, **store.settings.get("env", {})}, "secrets": sorted(passed),
            "secret_files": list(named)}


def links(store: Store, base: Path) -> dict[str, str]:
    """Installed dependencies that git ignores: too big to copy, so a check sees the project's own through a link."""
    names = store.settings.get("link", LINKED) if settings_trusted(store) else LINKED
    return {name: str(store.root / name) for name in names
            if (store.root / name).is_dir() and not os.path.lexists(base / name)}


def run_here(store: Store, top: Path, job: dict) -> list[dict]:
    path = os.environ.get("PATH", os.defpath)
    if not shutil.which("python", path=path):  # an example says `python`, this machine has only `python3`
        (top / "bin").mkdir()
        (top / "bin" / "python").symlink_to(shutil.which("python3", path=path) or sys.executable)
        path = f"{path}{os.pathsep}{top / 'bin'}"
    settings = {**job["settings"], "path": path, "home": str(Path.home()), "links": links(store, top / "base")}
    results: list[dict] = []
    keep_replay.replay({**job, "settings": settings, "base": str(top / "base"), "work": str(top / "work")},
                       results.append)
    return results


def place(store: Store) -> str:
    where = os.environ.get("NONSLOP_KEEP_WHERE") or store.settings.get("where", "auto")
    if where not in ("auto", "sandbox", "local"):
        raise KeepError(f"`where` is {where!r}; it is auto, sandbox or local")
    return where


def allow(store: Store, checks: list[dict]) -> None:
    """Asks the user at their terminal, in one question, whether what nobody let in may run here. Without a terminal
    nothing is asked, nor with a sandbox: what may not run is reported as not run."""
    if untrusted(store, checks) and place(store) != "sandbox" and can_ask() and not the_sandbox():
        ask_user(store, checks)


def the_sandbox() -> ModuleType | None:
    sys.path.insert(0, str(HERE.parent / "sandbox"))
    try:
        return importlib.import_module("sandbox")
    except ImportError:
        return None


def run_boxed(sandbox: ModuleType, store: Store, top: Path, job: dict, deadline: float) -> list[dict] | str:
    """The results from the sandbox, or why there is none."""
    for name, source in links(store, top / "base").items():
        shutil.copytree(source, top / "base" / name, symlinks=True, copy_function=keep_replay.timely(deadline))
    for name in SHIPPED:
        shutil.copy2(HERE / name, top / name)
    (top / "job.json").write_text(json.dumps({**job, "base": "base", "work": "work"}), encoding="utf-8")
    try:
        done = sandbox.run(["python3", "keep_replay.py", "job.json"], top,
                           image=store.settings.get("image") if settings_trusted(store) else None,
                           timeout=job.get("budget", 900) + 30)
    except sandbox.SandboxUnavailable as error:
        return str(error)
    if done.code or done.timed_out:
        return f"the sandbox run failed: {(done.err or 'it did not end in time').strip()[-300:]}"
    return unpacked(done.out)


def unpacked(output: str) -> list[dict]:
    """The results in what the sandbox run printed. One that was cut off is none."""
    results = []
    for line in output.split("\n"):
        try:
            result = json.loads(zlib.decompress(base64.b64decode(line, validate=True)))
        except (ValueError, binascii.Error, zlib.error):
            continue
        if isinstance(result, dict):
            results.append(result)
    return results


def fits(check: dict, result: dict) -> bool:
    """Whether the result has the form of one of this check's: in the sandbox the code under test may have written it."""
    runs = result.get("runs")
    return isinstance(runs, list) and bool(runs) and all(
        isinstance(run, dict) and all(isinstance(run.get(name), dict) for name in ("wrote", "files"))
        and isinstance(run.get("steps"), list) and len(run["steps"]) == len(check["step"])
        and all(isinstance(step, dict) for step in run["steps"])
        and all(isinstance(part, str | int) for one in (run["wrote"], run["files"], *run["steps"]) for part in one.values())
        for run in runs)


def verdict(store: Store, check: dict, runs: list[dict]) -> dict:
    """`found` with the differences, and `unsteady` with them when a later run had none; `seen` is the run that counts."""
    first = keep_replay.judged(check, runs[0], store.settings)
    for seen in runs[1:] if first else ():
        if not keep_replay.judged(check, seen, store.settings):
            return {"runs": runs, "found": [], "unsteady": first, "seen": seen}
    return {"runs": runs, "found": first, "unsteady": [], "seen": runs[0]}


def run_checks(store: Store, checks: list[dict], *, times: int = 0, budget: float | None = None,
               revision: str = "", written: set[str] | None = None) -> dict:
    """Runs the checks: `results` by check id, `build` with the end of a failed build's output, and `skipped`
    with the reason for every check that was not allowed to run. A check in none of them was not reached in time.
    `written` names more files that the program is known to write."""
    deadline = time.monotonic() + (budget or 1e6)
    done: dict = {"results": {}, "build": "", "skipped": {}}
    strangers = untrusted(store, checks)
    known = {name for check in store.active().values() for name in check.get("wrote", {})} | (written or set())
    data = data_files(store.root, known) if known else set()
    secret = secret_files(store.root)
    where = place(store)
    for own in (True, False):
        chosen = [check for check in checks if (check["id"] not in strangers) == own]
        if not chosen:
            continue
        boxed = not own or where == "sandbox"
        sandbox = the_sandbox() if boxed else None
        if boxed and not sandbox:  # before anything is copied, as this is so at every stop
            why = "this installation has no sandbox" + ("" if own else ", and the user has not said yes to it")
            done["skipped"] |= {check["id"]: why for check in chosen}
            continue
        settings = job_settings(store, own)
        named = settings["secret_files"]
        with workshop() as top:
            try:
                if revision:
                    copy_revision(store.root, revision, top / "base")
                else:
                    copy_project(store.root, top / "base", data | secret - {*named}, deadline, named)
                left = {"budget": max(0.1, deadline - time.monotonic())} if budget else {}
                job = {"settings": settings, "times": times, **left, "checks": chosen}
                results = run_boxed(sandbox, store, top, job, deadline) if sandbox else run_here(store, top, job)
            except keep_replay.OutOfTime:
                break
        if isinstance(results, str):
            done["skipped"] |= {check["id"]: results for check in chosen}
            continue
        by_id = {check["id"]: check for check in chosen}
        for result in results:
            name = str(result.get("id"))
            if "build" in result:
                done["build"] = str(result["build"])
            elif name in done["results"]:
                done["results"][name] = {"error": "it came back with two results, so neither counts"}
            elif name in by_id:
                done["results"][name] = (
                    {"error": str(result["error"])} if "error" in result else
                    verdict(store, by_id[name], result["runs"]) if fits(by_id[name], result) else
                    {"error": "its result cannot be read"})
    return done


def record(store: Store, checks: list[dict], times: int = TIMES) -> dict[str, dict]:
    """Runs each check `times` times. By id: `step` and `wrote` as they settle, `runs`, and `why` when it cannot be
    recorded; `held` when it was not allowed to run. Raises KeepError when nothing could run."""
    done = run_checks(store, checks, times=times)
    written = {name for result in done["results"].values() for run in result.get("runs", ()) for name in run["wrote"]}
    if written and data_files(store.root, written):  # they started from the user's own data
        done = run_checks(store, checks, times=times, written=written)
    if done["build"]:
        raise KeepError(f"the project does not build, so nothing was recorded: {done['build']}")
    found = {}
    for check in checks:
        name = check["id"]
        result = done["results"].get(name, {})
        if "runs" not in result:
            why = done["skipped"].get(name) or result.get("error") or "it did not finish"
            found[name] = {"step": [], "wrote": {}, "runs": [], "why": why, "held": name in done["skipped"]}
            continue
        steps, wrote, why = settle(check["step"], result["runs"])
        found[name] = {"step": steps, "wrote": wrote, "runs": result["runs"], "why": why, "held": False}
    return found
