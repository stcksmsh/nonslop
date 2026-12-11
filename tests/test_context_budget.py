"""The context budget hook. Feeds scripts/context_budget.py the JSON Claude Code would send, with a
throwaway transcript. No model, no network. Run: python3 tests/test_context_budget.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "scripts" / "context_budget.py"


def assistant(tokens: int, sidechain: bool = False) -> dict:
    return {"type": "assistant", "isSidechain": sidechain,
            "message": {"role": "assistant", "content": [],
                        "usage": {"input_tokens": 10, "cache_read_input_tokens": tokens - 110,
                                  "cache_creation_input_tokens": 100, "output_tokens": 5000}}}


def write_transcript(path: Path, *entries: dict) -> None:
    path.write_text("".join(json.dumps(entry) + "\n" for entry in entries) + "not json\n", encoding="utf-8")


def hook(cwd: Path, transcript: Path, event: str = "PostToolUse", env: dict | None = None, **extra) -> str:
    payload = {"hook_event_name": event, "cwd": str(cwd), "transcript_path": str(transcript), **extra}
    environ = {key: value for key, value in os.environ.items() if key != "NONSLOP_BUDGET_TOKENS"}
    result = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True,
                            text=True, check=False, env={**environ, **(env or {})})
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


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
        assert out["decision"] == "block" and "200,000 tokens" in out["reason"], out
        assert "Checkpoint now" in out["reason"], out

        out = json.loads(hook(repo, transcript, event="UserPromptSubmit"))
        context = out["hookSpecificOutput"]
        assert context["hookEventName"] == "UserPromptSubmit" and "Checkpoint now" in context["additionalContext"]

        assert hook(repo, transcript, agent_id="a1") == "", "subagents are skipped"
        assert json.loads(hook(repo / "src", transcript))["decision"] == "block", "a subfolder uses its repository's config"
        assert hook(work, transcript) == "", "a repository root without .nonslop.toml looks no further"

        # Claude Code 2.1.345 sends context_window.context_window_size; with no budget_tokens in the file the
        # default is three quarters of it, capped at 200000.
        write_transcript(transcript, assistant(160_000))
        assert hook(repo, transcript) == "", "no window: the default stays 200000"
        out = json.loads(hook(repo, transcript, context_window={"context_window_size": 200_000}))
        assert out["decision"] == "block" and "budget of 150,000" in out["reason"], "a 200K window gets 150000"
        assert hook(repo, transcript, context_window={"context_window_size": 1_000_000}) == "", \
            "a 1M window is capped at 200000"
        for malformed in ({"context_window_size": 0}, {"context_window_size": "200000"}, {"context_window_size": True},
                          {}, 200_000, None):
            assert hook(repo, transcript, context_window=malformed) == "", f"malformed window {malformed!r} is ignored"
        write_transcript(transcript, assistant(200_000))
        out = json.loads(hook(repo, transcript, context_window={"context_window_size": 1_000_000}))
        assert out["decision"] == "block" and "budget of 200,000" in out["reason"], out
        out = json.loads(hook(repo, transcript, event="PostToolBatch", context_window={"context_window_size": 1_000_000},
                              tool_calls=[]))
        context = out["hookSpecificOutput"]
        assert context["hookEventName"] == "PostToolBatch" and "Checkpoint now" in context["additionalContext"], \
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
        assert json.loads(hook(repo, transcript, env={"NONSLOP_BUDGET_TOKENS": "1000"}))["decision"] == "block", \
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
        assert json.loads(hook(repo, transcript))["decision"] == "block", "a synthetic placeholder hides nothing"
        bad = subprocess.run([sys.executable, str(HOOK)], input="[1, 2]", capture_output=True, text=True, check=False)
        assert bad.returncode == 0 and bad.stdout == "" and bad.stderr == "", "input that is not an object fails open"
        write_transcript(transcript, {"type": "assistant", "message": {"content": []}})
        assert hook(repo, transcript) == "", "a transcript without usage fails open"

        # A cloud session sends an empty transcript_path: the hook estimates from what passes through it.
        assert hook(repo, transcript, tool_input={"command": "ls"}, tool_response="x" * 100, session_id="cloud-1",
                    transcript_path="") == "", \
            "a small cloud session stays under the budget"
        big = "y" * (4 * 180_000)
        out = json.loads(hook(repo, transcript, tool_input={}, tool_response=big, session_id="cloud-1", transcript_path=""))
        assert out["decision"] == "block" and "an estimated" in out["reason"], "the estimate adds up across calls"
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
        (estimate.parent / "cloud-4.context").write_text(str(4 * 200_000), encoding="utf-8")
        for junk in ("junk", [1, None, "x"]):
            out = json.loads(hook(repo, transcript, event="PostToolBatch", tool_calls=junk, session_id="cloud-4",
                                  transcript_path=""))
            assert "estimated 230,000 tokens" in out["hookSpecificOutput"]["additionalContext"], \
                f"a malformed batch {junk!r} adds nothing and does not crash"

        # UserPromptSubmit gets no window: it uses the one this session's last tool hook saw.
        write_transcript(transcript, assistant(160_000))
        assert hook(repo, transcript, event="UserPromptSubmit", session_id="s-win") == "", \
            "no stored window: 200000"
        out = json.loads(hook(repo, transcript, event="PostToolBatch", session_id="s-win", tool_calls=[],
                              context_window={"context_window_size": 200_000}))
        assert "budget of 150,000" in out["hookSpecificOutput"]["additionalContext"], out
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
