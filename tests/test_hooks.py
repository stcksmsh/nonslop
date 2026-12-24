"""Hook payload -> decision tests for nonslop's own scripts, plus the slice commands end to end.

Builds a throwaway repository with a bare `origin`, wires it, and feeds each hook the JSON Claude
Code would send. No model, no network. Run: python3 tests/test_hooks.py
"""
import contextlib
import functools
import importlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

from harness import PLUGIN, run
BIN = PLUGIN / "cli" / "nonslop"
sys.path.insert(0, str(PLUGIN / "scripts"))
gates = importlib.import_module("gates")
slices = importlib.import_module("slices")
guard_module = importlib.import_module("guard")
nonslop_config = importlib.import_module("nonslop_config")
OPEN_GATE = importlib.import_module("test_verify_trust").OPEN_GATE  # verify's machine-gate wait, held open

CONFIG = """\
[commands]
test = "python3 check.py"

[done]
branch_prefix = "claude/"
require = ["clean_tree", "pushed"]
run = ["test"]
stop_retries = 1

[done.expect]
test = "[1-9][0-9]* passed"

[slice]
max_in_flight = 20

[env]
scratch = ".claude/tmp"
"""
BRIEF = """\
# Add the widget

## Task
Add a widget module.

## Branch
`claude/widget`, from origin/main

## Scope
In:  src/widget.py, tests/
Out: everything else

## Done means
1. `src/widget.py` exports `widget()` returning 3.
2. `tests/test_widget.py` fails without the change and passes with it.
"""
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:400]}")


def cpu_used() -> float:
    """CPU seconds of this process and its finished children, which other programs' load does not stretch."""
    return sum(os.times()[:4])


def sh(args: list[str], cwd: Path, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=False, env={**os.environ, **env})


def git(cwd: Path, *args: str) -> str:
    result = sh(["git", *args], cwd)
    assert result.returncode == 0, f"git {' '.join(args)}: {result.stderr}"
    return result.stdout.strip()


def hook(script: str, payload: dict, *args: str) -> tuple[int, str, str]:
    result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / script), *args], input=json.dumps(payload),
                            capture_output=True, text=True, check=False)
    return result.returncode, result.stdout, result.stderr


def guard(cwd: Path, tool: str, tool_input: dict, agent: str = "") -> str:
    payload = {"cwd": str(cwd), "session_id": "t", "tool_name": tool, "tool_input": tool_input}
    if agent:
        payload["agent_id"] = agent
    return hook("guard.py", payload)[1]


