"""A session that starts outside any repository, and the CLI on PATH. Run: python3 tests/test_session_root.py

`start_dir` picks the one wired repository directly below a session folder that is not a repository;
slopstop's `hook_root` follows the same rule; SessionStart writes `cli/` onto PATH through $CLAUDE_ENV_FILE.
"""
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
sys.path.insert(0, str(PLUGIN / "scripts"))
sys.path.insert(0, str(PLUGIN / "tools" / "slopstop"))
start_dir = importlib.import_module("nonslop_config").start_dir
hook_root = importlib.import_module("slop").hook_root

BUDGET = PLUGIN / "scripts" / "context_budget.py"


def repo(path: Path, wired: bool) -> Path:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    if wired:
        (path / ".nonslop.toml").write_text("[commands]\n", encoding="utf-8")
    return path


def run_late(payload: dict, remote: bool = False) -> str:
    env = {key: value for key, value in os.environ.items() if key != "CLAUDE_CODE_REMOTE"}
    if remote:
        env["CLAUDE_CODE_REMOTE"] = "true"
    result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "session_start.py"), "--late"],
                            input=json.dumps(payload), capture_output=True, text=True, check=False, env=env)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def session(cwd: Path, *args: str, env: dict | None = None, source: str = "resume") -> None:
    payload = {"hook_event_name": "SessionStart", "source": source, "cwd": str(cwd), "session_id": "s-v"}
    subprocess.run([sys.executable, str(PLUGIN / "scripts" / "session_start.py"), *args], input=json.dumps(payload),
                   env=env, capture_output=True, text=True, check=True)


def cli(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(PLUGIN / "cli" / "nonslop"), *args], cwd=cwd, capture_output=True,
                          text=True, check=False)


def check_resume_path(work: Path, unwired: Path) -> None:
    """A resumed session gets this version's CLI first on PATH, also in an unwired folder, and once."""
    older = work / "older" / "cli"
    older.mkdir(parents=True)
    (older / "nonslop").write_text("#!/bin/sh\necho older\n", encoding="utf-8")
    (older / "nonslop").chmod(0o755)
    env_file = work / "resume.sh"
    for before in ("", f'export PATH={PLUGIN / "cli"}:"$PATH"\nexport PATH={older}:"$PATH"\n'):
        env_file.write_text(before, encoding="utf-8")
        for _ in range(2):
            session(unwired, "--resume", env={**os.environ, "CLAUDE_ENV_FILE": str(env_file)})
        lines = env_file.read_text(encoding="utf-8").splitlines()
        assert lines[:-1] == before.splitlines() and str(PLUGIN / "cli") in lines[-1], lines
        found = subprocess.run(["sh", "-c", f'. "{env_file}"; command -v nonslop'], capture_output=True, text=True,
                               check=True).stdout.strip()
        assert found == str(PLUGIN / "cli" / "nonslop"), found


def check_versions(project: Path) -> None:
    """The CLI warns once when it is older than the recorded hooks version, and its exit code stays."""
    version = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    record = project / ".claude" / "tmp" / "nonslop" / "hooks-version"
    plain = cli(project, "slice", "show", "claude/none")
    assert not record.exists() and "warning" not in plain.stderr and plain.returncode, plain.stderr
    for args, source in ((("--resume",), "resume"), ((), "startup")):
        record.unlink(missing_ok=True)
        session(project, *args, source=source)
        assert record.read_text(encoding="utf-8") == version, source
    assert "/reload-plugins" not in cli(project, "slice", "show", "claude/none").stderr
    newer = "0.10000.0"  # sorts before the current version as a string, after it as numbers
    record.write_text(newer, encoding="utf-8")
    other = cli(project, "slice", "show", "claude/none")
    warnings = [line for line in other.stderr.splitlines() if "/reload-plugins" in line]
    assert len(warnings) == 1 and version in warnings[0] and newer in warnings[0], other.stderr
    assert "restart the session" in warnings[0], warnings
    assert other.returncode == plain.returncode and other.stdout == plain.stdout, (other.returncode, plain.returncode)
    for older in ("0.0.1", "0.2.9"):  # an older session started last: nothing is wrong with this CLI
        record.write_text(older, encoding="utf-8")
        assert cli(project, "slice", "show", "claude/none").stderr == plain.stderr, older
    for unreadable in (b"\xff\xfe", b"not a version"):
        record.write_bytes(unreadable)
        assert cli(project, "slice", "show", "claude/none").stderr == plain.stderr, unreadable
    record.unlink()
    record.mkdir()
    assert cli(project, "slice", "show", "claude/none").stderr == plain.stderr
    (project / ".nonslop.toml").write_text('env = "x"\n', encoding="utf-8")
    mistyped = cli(project, "slice", "show", "claude/none").stderr
    assert "warn_other_version" not in mistyped, mistyped


def check_linked_claude_dir(work: Path) -> None:
    """git cannot look through a linked .claude: init says so instead of printing git's `fatal:`."""
    project = repo(work / "linked", wired=False)
    (work / "claude-home").mkdir()
    (project / ".claude").symlink_to(work / "claude-home")
    result = cli(project, "init")
    out = result.stdout + result.stderr
    assert "fatal:" not in out and ".claude is a link to" in out and "re-includes" not in out, out
    assert "settings.local.json" not in (project / ".gitignore").read_text(encoding="utf-8")


