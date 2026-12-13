"""The guard keeps pushes and merges off the default branch whatever form they take: HEAD and short
ref names, patterns, --all/--mirror, -c config, git aliases, plumbing, another repository's default
branch, gh api writes and merges, and pull requests outside the slice branches.
Feeds guard.py the hook JSON Claude Code sends. Run: python3 tests/test_guard_push.py"""
import json
import os
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, run

passed = failed = 0
CONFIG = "[slice]\nmax_in_flight = 9\n[done]\nbranch_prefix = \"claude/\"\n[env]\nscratch = \".claude/tmp\"\n"


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:400]}")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def guard(cwd: Path, command: str, agent: str = "a1", path: str = "") -> str:
    payload = {"cwd": str(cwd), "session_id": "p", "tool_name": "Bash", "tool_input": {"command": command}}
    if agent:
        payload["agent_id"] = agent
    env = {**os.environ, "PATH": f"{path}{os.pathsep}{os.environ['PATH']}"} if path else None
    return subprocess.run([sys.executable, str(PLUGIN / "scripts" / "guard.py")], input=json.dumps(payload),
                          capture_output=True, text=True, check=False, env=env).stdout


def clone(work: Path, name: str, branch: str) -> Path:
    origin, repo = work / f"{name}.git", work / name
    git(work, "init", "-q", "--bare", "-b", branch, str(origin))
    git(work, "clone", "-q", str(origin), str(repo))
    (repo / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    (repo / ".gitignore").write_text(".claude/\n", encoding="utf-8")
    git(repo, "add", ".nonslop.toml", ".gitignore")
    git(repo, "commit", "-qm", "base")
    git(repo, "push", "-q", "-u", "origin", branch)
    git(repo, "remote", "set-head", "origin", branch)
    return repo


def denied(cwd: Path, command: str, agent: str = "a1") -> None:
    out = guard(cwd, command, agent)
    check(f"denies {'a subagent' if agent else 'the coordinator'} `{command}`", '"deny"' in out, out)


def allowed(cwd: Path, command: str, agent: str = "a1") -> None:
    out = guard(cwd, command, agent)
    check(f"allows {'a subagent' if agent else 'the coordinator'} `{command}`", out.strip() == "", out)


def test_push(repo: Path) -> None:
    tree = repo / ".claude" / "worktrees" / "x"
    git(repo, "worktree", "add", "-q", "-b", "claude/x", str(tree))
    detached = repo / ".claude" / "worktrees" / "d"
    git(repo, "worktree", "add", "-q", "--detach", str(detached), "main")
    for command in ["git push origin HEAD", "git push origin @", "git push origin 'refs/heads/*:refs/heads/*'",
                    "git push origin HEAD:heads/main", "git push origin claude/x:refs/heads/main",
                    "git -c remote.origin.push=HEAD:main push", "git -c push.default=matching push origin",
                    "git push --all origin", "git push --mirror origin", "git push --mirr origin",
                    "git -c alias.p=push p origin HEAD:main", "git -c 'alias.x=!git push origin HEAD:main' x",
                    "git --config-env=alias.p=P p origin HEAD:main", "git send-pack ../repo.git HEAD:main",
                    "git -C /no/such/dir pp origin HEAD:main"]:
        denied(repo, command)
    for command in ["git push origin claude/x:main", "git push origin main",
                    "git push origin HEAD:heads/main", "git push origin claude/x:claude/y 'refs/heads/*:refs/heads/*'",
                    "git -c remote.origin.push=HEAD:main push", "git -c push.default=matching push origin",
                    "git push --all origin", "git push --mirror origin", "git push --mirr origin",
                    "git -c alias.p=push p origin HEAD:main"]:
        denied(tree, command)
    denied(detached, "git push origin HEAD")
    for command in ["git push -u origin claude/x", "git push origin HEAD", "git push origin @",
                    "git push origin claude/x:claude/x", "git push", "git push -u origin HEAD"]:
        allowed(tree, command)
    allowed(detached, "git push origin HEAD:claude/d")

    git(repo, "config", "alias.pp", "push origin HEAD:main")
    git(repo, "config", "alias.sp", "!git push origin HEAD:main")
    git(repo, "config", "alias.p", "push")
    git(repo, "config", "alias.lg", "log --oneline")
    try:
        for command in ["git pp", "git sp", "git p origin HEAD:main", "git config alias.q push && git q origin HEAD:main"]:
            denied(tree, command)
        for command in ["git p -u origin claude/x", "git lg -n 1"]:
            allowed(tree, command)
    finally:
        for name in ("pp", "sp", "p", "lg"):
            git(repo, "config", "--unset", f"alias.{name}")
    for command in ["git config remote.origin.push HEAD:main && git push", "git config push.default matching; git push",
                    "git config push.default upstream && git branch -u origin/main && git push",
                    "git remote set-url --push origin ../repo.git && git push",
                    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.origin.push GIT_CONFIG_VALUE_0=HEAD:main; git push",
                    "export GIT_CONFIG_PARAMETERS=\"'alias.p=push'\"; git p origin HEAD:main",
                    "env GIT_CONFIG_PARAMETERS=\"'alias.p=push'\" git p origin HEAD:main",
                    "declare -x GIT_CONFIG_COUNT=1; git push", "GIT_CONFIG_COUNT=0 git status",
                    "git subtree push --prefix=src origin claude/x",
                    "export GIT_CONFIG\"_PARAMETERS\"=\"'alias.p=push'\"; git p origin HEAD:main",
                    "read GIT_CONFIG_PARAMETERS <<< \"'alias.p=push'\"; export GIT_CONFIG_PARAMETERS; git p origin HEAD:main",
                    "printf -v GIT_CONFIG_PARAMETERS %s \"'alias.l=log'\"; export GIT_CONFIG_PARAMETERS; git status",
                    "export GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0; git status"]:
        denied(tree, command)
    for command in ["export GIT_CONFIG_PARAMETERS=\"'alias.p=push'\"; git p origin HEAD:main",
                    "export GIT_CONFIG\"_PARAMETERS\"=\"'alias.p=push'\"; git p origin HEAD:main",
                    ("export GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0; "
                     "read GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0 <<< \"1 remote.origin.push HEAD:main\"; git push"),
                    "git config push.default matching; git push", "git subtree push --prefix=src origin main"]:
        denied(tree, command, agent="")
    for command in ["git checkout -b claude/y && git push -u origin claude/y", "git config --get remote.origin.url && git push",
                    "grep -rn GIT_CONFIG scripts/", "grep -rn 'GIT_CONFIG_COUNT=' scripts/",
                    "git commit --allow-empty -m \"guard: set GIT_CONFIG checks\""]:
        allowed(tree, command)
        allowed(tree, command, agent="")
    git(repo, "config", "remote.origin.push", "HEAD:main")
    try:
        denied(tree, "git push")
    finally:
        git(repo, "config", "--unset", "remote.origin.push")


def test_other_repo(repo: Path, work: Path) -> None:
    other = clone(work, "other", "trunk")
    denied(repo, f"git -C {other} push origin HEAD:trunk")
    denied(repo, f"git -C {other} push origin HEAD")
    allowed(repo, f"git -C {other} push origin HEAD:claude/z")
    for command in ["git remote set-head origin claude/x",
                    "git symbolic-ref refs/remotes/origin/HEAD refs/remotes/origin/claude/x"]:
        denied(repo, command)
    allowed(repo, "git symbolic-ref --short HEAD")


def test_gh_api(repo: Path) -> None:
    merge_like = ["gh api graphql -f query='mutation{mergePullRequest(input:{pullRequestId:\"x\"}){clientMutationId}}'",
                  "gh api -X POST repos/o/r/merges -f base=main -f head=claude/x",
                  "gh api repos/o/r/merges -f base=main -f head=claude/x",
                  "gh api -X PATCH repos/o/r/git/refs/heads/main -f sha=abc -F force=true",
                  "gh api --method=DELETE /repos/o/r/git/refs/heads/main"]
    for command in merge_like:
        denied(repo, command)
        denied(repo, command, agent="")
    for command in ["gh api -X PUT repos/o/r/contents/.github/workflows/ci.yml -f message=x -f content=eA==",
                    "gh api -XPUT repos/o/r/contents/README.md --input body.json",
                    "gh api graphql -f query='mutation{addComment(input:{subjectId:\"x\",body:\"y\"}){clientMutationId}}'",
                    "gh api repos/o/r/git/refs -f ref=refs/heads/x -f sha=abc",
                    "gh api -X DELETE repos/o/r/git/refs/heads/claude/x",
                    "gh alias set m 'pr merge'", "gh alias import aliases.yml"]:
        denied(repo, command)
    (repo / "q.json").write_text('{"query": "\\u006dutation{\\u006dergePullRequest(input:{}){clientMutationId}}"}',
                                 encoding="utf-8")
    (repo / "bad.json").write_text("mutation{x}", encoding="utf-8")
    (repo / "ok.gql").write_text("query{viewer{login}}", encoding="utf-8")
    (repo / "q.gql").write_text("query{viewer{login}}", encoding="utf-8")  # harmless until the command rewrites it
    for command in ["echo 'mutation{mergePullRequest(input:{}){clientMutationId}}' > q.gql && gh api graphql -F query=@q.gql",
                    "gh api graphql --input q.json", "gh api graphql --input bad.json",
                    "gh api -X PATCH repos/o/r/git/refs/heads/develop -f sha=abc",
                    "gh api -X DELETE repos/o/r/git/refs/heads/develop"]:
        denied(repo, command)
        denied(repo, command, agent="")
    allowed(repo, "gh api graphql -F query=@ok.gql")
    for command in ["gh api graphql -F query=@ok.gql | jq .", "gh api graphql -F query=@ok.gql | head -n 5"]:
        allowed(repo, command, agent="")
    for command in ["gh api graphql -F query=@q.gql | tee q.gql", "gh api graphql -F query=@q.gql | jq . > q.gql"]:
        denied(repo, command, agent="")
    allowed(repo, "gh alias list")
    for command in ["gh api repos/o/r/pulls/5", "gh api -X GET search/issues -f q=x", "gh api repos/o/r/pulls/5 -q .head.sha",
                    "gh api -X PATCH repos/o/r/pulls/5 -F body=@b.md",
                    "gh api repos/o/r/pulls -f title=t -f head=claude/x -f base=main",
                    "gh api repos/o/r/issues/5/comments -f body=x", "gh api graphql -f query='query{viewer{login}}'"]:
        allowed(repo, command)
    for command in ["gh api -X PUT repos/o/r/contents/README.md -f message=x -f content=eA==",
                    "gh api -X DELETE repos/o/r/git/refs/heads/claude/x"]:
        allowed(repo, command, agent="")


FAKE_GH = """\
import json, os, sys
args = sys.argv[1:]
head = "b" * 40
path = args[1] if args[:1] == ["api"] and len(args) == 2 else ""
base = "repos/{owner}/{repo}/"
if path == base + "pulls/5":
    print(json.dumps({"number": 5, "head": {"ref": "feature/x", "sha": head}, "state": "open", "merged_at": None}))
elif path.startswith(base + "commits/" + head + "/check-runs?"):
    conclusion = os.environ["FAKE_CI"]
    print(json.dumps({"total_count": 1, "check_runs": [{"name": "ci", "status": "completed", "conclusion": conclusion}]}))
elif path.startswith(base + "commits/" + head + "/status?"):
    print(json.dumps({"state": "success", "statuses": []}))
else:
    sys.exit(1)
"""


def test_unprefixed_merge(repo: Path, work: Path) -> None:
    bin_dir = work / "fake-bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(f"#!{sys.executable}\n" + FAKE_GH, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    head = "b" * 40
    for ci, verdict, word in [("failure", True, "CI is failing"), ("success", False, ""),
                              ("skipped", True, "every CI check on this head was skipped or neutral"),
                              ("neutral", True, "none passed")]:
        os.environ["FAKE_CI"] = ci
        try:
            out = guard(repo, f"gh pr merge 5 --squash --match-head-commit {head}", agent="", path=str(bin_dir))
        finally:
            del os.environ["FAKE_CI"]
        check(f"a merge of a pull request outside the slice branches with CI {ci} is "
              f"{'refused' if verdict else 'let through'}", ('"deny"' in out) == verdict and word in out, out)
    os.environ["FAKE_CI"] = "success"
    rest = "gh api -X PUT repos/{owner}/{repo}/pulls/5/merge -f merge_method=squash"
    try:
        for command in ["gh pr merge 5 --squash", rest, f"{rest} -F sha=@sha.txt", f"{rest} --input body.json -f sha={head}"]:
            out = guard(repo, command, agent="", path=str(bin_dir))
            check(f"an unpinned merge `{command}` is refused naming the flag and head",
                  '"deny"' in out and "not pinned" in out and head in out
                  and ("--match-head-commit" if "pr merge" in command else "-f sha=") in out, out)
        # the pin taken as another flag's value: gh merges unpinned, so the guard must not read it as a pin
        for flag in ["--body", "-b", "--subject", "-t", "--body-file", "-F", "--author-email", "-A"]:
            for pin in [f"--match-head-commit={head}", f"--match-head-commit {head}"]:
                command = f"gh pr merge 5 --squash {flag} {pin}"
                out = guard(repo, command, agent="", path=str(bin_dir))
                check(f"a pin swallowed as a value `{command}` is refused as unpinned",
                      '"deny"' in out and "not pinned" in out, out)
        for command in [f"gh pr merge 5 --squash --match-head-commit {head}", f"gh pr merge 5 --match-head-commit={head}",
                        f"{rest} -f sha={head}", f"{rest} -F sha={head}", f"{rest} --field sha={head}",
                        f"{rest} --raw-field=sha={head}"]:
            out = guard(repo, command, agent="", path=str(bin_dir))
            check(f"a merge pinned to the head `{command}` is let through", out.strip() == "", out)
        for command in [f"gh pr merge 5 --match-head-commit {'c' * 40}", f"{rest} -f sha={'c' * 40}"]:
            out = guard(repo, command, agent="", path=str(bin_dir))
            check(f"a merge pinned to another sha `{command}` is refused naming the current head",
                  '"deny"' in out and f"head is now {head}" in out, out)
    finally:
        del os.environ["FAKE_CI"]


def body(work: Path) -> None:
    repo = clone(work, "repo", "main")
    test_push(repo)
    test_other_repo(repo, work)
    test_gh_api(repo)
    test_unprefixed_merge(repo, work)


if __name__ == "__main__":
    sys.exit(run("guard-push-", body, lambda: (passed, failed)))
