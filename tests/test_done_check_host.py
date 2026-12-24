"""done_check.py: an origin whose URL is not GitHub's has no pull request to look up, so a slice can finish.

Run: python3 tests/test_done_check_host.py
"""
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import test_stop_hooks
from harness import PLUGIN, run
from test_stop_hooks import CONFIG, check, git, make_repo

done_check = importlib.import_module("done_check")

# `claude` is faked too, so doctor does not ask the installed one.
FAILING = "raise SystemExit(1)\n"


def fake_tools(work: Path) -> dict:
    bin_dir = work / "fake-bin"
    bin_dir.mkdir()
    for name in ("gh", "claude"):
        (bin_dir / name).write_text(f"#!{sys.executable}\n{FAILING}", encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    return {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "SLOP_ALL": "0"}


def slice_tree(work: Path) -> Path:
    """A finished slice that requires a pull request: committed and pushed to a bare repository on disk."""
    work.mkdir()
    repo = make_repo(work)
    (repo / ".nonslop.toml").write_text(CONFIG.replace('["clean_tree", "pushed"]', '["clean_tree", "pushed", "pr"]'),
                                        encoding="utf-8")
    git(repo, "commit", "-qam", "require a PR")
    git(repo, "push", "-q")
    tree = repo / ".claude" / "worktrees" / "host"
    git(repo, "worktree", "add", "-q", "-b", "claude/host", str(tree), "origin/main")
    (tree / "work.py").write_text("U = 1\n", encoding="utf-8")
    git(tree, "add", "work.py")
    git(tree, "commit", "-qm", "u")
    git(tree, "push", "-q", "-u", "origin", "claude/host")
    return tree


def hook(tree: Path, env: dict, event: str) -> tuple[int, str, str]:
    payload = {"cwd": str(tree), "session_id": event, "agent_id": event, "agent_type": "nonslop:builder",
               "hook_event_name": event, "stop_hook_active": False, "last_assistant_message": "DONE 1 abc"}
    if event == "PreToolUse":
        payload |= {"tool_name": "SubagentHandback", "tool_input": {"message": "DONE 1 abc"}}
    result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "done_check.py")], input=json.dumps(payload),
                            capture_output=True, text=True, check=False, env=env)
    return result.returncode, result.stdout, result.stderr


def skips_without_github(work: Path, env: dict) -> None:
    for name, url, where in (("local", "", "a local path"), ("gitlab", "https://gitlab.com/o/r.git", "on gitlab.com")):
        tree = slice_tree(work / name)
        if url:
            git(tree, "remote", "set-url", "origin", url)
        code, out, err = hook(tree, env, "SubagentStop")
        check(f"done-check passes a slice with a {name} origin and says the pull request check was skipped",
              code == 0 and f"origin is {where}" in out and "pull request check was skipped" in out, (code, out, err))
        code, out, err = hook(tree, env, "PreToolUse")
        check(f"a hand-back with a {name} origin passes with the note off stdout",
              code == 0 and not out and f"origin is {where}" in err, (code, out, err))
        doctor = subprocess.run([sys.executable, str(PLUGIN / "cli" / "nonslop"), "doctor"], cwd=tree, env=env,
                                capture_output=True, text=True, check=False)
        check(f"doctor says a {name} origin is not on GitHub", f"origin is {where}, not on GitHub" in doctor.stdout,
              (doctor.stdout, doctor.stderr))


def github_still_refused(work: Path, env: dict) -> None:
    tree = slice_tree(work / "github")
    git(tree, "remote", "set-url", "origin", "https://github.com/o/r.git")
    code, out, err = hook(tree, env, "SubagentStop")
    check("done-check still refuses a github.com slice whose pull request cannot be looked up",
          code == 2 and "could not look the pull request up" in err, (code, out, err))


def hosts_by_url(work: Path) -> None:
    repo = work / "urls"
    git(work, "init", "-q", str(repo))
    check("without an origin nothing is decided", done_check.non_github_origin(repo) == "")
    git(repo, "remote", "add", "origin", "x")
    skipped = ("/srv/git/r.git", "../r.git", "./r.git", "~/r.git", "file:///srv/r.git", "C:/git/r.git",
               "C:\\git\\r.git", "git@gitlab.com:o/r.git",
               "ssh://git@bitbucket.org/o/r.git", "https://codeberg.org/o/r", "https://git.sr.ht/~o/r",
               "https://me@dev.azure.com/o/p/_git/r", "git@ssh.dev.azure.com:v3/o/p/r", "https://GitLab.example.org/o/r",
               "gitlab.example.org:o/r.git")
    kept = ("r.git", "gh/o/r", "g:o/r", "https://github.com/o/r.git", "git@github.com:o/r.git", "ssh://git@ssh.github.com:443/o/r.git",
            "https://github.example.com/o/r", "git@work-alias:o/r.git", "https://git.example.org/gitlab.com/r",
            "https://notgitlab.com/o/r", "http://[broken/r")
    wrong = []
    for url, expected in [(url, True) for url in skipped] + [(url, False) for url in kept]:
        git(repo, "remote", "set-url", "origin", url)
        if bool(done_check.non_github_origin(repo)) != expected:
            wrong.append(url)
    check("only a URL that shows the origin is not on GitHub skips the pull request check", not wrong, wrong)
    git(repo, "config", "url.https://gitlab.com/.insteadOf", "gh:")
    git(repo, "remote", "set-url", "origin", "gh:o/r")
    check("a shorthand is judged as written, an unknown host, not by what insteadOf rewrites it to",
          done_check.non_github_origin(repo) == "")


def every_url_counts(work: Path) -> None:
    repo = work / "remotes"
    git(work, "init", "-q", str(repo))
    github, gitlab, local = "https://github.com/o/r.git", "https://gitlab.com/o/r.git", "/srv/git/r.git"
    cases = {
        "a second origin url on gitlab.com": ([("remote.origin.url", github), ("remote.origin.url", gitlab)], False),
        "a one-letter ssh alias": ([("remote.origin.url", "g:o/r")], False),
        "a shorthand with a slash": ([("remote.origin.url", "gh/o/r"),
                                      ("url.https://github.com/.insteadOf", "gh/")], False),
        "a local origin with a github.com pushurl": ([("remote.origin.url", local),
                                                      ("remote.origin.pushurl", github)], False),
        "a gitlab.com origin beside a github.com remote": ([("remote.origin.url", gitlab),
                                                            ("remote.up.url", github)], False),
        "no origin": ([("remote.up.url", gitlab)], False),
        "a local origin alone": ([("remote.origin.url", local)], True),
        "a gitlab.com origin alone": ([("remote.origin.url", gitlab)], True),
    }
    config = repo / ".git" / "config"
    empty = config.read_text(encoding="utf-8")
    for name, (entries, skipped) in cases.items():
        config.write_text(empty, encoding="utf-8")
        for key, value in entries:
            git(repo, "config", "--add", key, value)
        where = done_check.non_github_origin(repo)
        check(f"the pull request check is {'skipped' if skipped else 'run'} for {name}", bool(where) == skipped, where)


def body(work: Path) -> None:
    env = fake_tools(work)
    skips_without_github(work, env)
    github_still_refused(work, env)
    hosts_by_url(work)
    every_url_counts(work)


if __name__ == "__main__":
    sys.exit(run("test-done-check-host-", body, lambda: (test_stop_hooks.passed, test_stop_hooks.failed)))