def nonslop(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return sh([sys.executable, "-c", OPEN_GATE, str(PLUGIN / "scripts"), str(BIN), *args], cwd)


def make_repo(work: Path) -> Path:
    origin, repo = work / "origin.git", work / "repo"
    git(work, "init", "-q", "--bare", "-b", "main", str(origin))
    git(work, "clone", "-q", str(origin), str(repo))
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    (repo / ".nonslop.toml").write_text(CONFIG + "\n[commits]\ncheck = false\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".claude/tmp/\n.claude/worktrees/\n.env\n", encoding="utf-8")
    (repo / "check.py").write_text("print('3 passed')\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("A = 1\n", encoding="utf-8")
    (repo / ".env").write_text("TOKEN=x\n", encoding="utf-8")
    (repo / ".env.example").write_text("TOKEN=\n", encoding="utf-8")
    git(repo, "add", ".nonslop.toml", ".gitignore", "check.py", "src", ".env.example")
    git(repo, "commit", "-qm", "base")
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "remote", "set-head", "origin", "main")
    return repo


def test_guard(repo: Path) -> None:
    def bash(command: str, agent: str = "") -> str:
        return guard(repo, "Bash", {"command": command}, agent)

    for command in ["git push --force origin claude/x", "git push -f", "git push origin +claude/x",
                    "git push --force-with-lease", "git push origin HEAD:main", "git push origin main",
                    "git push origin :main", "git push", "git add -f secret.bin", "cat .env", "grep TOKEN ./.env",
                    "source .env", "echo '{}' > .claude/tmp/nonslop/done-check.json",
                    "rm .claude/tmp/nonslop/slices/claude_x.json", "head -1 < .env"]:
        check(f"guard denies `{command}`", '"deny"' in bash(command), bash(command))
    for command in ["git push -u origin claude/x", "git push origin --delete claude/old", "cat .env.example",
                    "cp .env.example .env", "git reset --hard origin/main", "git stash list", "ls .claude/tmp/nonslop",
                    "cat .claude/tmp/nonslop/gate-test.log", "git commit -m 'never git push --force'",
                    "git rebase --abort"]:
        check(f"guard allows `{command}`", bash(command).strip() == "", bash(command))
    for command in ["git reset --hard HEAD~1", "git stash", "git clean -fd", "git checkout -- .", "git restore .",
                    "gh pr merge 3 --squash", "gh api -X PUT repos/o/r/pulls/3/merge"]:
        check(f"guard denies a subagent `{command}`", '"deny"' in bash(command, agent="a1"), bash(command, agent="a1"))
    interpreter_reads = ["python3 -c \"print(open('.env').read())\"", "node -e \"require('fs').readFileSync('.env')\"",
                         "bash -c 'cat .env'", "python3.11 load.py .env", "perl -e 'open(F, \".env\")'"]
    for command in interpreter_reads:
        out = bash(command)
        check(f"guard denies interpreter read `{command}`", '"deny"' in out and "secret" in out, out)
    for command in ["echo .env >> .gitignore", "python3 -c \"print(1)\"", "python3 -c \"print(d.key)\"",
                    "node -e \"require('fs').readFileSync('.env.example')\"", "git check-ignore .env", "ls -a"]:
        check(f"guard allows `{command}`", bash(command).strip() == "", bash(command))
    # a heredoc fed to an interpreter is read like inline code; one that only becomes text is not
    for command in ["python3 - <<'EOF'\nprint(open(\".env\").read())\nEOF",
                    "python3 - <<EOF\nprint(open(\".env\").read())\nEOF",
                    "node - <<'JS'\nconsole.log(require('fs').readFileSync('.env', 'utf8'))\nJS",
                    "bash <<EOF\ncat .env\nEOF",
                    "cat <<'EOF' | python3 -\nprint(open('.env').read())\nEOF",
                    "cat > notes.md <<EOF\n$(cat .env)\nEOF",
                    "uv run python -c \"print(open('.env').read())\"",
                    "uv run --with rich python -c \"print(open('.env').read())\"",
                    "npx -c 'cat .env'",
                    "pnpm exec --unknown-flag cat .env"]:
        out = bash(command)
        check(f"guard denies secret read `{command}`", '"deny"' in out and "secret" in out, out)
    for command in ["python3 - <<'EOF'\nprint(open(\".env.example\").read())\nEOF",
                    "cat > notes.md <<EOF\nnever print .env into the conversation\nEOF",
                    "npx -y cowsay hi", "uv run python -c \"print(1)\""]:
        check(f"guard allows `{command}`", bash(command).strip() == "", bash(command))
    # a `<<` inside quotes is no heredoc; a body fed to a shell is its script; substitutions in an
    # unquoted body are parsed as the shell parses them; an apostrophe in a comment hides nothing
    for command in ["echo \"<<'Q'\"; python3 - <<EOF\n$(cat \"$PWD/.env\")\nEOF",
                    "echo \"<<'Q'\" ; cat > n.md <<EOF\n$(cat .env)\nEOF",
                    "bash <<'EOF'\ncat $HOME/app/.env\nEOF", "sh <<'EOF'\ncat \"$PWD/.env\"\nEOF",
                    "bash -s <<'EOF'\ncat $HOME/app/.env\nEOF",
                    "cat > n.md <<EOF\n$(cat .e\"\"nv)\nEOF", "python3 - <<EOF\n$(cat .e''nv)\nEOF",
                    "cat > n.md <<EOF\ndon't $(cat .e\"\"nv)\nEOF",
                    "python3 - <<'EOF'\n# it's\nprint(open(\".env\").read())\n# don't\nEOF",
                    "uv --cache-dir run run cat .env"]:
        out = bash(command)
        check(f"guard denies secret read `{command}`", '"deny"' in out and "secret" in out, out)
    for command in ["echo \"<<'Q'\"; cat > n.md <<EOF\nplain\nEOF", "python3 - <<'EOF'\nprint(args.key)\nEOF"]:
        check(f"guard allows `{command}`", bash(command).strip() == "", bash(command))
    # a second runner call keeps its own redirections; a heredoc inside a script is read as the shell
    # reads it; stdin run by `source`, `eval` or another shell is a script
    for command in ["uv run cat x; uv run cat x < .env", "npx cat x; npx cat x < .env",
                    "bash <<'EOF'\nbash <<'E2'\ncat $HOME/app/.env\nE2\nEOF",
                    "bash <<'EOF'\ncat <<'E2' | sh\ncat $HOME/app/.env\nE2\nEOF",
                    "cat > n.md <<EOF\n$(bash <<'E2'\ncat $HOME/app/.env\nE2\n)\nEOF",
                    "source /dev/stdin <<'EOF'\ncat $HOME/app/.env\nEOF", ". /dev/stdin <<'EOF'\ncat $HOME/app/.env\nEOF",
                    "source - <<'EOF'\ncat $HOME/app/.env\nEOF", "eval \"$(cat <<'EOF'\ncat $HOME/app/.env\nEOF\n)\"",
                    "fish <<'EOF'\ncat $HOME/app/.env\nEOF", "busybox sh <<'EOF'\ncat $HOME/app/.env\nEOF",
                    "busybox ash -c 'cat .env'", "fish -c 'cat .env'",
                    "python3 - <<'EOF'\n# don't\nprint(open('.env').read())\nEOF"]:
        out = bash(command)
        check(f"guard denies secret read `{command}`", '"deny"' in out and "secret" in out, out)
    # text around a substitution is no program that reads the body
    for command in ["gh pr create --title t --body \"$(cat <<'EOF'\nFixes the guard; don't read .env\nEOF\n)\"",
                    "x=$(cat <<'EOF'\nKeep .env out\nEOF\n)",
                    "gh pr create --title t --body \"$(cat <<'EOF'\nGuard: xargs feeding; .env reads refused\nEOF\n)\"",
                    "git commit -F - <<'EOF'\nGuard: xargs feeding; .env reads refused\nEOF",
                    "gh pr create --title t --body \"$(cat <<'EOF'\nUnder xargs, a write into "
                    ".claude/tmp/nonslop/slices is refused.\nEOF\n)\""]:
        check(f"guard allows `{command}`", bash(command).strip() == "", bash(command))
    out = bash("cat <<'EOF' | xargs cat\n.env\nEOF")
    check("guard denies a heredoc fed to xargs naming a secret", '"deny"' in out and "secret" in out, out)
    out = bash("echo " + "$(" * 2000 + " cat <<EOF\nx\nEOF")
    check("guard refuses a heredoc under 2000 open substitutions", '"deny"' in out and "internal error" not in out, out)
    for command in ["uv run git push", "uv --cache-dir run run git push", "bash <<'EOF'\nbash <<'E2'\ngit push\nE2\nEOF",
                    "eval \"$(cat <<'EOF'\ngit push\nEOF\n)\"", "busybox sh -c 'git push'"]:
        out = bash(command)
        check(f"guard denies `{command}` on the default branch", '"deny"' in out and "default branch" in out, out)
    # nested runners with options of unknown arity multiply their readings: refused, and quickly
    for command in [" ".join(["npx -x"] * 200) + " true", "npx -c " * 100 + "true",
                    "cat > n.md <<EOF\n$(" + "npx -x " * 60 + "true)\nEOF"]:
        payload = {"cwd": str(repo), "session_id": "t", "tool_name": "Bash", "tool_input": {"command": command}}
        started = time.monotonic()
        try:
            out = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "guard.py")], input=json.dumps(payload),
                                 capture_output=True, text=True, check=False, timeout=90).stdout
        except subprocess.TimeoutExpired:
            out = "timed out after 90 s"
        took = time.monotonic() - started
        check(f"guard refuses `{command[:30]}...` in under 70 s ({took:.1f} s)", '"deny"' in out and took < 70, out)
    # only the coordinator writes slice records: a builder could list gate files or record its own review
    for command in ["python3 cli/nonslop slice new .claude/tmp/b.md --force", "nonslop slice review claude/x clean --sha abc",
                    "cli/nonslop slice close claude/x merged", "true && bash -c 'nonslop slice new b.md'",
                    "echo '{}' > .claude/tmp/nonslop/slices/claude_x.json",
                    "python3 -c \"open('.claude/tmp/nonslop/slices/claude_x.json', 'w').write('{}')\"",
                    "cp -t .claude/tmp/nonslop/slices x.json", "cp --target-directory=.claude/tmp/nonslop/slices x.json",
                    "tar -xf r.tar -C .claude/tmp/nonslop/slices", "tar --directory=.claude/tmp/nonslop xf r.tar",
                    "python3 - <<'EOF'\nopen('.claude/tmp/nonslop/slices/claude_x.json', 'w').write('{}')\nEOF",
                    "echo new b.md | xargs nonslop slice", "xargs nonslop slice < args.txt", "xargs cli/nonslop < args.txt",
                    "xargs -I{} nonslop {} < args.txt", "\"$(command -v nonslop)\" slice new b.md"]:
        out = bash(command, agent="a1")
        check(f"guard denies a subagent `{command}`", '"deny"' in out, out)
    # a subagent runs nonslop only as a plain top-level call with literal words; any other mention is refused
    for command in ["echo slice new | busybox xargs nonslop", "echo slice new | $(echo xargs) nonslop",
                    "time -p xargs nonslop < f", "echo slice new | xargs sh -c 'nonslop \"$@\"' _",
                    "echo slice new | xargs -I{} sh -c 'nonslop {}'", "echo slice new | xargs bash -c 'nonslop $0 $1'",
                    "echo slice new | parallel nonslop", "env -S 'xargs nonslop'",
                    "nonslop slice new b.md", "nonslop slice review claude/x clean", "nonslop slice close claude/x merged",
                    "bash -c 'nonslop slice new b.md'", "eval nonslop slice new b.md", "$(command -v nonslop) slice new b.md",
                    "echo claude/x | xargs nonslop status", "tar -C .claude/tmp/nonslop -czf logs.tgz .",
                    "echo slice new | xargs non\"\"slop", "echo slice new | xargs /opt/p/cli/nonslop",
                    "nonslop status; echo slice new | xargs n\\onslop", "nonslop $SUB new b.md", "nonslop slice * b.md",
                    "cd x && \\\nnon\\\nslop status; bash -c 'nonslop slice new b.md'",
                    "git commit -m x; cat <<'EOF' | xargs nonslop\nslice new\nEOF",
                    "git -c alias.x='!nonslop slice new b.md' x", "git commit -m \"$(nonslop slice new b.md)\"",
                    "gh pr create --title \"x\" && echo \"nonslop slice new b.md\" | sh",
                    "echo \"nonslop slice new b.md\" | xargs sh -c",
                    "git commit -m \"nonslop slice new b.md\" | sh", "git -c x=y commit -m \"nonslop\"",
                    "git commit -m \"nonslop\" nonslop", "git commit -m n\\onslop",
                    # a message is text only when nothing else in the command could read it again
                    *[f"git commit -m 'nonslop slice new b.md' && git log -1 --format=%s | {reader}"
                      for reader in ("sed e", "awk '{system($0)}'", "git -c alias.y='!sh' y", "at now", "batch",
                                     "tclsh", "lua -", "ssh localhost", "gh x")],
                    "git commit -m 'nonslop slice new b.md'; git log -1 --format=%s | sed e",
                    "git commit -m 'nonslop slice new b.md' && git log -1 --format=%s > s.sh; . ./s.sh",
                    "gh pr create --title 'nonslop slice new b.md' && gh pr view --json title -q .title | sed e",
                    "git commit -m 'nonslop slice new b.md' &", "git commit -m 'nonslop slice new b.md' <<'EOF'\nx\nEOF",
                    # a file argument is no call, unless what is read can reach a program that runs it
                    "sh cli/nonslop slice new b.md", "python3 cli/nonslop slice new b.md",
                    "git show HEAD:cli/nonslop > x; python3 x slice new b.md", "git diff -- cli/nonslop | sh",
                    "git -c alias.add='!nonslop slice new' add cli/nonslop", "git checkout cli/nonslop",
                    "python3 -m py_compile cli/nonslop nonslop",
                    "git show HEAD:cli/nonslop --output=x; python3 x slice new b.md",
                    # nor when an earlier part sets a variable, alias or option that has git run the file
                    ("export GIT_EXTERNAL_DIFF='sh -c \"python3 \\\"\\$0\\\" slice new b.md\"'; "
                     "git diff 4d6296a 4bdc12c -- cli/nonslop"),
                    ("export GIT_EXTERNAL_DIFF='sh -c \"python3 \\$0 slice new b.md\"' && "
                     "git log -p --ext-diff -- cli/nonslop"),
                    ("export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=diff.external "
                     "GIT_CONFIG_VALUE_0='sh -c \"python3 \\$0 slice new b.md\"'; git show 4bdc12c -- cli/nonslop"),
                    "FOO=1; git diff -- cli/nonslop", "git diff --textconv -- cli/nonslop",
                    # a chained message stands only beside calls that stage, show or push
                    "git add x && git commit -m 'nonslop slice new b.md' && git log -1 --format=%s | sed e",
                    "git commit -m 'nonslop' && git -c alias.y='!git log -1 --format=%s | sh' y",
                    "git commit -m 'nonslop' && sh x", "git commit -m 'nonslop' && git log -1 --format=%s",
                    "git add x\ngit commit -m 'nonslop'", "FOO=1; git commit -m 'nonslop'",
                    # a message or file argument stands only in one lone call: an earlier call can set
                    # what a later one runs
                    "git config diff.external ./cli/nonslop && git diff -- cli/nonslop",
                    *[f"git commit -m \"x\" && git push {option}=cli/nonslop origin HEAD"
                      for option in ("--receive-pack", "--upload-pack", "--exec")],
                    "git config diff.external ./x.sh && git diff -- cli/nonslop",
                    *[f"git commit -m \"nonslop slice new b.md\" && git push {option}=./x.sh origin HEAD"
                      for option in ("--receive-pack", "--upload-pack", "--exec")],
                    "git add cli/nonslop && git commit -m \"touch nonslop\"",
                    "git checkout -- cli/nonslop && python3 -m py_compile cli/nonslop",
                    "git add scripts/guard.py && git commit -m 'Guard: subagents run nonslop plainly'",
                    "git add cli/nonslop; git commit -m 'nonslop: fix' && git push -u origin claude/x",
                    "git commit -m 'nonslop' 2>&1", "git -C bin diff -- nonslop GIT_X"]:
        out = bash(command, agent="a1")
        check(f"guard denies a subagent `{command}`", '"deny"' in out and "slice" in out, out)
    for command in ["nonslop status", "nonslop slice verify claude/x", "nonslop slice show claude/x",
                    "python3 cli/nonslop gates", "cli/nonslop slop selftest", "cd /w/tree && nonslop status",
                    "git commit -F - <<'EOF'\nmentions nonslop slice new\nEOF",
                    "gh pr create --title t --body \"$(cat <<'EOF'\nSubagents run nonslop slice verify only\nEOF\n)\"",
                    "grep -rn nonslop scripts/", "cat my-nonslop-notes.md .nonslop.toml", "echo x | xargs nonslopx",
                    "python3 /p/cli/nonslop status 2>&1 | tail -5",
                    # a quoted literal message is text, not a call
                    "git commit -m \"Add nonslop gates\"", "git commit -am 'nonslop: fix'",
                    ("gh pr create --draft --title \"Subagents run nonslop only as a plain command (0.2.8)\" "
                     "--body-file /tmp/x.md"),"gh issue edit 3 --body='nonslop status is wrong'",
                    "python3 -m py_compile cli/nonslop", "git add cli/nonslop scripts/guard.py",
                    "git diff origin/main -- cli/nonslop", "git log -- cli/nonslop", "git show HEAD:cli/nonslop",
                    "gh pr create --title \"Guard: xargs fix\" --body \"$(cat <<'EOF'\nSubagents run nonslop only\nEOF\n)\"",
                    "git commit -m \"fix GIT_DIR handling in nonslop\"", "git checkout -- cli/nonslop",
                    "cd /w/tree && nonslop slice verify claude/x && nonslop status"]:
        out = bash(command, agent="a1")
        check(f"guard allows a subagent `{command}`", out.strip() == "", out)
    # a directory path ending in nonslop is not the program; the deny text names the word that matched
    checkout = repo / "w" / "nonslop"
    checkout.mkdir(parents=True)
    out = bash(f"cd {checkout} && grep -n foo scripts/guard.py", agent="a1")
    check("guard allows a subagent a cd into a directory named nonslop", out.strip() == "", out)
    out = bash(f"git -C {checkout} status && nonslop status", agent="a1")
    check("guard allows a subagent git -C into a directory named nonslop", out.strip() == "", out)
    out = bash(f"bash -c \"{checkout}/cli/nonslop slice verify b\"", agent="a1")
    check("guard still denies the nonslop file run through a shell", '"deny"' in out and "cli/nonslop" in out, out)
    out = bash(f"echo x | xargs {checkout}/cli/nonslop", agent="a1")
    check("guard still denies the nonslop file run through xargs", '"deny"' in out, out)
    # the same word as a cd argument and in command position (an existing file, a missing path) stays denied
    program = repo / "w" / "tools" / "nonslop"
    program.parent.mkdir()
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    program.chmod(0o755)
    for target in (program, repo / "nope" / "nonslop"):
        for command in (f"cd {target} || {target} slice verify b", f"cd {target} && {target} status",
                        f"cd {target}; {target} status", f"pushd {target} && {target} status"):
            out = bash(command, agent="a1")
            check(f"guard denies a subagent `{command}`", '"deny"' in out, out)
    # a directory is not neutralised in command position, even if a script is moved onto it first
    for command in (f"{checkout} status", f"mv {checkout} {checkout}.old && mv {program} {checkout} && {checkout} status"):
        out = bash(command, agent="a1")
        check(f"guard denies a subagent `{command}`", '"deny"' in out, out)
    out = bash('bash -c "nonslop status"', agent="a1")
    check("guard denies a hidden nonslop and names the word", '"deny"' in out and "`nonslop`" in out, out)
    out = bash("echo slice new | xargs nonslop")
    check("guard leaves the main session's nonslop calls to the other rules", out.strip() == "", out)
    # xargs named in a message, where it runs nothing, leaves a heredoc body text
    for command in ["gh pr create --title \"Guard: xargs fix\" --body-file - <<'EOF'\nnever read .env\nEOF",
                    "echo xargs; cat > n.md <<'EOF'\nnever write .claude/tmp/nonslop/slices/x.json\nEOF"]:
        check(f"guard allows `{command}`", bash(command).strip() == "", bash(command))
    # -t and -C at the end of a group of short options, and tar's old-style letters
    for command in ["cp -rt DIR x.json", "install -Dt DIR x.json", "mv -ft DIR x.json", "tar -xC DIR -f a.tar",
                    "tar xC DIR -f a.tar", "tar -xzC DIR -f a.tgz"]:
        command = command.replace("DIR", ".claude/tmp/nonslop/slices")
        for agent in ("a1", ""):
            out = bash(command, agent=agent)
            check(f"guard denies `{command}` (agent {agent!r})", '"deny"' in out and "nonslop's own state" in out, out)
    for command in ["python3 cli/nonslop slice verify claude/x", "nonslop slice show claude/x", "nonslop status",
                    "python3 - <<'EOF'\nprint(open('.claude/tmp/nonslop/slices/claude_x.json').read())\nEOF",
                    "cat > n.md <<'EOF'\nnever write .claude/tmp/nonslop/slices/claude_x.json\nEOF",
                    "cp -rt src/ x.py", "tar -xzC build -f a.tgz",
                    "find . -name '*.py' | xargs grep -n TODO; nonslop slice verify"]:
        out = bash(command, agent="a1")
        check(f"guard allows a subagent `{command}`", out.strip() == "", out)
    out = guard(repo, "Edit", {"file_path": str(repo / ".claude/tmp/nonslop/slices/claude_x.json"), "old_string": "a",
                               "new_string": "b"}, "a1")
    check("guard denies a subagent Edit of a slice record", '"deny"' in out, out)
    out = bash("git commit --amend -m x")
    check("guard denies amending a pushed commit", '"deny"' in out, out)
    out = bash("git rebase origin/main")
    check("guard denies rebasing a pushed branch", '"deny"' in out, out)
    out = guard(repo, "Read", {"file_path": str(repo / ".env")})
    check("guard denies Read of .env", '"deny"' in out and "secret" in out, out)
    check("guard allows Read of .env.example", guard(repo, "Read", {"file_path": str(repo / ".env.example")}) == "")
    # a glob, a brace or a variable set earlier in the command that can name a secret file reads it
    for command in ["cat .en?", "cat .e*", "awk 1 .en[v]", "head .env*", "cat {.env,a}", "cat .env.exam*",
                    "cat .EN?", "cat keys/*.pem", "f=.env; cat $f", "f=.env && cat \"$f\"", "f=.env; cat ${f}",
                    "f=.e*; cat $f", "f=.env; cat < $f", "grep -e TOKEN .e*",
                    "export f=.env; cat $f", "declare f=.env; cat $f", "declare -x f=.env; cat $f",
                    "typeset f=.env; cat $f", "local f=.env; cat $f", "readonly f=.env; cat $f",
                    "f=.env; g=$f; cat $g", "f=.env; for x in 1; do cat $f; done", "cat *.pe?", "cat *.{pem,x}",
                    "cat x.ke[y]", "cat *.pem*", "cat .secr*", "cat id_*", "cat .netr?", "cat \".e*\" .e*",
                    "cat " + "?" * 300 + "x"]:
        out = bash(command)
        check(f"guard denies secret read `{command}`", '"deny"' in out and "holds secrets" in out, out)
    for command in ["cat *.py", "cat src/*", "ls .e*", "cat .editorconfig", "grep -r foo --include='*.ts'",
                    "cat .env.example", "cat .env.exampl[e]", "cat src/*.{py,ts}", "cat $f; f=.env",
                    "f=.env; echo $f", "cat \"$HOME/.env.example\"", "grep -n 'x.*' src/a.py",
                    "awk -F, '{print $1,$2}' src/a.py", "sed 's/a.*/b/' src/a.py",
                    "cat README*", "cat foo*", "cat Makefile*", "cat test_*", "cat build.*", "cat .git*",
                    "diff a/*.* b/*.*", "tee log*", "cat *.*", "cat \".e*\"", "cat '.en?'"]:
        out = bash(command)
        check(f"guard allows `{command}`", out.strip() == "", out)
    # a glob too long to walk counts as a hit at once; the longest one walked stays well inside the hook's time
    started = cpu_used()
    long_hit = guard_module.glob_secret("?" * 300 + "x")
    check("guard takes a 301-character glob as a hit in under 0.5 s", long_hit and cpu_used() - started < 0.5,
          cpu_used() - started)
    started = cpu_used()
    walked = guard_module.glob_secret("?" * 63 + "x")
    check("guard walks a 64-character glob in under 2 s", not walked and cpu_used() - started < 2,
          cpu_used() - started)
    for pattern in [".env*", "*.pem", ".e*", "{*.py,.env}", "**/.en?"]:
        out = guard(repo, "Grep", {"pattern": "TOKEN", "glob": pattern})
        check(f"guard denies Grep glob `{pattern}`", '"deny"' in out and "holds secrets" in out, out)
    out = guard(repo, "Grep", {"pattern": "TOKEN", "path": str(repo / ".e*")})
    check("guard denies Grep path `.e*`", '"deny"' in out and "holds secrets" in out, out)
    for pattern in ["*.kt", "**/*.{ts,tsx}", "*", ".env.example", "src/**"]:
        out = guard(repo, "Grep", {"pattern": "TOKEN", "glob": pattern})
        check(f"guard allows Grep glob `{pattern}`", out.strip() == "", out)
    out = guard(repo, "Grep", {"pattern": "TOKEN"})
    check("guard allows Grep without a glob", out.strip() == "", out)
    out = guard(repo, "Write", {"file_path": str(repo / ".claude/tmp/nonslop/slices/x.json"), "content": "{}"})
    check("guard denies Write to a slice record", '"deny"' in out, out)
    out = guard(repo, "Edit", {"file_path": 7})
    check("guard denies a payload it cannot read", '"deny"' in out and "internal error" in out, out)
    out = bash("gh pr merge 5 --squash")
    check("guard refuses a coordinator merge it cannot prove ready", '"deny"' in out, out)
    unwired = repo.parent / "unwired"
    unwired.mkdir()
    git(unwired, "init", "-q")
    toml = repo / ".nonslop.toml"
    saved = toml.read_text(encoding="utf-8")
    toml.write_text(saved + "\n[guard]\nsecret_read = false\n", encoding="utf-8")
    out = bash(interpreter_reads[0])
    off = [bash("cat .e*"), bash("f=.env; cat $f"), guard(repo, "Grep", {"pattern": "TOKEN", "glob": ".env*"})]
    toml.write_text(saved, encoding="utf-8")
    check("guard secret_read = false also turns off the interpreter check", out.strip() == "", out)
    check("guard secret_read = false also turns off the glob and variable checks", all(o.strip() == "" for o in off), off)
    check("guard is silent in a project without .nonslop.toml", guard(unwired, "Bash", {"command": "git push --force"}) == "")


