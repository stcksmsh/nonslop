"""Replay tasks out of a repository's own merged changes: the commit before the change, what was asked for, and the
tests that came with it, which stay hidden until an attempt is judged.
"""

import base64
import importlib
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

import run_input
import run_tree
from done_check import non_github_origin
from nonslop_config import git_out
from run_pack import is_test
from run_project import Stop

BOOKKEEPING = re.compile(r"^\W*(chore|bump|release|prepare release|changelog)\b|\b(state file|handover)\b|^v?\d+\.\d+\.\d+\b",
                         re.IGNORECASE)
NOT_CODE = re.compile(r"\.(md|rst|txt|adoc|png|jpe?g|gif|svg)$|(^|/)(LICENSE|NOTICE|CODEOWNERS|\.gitignore)$", re.IGNORECASE)
RUNNABLE = re.compile(r"(^|/)(test_[^/]*|[^/]*(_test|\.test|\.spec|_spec|Test|Tests|IT))\.\w+$")
CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+#(\d+)\b", re.IGNORECASE)
# Written after the work, about the work: no owner's request holds them.
AFTERWARDS = re.compile(r"^#+\s.*\b(check(s|ed)?|verif\w*|test(s|ed|ing)?( plan)?|review\w*|results?)\b", re.IGNORECASE)
ATTRIBUTION = re.compile(r"^(co-authored-by:|claude-session:|.*generated with \[?claude code|https://claude\.ai/code/).*$",
                         re.IGNORECASE | re.MULTILINE)
# The box may run as another user, whom git would refuse the folder.
BOX_ENV = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"}


# ---------------------------------------------------------------- where the changes come from

def merged(main: Path, base: str, ref: str, source: str) -> list[dict]:
    """Merged changes as {number, title, body, commit, merged_at}, the oldest first. `source`: a JSON file in the form
    of GitHub's list of pull requests, `history`, or "" for GitHub where the origin is there."""
    if source == "history" or (not source and not on_github(main)):
        return from_history(main, ref)
    if source:
        try:
            pulls = json.loads(run_input.read(source))
        except json.JSONDecodeError as error:
            raise Stop(f"{source} is not JSON: {error}") from None
        if not isinstance(pulls, list) or not all(isinstance(pull, dict) and "merge_commit_sha" in pull for pull in pulls):
            raise Stop(f"{source} is not a list of pull requests as `gh api repos/<owner>/<repo>/pulls?state=closed` prints it")
    else:
        pulls, page = [], 1
        while found := run_input.ask_github(main, f"repos/{{owner}}/{{repo}}/pulls?state=closed&per_page=100&page={page}"):
            pulls += found
            page += 1
    changes = [{"number": pull.get("number", 0), "title": pull.get("title", ""), "body": pull.get("body") or "",
                "commit": pull["merge_commit_sha"], "merged_at": pull["merged_at"], "request": pull.get("request", ""),
                "ask": not source}
               for pull in pulls if pull.get("merged_at") and (pull.get("base") or {}).get("ref", base) == base]
    return sorted(changes, key=lambda change: change["merged_at"])


def on_github(main: Path) -> bool:
    return bool(shutil.which("gh") and git_out(["remote", "get-url", "origin"], main)[0] == 0 and not non_github_origin(main))


def from_history(main: Path, ref: str) -> list[dict]:
    """Every commit on the base branch's own line as one change, for a repository without pull requests."""
    text = run_tree.must(["log", "--first-parent", "--reverse", "--date=iso-strict", "--format=%H%x00%cd%x00%s%x00%b%x01", ref], main)
    rows = [row.lstrip("\n").split("\0") for row in text.split("\x01") if row.strip()]
    return [{"number": number, "title": title, "body": body, "commit": sha, "merged_at": when}
            for number, (sha, when, title, body) in enumerate(rows, 1)]


def request_of(main: Path, change: dict) -> tuple[str, str]:
    """What was asked for, and where that text is from. The issue a pull request closes is closest to what an owner
    says; a change's own text is written after the work, and tells a worker more."""
    if change.get("request"):
        return change["request"], "given"
    if change.get("ask") and (found := CLOSES.search(change["body"])):
        try:
            return run_input.issue(main, "", int(found[1]))["text"], "issue"
        except Stop:
            pass  # moved or deleted: the pull request's own text is still there
    kept, skipping = [], 0
    for line in ATTRIBUTION.sub("", change["body"]).splitlines():
        level = len(line) - len(line.lstrip("#")) if re.match(r"#+\s", line) else 0
        if level and (not skipping or level <= skipping):
            skipping = level if AFTERWARDS.match(line) else 0
        if not skipping:
            kept.append(line)
    title = re.sub(r"\s*\(#\d+\)$", "", change["title"])
    return f"{title}\n\n{chr(10).join(kept).strip()}".strip(), "the change's own text"


# ---------------------------------------------------------------- one change as a task

def unusable(main: Path, ref: str, change: dict) -> str:
    """Why a change makes no task, or ""."""
    commit = change["commit"]
    if BOOKKEEPING.search(change["title"]):
        return "bookkeeping, by its title"
    if not commit or not run_tree.commit_of(main, commit):
        return "its commit is not in this copy (try `git fetch`)"
    if not run_tree.contains(main, ref, commit):
        return "not on the base branch"
    if not run_tree.commit_of(main, f"{commit}^1"):
        return "nothing came before it"
    paths = run_tree.changed_paths(main, f"{commit}^1", commit)
    if not any(is_test(path) for path in paths):
        return "it changed no test"
    if all(is_test(path) or NOT_CODE.search(path) for path in paths):
        return "it changed no code"
    return ""


