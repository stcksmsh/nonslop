"""Gate behaviour that bugs planted in the gate code showed untested (eval/gates/): where a `#` starts a comment,
the spellings of `core.hooksPath`, percent-encoded `gh api` paths, which trees may reuse a gate pass, where a
`<<-` heredoc ends, and what an option with its value attached consumes. Run: python3 tests/test_gate_behaviour.py
"""
import importlib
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


def body(work: Path) -> None:
    started = time.monotonic()
    repo = make_repo(work)
    for test in (test_hash_inside_word, test_hooks_path, test_encoded_api_path, test_tab_heredoc, test_attached_value):
        test(repo)
    test_dirty_tree_reruns_gate(repo, work)
    check("the file ran in under 20 seconds", time.monotonic() - started < 20)


if __name__ == "__main__":
    sys.exit(run("gate-behaviour-", body, lambda: (t.passed, t.failed)))
