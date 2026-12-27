"""The merge queue: tests waiting changes together on one combined commit. When the group fails, halving it finds
the change that breaks it; that one is set aside and the others go on.

Everything happens in git objects and in worktrees of its own: no checkout anybody works in is touched before
land(), and land() runs only on the owner's word. The main branch moves only forwards, to a commit whose exact
files were tested on top of the main branch as it was at that moment.
"""

from __future__ import annotations

import contextlib
import os
import shlex
import shutil
import sys
import time
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path

import gates
import nonslop_config
import passes
import slices
from nonslop_config import default_branch, git_out, main_root, read_json, state_dir, write_json

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

LOG_AGE_S = 14 * 86400


class QueueError(Exception):
    pass


@dataclass
class Change:
    name: str  # a branch, or #12
    sha: str   # the commit that was added: later ones were not approved with it
    title: str = ""
    pr: int = 0
    branch: str = ""  # where a pull request comes from
    added: float = 0
    aside: str = ""  # why it was set aside, or ""
    log: str = ""


@dataclass
class Outcome:
    ok: bool
    why: str = ""
    log: str = ""


@dataclass
class Run:
    base: str
    base_sha: str
    ready: list[Change] = field(default_factory=list)
    aside: list[Change] = field(default_factory=list)
    already: list[Change] = field(default_factory=list)  # in the main branch before the run
    commit: str = ""
    branch: str = ""
    tests: int = 0  # how many combinations were tested
    seconds: float = 0
    trouble: str = ""  # what stopped the run without any change being to blame
    landed: bool = False
    moved: bool = False  # the main branch did, after the changes were tested on it


def keep(folder: Path) -> None:
    """Makes the queue's folder, invisible to git where the project does not ignore its scratch folder."""
    folder.mkdir(parents=True, exist_ok=True)
    note = folder / ".gitignore"
    if not note.exists():
        note.write_text("*\n", encoding="utf-8")