def main() -> None:
    # The system temp folder, not .claude/tmp: the case under test is a session outside every repository,
    # and anything under this checkout is inside one.
    work = Path(tempfile.mkdtemp(prefix="nonslop-test-root-"))
    try:
        home = work / "home"
        home.mkdir()
        repo(home / "plain", wired=False)
        (home / "notes").mkdir()
        project_a = repo(home / "project_a", wired=True)

        assert start_dir({"cwd": str(home)}) == project_a, "the one wired repository below is picked"
        assert hook_root({"cwd": str(home)}) == project_a, "slopstop picks the same repository"
        assert start_dir({"cwd": str(project_a / "src")}) == project_a / "src", "inside a repository nothing changes"
        assert start_dir({"cwd": str(project_a.parent / "plain")}) == project_a.parent / "plain", \
            "a repository never looks below itself"

        transcript = work / "t.jsonl"
        transcript.write_text(json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 250_000}}}) + "\n",
                              encoding="utf-8")
        budget = subprocess.run([sys.executable, str(BUDGET)], capture_output=True, text=True, check=False,
                                input=json.dumps({"hook_event_name": "PostToolUse", "cwd": str(home),
                                                  "transcript_path": str(transcript)}))
        assert "additionalContext" in json.loads(budget.stdout)["hookSpecificOutput"], "the budget hook uses the repository below"

        clone = repo(home / "nonslop", wired=True)  # tools/cloud/setup.sh clones nonslop beside the project
        (clone / "plugin" / ".claude-plugin").mkdir(parents=True)
        (clone / "plugin" / ".claude-plugin" / "plugin.json").write_text('{"name": "nonslop"}', encoding="utf-8")
        assert start_dir({"cwd": str(home)}) == project_a, "a nonslop checkout beside the project does not count"
        assert hook_root({"cwd": str(home)}) == project_a, "slopstop: the nonslop checkout does not count either"
        old = repo(home / "nonslop-old", wired=True)  # a checkout from before the manifest moved to plugin/
        (old / ".claude-plugin").mkdir()
        (old / ".claude-plugin" / "plugin.json").write_text('{"name": "nonslop"}', encoding="utf-8")
        assert start_dir({"cwd": str(home)}) == project_a, "an older nonslop checkout does not count either"
        assert hook_root({"cwd": str(home)}) == project_a, "slopstop: nor for slopstop"
        shutil.rmtree(old)

        # SessionStart ran while the repository was still cloning: the first prompt or tool call after it
        # appears adds the start context, once per session.
        late = {"cwd": str(home), "session_id": "s-late", "hook_event_name": "PostToolUse"}
        first = run_late(late)
        context = json.loads(first)["hookSpecificOutput"]
        assert context["hookEventName"] == "PostToolUse" and "# nonslop" in context["additionalContext"], first
        assert run_late({**late, "hook_event_name": "UserPromptSubmit"}) == "", "only once per session"
        assert run_late({**late, "session_id": "s-sub", "agent_id": "a1"}) == "", "subagents get SubagentStart"
        assert run_late({**late, "session_id": ""}) == "", "no session id, no late start"

        # a normal start: SessionStart wrote the record, so --late adds nothing
        start = {"hook_event_name": "SessionStart", "source": "startup", "cwd": str(project_a), "session_id": "s-normal"}
        subprocess.run([sys.executable, str(PLUGIN / "scripts" / "session_start.py")], input=json.dumps(start),
                       capture_output=True, text=True, check=True)
        assert run_late({**late, "cwd": str(project_a), "session_id": "s-normal"}) == "", "SessionStart already ran"
        # a cloud session drops SessionStart's context: the first prompt or tool call carries the rules once more
        cloud = {**late, "cwd": str(project_a), "session_id": "s-normal"}
        prompt = run_late({**cloud, "hook_event_name": "UserPromptSubmit"}, remote=True)
        assert "# nonslop" in prompt, "the first cloud prompt carries the rules"
        assert run_late(cloud, remote=True) == "", "once: the tool call after it stays silent"
        compact = {**start, "source": "compact"}
        subprocess.run([sys.executable, str(PLUGIN / "scripts" / "session_start.py")], input=json.dumps(compact),
                       capture_output=True, text=True, check=True)
        assert "# nonslop" in run_late(cloud, remote=True), "after a compaction the first cloud tool call carries them again"
        assert run_late(cloud, remote=True) == "", "and once after it"

        # a session that moved into a linked worktree has its start record in the main checkout
        subprocess.run(["git", "-C", str(project_a), "add", ".nonslop.toml"], check=True)
        subprocess.run(["git", "-C", str(project_a), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "wire"],
                       check=True)
        tree = work / "tree"
        subprocess.run(["git", "-C", str(project_a), "worktree", "add", "-q", str(tree)], check=True)
        assert run_late({**late, "cwd": str(tree), "session_id": "s-normal"}) == "", "a worktree is not a missed start"

        repo(home / "project_b", wired=True)
        assert start_dir({"cwd": str(home)}) == home, "two wired repositories: none is picked"
        assert hook_root({"cwd": str(home)}) == home, "slopstop: none is picked either"

        env_file = work / "env.sh"
        env = {**os.environ, "CLAUDE_ENV_FILE": str(env_file)}
        payload = json.dumps({"hook_event_name": "SessionStart", "source": "startup", "cwd": str(home / "notes")})
        for _ in range(2):
            result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "session_start.py")], input=payload,
                                    env=env, capture_output=True, text=True, check=False)
            assert result.returncode == 0, result.stderr
        lines = env_file.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1 and lines[0].endswith(':"$PATH"') and str(PLUGIN / "cli") in lines[0], lines
        assert (PLUGIN / "cli" / "nonslop").is_file() and not any((PLUGIN / "bin").glob("*")), "claude.ai refuses files in bin/"

        check_resume_path(work, home / "notes")
        check_versions(repo(home / "project_v", wired=True))
        check_linked_claude_dir(work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("session root: all passed")


main()
