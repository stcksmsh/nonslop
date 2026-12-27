"""What to review: turns a range, a branch or a pull request into two commits, their files and a numbered diff."""
import fnmatch
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "scripts")]

from prove_store import Fatal, Usage, cache_root, digest

nonslop_config = importlib.import_module("nonslop_config")  # in another directory, where type checkers do not look

SECRET_NAMES = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "id_ecdsa*", ".netrc",
                ".npmrc", ".pypirc", "credentials*", "*secret*")
LOCKS = re.compile(r"(^|/)(package-lock\.json|npm-shrinkwrap\.json|pnpm-lock\.yaml|yarn\.lock|bun\.lockb?|poetry\.lock|"
                   r"uv\.lock|Pipfile\.lock|Cargo\.lock|go\.sum|Gemfile\.lock|composer\.lock|mix\.lock|gradle\.lockfile|"
                   r"flake\.lock|deno\.lock|pdm\.lock)$")
# Not reviewed line by line, but named in the result. Only names count: a file's own text, such as "DO NOT EDIT", is up to
# the author of the change.
GENERATED = re.compile(LOCKS.pattern + r"|\.min\.(js|css)$|\.(js|css)\.map$|\.snap$|\.pb\.go$|_pb2\.py$|"
                       r"(^|/)(vendor|node_modules|third_party|dist|__snapshots__)/")
PULL_URL = re.compile(r"(?:https?://)?([\w.-]+)/([\w.-]+)/([\w.-]+)/pull/(\d+)(?:[/?#].*)?")
# Hooks and monitors of the user's own configuration have no business in a review.
SAFE = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "core.quotePath=false", "-c", "core.untrackedCache=false")


@dataclass
class Target:
    repo: Path  # where git finds the commits
    name: str
    label: str
    base: str
    head: str
    title: str = ""
    body: str = ""
    pull: dict = field(default_factory=dict)  # host, owner, repo, number, head: only for a pull request
    notes: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return digest(self.name, self.base, self.head, self.pull)


@dataclass
class FileChange:
    path: str
    status: str  # A, M, D, R
    old_path: str
    added: int
    removed: int
    text: str  # the diff with the line numbers of the new version
    generated: bool


def git(args: list[str], cwd: Path, *, env: dict[str, str] | None = None, data: str | None = None,
        why: str = "", timeout: float = 600) -> str:
    full = os.environ | {"GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1", "LC_ALL": "C"} | (env or {})
    try:
        done = subprocess.run(["git", *SAFE, *args], cwd=cwd, env=full, input=data, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, check=False)
    except FileNotFoundError:
        raise Fatal("git is not installed.") from None
    except subprocess.TimeoutExpired:
        raise Fatal(f"git {args[0]} did not finish within {timeout:.0f} seconds.") from None
    if done.returncode != 0:
        raise Fatal(f"{why or f'git {args[0]} failed'}: {done.stderr.strip()[-600:] or 'no message'}")
    return done.stdout


def _commit(cwd: Path, name: str) -> str | None:
    if name.startswith("-"):
        return None
    code, sha = nonslop_config.git_out(["rev-parse", "--verify", "-q", "--end-of-options", f"{name}^{{commit}}"], cwd)
    return sha.splitlines()[-1] if code == 0 and sha else None


def _merge_base(cwd: Path, base: str, head: str, names: tuple[str, str]) -> str:
    code, sha = nonslop_config.git_out(["merge-base", base, head], cwd)
    if code == 0 and sha:
        return sha
    if nonslop_config.git_out(["rev-parse", "--is-shallow-repository"], cwd)[1] == "true":
        raise Fatal(f"This clone does not hold the commit where {names[1]} left {names[0]}. Run `git fetch --unshallow`.")
    raise Fatal(f"{names[1]} and {names[0]} share no history, so there is no change to review.")


# ---- pull requests ----

