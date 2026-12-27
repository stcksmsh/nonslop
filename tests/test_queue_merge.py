"""The merge queue: it finds the change that breaks a group, blames nobody for a broken main branch, and moves the
main branch only on the owner's word, only forwards and only to files that were tested. GitHub is a stand-in.
Run: python3 tests/test_queue_merge.py
"""
import json
import os
import subprocess
import sys
import types
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from harness import PLUGIN, run
from queuelab import CLEAN, KEY, KEY_NAME, check, commit, git, make_repo, totals, write

import ci_wait
import hubq
import mergeq
import queue_cli

PY = sys.executable
CLI = str(PLUGIN / "tools" / "queue" / "queue_cli.py")
NAMED = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
# Fails for a file `bad`, and for `left` and `right` together, which each pass alone.
CHECK = "test ! -e bad && ! { test -e left && test -e right; }"
FILES = {"base.txt": "1\n2\n3\n4\n5\n"}


def cli(repo: Path, *args: str, **env: str) -> subprocess.CompletedProcess:
    clean = {name: value for name, value in CLEAN.items() if name != "CLAUDECODE"}
    return subprocess.run([PY, CLI, *args], cwd=repo, capture_output=True, text=True, check=False,
                          env={**clean, **NAMED, KEY_NAME: KEY, **env})


def branch(repo: Path, name: str, files: dict[str, str], start: str = "main") -> str:
    git(repo, "checkout", "-q", "-b", name, start)
    sha = commit(repo, files, f"add {name}")
    git(repo, "checkout", "-q", "main")
    return sha


def make(work: Path, name: str, branches: dict[str, dict[str, str]], files: dict[str, str] | None = None) -> Path:
    repo = make_repo(work / name, {**FILES, **(files or {})})
    for one, its in branches.items():
        branch(repo, one, its)
    return repo


def queued(repo: Path) -> dict[str, str]:
    return {item["name"]: item["aside"] for item in json.loads(cli(repo, "list", "--json").stdout)}


def leftovers(repo: Path) -> list[str]:
    trees = git(repo, "worktree", "list", "--porcelain").count("worktree ")
    return [f"{trees} worktrees"] * (trees > 1) + [str(path) for path in repo.glob(".claude/tmp/queue/trees/*")]


def splitting(work: Path) -> None:
    names = [f"c{number}" for number in range(8)]
    repo = make(work, "split", {name: {f"{name}.txt": name} for name in names if name != "c5"} | {"c5": {"bad": ""}})
    before = git(repo, "rev-parse", "main")
    cli(repo, "add", *names)
    done = cli(repo, "run", "--cmd", CHECK, "--json")
    found = json.loads(done.stdout)
    check("in a group of eight, only the change that breaks it is set aside", done.returncode == 1
          and [one["name"] for one in found["aside"]] == ["c5"] and len(found["ready"]) == 7, done.stdout + done.stderr)
    check("with fewer runs than testing each one alone", found["tests"] < 8, found["tests"])
    why = found["aside"][0]["aside"]
    check("the reason names the command as it was typed, and a log is kept", f"`{CHECK}`" in why and "sh -c" not in why
          and Path(found["aside"][0]["log"]).is_dir(), found["aside"])
    tree = git(repo, "ls-tree", "--name-only", found["commit"]).split()
    check("the tested commit holds the seven and not the eighth", "bad" not in tree and all(f"{name}.txt" in tree for name in names
                                                                                            if name != "c5"), tree)
    check("without --merge the main branch has not moved", git(repo, "rev-parse", "main") == before)
    check("nothing is left behind", not leftovers(repo) and not git(repo, "status", "--porcelain"), leftovers(repo))
    again = json.loads(cli(repo, "run", "--cmd", CHECK, "--json").stdout)
    check("one set aside is not tested again until it is added again", again["tests"] == 1 and len(again["ready"]) == 7, again)

    repo = make(work, "pair", {"one": {"left": ""}, "two": {"x": ""}, "three": {"right": ""}})
    cli(repo, "add", "one", "two", "three")
    found = json.loads(cli(repo, "run", "--cmd", CHECK, "--json").stdout)
    check("of two that pass alone and fail together, the later one is set aside", [one["name"] for one in found["ready"]]
          == ["one", "two"] and "when it is added to one, two" in found["aside"][0]["aside"], found["aside"])

    repo = make(work, "clash", {"first": {"base.txt": "A\n2\n3\n4\n5\n"}, "second": {"base.txt": "B\n2\n3\n4\n5\n"},
                                "third": {"base.txt": "1\n2\n3\n4\nC\n"}})
    cli(repo, "add", "first", "second", "third")
    found = json.loads(cli(repo, "run", "--cmd", CHECK, "--json").stdout)
    check("of two in conflict the later one is set aside, with the file and the other one's name",
          [one["name"] for one in found["ready"]] == ["first", "third"]
          and found["aside"][0]["aside"] == "conflicts in base.txt with first", found["aside"])
    repo = make(work, "clash-bad", {"first": {"base.txt": "A\n2\n3\n4\n5\n", "bad": ""}, "second": {"base.txt": "B\n2\n3\n4\n5\n"}})
    cli(repo, "add", "first", "second")
    found = json.loads(cli(repo, "run", "--cmd", CHECK, "--json").stdout)
    check("a change in conflict with one that is itself set aside goes on", [one["name"] for one in found["ready"]] == ["second"]
          and [one["name"] for one in found["aside"]] == ["first"], found)

    repo = make(work, "broken", {"one": {"x": ""}, "two": {"y": ""}}, {"bad": ""})
    cli(repo, "add", "one", "two")
    done = cli(repo, "run", "--cmd", CHECK)
    check("when the main branch itself fails, nobody is blamed", done.returncode == 1 and "main itself fails the checks"
          in done.stdout and queued(repo) == {"one": "", "two": ""}, done.stdout)


