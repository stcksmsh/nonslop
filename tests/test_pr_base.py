"""A slice whose pull request targets another branch than the default one is compared with that branch,
by verify, the merge guard, the stop checks and status, while the rules still come from the default
branch. Run: python3 tests/test_pr_base.py"""
import contextlib
import importlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
import slices

BIN = PLUGIN / "cli" / "nonslop"
PY = sys.executable
BASE = "claude/av-main"
# A doc that covers other/, which the base changes without updating it: verify's docs check must not see that.
ROW = "> **Covers:** {} **Read when:** {}\n"
DOCS = {"other/seed.txt": "seed\n",
        "docs/INDEX.md": "# Index\n\n" + ROW.format("the docs.", "looking.") + "\n| Doc | Covers | Read when | Code |\n"
                         "|---|---|---|---|\n| [Index](INDEX.md) | the docs. | looking. | - |\n"
                         "| [Other](other.md) | other files. | changing them. | `other/*` |\n",
        "docs/other.md": "# Other\n\n" + ROW.format("other files.", "changing them.")}
passed = failed = 0

# The gate fails on a source that says BROKEN, so a test can tell whether it still ran.
GATE = "import pathlib,sys; sys.exit('BROKEN' in pathlib.Path('src/app.py').read_text())"
CONFIG = f"[slice]\nmax_in_flight = 9\n[commands]\ntest = '''{PY} -c \"{GATE}\"'''\n[verify]\nrun = ['test']\n"
LOOSE = "[slop]\ndisable = ['*']\n[verify]\nrun = []\n[commits]\ncheck = false\n[merge]\nrequire = []\nguard = false\n"

# gh over REST: what GitHub would say about the bare origin and the pull requests in pulls.json.
FAKE_GH = """\
import json, re, subprocess, sys
from pathlib import Path
from unittest import mock
ORIGIN, PULLS = %r, Path(%r)
path = sys.argv[2].removeprefix("repos/{owner}/{repo}").lstrip("/")
def git(*args):
    return subprocess.run(["git", "-C", ORIGIN, *args], check=True, capture_output=True, text=True).stdout.strip()
if path.startswith("pulls?head="):
    # the base branch has an open pull request of its own into main
    branch = path.split(":", 1)[1].split("&")[0]
    print(json.dumps([{"number": 9, "head": {"ref": branch, "sha": git("rev-parse", "refs/heads/" + branch)},
                       "base": {"ref": "main"}, "state": "open", "merged_at": None}] if branch == %r else []))
elif (hit := re.fullmatch(r"git/ref/heads/(.+)", path)):
    print(json.dumps({"object": {"sha": git("rev-parse", "refs/heads/" + hit[1])}}))
elif (hit := re.fullmatch(r"pulls/(\\d+)", path)):
    head, into = json.loads(PULLS.read_text())[hit[1]]
    answer = {"number": int(hit[1]), "head": {"ref": head, "sha": git("rev-parse", head)}, "state": "open",
              "merged_at": None}
    if into:
        answer["base"] = {"ref": into}
    print(json.dumps(answer))
elif not path:
    print(json.dumps({"default_branch": "main"}))
elif (hit := re.fullmatch(r"compare/(.+)\\.\\.\\.(\\w+)", path)):
    print(json.dumps({"behind_by": int(git("rev-list", "--count", f"{hit[2]}..{hit[1]}"))}))
elif "/check-runs?" in path:
    runs = [{"name": "ci", "status": "completed", "conclusion": "success"}]
    print(json.dumps({"total_count": 1, "check_runs": runs}))
elif "/status?" in path:
    print(json.dumps({"state": "success", "statuses": []}))
else:
    sys.exit(1)
"""

# As in test_verify_trust: verify waits on this host's machine gate, which these tests do not judge.
OPEN_GATE = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); import gate; gate.evaluate = lambda path: 0; "
             "sys.argv = sys.argv[2:]; runpy.run_path(sys.argv[0], run_name='__main__')")


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{detail}")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def commit(cwd: Path, subject: str, files: dict) -> None:
    for path, text in files.items():
        if text is None:
            git(cwd, "rm", "-q", path)
            continue
        (cwd / path).parent.mkdir(parents=True, exist_ok=True)
        (cwd / path).write_text(text, encoding="utf-8")
        git(cwd, "add", path)
    git(cwd, "commit", "-qm", subject, "-m", "The test needs this change.")


