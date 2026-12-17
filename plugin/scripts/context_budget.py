#!/usr/bin/env python3
"""PostToolBatch, PostToolUse and UserPromptSubmit hook: tell a main session whose context has reached the budget to update its state file and keep working.

The context size is the last main-chain assistant message's `usage`: input_tokens plus
cache_read_input_tokens plus cache_creation_input_tokens, read from the transcript Claude Code names
in `transcript_path`. A host can force a larger auto-compact window than the project wants, and a
plugin cannot set env, so this hook enforces `[context] budget_tokens` (0 = off), or
`NONSLOP_BUDGET_TOKENS` from the environment when that is set.

Hook input carries no current usage: Claude Code 2.1.345 gives tool, permission and Stop hooks
`model` and `context_window.context_window_size` only (checked by capture; UserPromptSubmit gets neither),
so usage still comes from the transcript or the estimate below. The window size sets the default budget
when `budget_tokens` is not in the file: three quarters of the window, capped at 200000. Auto-compaction
triggers about 33k below the auto-compact window (measured 2026-12-10), so the budget has to fire first:
a 200K window compacts near 167k and gets 150000; a 1M window (auto-compact window ~400K by default,
or 250k under the coordinator's `/autocompact 250k`) compacts at ~217k or later and gets 200000, where a
checkpoint is still cheap. That holds for windows over 132k, and only while the auto-compact window is more
than the budget plus ~33k (over ~183k on a 200K window, over ~233k on a 1M one): a lower `/autocompact`
compacts earlier, and hook input does not say so. The window is kept per session in scratch, so
UserPromptSubmit, which gets none, uses the window the last tool hook saw. With no window seen (older
Claude Code) or a malformed or zero one, the default is 200000.

At or over the budget the hook adds the message as `additionalContext` and never blocks: a block would end
the turn or hide the prompt, and a session never stops for context (auto-compaction follows, and
SessionStart brings the state back). PostToolBatch (what hooks/hooks.json registers), UserPromptSubmit and
PostToolUse, the fallback for a Claude Code without PostToolBatch, all use `hookSpecificOutput.additionalContext`.
The message is sent once per crossing: scratch (`.sent`, per session) remembers it, and a call under the
budget (after a compaction), or SessionStart on compact or clear, clears that, so the next crossing sends
it again. If scratch is unwritable it is sent every time.

A cloud session has no transcript on disk (`transcript_path` is empty), so there the hook estimates:
a fixed allowance for the system prompt, tools and start context, plus the characters of every prompt,
tool input and tool result since the session started or last compacted, at four characters a token, kept
per session in scratch. SessionStart (session_start.py) clears it on compaction. The estimate leaves out
the model's own text, so it runs low; the message says it is an estimate. In a remote session the
allowance is `[context] cloud_base_tokens` (default 150000): measured on Duet threads 2026-12-17, a fresh
thread starts near 226k and a reviewer subagent with four tools at 67k, so the old 30000 never fired.

A remote session's host also sets CLAUDE_CODE_AUTO_COMPACT_WINDOW and CLAUDE_AUTOCOMPACT_PCT_OVERRIDE
(unset pct: 100); auto-compaction starts at (window - 20000) * pct / 100, 384000 on Duet (500000, 80).
There the budget is clamped to 90% of that point, so the state is saved before compaction, and the message
names the point. Missing, empty, non-numeric or zero values mean no clamp. This matters for cost: every
model call in a cloud thread reads the whole context.

Subagents are skipped (`agent_id` in the input): builders and reviewers set `autoCompactWindow` in
their own frontmatter. Fails open: an unreadable transcript or config never blocks.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nonslop_config import (find_config, load_config, parse_config, read_hook_input, remote_session,  # noqa: E402
                            session_file, start_dir)

DEFAULT_BUDGET = 200_000
WINDOW_SHARE = (3, 4)  # of context_window_size; keeps a 200K window's budget under its ~167k compaction
TAIL_BYTES = 4 * 1024 * 1024
USAGE_FIELDS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
ESTIMATE_BASE_TOKENS = 30_000  # system prompt, tool definitions and start context outside a remote session
CLOUD_BASE_TOKENS = 150_000  # the same in a remote session; [context] cloud_base_tokens replaces it
COMPACT_HEADROOM = 20_000  # the host compacts at (window - this) * pct / 100
CLAMP_SHARE = (9, 10)  # of that compaction point: a remote session's highest budget
CHARS_PER_TOKEN = 4

MESSAGE = """\
nonslop context budget: this session's context is {estimate}{used:,} tokens, at or over the budget of {budget:,} \
{source}. Bring the state file up to date now (owner decisions, open \
findings, next step; a local edit, no commit or state PR needed), then carry on with the current work in \
this same turn. Context is not a reason to pause or hand over: auto-compaction follows and SessionStart \
restores the state."""


def window_size(hook_input: dict) -> int | None:
    """`context_window.context_window_size` when it is a positive integer, else None."""
    window = hook_input.get("context_window")
    size = window.get("context_window_size") if isinstance(window, dict) else None
    return size if isinstance(size, int) and not isinstance(size, bool) and size > 0 else None