def the_list(work: Path) -> None:
    repo = make(work, "list", {"one": {"x": ""}, "two": {"y": ""}})
    empty = cli(repo, "run", "--cmd", CHECK)
    check("an empty queue says how to fill it", empty.returncode == 0 and "queue add" in empty.stdout, empty.stdout)
    for words, said in ((("add", "nowhere"), "there is no branch `nowhere`"), (("add", "main"), "main branch"),
                        (("add", "-x"), "unrecognized"), (("remove", "one"), "was not in the queue")):
        done = cli(repo, *words)
        check(f"`{' '.join(words)}` is refused plainly", done.returncode != 0 and said in done.stdout + done.stderr
              and "Traceback" not in done.stderr, done.stdout + done.stderr)
    git(repo, "checkout", "-q", "one")
    write(repo, {"base.txt": "unsaved"})
    done = cli(repo, "add")
    check("without a name the branch of this checkout is added, with a word on unsaved changes",
          done.returncode == 0 and "one added" in done.stdout and "uncommitted changes" in done.stdout, done.stdout)
    git(repo, "checkout", "-q", "--", "base.txt")
    added = queued(repo)
    commit(repo, {"bad": ""}, "later")
    git(repo, "checkout", "-q", "main")
    done = cli(repo, "run", "--cmd", CHECK)
    check("a branch that got commits after it was added is set aside, untested", added == {"one": ""}
          and "new commits since it was added" in queued(repo)["one"] and "0 combination(s)" in done.stdout, done.stdout)
    git(repo, "merge", "-q", "--no-edit", "two")
    done = cli(repo, "add", "two")
    check("a branch that is merged already is not added", done.returncode == 1 and "does not have already" in done.stdout, done.stdout)
    done = cli(repo, "remove", "one")
    check("a change can be taken out", done.returncode == 0 and queued(repo) == {}, done.stdout)
    done = cli(Path("/"), "list")
    check("outside a repository it says so", done.returncode == 1 and "not a git repository" in done.stderr, done.stderr)
    (repo / ".claude/tmp/queue").mkdir(parents=True, exist_ok=True)
    with mergeq.Repo(repo, {}).running():
        done = cli(repo, "run", "--cmd", CHECK)
    check("a second run at the same time is refused", done.returncode == 1 and "is at work" in done.stderr, done.stderr)


