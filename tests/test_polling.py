"""Hand-written CI polling: the Bash guard denies `gh ... --watch`, loops that sleep between CI reads and
foreground sleeps, naming `nonslop ci <pr>`; `[rules] ci_polling = false` turns it off.
Run: python3 tests/test_polling.py"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
import guard

results: list[bool] = []
PR = "nonslop ci 12"
ANY = "nonslop ci <pr>"

# Each case: a name, the command, whether it runs in the background, and what the deny names.
DENIED = [
    ("a: pr checks --watch", "gh pr checks 12 --watch", False, PR),
    ("a: in the background", "gh pr checks 12 --watch", True, PR),
    ("a: --watch=true and -R", "gh -R o/r pr checks --interval 10 12 --watch=true", False, PR),
    ("a: a PR URL", "gh pr checks https://github.com/o/r/pull/12 --watch", False, PR),
    ("a: no number", "gh pr checks --watch --fail-fast", True, ANY),
    ("b: run watch in the foreground", "gh run watch 345 --exit-status", False, "gh run watch 345"),
    ("b: no id", "gh run watch", False, "run_in_background: true"),
    ("c: until loop", "until gh pr checks 12; do sleep 30; done", False, PR),
    ("c: in the background", "until gh pr checks 12; do sleep 30; done", True, PR),
    ("c: CI call in a substitution", 'while [ "$(gh pr view 12 --json state -q .state)" != MERGED ]; do sleep 2; done',
     True, PR),
    ("c: for loop, run list", "for i in 1 2 3; do gh run list -L 1; sleep 1; done", True, "gh run watch <run-id>"),
    ("c: run view", "while true; do sleep 1; gh run view 345 --json status; done", True, "gh run watch 345"),
    ("c: api check-runs", "until gh api repos/o/r/commits/abc/check-runs -q .total_count; do sleep 1; done", True, ANY),
    ("c: api status", "while :; do gh api repos/o/r/commits/abc/status; sleep 1; done", True, ANY),
    ("c: api actions/runs", "while :; do gh api 'repos/o/r/actions/runs?per_page=1'; sleep 1; done", True, ANY),
    ("c: loop over lines, after another command", "cd x && while true\ndo\n  gh pr checks 12\n  sleep 1\ndone", True, PR),
    ("c: nested loop", "for p in a b; do while :; do gh pr checks 12; sleep 1; done; done", True, PR),
    ("d: sleep before a CI read", "sleep 30 && gh pr checks 12", False, PR),
    ("d: CI read before a sleep", "gh pr view 12 --json state; sleep 6", False, PR),
    ("d: only a sleep", "sleep 30", False, ANY),
    ("edge: 0.5m", "sleep 0.5m", False, ANY),
    ("edge: 1m", "sleep 1m", False, ANY),
    ("edge: 10s", "sleep 10s", False, ANY),
    ("edge: operands add up", "sleep 3 3", False, ANY),
    ("edge: variable operand beside a CI call", 'sleep "$DELAY"; gh pr checks 12', False, PR),
    ("edge: substitution operand beside a CI call", "sleep $((2 * 3)); gh pr checks 12", False, PR),
    ("edge: timeout wrapper", "timeout 600 gh pr checks 12 --watch", False, PR),
    ("edge: bash -c", "bash -c 'gh pr checks 12 --watch'", False, PR),
    ("edge: loop in bash -c", "timeout 600 bash -c 'until gh pr checks 12; do sleep 9; done'", True, PR),
    ("edge: loop in a heredoc fed to a shell", "bash <<'EOF'\nuntil gh pr checks 12; do sleep 9; done\nEOF", True, PR),
    ("edge: loop in a substitution", 'echo "$(until gh pr checks 12; do sleep 1; done)"', True, PR),
    ("edge: watch", "watch gh pr checks 12", True, PR),
    ("edge: watch with options and a quoted command", "watch -n 30 'gh run list'", False, "gh run watch"),
    ("edge: subshell", "(sleep 30; gh pr checks 12)", False, PR),
    ("edge: group", "{ sleep 30; }", False, ANY),
    ("edge: only a sleep in bash -c", "bash -c 'sleep 30'", False, ANY),
    ("repo: -R", "gh pr checks 12 -R other/thing --watch", False, "`nonslop ci 12` from a checkout of other/thing"),
    ("repo: --repo=", "gh pr view 12 --repo=other/thing; sleep 30", False, "from a checkout of other/thing"),
    ("repo: a URL", "gh pr checks https://github.com/other/thing/pull/12 --watch", False,
     "`nonslop ci 12` from a checkout of other/thing"),
    ("repo: GH_REPO=", "GH_REPO=other/thing gh pr checks 12 --watch", False, "from a checkout of other/thing"),
    ("repo: env GH_REPO=", "env GH_REPO=other/thing gh pr checks 12 --watch", True, "from a checkout of other/thing"),
    ("repo: exported GH_REPO", "export GH_REPO=other/thing; until gh pr checks 12; do sleep 30; done", True,
     "from a checkout of other/thing"),
    ("repo: an api path", "while :; do gh api repos/other/thing/commits/abc/status; sleep 1; done", True,
     "from a checkout of other/thing"),
    ("repo: run watch keeps -R", "gh run watch 345 -R other/thing", False,
     "`gh run watch 345 --exit-status -R other/thing`"),
    ("repo: run view in a loop", "while :; do gh run view 345 --repo other/thing; sleep 1; done", True,
     "`gh run watch 345 --exit-status -R other/thing`"),
    ("run watch keeps --exit-status", "gh run watch 345 --exit-status", False, "`gh run watch 345 --exit-status`"),
    ("run view names --exit-status", "while :; do gh run view 345; sleep 1; done", True,
     "`gh run watch 345 --exit-status`"),
    ("api: a branch status", "until gh api repos/o/r/commits/claude/x/statuses; do sleep 1; done", True, ANY),
    ("api: workflow runs", "while :; do gh api repos/o/r/actions/workflows/ci.yml/runs; sleep 30; done", True, ANY),
    ("api: fields with GET", "while :; do gh api -X GET repos/o/r/actions/runs -f per_page=1; sleep 1; done", True, ANY),
    ("for: a read without the variable", "for i in 1 2 3; do gh pr checks 12; echo $i; sleep 1; done", True, PR),
    ("for: one read of two without it", "for p in 1 2; do gh pr view $p; gh pr checks 12; sleep 1; done", True, PR),
    ("for: a longer variable name", "for p in 1 2; do gh pr checks 12 -q $pr; sleep 1; done", True, PR),
    ("for: the outer loop repeats", "for i in 1 2 3; do for p in 1 2; do gh pr view $p; sleep 1; done; done", True,
     "nonslop ci"),
    ("for: a while loop inside", "for p in 1 2; do while :; do gh pr checks $p; sleep 30; done; done", True, "nonslop ci"),
    ("repo: a full API URL", "gh api https://api.github.com/repos/o/r/actions/runs; sleep 30", False,
     "from a checkout of o/r"),
    ("for: a substitution without the variable", "for p in 1 2; do gh pr checks \"$(echo 12)\"; sleep 1; done", True,
     "nonslop ci"),
    ("for: bash -c, a read without the variable", "bash -c \"for p in 1 2; do gh pr view 12; sleep 10; done\"", False,
     PR),
    ("a sleep beside another command", "gh pr checks 12; sleep 30; gh pr checks --help", False, PR),
    ("for: a sleep after it", "for p in 1 2; do gh pr view $p; sleep 10; done; gh pr checks 12; sleep 60", False, PR),
]

# The same without the last part.
ALLOWED = [
    ("one single CI read", "gh pr checks 12", False),
    ("one run view", "gh run view 345 --log-failed", False),
    ("nonslop ci", "nonslop ci 12", True),
    ("gh run watch in the background", "gh run watch 345 --exit-status", True),
    ("--watch=false", "gh pr checks 12 --watch=false", False),
    ("-w is --web", "gh pr checks 12 -w", False),
    ("a loop that waits for a server", "until curl -sf localhost:8000; do sleep 1; done", False),
    ("a loop that waits for a file", "while [ ! -f out.log ]; do sleep 10; done", False),
    ("a CI loop without a sleep", "for p in 1 2 3; do gh pr checks $p; done", False),
    ("a sleep after a loop of CI reads, in the background", "for p in 1 2; do gh pr view $p; done; sleep 60", True),
    ("a background sleep", "sleep 300", True),
    ("a background sleep before one CI read", "sleep 60 && gh pr checks 12", True),
    ("a short sleep", "sleep 5", False),
    ("a short sleep before a CI read", "sleep 2; gh pr checks 12", False),
    ("a sleep before another program", "sleep 30 && curl -sf localhost:8000", False),
    ("a variable sleep without a CI call", 'sleep "$DELAY"', False),
    ("an api path without CI state", "gh api repos/o/r/pulls/12; sleep 30", False),
    ("status only in a jq filter", "gh api repos/o/r/pulls/12 -q .status; sleep 30", False),
    ("watch of another program", "watch -n 1 ls", False),
    ("quoted text", "echo 'until gh pr checks 12; do sleep 30; done'", False),
    ("echoed words", "echo sleep 30 gh pr checks 12 --watch", False),
    ("a heredoc body", "cat > notes.md <<'EOF'\ngh pr checks 12 --watch\nsleep 30\nEOF", False),
    ("a commit message", "git commit -m 'Stop using gh pr checks --watch and sleep 30'", False),
    ("a commit message from a heredoc",
     "git commit -m \"$(cat <<'EOF'\nDon't poll\n\nwhile x; do sleep 30; gh pr checks 12 --watch; done\nEOF\n)\"", False),
    ("a comment", "gh pr checks 12 # then sleep 30 and --watch", False),
    ("a search for the words", "grep -rn 'sleep 30' src; gh pr view 12", False),
    ("an api path named status", "gh api repos/o/status; sleep 10", False),
    ("a file named status", "gh api repos/o/r/contents/src/status; sleep 10", False),
    ("deployment statuses", "gh api repos/o/r/deployments/1/statuses; sleep 10", False),
    ("a loop that posts a status", "for i in 1 2; do gh api repos/o/r/statuses/$sha -f state=success; sleep 1; done", True),
    ("a write beside a sleep", "gh api -X POST repos/o/r/check-runs; sleep 30", False),
    ("run watch --help", "gh run watch --help", False),
    ("pr checks --watch --help", "gh pr checks --watch --help", False),
    ("for: each item once", "for p in 1 2 3; do gh pr view $p --json title; sleep 1; done", False),
    ("for: run view of each", "for id in 1 2; do gh run view \"${id}\" --log; sleep 1; done", True),
    ("for: each repository", "for r in a/b c/d; do GH_REPO=$r gh pr checks 1; sleep 1; done", False),
    ("for: the variable in a substitution", "for p in 1 2; do gh pr view \"$(echo $p)\"; sleep 1; done", True),
    ("for: bash -c in double quotes", "bash -c \"for p in 1 2; do gh pr view \\$p; sleep 10; done\"", False),
    ("for: bash -c in single quotes", "bash -c 'for p in 1 2; do gh pr view $p; sleep 10; done'", False),
    ("a --help call beside a sleep", "gh pr checks --help; sleep 30", False),
    ("a keyword joined to a double quote", "echo for\"2\"", False),
    ("a keyword joined to a single quote", "echo for'7'", False),
    ("a keyword joined to an escape", "echo done\\1", False),
    ("watch without a value", "watch -n", False),
    ("for: a long wait between items", "for p in 1 2 3; do gh pr view $p; sleep 10; done", False),
]


def check(name: str, condition: bool, detail: object = "") -> None:
    results.append(condition)
    sys.stdout.write(f"ok   {name}\n" if condition else f"FAIL {name} {str(detail)[:400]}\n")


def project(work: Path, name: str, toml: str) -> Path:
    directory = work / name
    directory.mkdir()
    (directory / ".nonslop.toml").write_text(toml, encoding="utf-8")
    return directory


def deny_reason(directory: Path, command: str, background: bool, agent: str = "") -> str:
    """The guard's deny text for the Bash call, empty when it is let through."""
    payload = {"cwd": str(directory), "session_id": "s", "hook_event_name": "PreToolUse", "tool_name": "Bash",
               "tool_input": {"command": command, "run_in_background": background}}
    if agent:
        payload["agent_id"] = agent
    result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "guard.py")], input=json.dumps(payload),
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0 and not result.stderr, result.stderr
    if not result.stdout.strip():
        return ""
    return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]