class Repo:
    """One repository, its main branch and the files the queue keeps. With an `origin`, the main branch is origin's."""

    def __init__(self, cwd: Path, config: dict, base: str = "") -> None:
        root = main_root(cwd)
        if root is None:
            raise QueueError("this is not a git repository")
        self.root, self.config = root, config
        self.origin = git_out(["remote", "get-url", "origin"], root)[0] == 0
        self.base = base or self._default()
        self.folder = state_dir(config, root) / "queue"
        self.changes = self.folder / "changes.json"

    def _default(self) -> str:
        if self.origin:
            return default_branch(self.root)
        for name in ("main", "master"):
            if self.commit_of(f"refs/heads/{name}"):
                return name
        raise QueueError("no main branch found: name it with --base")

    def git(self, *args: str, timeout: float = 120) -> str:
        code, out = git_out(list(args), self.root, timeout)
        if code != 0:
            raise QueueError(f"`git {' '.join(args[:2])}` failed in {self.root}")
        return out

    def commit_of(self, name: str) -> str:
        return git_out(["rev-parse", "--verify", "-q", f"{name}^{{commit}}"], self.root)[1]

    def branch_head(self, name: str) -> str:
        """The branch as it is here, else as it was last fetched, or ""."""
        return self.commit_of(f"refs/heads/{name}") or self.commit_of(f"refs/remotes/origin/{name}")

    def base_sha(self, fetch: bool) -> str:
        if self.origin and fetch and git_out(["fetch", "-q", "origin", self.base], self.root, 120)[0] != 0:
            raise QueueError(f"cannot fetch `{self.base}` from origin")
        name = f"refs/remotes/origin/{self.base}" if self.origin else f"refs/heads/{self.base}"
        if sha := self.commit_of(name):
            return sha
        raise QueueError(f"there is no branch `{self.base}`" + (" on origin" if self.origin else ""))

    def contains(self, sha: str, ancestor: str) -> bool:
        return git_out(["merge-base", "--is-ancestor", ancestor, sha], self.root)[0] == 0

    def base_config(self, sha: str) -> dict:
        """The main branch's own settings: a change must not decide what it is tested with."""
        code, text = git_out(["show", f"{sha}:.nonslop.toml"], self.root)
        if code != 0:
            return self.config
        try:
            return nonslop_config.apply_profile(tomllib.loads(text))
        except (tomllib.TOMLDecodeError, nonslop_config.ConfigError) as error:
            raise QueueError(f"{self.base}:.nonslop.toml: {error}") from None

    # ------------------------------------------------------------ the list

    def waiting(self) -> list[Change]:
        known = Change.__dataclass_fields__
        return [Change(**{key: value for key, value in item.items() if key in known})
                for item in read_json(self.changes).get("changes", [])]

    @contextlib.contextmanager
    def editing(self) -> Iterator[list[Change]]:
        keep(self.folder)
        with slices.locked(self.changes):
            found = self.waiting()
            yield found
            write_json(self.changes, {"changes": [asdict(change) for change in found]})

    def add(self, change: Change) -> str:
        """Files a change, in its old place when it is there already. Raises when it cannot be queued."""
        base = self.base_sha(fetch=False)
        if self.contains(base, change.sha):
            raise QueueError(f"{change.name} has nothing that {self.base} does not have already")
        if git_out(["merge-base", base, change.sha], self.root)[0] != 0:
            raise QueueError(f"{change.name} shares no history with {self.base}")
        if problems := self.unproven(change, self.base_config(base)):
            raise QueueError(f"{change.name} is not ready: {'; '.join(problems)}")
        change.added = time.time()
        with self.editing() as changes:
            for place, old in enumerate(changes):
                if old.name == change.name:
                    changes[place] = change
                    return "added again" if old.sha != change.sha or old.aside else "was already there"
            changes.append(change)
        return "added"

    def unproven(self, change: Change, config: dict) -> list[str]:
        """What a slice still lacks by [merge].require. Its CI is not asked: the queue tests it itself."""
        merge = config.get("merge", {})
        record = slices.load(config, self.root, change.branch or change.name)
        if merge.get("guard") is False or not record.get("branch"):
            return []
        return slices.merge_blockers(record, change.sha, merge.get("require", ["verify", "review", "ci"]))

    @contextlib.contextmanager
    def running(self) -> Iterator[None]:
        """One run at a time. The system frees the lock of a run that was killed."""
        keep(self.folder)
        with (self.folder / "run.lock").open("w") as handle:
            if fcntl:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise QueueError("another `nonslop queue run` is at work in this repository") from None
                for left in (self.folder / "trees").glob("*"):
                    self.drop_tree(left)
            for log in (self.folder / "logs").glob("*"):
                if time.time() - log.stat().st_mtime > LOG_AGE_S:
                    shutil.rmtree(log, ignore_errors=True)
            yield

    def checkout_of(self, branch: str) -> Path | None:
        """The worktree that has the branch checked out."""
        for entry in git_out(["worktree", "list", "--porcelain"], self.root)[1].split("\n\n"):
            lines = entry.splitlines()
            if f"branch refs/heads/{branch}" in lines:
                return Path(lines[0].removeprefix("worktree "))
        return None

    def drop_tree(self, tree: Path) -> None:
        git_out(["worktree", "remove", "--force", str(tree)], self.root, 120)