def merging(work: Path) -> None:
    repo = make(work, "local", {"one": {"x": ""}, "two": {"bad": ""}, "three": {"y": ""}})
    before = git(repo, "rev-parse", "main")
    cli(repo, "add", "one", "two", "three")
    done = cli(repo, "run", "--cmd", CHECK, "--merge", CLAUDECODE="1")
    check("--merge is refused inside a Claude Code session, with the owner's command", done.returncode == 1
          and "only the owner merges" in done.stderr and "queue run --cmd" in done.stderr
          and git(repo, "rev-parse", "main") == before, done.stderr)
    write(repo, {"x": "in the way"})
    done = cli(repo, "run", "--cmd", CHECK, "--merge")
    check("a file of the owner's that is in the way is never overwritten", "in the way" in done.stdout
          and (repo / "x").read_text() == "in the way" and git(repo, "rev-parse", "main") == before, done.stdout)
    (repo / "x").unlink()
    done = cli(repo, "run", "--cmd", CHECK, "--merge")
    files = git(repo, "ls-files").split()
    check("--merge moves the main branch forwards to the changes that pass", "merged into main: one, three" in done.stdout
          and {"x", "y"} <= set(files) and "bad" not in files and not git(repo, "status", "--porcelain")
          and git(repo, "merge-base", "main", before) == before, done.stdout + done.stderr)
    check("and only the one set aside stays in the queue", list(queued(repo)) == ["two"], queued(repo))

    hub = work / "hub.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(hub)], check=True, env=CLEAN)
    repo = make(work, "origin", {"one": {"x": ""}, "two": {"y": ""}})
    git(repo, "remote", "add", "origin", str(hub))
    git(repo, "push", "-q", "origin", "main")
    git(repo, "fetch", "-q", "origin")
    before = git(hub, "rev-parse", "main")
    cli(repo, "add", "one")
    done = cli(repo, "run", "--cmd", CHECK)
    refs = git(hub, "for-each-ref", "--format=%(refname) %(objectname)")
    check("with an origin, a run without --merge pushes nothing at all", refs == f"refs/heads/main {before}"
          and "git push origin" in done.stdout, (refs, done.stdout))
    other = work / "other"
    git(work, "clone", "-q", str(hub), str(other))
    flag = work / "moved"
    # While the first combination is tested, somebody else pushes to the main branch.
    move = (f"{CHECK} && {{ test -e {flag} || {{ touch {flag}; cd {other} && git commit -q --allow-empty -m theirs "
            "&& git push -q origin main; }; }")
    done = cli(repo, "run", "--cmd", move, "--merge")
    log = git(hub, "log", "--format=%s", "main")
    check("when the main branch moves during the run, it is tested again on top and both are kept", "testing them again"
          in done.stderr and "merged into main on origin: one" in done.stdout and "theirs" in log and "Merge one" in log,
          (done.stdout, done.stderr, log))
    cli(repo, "add", "two")
    always = f"{CHECK} && cd {other} && git pull -q && git commit -q --allow-empty -m theirs && git push -q origin main"
    done = cli(repo, "run", "--cmd", always, "--merge")
    check("one that never stops moving ends the run with nothing merged", done.returncode == 1
          and "moved during each of 3 runs" in done.stdout and "Merge two" not in git(hub, "log", "--format=%s", "main"), done.stdout)
    hook = hub / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho no >&2\nexit 1\n")
    hook.chmod(0o755)
    done = cli(repo, "run", "--cmd", CHECK, "--merge")
    check("a push that origin refuses is reported, and nothing counts as merged", done.returncode == 1
          and "origin refused the push" in done.stdout and "two" in queued(repo), done.stdout)


def settings(work: Path) -> None:
    gate = "[commands]\ncheck = \"test ! -e bad\"\n[verify]\nrun = [\"check\"]\n"
    repo = make(work, "gates", {}, {".nonslop.toml": gate})
    branch(repo, "easy", {".nonslop.toml": gate.replace("test ! -e bad", "true"), "bad": ""})
    cli(repo, "add", "easy")
    done = cli(repo, "run")
    check("a change cannot loosen the checks it is tested with", done.returncode == 1 and queued(repo)["easy"], done.stdout)
    repo = make(work, "none", {"one": {"x": ""}})
    cli(repo, "add", "one")
    done = cli(repo, "run")
    check("without gates or --cmd it asks for one of them", done.returncode == 1 and "nothing to test with" in done.stderr, done.stderr)


class Hub:
    """Stands in for `gh api`: answers by path."""

    def __init__(self) -> None:
        self.answers: dict[str, object] = {}
        self.calls: list[str] = []

    def api(self, path: str) -> object:
        self.calls.append(path)
        found = self.answers[path.split("?")[0].removeprefix(f"{ci_wait.BASE}/")]
        found = found() if callable(found) else found
        return found if not isinstance(found, list) or "page=1" in path else []

    def pull(self, number: int, sha: str, **more: object) -> dict:
        self.answers[f"pulls/{number}"] = found = {
            "number": number, "state": "open", "title": f"Change {number}", "head": {"sha": sha, "ref": f"b{number}"},
            "base": {"ref": "main"}, **more}
        return found