class Project:
    """A clone of a bare origin with a `main` that has moved since `claude/av-main` left it. The base
    holds what a slice must not be blamed for: a bad commit subject, a stale doc, a deleted test and a file no slice
    may touch. `loose` adds a .nonslop.toml on the base that switches every check off."""

    def __init__(self, work: Path, name: str, loose: bool = False):
        self.origin, self.repo, self.pulls = work / f"{name}.git", work / name, work / f"{name}.pulls.json"
        git(work, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(work, "clone", "-q", str(self.origin), str(self.repo))
        test = "def test_{}():\n    assert True\n"
        commit(self.repo, "Add the app", {".gitignore": ".claude/\n", ".nonslop.toml": CONFIG,
                                          "src/app.py": "def app():\n    return 1\n",
                                          "tests/test_old.py": test.format("old"),
                                          "tests/test_kept.py": test.format("kept"), **DOCS})
        git(self.repo, "push", "-q", "-u", "origin", "main")
        files = {"other/legacy.txt": "old\n", "tests/test_old.py": None}
        self.advance(BASE, "wip", {**files, ".nonslop.toml": LOOSE} if loose else files, start="origin/main")
        self.advance("main", "Add a note", {"NOTES.md": "note\n"})
        bin_dir = work / f"{name}-bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(f"#!{PY}\n" + FAKE_GH % (str(self.origin), str(self.pulls), BASE), encoding="utf-8")
        (bin_dir / "gh").chmod(0o755)
        self.env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}

    def advance(self, branch: str, subject: str, files: dict, start: str = "") -> None:
        """Commit on `branch` in a worktree of its own and push it."""
        tree = self.repo / ".claude" / "advance"
        git(self.repo, "fetch", "-q", "origin")
        git(self.repo, "worktree", "add", "-q", "--detach", str(tree), start or f"origin/{branch}")
        commit(tree, subject, files)
        git(tree, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        git(self.repo, "worktree", "remove", "--force", str(tree))

    def nonslop(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([PY, "-c", OPEN_GATE, str(PLUGIN / "scripts"), str(BIN), *args], cwd=self.repo,
                              capture_output=True, text=True, check=False, env=self.env)

    def new(self, slug: str, base: str) -> subprocess.CompletedProcess:
        brief = self.repo / ".claude" / "briefs" / f"{slug}.md"
        brief.parent.mkdir(parents=True, exist_ok=True)
        where = f", from origin/{base}" if base else ""
        brief.write_text(f"# {slug}\n\n## Task\nt\n\n## Branch\nclaude/{slug}{where}\n\n## Scope\nIn: src/\n\n"
                         f"## Done means\n1. src/app.py returns the new value when run with python3\n", encoding="utf-8")
        return self.nonslop("slice", "new", str(brief), "--force")

    def slice(self, slug: str, base: str, files: dict) -> tuple[Path, str]:
        result = self.new(slug, base)
        assert result.returncode == 0, result.stdout + result.stderr
        git(self.repo, "fetch", "-q", "origin")
        tree = self.repo / ".claude" / "worktrees" / slug
        git(self.repo, "worktree", "add", "-q", "--no-track", "-b", f"claude/{slug}", str(tree),
            f"origin/{base or 'main'}")
        commit(tree, f"Change the {slug} value", files)
        git(tree, "push", "-q", "-u", "origin", f"claude/{slug}")
        return tree, git(tree, "rev-parse", "HEAD")

    def pull(self, slug: str, into: str) -> None:
        self.pulls.write_text(json.dumps({"1": [f"claude/{slug}", into]}), encoding="utf-8")

    def review(self, slug: str, sha: str) -> None:
        result = self.nonslop("slice", "review", f"claude/{slug}", "clean", "--sha", sha)
        assert result.returncode == 0, result.stdout + result.stderr

    def merge(self, sha: str, before: str = "") -> str:
        """The guard's answer to merging pull request 1: "" when it lets it through."""
        command = f"{before}gh pr merge 1 --squash --match-head-commit {sha}"
        payload = {"cwd": str(self.repo), "session_id": "m", "tool_name": "Bash", "tool_input": {"command": command}}
        return subprocess.run([PY, str(PLUGIN / "scripts" / "guard.py")], input=json.dumps(payload), capture_output=True,
                              text=True, check=False, env=self.env).stdout.strip()


VALUE = {"src/app.py": "def app():\n    return 2\n"}


def base_slice(work: Path) -> None:
    project = Project(work, "based")
    tree, head = project.slice("based", BASE, VALUE)
    result = project.nonslop("slice", "verify", "claude/based")
    check("a slice holding its base but not main's tip verifies, blamed for nothing the base carries",
          result.returncode == 0, result.stdout + result.stderr)
    project.review("based", head)
    project.pull("based", BASE)
    out = project.merge(head)
    check("its merge into the base passes the guard", out == "", out)
    out = project.merge(head, "cd . && ")
    check("a cd before that merge is fine", out == "", out)
    out = project.merge(head, "gh pr edit 1 --base main && ")
    check("a command that could retarget it before the merge is refused", "command of its own" in out, out)
    project.pull("based", "main")
    out = project.merge(head)
    check("retargeted to main after verify, the merge is refused until verified again",
          f"verified against `{BASE}`, but this pull request targets `main`" in out, out)
    project.pull("based", "")
    out = project.merge(head)
    check("a pull request answer naming no base is refused", "names no base branch" in out, out)

    done_check = importlib.import_module("done_check")
    stray = done_check.check_scope({}, tree, "claude/based")
    check("the stop check's scope leaves what is on the base alone", stray is None, stray)
    lines = "\n".join(importlib.import_module("slice_cli").slice_lines({}, project.repo, False)[0])
    based = next(line for line in lines.splitlines() if "claude/based @" in line)
    check("status does not call it behind for main having moved", "behind" not in based,
          lines)
    slop_stop = importlib.import_module("slop_stop")

    def stop() -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
            code = slop_stop.check({"cwd": str(tree), "session_id": "", "agent_id": "b1"}, False, {}, project.repo, [])
        return code, out.getvalue()

    code, out = stop()
    check("the stop slop check does not blame the slice for the base's work", code == 0, (code, out))
    commit(tree, "Drop a test", {"tests/test_kept.py": None})
    code, out = stop()
    check("the stop slop check still blocks the slice's own finding, and only that",
          code == 2 and "test_kept.py" in out and "test_old.py" not in out, (code, out))

    # the hook runs in the tree it judges, which must not be able to stand in for a stdlib module
    for planted in ("raise SystemExit(0)\n", "X = 1\n"):
        (tree / "fnmatch.py").write_text(planted, encoding="utf-8")
        with contextlib.chdir(tree), mock.patch.dict(os.environ, {"PYTHONPATH": "."}):
            code, out = stop()
        check(f"a planted fnmatch.py ({planted.strip()}) does not switch the stop slop check off",
              code == 2 and "test_kept.py" in out and "Traceback" not in out, (code, out))
    (tree / "fnmatch.py").unlink()

    commit(tree, "Restore the test and edit a gate",
           {"tests/test_kept.py": "def test_kept():\n    assert True\n", ".nonslop.toml": CONFIG + "# approved\n"})
    record = slices.load({}, project.repo, "claude/based")
    slices.save({}, project.repo, {**record, "gate_files": [".nonslop.toml"]})
    code, out = stop()
    check("an approved gate change passes the stop check on a base, whose own deleted test is not counted",
          code == 0 and "owner-approved gate change: .nonslop.toml" in out, (code, out))
    slices.save({}, project.repo, record)

    git(tree, "branch", "-q", f"--set-upstream-to=origin/{BASE}")
    # a github.com URL, so the pull request check runs; git still talks to the bare repository
    git(project.repo, "remote", "set-url", "origin", "https://github.com/o/r.git")
    git(project.repo, "config", f"url.{project.origin}.insteadOf", "https://github.com/o/r.git")
    with mock.patch.dict(os.environ, {"PATH": project.env["PATH"]}):
        found = done_check.collect_failures({"done": {"require": ["pr"]}}, tree, work, "claude/based")
    check("a branch tracking its base is not taken to have the base's own pull request",
          any("no pull request for this branch" in failure for failure in found), found)

    project.advance(BASE, "Move the base", {"other/more.txt": "new\n"})
    project.pull("based", BASE)
    out = project.merge(head)
    check("a head that lacks its base's tip is refused by the guard, naming the base",
          f"1 commit(s) behind {BASE}" in out, out)
    result = project.nonslop("slice", "verify", "claude/based")
    check("and by verify, naming the base",
          result.returncode == 1 and f"does not contain the current `origin/{BASE}`" in result.stdout,
          result.stdout + result.stderr)
    git(project.origin, "tag", BASE, head)
    out = project.merge(head)
    check("a tag with the base's name does not stand in for the branch", f"1 commit(s) behind {BASE}" in out, out)


def default_slice(work: Path) -> None:
    project = Project(work, "plain")
    _, head = project.slice("plain", "", VALUE)
    result = project.nonslop("slice", "verify", "claude/plain")
    check("a slice for main verifies as before", result.returncode == 0, result.stdout + result.stderr)
    project.review("plain", head)
    project.pull("plain", "main")
    out = project.merge(head, "git fetch origin && ")
    check("and merges as before", out == "", out)
    project.pull("plain", BASE)
    out = project.merge(head)
    check("verified against main, a merge into another base is refused",
          f"verified against `main`, but this pull request targets `{BASE}`" in out, out)
    # a record from before verify named a base
    record = slices.load({}, project.repo, "claude/plain")
    record["verify"].pop("base", None)
    slices.save({}, project.repo, record)
    project.pull("plain", "main")
    out = project.merge(head)
    check("a verify recorded without a base counts as one against main", out == "", out)
    project.advance("main", "Move main", {"NOTES.md": "more\n"})
    out = project.merge(head)
    check("behind main, the refusal is the old one",
          "1 commit(s) behind main: have the builder merge origin/main into the branch" in out, out)


def loose_config(work: Path) -> None:
    project = Project(work, "loose", loose=True)
    _, head = project.slice("loose", BASE, {"src/app.py": "BROKEN = 1\n", "src/.nonslop.toml": LOOSE})
    result = project.nonslop("slice", "verify", "claude/loose")
    check("a looser .nonslop.toml on the base does not drop main's gates",
          result.returncode == 1 and "gate 'test' failed" in result.stdout, result.stdout + result.stderr)
    project.pull("loose", BASE)
    out = project.merge(head)
    check("nor what the guard requires", "the last verify failed" in out and "no review recorded" in out, out)


def missing_base(work: Path) -> None:
    project = Project(work, "gone")
    result = project.new("none", "claude/nowhere")
    check("slice new refuses a base origin does not have, naming it",
          result.returncode != 0 and "base branch `claude/nowhere`" in result.stdout + result.stderr
          and not slices.load({}, project.repo, "claude/none"), result.stdout + result.stderr)
    for glob in ("*", "claude/av-*"):
        result = project.new("star", glob)
        check(f"slice new refuses `from origin/{glob}`, which is no one branch",
              result.returncode != 0 and "is not on origin" in result.stdout + result.stderr
              and not slices.load({}, project.repo, "claude/star"), result.stdout + result.stderr)
    brief = f"## Branch\nclaude/x, From Origin/{BASE}\n"
    named = slices.parse_brief(brief, "claude/")[0]["base"]
    check("`From origin/` names a base whatever its case", named == BASE, named)
    project.slice("gone", BASE, VALUE)
    # deleted on origin by someone else: this clone's tracking ref stays behind
    git(project.origin, "update-ref", "-d", f"refs/heads/{BASE}")
    result = project.nonslop("slice", "verify", "claude/gone")
    check("verify says so when the base was deleted after slice new",
          result.returncode != 0 and f"base `{BASE}` is not on origin" in result.stderr, result.stdout + result.stderr)


def body(work: Path) -> None:
    base_slice(work)
    default_slice(work)
    loose_config(work)
    missing_base(work)


if __name__ == "__main__":
    sys.exit(run("test-pr-base-", body, lambda: (passed, failed)))
