"""Gate behaviour that bugs planted in the gate code showed untested (eval/gates/): where a `#` starts a comment,
the spellings of `core.hooksPath` and of taking it out again, percent-encoded `gh api` paths, which trees may reuse a gate pass, where a
`<<-` heredoc ends, and what an option with its value attached consumes. Run: python3 tests/test_gate_behaviour.py
"""
import importlib
import os
import sys
import time
from pathlib import Path

import test_hooks as t
from harness import PLUGIN, run
from test_hooks import check, git, make_repo

sys.path[:0] = [str(PLUGIN / "scripts"), str(PLUGIN / "tools" / "slopstop")]
gates = importlib.import_module("gates")
guard = importlib.import_module("guard")
slop = importlib.import_module("slop")

SH = guard.SH
PUSH = "git push --force origin claude/m"
NO_VERIFY = "git commit --no-verify -m x"


def guard_hit(repo: Path, command: str, agent: str = "") -> str:
    """The guard's verdict as "rule: reason"; "" when it allows the command."""
    payload = {"cwd": str(repo), "session_id": "t", "tool_name": "Bash", "tool_input": {"command": command}}
    hit = guard.Guard({**payload, "agent_id": agent} if agent else payload, *guard.load_config(repo)).verdict()
    return ": ".join(hit) if hit else ""


def slop_hit(repo: Path, command: str) -> str:
    found = slop.bash_verdict(command, repo, slop.load_config(repo))
    return f"{found[0]}: {found[2]}" if found else ""


def guard_refuses(repo: Path, command: str, rule: str, agent: str = "") -> None:
    hit = guard_hit(repo, command, agent)
    check(f"guard refuses {rule} in {command!r}{' from a subagent' if agent else ''}", hit.startswith(rule), hit)


def guard_allows(repo: Path, command: str, agent: str = "") -> None:
    hit = guard_hit(repo, command, agent)
    check(f"guard allows {command!r}{' from a subagent' if agent else ''}", hit == "", hit)


def slop_refuses(repo: Path, command: str) -> None:
    hit = slop_hit(repo, command)
    check(f"slopstop refuses {command!r}", hit.startswith("gate-bypass"), hit)


def slop_allows(repo: Path, command: str) -> None:
    hit = slop_hit(repo, command)
    check(f"slopstop allows {command!r}", hit == "", hit)


def test_hash_inside_word(repo: Path) -> None:
    """A `#` starts a comment only where a word could start."""
    for before in ("echo a#; ", "echo a#b && ", "echo http://host/page#part; ", "echo $#; ", "echo ${#name}; ",
                   "name=a#b; ", 'echo "a"#; ', "echo ''#; ", "echo a\\ #; ", "echo \\##; "):
        guard_refuses(repo, before + PUSH, "destructive-git")
    for before in ("echo a#; ", "echo issue#12 && "):
        slop_refuses(repo, before + NO_VERIFY)
    guard_refuses(repo, "echo a#; cat .env", "secret")
    for command in (f"echo a # ; {PUSH}", f"echo a;# {PUSH}", f"# {PUSH}", f"echo a\t#b; {PUSH}",
                    f"true &&# {PUSH}", "echo a#b; git status"):
        guard_allows(repo, command)
    slop_allows(repo, f"git status # && {NO_VERIFY}")


def test_hooks_path(repo: Path) -> None:
    """git config keys have no case: every spelling of core.hooksPath moves the hooks."""
    for command in ("git config core.hooksPath /tmp", "git config core.hookspath /tmp",
                    "git config CORE.HOOKSPATH /tmp", "git config Core.HooksPath .nohooks",
                    "git config --global core.hooksPath /dev/null", "git config --local core.hooksPath ''",
                    "git config set core.hooksPath /tmp", "git config --add core.hooksPath /tmp",
                    "git config --replace-all core.hooksPath /tmp", "git -C . config core.hooksPath /tmp",
                    "git status && git config core.hooksPath /tmp", "bash -c 'git config core.hooksPath /tmp'",
                    "git -c core.hooksPath=/tmp commit -m x", "git -c CORE.HOOKSPATH=/tmp commit -m x"):
        slop_refuses(repo, command)
    for command in ("git config --get core.hooksPath", "git config core.hooksPath", "git config user.name core",
                    "git config core.autocrlf false", "git config --list"):
        slop_allows(repo, command)


