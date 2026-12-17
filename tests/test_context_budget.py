"""The context budget hook. Feeds scripts/context_budget.py the JSON Claude Code would send, with a
throwaway transcript. No model, no network. Run: python3 tests/test_context_budget.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
HOOK = PLUGIN / "scripts" / "context_budget.py"


def assistant(tokens: int, sidechain: bool = False) -> dict:
    return {"type": "assistant", "isSidechain": sidechain,
            "message": {"role": "assistant", "content": [],
                        "usage": {"input_tokens": 10, "cache_read_input_tokens": tokens - 110,
                                  "cache_creation_input_tokens": 100, "output_tokens": 5000}}}


def write_transcript(path: Path, *entries: dict) -> None:
    path.write_text("".join(json.dumps(entry) + "\n" for entry in entries) + "not json\n", encoding="utf-8")


def hook(cwd: Path, transcript: Path, event: str = "PostToolUse", env: dict | None = None, **extra) -> str:
    payload = {"hook_event_name": event, "cwd": str(cwd), "transcript_path": str(transcript), **extra}
    host = {"NONSLOP_BUDGET_TOKENS", "CLAUDE_CODE_REMOTE", "CLAUDE_CODE_AUTO_COMPACT_WINDOW",
            "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"}
    environ = {key: value for key, value in os.environ.items() if key not in host}
    result = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True,
                            text=True, check=False, env={**environ, **(env or {})})
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def context_of(out: str) -> str:
    """The additionalContext of a hook's output; asserts it is not a block and says to carry on."""
    parsed = json.loads(out)
    assert "decision" not in parsed and "reason" not in parsed, parsed
    text = parsed["hookSpecificOutput"]["additionalContext"]
    assert "state file" in text and "same turn" in text, text
    assert not re.search(r"\b(end|stop|stopped)\b|fresh session|new work", text), text
    return text