def run_tests(work: Path) -> None:
    on = project(work, "on", "")
    off = project(work, "off", "[rules]\nci_polling = false\n")
    mistyped = project(work, "mistyped", "[rules]\nci_polling = 'no'\n")
    for name, command, background, named in DENIED:
        for who, agent in (("main", ""), ("subagent", "a1")):
            text = deny_reason(on, command, background, agent)
            check(f"denied ({who}) {name}", named in text, text)
        text = deny_reason(off, command, background)
        check(f"off: allowed {name}", text == "", text)
    for name, command, background in ALLOWED:
        text = deny_reason(on, command, background)
        check(f"allowed: {name}", text == "", text)
    text = deny_reason(mistyped, "gh pr checks 12 --watch", False)
    check("a mistyped ci_polling keeps the rule on", PR in text, text)
    no_verdict()
    fails_open(on)
    slow_shapes()
    for name, command in (("for", "for " * 4000), ("done", "done " * 3000)):
        started = time.monotonic()
        deny_reason(on, command, False)
        took = time.monotonic() - started
        check(f"{name} repeated is read in one pass", took < 15, f"{took:.1f} s")


def fails_open(directory: Path) -> None:
    """A crash inside polling lets the call through; a crash in another check still denies."""
    def broken(*_args):
        raise KeyError("boom")

    judge = SimpleNamespace(config={}, deadline=time.monotonic() + 60)
    real, guard.polling.reason = guard.polling.reason, broken
    try:
        verdict = guard.Guard.polling_verdict(judge, "gh pr checks 12 --watch", False)
    finally:
        guard.polling.reason = real
    check("a crash in polling: no verdict", verdict is None, verdict)
    script = ("import sys; sys.path.insert(0, sys.argv[1]); import guard; "
              "guard.Guard.heavy_verdict = lambda *_: {}['boom']; sys.exit(guard.main())")
    payload = {"cwd": str(directory), "session_id": "s", "tool_name": "Bash", "tool_input": {"command": "ls"}}
    env = {key: value for key, value in os.environ.items() if key != "SLOP_FAIL_OPEN"}
    result = subprocess.run([sys.executable, "-c", script, str(PLUGIN / "scripts")], input=json.dumps(payload),
                            capture_output=True, text=True, check=False, env=env)
    check("a crash in another check still denies", "internal error" in result.stdout, result.stdout + result.stderr)


def slow_shapes() -> None:
    """Shapes that are slow to parse end at polling's own budget."""
    judge = SimpleNamespace(config={}, deadline=time.monotonic() + 60)
    command = "for x;do " * 1000 + "gh pr checks 12; sleep 1;" + "done;" * 1000
    started = time.monotonic()
    guard.Guard.polling_verdict(judge, command, True)
    took = time.monotonic() - started
    check("nested loops stop at the budget", took < 15, f"{took:.1f} s")


def no_verdict() -> None:
    """A command too long, or one that cannot be read in time, gets no polling verdict."""
    def verdict(command: str, seconds: float):
        judge = SimpleNamespace(config={}, deadline=time.monotonic() + seconds)
        return guard.Guard.polling_verdict(judge, command, False)

    poll = "gh pr checks 12 --watch"
    check("read in time: a verdict", verdict(poll, 60) is not None)
    check("too long to track: no verdict", verdict(poll + " #" + "x" * guard.MAX_TRACKED, 60) is None)
    check("out of time: no verdict", verdict(poll, -1) is None)


if __name__ == "__main__":
    sys.exit(run("test-polling-", run_tests, lambda: (results.count(True), results.count(False))))