def _gh(args: list[str], host: str, data: str | None = None) -> Any:
    argv = ["gh", "api", *(["--hostname", host] if host != "github.com" else []), *args]
    try:
        done = subprocess.run(argv, input=data, capture_output=True, text=True, timeout=120, check=False)
    except FileNotFoundError:
        raise Fatal("Pull requests need the GitHub program `gh`: install it from https://cli.github.com, then run "
                    "`gh auth login`. Without it, fetch the branch with `git fetch origin pull/<number>/head:pr` and review "
                    "it as `main..pr`.") from None
    except subprocess.TimeoutExpired:
        raise Fatal("GitHub did not answer within two minutes. Try again.") from None
    if done.returncode != 0:
        said = (done.stderr.strip() or done.stdout.strip())[-400:]
        if "gh auth login" in said or "HTTP 401" in said:
            raise Fatal("`gh` is not logged in to GitHub. Run `gh auth login`.")
        if "HTTP 404" in said:
            path = next((arg for arg in args if arg.startswith("repos/")), args[0])
            raise Fatal(f"GitHub has no {path.removeprefix('repos/')}, or your `gh` login may not see it (`gh auth status` "
                        "shows the login).")
        raise Fatal(f"GitHub refused the request: {said}")
    return json.loads(done.stdout or "null")


def gh_all(path: str, host: str) -> list:
    pages = _gh([path, "--paginate", "--slurp"], host)
    return [item for page in pages for item in page]


def gh_login(host: str) -> str | None:
    try:
        return _gh(["user"], host)["login"]
    except Fatal:  # the login of a workflow may not ask who it is
        return None


def gh_send(method: str, path: str, host: str, body: dict) -> dict:
    reply = _gh(["-X", method, path, "--input", "-"], host, json.dumps(body))
    return reply if isinstance(reply, dict) else {}


def _origin(cwd: Path) -> tuple[str, str, str]:
    code, url = nonslop_config.git_out(["remote", "get-url", "origin"], cwd)
    found = re.search(r"(?:([\w.-]+)(?::\d+)?[/:](?:.*/)?)?([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", url) if code == 0 else None
    if not found:
        raise Usage("This repository has no `origin` on GitHub, so the number does not say which pull request is meant. "
                    "Give its full address, https://github.com/<owner>/<repository>/pull/<number>.")
    host = found[1] if found[1] and "github" in found[1] else "github.com"
    return host, found[2], found[3]


def _pull(host: str, owner: str, repo: str, number: int) -> Target:
    path = f"repos/{owner}/{repo}"
    pull = _gh([f"{path}/pulls/{number}"], host)
    head, target = pull["head"]["sha"], pull["base"]["sha"]
    # The API knows the whole history, so the two versions can be fetched alone, whatever this machine has.
    base = _gh([f"{path}/compare/{target}...{head}?per_page=1"], host)["merge_base_commit"]["sha"]
    store = cache_root() / "repos" / digest(host, owner, repo)
    store.mkdir(parents=True, exist_ok=True)
    os.utime(store)
    git(["init", "-q", "--bare", "."], store)
    if any(_commit(store, sha) is None for sha in (base, head)):
        # An empty helper first: it clears the user's list, which might ask for a password.
        login = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]
        git([*login, "fetch", "-q", "--depth", "1", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
             f"https://{host}/{owner}/{repo}.git", base, f"{head}"], store, timeout=1800,
            why=f"cannot fetch pull request {number} of {owner}/{repo}")
    return Target(store, f"{owner}/{repo}", f"pull request {owner}/{repo}#{number}", base, head, pull["title"] or "",
                  pull["body"] or "", {"host": host, "owner": owner, "repo": repo, "number": number, "head": head})


# ---- local work ----