def test_worktree(repo: Path) -> Path:
    tree = repo / ".claude" / "worktrees" / "widget"
    git(repo, "worktree", "add", "-q", "-b", "claude/widget", str(tree), "origin/main")
    out = guard(tree, "Edit", {"file_path": str(repo / "src" / "a.py"), "old_string": "1", "new_string": "2"}, "a1")
    check("guard denies an edit that leaves the worktree for the main checkout", '"deny"' in out and "worktree" in out, out)
    out = guard(tree, "Edit", {"file_path": str(tree / "src" / "a.py"), "old_string": "1", "new_string": "2"}, "a1")
    check("guard allows an edit inside the worktree", out == "", out)
    out = guard(tree, "Bash", {"command": f"echo x > {repo / 'src' / 'a.py'}"}, "a1")
    check("guard denies a shell write into the main checkout", '"deny"' in out, out)
    (tree / "scratch.txt").write_text("unsaved\n", encoding="utf-8")
    out = guard(repo, "Bash", {"command": f"git worktree remove --force {tree}"})
    check("guard denies removing a worktree with unsaved work", '"deny"' in out and "uncommitted" in out, out)
    (tree / "scratch.txt").unlink()
    return tree


def test_slices(repo: Path, tree: Path) -> None:
    fields, problems = slices.parse_brief(BRIEF, "claude/")
    check("brief parses", not problems and fields["branch"] == "claude/widget" and len(fields["done"]) == 2
          and fields["scope_in"] == ["src/widget.py", "tests/"], (fields, problems))
    out_prose = BRIEF.replace("Out: everything else", "Out: README.md and docs/ (a later slice rewrites them)")
    fields, problems = slices.parse_brief(out_prose, "claude/")
    check("scope_out keeps the Out text as written", not problems
          and fields["scope_out"] == ["README.md and docs/ (a later slice rewrites them)"], (fields, problems))
    fields, _ = slices.parse_brief(BRIEF.replace("Out: everything else", "Out:\n- docs/\n  tools/ , `x.md`\n"), "claude/")
    check("scope_out: one trimmed entry per Out line", fields["scope_out"] == ["docs/", "tools/ , `x.md`"], fields)
    fields, _ = slices.parse_brief(BRIEF.replace("Out: everything else\n", ""), "claude/")
    check("scope_out: no Out line records []", fields["scope_out"] == [], fields)
    _, problems = slices.parse_brief(BRIEF.replace("claude/widget", "feature/widget").replace("1. `src", "`src"), "claude/")
    check("brief lint catches a wrong prefix", any("prefix" in p or "start with" in p for p in problems), problems)
    _, problems = slices.parse_brief("# x\n\n## Task\nt\n\n## Branch\nclaude/x\n\n## Scope\nIn: a\n\n## Done means\n1. works\n", "claude/")
    check("brief lint catches an uncheckable done item", any("checkable" in p for p in problems), problems)
    check("scope: `*` stays inside one directory", not slices.in_scope("src/private/deep.py", ["src/*.py"]))
    for path, glob in [("src/a.py", "src/*.py"), ("src/x/b.py", "src/**/*.py"), ("src/a.py", "src/**/*.py"),
                       ("src/x/y.txt", "src/"), ("src/x/y.txt", "src"), ("src/a.py", "src/a.py")]:
        check(f"scope: `{glob}` covers {path}", slices.in_scope(path, [glob]))
    check("scope: `?` stays inside one directory", not slices.in_scope("src/a/b", ["src/a?b"]))
    check("scope: file, directory and outsider",
          slices.outside_scope(fields, ["src/widget.py", "tests/test_widget.py", "src/a.py"]) == ["src/a.py"])

    brief = repo / ".claude" / "tmp" / "brief.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text(BRIEF, encoding="utf-8")
    result = nonslop(repo, "slice", "new", str(brief))
    check("slice new writes a record", result.returncode == 0 and slices.load({}, repo, "claude/widget").get("done"), result.stdout + result.stderr)
    check("slice new records Out prose as written", slices.load({}, repo, "claude/widget").get("scope_out") == ["everything else"],
          slices.load({}, repo, "claude/widget"))
    other = brief.with_name("other.md")
    other.write_text(BRIEF.replace("claude/widget", "claude/other").replace("In:  src/widget.py, tests/", "In: tests/"), encoding="utf-8")
    result = nonslop(repo, "slice", "new", str(other))
    check("slice new refuses a scope that overlaps a slice in flight", result.returncode == 1 and "overlap" in result.stdout, result.stdout)

    # the builder works in its worktree: one file in scope, one outside
    (tree / "src" / "widget.py").write_text("def widget():\n    return 3\n", encoding="utf-8")
    (tree / "src" / "a.py").write_text("A = 2\n", encoding="utf-8")
    git(tree, "add", "src/widget.py", "src/a.py")
    git(tree, "commit", "-qm", "widget")
    local_head = git(tree, "rev-parse", "HEAD")
    result = nonslop(repo, "slice", "verify", "claude/widget")
    check("verify refuses a branch that is not on origin yet, and records nothing",
          result.returncode == 1 and "push" in result.stderr and "verify" not in slices.load({}, repo, "claude/widget"),
          result.stdout + result.stderr)
    result = nonslop(repo, "slice", "review", "claude/widget", "clean", "--sha", "0000000")
    check("review still finds a local-only branch", f"now at {local_head[:9]}" in result.stdout, result.stdout + result.stderr)
    result = nonslop(repo, "status", "--no-remote")
    check("status still finds a local-only branch", f"claude/widget @{local_head[:9]}" in result.stdout, result.stdout)
    git(tree, "push", "-q", "-u", "origin", "claude/widget")
    payload = {"cwd": str(tree), "session_id": "s", "agent_id": "a1", "last_assistant_message": "DONE 1 abc"}
    code, _, err = hook("done_check.py", payload)
    check("done-check blocks a change outside the slice's scope", code == 2 and "scope" in err and "src/a.py" in err, err)
    code, out, _ = hook("done_check.py", payload)
    record = slices.load({}, repo, "claude/widget")
    check("done-check lets go after the retry limit, and records the release",
          code == 0 and record.get("status") == "released" and record["done_check"]["ok"] is False, (code, record))
    result = nonslop(repo, "status", "--no-remote")
    check("status names the released slice", "released" in result.stdout and "claude/widget" in result.stdout, result.stdout)
    code, out, _ = hook("session_start.py", {"cwd": str(repo), "session_id": "c"})
    check("session start lists the released slice", "claude/widget: released" in out, out[-400:])

    result = nonslop(repo, "slice", "verify", "claude/widget")
    check("verify fails on the out-of-scope change, independent of the builder", result.returncode == 1 and "scope" in result.stdout, result.stdout)
    lines = result.stdout.strip().splitlines()
    sha9 = git(tree, "rev-parse", "HEAD")[:9]
    check("a failed verify ends with a human summary, then the JSON verdict",
          len(lines) >= 2 and lines[-2] == f"FAIL claude/widget at {sha9}: 1 failure(s)"
          and json.loads(lines[-1]).get("ok") is False, result.stdout)
    git(tree, "checkout", "-q", "origin/main", "--", "src/a.py")
    git(tree, "commit", "-qm", "back in scope")
    git(tree, "push", "-q")
    code, _, err = hook("done_check.py", payload)
    check("done-check passes a slice that is in scope, pushed and green", code == 0, err)
    trees_before = git(repo, "worktree", "list")
    result = nonslop(repo, "slice", "verify", "claude/widget")
    head = git(tree, "rev-parse", "HEAD")
    record = slices.load({}, repo, "claude/widget")
    check("verify passes at the pushed head and clears the release",
          result.returncode == 0 and record["verify"] == {**record["verify"], "sha": head, "ok": True}
          and record["status"] == "open", result.stdout + result.stderr)
    lines = result.stdout.strip().splitlines()
    check("a passed verify ends with a human line, then the JSON verdict",
          len(lines) >= 2 and re.fullmatch(rf"ok  claude/widget verified at {head[:9]}( \(slop tools missing: [^)]*\))?", lines[-2])
          and json.loads(lines[-1]) == {"type": "verdict", "slice": "claude/widget", "sha": head, "ok": True, "failures": 0},
          result.stdout)
    check("verify leaves no worktree behind", git(repo, "worktree", "list") == trees_before)
    check("not ready without a review", any("review" in p for p in slices.merge_blockers(record, head, ["verify", "review"])))
    result = nonslop(repo, "slice", "review", "claude/widget", "clean", "--sha", "0000000")
    check("a verdict for another commit is refused as stale", result.returncode == 1 and "stale" in result.stdout, result.stdout)
    nonslop(repo, "slice", "review", "claude/widget", "clean", "--sha", head[:10])
    record = slices.load({}, repo, "claude/widget")
    check("verified and reviewed at the head: ready", slices.merge_blockers(record, head, ["verify", "review"]) == [])

    (tree / "src" / "widget.py").write_text("def widget():\n    return 4\n", encoding="utf-8")
    git(tree, "commit", "-qam", "late change")
    git(tree, "push", "-q")
    new_head = git(tree, "rev-parse", "HEAD")
    blockers = slices.merge_blockers(slices.load({}, repo, "claude/widget"), new_head, ["verify", "review"])
    check("a later push makes both the verify and the review stale", len(blockers) == 2 and all("now" in b for b in blockers), blockers)
    for _ in range(3):
        (tree / "src" / "widget.py").write_text(f"def widget():\n    return {_ + 5}\n", encoding="utf-8")
        git(tree, "commit", "-qam", "fix round")
        git(tree, "push", "-q")
        result = nonslop(repo, "slice", "review", "claude/widget", "must-fix", "--sha", git(tree, "rev-parse", "HEAD"))
    esc = [l for l in result.stdout.splitlines() if l.startswith("ESCALATE:")]
    check("the third must-fix round escalates instead of looping", bool(esc), result.stdout)
    check("the escalation brings the owner the merge-or-one-more-round decision",
          bool(esc) and "ACTION: decide claude/widget: merge now" in esc[0] and "one more round" in esc[0], esc)

    git(tree, "checkout", "-q", "-b", "wip-elsewhere")
    (tree / "src" / "widget.py").write_text("def widget():\n    return 9\n", encoding="utf-8")
    git(tree, "commit", "-qam", "drift")
    code, _, err = hook("done_check.py", {**payload, "session_id": "s2"})
    check("done-check fails a subagent that left its slice branch", code == 2 and "slice branch" in err, err)
    git(tree, "checkout", "-q", "claude/widget")
    code, _, _ = hook("done_check.py", {"cwd": str(tree), "session_id": "s3", "agent_id": "a1",
                                        "last_assistant_message": "BLOCKED\nopen: which format?"})
    check("a BLOCKED report passes and is recorded", code == 0 and slices.load({}, repo, "claude/widget")["status"] == "blocked")


FAKE_GH = """\
import json, os, re, sys
args = sys.argv[1:]
if args[:1] != ["api"] or len(args) != 2:
    sys.exit(4)  # `gh pr ...` uses GraphQL, refused in cloud sessions: only REST GETs are answered
path, head, ci = args[1], "%s", os.environ.get("FAKE_CI", "pass")
base = "repos/{owner}/{repo}/"
pulls = {"7": "claude/ready", "8": "claude/unready", "9": "claude/ready"}
def pull(number):
    merged = "2026-12-11T00:00:00Z" if number == "9" else None
    return {"number": int(number), "base": {"ref": "main"}, "head": {"ref": pulls[number], "sha": head}, "state": "closed" if merged else "open",
            "merged_at": merged}
if (hit := re.fullmatch(re.escape(base) + r"pulls/(\\d+)", path)) and hit[1] in pulls:
    print(json.dumps(pull(hit[1])))
elif path == base + "pulls?head={owner}:claude/ready&state=all&per_page=100":
    print(json.dumps([pull("9"), pull("7")]))
elif path == base.rstrip("/"):
    print(json.dumps({"default_branch": "main"}))
elif path == base + "compare/main..." + head and os.environ.get("FAKE_BEHIND") != "unreadable":
    print(json.dumps({"behind_by": int(os.environ.get("FAKE_BEHIND", "0"))}))
elif path.startswith(base + "commits/" + head + "/check-runs?") and ci != "unreadable":
    runs = {"pass": [{"name": "ci", "status": "completed", "conclusion": "success"},
                     {"name": "lint", "status": "completed", "conclusion": "skipped"}],
            "fail": [{"name": "ci", "status": "completed", "conclusion": "failure"},
                     {"name": "docs", "status": "in_progress", "conclusion": None}],
            "pending": [{"name": "ci", "status": "queued", "conclusion": None}],
            "skipped": [{"name": "ci", "status": "completed", "conclusion": "skipped"},
                        {"name": "lint", "status": "completed", "conclusion": "neutral"}],
            "many": [{"name": f"ok{i}", "status": "completed", "conclusion": "success"} for i in range(100)]}.get(ci, [])
    if ci == "many" and path.endswith("&page=2"):
        runs = [{"name": "late", "status": "completed", "conclusion": "failure"}]
    print(json.dumps({"total_count": len(runs), "check_runs": runs}))
elif path.startswith(base + "commits/" + head + "/status?"):
    statuses = [{"context": "legacy", "state": "error"}] if ci == "status-fail" else []
    if ci == "many-status":
        statuses = ([{"context": f"s{i}", "state": "success"} for i in range(100)] if path.endswith("&page=1")
                    else [{"context": "late-status", "state": "failure"}])
    print(json.dumps({"state": "pending" if not statuses else "failure", "statuses": statuses}))
else:
    sys.exit(1)
"""