def test_hooks_path_one_step(repo: Path) -> None:
    """core.hooksPath set from a variable, unset, or lost with its section: the guard and slopstop both refuse."""
    for command in ("git --config-env=core.hooksPath=V commit -m x", "git --config-env core.hooksPath=V commit -m x",
                    "git --config-env=CORE.HOOKSPATH=V commit -m x", "git --config-env Core.HooksPath=V commit -m x",
                    "git -C . --config-env=core.hooksPath=V commit -m x",
                    "git --config-env=user.name=N --config-env=core.hooksPath=V commit -m x",
                    "git config --unset core.hooksPath", "git config --unset-all core.hooksPath",
                    "git config unset core.hooksPath", "git config unset --all core.hooksPath",
                    "git config --unset CORE.HOOKSPATH", "git config --global --unset core.hooksPath",
                    "git config --file .git/config --unset core.hooksPath", "git -C . config --unset core.hooksPath",
                    "git config --remove-section core", "git config --remove-section CORE",
                    "git config --local --remove-section core", "git config remove-section core",
                    "git config --rename-section core x", "git config rename-section core x",
                    "git status && git config --unset core.hooksPath", "bash -c 'git config --unset core.hooksPath'"):
        guard_refuses(repo, command, "destructive-git")
        guard_refuses(repo, command, "destructive-git", agent="a1")
        slop_refuses(repo, command)
    for command in ("git config --get core.hooksPath", "git config get core.hooksPath", "git config core.hooksPath",
                    "git config --get-all core.hooksPath", "git config --list", "git config --unset user.name",
                    "git config --unset-all user.name", "git config unset user.name", "git config --unset core.autocrlf",
                    "git config --unset user.name core.hooksPath", "git config --remove-section alias",
                    "git config remove-section alias", "git config --remove-section core.x",
                    "git config --rename-section alias core", "git config user.name core",
                    "git --config-env=user.name=N commit -m x", "git --config-env user.name=N commit -m x",
                    "git --config-env=user.name=core.hooksPath commit -m x",
                    "git commit -m '--config-env=core.hooksPath=V'", "git log --grep core.hooksPath"):
        guard_allows(repo, command)
        guard_allows(repo, command, agent="a1")
        slop_allows(repo, command)


def test_encoded_merge_path(repo: Path, work: Path) -> None:
    """An encoded path to the merge API gets the merge guard's verdict on the plain one."""
    put = "gh api -X PUT "
    plain = put + "repos/o/r/pulls/3/merge"
    encoded = [put + path for path in (
        "repos/o/r/pulls/3/%6Derge", "repos/o/r/pulls/3/%6derge", "repos/o/r/pulls/3/merg%65",
        "repos/o/r/%70ulls/3/merge", "repos/o/r/pulls%2F3%2Fmerge", "repos/o/r/pulls%2f3%2fmerge",
        "repos/o/r/pull%73/3/merge", "repos/o/r/pulls/%33/merge", "%72epos/o/r/pulls/3/merge",
        "https://api.github.com/repos/o/r/pulls/3/%6Derge", "repos/o/r/pulls/3/%6Derge?x=%20")]
    encoded.append("gh api repos/o/r/pulls/3/%6Derge -X PUT")
    encoded.append(put + "-f note=repos/x/y/pulls/9/merge repos/o/r/pulls/3/%6Derge")
    offline = work / "no-gh"
    offline.mkdir()
    (offline / "gh").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (offline / "gh").chmod(0o755)
    path = os.environ["PATH"]
    os.environ["PATH"] = f"{offline}{os.pathsep}{path}"
    try:
        for agent in ("", "a1"):
            expected = guard_hit(repo, plain, agent)
            guard_refuses(repo, plain, "merge-guard", agent)
            for command in encoded:
                hit = guard_hit(repo, command, agent)
                check(f"{command!r} is judged like the plain path{' from a subagent' if agent else ''}", hit == expected, hit)
        for command in (plain, *encoded):
            call = SH.parse(command)[0]
            named = guard.Guard.merged_pr(call), guard.Guard.merged_repo(call)
            check(f"the merge guard reads pull request and repository from {command!r}", named == ("3", "o/r"), named)
    finally:
        os.environ["PATH"] = path
    # decoded once, as GitHub does: what is left is no merge path
    twice = put + "repos/o/r/pulls/3/%256Derge"
    guard_allows(repo, twice)
    guard_refuses(repo, twice, "github-write", agent="a1")
    guard_allows(repo, put + "repos/o/r/pulls/3/update-branch")
    for command in ("gh api repos/o/r/pulls/3", "gh api 'repos/o/r/contents/a?ref=x%20y'",
                    "gh api 'repos/o/r/issues?q=%2Fpulls%2F3%2Fmerge'",
                    "gh api repos/o/r/issues/1/comments -f body='see /pulls/3/%6Derge'"):
        guard_allows(repo, command)
        guard_allows(repo, command, agent="a1")