def answer(main: Path, commit: str) -> dict:
    """What an attempt must not see: the commit that landed and the tests as they were in it."""
    files, gone = {}, []
    for path in filter(is_test, run_tree.changed_paths(main, f"{commit}^1", commit)):
        entry = run_tree.must(["ls-tree", commit, "--", path], main).split()
        if not entry:
            gone.append(path)
        elif entry[0] in ("100644", "100755"):
            done = subprocess.run(["git", "cat-file", "blob", entry[2]], cwd=main, capture_output=True, timeout=60, check=True)
            files[path] = {"data": base64.b64encode(done.stdout).decode(), "run": entry[0] == "100755"}
    return {"commit": commit, "files": files, "gone": gone}


def cut(source: Path, commit: str, path: Path) -> Path:
    """A new repository at `path` that ends at `commit`: nothing later is in it, and nothing names where it is from."""
    path.mkdir(parents=True)
    run_tree.must(["-c", "init.defaultBranch=main", "init", "-q"], path)
    run_tree.must(["-c", "core.logAllRefUpdates=false", "fetch", "-q", "--no-tags", "--upload-pack",
                   "git -c uploadpack.allowAnySHA1InWant=true upload-pack", str(source), f"{commit}:refs/replay/start"], path)
    run_tree.must(["checkout", "-q", "-B", "main", "refs/replay/start"], path)
    run_tree.must(["update-ref", "-d", "refs/replay/start"], path)
    for name in ("FETCH_HEAD", "ORIG_HEAD"):
        (path / ".git" / name).unlink(missing_ok=True)
    for name, value in (("user.name", "Owner"), ("user.email", "owner@example.com")):
        run_tree.must(["config", name, value], path)
    return path


# ---------------------------------------------------------------- judging

def sandbox() -> tuple[Callable, type[Exception]]:
    folder = str(Path(__file__).resolve().parents[1] / "sandbox")
    if folder not in sys.path:
        sys.path.append(folder)
    try:
        module = importlib.import_module("sandbox")
    except ImportError:
        raise Stop(f"this copy of nonslop is incomplete: {folder}/sandbox.py is missing") from None
    return module.run, module.SandboxUnavailable


def boxed(command: str, tree: Path, timeout: float, network: bool = False) -> tuple[bool, str]:
    """Whether `command` passes in the sandbox, and the end of what it said. Without a sandbox nothing is run."""
    run, unavailable = sandbox()
    try:
        done = run(["sh", "-c", command], tree, timeout=timeout, network=network, env=BOX_ENV)
    except unavailable as error:
        raise Stop(f"the hidden tests only run in a sandbox, and none works here: {error}") from None
    said = (done.out + "\n" + done.err).strip()[-3000:]
    return done.code == 0 and not done.timed_out, said + (f"\n(stopped after {timeout:.0f} s)" if done.timed_out else "")


def remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def place(tree: Path, hidden: dict) -> None:
    """Put the hidden tests over whatever the attempt has at their paths."""
    for path in [*hidden["gone"], *hidden["files"]]:
        for folder in [*reversed(Path(path).parents)][1:]:
            # A link or a file in the way must not send a test somewhere else.
            if (tree / folder).is_symlink() or (tree / folder).is_file():
                remove(tree / folder)
        remove(tree / path)
    for path, held in hidden["files"].items():
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        (tree / path).write_bytes(base64.b64decode(held["data"]))
        (tree / path).chmod(0o755 if held["run"] else 0o644)


def copy_of(repo: Path, tree: Path) -> None:
    """The files of `repo` as they lie there, without the ignored ones."""
    tree.mkdir(parents=True)
    listed = run_tree.must(["ls-files", "-z", "--cached", "--others", "--exclude-standard"], repo)
    for name in dict.fromkeys(filter(None, listed.split("\0"))):
        if (repo / name).is_symlink() or (repo / name).is_file():
            (tree / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(repo / name, tree / name, follow_symlinks=False)


def judge(repo: Path, hidden: dict, how: dict) -> tuple[bool, str]:
    """Whether the project as it lies in `repo` passes the hidden tests. Works on a copy."""
    with tempfile.TemporaryDirectory(prefix="judge-", ignore_cleanup_errors=True) as folder:
        tree = Path(folder) / "project"
        copy_of(repo, tree)
        place(tree, hidden)
        # Some projects' tests ask git about their own repository.
        for args in (["-c", "init.defaultBranch=main", "init", "-q"], ["add", "-A"],
                     ["-c", "user.name=Owner", "-c", "user.email=owner@example.com", "commit", "-qm", "Judged"]):
            run_tree.must(args, tree)
        if how["prepare"]:
            ok, said = boxed(how["prepare"], tree, how["timeout"], network=True)
            if not ok:
                return False, f"`{how['prepare']}` failed:\n{said}"
        names = [path for path in hidden["files"] if RUNNABLE.search(path)]
        return boxed(how["test"].replace("{tests}", shlex.join(names)), tree, how["timeout"])


def proves_nothing(main: Path, hidden: dict, how: dict) -> str:
    """Why the hidden tests cannot tell a finished task from an unfinished one, or ""."""
    if "{tests}" in how["test"] and not any(RUNNABLE.search(path) for path in hidden["files"]):
        return "none of its tests can be run by itself"
    with tempfile.TemporaryDirectory(prefix="task-", ignore_cleanup_errors=True) as folder:
        if not judge(cut(main, hidden["commit"], Path(folder) / "landed"), hidden, how)[0]:
            return "its tests fail on the change that landed"
        before = run_tree.commit_of(main, f"{hidden['commit']}^1")
        if judge(cut(main, before, Path(folder) / "before"), hidden, how)[0]:
            return "its tests pass without the change"
    return ""