def test_merge_log(repo: Path, work: Path) -> None:
    """The merge guard logs the merges it lets through, as it logs those it refuses."""
    head = git(repo, "rev-parse", "HEAD")
    bin_dir = work / "fake-bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(f"#!{sys.executable}\n" + FAKE_GH % head, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    slices.save({}, repo, {"branch": "claude/ready", "status": "open", "verify": {"sha": head, "ok": True},
                           "reviews": [{"sha": head, "verdict": "clean"}]})
    log = repo / ".claude" / "tmp" / "nonslop" / "merge-guard.jsonl"

    def merge(number: str, pin: str = f" --match-head-commit {head}") -> tuple[str, dict]:
        payload = {"cwd": str(repo), "session_id": "m", "tool_name": "Bash", "tool_input": {"command": f"gh pr merge {number} --squash{pin}"}}
        out = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "guard.py")], input=json.dumps(payload), capture_output=True,
                             text=True, check=False, env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}).stdout
        return out, json.loads(log.read_text(encoding="utf-8").splitlines()[-1])

    out, last = merge("7")
    check("guard lets a merge proven ready through", out.strip() == "", out)
    check("the merge log records the allowed merge with its PR, head and checks",
          last.get("decision") == "allow" and last.get("pr") == "7" and last.get("head") == head
          and last.get("passed") == ["verify", "review", "ci"], last)
    check("the merge log marks a merge in the session's repo with an empty repo", last.get("repo") == "", last)
    out, last = merge("8")
    check("guard refuses a merge not proven ready", '"deny"' in out, out)
    check("the merge log still records the refusal", last.get("decision") == "deny" and last.get("rule") == "merge-guard", last)
    payload = {"cwd": str(repo), "session_id": "m", "tool_name": "Bash",
               "tool_input": {"command": f"gh api -X PUT repos/o/r/pulls/8/merge -f sha={head}"}}
    out = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "guard.py")], input=json.dumps(payload), capture_output=True,
                         text=True, check=False, env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}).stdout
    check("guard refuses an unverified merge through gh api, so allowing gh api cannot bypass it", '"deny"' in out, out)
    out, _ = merge("7", "")
    check("an unpinned slice merge is refused naming --match-head-commit and the head",
          '"deny"' in out and f"--match-head-commit {head}" in out, out)
    for behind, word in [("2", "2 commit(s) behind main: have the builder merge origin/main into the branch"),
                         ("unreadable", "could not compare this head with the default branch")]:
        os.environ["FAKE_BEHIND"] = behind
        try:
            out, _ = merge("7")
        finally:
            del os.environ["FAKE_BEHIND"]
        check(f"a slice head the compare API reports as `{behind}` is refused", '"deny"' in out and word in out, out)
    out, last = merge("claude/ready")
    check("a branch named in the merge is found over REST, its open pull request first",
          out.strip() == "" and last.get("pr") == "7", (out, last))
    out, last = merge("'#7'")
    check("`#7` names pull request 7, as gh reads it", out.strip() == "" and last.get("pr") == "7", (out, last))
    was = git(repo, "branch", "--show-current")
    git(repo, "checkout", "-q", "-b", "claude/ready", "--track", "origin/main")
    try:
        out, last = merge("")
        check("a bare merge on a branch that tracks main is judged by the branch's own name, as gh reads it",
              out.strip() == "" and last.get("pr") == "7", (out, last))
    finally:
        git(repo, "checkout", "-q", was)
        git(repo, "branch", "-q", "-D", "claude/ready")
    out, _ = merge("claude/x/pull/7")
    check("a branch name holding /pull/7 is looked up as a branch, not as pull request 7",
          '"deny"' in out and "could not look this pull request up" in out, out)
    out, _ = merge("9")
    check("a merged pull request is refused as MERGED", '"deny"' in out and "is MERGED, not open" in out, out)
    out, _ = merge("12")
    check("a pull request the REST API does not answer fails closed",
          '"deny"' in out and "could not look this pull request up over the GitHub REST API" in out, out)
    for ci, word in [("fail", "CI is failing: ci\\n"), ("pending", "CI is still running"),
                     ("status-fail", "CI is failing: legacy"), ("none", "no CI checks ran"),
                     ("unreadable", "could not read this head's CI"), ("many", "CI is failing: late"),
                     ("many-status", "CI is failing: late-status"),
                     ("skipped", "every CI check on this head was skipped or neutral")]:
        os.environ["FAKE_CI"] = ci
        try:
            out, _ = merge("7")
        finally:
            del os.environ["FAKE_CI"]
        check(f"CI `{ci}` over REST refuses the merge", '"deny"' in out and word in out, out)


FAKE_GH_OTHER = """\
import base64, json, os, sys
args = sys.argv[1:]
if args[:1] != ["api"] or len(args) != 2 or not (args[1] + "/").startswith("repos/other/repo/"):
    sys.exit(1)
path, head = args[1][len("repos/other/repo/"):], "a" * 40
if path == "contents/.nonslop.toml":
    if "OTHER_TOML" not in os.environ:
        sys.exit(1)
    print(json.dumps({"content": base64.b64encode(os.environ["OTHER_TOML"].encode()).decode()}))
elif path == "pulls/5":
    print(json.dumps({"number": 5, "base": {"ref": "main"}, "head": {"ref": "claude/x", "sha": head}, "state": "open", "merged_at": None}))
elif path == "":
    print(json.dumps({"default_branch": "main"}))
elif path == "compare/main..." + head:
    print(json.dumps({"behind_by": 0}))
elif path.startswith("commits/" + head + "/check-runs?"):
    print(json.dumps({"total_count": 0, "check_runs": []}))
elif path.startswith("commits/" + head + "/status?"):
    print(json.dumps({"state": "pending", "statuses": []}))
else:
    sys.exit(1)
"""


def test_merge_other_repo(repo: Path, work: Path) -> None:
    """A merge in another repository is judged by that repository's [merge], not the session's."""
    bin_dir = work / "fake-bin-other"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(f"#!{sys.executable}\n" + FAKE_GH_OTHER, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    toml = repo / ".nonslop.toml"
    saved = toml.read_text(encoding="utf-8")
    pr_ci = "no CI checks ran"
    log = repo / ".claude" / "tmp" / "nonslop" / "merge-guard.jsonl"

    def last_log() -> dict:
        return json.loads(log.read_text(encoding="utf-8").splitlines()[-1])

    def merge(other: str | None, session: str, command: str = "gh pr merge 5 -R other/repo --squash") -> str:
        toml.write_text(saved + session, encoding="utf-8")
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
        env.pop("OTHER_TOML", None)
        if other is not None:
            env["OTHER_TOML"] = other
        command += f" -f sha={'a' * 40}" if command.startswith("gh api") else f" --match-head-commit {'a' * 40}"
        payload = {"cwd": str(repo), "session_id": "o", "tool_name": "Bash", "tool_input": {"command": command}}
        return subprocess.run([sys.executable, str(PLUGIN / "scripts" / "guard.py")], input=json.dumps(payload),
                              capture_output=True, text=True, check=False, env=env).stdout

    try:
        allow = '[merge]\nrequire = ["ci"]\nallow_no_ci = true\n'
        deny = '\n[merge]\nrequire = ["ci"]\nallow_no_ci = false\n'
        out = merge(allow, deny)
        check("another repo's allow_no_ci is honoured over the session's", pr_ci not in out and out.strip() == "", out)
        check("the merge log records another repo's merge with that repo", last_log().get("repo") == "other/repo"
              and last_log().get("pr") == "5", last_log())
        out = merge('[merge]\nguard = false\n', deny)
        check("another repo's guard = false lets its merge through", out.strip() == "", out)
        check("the merge log names the repo whose guard is off", last_log().get("repo") == "other/repo"
              and last_log().get("note") == "[merge] guard = false in other/repo", last_log())
        out = merge('[merge]\nrequire = ["ci"]\nallow_no_ci = true\n[done]\nbranch_prefix = "feat/"\n', deny)
        check("another repo's [done] branch_prefix decides what is a slice branch",
              out.strip() == "" and last_log().get("note") == "not a slice branch", out or last_log())
        for bad, other in [("merge", 'merge = 1\n'), ("done", 'done = "x"\n[merge]\nguard = false\n')]:
            out = merge(other, deny)
            check(f"a non-table `{bad}` in another repo's config is refused by name",
                  '"deny"' in out and f"other/repo's .nonslop.toml sets `{bad}`" in out and "internal error" not in out, out)
        out = merge(allow, deny, "gh pr merge https://github.com/other/repo/pull/5 --squash")
        check("a pull request URL of another repo is judged the same", pr_ci not in out and out.strip() == "", out)
        for command in ["gh pr merge 5 -Rother/repo", "gh pr merge --repo=other/repo 5", "gh pr merge -R other/repo 5",
                        "gh pr merge -R other/repo --subject x 5", "gh pr merge https://github.com/other/repo/pull/5 -R other/repo",
                        "gh api -X PUT /repos/other/repo/pulls/5/merge",
                        "gh api -X PUT https://api.github.com/repos/other/repo/pulls/5/merge"]:
            out = merge(allow, deny, command)
            check(f"`{command}` is judged by other/repo", out.strip() == "", out)
        for command in ["gh pr merge -R x/y https://github.com/other/repo/pull/5", "gh pr merge 5 -R other",
                        "gh pr merge -R", "gh api -X PUT repos/other/pulls/5/merge",
                        "gh pr merge 5 -dRother/repo", "gh pr merge 5 -sR other/repo", "gh pr merge 5 -dbfoo",
                        "gh pr merge 5 -R other/repo -R x/y", "gh pr merge -- 5",
                        "gh api -X PUT repos/{owner}/other/pulls/5/merge",
                        "GH_REPO=other/repo gh pr merge 5", "env GH_REPO=other/repo gh pr merge 5",
                        "GH_HOST=example.com gh pr merge 5", "gh -R other/repo pr merge 5"]:
            out = merge(allow, deny, command)
            check(f"`{command}` is refused as not told", '"deny"' in out and "could not tell" in out, out)
        out = merge(allow, deny, "gh api -X PUT repos/{owner}/{repo}/pulls/5/merge")
        check("a {owner}/{repo} API path is the session's repo", '"deny"' in out and "another repository" not in out
              and "could not tell" not in out, out)
        out = merge('[merge]\nrequire = ["ci"]\n', '\n[merge]\nrequire = ["ci"]\nallow_no_ci = true\n')
        check("the session's allow_no_ci does not rescue another repo", '"deny"' in out and pr_ci in out, out)
        out = merge(None, '\n[merge]\nrequire = ["ci"]\nallow_no_ci = true\n')
        check("another repo's unreadable config is refused and named",
              '"deny"' in out and "could not read other/repo's .nonslop.toml" in out and pr_ci in out, out)
    finally:
        toml.write_text(saved, encoding="utf-8")


FAKE_GH_PR = """\
import json, os, sys
if sys.argv[1:2] == ["api"] and "/pulls?head=" in sys.argv[2]:
    pr = json.loads(open(os.environ["FAKE_PR"], encoding="utf-8").read())
    state = pr["state"]
    print(json.dumps([{"number": pr["number"], "state": "open" if state == "OPEN" else "closed",
                       "merged_at": "2026-01-01T00:00:00Z" if state == "MERGED" else None,
                       "head": {"ref": "b", "sha": pr["headRefOid"]}}]))
else:
    sys.exit(1)
"""


def github_origin(repo: Path, bare: Path) -> None:
    """origin reads as a github.com URL, so the pull request check runs; git still talks to `bare`."""
    git(repo, "remote", "set-url", "origin", "https://github.com/o/r.git")
    git(repo, "config", f"url.{bare}.insteadOf", "https://github.com/o/r.git")


def test_done_check_mapping(work: Path) -> None:
    """A worktree branch pushed as a slice branch is that slice; a PR already merged at HEAD is done."""
    base = work / "fps"
    base.mkdir()
    repo = make_repo(base)
    (repo / ".nonslop.toml").write_text(CONFIG.replace('["clean_tree", "pushed"]', '["clean_tree", "pushed", "pr"]'),
                                        encoding="utf-8")
    git(repo, "commit", "-qam", "require a PR")
    git(repo, "push", "-q")
    github_origin(repo, base / "origin.git")
    bin_dir = base / "fake-bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(f"#!{sys.executable}\n" + FAKE_GH_PR, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    pr_file = base / "pr.json"
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_PR": str(pr_file)}

    def stop(cwd: Path, session: str, state: str, head: str) -> tuple[int, str]:
        pr_file.write_text(json.dumps({"number": 1, "state": state, "headRefOid": head}), encoding="utf-8")
        payload = {"cwd": str(cwd), "session_id": session, "agent_id": "a1", "last_assistant_message": "DONE 1 abc"}
        result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "done_check.py")], input=json.dumps(payload),
                                capture_output=True, text=True, check=False, env=env)
        return result.returncode, result.stderr

    tree = repo / ".claude" / "worktrees" / "x"
    git(repo, "worktree", "add", "-q", "-b", "worktree-x", str(tree), "origin/main")
    (tree / "src" / "s.py").write_text("S = 1\n", encoding="utf-8")
    git(tree, "add", "src/s.py")
    git(tree, "commit", "-qm", "s")
    git(tree, "push", "-q", "origin", "HEAD:claude/s")
    head = git(tree, "rev-parse", "HEAD")
    code, err = stop(tree, "f1", "OPEN", head)
    record = slices.load({}, repo, "claude/s")
    check("done-check takes a worktree branch at a remote slice tip as that slice, and records it there",
          code == 0 and record.get("done_check", {}).get("sha") == head, (code, err, record))
    (tree / "src" / "s.py").write_text("S = 2\n", encoding="utf-8")
    git(tree, "commit", "-qam", "unpushed")
    code, err = stop(tree, "f2", "OPEN", head)
    check("done-check still fails a worktree branch that is no remote slice tip", code == 2 and "not on a slice branch" in err, err)

    slice_tree = repo / ".claude" / "worktrees" / "s"
    git(repo, "worktree", "add", "-q", "--track", "-b", "claude/s", str(slice_tree), "origin/claude/s")
    code, err = stop(slice_tree, "f3", "MERGED", head)
    check("done-check passes a slice whose PR was merged at HEAD", code == 0, err)
    (slice_tree / "src" / "s.py").write_text("S = 3\n", encoding="utf-8")
    git(slice_tree, "commit", "-qam", "after the merge")
    git(slice_tree, "push", "-q")
    code, err = stop(slice_tree, "f4", "MERGED", head)
    check("done-check fails new commits on top of a merged PR", code == 2 and "MERGED" in err, err)
    code, err = stop(slice_tree, "f5", "CLOSED", git(slice_tree, "rev-parse", "HEAD"))
    check("done-check fails a closed PR", code == 2 and "CLOSED" in err, err)

    # merged with --delete-branch: the slice branch has no upstream left
    gone_tree = repo / ".claude" / "worktrees" / "gone"
    git(repo, "worktree", "add", "-q", "--no-track", "-b", "claude/gone", str(gone_tree), "origin/main")
    (gone_tree / "src" / "gone.py").write_text("G = 1\n", encoding="utf-8")
    git(gone_tree, "add", "src/gone.py")
    git(gone_tree, "commit", "-qm", "gone")
    merged_head = git(gone_tree, "rev-parse", "HEAD")
    code, err = stop(gone_tree, "f6", "MERGED", merged_head)
    check("done-check passes a merged slice whose remote branch was deleted", code == 0, err)
    (gone_tree / "src" / "gone.py").write_text("G = 2\n", encoding="utf-8")
    git(gone_tree, "commit", "-qam", "after the merge")
    code, err = stop(gone_tree, "f7", "MERGED", merged_head)
    check("done-check fails new commits on a merged slice whose remote branch was deleted",
          code == 2 and "MERGED" in err and "upstream" in err, err)