def test_encoded_api_path(repo: Path) -> None:
    """GitHub decodes a `gh api` path before it routes it, so the guard judges the decoded one."""
    refused = ["gh api -X POST repos/o/r/%6Derges -f base=main -f head=claude/x",
               "gh api repos/o/r/merge%73 -f base=main -f head=claude/x",
               "gh api -X POST %72epos/o/r/merges -f base=main -f head=claude/x",
               "gh api -X POST https://api.github.com/repos/o/r/%6derges -f base=main -f head=claude/x",
               "gh api -X PATCH repos/o/r/git/refs/heads/%6Dain -f sha=abc",
               "gh api -X DELETE repos/o/r/git/%72efs/heads/main",
               "gh api -X PATCH repos/o/r/git/refs%2Fheads%2Fmain -f sha=abc",
               "gh api -X DELETE repos/o/r/git/refs/heads/dev%65lop"]
    for command in refused:
        guard_refuses(repo, command, "github-write")
        guard_refuses(repo, command, "github-write", agent="a1")
    for command in ("gh api %67raphql -f query='mutation{mergeBranch(input:{}){clientMutationId}}'",
                    "gh api graph%71l -f query='mutation{mergePullRequest(input:{}){clientMutationId}}'"):
        guard_refuses(repo, command, "github-write")
        guard_refuses(repo, command, "github-write", agent="a1")
    guard_allows(repo, "gh api -X DELETE repos/o/r/git/refs/heads/claude%2Fx")
    for command in ("gh api repos/o/r/%70ulls -f title=t -f head=claude/x -f base=main",
                    "gh api -X PATCH repos/o/r/pulls/%35 -F body=@b.md",
                    "gh api repos/o/r/issues/5/%63omments -f body=x",
                    "gh api 'repos/o/r/contents/a%20b?ref=main'", "gh api repos/o/r/git/refs/heads/%6Dain"):
        guard_allows(repo, command, agent="a1")


def test_dirty_tree_reruns_gate(repo: Path, work: Path) -> None:
    """A pass is reused only for the same clean commit."""
    logs, runs = work / "logs", work / "gate-runs"
    logs.mkdir()
    script = work / "gate.py"
    script.write_text(f"open({str(runs)!r}, 'a').write('x')\n", encoding="utf-8")

    def ran(name: str) -> None:
        """The gate runs, and passes, on two calls in a row."""
        before = len(runs.read_text())
        results = [gates.run_gate("t", f"{sys.executable} {script}", repo, logs, 60) for _ in range(2)]
        count = len(runs.read_text()) - before
        check(f"a gate runs every time on a tree with {name}", results == [None, None] and count == 2,
              (results, count))

    def reused(name: str, expected: int) -> None:
        before = len(runs.read_text()) if runs.exists() else 0
        results = [gates.run_gate("t", f"{sys.executable} {script}", repo, logs, 60) for _ in range(2)]
        count = len(runs.read_text()) - before
        check(f"a gate runs {'once' if expected else 'not at all'} {name}",
              results == [None, None] and count == expected, (results, count))

    reused("in two calls on a clean commit", 1)
    source = repo / "src" / "a.py"
    source.write_text("A = 2\n", encoding="utf-8")
    ran("an edited tracked file")
    git(repo, "add", "src/a.py")
    ran("a staged edit")
    git(repo, "reset", "-q")
    git(repo, "checkout", "-q", "src/a.py")
    new = repo / "new.py"
    new.write_text("B = 1\n", encoding="utf-8")
    ran("an untracked file")
    new.unlink()
    source.unlink()
    ran("a deleted tracked file")
    git(repo, "checkout", "-q", "src/a.py")
    git(repo, "mv", "src/a.py", "src/b.py")
    ran("a renamed file")
    git(repo, "mv", "src/b.py", "src/a.py")
    reused("back on the clean commit that already passed", 0)
    (repo / ".claude" / "tmp").mkdir(parents=True, exist_ok=True)
    (repo / ".claude" / "tmp" / "note").write_text("x", encoding="utf-8")
    reused("when only an ignored file was added", 0)
    git(repo, "commit", "-q", "--allow-empty", "-m", "next")
    reused("in two calls on the next clean commit", 1)