def session_window(hook_input: dict, start: Path) -> int | None:
    """The window from this input, else the last one this session's tool hooks saw (kept in scratch), else None.

    UserPromptSubmit gets no window; without the stored one it would fall back to 200000, above a 200K
    window's compaction point, and never fire."""
    window = window_size(hook_input)
    session_id = hook_input.get("session_id")
    loaded = load_config(start)
    if not session_id or loaded is None:
        return window
    path = session_file(*loaded, session_id, ".window")
    if window:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(str(window), encoding="utf-8")
        except OSError:
            pass  # unwritable scratch: this call still has its window
        return window
    try:
        stored = int(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return stored if stored > 0 else None


def positive_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def env_int(name: str) -> int | None:
    """The environment variable as a positive integer, else None (missing, empty, non-numeric or not positive)."""
    try:
        return positive_int(int(os.environ.get(name, "").strip()))
    except ValueError:
        return None


def compaction_point() -> int | None:
    """Where the host's auto-compaction starts, from its environment, or None when that is not known."""
    window = env_int("CLAUDE_CODE_AUTO_COMPACT_WINDOW")
    pct = 100 if "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE" not in os.environ else env_int("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE")
    if window is None or pct is None:
        return None
    return positive_int((window - COMPACT_HEADROOM) * pct // 100)


def cloud_base(start: Path) -> int:
    """`[context] cloud_base_tokens` when it is a positive integer, else CLOUD_BASE_TOKENS."""
    path = find_config(start)
    if path is None:
        return CLOUD_BASE_TOKENS
    try:
        value = parse_config(path).get("context", {}).get("cloud_base_tokens")
    except (OSError, ValueError, AttributeError):
        return CLOUD_BASE_TOKENS
    return positive_int(value) or CLOUD_BASE_TOKENS


def budget(start: Path, window: int | None) -> int:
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
        value = parse_config(path).get("context", {}).get("budget_tokens")
    except (OSError, ValueError, AttributeError):  # ConfigError and UnicodeDecodeError are ValueErrors
        return 0
    if value is None:  # not in the file: derived from the window when Claude Code sends one
        return min(DEFAULT_BUDGET, window * WINDOW_SHARE[0] // WINDOW_SHARE[1]) if window else DEFAULT_BUDGET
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


def estimated_tokens(hook_input: dict, start: Path, base: int) -> int | None:
    """Add this prompt's or tool call's characters to the session's running count; the estimate, or None."""
    session_id = hook_input.get("session_id")
    loaded = load_config(start)
    if not session_id or loaded is None:
        return None
    event = hook_input.get("hook_event_name")
    if event == "UserPromptSubmit":
        added = len(str(hook_input.get("prompt", "")))
    else:
        calls = hook_input.get("tool_calls") if event == "PostToolBatch" else [hook_input]
        added = sum(len(json.dumps(call.get(key, ""), ensure_ascii=False))
                    for call in (calls if isinstance(calls, list) else []) if isinstance(call, dict)
                    for key in ("tool_input", "tool_response"))
    path = session_file(*loaded, session_id, ".context")
    try:
        chars = int(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        chars = 0
    chars += added
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(chars), encoding="utf-8")
    except OSError:
        pass  # unwritable scratch: the estimate covers this call only
    return base + chars // CHARS_PER_TOKEN


def sent_marker(hook_input: dict, start: Path) -> Path | None:
    """Per-session scratch file that says the message was sent for this crossing; None without a session id."""
    session_id = hook_input.get("session_id")
    loaded = load_config(start)
    return session_file(*loaded, session_id, ".sent") if session_id and loaded else None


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
    limit = budget(start, session_window(hook_input, start))
    if not limit:
        return 0
    remote = remote_session()
    point = compaction_point() if remote else None
    ceiling = max(point * CLAMP_SHARE[0] // CLAMP_SHARE[1], 1) if point else None
    clamped = ceiling is not None and ceiling < limit
    if clamped:
        limit = ceiling
    transcript = hook_input.get("transcript_path", "")
    base = cloud_base(start) if remote else ESTIMATE_BASE_TOKENS
    used = context_tokens(transcript) if transcript else estimated_tokens(hook_input, start, base)
    sent = sent_marker(hook_input, start)
    if used is None or used < limit:
        if sent:
            sent.unlink(missing_ok=True)  # under the budget again: the next crossing sends the message again
        return 0
    if sent:
        if sent.exists():
            return 0
        try:
            sent.parent.mkdir(parents=True, exist_ok=True)
            sent.write_text("1", encoding="utf-8")
        except OSError:
            pass  # unwritable scratch: tell every time
    source = (f"(90% of the host's auto-compaction point of {point:,})"
              if clamped else "([context] budget_tokens in .nonslop.toml)")
    message = MESSAGE.format(used=used, budget=limit, estimate="" if transcript else "an estimated ",
                             source=source)
    event = hook_input.get("hook_event_name")
    output = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": message}}
    print(json.dumps(output), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