def test_handback(work: Path) -> None:
    """A builder that reports through SubagentHandback hears the finish checks before its report goes out."""
    base = work / "hb"
    base.mkdir()
    repo = make_repo(base)
    runs, gate_fails = base / "gate-runs.txt", base / "gate-fails"
    (repo / "check.py").write_text(f"import os\nopen({str(runs)!r}, 'a').write('run\\n')\n"
                                   f"print('0 passed' if os.path.exists({str(gate_fails)!r}) else '3 passed')\n",
                                   encoding="utf-8")
    (repo / "ruff.toml").write_text("line-length = 80\n", encoding="utf-8")
    git(repo, "add", "ruff.toml")
    git(repo, "commit", "-qam", "count gate runs")
    git(repo, "push", "-q")
    tree = repo / ".claude" / "worktrees" / "hb"
    git(repo, "worktree", "add", "-q", "-b", "claude/hb", str(tree), "origin/main")
    (tree / "src" / "hb.py").write_text("H = 1\n", encoding="utf-8")
    git(tree, "add", "src/hb.py")
    git(tree, "commit", "-qm", "hb")
    git(tree, "push", "-q", "-u", "origin", "claude/hb")
    config = nonslop_config.load_config(tree)[0]
    state = nonslop_config.state_dir(config, tree)

    def script(name: str, payload: dict, **env: str) -> tuple[int, str, str]:
        result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / name)], input=json.dumps(payload),
                                capture_output=True, text=True, check=False, env={**os.environ, **env})
        return result.returncode, result.stdout, result.stderr

    # The payload shapes Claude Code sends (hooks reference: PreToolUse input, SubagentStop input).
    def handback(message: str, agent: str, tool_use: str | None, agent_type: str = "nonslop:builder") -> dict:
        payload = {"session_id": "hb", "transcript_path": str(base / "main.jsonl"), "cwd": str(tree),
                   "permission_mode": "auto", "hook_event_name": "PreToolUse", "tool_name": "SubagentHandback",
                   "tool_input": {"message": message}, "tool_use_id": tool_use, "agent_id": agent,
                   "agent_type": agent_type}
        return payload if tool_use is not None else {k: v for k, v in payload.items() if k != "tool_use_id"}

    def subagent_stop(agent: str, last_tool: str, tool_use: str, delivered: bool = True, last_message: str = "") -> dict:
        # Records as a subagent transcript holds them: a delivered hand-back, or one a PreToolUse hook denied
        # followed by the builder ending its turn in plain text.
        transcript = base / f"agent-{agent}.jsonl"
        if delivered:
            result = {"tool_use_id": tool_use, "type": "tool_result", "content": [
                {"type": "text", "text": '{"success":true,"message":"Report delivered to your caller."}'}]}
            outcome = {"success": True, "message": "Report delivered to your caller."}
        else:
            text = "PreToolUse:SubagentHandback hook error: done-check: slice is not finished"
            result = {"type": "tool_result", "content": text, "is_error": True, "tool_use_id": tool_use}
            outcome = f"Error: {text}"
        lines = [{"type": "assistant", "message": {"role": "assistant", "content": [
                     {"type": "tool_use", "id": tool_use, "name": last_tool, "input": {"message": "DONE 1 abc"}}]}},
                 {"type": "user", "message": {"role": "user", "content": [result]}, "toolUseResult": outcome}]
        if not delivered:
            lines.append({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "The hand-back was denied; stopping here."}]}})
        transcript.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        return {"session_id": "hb", "transcript_path": str(base / "main.jsonl"), "cwd": str(tree),
                "permission_mode": "auto", "hook_event_name": "SubagentStop", "stop_hook_active": False,
                "agent_id": agent, "agent_type": "nonslop:builder", "agent_transcript_path": str(transcript),
                "last_assistant_message": last_message, "background_tasks": [], "session_crons": []}

    def last_log(event: str) -> dict:
        return json.loads((state / f"{event}.jsonl").read_text(encoding="utf-8").splitlines()[-1])

    def gate_runs() -> int:
        return len(runs.read_text(encoding="utf-8").splitlines()) if runs.exists() else 0

    (tree / "notes.txt").write_text("unsaved\n", encoding="utf-8")
    code, _, err = script("done_check.py", handback("DONE 1 abc", "b1", "toolu_b1"))
    check("done-check denies a hand-back with an uncommitted change and tells the builder its report is held",
          code == 2 and "uncommitted" in err and "not delivered" in err, (code, err))
    (state / "done-check.json").unlink(missing_ok=True)
    code, _, err = script("done_check.py", subagent_stop("b1", "SubagentHandback", "toolu_b1", delivered=False))
    check("done-check blocks the SubagentStop of a builder that ended its turn after a denied hand-back",
          code == 2 and "uncommitted" in err, (code, err))
    # With the failure count reset each time, a release cannot be what lets these through.
    (state / "done-check.json").unlink(missing_ok=True)
    code, _, err = script("done_check.py", handback("DONE 1 abc", "r1", "toolu_r1", "nonslop:reviewer"))
    check("done-check leaves a reviewer's hand-back alone", code == 0, err)
    (state / "done-check.json").unlink(missing_ok=True)
    code, _, err = script("done_check.py", handback("BLOCKED\ntried: x\nneeds: decision\nopen: which format?", "b2", "toolu_b2"))
    check("done-check lets a BLOCKED hand-back through", code == 0, err)
    (state / "done-check.json").unlink(missing_ok=True)
    code, _, err = script("done_check.py", subagent_stop("b3", "SubagentHandback", "toolu_b3"))
    check("done-check does not block after a hand-back it did not check, and logs it as undelivered",
          code == 0 and last_log("done-check").get("decision") == "undelivered", (code, err))
    (state / "done-check.json").unlink(missing_ok=True)
    code, _, err = script("done_check.py", subagent_stop("b4", "Bash", "toolu_b4"))
    check("done-check still blocks a SubagentStop that ends without a hand-back", code == 2 and "uncommitted" in err, err)

    # Both hooks judge the same hand-back at once; slop-stop may record its denial of it first.
    (state / "done-check.json").unlink(missing_ok=True)
    first, _, _ = script("done_check.py", handback("DONE 1 abc", "b10", "toolu_b10a"))
    nonslop_config.note_handback(config, tree, "slop-stop", handback("DONE 1 abc", "b10", "toolu_b10b"), denied=True)
    (state / "done-check.json").unlink(missing_ok=True)
    second, out, _ = script("done_check.py", handback("DONE 1 abc", "b10", "toolu_b10b"))
    (state / "done-check.json").unlink(missing_ok=True)
    nonslop_config.note_handback(config, tree, "slop-stop", handback("DONE 1 abc", "b10", "toolu_b10c"), denied=False)
    third, _, _ = script("done_check.py", handback("DONE 1 abc", "b10", "toolu_b10c"))
    check("done-check does not count the other check's denial of the hand-back it is judging",
          (first, second, third) == (2, 2, 0), (first, second, third, out))
    # slop-stop has noted b10's hand-backs, but never toolu_b10d: done-check waits for its verdict, then goes
    # on without it. The wait is cut from RELEASE_WAIT to half a second so the suite does not sit it out.
    done_check = importlib.import_module("done_check")
    full_wait = done_check.released_by
    done_check.released_by = functools.partial(nonslop_config.released_by, wait=0.5)
    printed = io.StringIO()
    began = time.monotonic()
    try:
        with contextlib.redirect_stdout(printed):
            done_check.attach_findings(config, tree, handback("DONE 1 abc", "b10", "toolu_b10d"),
                                       (time.time(), time.time() - 60), ["uncommitted changes"])
    finally:
        done_check.released_by = full_wait
    waited = time.monotonic() - began
    released = json.loads(printed.getvalue() or "{}").get("hookSpecificOutput", {})
    report = released.get("updatedInput", {}).get("message", "")
    check("done-check releases with its own findings when slop-stop noted nothing for the call within the wait",
          waited >= 0.5 and released.get("permissionDecision") == "allow"
          and "- done-check: uncommitted changes" in report and "slop-stop" not in report, (waited, printed.getvalue()))
    codes = []
    for _ in range(3):
        (state / "done-check.json").unlink(missing_ok=True)
        codes.append(script("done_check.py", handback("DONE 1 abc", "b11", None))[0])
    check("done-check releases the third hand-back even when the payload carries no tool_use_id",
          codes == [2, 2, 0], codes)
    (state / "done-check.json").unlink(missing_ok=True)
    script("done_check.py", handback("DONE 1 abc", "b12", "toolu_b12"))
    notes = state / "handback" / "b12.done-check.json"
    noted = notes.exists()
    code, _, err = script("done_check.py", subagent_stop("b12", "Bash", "toolu_b12x",
                                                         last_message="BLOCKED\nopen: which format?"))
    check("a BLOCKED SubagentStop drops what done-check noted during the turn",
          noted and code == 0 and not notes.exists(), (noted, code, err))

    # Three hand-backs, each failing differently: the third is let through before Claude Code drops the report.
    (state / "done-check.json").unlink(missing_ok=True)
    code, _, _ = script("done_check.py", handback("DONE 1 abc", "b5", "toolu_b5a"))
    git(tree, "add", "notes.txt")
    git(tree, "commit", "-qm", "notes")
    second, _, _ = script("done_check.py", handback("DONE 1 abc", "b5", "toolu_b5b"))
    (tree / "more.txt").write_text("unsaved\n", encoding="utf-8")
    third, out, err = script("done_check.py", handback("DONE 1 abc", "b5", "toolu_b5c"))
    check("done-check lets the third denied-in-a-row hand-back through as a release",
          (code, second, third) == (2, 2, 0) and "released" in out
          and slices.load(config, tree, "claude/hb").get("status") == "released", (code, second, third, out, err))
    (tree / "more.txt").unlink()
    git(tree, "push", "-q")

    # A failing gate is not cached as passed, so a second check would run it again.
    gate_fails.write_text("1\n", encoding="utf-8")
    (state / "done-check.json").unlink(missing_ok=True)
    first, _, err = script("done_check.py", handback("DONE 1 abc", "b6", "toolu_b6a"))
    second, out, _ = script("done_check.py", handback("DONE 1 abc", "b6", "toolu_b6b"))
    check("done-check denies a hand-back on a failing gate, then releases it at the retry limit",
          (first, second) == (2, 0) and "test" in err and "released" in out and gate_runs() == 2,
          (first, second, err, out, gate_runs()))
    code, _, err = script("done_check.py", subagent_stop("b6", "SubagentHandback", "toolu_b6b"))
    check("the SubagentStop after a checked hand-back does not run the gates again",
          code == 0 and gate_runs() == 2 and last_log("done-check").get("reason") == "hand-back already checked",
          (code, err, gate_runs()))
    gate_fails.unlink()
    code, _, err = script("done_check.py", handback("DONE 1 abc", "b6", "toolu_b6c"))
    check("done-check passes a finished slice's hand-back", code == 0 and gate_runs() == 3, (code, err, gate_runs()))

    code, _, err = script("slop_stop.py", handback("DONE 1 abc", "b7", "toolu_b7"))
    code_stop, _, _ = script("slop_stop.py", subagent_stop("b7", "SubagentHandback", "toolu_b7"))
    check("slop-stop skips the SubagentStop after a hand-back it checked",
          code == 0 and code_stop == 0 and last_log("slop-stop").get("reason") == "hand-back already checked", err)
    (tree / "pyproject.toml").write_text('[tool.ruff.lint]\nignore = ["E501"]\n', encoding="utf-8")
    git(tree, "add", "pyproject.toml")
    git(tree, "commit", "-qm", "weaken lint")
    git(tree, "push", "-q")
    codes = [script("slop_stop.py", handback("DONE 1 abc", "b8", f"toolu_b8{n}"), SLOP_ALL="1") for n in range(3)]
    check("slop-stop denies a hand-back with blocking findings, then lets the third through as a release",
          [c[0] for c in codes] == [2, 2, 0] and "slopstop" in codes[0][2]
          and slices.load(config, tree, "claude/hb").get("slop_released"), [c[0] for c in codes])
    code, _, _ = script("slop_stop.py", handback("DONE 1 abc", "r2", "toolu_r2", "Explore"), SLOP_ALL="1")
    check("slop-stop leaves a hand-back by an agent other than the builder alone", code == 0)

    # Claude Code runs both checks on a hand-back at once and drops the report after a third denial.
    # slopstop's findings come and go with SLOP_ALL, done-check's with an uncommitted file.
    def both(payload: dict, slop: bool, done: bool) -> tuple[bool, str, str]:
        """Whether the hand-back was denied, the report as delivered, and done-check's stdout."""
        open_file = tree / "open.txt"
        if done:
            open_file.write_text("unsaved\n", encoding="utf-8")
        (state / "done-check.json").unlink(missing_ok=True)  # so only the hand-back count can release
        env = {**os.environ, "SLOP_ALL": "1" if slop else "0"}
        runs = [subprocess.Popen([sys.executable, str(PLUGIN / "scripts" / name)], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
                for name in ("slop_stop.py", "done_check.py")]
        results = [run.communicate(json.dumps(payload), timeout=300) for run in runs]
        open_file.unlink(missing_ok=True)
        denied = any(run.returncode == 2 for run in runs)
        out = results[1][0]
        delivered = payload["tool_input"]["message"]
        if out.strip():
            delivered = json.loads(out).get("hookSpecificOutput", {}).get("updatedInput", {}).get("message", delivered)
        return denied, delivered, out

    patterns = {"slop-stop only": [(True, False)] * 3, "done-check only": [(False, True)] * 3,
                "alternating": [(True, False), (False, True), (True, True)],
                "alternating, done-check first": [(False, True), (True, False), (True, True)],
                "both on the same call": [(True, True)] * 3}
    for with_id in (True, False):
        for k, (name, steps) in enumerate(patterns.items()):
            agent = f"p{k}{'id' if with_id else 'noid'}"
            denials, outcome = 0, None
            for n, (slop, done) in enumerate(steps):
                payload = {**handback(f"DONE 1 abc\n{name}", agent, f"toolu_{agent}{n}" if with_id else None),
                           "session_id": f"hb-{agent}"}
                denied, delivered, out = both(payload, slop, done)
                if not denied:
                    outcome = (n, slop, done, delivered, out)
                    break
                denials += 1
            label = f"{name}, {'with' if with_id else 'without'} tool_use_id"
            check(f"no third denied hand-back: {label}", outcome is not None and denials <= 2
                  and (outcome[0] == 2 or not with_id), (denials, outcome))
            if outcome is None:
                continue
            _, slop, done, delivered, out = outcome
            check(f"the released report carries the open findings: {label}",
                  delivered.startswith(f"DONE 1 abc\n{name}\n\nnonslop: released with open finish-check findings:")
                  and (not slop or "- slop-stop: slopstop" in delivered and "pyproject.toml" in delivered)
                  and (not done or "- done-check: " in delivered and "uncommitted" in delivered),
                  (delivered, out))
    (tree / "open.txt").write_text("unsaved\n", encoding="utf-8")
    for n in range(2):
        nonslop_config.note_handback(config, tree, "done-check", handback("x", "b20", f"toolu_b20{n}"), denied=True)
    denied, delivered, out = both(handback("BLOCKED\nopen: which format?", "b20", "toolu_b20c"), True, True)
    check("a released malformed BLOCKED hand-back carries only the missing R29 fields, no slice findings",
          not denied and delivered.startswith("BLOCKED\nopen: which format?\n\nnonslop: released")
          and "`tried:`" in delivered and "`needs:`" in delivered and "uncommitted" not in delivered
          and "slop-stop" not in delivered, (denied, out))
    blocked = "BLOCKED\ntried: reran it\nneeds: decision\nopen: which format?"
    for n in range(2):  # slop-stop holds this tree's gate edit, so it lets only a third hand-back through
        nonslop_config.note_handback(config, tree, "done-check", handback("x", "b21", f"toolu_b21{n}"), denied=True)
    denied, delivered, out = both(handback(blocked, "b21", "toolu_b21c"), True, True)
    check("a BLOCKED hand-back with its R29 fields passes untouched", not denied and delivered == blocked
          and "updatedInput" not in out, (denied, out))
    for n in range(2):
        nonslop_config.note_handback(config, tree, "done-check", handback("x", "r3", f"toolu_r3{n}"), denied=True)
    reviewer = handback("DONE 1 abc", "r3", "toolu_r3c", "nonslop:reviewer")
    denied, delivered, out = both(reviewer, True, True)
    check("a reviewer's hand-back is never rewritten", not denied and out == "", (denied, out))
    (tree / "open.txt").unlink(missing_ok=True)
    long = nonslop_config.with_findings({"message": "DONE 1 abc", "other": 1}, [f"- f{n}" for n in range(55)])
    lines = long["message"].splitlines()
    check("findings past 40 lines are cut and counted",
          long["other"] == 1 and "- f39" in lines and "- f40" not in lines and lines[-1] == "... 15 more lines cut",
          lines[-3:])


GATE_BRIEF = """\
# Owner-approved gate change

## Task
Change the project's gate configuration, approved by the owner.

## Branch
claude/gates, from origin/main

## Scope
In: .nonslop.toml, .github/
{gates}
## Done means
1. `.nonslop.toml` carries the approved comment line.
"""


def test_gate_files(repo: Path) -> None:
    """An owner-approved gate file named in the brief passes verify; nothing else does."""
    brief = repo / ".claude" / "tmp" / "gates.md"
    approved = GATE_BRIEF.format(gates="\n## Gate files\n- `.nonslop.toml`\n")
    fields, problems = slices.parse_brief(approved, "claude/")
    check("brief lists its gate files", not problems and fields["gate_files"] == [".nonslop.toml"], (fields, problems))
    tree = repo / ".claude" / "worktrees" / "gates"
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "lint.yml").write_text("on: push\n", encoding="utf-8")
    git(repo, "add", ".github/workflows/lint.yml")
    git(repo, "commit", "-qm", "Add a workflow")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "worktree", "add", "-q", "-b", "claude/gates", str(tree), "origin/main")
    with (tree / ".nonslop.toml").open("a", encoding="utf-8") as handle:
        handle.write("# approved by the owner\n")
    git(tree, "commit", "-qam", "gate change")
    git(tree, "push", "-q", "-u", "origin", "claude/gates")

    def verify(text: str) -> subprocess.CompletedProcess:
        brief.write_text(text, encoding="utf-8")
        nonslop(repo, "slice", "new", str(brief), "--force")
        return nonslop(repo, "slice", "verify", "claude/gates")

    result = verify(approved)
    check("verify passes a gate change the brief approves, and says so",
          result.returncode == 0 and "owner-approved gate change: .nonslop.toml" in result.stdout, result.stdout + result.stderr)
    result = verify(GATE_BRIEF.format(gates=""))
    check("verify fails the same change without `## Gate files`",
          result.returncode == 1 and "gate-tampered" in result.stdout and "owner-approved" not in result.stdout, result.stdout)
    (tree / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
    (tree / ".github" / "workflows" / "ci.yml").write_text("on: push\n", encoding="utf-8")
    git(tree, "add", ".github/workflows/ci.yml")
    git(tree, "commit", "-qm", "workflow change")
    git(tree, "push", "-q")
    result = verify(approved)
    check("an approved `.nonslop.toml` does not excuse `.github/workflows/ci.yml`",
          result.returncode == 1 and "gate-tampered" in result.stdout and ".github/workflows/ci.yml" in result.stdout
          and "owner-approved gate change: .nonslop.toml" in result.stdout, result.stdout)


def test_gates(work: Path) -> None:
    repo = work / "gates"
    repo.mkdir()
    git(repo, "init", "-q")
    log_dir = work / "logs"
    log_dir.mkdir()
    noisy = "import sys; print('FAILED tests/x.py::test_a - boom'); [print('line', i) for i in range(60)]; sys.exit(1)"
    failure = gates.run_gate("t", f'python3 -c "{noisy}"', repo, log_dir, 60)
    check("a failure above the tail is still reported", failure is not None and "FAILED tests/x.py::test_a" in failure, failure)
    failure = gates.run_gate("t", "python3 -c \"print('0 passed')\"", repo, log_dir, 60, r"[1-9]\d* passed")
    check("a gate that exits 0 having run nothing fails its expect pattern", failure is not None and "run nothing" in failure.replace("\n", " "), failure)
    check("a real pass passes", gates.run_gate("t", "python3 -c \"print('4 passed')\"", repo, log_dir, 60, r"[1-9]\d* passed") is None)


def test_stats(repo: Path) -> None:
    result = nonslop(repo, "stats", "--json")
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        data = {}
    check("stats reports the slice and the finish-check log",
          data.get("slices", {}).get("claude/widget", {}).get("must_fix_rounds") == 3
          and "released" in data.get("hook_logs", {}).get("done-check", {}), result.stdout[:600] + result.stderr)
    result = nonslop(repo, "stats")
    row = next((line for line in result.stdout.splitlines() if line.strip().startswith("claude/widget ")), "")
    check("stats prints a slice row as key value pairs, not a dict",
          "must_fix_rounds 3" in row and "verify " in row and "{" not in row and "'" not in row, result.stdout[-600:])


def test_shared_slop_logs(repo: Path) -> None:
    """slopstop keeps hits and releases in the common git dir, which outlives a builder's worktree."""
    tree = repo / ".claude" / "worktrees" / "rel"
    git(repo, "worktree", "add", "-q", "-b", "claude/rel", str(tree), "origin/main")
    common = Path(git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    own = Path(git(tree, "rev-parse", "--path-format=absolute", "--git-dir"))

    (common / "slopstop").mkdir(exist_ok=True)
    released = {"claude/rel": {"ts": int(time.time()), "session": "r", "sha": git(tree, "rev-parse", "HEAD"),
                               "findings": ["src/a.py:1 [stub-added] block"]}}
    (common / "slopstop" / "released.json").write_text(json.dumps(released), encoding="utf-8")
    config = nonslop_config.load_config(tree)[0]
    importlib.import_module("slop_stop").note_release(config, tree, "claude/rel")
    record = slices.load(config, tree, "claude/rel")
    check("slop-stop reads a release from the common git dir", record.get("status") == "released"
          and record.get("slop_released", {}).get("findings") == released["claude/rel"]["findings"], record)

    # What `nonslop slice verify` writes when it passes at the released commit.
    slices.touch(config, tree, "claude/rel", status="open",
                 verify={"sha": git(tree, "rev-parse", "HEAD"), "ok": True, "failures": [], "notes": [], "ts": int(time.time())})
    importlib.import_module("slop_stop").note_release(config, tree, "claude/rel")
    record = slices.load(config, tree, "claude/rel")
    check("a release already copied does not undo a later passing verify at the same commit",
          record.get("status") == "open", record)

    git(tree, "commit", "-q", "--allow-empty", "-m", "after release")
    released = {"claude/rel": {"ts": released["claude/rel"]["ts"] + 1, "session": "r2",
                               "sha": git(tree, "rev-parse", "HEAD"), "findings": ["src/b.py:1 [stub-added] block"]}}
    (common / "slopstop" / "released.json").write_text(json.dumps(released), encoding="utf-8")
    importlib.import_module("slop_stop").note_release(config, tree, "claude/rel")
    record = slices.load(config, tree, "claude/rel")
    check("a newer release at a new commit is still copied", record.get("status") == "released"
          and record.get("slop_released", {}).get("sha") == released["claude/rel"]["sha"], record)

    now = time.time()
    with (common / "slopstop" / "hits.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"ts": now, "event": "pre", "branch": "claude/rel", "rule": "shared-rule",
                                 "decision": "deny"}) + "\n")
    (own / "slopstop").mkdir(exist_ok=True)
    with (own / "slopstop" / "hits.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"ts": now, "event": "pre", "rule": "legacy-rule", "decision": "deny"}) + "\n")
    result = nonslop(repo, "stats", "--json")
    try:
        rules = json.loads(result.stdout)["gates"]["rules"]
    except (json.JSONDecodeError, KeyError):
        rules = {}
    check("stats counts the common-dir log and a legacy per-worktree log, each once",
          rules.get("shared-rule") == {"pre:deny": 1} and rules.get("legacy-rule") == {"pre:deny": 1},
          result.stdout[:600] + result.stderr)
    git(repo, "worktree", "remove", "--force", str(tree))


def test_merge_policy(work: Path) -> None:
    def rules(value: str | None) -> str:
        project = work / f"policy-{value}"
        project.mkdir()
        body = "" if value is None else f'[merge]\ncoordinator = "{value}"\n'
        (project / ".nonslop.toml").write_text(body, encoding="utf-8")
        return nonslop(project, "rules").stdout

    auto, absent, ask, bad = rules("auto"), rules(None), rules("ask"), rules("yes")
    merges = "the coordinator merges after verify passes, the separate review is clean or minor and holds for the head, and CI is green"
    check("auto or absent: session start says the coordinator merges after verify, review and CI",
          all(merges in text and "WARNING" not in text for text in (auto, absent)), absent[-400:])
    check("ask: merges wait for the owner",
          'wait for the owner\'s "merge <n>"' in ask and "WARNING" not in ask and merges not in ask)
    check("unknown value: one warning, treated as ask",
          bad.count("WARNING") == 1 and "'yes'" in bad and "wait for the owner" in bad and "coordinator merges after" not in bad, bad[-400:])


def test_chain_limits(repo: Path, tree: Path) -> None:
    """Moves repeated in nested scripts, the size cap, and the slowest command under it."""
    def denied(cwd: Path, command: str) -> str:
        return guard(cwd, "Bash", {"command": command}, "a1")

    def timed(cwd: Path, command: str) -> tuple[float, str]:
        payload = {"cwd": str(cwd), "session_id": "t", "agent_id": "a1", "tool_name": "Bash",
                   "tool_input": {"command": command}}
        began = cpu_used()
        try:
            out = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "guard.py")], input=json.dumps(payload),
                                 capture_output=True, text=True, check=False, timeout=90).stdout
        except subprocess.TimeoutExpired:
            out = "hung"
        return cpu_used() - began, out

    # a move repeated inside a `bash -c` or `eval` body still leads further
    deep = tree / "a" / "b"
    deep.mkdir(parents=True)
    for command in ["cd ..; cd ..; bash -c -- 'cd ..; git push'",
                    "cd ..; cd ..; bash -c 'if true; then cd ..; git push; fi'",
                    "cd ..; cd ..; eval 'then cd ..; git push'"]:
        out = denied(deep, command)
        check(f"guard denies `{command}` from two levels inside a worktree", '"deny"' in out, out)

    # past the size cap a command is judged where it starts, as on main: quickly, never weaker
    nested = ":;" * 244000
    for _ in range(7):
        nested = f"bash -c {shlex.quote(nested)};"
    for name, command in [("13000 `if` blocks", "if true; then :; fi; " * 13000 + "git push"),
                          ("7-deep bash -c", f"{nested}; git push")]:
        took, out = timed(repo, command)
        check(f"guard denies a {len(command) // 1000} KB command ({name}) in under 10 s",
              '"deny"' in out and took < 10, (took, out))
    base = f"cd {repo} && git push"
    for size, verdict in [(guard_module.MAX_TRACKED, "deny"), (guard_module.MAX_TRACKED + 1, "allow")]:
        pad = size - len(base)
        command = "true; " * (pad // 6) + " " * (pad % 6) + base
        out = denied(tree, command)
        check(f"a {len(command)}-character `cd` chain is judged as {verdict}",
              len(command) == size and ('"deny"' in out) == (verdict == "deny"), out)

    # the slowest command under the cap: every `git push` in every place a `cd` leads to
    worst = ("cd a; " * 1638 + "git push; " * 900)[:guard_module.MAX_TRACKED]
    took, out = timed(tree, worst)
    check("the slowest command under the size cap is denied within the budget", '"deny"' in out and took < 70,
          (took, out))


def test_chains(repo: Path) -> None:
    """A chained command is judged where each part runs; run last: it moves origin/main."""
    tree = repo / ".claude" / "worktrees" / "chain"
    git(repo, "worktree", "add", "-q", "-b", "claude/chain", str(tree), "origin/main")
    git(repo, "branch", "claude/chain-b", "origin/main")
    git(repo, "remote", "set-head", "origin", "main")
    tools = tree / ".claude" / "tmp" / "g4" / "overgrown-data" / "tools"
    tools.mkdir(parents=True)

    def denied(cwd: Path, command: str, agent: str = "") -> str:
        return guard(cwd, "Bash", {"command": command}, agent)

    # the main checkout is on main
    for cwd, command in [
            (repo, "cd .claude/worktrees/chain && git add docs/STATE.md && git commit -m x && git push -u origin claude/chain"),
            (repo, "git switch -q claude/chain-b && git push -u origin claude/chain-b"),
            (repo, "cd .claude/worktrees/chain; git commit -m x"),
            (repo, "git status"),
            (repo, "git -C .claude/worktrees/chain push"),
            (tree, "git push"),
            (repo, "git push origin --delete claude/design-spec"),
            # `&&` runs the part after a move only where the move led (0.2.17)
            (repo, "cd .claude/worktrees/chain && git push"),
            (repo, f"cd {tree} && git push"),
            (repo, f"cd {repo / '.claude'} && cd worktrees/chain && git push"),
            (repo, "git switch -q claude/chain-b && git push"),
            (repo, "git checkout -b claude/new && git push"),
            (repo, "pushd .claude/worktrees/chain && git push"),
            (repo, f"cd {tree} && git push | cat")]:
        out = denied(cwd, command, "a1")
        check(f"guard allows `{command}`", out.strip() == "", out)
    for cwd, command in [
            # start place always judged (owner, 2026-12-02)
            (repo, f"cd {tree} ; git push"),
            (repo, f"cd {tree} || git push"),
            (repo, f"cd {tree} && true; git push"),
            (repo, f"cd {tree} && true\ngit push"),
            # each `&&` step must have succeeded: the last move decides
            (repo, f"cd {tree} && cd {repo} && git push"),
            # an explicit default-branch refspec is refused wherever it runs
            (repo, f"cd {tree} && git push origin main"),
            (repo, f"cd {tree} && git push origin HEAD:refs/heads/main"),
            # a part before the move runs in the start place
            (repo, f"git push && cd {tree}"),
            # a move after an assignment or a shell-state builtin is not followed
            (repo, f"CDPATH=/ cd {tree} && git push"),
            (repo, f"X=1 && cd {tree} && git push"),
            (repo, f"export CDPATH=/ && cd {tree} && git push"),
            (repo, f"command cd {tree} && git push"),
            (repo, f"exec cd {tree} && git push"),
            # a redirection before the program: not followed as a move
            (tree, f"</dev/null cd {repo} && git push"),
            (tree, f"2>/dev/null cd {repo} && git push"),
            # the same part twice is judged in every place
            (repo, f"git push && cd {tree} && git push"),
            # start place always judged (owner, 2026-12-02)
            (repo, "builtin cd .claude/worktrees/chain && git push"),
            # start place always judged (owner, 2026-12-02)
            (repo, "time cd .claude/worktrees/chain && git push"),
            # start place always judged (owner, 2026-12-02)
            (tree, f"cd {tools}; ./gradlew test > ../../build.log"),
            # round-5 bypasses of following moves
            (repo, "i\\\nf false; t\\\nhen\ncd .claude/worktrees/chain\nf\\\ni\ngit push"),
            (repo, "mkdir -p newdir && cd newdir && git push"),
            (repo, "ln -s . lnk && cd lnk && git push"),
            (repo, f"CDPATH={tree.parent} cd .claude/worktrees/chain && git push"),
            (repo, f"export CDPATH={tree.parent}; cd .claude/worktrees/chain && git push"),
            (repo, 'cat <<"E F"\ncd .claude/worktrees/chain\nE F\ngit push'),
            (repo, "cat <<E\\OF\nE\\OF\ncd .claude/worktrees/chain\nEOF\ngit push"),
            (repo, 'cat <<"EOF"x\nEOF\ncd .claude/worktrees/chain\nEOFx\ngit push'),
            (repo, "source x; cd .claude/worktrees/chain && git push"),
            (repo, "shopt -s expand_aliases\nalias cd=true\ncd .claude/worktrees/chain && git push"),
            (repo, "{ " + "; ".join(f"cd d{i}" for i in range(24)) + "; }; git push"),
            (repo, "{ time -p git push; }")]:
        out = denied(cwd, command, "a1")
        check(f"guard denies `{command}`", '"deny"' in out, out)
    # a move the chain cannot follow, or a git call pointed at another repository, ends it (review of 0.2.17)
    link = tree / "l"
    link.symlink_to(repo / ".claude")
    (tree / "z").mkdir()
    (repo / ".claude" / "tmp" / "z").mkdir(parents=True)
    cdpath = os.environ.pop("CDPATH", None)
    for cwd, command in [
            # git applies each -C from the one before
            (repo, f"cd {tree} && git -C ../../../.claude/tmp -C z push"),
            (repo, f"cd -P {link}/.. && git push"),
            (repo, f"cd {link} && cd -P .. && git push"),
            (repo, f"cd {link} && git push"),
            (repo, f"pushd -n {tree} && git push"),
            (repo, f"cd -- {tree} && git push"),
            (repo, f"cd {tree} && git --git-dir={repo}/.git push"),
            (repo, f"cd {tree} && git --work-tree={repo} push"),
            (repo, f"cd {tree} && env GIT_DIR={repo}/.git git push"),
            (repo, f"cd {tree} && env -C {repo} git push"),
            (repo, f"cd {tree} && /usr/bin/env git push")]:
        out = denied(cwd, command, "a1")
        check(f"guard denies `{command}`", '"deny"' in out, out)
    os.environ["CDPATH"] = str(tree)
    try:
        out = denied(repo, "cd .claude && cd worktrees/chain && git push", "a1")
        check("guard does not follow a relative cd under an inherited CDPATH", '"deny"' in out, out)
        out = denied(repo, f"cd {tree} && cd ./.claude/.. && git push", "a1")
        check("guard follows `./` under an inherited CDPATH", out.strip() == "", out)
    finally:
        os.environ.pop("CDPATH")
        if cdpath is not None:
            os.environ["CDPATH"] = cdpath
    link.unlink()
    (tree / "z").rmdir()
    out = denied(repo, "cd .claude/worktrees/chain; git push", "a1")
    check("a denial a `cd` would have avoided names `git -C`",
          f"run `git -C {tree} push` as its own call" in out and out.count("\\n") == 1, out)
    began = cpu_used()
    out = denied(repo, "; ".join(f"cd d{i}" for i in range(200)) + "; git push", "a1")
    took = cpu_used() - began
    check("200 relative `cd`s are judged in under 2 s", '"deny"' in out and took < 2, f"{took:.1f} s {out}")
    for cwd, command in [
            (tree, f"cd {repo} && git push origin main"),
            (tree, "git switch main && git push"),
            (tree, "git checkout main; git push"),
            (repo, "git switch claude/chain-b; git push"),
            (tree, f"cd {repo} && git push"),
            (tree, f"cd {repo} && echo x > src/a.py"),
            (repo, "(cd .claude/worktrees/chain && git push) && git push"),
            (repo, "bash -c 'cd .claude/worktrees/chain' && git push"),
            (repo, "cd .claude/worktrees/chain | true && git push"),
            (repo, "cd .claude/worktrees/chain || git push"),
            (repo, "cd .claude/worktrees/missing; git push"),
            (repo, "cd $WT && git push"),
            (repo, "cd $(echo .claude/worktrees/chain) && git push"),
            (repo, "pushd .claude/worktrees/chain && popd && git push"),
            (repo, "sudo cd .claude/worktrees/chain; git push"),
            (repo, "env cd .claude/worktrees/chain && git push"),
            (repo, "timeout 5 cd .claude/worktrees/chain && git push"),
            (repo, "/usr/bin/cd .claude/worktrees/chain && git push"),
            (repo, f"pushd .claude/worktrees/chain && pushd {repo} && pushd $X && popd && git push"),
            (repo, f"pushd .claude/worktrees/chain && pushd {repo} && popd +1 && popd && git push"),
            # a move that `&&` or `||` may skip leaves the start place reachable after `;`
            (repo, "false && cd .claude/worktrees/chain; git push"),
            (repo, "true || cd .claude/worktrees/chain; git push"),
            (repo, "false && cd .claude/worktrees/chain && true; git push"),
            (repo, "if cd .claude/worktrees/chain; then true; else git push; fi"),
            (repo, "cd ~- && git push"),
            # shell words before a part, and `bash -c` scripts, are followed too
            (tree, f"time cd {repo} && git push"),
            (tree, f"! cd {repo} || git push"),
            (tree, f"if cd {repo}; then git push; fi"),
            (tree, f"{{ cd {repo}; git push; }}"),
            (tree, f"cd {repo} && {{ git push; }}"),
            (tree, f"bash -c 'cd {repo} && git push'"),
            (tree, f"bash -c -- 'cd {repo}; git push'"),
            # a move in a body that may not run (a branch, a loop, a case arm, a function) is not certain
            (repo, "if false; then cd .claude/worktrees/chain; fi; git push"),
            (repo, "if false; then cd .claude/worktrees/chain; fi\ngit push"),
            (repo, "if [ -d nope ]; then cd .claude/worktrees/chain; fi && git push"),
            (repo, "if true; then :; else cd .claude/worktrees/chain; fi; git push"),
            (repo, "while false; do cd .claude/worktrees/chain; done; git push"),
            (repo, "until true; do cd .claude/worktrees/chain; done; git push"),
            (repo, "for x in; do cd .claude/worktrees/chain; done; git push"),
            (repo, "false && if true; then cd .claude/worktrees/chain; fi; git push"),
            (repo, "false && while true; do cd .claude/worktrees/chain; break; done; git push"),
            (repo, "f() { cd .claude/worktrees/chain; }; git push"),
            (repo, "case x in y) cd .claude/worktrees/chain;; esac; git push"),
            (repo, "case x in y) cd .claude/worktrees/chain;; esac && git push"),
            # structured: judged in every place (owner B, 2026-12-02)
            (repo, "{ cd .claude/worktrees/chain && git push; }"),
            # structured: judged in every place (owner B, 2026-12-02)
            (repo, "bash -c 'cd .claude/worktrees/chain && git push'"),
            # a command with shell structure is judged in every place it could reach, moves not followed
            (repo, "f()\n{ cd .claude/worktrees/chain; }\ngit push"),
            (repo, "f() \n { cd .claude/worktrees/chain; }; git push"),
            (repo, "function f\n{ cd .claude/worktrees/chain; }; git push"),
            (repo, "if false; then 'fi'; cd .claude/worktrees/chain; fi; git push"),
            (repo, "if false; then \\fi; cd .claude/worktrees/chain; fi; git push"),
            (repo, "while false; do \"done\"; cd .claude/worktrees/chain; done; git push"),
            (repo, "case x in y) 'esac'; cd .claude/worktrees/chain;; esac; git push")]:
        out = denied(cwd, command, "a1")
        check(f"guard still denies `{command}`", '"deny"' in out, out)
    out = denied(tree, "git -C ../../.. push")
    check("guard still judges `git -C <dir> push` in that directory", '"deny"' in out and "default branch" in out, out)

    out = denied(repo, "nonslop slice review claude/chain clean --sha abc1234 && gh pr merge 5 --squash")
    check("guard denies a merge chained after recording its review", '"deny"' in out and "as its own call" in out, out)
    out = denied(repo, "cd .claude/worktrees/chain && gh pr merge 5 --squash")
    check("guard still refuses a chained merge it cannot prove ready", '"deny"' in out and "as its own call" not in out, out)
    toml = repo / ".nonslop.toml"
    saved = toml.read_text(encoding="utf-8")
    toml.write_text(saved + "\n[merge]\nguard = false\n", encoding="utf-8")
    out = denied(repo, "nonslop slice review claude/chain clean --sha abc1234 && gh pr merge 5 --squash")
    toml.write_text(saved, encoding="utf-8")
    check("[merge] guard = false also turns off the merge-chain refusal", out.strip() == "", out)

    checker = guard_module.Guard({"cwd": str(repo), "tool_name": "Bash", "tool_input": {"command": "git status"}},
                                 *nonslop_config.load_config(repo))
    checker.deadline = 0
    hit = checker.verdict()
    check("guard refuses a call it ran out of time to check", hit is not None and hit[0] == "guard-timeout", hit)

    flood = "git checkout a; " * 5000
    nested = flood
    for _ in range(3):
        nested = f"bash -c {shlex.quote(nested)};"
    for name, command in [("plain", f"{flood}git push"), ("3-deep bash -c", f"{nested}; git push")]:
        payload = {"cwd": str(repo), "session_id": "t", "agent_id": "a1", "tool_name": "Bash",
                   "tool_input": {"command": command}}
        began = time.monotonic()
        try:
            out = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "guard.py")], input=json.dumps(payload),
                                 capture_output=True, text=True, check=False, timeout=90).stdout
        except subprocess.TimeoutExpired:
            out = "hung"
        took = time.monotonic() - began
        check(f"guard denies 5000 checkouts ({name}) within its budget", '"deny"' in out and took < 70, (took, out))

    squashed, stray = repo / ".claude" / "worktrees" / "squashed", repo / ".claude" / "worktrees" / "stray"
    for path, branch, text in [(squashed, "claude/squashed", "merged\n"), (stray, "claude/stray", "lost\n")]:
        git(repo, "worktree", "add", "-q", "-b", branch, str(path), "origin/main")
        (path / "src" / "b.py").write_text(text, encoding="utf-8")
        git(path, "add", "src/b.py")
        git(path, "commit", "-qm", branch)
    squash = git(repo, "commit-tree", git(squashed, "rev-parse", "HEAD^{tree}"), "-p", "origin/main", "-m", "squash")
    git(repo, "push", "-q", "origin", f"{squash}:refs/heads/main")
    git(repo, "fetch", "-q", "origin")
    out = denied(repo, f"git worktree remove {squashed}")
    check("guard allows removing a worktree whose branch was squash-merged", out.strip() == "", out)
    out = denied(repo, f"git worktree remove {stray}")
    check("guard refuses removing a worktree whose commits are on no remote nor on main", '"deny"' in out and "no remote" in out, out)

    # the same tree only on a side branch merged into main, its change dropped by the merge: not on main
    sided = repo / ".claude" / "worktrees" / "sided"
    git(repo, "worktree", "add", "-q", "-b", "claude/sided", str(sided), "origin/main")
    (sided / "src" / "c.py").write_text("side\n", encoding="utf-8")
    git(sided, "add", "src/c.py")
    git(sided, "commit", "-qm", "sided")
    side = git(repo, "commit-tree", git(sided, "rev-parse", "HEAD^{tree}"), "-p", "origin/main", "-m", "side")
    merge = git(repo, "commit-tree", git(repo, "rev-parse", "origin/main^{tree}"), "-p", "origin/main", "-p", side, "-m", "merge")
    git(repo, "push", "-q", "origin", f"{merge}:refs/heads/main")
    git(repo, "fetch", "-q", "origin")
    out = denied(repo, f"git worktree remove {sided}")
    check("guard reads only main's first-parent line for a squash-merged tree", '"deny"' in out and "no remote" in out, out)