def test_tab_heredoc(repo: Path) -> None:
    """`<<-` strips leading tabs from the end line, so what follows it is commands again."""
    heredocs = ["cat <<-EOF\n\thi\n\tEOF\n", "cat <<-'EOF'\n\thi\n\tEOF\n", 'cat <<-"EOF"\n\thi\n\tEOF\n',
                "cat <<- EOF\nhi\n\t\t\tEOF\n", "cat <<-\\EOF > notes.txt\n\thi\n\tEOF\n",
                "cat <<-A <<-B\n\tone\n\tA\n\ttwo\n\tB\n", "if true; then\n\tcat <<-EOF\n\thi\n\tEOF\nfi\n"]
    for heredoc in heredocs:
        guard_refuses(repo, heredoc + PUSH, "destructive-git")
        slop_refuses(repo, heredoc + NO_VERIFY)
    guard_refuses(repo, "cat <<-EOF\n\thi\n\tEOF\ncat .env", "secret")
    argvs = [c.argv for c in SH.parse("cat <<-EOF\n\tbody\n\tEOF\nrm x")]
    check("the reader reads the command after a tab-indented <<- end line", argvs == [["cat"], ["rm", "x"]], argvs)
    for command in (f"cat <<-EOF\n\t{PUSH}\n\tEOF\ngit status", f"cat <<-'EOF'\n\t{PUSH}\n\tEOF",
                    # without the dash, or indented with spaces, the line is body text and the heredoc stays open
                    f"cat <<EOF\n\tEOF\n{PUSH}\nEOF", f"cat <<-EOF\n  EOF\n{PUSH}\n\tEOF"):
        guard_allows(repo, command)


def test_attached_value(repo: Path) -> None:
    """A value attached to its option (`-mmsg`) takes nothing more; a detached one takes the next argument."""
    for args, shorts, positional in [(["-mmsg", "path"], set(), ["path"]), (["-m", "msg", "path"], set(), ["path"]),
                                     (["-amwip", "-n"], {"a", "n"}, []), (["-mmsg", "-v", "a", "b"], {"v"}, ["a", "b"]),
                                     (["-qm", "-n", "path"], {"q"}, ["path"])]:
        found = SH.options(args, "m")
        check(f"options reads {args} as flags {sorted(shorts)} and arguments {positional}",
              found == (shorts, [], positional), found)
    longs = SH.options(["-mmsg", "--no-verify"], "m")[1]
    check("options keeps a long option after an attached value", longs == ["--no-verify"], longs)
    for command in ('git commit -m"msg" --no-verify', "git commit -mmsg -n", "git commit -amwip --no-verify",
                    "git commit -Fmsg.txt -n", "git merge -mx --no-verify topic", "git rebase -Xtheirs --no-verify main",
                    "git push -oci.skip --no-verify origin claude/m"):
        slop_refuses(repo, command)
    for command in ('git commit -m"--no-verify"', "git commit -m --no-verify", "git commit -m -n",
                    "git commit -mn", "git commit -m msg -a"):
        slop_allows(repo, command)
    guard_refuses(repo, "git push -oci.skip --force origin claude/m", "destructive-git")
    guard_refuses(repo, "git push -oci.skip origin main", "destructive-git", agent="a1")
    guard_allows(repo, "git push -oci.skip origin claude/m", agent="a1")


def test_long_attached_value(repo: Path) -> None:
    """`--opt=value` holds its value, so the next option or target is still read."""
    for args, longs, positional in [(["--message=x", "--no-verify"], ["--message", "--no-verify"], []),
                                    (["--message=x", "path"], ["--message"], ["path"]),
                                    (["--message=", "-v", "a"], ["--message"], ["a"]),
                                    (["--message", "--no-verify", "path"], ["--message"], ["path"])]:
        found = SH.options(args, "m", ("--message",))
        check(f"options with a long value reads {args} as {longs} and arguments {positional}",
              found[1:] == (longs, positional), found)
    for command in ("git commit --message=x --no-verify", "git commit --message=x -n",
                    "git commit --file=m.txt --no-verify", "git merge --message=x --no-verify topic",
                    "git rebase --onto=main --no-verify topic",
                    "git push --push-option=ci.skip --no-verify origin claude/m"):
        slop_refuses(repo, command)
    for command in ("git commit --message=--no-verify", "git commit --message=x -a",
                    "git commit --message --no-verify"):
        slop_allows(repo, command)
    guard_refuses(repo, "cp --suffix=x .env y", "secret")
    guard_refuses(repo, "cp --target-directory=d .env", "secret")
    guard_allows(repo, "cp --suffix=x a.txt b.txt")


