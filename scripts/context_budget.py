#!/usr/bin/env python3
"""PostToolUse and UserPromptSubmit hook: stop a main session whose context has reached the budget.

The context size is the last main-chain assistant message's `usage`: input_tokens plus
cache_read_input_tokens plus cache_creation_input_tokens, read from the transcript Claude Code names
in `transcript_path`. A host can force a larger auto-compact window than the project wants, and a
plugin cannot set env, so this hook enforces `[context] budget_tokens` (default 200000, 0 = off), or
`NONSLOP_BUDGET_TOKENS` from the environment when that is set.

At or over the budget: PostToolUse blocks with the checkpoint message, which Claude Code shows the
model after the tool ran; UserPromptSubmit adds the same message as context, because blocking the
prompt would hide it from the model and leave no way to checkpoint.

A cloud session has no transcript on disk (`transcript_path` is empty), so there the hook estimates:
a fixed allowance for the system prompt and tools, plus the characters of every prompt, tool input and
tool result since the session started or last compacted, at four characters a token, kept per session in
scratch. SessionStart (session_start.py) clears it on compaction. The estimate leaves out the model's own
text, so it runs low; the message says it is an estimate.

Subagents are skipped (`agent_id` in the input): builders and reviewers set `autoCompactWindow` in
their own frontmatter. Fails open: an unreadable transcript or config never blocks.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nonslop_config import (find_config, load_config, parse_config, read_hook_input, session_file,  # noqa: E402
                            start_dir)

DEFAULT_BUDGET = 200_000
TAIL_BYTES = 4 * 1024 * 1024
USAGE_FIELDS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
ESTIMATE_BASE_TOKENS = 30_000  # system prompt, tool definitions and start context of a cloud session
CHARS_PER_TOKEN = 4

MESSAGE = """\
nonslop context budget: this session's context is {estimate}{used:,} tokens, at or over the budget of {budget:,} \
([context] budget_tokens in .nonslop.toml). Checkpoint now and start no new work: write owner decisions, \
open findings and the next step to the state file, commit and push, report to the coordinator (or the \
owner) where you stopped and what comes next, then end the session. The coordinator restarts a fresh one."""


def budget(start: Path) -> int:
    path = find_config(start)
    if path is None:
        return 0
    override = os.environ.get("NONSLOP_BUDGET_TOKENS", "").strip()
    if override:  # set in the environment, it replaces [context] budget_tokens; not a number: the file's value
        try:
            return max(int(override), 0)
        except ValueError:
            pass
    try:
        value = parse_config(path).get("context", {}).get("budget_tokens", DEFAULT_BUDGET)
    except (OSError, ValueError, AttributeError):  # ConfigError and UnicodeDecodeError are ValueErrors
        return 0
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def context_tokens(transcript: str) -> int | None:
    """Tokens in the context at the last main-chain assistant message, or None when unknown."""
    try:
        with open(transcript, "rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - TAIL_BYTES))
            lines = handle.read().splitlines()
    except (OSError, TypeError, ValueError):
        return None
    for raw in reversed(lines):
        if b'"usage"' not in raw and b"compact_boundary" not in raw:
            continue
        try:
            entry = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("type") == "system" and entry.get("subtype") == "compact_boundary":
            return None  # the usage before a compaction is not the context now
        if entry.get("type") != "assistant" or entry.get("isSidechain"):
            continue
        message = entry.get("message")
        if not isinstance(message, dict) or message.get("model") == "<synthetic>":
            continue  # placeholders for API errors and interrupts carry zero usage
        usage = message.get("usage")
        if isinstance(usage, dict):
            return sum(value for field in USAGE_FIELDS if isinstance(value := usage.get(field), int))
    return None


def estimated_tokens(hook_input: dict, start: Path) -> int | None:
    """Add this prompt's or tool call's characters to the session's running count; the estimate, or None."""
    session_id = hook_input.get("session_id")
    loaded = load_config(start)
    if not session_id or loaded is None:
        return None
    if hook_input.get("hook_event_name") == "UserPromptSubmit":
        added = len(str(hook_input.get("prompt", "")))
    else:
        added = sum(len(json.dumps(hook_input.get(key, ""), ensure_ascii=False)) for key in ("tool_input", "tool_response"))
    path = session_file(*loaded, session_id, ".context")
    try:
        chars = int(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        chars = 0
    chars += added
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(chars), encoding="utf-8")
    return ESTIMATE_BASE_TOKENS + chars // CHARS_PER_TOKEN


def main() -> int:
    try:
        return check()
    except (OSError, ValueError, TypeError, AttributeError):  # a budget check never blocks work by crashing
        return 0


def check() -> int:
    hook_input = read_hook_input()
    if not isinstance(hook_input, dict) or hook_input.get("agent_id"):
        return 0
    start = start_dir(hook_input)
    limit = budget(start)
    if not limit:
        return 0
    transcript = hook_input.get("transcript_path", "")
    used = context_tokens(transcript) if transcript else estimated_tokens(hook_input, start)
    if used is None or used < limit:
        return 0
    message = MESSAGE.format(used=used, budget=limit, estimate="" if transcript else "an estimated ")
    if hook_input.get("hook_event_name") == "UserPromptSubmit":
        output = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": message}}
    else:
        output = {"decision": "block", "reason": message}
    print(json.dumps(output), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