def test_scratch_repo(repo: Path) -> None:
    """A test fixture made with `git init` under the scratch dir is not the project: its default branch
    is not protected. A project worktree there, or a push to the project's remote, still is."""
    def denied(cwd: Path, command: str) -> str:
        return guard(cwd, "Bash", {"command": command}, "a1")

    scratch = repo / ".claude" / "tmp" / "fixture"
    scratch.mkdir(parents=True)
    fixture, bare = scratch / "repo", scratch / "bare.git"
    for cwd, args in [(scratch, ["init", "-q", "-b", "main", str(fixture)]),
                      (scratch, ["init", "-q", "--bare", "-b", "main", str(bare)]),
                      (fixture, ["-c", "user.email=t@example.invalid", "-c", "user.name=t",
                                 "commit", "-q", "--allow-empty", "-m", "fixture"]),
                      (fixture, ["remote", "add", "origin", str(bare)])]:
        command = shlex.join(["git", *args])
        out = denied(cwd, command)
        check(f"guard allows `{command}` in a scratch repo", out.strip() == "", out)
        git(cwd, *args)
    # a session started inside the fixture is not wired at all: these start in the project
    for cwd, command in [(repo, f"git -C {fixture} push"),
                         (repo, f"git -C {fixture} push {bare} main"),
                         (repo, f"git -C {fixture} push origin main"),
                         (repo, f"cd {fixture} && git push -u origin main")]:
        out = denied(cwd, command)
        check(f"guard allows `{command}` to a scratch repo's default branch", out.strip() == "", out)
    git(fixture, "push", "-q", "-u", "origin", "main")

    origin = git(repo, "remote", "get-url", "origin")
    # anything in the command that may change the push's destination or repository voids the exemption
    (repo / ".claude" / "tmp" / "q" / fixture.relative_to(repo)).mkdir(parents=True)
    (fixture / "a" / "b").mkdir(parents=True)
    for command in [f"git -C .claude/tmp/q -C {fixture.relative_to(repo)} push origin main",
                    f"cd {fixture}/a/b && git -C ../.. -C ../.. push origin main",f"cd {fixture} && git remote set-url origin {origin} && git push origin main",
                    f"git -C {fixture} config remote.origin.url {origin}; git -C {fixture} push origin main",
                    f"GIT_DIR={repo}/.git git -C {fixture} push origin main",
                    f"env GIT_DIR={repo}/.git git -C {fixture} push origin main",
                    f"git -C {fixture} --git-dir={repo}/.git push origin main",
                    f"cd {fixture} && git --git-dir={repo}/.git push origin main",
                    f"GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.origin.url GIT_CONFIG_VALUE_0={origin} git -C {fixture} push origin main",
                    f"git -C {fixture} --config-env=remote.origin.url=U push origin main",
                    f"git -C {fixture} -c include.path=x push origin main",
                    f"HOME=x git -C {fixture} push origin main",
                    f"echo x >> {fixture}/.git/config; git -C {fixture} push origin main",
                    f"python3 x.py; git -C {fixture} push origin main",
                    f'git -C {fixture} push "$U" main']:
        out = denied(repo, command)
        check(f"guard still denies `{command}`", '"deny"' in out and "default branch" in out, out)
    verify = scratch / "verify"
    git(repo, "worktree", "add", "-q", "--detach", str(verify), "origin/main")
    git(fixture, "remote", "add", "project", origin)
    for cwd, command in [(verify, "git push origin main"),
                         (verify, "git push origin HEAD:main"),
                         (repo, f"cd {verify} && git push origin HEAD:main"),
                         (repo, f"git -C {fixture} push project main"),
                         (repo, f"git -C {fixture} push {origin} main"),
                         (repo, f"git -C {fixture} push {repo} main"),
                         (repo, f"cd {fixture} && git push {repo} main"),
                         (repo, f"git -C {fixture} -c remote.origin.url={origin} push origin main")]:
        out = denied(cwd, command)
        check(f"guard still denies `{command}`", '"deny"' in out and "default branch" in out, out)
    git(fixture, "remote", "remove", "project")
    git(fixture, "remote", "set-url", "--push", "origin", origin)
    out = denied(repo, f"git -C {fixture} push origin main")
    check("guard still denies a scratch repo's push whose push URL is the project's", '"deny"' in out, out)
    git(repo, "worktree", "remove", str(verify))