def test_comment_end(repo: Path) -> None:
    """A comment ends at its newline, and hides nothing before it."""
    for before in ("echo a # c\n", "# c\n", "echo a # c\n# d\n", "echo a # c \\\n", "true;# c\n"):
        guard_refuses(repo, before + PUSH, "destructive-git")
        slop_refuses(repo, before + NO_VERIFY)
    for after in (" # c", "  # to the end of the text", " # c\n", "\n# end"):
        guard_refuses(repo, PUSH + after, "destructive-git")
        slop_refuses(repo, NO_VERIFY + after)
    guard_allows(repo, f"echo a # c\ngit status # {PUSH}")
    slop_allows(repo, f"echo a # {NO_VERIFY}")


def test_hash_after_substitution(repo: Path) -> None:
    """A substitution is part of a word, so a `#` straight after it starts no comment."""
    for before in ("echo $(date)#; ", "echo `date`#; ", "cat <(date)#; ", "echo $((1+1))#; ", 'echo "$(date)"#; ',
                   "x=$(date)#y; "):
        guard_refuses(repo, before + PUSH, "destructive-git")
        slop_refuses(repo, before + NO_VERIFY)
    for command in (f"echo $(date) # ; {PUSH}", f"echo `date` # ; {PUSH}", f"(true)# ; {PUSH}",
                    "echo $(date)#; git status"):
        guard_allows(repo, command)


def test_attached_api_value(repo: Path) -> None:
    """`gh api -XPATCH` holds its value, so the argument after it is still the endpoint."""
    found = guard.gh_api_parts(["gh", "api", "-XPATCH", "repos/o/r"])
    check("gh_api_parts reads the endpoint after an attached method", found == ("repos/o/r", "PATCH", [], None), found)
    for command in ("gh api -XPATCH repos/o/r/git/refs/heads/main -f sha=a",
                    "gh api -XDELETE repos/o/r/git/refs/heads/main",
                    "gh api --method=PATCH repos/o/r/git/refs/heads/main -f sha=a",
                    "gh api -XPOST repos/o/r/merges -f base=main",
                    "gh api -fbase=main repos/o/r/merges",
                    "gh api -Haccept:x repos/o/r/merges -f base=main",
                    "gh api --raw-field=base=main repos/o/r/merges"):
        guard_refuses(repo, command, "github-write")
    guard_refuses(repo, "gh api -XPUT repos/o/r/contents/f -f message=m", "github-write", agent="a1")
    guard_allows(repo, "gh api -XGET repos/o/r/git/refs/heads/main")
    guard_allows(repo, "gh api -XDELETE repos/o/r/git/refs/heads/claude/x")
    guard_allows(repo, "gh api -XPATCH repos/o/r/pulls/5 -f title=t", agent="a1")


def test_only_passes_are_reused(repo: Path, work: Path) -> None:
    """A failed gate is not remembered, and a pass belongs to one command."""
    logs, runs = work / "pass-logs", work / "pass-runs"
    logs.mkdir()
    script = work / "outcome.py"
    script.write_text(f"import sys\nopen({str(runs)!r}, 'a').write('x')\nprint('ran 5 tests')\n"
                      "sys.exit(int(sys.argv[1]))\n", encoding="utf-8")

    def twice(name: str, code: int, passes: bool, expected: int, expect: str | None = None) -> None:
        before = len(runs.read_text()) if runs.exists() else 0
        command = f"{sys.executable} {script} {code}"
        results = [gates.run_gate("p", command, repo, logs, 60, expect=expect) for _ in range(2)]
        count = len(runs.read_text()) - before
        passed = [result is None for result in results]
        check(name, passed == [passes, passes] and count == expected, (passed, count))

    twice("a gate that exits non-zero runs again and fails again", 1, False, 2)
    twice("a gate that exits with another code runs again and fails again", 3, False, 2)
    twice("a gate whose expected text is missing runs again and fails again", 0, False, 2, "ran 9 tests")
    twice("a gate that shows its expected text runs once", 0, True, 1, "ran 5 tests")
    twice("a pass with one expected text is not reused for another", 0, False, 2, "ran 7 tests")
    twice("a passing command runs once", 0, True, 1)
    twice("a pass is not reused for a different command at the same commit", 2, False, 2)


def body(work: Path) -> None:
    started = time.monotonic()
    repo = make_repo(work)
    for test in (test_hash_inside_word, test_hooks_path, test_hooks_path_one_step, test_encoded_api_path, test_tab_heredoc,
                 test_attached_value, test_long_attached_value, test_comment_end, test_hash_after_substitution, test_attached_api_value):
        test(repo)
    test_encoded_merge_path(repo, work)
    test_dirty_tree_reruns_gate(repo, work)
    test_only_passes_are_reused(repo, work)
    check("the file ran in under 20 seconds", time.monotonic() - started < 20)


if __name__ == "__main__":
    sys.exit(run("gate-behaviour-", body, lambda: (t.passed, t.failed)))
