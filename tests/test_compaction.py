"""PreCompact snapshot and the SessionStart that follows a compaction, plus the state file freshness warning.

Builds a throwaway repository with a bare `origin`, wires it, and feeds each hook the JSON Claude
Code would send. No model, no network. Run: python3 tests/test_compaction.py
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CONFIG = """\
[state]
file = "docs/STATE.md"

[env]
scratch = ".claude/tmp"
"""
STATE = "# State 2026-12-02\n## Goal\nShip the widget.\n"
RESUME = "You are the coordinator. Continue where you were"
WARNING = "WARNING: this docs/STATE.md differs from origin/main"
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:400]}")


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"git {' '.join(args)}: {result.stderr}"
    return result.stdout.strip()


def hook(script: str, payload: dict) -> tuple[int, str]:
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / script)], input=json.dumps(payload),
                            capture_output=True, text=True, check=False)
    return result.returncode, result.stdout


def clone(work: Path, origin: Path, name: str) -> Path:
    repo = work / name
    git(work, "clone", "-q", str(origin), str(repo))
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    return repo


def make_repo(work: Path) -> tuple[Path, Path]:
    origin = work / "origin.git"
    git(work, "init", "-q", "--bare", "-b", "main", str(origin))
    repo = clone(work, origin, "repo")
    (repo / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    (repo / ".gitignore").write_text(".claude/tmp/\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "STATE.md").write_text(STATE, encoding="utf-8")
    git(repo, "add", ".nonslop.toml", ".gitignore", "docs/STATE.md")
    git(repo, "commit", "-qm", "base")
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "remote", "set-head", "origin", "main")
    git(repo, "switch", "-qc", "claude/widget")
    (repo / "widget.py").write_text("W = 3\n", encoding="utf-8")
    git(repo, "add", "widget.py")
    git(repo, "commit", "-qm", "widget")
    git(repo, "push", "-q", "-u", "origin", "claude/widget")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "main")
    records = repo / ".claude" / "tmp" / "nonslop" / "slices"
    records.mkdir(parents=True)
    record = {"branch": "claude/widget", "status": "open", "scope_in": ["widget.py"], "done": [],
              "verify": {"sha": head, "ok": True}, "reviews": [{"sha": head, "verdict": "clean"}]}
    (records / "claude_widget.json").write_text(json.dumps(record), encoding="utf-8")
    (records / "claude_old.json").write_text(json.dumps({"branch": "claude/old", "status": "merged"}), encoding="utf-8")
    return origin, repo


def transcript(work: Path, name: str, entries: list[dict]) -> str:
    path = work / f"{name}.jsonl"
    path.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")
    return str(path)


def test_pre_compact(repo: Path) -> None:
    code, out = hook("pre_compact.py", {"cwd": str(repo), "session_id": "s1", "hook_event_name": "PreCompact",
                                        "trigger": "auto"})
    check("pre_compact exits 0", code == 0, code)
    check("pre_compact prints summary instructions", "Keep, verbatim" in out and "step in progress" in out, out)
    # Nothing on disk keeps review findings or which PR a step waits on, so the summary must keep them.
    check("pre_compact keeps findings and waited-on PR numbers",
          "Review findings, builder reports" in out and "which pull request numbers" in out, out)
    check("pre_compact does not ban findings or PR numbers",
          "no slice lists, pull request numbers, review findings" not in out, out)
    check("pre_compact instructions under 10,000 characters", 0 < len(out) < 10_000, len(out))
    snapshot = repo / ".claude" / "tmp" / "nonslop" / "compact-s1.md"
    text = snapshot.read_text(encoding="utf-8") if snapshot.is_file() else ""
    head = git(repo, "rev-parse", "origin/claude/widget")[:9]
    check("snapshot holds the open slice record",
          f"- claude/widget: status open; PR unknown; head {head}; verify ok {head}; review clean {head}" in text, text)
    check("snapshot holds the status lines", "`nonslop status --no-remote`:" in text and "claude/widget @" in text, text)
    check("snapshot leaves out closed slices", "claude/old" not in text, text)


def test_session_start_compact(work: Path, repo: Path) -> None:
    typed = transcript(work, "typed", [
        {"type": "user", "message": {"role": "user", "content": "<command-name>/nonslop:coordinator</command-name>"}}])
    skill = transcript(work, "skill", [
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "name": "Skill", "input": {"skill": "nonslop:coordinator"}}]}}])
    builder = transcript(work, "builder", [
        {"type": "user", "message": {"role": "user", "content": "Do not run /nonslop:coordinator, you are a builder."}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "content": "<command-name>/nonslop:coordinator</command-name>"}]}}])

    def start(transcript_path: str, session_id: str = "s1", source: str = "compact") -> str:
        payload = {"cwd": str(repo), "session_id": session_id, "source": source, "transcript_path": transcript_path}
        return hook("session_start.py", payload)[1]

    out = start(typed)
    check("compact, typed coordinator: resume line first", out.startswith(RESUME), out[:200])
    state_at, snapshot_at = out.find("## Current state (docs/STATE.md)"), out.find("## Snapshot from before the compaction")
    check("compact: state file printed, then the snapshot", 0 < state_at < snapshot_at, (state_at, snapshot_at))
    check("compact: snapshot carries the slice", "- claude/widget: status open" in out[snapshot_at:], out[snapshot_at:])
    check("compact, Skill tool coordinator: resume line", start(skill).startswith(RESUME))
    out = start(builder)
    check("compact, builder transcript: no resume line", RESUME not in out and "# nonslop" in out, out[:200])
    check("compact, no transcript: no resume line", RESUME not in start(""))
    check("compact, unreadable transcript: no resume line", RESUME not in start(str(work / "missing.jsonl")))
    out = start(typed, session_id="s2")
    check("compact, no snapshot for the session: the rest still printed",
          "Snapshot from before" not in out and "## Current state" in out and out.startswith(RESUME), out[:200])
    out = start(typed, source="startup")
    check("startup: no resume line, no snapshot", RESUME not in out and "Snapshot from before" not in out, out[:200])
    payload = {"cwd": str(repo), "session_id": "s1", "source": "compact", "transcript_path": typed, "agent_id": "a1"}
    out = hook("session_start.py", payload)[1]
    check("compact inside a subagent: no resume line, no snapshot",
          RESUME not in out and "Snapshot from before" not in out and "# nonslop" in out, out[:200])


def test_pre_compact_robust(work: Path, repo: Path) -> None:
    state = repo / ".claude" / "tmp" / "nonslop"
    bad = state / "slices" / "claude_bad.json"
    bad.write_text(json.dumps({"branch": "claude/bad", "status": "open", "verify": "not a dict"}), encoding="utf-8")
    code, out = hook("pre_compact.py", {"cwd": str(repo), "session_id": "bad", "trigger": "auto"})
    bad.unlink()
    check("malformed record: exit 0 and instructions still printed", code == 0 and "Keep, verbatim" in out, (code, out))
    log = state / "pre-compact.jsonl"
    check("malformed record: the error is logged", log.is_file()
          and "AttributeError" in log.read_text(encoding="utf-8"), log.read_text(encoding="utf-8") if log.is_file() else "")
    hostile = "../../../escape/x"
    code, _ = hook("pre_compact.py", {"cwd": str(repo), "session_id": hostile, "trigger": "auto"})
    inside = [path.name for path in state.glob("compact-*.md")]
    check("hostile session id: snapshot lands inside the state dir",
          code == 0 and "compact-_________escape_x.md" in inside
          and not (work / "escape").exists() and not (repo / ".claude" / "escape").exists(), inside)
    out = hook("session_start.py", {"cwd": str(repo), "session_id": hostile, "source": "compact"})[1]
    check("hostile session id: session start reads it back", "## Snapshot from before the compaction" in out, out[-400:])


def test_freshness(work: Path, origin: Path, repo: Path) -> None:
    def start() -> str:
        return hook("session_start.py", {"cwd": str(repo), "session_id": "f", "source": "startup"})[1]

    out = start()
    check("state identical to origin: no warning", WARNING not in out and "Ship the widget." in out, out[-400:])
    state = repo / "docs" / "STATE.md"
    state.write_text(STATE + "## Decisions\nLocal, not merged.\n", encoding="utf-8")
    out = start()
    check("local edit: warning, not behind, local file still printed",
          f"{WARNING}:docs/STATE.md; the main checkout's HEAD is not behind origin/main" in out
          and "Local, not merged." in out, out[-600:])
    state.write_text(STATE, encoding="utf-8")
    other = clone(work, origin, "other")
    (other / "docs" / "STATE.md").write_text(STATE + "## Next\nNewer.\n", encoding="utf-8")
    git(other, "commit", "-qam", "newer state")
    git(other, "push", "-q", "origin", "main")
    out = start()
    check("stale checkout: warning with commits behind",
          f"{WARNING}:docs/STATE.md; the main checkout's HEAD is 1 commit(s) behind origin/main." in out
          and "Newer." not in out, out[-600:])
    git(repo, "remote", "set-url", "origin", str(work / "gone.git"))
    git(repo, "update-ref", "refs/remotes/origin/main", git(repo, "rev-parse", "HEAD"))
    state.write_text(STATE + "edited offline\n", encoding="utf-8")
    out = start()
    check("fetch fails: no warning, state still printed", WARNING not in out and "edited offline" in out, out[-400:])


def test_not_wired(work: Path) -> None:
    plain = work / "plain"
    plain.mkdir()
    git(plain, "init", "-q")
    for script in ("pre_compact.py", "session_start.py"):
        code, out = hook(script, {"cwd": str(plain), "session_id": "s1", "source": "compact"})
        check(f"not wired: {script} prints nothing", code == 0 and out == "", out[:200])


def main() -> int:
    scratch_root = ROOT / ".claude" / "tmp"
    scratch_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=scratch_root, prefix="test-compaction-"))
    try:
        origin, repo = make_repo(work)
        test_pre_compact(repo)
        test_session_start_compact(work, repo)
        test_pre_compact_robust(work, repo)
        test_freshness(work, origin, repo)
        test_not_wired(work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
