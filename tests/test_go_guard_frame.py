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


def ask(command: list[str], stdin: bytes, folder: Path, env: dict[str, str]) -> tuple[guard_diff.Answer, list[dict]]:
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
    alone = {"GIT_CEILING_DIRECTORIES": str(work)}  # work itself is a repository
    guards.same("a call outside a git repository", plain, call(plain, command="ls"), "allow", env=alone)
    guards.same("a subagent's call there", plain, call(plain, "a1", command="ls"), "allow", env=alone)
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


def test_unreadable_config(guards: Guards, work: Path) -> None:
    """Python lets every call pass then. Go lets the main session repair the file, as with one that does not parse."""
    repo = project(work, "unreadable")
    config = repo / ".nonslop.toml"
    repair = call(repo, tool="Edit", file_path=str(config))
    config.write_bytes(b'name = "\xff"\n')
    guards.same("the main session's Edit of a config that is not UTF-8", repo, repair, "allow")
    guards.stricter("another call with a config that is not UTF-8", repo, call(repo, command="ls"), "UnicodeDecodeError")
    guards.stricter("a subagent's Edit of a config that is not UTF-8", repo, call(repo, "a1", "Edit", file_path=str(config)),
                    "UnicodeDecodeError")
    config.chmod(0)
    guards.same("the main session's Edit of a config that may not be read", repo, repair, "allow")
    config.chmod(0o600)
    config.write_text("[slice\n", encoding="utf-8")
    # Only Python sees that these name the config.
    guards.stricter("an Edit of the broken config through a folder that is not there", repo,
                    call(repo, tool="Edit", file_path=str(repo / "nope" / ".." / ".nonslop.toml")), "Fix .nonslop.toml")
    guards.stricter("an Edit of the broken config with a relative cwd", repo,
                    call(".", tool="Edit", file_path=".nonslop.toml"), "Fix .nonslop.toml")


def test_empty_values(guards: Guards, work: Path) -> None:
    """A value of any JSON type counts as absent where Python reads it as false."""
    broken, repo = project(work, "empty-broken"), project(work, "empty")
    (broken / ".nonslop.toml").write_text("[slice\n", encoding="utf-8")
    repair = {"cwd": str(broken), "tool_name": "Edit", "tool_input": {"file_path": str(broken / ".nonslop.toml")}}
    for value in (None, False, "", 0, 0.0, -0.0, [], {}):
        text = json.dumps(value)
        guards.same(f"the repair with an agent_id of {text}", broken, json.dumps({**repair, "agent_id": value}).encode(), "allow")
        if value not in ("", []):  # the tests in internal/config have every type
            continue
        guards.same(f"a tool_input of {text}", repo, json.dumps({"cwd": str(repo), **LS, "tool_input": value}).encode(), "allow")
        guards.same(f"a notebook_path of 7 beside a file_path of {text}", repo,
                    call(repo, tool="Edit", file_path=value, notebook_path=7), "deny", "file_path is not a string", 1)
    for value in ("0", 0.1, [0]):
        guards.same(f"the repair with an agent_id of {json.dumps(value)}", broken,
                    json.dumps({**repair, "agent_id": value}).encode(), "deny", "report BLOCKED")