def main() -> None:
    scratch_root = ROOT / ".claude" / "tmp"
    scratch_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=scratch_root, prefix="test-budget-"))
    try:
        # `work` is a repository without .nonslop.toml, so no lookup climbs into this checkout's own config.
        subprocess.run(["git", "init", "-q", str(work)], check=True)
        repo = work / "home" / "repo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        config = repo / ".nonslop.toml"
        config.write_text("[commands]\n", encoding="utf-8")
        transcript = work / "t.jsonl"

        write_transcript(transcript, assistant(250_000), assistant(199_999), {"type": "user", "message": {}})
        assert hook(repo, transcript) == "", "under the default budget passes"

        write_transcript(transcript, assistant(150_000), assistant(200_000), assistant(900_000, sidechain=True))
        out = json.loads(hook(repo, transcript))
        assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUse", out
        assert "200,000 tokens" in context_of(json.dumps(out)), out

        out = json.loads(hook(repo, transcript, event="UserPromptSubmit"))
        assert out["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit" and context_of(json.dumps(out))

        # Once per crossing: with a session id, a second over-budget call prints nothing until a call under it.
        for event in ("PostToolBatch", "PostToolUse", "UserPromptSubmit"):
            sid = f"once-{event}"
            assert context_of(hook(repo, transcript, event=event, session_id=sid, tool_calls=[]))
            assert hook(repo, transcript, event=event, session_id=sid, tool_calls=[]) == "", "said once"
            write_transcript(transcript, assistant(100_000))
            assert hook(repo, transcript, event=event, session_id=sid, tool_calls=[]) == "", "under the budget"
            write_transcript(transcript, assistant(150_000), assistant(200_000))
            assert context_of(hook(repo, transcript, event=event, session_id=sid, tool_calls=[])), "the next crossing says it again"
        write_transcript(transcript, assistant(150_000), assistant(200_000), assistant(900_000, sidechain=True))
        sessions = repo / ".claude" / "tmp" / "nonslop" / "sessions"
        shutil.rmtree(sessions)
        sessions.parent.mkdir(parents=True, exist_ok=True)
        sessions.write_text("a file, so scratch cannot be written", encoding="utf-8")
        for _ in range(2):
            assert context_of(hook(repo, transcript, session_id="no-scratch",
                                   context_window={"context_window_size": 1_000_000})), \
                "unwritable scratch with a window (the window is stored in scratch): said every time"
            assert "an estimated" in context_of(hook(repo, transcript, session_id="no-scratch", transcript_path="",
                                                     tool_input={}, tool_response="y" * (4 * 180_000))), \
                "unwritable scratch in a cloud session (the estimate is kept in scratch): said every time"
        sessions.unlink()

        assert hook(repo, transcript, agent_id="a1") == "", "subagents are skipped"
        assert context_of(hook(repo / "src", transcript)), "a subfolder uses its repository's config"
        assert hook(work, transcript) == "", "a repository root without .nonslop.toml looks no further"

        # Claude Code 2.1.345 sends context_window.context_window_size; with no budget_tokens in the file the
        # default is three quarters of it, capped at 200000.
        write_transcript(transcript, assistant(160_000))
        assert hook(repo, transcript) == "", "no window: the default stays 200000"
        assert "budget of 150,000" in context_of(hook(repo, transcript, context_window={"context_window_size": 200_000})), \
            "a 200K window gets 150000"
        assert hook(repo, transcript, context_window={"context_window_size": 1_000_000}) == "", \
            "a 1M window is capped at 200000"
        for malformed in ({"context_window_size": 0}, {"context_window_size": "200000"}, {"context_window_size": True},
                          {}, 200_000, None):
            assert hook(repo, transcript, context_window=malformed) == "", f"malformed window {malformed!r} is ignored"
        write_transcript(transcript, assistant(200_000))
        assert "budget of 200,000" in context_of(hook(repo, transcript, context_window={"context_window_size": 1_000_000}))
        out = json.loads(hook(repo, transcript, event="PostToolBatch", context_window={"context_window_size": 1_000_000},
                              tool_calls=[]))
        context = out["hookSpecificOutput"]
        assert context["hookEventName"] == "PostToolBatch" and "state file" in context["additionalContext"], \
            "PostToolBatch adds context instead of ending the turn"
        write_transcript(transcript, assistant(160_000))
        config.write_text("[context]\nbudget_tokens = 170000\n", encoding="utf-8")
        assert hook(repo, transcript, context_window={"context_window_size": 200_000}) == "", \
            "budget_tokens in the file wins over the window"
        config.write_text("[context]\nbudget_tokens = 0\n", encoding="utf-8")
        assert hook(repo, transcript, context_window={"context_window_size": 200_000}) == "", "0 still turns it off"
        write_transcript(transcript, assistant(150_000), assistant(200_000), assistant(900_000, sidechain=True))

        config.write_text("[context]\nbudget_tokens = 300000\n", encoding="utf-8")
        assert hook(repo, transcript) == "", "the configured budget replaces the default"
        assert context_of(hook(repo, transcript, env={"NONSLOP_BUDGET_TOKENS": "1000"})), \
            "NONSLOP_BUDGET_TOKENS replaces [context] budget_tokens"
        assert hook(repo, transcript, env={"NONSLOP_BUDGET_TOKENS": "0"}) == "", "NONSLOP_BUDGET_TOKENS=0 turns it off"
        assert hook(repo, transcript, env={"NONSLOP_BUDGET_TOKENS": "lots"}) == "", "a non-number falls back to the file"
        config.write_text("[context]\nbudget_tokens = 0\n", encoding="utf-8")
        assert hook(repo, transcript) == "", "0 turns it off"
        config.write_text("[context\n", encoding="utf-8")
        assert hook(repo, transcript) == "", "an invalid config fails open"
        config.write_text("[commands]\n", encoding="utf-8")

        assert hook(repo, work / "missing.jsonl") == "", "a missing transcript fails open"
        write_transcript(transcript, assistant(300_000), {"type": "system", "subtype": "compact_boundary"})
        assert hook(repo, transcript, event="UserPromptSubmit") == "", "usage from before a compaction is not counted"
        synthetic = {"type": "assistant", "message": {"model": "<synthetic>", "usage": {"input_tokens": 0}}}
        write_transcript(transcript, assistant(300_000), synthetic)
        assert context_of(hook(repo, transcript)), "a synthetic placeholder hides nothing"
        bad = subprocess.run([sys.executable, str(HOOK)], input="[1, 2]", capture_output=True, text=True, check=False)
        assert bad.returncode == 0 and bad.stdout == "" and bad.stderr == "", "input that is not an object fails open"
        write_transcript(transcript, {"type": "assistant", "message": {"content": []}})
        assert hook(repo, transcript) == "", "a transcript without usage fails open"

        # A cloud session sends an empty transcript_path: the hook estimates from what passes through it.
        assert hook(repo, transcript, tool_input={"command": "ls"}, tool_response="x" * 100, session_id="cloud-1",
                    transcript_path="") == "", \
            "a small cloud session stays under the budget"
        big = "y" * (4 * 180_000)
        assert "an estimated" in context_of(hook(repo, transcript, tool_input={}, tool_response=big, session_id="cloud-1",
                                                 transcript_path="")), "the estimate adds up across calls"
        assert hook(repo, transcript, tool_response="z" * 4000, session_id="cloud-2", transcript_path="") == "", \
            "the estimate is per session"
        estimate = repo / ".claude" / "tmp" / "nonslop" / "sessions" / "cloud-1.context"
        assert estimate.is_file(), "the estimate is kept in scratch"
        estimate.unlink()
        assert hook(repo, transcript, prompt="hi", event="UserPromptSubmit", session_id="cloud-1",
                    transcript_path="") == "", \
            "a cleared estimate (compaction) starts over"
        assert hook(repo, transcript, tool_response=big, transcript_path="") == "", "no session id fails open"
        calls = [{"tool_input": {}, "tool_response": "w" * (4 * 100_000)}] * 2
        out = json.loads(hook(repo, transcript, event="PostToolBatch", tool_calls=calls, session_id="cloud-3",
                              transcript_path=""))
        assert "an estimated" in out["hookSpecificOutput"]["additionalContext"], "a batch counts every call"
        # A crash is swallowed (fails open) and prints nothing, so seed the estimate past the budget: a
        # malformed batch that is handled adds nothing and still reports.
        for index, junk in enumerate(("junk", [1, None, "x"])):
            (estimate.parent / f"cloud-4{index}.context").write_text(str(4 * 200_000), encoding="utf-8")
            out = json.loads(hook(repo, transcript, event="PostToolBatch", tool_calls=junk, session_id=f"cloud-4{index}",
                                  transcript_path=""))
            assert "estimated 230,000 tokens" in out["hookSpecificOutput"]["additionalContext"], \
                f"a malformed batch {junk!r} adds nothing and does not crash"

        # SessionStart on compact clears the sent marker and the estimate, so the next crossing reports again.
        sessions = estimate.parent
        crossing = {"tool_input": {}, "tool_response": big, "session_id": "cloud-5", "transcript_path": ""}
        assert "an estimated" in context_of(hook(repo, transcript, **crossing)), "cloud session crosses the budget"
        assert (sessions / "cloud-5.sent").is_file()
        assert hook(repo, transcript, **crossing) == "", "one message per crossing"

        def session_start(source: str) -> None:
            payload = {"hook_event_name": "SessionStart", "cwd": str(repo), "source": source, "session_id": "cloud-5"}
            started = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "session_start.py")],
                                     input=json.dumps(payload), capture_output=True, text=True, check=False)
            assert started.returncode == 0, started.stderr

        (sessions / "cloud-5.sent").unlink()
        session_start("compact")  # no .sent: no error
        (sessions / "cloud-5.sent").write_text("", encoding="utf-8")
        session_start("compact")
        assert not (sessions / "cloud-5.sent").exists() and not (sessions / "cloud-5.context").exists(), \
            "SessionStart compact clears the marker and the estimate"
        assert hook(repo, transcript, tool_response="x" * 100, session_id="cloud-5", transcript_path="") == "", \
            "under the budget after the compaction: nothing"
        assert "an estimated" in context_of(hook(repo, transcript, **crossing)), "the next crossing sends it again"
        (sessions / "cloud-5.sent").write_text("", encoding="utf-8")
        session_start("clear")
        assert not (sessions / "cloud-5.sent").exists(), "SessionStart clear clears the marker"

        # A remote session with no transcript starts its estimate at [context] cloud_base_tokens (150000):
        # a fresh cloud thread already carries that much before the first prompt.
        remote = {"CLAUDE_CODE_REMOTE": "true"}
        config.write_text("[context]\nbudget_tokens = 120000\n", encoding="utf-8")
        fresh = hook(repo, transcript, "UserPromptSubmit", env=remote, prompt="hi", session_id="remote-1",
                     transcript_path="")
        assert "an estimated 150,000 tokens" in context_of(fresh), f"cloud base fires a 120000 budget: {fresh!r}"
        assert hook(repo, transcript, "UserPromptSubmit", prompt="hi", session_id="remote-2",
                    transcript_path="") == "", "on a laptop the estimate still starts at 30000"
        config.write_text("[context]\nbudget_tokens = 120000\ncloud_base_tokens = 10000\n", encoding="utf-8")
        assert hook(repo, transcript, "UserPromptSubmit", env=remote, prompt="hi", session_id="remote-3",
                    transcript_path="") == "", "cloud_base_tokens sets the base"

        # In a remote session the budget is clamped to 90% of the host's compaction point:
        # (500000 - 20000) * 80 / 100 = 384000, and 90% of that is 345600.
        host = {**remote, "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "500000", "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "80"}
        config.write_text("[context]\nbudget_tokens = 400000\n", encoding="utf-8")

        def at(sid: str, tokens: int, env: dict) -> str:
            """One tool call in session `sid` whose estimate lands at about `tokens` (base 30000 or 150000)."""
            base = 150_000 if env.get("CLAUDE_CODE_REMOTE") == "true" else 30_000
            (sessions / f"{sid}.context").write_text(str(4 * (tokens - base)), encoding="utf-8")
            return hook(repo, transcript, env=env, tool_input={}, tool_response="", session_id=sid,
                        transcript_path="")

        assert at("clamp-1", 340_000, host) == "", "under the clamped budget: nothing"
        clamped = context_of(at("clamp-2", 350_000, host))
        assert "budget of 345,600" in clamped and "384,000" in clamped, f"clamped budget fires: {clamped!r}"
        assert "an estimated" in clamped, "the remote note says the figure is an estimate"
        assert at("clamp-3", 350_000, {k: v for k, v in host.items() if k != "CLAUDE_CODE_REMOTE"}) == "", \
            "on a laptop the host's compaction point does not clamp"
        for label, env in (
                ("no window", remote),
                ("garbage window", {**host, "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "lots"}),
                ("empty window", {**host, "CLAUDE_CODE_AUTO_COMPACT_WINDOW": ""}),
                ("zero window", {**host, "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "0"}),
                ("garbage pct", {**host, "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "most"}),
                ("zero pct", {**host, "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "0"})):
            assert at(f"noclamp-{label.replace(' ', '-')}", 350_000, env) == "", f"{label}: budget unclamped"
        overridden = context_of(at("clamp-4", 350_000, {**host, "NONSLOP_BUDGET_TOKENS": "900000"}))
        assert "budget of 345,600" in overridden, f"NONSLOP_BUDGET_TOKENS is clamped too: {overridden!r}"

        # An unset percentage counts as 100: window 300000 compacts at 280000, so 300000 clamps to 252000.
        config.write_text("[context]\nbudget_tokens = 300000\n", encoding="utf-8")
        unset_pct = {**remote, "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "300000"}
        assert at("unset-pct-1", 250_000, unset_pct) == "", "under 252000: nothing"
        unset = context_of(at("unset-pct-2", 260_000, unset_pct))
        assert "budget of 252,000" in unset and "280,000" in unset, f"unset pct clamps as 100: {unset!r}"

        # A clamp below the cloud base fires once per crossing, not on every call.
        small = {**remote, "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "100000", "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "50"}
        config.write_text("[context]\nbudget_tokens = 400000\n", encoding="utf-8")
        first = context_of(at("clamp-5", 150_000, small))
        assert "budget of 36,000" in first, f"(100000 - 20000) * 50% * 90% = 36000: {first!r}"
        assert at("clamp-5", 150_000, small) == "", "the same crossing does not send it twice"
        config.write_text("[commands]\n", encoding="utf-8")

        # UserPromptSubmit gets no window: it uses the one this session's last tool hook saw.
        write_transcript(transcript, assistant(160_000))
        assert hook(repo, transcript, event="UserPromptSubmit", session_id="s-win") == "", \
            "no stored window: 200000"
        out = json.loads(hook(repo, transcript, event="PostToolBatch", session_id="s-win", tool_calls=[],
                              context_window={"context_window_size": 200_000}))
        assert "budget of 150,000" in out["hookSpecificOutput"]["additionalContext"], out
        write_transcript(transcript, assistant(100_000))
        hook(repo, transcript, event="UserPromptSubmit", session_id="s-win")  # under the budget: re-arms the message
        write_transcript(transcript, assistant(160_000))
        out = json.loads(hook(repo, transcript, event="UserPromptSubmit", session_id="s-win"))
        assert "budget of 150,000" in out["hookSpecificOutput"]["additionalContext"], \
            "UserPromptSubmit uses the stored window"
        assert hook(repo, transcript, event="UserPromptSubmit", session_id="s-other") == "", \
            "the stored window is per session"

        config.unlink()
        write_transcript(transcript, assistant(500_000))
        assert hook(repo, transcript) == "", "an unwired project gets nothing"
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("context budget: all passed")


main()