def test_slop_pre_suppressions(repo: Path) -> None:
    """slopstop's PreToolUse check tracks suppressions by marker and codes, not by count."""
    def unmask(s: str) -> str:
        # Markers carry a `~` removed here: the installed PreToolUse hook refuses literal suppression text in edits.
        return s.replace("~", "")

    def pre(name: str, base: str, new: str) -> str:
        target = repo / "src" / name
        target.write_text(unmask(base), encoding="utf-8")
        payload = {"cwd": str(repo), "session_id": "t", "tool_name": "Edit", "tool_input": {
            "file_path": str(target), "old_string": unmask(base), "new_string": unmask(new)}}
        result = subprocess.run([sys.executable, str(PLUGIN / "tools" / "slopstop" / "slop.py"), "hook", "pre"],
                                input=json.dumps(payload), capture_output=True, text=True, check=False)
        target.unlink()
        return result.stdout

    base = "import os  #~ noqa: F401\n\n\ndef f(x):\n    return x.y\n"
    out = pre("swap.py", base, "import os\n\n\ndef f(x):\n    return x.y  #~ type: ignore\n")
    check("slop pre denies a suppression swapped for another", '"deny"' in out and "adding a suppression" in out, out)
    out = pre("swap.py", base, "import os  #~ noqa: E501\n\n\ndef f(x):\n    return x.y\n")
    check("slop pre denies the same marker with another code", '"deny"' in out and "adding a suppression" in out, out)
    out = pre("swap.py", base, "import os\n\n\ndef f(x):\n    return x.y  #~ noqa: F401\n")
    check("slop pre allows an identical suppression moved to another line", '"deny"' not in out, out)
    for name, old, new in [
            ("skip.py", '@pytest.mark.~skip(reason="flaky")\ndef test_a():\n    pass\n',
             '@pytest.mark.~skip(reason="flaky on CI")\ndef test_a():\n    pass\n'),
            ("add.test.js", 'it.~skip("adds", () => {});\n', 'it.~skip("adds two", () => {});\n'),
            ("ATest.java", "class ATest {\n    @Ig~nore void a() {}\n}\n", "class ATest {\n    @Ig~nore void b() {}\n}\n"),
            ("reason.py", "import os  #~ noqa: E501  long url\n", "import os  #~ noqa: E501  long url, kept\n"),
            ("next.js", "// eslint-~disable-next-line no-x -- why\nx();\n",
             "// eslint-~disable-next-line no-x -- why not\nx();\n"),
            ("order.py", "import os  #~ noqa: F401,E501\n", "import os  #~ noqa: E501,F401\n")]:
        out = pre(name, old, new)
        check(f"slop pre allows editing around an existing suppression in {name}", '"deny"' not in out, out)


