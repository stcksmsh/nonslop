"""Run test_hooks.test_guard as its own file so run_all.py can run it in parallel, plus slopstop's
ask-or-deny choice for gate edits.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import test_hooks as t
from harness import PLUGIN, run
from test_hooks import check, make_repo, test_guard


def test_slop_pre_gate_ask(repo: Path) -> None:
    """A gate edit asks the owner only where a person answers the prompt; elsewhere it is denied with a
    pointer to a ready-to-run script. The other edit guards deny in every context."""
    attended = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_REMOTE", "CLAUDE_CODE_SESSION_ATTENDED")}
    attended["CLAUDE_CODE_ENTRYPOINT"] = "cli"

    def run_pre(payload: dict, **env: str) -> str:
        result = subprocess.run([sys.executable, str(PLUGIN / "tools" / "slopstop" / "slop.py"), "hook", "pre"],
                                input=json.dumps({"cwd": str(repo), "session_id": "t", **payload}),
                                capture_output=True, text=True, check=False, env={**attended, **env})
        return result.stdout

    def pre(path: Path, old: str, new: str, mode: str = "default", agent: str = "", **env: str) -> str:
        payload = {"permission_mode": mode, "tool_name": "Edit",
                   "tool_input": {"file_path": str(path), "old_string": old, "new_string": new}}
        if agent:
            payload["agent_id"] = agent
        return run_pre(payload, **env)

    def decision(out: str) -> str:
        return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out.strip() else ""

    gate = repo / ".nonslop.toml"
    out = pre(gate, "stop_retries = 1", "stop_retries = 9")
    check("slop pre asks the owner about a gate edit in an attended Manual-mode session",
          decision(out) == "ask" and "owner approves" in out, out)
    out = pre(gate, "stop_retries = 1", "stop_retries = 9", agent="a1")
    check("slop pre asks about a subagent's gate edit: its prompt reaches the main session", decision(out) == "ask", out)
    write = {"tool_name": "Bash", "tool_input": {"command": "echo x >> .nonslop.toml"}}
    out = run_pre({"permission_mode": "default", **write})
    check("slop pre asks about a shell write to a gate file the same way", decision(out) == "ask", out)
    script = "ready-to-run script or command"
    out = run_pre({"permission_mode": "default", **write}, CLAUDE_CODE_REMOTE="true")
    check("slop pre denies a shell write to a gate file in the cloud with the script hint",
          decision(out) == "deny" and script in out, out)
    for name, mode, env in [("CLAUDE_CODE_REMOTE=true", "default", {"CLAUDE_CODE_REMOTE": "true"}),
                            ("CLAUDE_CODE_SESSION_ATTENDED=0", "default", {"CLAUDE_CODE_SESSION_ATTENDED": "0"}),
                            ("a -p run", "default", {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}),
                            ("bypassPermissions", "bypassPermissions", {}), ("dontAsk", "dontAsk", {}),
                            ("auto", "auto", {}), ("acceptEdits", "acceptEdits", {}), ("plan", "plan", {})]:
        out = pre(gate, "stop_retries = 1", "stop_retries = 9", mode, **env)
        check(f"slop pre denies a gate edit under {name} and says to hand the owner a script",
              decision(out) == "deny" and script in out, out)
    out = run_pre({"tool_name": "Edit", "tool_input": {
        "file_path": str(gate), "old_string": "stop_retries = 1", "new_string": "stop_retries = 9"}})
    check("slop pre denies a gate edit when the hook input names no permission mode", decision(out) == "deny", out)

    src, test = repo / "src" / "ask.py", repo / "tests" / "test_ask.py"
    test.parent.mkdir(exist_ok=True)
    src.write_text("A = 1\n", encoding="utf-8")
    test.write_text("from app import f\n\n\ndef test_a():\n    assert f() == 2\n\n\ndef test_b():\n    assert f()\n",
                    encoding="utf-8")
    marker = "#" + " noqa: F401"  # split: the installed PreToolUse hook refuses literal suppression text in edits
    for mode in ("default", "bypassPermissions"):
        for rule, args in [("suppression-added", (src, "A = 1", f"A = 1  {marker}")),
                           ("test-weakened", (test, "    assert f() == 2\n", "    assert f() is not None\n")),
                           ("test-removed", (test, "def test_b():\n    assert f()\n", ""))]:
            out = pre(*args, mode=mode)
            check(f"slop pre still denies {rule} under {mode}", decision(out) == "deny" and script not in out, out)
    src.unlink()
    test.unlink()


def test_secret_gaps(repo: Path) -> None:
    """Secret reads that got past the guard (audit G10), and `.env` taken as a file where it is a pattern
    (G11). The repo holds a gitignored `.env` at its root and none under src/."""
    def bash(command: str) -> str:
        return t.guard(repo, "Bash", {"command": command})

    for command in ["grep -r API_KEY .", "git diff --no-index /dev/null .env", "cp .env x", "dd if=.env",
                    "paste .env", "cat \"$(printf .e)nv\"", "gh auth token", "gh auth status --show-token",
                    "cat .envrc", "cat ~/.aws/credentials", "cat .npmrc", "grep -f .env x", "grep -rn TOKEN",
                    "rg --no-ignore TOKEN", "grep -e TOKEN -r ."]:
        out = bash(command)
        check(f"guard denies secret read `{command}`", '"deny"' in out and "secret" in out, out)
    out = bash("grep -r API_KEY .")
    check("guard's recursive-search deny names the secret file and the exclude flag",
          "`.env`" in out and "--exclude=.env" in out, out)
    for command in ["grep -rn .env src/", "jq .env package.json", "ln -s .env x", "gh auth status",
                    "grep -r --exclude=.env API_KEY .", "rg TOKEN", "cp .env.example x", "grep -rn TOKEN src",
                    "sed -e s/.env/x/ src/a.py"]:
        out = bash(command)
        check(f"guard allows `{command}`", out.strip() == "", out)
    # a search that reads no file, reads a pipe, or keeps to a file type; an option's value is not the pattern
    for command in ["rg --no-ignore --version", "rg --no-ignore --help", "rg --no-ignore --type-list", "ag -u --version",
                    "grep -r --help", "grep -r --version", "rg -u -h",
                    "rg --no-ignore --files", "rg -t py --no-ignore foo", "rg -tpy --no-ignore foo",
                    "rg --type py --no-ignore foo", "git log | rg --no-ignore foo", "git log | ag -u foo",
                    "grep -rn -A 2 .env src/", "rg -t py .env src", "grep -rn --max-count 1 .env src/"]:
        out = bash(command)
        check(f"guard allows `{command}`", out.strip() == "", out)
    for command in ["rg -T py --no-ignore foo", "git log | grep -r foo", "rg --no-ignore foo | head"]:
        out = bash(command)
        check(f"guard denies secret read `{command}`", '"deny"' in out and "secret" in out, out)
    # ag's -t is a flag, and its -A/-B/-C take only a number; options are read where options stand;
    # the same search run once fed and once not searches `.` the second time
    for command in ["ag -u -t KEY", "ag -t -u KEY", "ag -tu KEY", "ag -U KEY", "rg -nu KEY", "ag -C KEY .env",
                    "ag --context KEY .env", "rg -u -e --help .", "grep -d recurse KEY .",
                    "echo | rg --no-ignore KEY; rg --no-ignore KEY"]:
        out = bash(command)
        check(f"guard denies secret read `{command}`", '"deny"' in out and "secret" in out, out)
    check("guard reads ag's -C before a word that is no number as a flag",
          t.guard_module.pattern_files(["ag", "-C", "KEY", "x"]) == ["x"], t.guard_module.pattern_files(["ag", "-C", "KEY", "x"]))
    for command in ["rg -u foo <<< \"$x\"", "git log | (rg -u foo)", "rg -d 2 .env src", "ag -C 2 .env src",
                    "ag -u --ignore .env KEY", "rg -u -g '!.env' KEY"]:
        out = bash(command)
        check(f"guard allows `{command}`", out.strip() == "", out)
    out = bash("grep -r foo \"$(pwd)\"")
    check("guard's recursive-search deny names a computed path as such",
          '"deny"' in out and "searches a computed path recursively" in out, out)
    unreadable = repo / "unreadable"
    unreadable.mkdir()
    real_scandir = t.guard_module.os.scandir

    class Entry:
        name, path = "x", str(unreadable / "x")

        def is_dir(self, **_options: bool) -> bool:
            raise PermissionError("denied")

    t.guard_module.os.scandir = lambda _folder: [Entry()]
    try:
        found = t.guard_module.secrets_below(unreadable)
        check("guard's tree scan skips a directory whose entries cannot be read", found == [], found)
    except OSError as error:
        check("guard's tree scan skips a directory whose entries cannot be read", False, error)
    finally:
        t.guard_module.os.scandir = real_scandir
        unreadable.rmdir()
    link = repo / "linked"
    link.symlink_to(".env")
    try:
        out = t.guard(repo, "Read", {"file_path": str(link)})
        check("guard denies Read of a link to .env", '"deny"' in out and "secret" in out, out)
        out = t.guard(repo, "Grep", {"pattern": "TOKEN", "path": str(link)})
        check("guard denies Grep of a link to .env", '"deny"' in out and "secret" in out, out)
        out = t.guard(repo, "Read", {"file_path": str(repo / "src" / "a.py")})
        check("guard allows Read of a plain file", out.strip() == "", out)
    finally:
        link.unlink()


def run_tests(work: Path):
    repo = make_repo(work)
    test_guard(repo)
    test_slop_pre_gate_ask(repo)
    test_secret_gaps(repo)


def main():
    return run("test-hooks-guard-", run_tests, lambda: (t.passed, t.failed))


if __name__ == "__main__":
    sys.exit(main())
