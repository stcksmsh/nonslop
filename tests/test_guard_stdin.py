"""The guard refuses a `cat` whose standard input never ends: the call would hang until it times out."""
import sys
from pathlib import Path

import test_hooks as t
from harness import run
from test_hooks import check, make_repo

# The calls that each hung for 120 s in paid benchmark sessions, shortened.
HUNG = (
    "cat > .claude/tmp/edit.py 2>/dev/null || { mkdir -p .claude/tmp/main && true; }",
    ("cat > .claude/tmp.py 2>/dev/null; rm -f .claude/tmp.py; mkdir -p .claude/tmp/main && python3 - <<'EOF'\n"
     "print(1)\nEOF"),
    "cat > .claude/tmp.py 2>/dev/null; true; .venv/bin/python - <<'EOF'\nprint(1)\nEOF",
    "cat > .claude/tmp_edit.py 2>/dev/null; mkdir -p .claude/tmp/main && rm -f .claude/tmp_edit.py",
    "cat > .venv/../.claude/tmp.py 2>/dev/null; rm -f .claude/tmp.py; .venv/bin/python - <<'EOF'\nprint(1)\nEOF",
)

REFUSED = (
    "cat", "cat -", "cat -n > f", "/bin/cat > f", "LC_ALL=C cat > f", "true; cat > f", "true && cat",
    "false || cat", "true\ncat > f", "cat > f && echo x", "cat | wc -l", "cat 2>&1", "sleep 1 & cat",
    "{ true; }; cat", "for x in a; do echo; done; cat", "if true; then echo; fi; cat",
    "[[ -f x ]] && cat", "cat <<'EOF' > g\nx\nEOF\ncat > f", "x | wc; cat",
)

ALLOWED = (
    "cat <<'EOF' > f\nx\nEOF", "cat > f <<EOF\nx\nEOF", "cat <<-EOF\n\tx\n\tEOF", "cat <<EOF", "<<EOF cat\nx\nEOF",
    "cat <<< x", "cat < f", "cat f", "cat -n f", "x | cat", "x | cat > f", "x |& cat", "x |\ncat", "cat < <(x)",
    "cat /dev/null > f", "echo $(cat f)", "echo $(cat)", "echo `cat`", "cat --version", "cat --help", "cat $FILES",
    "x | { cat; }", "x | { true; cat; }", "x | (true; cat)", "x | while read l; do cat; done",
    "x | for i in a; do cat; done", "x | if true; then cat; fi", "{ cat > f; } <<EOF\nx\nEOF",
    "( cat > f ) < g", "while true; do cat; break; done < f", "f() { cat > g; }; f < h",
    "function f { cat; }; f < h", "f()\n{\n  cat\n}\nx | f", "if true; then cat; fi <<< x",
    "case $x in a) cat ;; esac < f", "bash -c 'cat' < f", "ssh host 'cat > f' < g", "exec < f; cat",
    "exec <<< x\ncat > f", "cat() { echo; }; cat", "cat > f &", "cat | wc -l &", "true && cat > f & wait",
    "coproc cat", "coproc P { true; cat; }", "cat |\nwc -l &", "cat &&\ntrue &",
)

DATA = (
    "python3 - <<'EOF'\ncat > f\nEOF", "bash <<'EOF'\necho\nEOF", "echo 'cat > f'", 'echo "x; cat > f"',
    "git commit -m 'Explain the hang\n\ncat > f\n'",
    "git commit -m \"$(cat <<'EOF'\nExplain the hang\n\n1) a \"bare\" call:\ncat > f\nEOF\n)\"",
    "cat <<\"END OF\"\ncat\nEND OF", "printf %s $'it\\'s; cat'", "echo x # ; cat",
)


def bash(repo: Path, command: str, **tool_input: object) -> str:
    return t.guard(repo, "Bash", {"command": command, **tool_input})


def test_stdin_wait(repo: Path) -> None:
    for command in (*HUNG, *REFUSED):
        out = bash(repo, command)
        check(f"refuses {command!r}", '"deny"' in out and "waits for input that never comes" in out
              and "Drop it, or give it a heredoc" in out, out)
    for command in (*ALLOWED, *DATA):
        out = bash(repo, command)
        check(f"allows {command!r}", out.strip() == "", out)
    out = bash(repo, "cat > f", run_in_background=True)
    check("allows a background cat", out.strip() == "", out)


def body(work: Path) -> None:
    test_stdin_wait(make_repo(work))


if __name__ == "__main__":
    sys.exit(run("guard-stdin-", body, lambda: (t.passed, t.failed)))