def test_crash(guards: Guards, work: Path) -> None:
    repo = project(work, "crash")
    wrong = {"a command that is no string": call(repo, "a1", command=[SECRET]),
             "a path that is no string": call(repo, tool="Edit", file_path=7),
             "a tool_input that is no object": json.dumps({"cwd": str(repo), **LS, "tool_input": [SECRET]}).encode()}
    for name, stdin in wrong.items():
        guards.same(name, repo, stdin, "deny", "internal error, so this call was not checked (TypeError", 1)
        guards.same(f"{name} with SLOP_FAIL_OPEN=1", repo, stdin, "allow", "", 1, {"SLOP_FAIL_OPEN": "1"})
    loose = work / "loose"
    loose.mkdir()
    (loose / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    guards.same("a crash in a project that is no repository", loose, call(loose, command=[SECRET]), "deny", "internal error", 1,
                {"GIT_CEILING_DIRECTORIES": str(work)})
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
    tally = Path(f"{work}.tally")
    tally.unlink(missing_ok=True)
    wanted = subprocess.run(PYTHON, input=stdin, env=ENV, capture_output=True, check=False)
    done = subprocess.run([sys.executable, "-I", str(script), str(tally), binary, *PYTHON], input=stdin, env=ENV,
                          capture_output=True, check=False)
    notes = [json.loads(line) for line in tally.read_text(encoding="utf-8").splitlines()]
    check(f"the comparison {'fails' if words else 'passes'} {name}",
          (edit[0] in text and notes[1][0] == "different" and words in notes[1][1]) if words else notes[1][0] != "different", notes)
    check(f"... and the test sees Python's answer ({name})", (done.stdout, done.returncode) == (wanted.stdout, wanted.returncode), done)


def test_judge(work: Path) -> None:
    """What "other words of an error are accepted" does not cover."""
    reason = "nonslop: internal error, so this call was not checked ({}). Do not retry it"
    python, go = ("deny", reason.format("TypeError: a"), ""), ("deny", reason.format("TypeError: b"), "")
    line = {"decision": "crash", "error": "TypeError: a"}
    for name, ours, kind in (("other words of an error are accepted", {**line, "error": "TypeError: b"}, "accepted"),
                             ("a log line without its error differs", {"decision": "crash"}, "different"),
                             ("a panic in the log differs", {**line, "error": "panic: b"}, "different")):
        got = guard_diff.judge(go, [ours], python, [line])
        check(name, got[0] == kind, got)
    logs = []
    for name in guard_diff.LOGS:
        folder = work / f"in-{name}"
        folder.mkdir()
        (folder / name).write_text('{"rule": "merge-guard"}\n', encoding="utf-8")
        logs.append(guard_diff.added(folder, {}))
    check("a line in the other log file differs", len(logs[0]) == len(logs[1]) == 1 and logs[0] != logs[1], logs)


def test_comparison(binary: Path, work: Path) -> None:
    repo, tree = project(work, "compared"), work / "compared-tree"
    (tree / ".nonslop.toml").unlink()
    plain, lost = call(repo, command="ls"), call(tree, "a1", command="ls")
    # a refusal Go does not have yet: the part of destructive-git about a forced push
    rule = call(repo, "a1", command="git push --force")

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
    planted("another hookEventName", '"Other"', fake("event", f"'{binary}' guard | sed 's/PreToolUse/Other/'"), lost, work)
    planted("a Go guard that allows what the frame denies", "go:     ('allow'", fake("allow", "cat >/dev/null"), lost, work)
    planted("an unported rule that is not in the table", "'rule': 'destructive-git'", str(binary), rule, work, ('"destructive-git", ', ""))
    planted("a Go guard that hangs", "TimeoutExpired", fake("hang", "exec sleep 60"), plain, work, ("GO_TIMEOUT = 10", "GO_TIMEOUT = 1"))
    planted("a Go guard that is missing", "FileNotFoundError", str(work / "no-such-file"), plain, work)
    planted("a Go guard that exits non-zero", "exit 3", fake("exit", "echo broken >&2; exit 3"), plain, work)
    planted("a Go guard that prints no JSON", "JSONDecodeError", fake("text", "echo hello"), plain, work)
    test_harness(deny, binary, repo, plain, work)


# A test file: one guard call in a copy of the given project, or in that project itself when there is no name for one.
INNER = """
import shutil, subprocess, sys
from pathlib import Path
from harness import guard_command, run

def body(work):
    given, copy = sys.argv[1:]
    repo = shutil.copytree(given, work / copy) if copy else Path(given)
    stdin = sys.stdin.buffer.read().replace(given.encode(), str(repo).encode())
    subprocess.run(guard_command(), input=stdin, check=True)
    top = repo if (repo / ".git").exists() else work
    print("log:", *(top / ".claude" / "tmp" / "nonslop" / "guard.jsonl").read_text().splitlines(), sep="\\n")

sys.exit(run("inner-", body, lambda: (1, 0)))
"""


def test_harness(deny: str, binary: Path, repo: Path, stdin: bytes, work: Path) -> None:
    """NONSLOP_GUARD_DIFF reaches the exit code of a test file, and no log line of Go stays behind. A log that other
    processes may write is not compared, and keeps every line."""
    crash, log = call(repo, command=[SECRET]), repo / ".claude" / "tmp" / "nonslop" / "guard.jsonl"
    log.write_text('{"rule": "foreign"}\n', encoding="utf-8")
    loose = work / "loose"
    loose.mkdir()
    (loose / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    first, second = '"foreign"', '"crash"'
    for name, go, given, sent, copy, code, said, logged in (
            ("a difference", deny, repo, stdin, "copy", 1, "1 calls compared, 1 different", [first]),
            ("no difference", str(binary), repo, crash, "copy", 0, "1 calls compared, 0 different; 0 not ported: none", [first, second]),
            ("a project that is no repository", str(binary), loose, call(loose, command=[SECRET]), "copy", 0, "0 different; 0 not", [second]),
            ("a project outside its scratch dir", str(binary), repo, crash, "", 1, "not compared, as it logs to", [first, second])):
        env = {**ENV, "NONSLOP_GUARD_DIFF": go, "NONSLOP_TEST_SCRATCH": str(work), "PYTHONPATH": str(ROOT / "tests")}
        done = subprocess.run([sys.executable, "-c", INNER, str(given), copy], input=sent, env=env, capture_output=True, check=False)
        out = done.stdout.decode()
        check(f"a test file with {name} exits {code}", done.returncode == code and said in out, done)
        lines = [line for line in out.partition("log:\n")[2].splitlines() if line.startswith("{")]
        check(f"... and its log has the lines it had and Python's ({name})",
              len(lines) == len(logged) and all(word in line for word, line in zip(logged, lines, strict=True)), lines)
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
    test_unreadable_config(guards, work)
    test_empty_values(guards, work)
    test_crash(guards, work)
    test_input(guards, work)
    test_judge(work)
    (work / "compare").mkdir()
    test_comparison(binary, work / "compare")


if __name__ == "__main__":
    sys.exit(run("go-guard-frame-", body, lambda: (passed, failed)))
