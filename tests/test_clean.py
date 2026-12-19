"""Disk hygiene: the unsaved-work check that knows a squash-merged pull request holds a branch's
commits, `nonslop clean`, `slice close` removing a clean worktree, the SessionStart "Disk:" line, and
a malformed slice record at startup. `gh` is a stub reading a JSON file. Run: python3 tests/test_clean.py
"""
import contextlib
import importlib
import io
import itertools
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from harness import PLUGIN, run

BIN = PLUGIN / "cli" / "nonslop"
sys.path.insert(0, str(PLUGIN / "scripts"))
slices = importlib.import_module("slices")
nonslop_config = importlib.import_module("nonslop_config")

CONFIG = """\
[done]
branch_prefix = "claude/"

[slice]
max_in_flight = 20

[env]
scratch = ".claude/tmp"
"""
# GraphQL (`gh pr list`) is refused, as in a cloud session; the REST pulls list is served from FAKE_PRS
# (GraphQL-shaped rows, newest first), 100 per page, and every open PR's head has one passing check run.
FAKE_GH = """\
import json, os, re, sys
if os.environ.get("FAKE_GH_FAIL"):
    sys.exit("HTTP 401: Bad credentials (https://api.github.com/graphql)")
path = sys.argv[2] if sys.argv[1:2] == ["api"] and len(sys.argv) == 3 else ""
if path.startswith("repos/{owner}/{repo}/pulls?"):
    page = int(re.search(r"[?&]page=(\\d+)", path)[1])
    rows = json.load(open(os.environ["FAKE_PRS"], encoding="utf-8"))[(page - 1) * 100:page * 100]
    print(json.dumps([{"number": r["number"], "head": {"ref": r["headRefName"], "sha": r["headRefOid"]},
                       "state": "open" if r["state"] == "OPEN" else "closed", "draft": r["isDraft"],
                       "merged_at": "2026-12-01T00:00:00Z" if r["state"] == "MERGED" else None} for r in rows]))
elif re.fullmatch(r"repos/[{]owner[}]/[{]repo[}]/pulls/\\d+", path):
    if path.endswith("/" + os.environ.get("FAKE_GH_FAIL_PULL", "none")):
        sys.exit("HTTP 502: Bad Gateway")
    print(json.dumps({"mergeable": True}))
elif path.endswith("/check-runs?per_page=100"):
    print(json.dumps({"check_runs": [{"status": "completed", "conclusion": "success"}]}))
elif path.endswith("/status"):
    print(json.dumps({"statuses": []}))
else:
    sys.exit("GraphQL refused: " + " ".join(sys.argv[1:]))
"""
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:600]}")


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"git {' '.join(args)}: {result.stderr}"
    return result.stdout.strip()