def review(state: str, sha: str, who: str = "ann", role: str = "MEMBER") -> dict:
    return {"state": state, "commit_id": sha, "user": {"login": who}, "author_association": role}


def approvals(hub: Hub) -> None:
    ok, no = review("APPROVED", "S"), review("CHANGES_REQUESTED", "S", "bob")
    for what, reviews, want in (
            ("approved at its head", [ok], True), ("not reviewed", [], False), ("approved at an older commit", [review("APPROVED", "R")], False),
            ("with one asking for changes", [ok, no], False), ("asked for changes, then approved by the same", [
                no, review("APPROVED", "S", "bob")], True), ("approved, then dismissed", [ok, review("DISMISSED", "S")], False),
            ("approved, then commented on by the same", [ok, review("COMMENTED", "S")], True),
            ("approved by a stranger", [review("APPROVED", "S", "eve", "NONE")], False),
            ("approved by an earlier contributor", [review("APPROVED", "S", "eve", "CONTRIBUTOR")], False)):
        hub.answers["pulls/1/reviews"] = reviews
        check(f"a pull request {what} {'counts' if want else 'does not count'} as approved", hubq.approved(1, "S") is want)


def refused(call: Callable[[], object], error: type[Exception] = mergeq.QueueError) -> str:
    try:
        call()
    except error as found:
        return str(found)
    return ""


def pulls(hub: Hub, repo: mergeq.Repo, sha: str) -> None:
    hub.pull(1, sha)
    found = hubq.change_of(repo, 1)
    check("a pull request is taken with its head commit", (found.name, found.sha, found.title) == ("#1", sha, "Change 1"), found)
    for what, more in {"a draft": {"draft": True}, "closed": {"state": "closed"}, "merged": {"state": "closed", "merged": True},
                       "goes into next": {"base": {"ref": "next"}}}.items():
        hub.pull(2, sha, **more)
        why = refused(lambda: hubq.change_of(repo, 2))
        check(f"a pull request that is not to be merged ({what}) is refused", what in why, why)

    def changed(**more: object) -> tuple[list, str]:
        change = mergeq.Change("#1", sha, pr=1)
        hub.pull(1, **{"sha": sha, **more})
        return hubq.refresh([change]), change.aside
    check("one that is as it was added goes on", changed() == ([], ""))
    check("one with new commits is set aside", "new commits" in changed(sha="0" * 40)[1])
    check("one closed meanwhile is set aside", "closed" in changed(state="closed")[1])
    check("one merged meanwhile is dropped", len(changed(state="closed", merged=True)[0]) == 1)


def in_ci(hub: Hub, repo: mergeq.Repo, origin: Path, sha: str) -> None:
    clock = [0.0]

    def nap(seconds: float) -> None:
        clock[0] += seconds

    def done(name: str, end: str | None) -> dict:
        return {"name": name, "status": "completed" if end else "in_progress", "conclusion": end, "html_url": "u",
                "started_at": "2026-01-01T00:00:00Z"}

    def wait(*steps: list[dict]) -> mergeq.Outcome:
        clock[0], left = 0.0, list(steps)
        hub.answers[f"commits/{sha}/check-runs"] = lambda: {"check_runs": left.pop(0) if len(left) > 1 else left[0]}
        hub.answers[f"commits/{sha}/status"] = {"statuses": []}
        with mock.patch.multiple(hubq, clock=lambda: clock[0], sleep=nap):
            return hubq.ci_check(repo, "nonslop/queue/", 3600, 20, lambda _: None)(sha)

    good, bad, busy = done("check", "success"), done("check", "failure"), done("check", None)
    check("CI that passes counts", wait([], [busy], [good]).ok)
    found = wait([busy], [bad])
    check("CI that fails names the check", not found.ok and "`check`" in found.why, found)
    check("a second workflow that starts late is waited for", not wait([good], [good, done("late", None)], [good, done("late", "failure")]).ok)
    why = refused(lambda: wait([]))
    check("no CI at all is never a pass, and says what is missing", "no CI check started" in why and "nonslop/queue/**" in why, why)
    why = refused(lambda: wait([busy]))
    check("CI that never ends stops the run, blaming nobody", "did not finish within 3600 s" in why, why)
    why = refused(lambda: wait([done("check", "skipped")]))
    check("CI that skips everything is not a pass", "skipped every check" in why, why)
    check("the branches made for CI are gone", git(origin, "for-each-ref", "--format=%(refname)") == "refs/heads/main")