def _with_uncommitted(cwd: Path) -> tuple[str, list[str]]:
    """The working tree as a git tree object, without touching the index or any branch; and the files left out."""
    names = git(["ls-files", "-z", "--others", "--exclude-standard"], cwd).split("\0")
    new = [name for name in names if name]
    secret = [name for name in new
              if any(fnmatch.fnmatch(Path(name).name.lower(), pattern) for pattern in SECRET_NAMES)]
    wanted = "".join(f"{name}\0" for name in new if name not in secret)
    with tempfile.TemporaryDirectory(prefix="nonslop-index-") as folder:
        env = {"GIT_INDEX_FILE": str(Path(folder) / "index")}
        git(["read-tree", "HEAD"], cwd, env=env)
        git(["add", "-u"], cwd, env=env)
        if wanted:
            git(["update-index", "--add", "-z", "--stdin"], cwd, env=env, data=wanted)
        return git(["write-tree"], cwd, env=env).strip(), secret


def _ends(top: Path, wanted: str | None) -> tuple[str, str]:
    """The names of what to compare: the range's, or the default branch and the given or current one."""
    default = nonslop_config.default_branch(top)
    base_name = next((name for name in (f"origin/{default}", default) if _commit(top, name)), None)
    head_name = "HEAD"
    if wanted and ".." in wanted:
        left, right = re.split(r"\.{2,3}", wanted, maxsplit=1)
        base_name, head_name = left or "HEAD", right or "HEAD"
    elif wanted:
        head_name = wanted
    if base_name is None:
        raise Usage(f"There is no branch `{default}` to compare with. Say what to compare: `nonslop prove <base>..<head>`.")
    # A branch that exists only on the remote is meant when no local one has the name.
    base_name, head_name = (f"origin/{name}" if _commit(top, name) is None and _commit(top, f"origin/{name}") else name
                            for name in (base_name, head_name))
    for name in (base_name, head_name):
        if _commit(top, name) is None:
            raise Usage(f"`{name}` is not a branch, tag or commit here. Give a range such as `main..my-branch`, a pull request "
                        "number, or nothing to review the current branch.")
    return base_name, head_name


def _local(cwd: Path, wanted: str | None, dirty: bool) -> Target:
    top = nonslop_config.worktree_root(cwd)
    if top is None:
        raise Usage(f"{cwd} is not in a git repository. Go to a project, or give the address of a pull request.")
    if _commit(top, "HEAD") is None:
        raise Fatal("This repository has no commits yet, so there is nothing to compare with.")
    base_name, head_name = _ends(top, wanted)
    if dirty and head_name != "HEAD":
        raise Usage("--dirty adds the uncommitted changes of the current branch, so the range must end at HEAD.")
    head = _commit(top, head_name) or ""
    base = _merge_base(top, _commit(top, base_name) or "", head, (base_name, head_name))
    code, branch = nonslop_config.git_out(["symbolic-ref", "--short", "-q", "HEAD"], top)
    shown = branch if head_name == "HEAD" and code == 0 and branch else head_name
    target = Target(top, nonslop_config.main_root(top).name, f"{shown} against {base_name}", base, head)
    # Commit messages say what the author meant, as a pull request's text does.
    messages = git(["log", "--no-merges", "--format=%B", "-n", "30", f"{base}..{head}"], top).strip()
    target.title, _, target.body = messages.partition("\n")
    changed = git(["status", "--porcelain", "--untracked-files=normal"], top).strip()
    if dirty:
        target.head, secret = _with_uncommitted(top)
        target.label += " with uncommitted changes"
        if secret:
            target.notes.append(f"Left out because their names look like secrets: {', '.join(secret[:10])}")
    elif base == head:
        hint = ("Its uncommitted changes were not looked at: add --dirty to review them." if changed and head_name == "HEAD"
                else "Give a range to review other commits, for example `HEAD~1..HEAD`.")
        raise Fatal(f"Nothing to review: {shown} has no commits that {base_name} does not have. {hint}")
    elif changed and head_name == "HEAD":
        target.notes.append("Uncommitted changes are not part of this review. Add --dirty to include them.")
    return target