class Fixture:
    def __init__(self, work: Path) -> None:
        self.work = work
        work.mkdir()
        origin, self.repo = work / "origin.git", work / "repo"
        git(work, "init", "-q", "--bare", "-b", "main", str(origin))
        git(work, "clone", "-q", str(origin), str(self.repo))
        git(self.repo, "config", "user.email", "t@example.invalid")
        git(self.repo, "config", "user.name", "t")
        (self.repo / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
        (self.repo / ".gitignore").write_text(".claude/tmp/\n.claude/worktrees/\n", encoding="utf-8")
        git(self.repo, "add", ".nonslop.toml", ".gitignore")
        git(self.repo, "commit", "-qm", "base")
        git(self.repo, "push", "-q", "-u", "origin", "main")
        git(self.repo, "remote", "set-head", "origin", "main")
        self.trees = self.repo / ".claude" / "worktrees"
        self.config = nonslop_config.load_config(self.repo)[0]
        self.prs: list[dict] = []
        bin_dir = work / "fake-bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(f"#!{sys.executable}\n" + FAKE_GH, encoding="utf-8")
        (bin_dir / "gh").chmod(0o755)
        self.env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                    "FAKE_PRS": str(work / "prs.json")}

    def tree(self, name: str, state: str | None = "MERGED", push: bool = True, delete_remote: bool = True,
             path: Path | None = None, branch: str | None = None) -> Path:
        """A worktree on claude/<name> with one commit; its PR (newest first) at that commit in `state`.
        A merged PR is squash-merged: the remote branch is deleted, so the commit is on no remote."""
        path, branch = path or self.trees / f"wt-{name}", branch or f"claude/{name}"
        git(self.repo, "worktree", "add", "-q", "-b", branch, str(path), "origin/main")
        (path / f"{name}.txt").write_text(f"{name}\n", encoding="utf-8")
        git(path, "add", f"{name}.txt")
        git(path, "commit", "-qm", name)
        if push:
            git(path, "push", "-q", "origin", branch)
            if delete_remote:
                git(path, "push", "-q", "origin", "--delete", branch)
        if state:
            self.prs.insert(0, {"number": len(self.prs) + 1, "headRefName": branch, "headRefOid": git(path, "rev-parse", "HEAD"),
                                "state": state, "isDraft": False, "mergeable": "UNKNOWN", "statusCheckRollup": []})
        (self.work / "prs.json").write_text(json.dumps(self.prs), encoding="utf-8")
        return path

    def record(self, name: str, status: str = "open", **fields: object) -> None:
        slices.save(self.config, self.repo, {"branch": f"claude/{name}", "status": status, "scope_in": [], "done": [],
                                             "reviews": [], **fields})

    def nonslop(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(BIN), *args], cwd=self.repo, capture_output=True, text=True,
                              check=False, env={**self.env, **env})

    def start(self, source: str) -> subprocess.CompletedProcess:
        payload = {"cwd": str(self.repo), "session_id": "s", "source": source}
        return subprocess.run([sys.executable, str(PLUGIN / "scripts" / "session_start.py")], input=json.dumps(payload),
                              capture_output=True, text=True, check=False)

    def branches(self) -> list[str]:
        return git(self.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()


def line_for(out: str, branch: str) -> str:
    return next((line for line in out.splitlines() if line.startswith(f"- {branch} ")), "")


def test_status(fx: Fixture) -> None:
    fx.tree("squashed")
    ahead = fx.tree("ahead")
    (ahead / "later.txt").write_text("after the merge\n", encoding="utf-8")
    git(ahead, "add", "later.txt")
    git(ahead, "commit", "-qm", "after the merge")
    fx.tree("closedpr", state="CLOSED")
    out = fx.nonslop("status").stdout
    squashed = line_for(out, "claude/squashed")
    check("status: squash-merged worktree, remote branch deleted, HEAD at the PR head: not UNPUSHED",
          "worktree" in squashed and "UNPUSHED" not in squashed, out)
    check("status: worktree with a commit after the merged PR head: UNPUSHED", "UNPUSHED" in line_for(out, "claude/ahead"), out)
    check("status: closed PR whose head is HEAD: not UNPUSHED", "UNPUSHED" not in line_for(out, "claude/closedpr")
          and line_for(out, "claude/closedpr"), out)
    check("status: with GraphQL refused, PRs come from REST", "PR #1 merged no-ci" in squashed
          and "PR #3 closed no-ci" in line_for(out, "claude/closedpr") and "GitHub unreadable" not in out, out)
    fx.tree("inreview", state="OPEN", delete_remote=False)
    out = fx.nonslop("status").stdout
    check("status: an open PR's check runs come from REST", "PR #4 open ci-green" in line_for(out, "claude/inreview"), out)
    fx.tree("inreview2", state="OPEN", delete_remote=False)
    out = fx.nonslop("status", FAKE_GH_FAIL_PULL="4").stdout
    check("status: one open PR GitHub will not describe shows ci-unknown, the others stay readable, the line names it",
          "PR #4 open ci-unknown" in line_for(out, "claude/inreview") and "PR #5 open ci-green" in line_for(out, "claude/inreview2")
          and out.count("GitHub unreadable: PR #4: HTTP 502: Bad Gateway") == 1, out)
    out = fx.nonslop("status", FAKE_GH_FAIL="1").stdout
    check("status with gh failing: one GitHub unreadable line with gh's error",
          out.count("GitHub unreadable: HTTP 401: Bad credentials") == 1 and "PR #" not in out, out)
    out = fx.nonslop("status", "--no-remote").stdout
    check("status --no-remote: no PR known, the unpushed commit is flagged", "UNPUSHED" in line_for(out, "claude/squashed"), out)


def test_clean(fx: Fixture) -> None:
    merged = fx.tree("merged")
    fx.record("merged")
    # An older PR for the same branch, open: the newest (merged) one counts.
    fx.prs.append({**fx.prs[0], "number": 99, "state": "OPEN"})
    (fx.work / "prs.json").write_text(json.dumps(fx.prs), encoding="utf-8")
    dirty = fx.tree("dirty")
    (dirty / "unsaved.txt").write_text("x\n", encoding="utf-8")
    fx.tree("open", state="OPEN", delete_remote=False)
    fx.tree("nopr", state=None)
    live = fx.tree("live")
    git(fx.repo, "worktree", "lock", "--reason", f"claude agent agent-live (pid {os.getpid()})", str(live))
    dead = fx.tree("dead")
    gone_pid = subprocess.Popen(["true"])
    gone_pid.wait()
    git(fx.repo, "worktree", "lock", "--reason", f"claude agent agent-dead (pid {gone_pid.pid})", str(dead))
    gone = fx.tree("gone")
    shutil.rmtree(gone)
    ignored = fx.tree("ignored")
    (ignored / ".gitignore").write_text("target/\n", encoding="utf-8")
    git(ignored, "add", ".gitignore")
    git(ignored, "commit", "-qm", "ignore target")
    fx.prs[0]["headRefOid"] = git(ignored, "rev-parse", "HEAD")
    (fx.work / "prs.json").write_text(json.dumps(fx.prs), encoding="utf-8")
    (ignored / "target").mkdir()
    (ignored / "target" / "build.bin").write_bytes(b"0" * 20000)
    # Rule 1: merged PR at A, then commit B on the branch, then the directory deleted by hand.
    orphan = fx.tree("orphan")
    git(orphan, "commit", "-q", "--allow-empty", "-m", "B, after the merge")
    shutil.rmtree(orphan)
    # A reused branch name: the old PR merged at A, new commits pushed after it and no PR for them yet.
    reused = fx.tree("reused", delete_remote=False)
    git(reused, "commit", "-q", "--allow-empty", "-m", "new work on a reused name")
    git(reused, "push", "-q", "origin", "claude/reused")
    # The owner's own worktree outside .claude/worktrees/, on a non-slice branch, with a merged PR.
    hotfix = fx.tree("hotfix", path=fx.work / "hotfix", branch="hotfix")
    # Newer PRs on other branches push every slice's PR past the first REST page of 100.
    fx.prs[:0] = [{"number": 1000 + n, "headRefName": f"other/{n}", "headRefOid": "0" * 40, "state": "OPEN",
                   "isDraft": False} for n in range(120)]
    (fx.work / "prs.json").write_text(json.dumps(fx.prs), encoding="utf-8")

    out = fx.nonslop("clean")
    text = out.stdout
    check("clean: dry run exits 0", out.returncode == 0, out.stderr)
    check("clean: dry run removes nothing", all(path.exists() for path in (merged, dirty, dead, ignored)), text)
    removable = ["merged", "squashed", "closedpr", "dead", "gone", "ignored", "orphan"]
    check("clean: dry run lists the merged/closed clean worktrees",
          all(f"remove  {fx.trees / f'wt-{name}'} (claude/{name}," in text for name in removable), text)
    check("clean: dry run prints the total", f"{len(removable)} worktree(s), " in text and "can go" in text, text)
    for name, why in [("dirty", "unsaved work: uncommitted changes"), ("open", "open"), ("nopr", "no pull request"),
                      ("live", f"locked by running pid {os.getpid()}"),
                      ("ahead", "no PR for current commits"), ("reused", "no PR for current commits")]:
        check(f"clean: keeps {name} with its reason", f"keep    {fx.trees / f'wt-{name}'} (claude/{name}): " in text
              and why in next((line for line in text.splitlines() if f"wt-{name} " in line), ""), text)
    check("clean: never lists the main checkout", f"{fx.repo} " not in text, text)
    check("clean: keeps the owner's worktree outside .claude/worktrees/",
          f"keep    {hotfix} (hotfix): not a slice branch's worktree under .claude/worktrees/" in text, text)

    out = fx.nonslop("clean", "--apply")
    text = out.stdout
    check("clean --apply: removes the merged/closed clean worktrees",
          not any((fx.trees / f"wt-{name}").exists() for name in removable), text)
    check("clean --apply: keeps dirty, open-PR, no-PR, live-locked and ahead worktrees",
          all((fx.trees / f"wt-{name}").exists() for name in ("dirty", "open", "nopr", "live", "ahead", "reused")), text)
    check("clean --apply: never touches the owner's worktree", hotfix.exists() and "hotfix" in fx.branches(), text)
    branches = fx.branches()
    check("clean --apply: deletes the removed worktrees' local branches",
          not any(f"claude/{name}" in branches for name in removable if name != "orphan")
          and "claude/dirty" in branches, branches)
    check("clean --apply: a deleted directory whose branch has a commit after the PR head: worktree pruned, branch kept",
          "claude/orphan" in branches and "wt-orphan" not in git(fx.repo, "worktree", "list")
          and "kept local branch claude/orphan: commits on no remote" in text, text)
    check("clean --apply: the pruned directory is gone from git's list", "wt-gone" not in git(fx.repo, "worktree", "list"), text)
    check("clean --apply: prints the freed total", f"removed {len(removable)} worktree(s), freed " in text, text)
    check("clean --apply: closes the removed slice's open record",
          slices.load(fx.config, fx.repo, "claude/merged").get("status") == "merged", text)
    again = fx.nonslop("clean", "--apply").stdout
    check("clean --apply twice: the second run removes nothing and says so",
          "nothing to remove" in again and "removed " not in again, again)
    out = fx.nonslop("clean", "--apply", FAKE_GH_FAIL="1")
    check("clean without gh: removes nothing and says why", out.returncode == 1 and "no worktree removed" in out.stdout
          and (fx.trees / "wt-dirty").exists(), out.stdout)
    git(fx.repo, "worktree", "unlock", str(live))
    test_recheck(fx)


def test_recheck(fx: Fixture) -> None:
    """--apply checks a worktree again right before removing it: here it gets uncommitted work while
    being sized, after the listing pass found it clean."""
    race = fx.tree("race")
    slice_cli = importlib.import_module("slice_cli")
    sizer, cwd, path = slice_cli.disk_size, Path.cwd(), os.environ["PATH"]

    def dirty_while_sizing(tree: Path, _deadline: float | None = None) -> int:
        (tree / "late.txt").write_text("x\n", encoding="utf-8")
        return 0

    out = io.StringIO()
    try:
        slice_cli.disk_size, os.environ["PATH"], os.environ["FAKE_PRS"] = dirty_while_sizing, fx.env["PATH"], fx.env["FAKE_PRS"]
        os.chdir(fx.repo)
        with contextlib.redirect_stdout(out):
            slice_cli.cmd_clean(["--apply"])
    finally:
        slice_cli.disk_size, os.environ["PATH"] = sizer, path
        os.environ.pop("FAKE_PRS")
        os.chdir(cwd)
    line = next((line for line in out.getvalue().splitlines() if f"{race} (claude/race," in line), "")
    check("clean --apply: a worktree dirtied after the listing is kept, by the re-check", race.exists()
          and line.startswith("keep    ") and line.endswith("unsaved work: uncommitted changes"), out.getvalue())


def test_unreadable(fx: Fixture) -> None:
    """A failing `git log` is not "nothing unpushed"."""
    tree = fx.tree("logfails", state=None, push=False)
    fake = fx.work / "fake-git"
    fake.mkdir()
    real = shutil.which("git")
    (fake / "git").write_text(f"#!{sys.executable}\nimport os, sys\n"
                              f"sys.exit(128) if sys.argv[1:2] == ['log'] else os.execv({real!r}, [{real!r}, *sys.argv[1:]])\n",
                              encoding="utf-8")
    (fake / "git").chmod(0o755)
    path = os.environ["PATH"]
    try:
        os.environ["PATH"] = f"{fake}{os.pathsep}{path}"
        result = slices.unsaved(tree)
    finally:
        os.environ["PATH"] = path
    check("unsaved: git log failing reads as UNREADABLE, not saved", "UNREADABLE" in result, result)


def test_close(fx: Fixture) -> None:
    done = fx.tree("closeme")
    fx.record("closeme")
    out = fx.nonslop("slice", "close", "claude/closeme", "merged").stdout
    check("slice close merged: removes the clean worktree and its local branch",
          not done.exists() and "claude/closeme" not in fx.branches() and "removed worktree" in out, out)
    dirty = fx.tree("closedirty")
    (dirty / "wip.txt").write_text("x\n", encoding="utf-8")
    fx.record("closedirty")
    out = fx.nonslop("slice", "close", "claude/closedirty", "merged").stdout
    check("slice close merged: keeps a dirty worktree and says why",
          dirty.exists() and f"kept worktree {dirty}: unsaved work: uncommitted changes" in out, out)
    check("slice close: the record is closed either way",
          slices.load(fx.config, fx.repo, "claude/closedirty").get("status") == "merged", out)


def test_untracked_only(work: Path) -> None:
    """Untracked build output not in .gitignore: still unsaved everywhere, but status names it."""
    fx = Fixture(work / "untracked")
    pyc = fx.tree("pyc")
    fx.record("pyc")
    (pyc / "__pycache__").mkdir()
    (pyc / "__pycache__" / "x.pyc").write_bytes(b"\0")
    mixed = fx.tree("mixed")
    (mixed / "mixed.txt").write_text("changed\n", encoding="utf-8")
    (mixed / "__pycache__").mkdir()
    (mixed / "__pycache__" / "y.pyc").write_bytes(b"\0")
    out = fx.nonslop("status").stdout
    lines = out.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith("- claude/pyc ")), len(lines))
    actions = list(itertools.takewhile(lambda line: line.startswith("    -> "), lines[start + 1:]))
    hint = next((line for line in actions if "untracked" in line), "")
    check("status: untracked-only worktree still DIRTY", "DIRTY" in line_for(out, "claude/pyc"), out)
    check("status: untracked-only worktree names the path and points to .gitignore",
          "__pycache__/" in hint and "`.gitignore`" in hint, out)
    check("status: tracked change plus untracked file keeps the old message",
          "worktree holds work that is nowhere else: do not remove it" in out and ".gitignore" not in
          "\n".join(line for line in lines if "mixed" in line), out)
    text = fx.nonslop("clean").stdout
    check("clean: keeps an untracked-only worktree as unsaved",
          f"keep    {pyc} (claude/pyc): unsaved work: uncommitted changes" in text, text)
    fx.nonslop("clean", "--apply")
    check("clean --apply: untracked-only worktree still there", (pyc / "__pycache__" / "x.pyc").exists())
    text = fx.nonslop("slice", "close", "claude/pyc", "merged").stdout
    check("slice close: keeps an untracked-only worktree",
          pyc.exists() and f"kept worktree {pyc}: unsaved work: uncommitted changes" in text, text)