def squashing(repo: mergeq.Repo, origin: Path, shas: list[str]) -> None:
    """Merging pull requests one by one, with GitHub's own squash played by git."""
    sent = []
    real = subprocess.run

    def gh(words: list[str], **how: object) -> object:
        if words[0] != "gh":
            return real(words, **how)
        number, body = int(words[4].split("/")[-2]), json.loads(how["input"])
        sent.append((number, body))
        if number in fails:
            return types.SimpleNamespace(returncode=1, stdout="", stderr="gh: Head branch was modified (HTTP 409)")
        extra = ["other"] if number in races else []
        clone = repo.root.parent / f"github-{len(sent)}-{len(races)}"
        git(repo.root.parent, "clone", "-q", str(origin), str(clone))
        git(clone, "fetch", "-q", str(repo.root), body["sha"])
        git(clone, "merge", "-q", "--squash", "FETCH_HEAD")
        for name in extra:
            write(clone, {name: "x"})
            git(clone, "add", name)
        git(clone, "commit", "-q", "-m", f"squash {number}")
        git(clone, "push", "-q", "origin", "main")
        return types.SimpleNamespace(returncode=0, stdout="{}", stderr="")

    def go(numbers: list[int]) -> tuple[mergeq.Run, str]:
        base = repo.base_sha(fetch=True)
        run_ = mergeq.Run("main", base, [mergeq.Change(f"#{number}", shas[number], pr=number) for number in numbers])
        combiner = mergeq.Combiner(repo, base, lambda _: mergeq.Outcome(True), True, lambda _: None)
        with mock.patch.object(subprocess, "run", gh):
            return run_, hubq.merge(repo, run_, combiner)

    fails, races = set(), set()
    run_, why = go([0, 1])
    check("squash asks GitHub to merge each one at exactly the tested commit", run_.landed and not why and sent == [
        (number, {"sha": shas[number], "merge_method": "squash"}) for number in (0, 1)], (why, sent))
    fails = {3}
    run_, why = go([2, 3])
    check("one that GitHub refuses stops the rest, and says what was merged", not run_.landed and "did not merge #3" in why
          and "Merged before it: #2" in why, why)
    races = {4}
    run_, why = go([4, 5])
    check("another merge in between is noticed, and the rest is not merged", not run_.landed
          and "does not hold the tested files after merging #4" in why and sent[-1][0] == 4, why)


def github(work: Path) -> None:
    root = make(work, "github", {f"b{number}": {f"f{number}": ""} for number in range(6)})
    origin = work / "github.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, env=CLEAN)
    git(root, "remote", "add", "origin", str(origin))
    git(root, "push", "-q", "origin", "main")
    git(root, "fetch", "-q", "origin")
    repo, hub = mergeq.Repo(root, {}, "main"), Hub()
    shas = [git(root, "rev-parse", f"b{number}") for number in range(6)]
    os.environ.update(NAMED)
    with mock.patch.object(hubq, "api", hub.api), mock.patch.object(ci_wait, "api", hub.api):
        approvals(hub)
        pulls(hub, repo, shas[0])
        in_ci(hub, repo, origin, shas[0])
        hub.answers["pulls"] = [hub.pull(7, shas[0]), hub.pull(8, shas[1]), hub.pull(9, shas[2], draft=True)]
        hub.answers |= {"pulls/7/reviews": [review("APPROVED", shas[0])], "pulls/8/reviews": []}
        check("--github takes the approved ones that are no drafts", hubq.approved_pulls(repo) == [7], hubq.approved_pulls(repo))
    squashing(repo, origin, shas)


def never_forced() -> None:
    forced = [(path.name, line) for path in Path(queue_cli.__file__).parent.glob("*.py")
              for line in path.read_text(encoding="utf-8").splitlines()
              if '"push"' in line and ("--force" in line or '"-f"' in line or '"+' in line)]
    check("no push in this tool is forced", not forced, forced)


def body(work: Path) -> None:
    splitting(work)
    the_list(work)
    merging(work)
    settings(work)
    github(work)
    never_forced()


if __name__ == "__main__":
    sys.exit(run("queue-merge-", body, totals))
