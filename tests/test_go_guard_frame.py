"""What the Go guard does around the rules: both guards get the same calls in unwired, wired and broken projects and
must give the same decision, reason and log line. `stricter` lists the calls that only Go refuses. Then the comparison
mode itself (guard_diff.py): a Go guard that answers wrongly, or not at all, must fail it.
Builds the Go guard, and fails without a Go toolchain. Run: python3 tests/test_go_guard_frame.py"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import guard_diff
from harness import PLUGIN, ROOT, run

passed = failed = 0
PYTHON = [sys.executable, str(PLUGIN / "scripts" / "guard.py")]
CONFIG = '[slice]\nmax_in_flight = 9\n[env]\nscratch = ".claude/tmp"\n'
LS = {"tool_name": "Bash", "tool_input": {"command": "ls"}}
SECRET = "hunter2"
ENV = {name: value for name, value in os.environ.items() if name not in ("NONSLOP_GUARD", "NONSLOP_GUARD_DIFF", "SLOP_FAIL_OPEN")}


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:1500]}")


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)


def build(work: Path) -> Path:
    """The Go guard. No Go toolchain, or a failed build, fails this test: it must never pass without comparing."""
    go = shutil.which("go") or "/usr/local/go/bin/go"
    binary = work / "nonslop-hook"
    subprocess.run([go, "build", "-buildvcs=false", "-o", str(binary), "./cmd/nonslop-hook"], cwd=ROOT, check=True, timeout=300)
    return binary


def project(work: Path, name: str) -> Path:
    """A wired clone, with the worktree <name>-tree of it beside it."""
    origin, repo = work / f"{name}.git", work / name
    git(work, "init", "-q", "--bare", "-b", "main", str(origin))
    git(work, "clone", "-q", str(origin), str(repo))
    (repo / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    (repo / ".gitignore").write_text(".claude/\n", encoding="utf-8")
    git(repo, "add", ".nonslop.toml", ".gitignore")
    git(repo, "commit", "-qm", "base")
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "remote", "set-head", "origin", "main")
    git(repo, "worktree", "add", "-q", "-b", "side", str(work / f"{name}-tree"))
    return repo


def call(cwd: object, agent: str = "", tool: str = "Bash", **tool_input: object) -> bytes:
    given = {"cwd": str(cwd), "session_id": "s", "tool_name": tool, "tool_input": tool_input}
    return json.dumps({**given, "agent_id": agent} if agent else given).encode()


def ask(command: list[str], stdin: bytes, folder: Path, env: dict[str, str]) -> tuple[tuple[str, str], list[dict]]:
    """The answer of a guard started in a project folder, and the lines it logged there, which are removed."""
    logs = folder / ".claude" / "tmp" / "nonslop"
    done = subprocess.run(command, cwd=folder, input=stdin, env={**ENV, **env}, capture_output=True, check=False, timeout=60)
    if done.returncode:
        raise AssertionError(f"{command} exit {done.returncode}: {done.stderr.decode()}")
    lines = guard_diff.added(logs, {})
    for path in guard_diff.sizes(logs):
        path.unlink()
    return guard_diff.answer(done.stdout.decode()), lines


class Guards:
    def __init__(self, binary: Path) -> None:
        self.go = [str(binary), "guard"]

    def same(self, name: str, folder: Path, stdin: bytes, decision: str, words: str = "", logged: int = 0,
             env: dict[str, str] | None = None) -> None:
        """Both give `decision`, with `words` in the reason, and log the same `logged` lines."""
        python, python_log = ask(PYTHON, stdin, folder, env or {})
        go, go_log = ask(self.go, stdin, folder, env or {})
        kind, why = guard_diff.judge(go, go_log, python, python_log)
        check(f"both {decision} {name}", kind in ("same", "accepted") and go[0] == decision and words in go[1]
              and len(go_log) == logged and SECRET not in json.dumps(go_log), f"{kind}: {why or go} {go_log}")

    def stricter(self, name: str, folder: Path, stdin: bytes, words: str) -> None:
        python, go = ask(PYTHON, stdin, folder, {})[0], ask(self.go, stdin, folder, {})[0]
        check(f"only Go denies {name}", python[0] == "allow" and go[0] == "deny" and words in go[1], f"{python} {go}")


def test_projects(guards: Guards, work: Path) -> None:
    plain = work / "plain"
    plain.mkdir()
    guards.same("a call outside a git repository", plain, call(plain, command="ls"), "allow")
    guards.same("a subagent's call there", plain, call(plain, "a1", command="ls"), "allow")
    unwired = project(work, "unwired")
    git(unwired, "rm", "-q", ".nonslop.toml")
    git(unwired, "commit", "-qm", "unwire")
    git(unwired, "push", "-q")
    guards.same("a subagent's call in an unwired repository", unwired, call(unwired, "a1", command="ls"), "allow")
    guards.same("a call of a wrong type in an unwired repository", unwired, call(unwired, command=[SECRET]), "allow")

    repo, tree = project(work, "lost"), work / "lost-tree"
    guards.same("a call in a wired project", repo, call(repo, command="ls"), "allow")
    guards.same("a subagent's call in its worktree", repo, call(tree, "a1", command="ls"), "allow")
    (tree / ".nonslop.toml").unlink()
    for name, stdin in {"Bash": call(tree, "a1", command="ls"), "Read": call(tree, "a1", "Read", file_path=str(tree / "x"))}.items():
        guards.same(f"a subagent's {name} in a worktree without its config", repo, stdin, "deny", "is missing from this worktree")
    guards.same("the main session's call there", repo, call(tree, command="ls"), "allow")
    (repo / ".nonslop.toml").unlink()
    guards.same("a subagent's call when only origin has the config", repo, call(tree, "a1", command="ls"), "deny", "is missing")


def test_broken_config(guards: Guards, work: Path) -> None:
    repo, tree = project(work, "broken"), work / "broken-tree"
    own, other = str(repo / ".nonslop.toml"), str(repo / ".gitignore")
    for folder in (repo, tree):
        (folder / ".nonslop.toml").write_text("[slice\n", encoding="utf-8")
    for where, cwd in {"": repo, " from a worktree": tree}.items():
        for agent, words in {"": "Fix .nonslop.toml in the main checkout", "a1": "report BLOCKED to the coordinator"}.items():
            who = ("a subagent's" if agent else "the main session's") + " {} with a config that does not parse" + where
            guards.same(who.format("Bash"), repo, call(cwd, agent, command="ls"), "deny", words)
            for tool in ("Read", "Edit"):
                guards.same(who.format(f"{tool} of another file"), repo, call(cwd, agent, tool, file_path=other), "deny", words)
                repairs = not agent and cwd == repo
                guards.same(who.format(f"{tool} of the config"), repo, call(cwd, agent, tool, file_path=own),
                            "allow" if repairs else "deny", "" if repairs else words)
    guards.same("the main session's Edit of a worktree's broken config", repo,
                call(tree, tool="Edit", file_path=str(tree / ".nonslop.toml")), "deny")


def test_crash(guards: Guards, work: Path) -> None:
    repo = project(work, "crash")
    wrong = {"a command that is no string": call(repo, "a1", command=[SECRET]),
             "a path that is no string": call(repo, tool="Edit", file_path=7),
             "a tool_input that is no object": json.dumps({"cwd": str(repo), **LS, "tool_input": [SECRET]}).encode()}
    for name, stdin in wrong.items():
        guards.same(name, repo, stdin, "deny", "internal error, so this call was not checked (TypeError", 1)
        guards.same(f"{name} with SLOP_FAIL_OPEN=1", repo, stdin, "allow", "", 1, {"SLOP_FAIL_OPEN": "1"})
    (repo / ".nonslop.toml").write_text("guard = 3\n", encoding="utf-8")
    guards.same("a call with a [guard] that is no table", repo, call(repo, command="ls"), "deny", "internal error", 1)
    (repo / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    logs = repo / ".claude" / "tmp" / "nonslop"
    shutil.rmtree(logs)
    logs.write_text("no folder", encoding="utf-8")
    guards.same("a crash that cannot be logged", repo, wrong["a command that is no string"], "deny", "internal error")


def test_input(guards: Guards, work: Path) -> None:
    repo = project(work, "input")
    here = {"cwd": str(repo), "session_id": "s"}
    for name, stdin in {"empty input": b"", "blank input": b" \n", "a list": b"[1]", "a bare string": b'"ls"', "null": b"null",
                        "no cwd": json.dumps(LS).encode(), "no tool_input": json.dumps({**here, "tool_name": "Bash"}).encode(),
                        "a tool_input of null": json.dumps({**here, **LS, "tool_input": None}).encode(),
                        "no tool_name": json.dumps(here).encode(),
                        "a number beyond 64 bits": call(repo, command="ls").replace(b'"s"', b"1e999"),
                        "an emoji as a surrogate pair": call(repo, command="ls \U0001f600"),
                        "a command of 1 MB": call(repo, command="ls # " + "a" * 2**20)}.items():
        guards.same(name, repo, stdin, "allow")
    # What only Go refuses. Python takes such input for an empty one, lets a crash pass that comes before the config
    # is known, or never looks at the value.
    stricter = {"input that is not JSON": (b"{", "the hook input is not JSON"),
                "a NaN, which only Python reads": (call(repo, command="ls").replace(b'"s"', b"NaN"), "the hook input is not JSON"),
                "a lone surrogate": (call(repo, command="ls \ud800"), "not Unicode text"),
                "a cwd that is no string": (json.dumps({"cwd": 5, **LS}).encode(), "internal error"),
                "a tool_name that is no string": (json.dumps({**here, **LS, "tool_name": 5}).encode(), "tool_name is not a string")}
    for name, (stdin, words) in stricter.items():
        guards.stricter(name, repo, stdin, words)
    guards.same("a cwd that was deleted", repo, call(repo / "gone", command="ls"), "allow")
    guards.same("a cwd with a null byte", repo, call(repo / "x\0", command="ls"), "deny", "embedded null byte", 1)


def planted(name: str, words: str, binary: str, stdin: bytes, work: Path, edit: tuple[str, str] = ("", "")) -> None:
    """A call through the comparison with a faulty Go guard, or a faulty table, must fail the test file."""
    copy = work / "planted"  # of guard_diff.py, in a tree like the repository's
    (copy / "tests").mkdir(parents=True, exist_ok=True)
    if not (copy / "plugin").exists():
        (copy / "plugin").symlink_to(PLUGIN)
    text = Path(guard_diff.__file__).read_text(encoding="utf-8")
    script = copy / "tests" / "guard_diff.py"
    script.write_text(text.replace(*edit, 1) if edit[0] else text, encoding="utf-8")
    tally = copy / "tally"
    tally.unlink(missing_ok=True)
    wanted = subprocess.run(PYTHON, input=stdin, env=ENV, capture_output=True, check=False)
    done = subprocess.run([sys.executable, "-I", str(script), str(tally), binary, *PYTHON], input=stdin, env=ENV,
                          capture_output=True, check=False)
    notes = [json.loads(line) for line in tally.read_text(encoding="utf-8").splitlines()]
    check(f"the comparison {'fails' if words else 'passes'} {name}",
          (edit[0] in text and notes[1][0] == "different" and words in notes[1][1]) if words else notes[1][0] != "different", notes)
    check(f"... and the test sees Python's answer ({name})", (done.stdout, done.returncode) == (wanted.stdout, wanted.returncode), done)


def test_comparison(binary: Path, work: Path) -> None:
    repo, tree = project(work, "compared"), work / "compared-tree"
    (tree / ".nonslop.toml").unlink()
    plain, lost = call(repo, command="ls"), call(tree, "a1", command="ls")
    # a rule's refusal: destructive-git, until it is ported
    rule = call(repo, "a1", command="git reset --hard")

    def fake(name: str, body: str) -> str:
        path = work / name
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
        return str(path)

    answer = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "nonslop: no"}}
    planted("the real Go guard", "", str(binary), plain, work)
    planted("the real Go guard where a pending rule denies", "", str(binary), rule, work)
    deny = fake("deny", f"cat >/dev/null; echo '{json.dumps(answer)}'")
    planted("a Go guard that denies everything", "go:     ('deny'", deny, plain, work)
    planted("a Go guard that denies for another reason than a pending rule", "go:     ('deny'", deny, rule, work)
    planted("a wrong reason text", "misses from", fake("words", f"'{binary}' guard | sed 's/is missing from/misses from/'"), lost, work)
    planted("a Go guard that allows what the frame denies", "go:     ('allow'", fake("allow", "cat >/dev/null"), lost, work)
    planted("an unported rule that is not in the table", "'rule': 'destructive-git'", str(binary), rule, work, ('"destructive-git", ', ""))
    planted("a Go guard that hangs", "TimeoutExpired", fake("hang", "exec sleep 60"), plain, work, ("GO_TIMEOUT = 10", "GO_TIMEOUT = 1"))
    planted("a Go guard that is missing", "FileNotFoundError", str(work / "no-such-file"), plain, work)
    planted("a Go guard that exits non-zero", "exit 3", fake("exit", "echo broken >&2; exit 3"), plain, work)
    planted("a Go guard that prints no JSON", "JSONDecodeError", fake("text", "echo hello"), plain, work)
    test_harness(deny, binary, repo, plain, work)


def test_harness(deny: str, binary: Path, repo: Path, stdin: bytes, work: Path) -> None:
    """NONSLOP_GUARD_DIFF reaches the exit code of a test file, and no log line of Go stays behind."""
    script = ("import subprocess, sys\nfrom harness import guard_command, run\n"
              "sys.exit(run('inner-', lambda work: subprocess.run(guard_command(), input=sys.stdin.buffer.read(), check=True) and None, lambda: (1, 0)))")
    crash, logs = call(repo, command=[SECRET]), repo / ".claude" / "tmp" / "nonslop"
    shutil.rmtree(logs)
    for name, go, sent, code, said in (("a difference", deny, stdin, 1, "1 calls compared, 1 different"),
                                       ("no difference", str(binary), crash, 0, "1 calls compared, 0 different; 0 not ported: none")):
        env = {**ENV, "NONSLOP_GUARD_DIFF": go, "NONSLOP_TEST_SCRATCH": str(work), "PYTHONPATH": str(ROOT / "tests")}
        done = subprocess.run([sys.executable, "-c", script], input=sent, env=env, capture_output=True, check=False)
        check(f"a test file with {name} exits {code}", done.returncode == code and said in done.stdout.decode(), done)
    lines = guard_diff.added(logs, {})
    check("one call that both log leaves Python's line only", len(lines) == 1, lines)
    tally = work / "stopped"
    tally.write_text('["started", ""]\n', encoding="utf-8")
    with contextlib.redirect_stdout(io.StringIO()) as said:
        same = guard_diff.report(tally)
    check("a call that was stopped before the comparison fails the file", not same and "1 guard calls were stopped" in said.getvalue(), said)


def body(work: Path) -> None:
    binary = build(work)
    guards = Guards(binary)
    test_projects(guards, work)
    test_broken_config(guards, work)
    test_crash(guards, work)
    test_input(guards, work)
    test_comparison(binary, work)


if __name__ == "__main__":
    sys.exit(run("go-guard-frame-", body, lambda: (passed, failed)))