def test_session_start(work: Path) -> None:
    fx = Fixture(work / "start")
    fx.tree("running", state=None)
    fx.record("running")
    for source in ("startup", "clear"):
        out = fx.start(source)
        check(f"{source}: no Disk line without a finished record holding a worktree",
              out.returncode == 0 and "Disk:" not in out.stdout, out.stdout[-400:])
    fx.tree("finished")
    fx.record("finished", status="merged")
    for source in ("startup", "clear"):
        out = fx.start(source)
        check(f"{source}: Disk line for a merged record that still has a worktree",
              "Disk: 1 finished worktree(s) (" in out.stdout and "`nonslop clean --apply`" in out.stdout, out.stdout[-400:])
    out = fx.start("compact")
    check("compact: no Disk line", "Disk:" not in out.stdout, out.stdout[-400:])
    fx.record("bad", verify="x")
    out = fx.start("startup")
    path = slices.record_path(fx.config, fx.repo, "claude/bad")
    check("startup with a record whose verify is a string: exits 0", out.returncode == 0, out.stderr[-400:])
    check("startup with a malformed record: one line naming the file, other records still shown",
          f"skipped a malformed slice record: {path}" in out.stdout and "- claude/running: open" in out.stdout,
          out.stdout[-600:])
    nameless = path.with_name("nameless.json")
    nameless.write_text(json.dumps({"status": "open", "verify": "x"}), encoding="utf-8")
    out = fx.start("startup")
    check("startup with an open record that has no branch: exits 0 and names the file",
          out.returncode == 0 and f"skipped a malformed slice record: {nameless}" in out.stdout, out.stderr[-400:])