class Combiner:
    """Builds and tests combinations of changes on one commit of the main branch."""

    def __init__(self, repo: Repo, base_sha: str, check: Callable[[str], Outcome], squash: bool,
                 say: Callable[[str], None]) -> None:
        self.repo, self.base_sha, self.check, self.squash, self.say = repo, base_sha, check, squash, say
        self.known: dict[str, Outcome] = {}  # by the files of a combination
        self.tested = 0
        self.base_fails: Outcome | None = None

    def merge(self, onto: str, change: Change) -> tuple[str, list[str]]:
        """(the commit with `change` on top, or "" and the files in conflict)."""
        code, out = git_out(["merge-tree", "--write-tree", "--name-only", "--no-messages", onto, change.sha],
                            self.repo.root, 120)
        lines = out.splitlines()
        if code == 1 and lines:
            return "", lines[1:]
        if code != 0 or not lines:
            raise QueueError("`git merge-tree --write-tree` failed: the queue needs git 2.38 or newer")
        if self.squash:
            message, parents = f"{change.title} ({change.name})" if change.title else change.name, ["-p", onto]
        else:
            message = f"Merge {change.name}" + (f": {change.title}" if change.title else "")
            parents = ["-p", onto, "-p", change.sha]
        code, commit = git_out(["commit-tree", lines[0], *parents, "-m", message], self.repo.root)
        if code != 0:
            raise QueueError("git cannot make a commit: set `git config user.name` and `git config user.email`")
        return commit, []

    def build(self, changes: list[Change]) -> tuple[str, Change | None, list[str]]:
        """(the combined commit, or "" with the first change that conflicts and the files)."""
        commit = self.base_sha
        for change in changes:
            commit, files = self.merge(commit, change)
            if not commit:
                return "", change, files
        return commit, None, []

    def passes(self, commit: str, what: str) -> Outcome:
        tree = self.repo.git("rev-parse", f"{commit}^{{tree}}")
        if tree not in self.known:
            self.say(f"testing {what}")
            started = time.monotonic()
            self.known[tree] = self.check(commit)
            self.tested += 1
            self.say(f"  {'passed' if self.known[tree].ok else 'failed'} in {time.monotonic() - started:.0f} s")
        return self.known[tree]

    def settle(self, good: list[Change], group: list[Change], clashing: list[Change]) -> list[Change]:
        """`good`, which passes together, with every change of `group` that passes with it. Changes in conflict
        with an earlier one go to `clashing`, since that one may yet be set aside."""
        if self.base_fails:
            return good
        while True:
            commit, clash, _ = self.build(good + group)
            if clash is None:
                break
            clashing.append(clash)
            group = [change for change in group if change is not clash]
        if not group:
            return good
        outcome = self.passes(commit, ", ".join(change.name for change in group)
                              + (f" on top of {len(good)} that passed" if good else ""))
        if outcome.ok:
            return good + group
        if not good:
            base = self.passes(self.base_sha, f"{self.repo.base} alone, to see whether it is to blame")
            if not base.ok:
                self.base_fails = base
                return good
        if len(group) == 1:
            others = f" when it is added to {', '.join(change.name for change in good)}" if good else ""
            group[0].aside, group[0].log = f"the checks fail{others}: {outcome.why}", outcome.log
            return good
        middle = len(group) // 2
        good = self.settle(good, group[:middle], clashing)
        return self.settle(good, group[middle:], clashing)

    def sort(self, changes: list[Change]) -> list[Change]:
        """The changes that pass together. The others get `aside`, unless the main branch itself fails."""
        group = []
        for change in changes:
            commit, files = self.merge(self.base_sha, change)
            if commit:
                group.append(change)
            else:
                change.aside = f"conflicts with {self.repo.base} in {_some(files)}: merge {self.repo.base} into it"
        clashing: list[Change] = []
        good = self.settle([], group, clashing)
        for change in clashing:
            _, clash, files = self.build([*good, change])
            if clash is None:
                good = self.settle(good, [change], [])
            elif not self.base_fails:
                change.aside = f"conflicts in {_some(files)} with {self._with(good, change)}"
        return good

    def _with(self, good: list[Change], change: Change) -> str:
        pairs = [other.name for other in good if self.build([other, change])[1] is not None]
        return ", ".join(pairs or [other.name for other in good])


def _some(names: list[str]) -> str:
    return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if names[3:] else "")


def local_check(repo: Repo, config: dict, command: str) -> tuple[Callable[[str], Outcome], str]:
    """(tests one commit in a fresh worktree, what it runs). The gates run whole here whatever [queue] says: this is
    the last look before the main branch."""
    config = {**config, "queue": {}}
    if command:  # as typed, so with a shell, which the project's own commands do without
        config = {**config, "commands": {"check": f"sh -c {shlex.quote(command)}"}, "done": {"run": ["check"]}, "verify": {}}
    verify = config.get("verify", {})
    names = verify.get("run") or config.get("done", {}).get("run", [])
    if not names:
        raise QueueError("nothing to test with: give a command, as in `nonslop queue run --cmd \"make test\"`, or name "
                         f"your checks in [verify].run of .nonslop.toml on {repo.base}")
    logs = repo.folder / "logs" / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"

    def check(commit: str) -> Outcome:
        tree, folder = repo.folder / "trees" / f"{commit[:12]}-{os.getpid()}", logs / commit[:12]
        folder.mkdir(parents=True, exist_ok=True)
        repo.git("worktree", "add", "--detach", str(tree), commit, timeout=600)
        try:
            with contextlib.redirect_stdout(sys.stderr):  # stdout is for the answer
                failures = gates.run_gates(config, tree, folder, names, setup=verify.get("setup"))
        finally:
            repo.drop_tree(tree)
        if not failures:
            return Outcome(True)
        (folder / "failure.txt").write_text("\n".join(failures) + "\n", encoding="utf-8")
        why = failures[0].splitlines()[0]
        if command:  # as it was typed, without the shell around it
            why = why.replace(config["commands"]["check"], command)
        return Outcome(False, why, str(folder))

    return check, command or ", ".join(str(config.get("commands", {}).get(name, name)) for name in names)