def find(cwd: Path, wanted: str | None, dirty: bool) -> Target:
    """`wanted`: nothing (the current branch), a branch, base..head, a pull request's number or address."""
    pull = re.fullmatch(r"(?:([\w.-]+)/([\w.-]+)#|#?)(\d{1,7})", wanted or "")
    address = PULL_URL.fullmatch(wanted or "")
    if (pull or address) and dirty:
        raise Usage("--dirty reviews the uncommitted changes in this directory, and does not go with a pull request.")
    if address:
        return _pull(address[1].removeprefix("www."), address[2], address[3], int(address[4]))
    if not pull:
        return _local(cwd, wanted, dirty)
    if pull[1]:
        return _pull("github.com", pull[1], pull[2], int(pull[3]))
    if nonslop_config.worktree_root(cwd) is None:
        raise Usage("This is not a git repository, so the number does not say which pull request is meant. Give its full "
                    "address, https://github.com/<owner>/<repository>/pull/<number>.")
    return _pull(*_origin(cwd), int(pull[3]))


# ---- files and diff ----

def export(target: Target, tree: str, into: Path) -> list[str]:
    """Writes the files of `tree` to `into`. Links that lead out of it are left out and returned."""
    into.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="nonslop-index-") as folder:
        env = {"GIT_INDEX_FILE": str(Path(folder) / "index")}
        git(["read-tree", tree], target.repo, env=env)
        # Not `git archive`: that one leaves out what .gitattributes marks export-ignore, often the tests.
        git(["--work-tree", str(into), "checkout-index", "-a", "-f", f"--prefix={into}/"], target.repo, env=env, timeout=1800)
    root, removed = os.path.realpath(into), []
    for folder, folders, files in os.walk(into):
        for name in [*folders, *files]:
            path = Path(folder) / name
            if path.is_symlink() and not Path(os.path.realpath(path)).is_relative_to(root):
                path.unlink()
                removed.append(str(path.relative_to(into)))
    return removed


def _numbered(patch: str) -> str:
    """The diff with each line's number in the new version in front, which is how findings name lines."""
    out, number = [], 0
    for line in patch.split("\n"):
        if start := re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", line):
            number = int(start[1])
            out.append(line)
        elif number and line[:1] in ("+", " "):
            out.append(f"{number:>6} {line}")
            number += 1
        elif number and line[:1] == "-":
            out.append(f"       {line}")
        elif line.startswith(("Binary", "\\")):
            out.append(line)
    return "\n".join(out)


def changes(target: Target) -> list[FileChange]:
    """Every changed file with its numbered diff."""
    options = ["--no-ext-diff", "--no-textconv", "--no-color", "--submodule=short", "-M", "--src-prefix=a/", "--dst-prefix=b/"]
    ends = [target.base, target.head]
    where = git(["rev-parse", "--absolute-git-dir"], target.repo).strip()
    with tempfile.TemporaryDirectory(prefix="nonslop-diff-") as empty:
        # Away from the project's files and index: its .gitattributes could declare any code binary and so hide it.
        def diff(*how: str) -> str:
            return git([f"--git-dir={where}", f"--work-tree={empty}", "diff", *options, *how, *ends], Path(empty),
                       env={"GIT_INDEX_FILE": str(Path(empty) / "none")}, why="cannot compare the two versions")
        names, counts = diff("--name-status", "-z").split("\0"), diff("--numstat", "-z").split("\0")
        patch = diff("-U5")
    patches = re.split(r"^diff --git .*\n", patch, flags=re.MULTILINE)[1:]
    found, at, count_at, patch_at = [], 0, 0, 0
    while at < len(names) - 1:
        status = names[at][0]
        renamed = status in "RC"
        old, new = names[at + 1], names[at + 2 if renamed else at + 1]
        at += 3 if renamed else 2
        added, removed = counts[count_at].split("\t")[:2]
        count_at += 3 if renamed else 1
        sections = 2 if status == "T" else 1  # a file that became a link, say: shown as removed and added
        text = "".join(patches[patch_at:patch_at + sections])
        patch_at += sections
        found.append(FileChange(new, status, old, int(added) if added != "-" else 0, int(removed) if removed != "-" else 0,
                                _numbered(text), added == "-" or bool(GENERATED.search(new))))
    return found