def test_scratch(work: Path) -> None:
    """clean --apply removes the scratch of an agent whose SubagentStop hook marked it finished, and keeps
    a running agent's, one written to after its marker, and one that holds a symlink."""
    fx = Fixture(work / "scratch")
    root = fx.repo / ".claude" / "tmp"
    outside = work / "scratch-outside"
    (outside / "keep").mkdir(parents=True)

    def hook(mode: str, name: str) -> None:
        payload = {"cwd": str(fx.repo), "session_id": "s", "agent_id": name, "agent_type": "nonslop:builder"}
        subprocess.run([sys.executable, str(PLUGIN / "scripts" / "session_start.py"), mode],
                       input=json.dumps(payload), capture_output=True, text=True, check=False)

    def agent(name: str, finish: bool = True, link: bool = False, settled: bool = True) -> Path:
        folder = root / name
        (folder / "sub").mkdir(parents=True)
        (folder / "sub" / "log.txt").write_text("x\n", encoding="utf-8")
        if link:
            (folder / "out").symlink_to(outside, target_is_directory=True)
        if finish:
            hook("--subagent-stop", name)
            if settled:  # stopped longer ago than clean waits for, with nothing written since
                old = time.time() - 31 * 60
                for path in folder.rglob("*"):
                    os.utime(path, (old, old), follow_symlinks=False)
        return folder

    done, running, linked, busy = agent("a-done"), agent("a-running", finish=False), agent("a-linked", link=True), agent("a-busy")
    fresh, resumed = agent("a-fresh", settled=False), agent("a-resumed")
    hook("--subagent", "a-resumed")
    check("SubagentStart of a resumed agent clears its finished marker", not (resumed / slices.FINISHED).exists(),
          list(resumed.iterdir()))
    later = (busy / slices.FINISHED).stat().st_mtime + 5
    os.utime(busy / "sub" / "log.txt", (later, later))
    check("SubagentStop marks the agent's scratch finished", (done / slices.FINISHED).is_file(), list(done.iterdir()))
    dry = fx.nonslop("clean").stdout
    check("clean lists a finished agent's scratch without removing it",
          f"remove  scratch {done}" in dry and done.is_dir(), dry)
    out = fx.nonslop("clean", "--apply").stdout
    check("clean --apply removes a finished agent's scratch", f"removed scratch {done}" in out and not done.exists(), out)
    check("clean --apply keeps a running agent's scratch", running.is_dir() and str(running) not in out, out)
    check("clean --apply keeps a finished scratch that holds a symlink and says why",
          linked.is_dir() and f"keep    scratch {linked}" in out and "is a symlink" in out, out)
    check("clean --apply keeps the symlink's target", (outside / "keep").is_dir(), out)
    check("clean --apply keeps a scratch written to after its marker",
          busy.is_dir() and f"keep    scratch {busy}: its agent stopped" in out and "may be running again" in out, out)
    check("clean --apply keeps a scratch whose agent stopped less than 30 min ago",
          fresh.is_dir() and f"keep    scratch {fresh}: its agent stopped less than 30 min ago" in out, out)
    check("clean --apply keeps a resumed agent's scratch", resumed.is_dir() and str(resumed) not in out, out)
    check("clean --apply keeps the scratch root and nonslop's state", (root / "nonslop").is_dir(), out)


def body(work: Path) -> None:
    fx = Fixture(work / "main")
    test_status(fx)
    test_clean(fx)
    test_close(fx)
    test_unreadable(fx)
    test_untracked_only(work)
    test_session_start(work)
    test_scratch(work)


def main() -> int:
    return run("clean-", body, lambda: (passed, failed))


if __name__ == "__main__":
    sys.exit(main())