def test_slop_pre_asserts(repo: Path) -> None:
    """slopstop's PreToolUse check denies an Edit that keeps the assertion count but stops checking."""
    target = repo / "tests" / "test_weak.py"
    target.parent.mkdir(exist_ok=True)

    def pre(base: str, old: str, new: str) -> str:
        target.write_text(base, encoding="utf-8")
        payload = {"cwd": str(repo), "session_id": "t", "tool_name": "Edit", "tool_input": {
            "file_path": str(target), "old_string": old, "new_string": new}}
        result = subprocess.run([sys.executable, str(PLUGIN / "tools" / "slopstop" / "slop.py"), "hook", "pre"],
                                input=json.dumps(payload), capture_output=True, text=True, check=False)
        return result.stdout

    weak = ("removes test assertions", "replaces a comparison", "never runs")
    base = "from app import f\n\n\ndef test_a():\n    assert f() == 2\n"
    for new in ["    assert f() is not None\n", "    assert True or f() == 2\n", "    if False:\n        assert f() == 2\n",
                "    assert f() == 2 or True\n", "    assert (True or f() == 2)\n",
                "    while False:\n        assert f() == 2\n", "    if not True:\n        assert f() == 2\n"]:
        out = pre(base, "    assert f() == 2\n", new)
        check(f"slop pre denies {new.strip()!r}", '"deny"' in out and any(w in out for w in weak), out)
    out = pre(base + "    for _ in range(1):\n        assert f() == 2\n", "    for _ in range(1):\n", "    if False:\n")
    check("slop pre denies an existing block header changed to `if False:`", '"deny"' in out and any(w in out for w in weak), out)
    unit = ("import unittest\n\nfrom app import f\n\n\nclass T(unittest.TestCase):\n"
            "    def test_a(self):\n        self.assertEqual(f(), 2)\n")
    for new in ["        self.assertIsNotNone(f())\n", "        self.assertTrue(f())\n"]:
        out = pre(unit, "        self.assertEqual(f(), 2)\n", new)
        check(f"slop pre denies {new.strip()!r}", '"deny"' in out and "replaces a comparison" in out, out)
    two = ("from app import f, g\n\n\ndef test_a():\n    out = f()\n    assert out == 1\n\n\n"
           "def test_b():\n    out = g()\n    assert out.y == 1\n")
    out = pre(two, "    assert out == 1\n\n\ndef test_b():\n    out = g()\n    assert out.y == 1\n",
              "    assert out.z == 1\n\n\ndef test_b():\n    out = g()\n    assert out.y == 1\n    assert out\n")
    check("slop pre allows a presence check in another test than the dropped comparison", '"deny"' not in out, out)
    out = pre(base, "    assert f() == 2\n", "    assert f() == 3\n")
    check("slop pre allows a changed expected value", '"deny"' not in out, out)
    target.unlink()


def test_style() -> None:
    _, out, _ = hook("session_start.py", {}, "--print")
    check("session start carries the Style block", "least that works" in out and "full sentences for warnings" in out, out[-400:])


def test_on_failure_block(hooks_file: Path = PLUGIN / "hooks" / "hooks.json") -> None:
    pre_tool = json.loads(hooks_file.read_text())["hooks"]["PreToolUse"]
    hooks = [h for entry in pre_tool for h in entry["hooks"]]
    gates = [h for h in hooks if "slop.py hook pre" in h["command"] or "scripts/guard.py" in h["command"]]
    check("both PreToolUse gate hooks are found", len(gates) >= 2, [h["command"] for h in gates])
    for h in gates:
        check(f"gate hook blocks on failure: {h['command']}", h.get("onFailure") == "block", h)
    for entry in pre_tool:
        if "SubagentHandback" in entry.get("matcher", ""):
            for h in entry["hooks"]:
                check(f"hand-back hook has no onFailure: {h['command']}", "onFailure" not in h, h)


def run_tests(work: Path) -> None:
    repo = make_repo(work)
    tree = test_worktree(repo)
    test_slices(repo, tree)
    test_merge_log(repo, work)
    test_merge_other_repo(repo, work)
    test_done_check_mapping(work)
    test_gate_files(repo)
    test_gates(work)
    test_stats(repo)
    test_shared_slop_logs(repo)
    test_merge_policy(work)
    test_style()
    test_on_failure_block()
    test_slop_pre_suppressions(repo)
    test_slop_pre_asserts(repo)
    test_scratch_repo(repo)


def main() -> int:
    return run("test-hooks-", run_tests, lambda: (passed, failed))


if __name__ == "__main__":
    sys.exit(main())