def screen(repo: Repo, changes: list[Change], base_sha: str, config: dict) -> tuple[list[Change], list[Change]]:
    """(changes to test, changes that are in the main branch already). Sets aside what is not what was added."""
    todo, there = [], []
    for change in changes:
        now = "" if change.pr else repo.branch_head(change.name)
        if repo.contains(base_sha, change.sha):
            there.append(change)
        elif change.aside:
            pass  # by an earlier run, until it is added again, or by hubq.refresh() just now
        elif now and now != change.sha:
            change.aside = f"it has new commits since it was added: `nonslop queue add {change.name}` takes them"
        elif problems := repo.unproven(change, config):
            change.aside = f"not ready: {'; '.join(problems)}"
        else:
            todo.append(change)
    return todo, there


def prepare(repo: Repo, changes: list[Change], config: dict, combiner: Combiner, prefix: str) -> Run:
    """Finds which of `changes` pass together and leaves the result on a local branch."""
    base_sha, started = combiner.base_sha, time.monotonic()
    run = Run(repo.base, base_sha, branch=f"{prefix}{repo.base}")
    if git_out(["check-ref-format", "--branch", run.branch], repo.root)[0] != 0:
        raise QueueError(f"[queue].branch_prefix gives `{run.branch}`, which cannot be the queue's branch")
    if where := repo.checkout_of(run.branch):
        raise QueueError(f"`{run.branch}` is the queue's own branch, and it is checked out in {where}: switch that to another")
    todo, run.already = screen(repo, changes, base_sha, config)
    run.ready = combiner.sort(todo)
    if combiner.base_fails:
        run.trouble = f"{repo.base} itself fails the checks, so no change was blamed: {combiner.base_fails.why}" + (
            f"\n  log: {combiner.base_fails.log}" if combiner.base_fails.log else "")
        run.ready = []
    run.aside = [change for change in changes if change.aside]
    run.tests, run.seconds = combiner.tested, time.monotonic() - started
    if run.ready:
        run.commit = combiner.build(run.ready)[0]
        repo.git("update-ref", "-m", "nonslop queue", f"refs/heads/{run.branch}", run.commit)
    results = {(change.name, change.sha): change for change in changes}
    with repo.editing() as listed:  # one that was added again meanwhile keeps its new entry
        listed[:] = [results.get((change.name, change.sha), change) for change in listed]
    drop(repo, run.already)
    return run


def drop(repo: Repo, gone: list[Change]) -> None:
    names = {(change.name, change.sha) for change in gone}
    with repo.editing() as listed:
        listed[:] = [change for change in listed if (change.name, change.sha) not in names]


def push(repo: Repo, commit: str, branch: str) -> str:
    """Pushes without force: "" when done, else why not."""
    code, out = passes.git(["push", "--porcelain", "origin", f"{commit}:refs/heads/{branch}"], repo.root)
    if code == 0:
        return ""
    reason = next((line for line in out.decode(errors="replace").splitlines() if line.startswith("!")), "")
    return "origin refused the push" + (f": {reason.split(chr(9))[-1]}" if reason else "")


def land(repo: Repo, run: Run) -> str:
    """Moves the main branch to the tested commit: "" when done, else why not. Never forces."""
    if repo.origin:
        # git refuses it when the branch has moved: the tested commit does not contain the new one.
        if why := push(repo, run.commit, repo.base):
            return why
        git_out(["fetch", "-q", "origin", repo.base], repo.root, 120)
    elif where := repo.checkout_of(repo.base):
        if git_out(["merge", "--ff-only", "-q", run.commit], where, 120)[0] != 0:
            return (f"{repo.base} is checked out in {where}, and files changed there are in the way. Commit them, or "
                    f"run `git merge --ff-only {run.branch}` there yourself")
    elif git_out(["update-ref", "-m", "nonslop queue", f"refs/heads/{repo.base}", run.commit, run.base_sha],
                 repo.root)[0] != 0:
        return f"{repo.base} moved meanwhile"
    run.landed = True
    drop(repo, run.ready)
    return ""
