#!/usr/bin/env python3
"""Print the rules and project wiring into a fresh context.

  session_start.py              SessionStart hook: plain text on stdout, for the main session.
                                Runs on startup, /clear and compaction. Includes the state file,
                                a warning when it differs from the remote default branch, and after a
                                compaction the pre-compaction snapshot (and, for the coordinator, a
                                line telling it to resume).
  session_start.py --subagent   SubagentStart hook: the same rules as additionalContext JSON, so
                                builders and reviewers start with them. No state file: a subagent
                                gets its task from its prompt.
  session_start.py --print      Plain text for a human (`nonslop rules`).

Silent in projects without .nonslop.toml.
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import slices  # noqa: E402
from nonslop_config import (  # noqa: E402
    default_branch,
    git_out,
    load_config,
    main_root,
    read_hook_input,
    record_session_start,
    start_dir,
)
from pre_compact import snapshot_path  # noqa: E402

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
STATE_MAX_LINES = 80
FETCH_TIMEOUT_S = 4
RESUME_LINE = ("You are the coordinator. Continue where you were: run the coordinator skill's Start steps "
               "(`nonslop status`, reconcile), then carry on with the step in progress.")
# How Claude Code records a typed `/nonslop:coordinator` in the transcript.
COORDINATOR_INVOKED = re.compile(r"<command-name>/?nonslop:coordinator</command-name>")


def section(title: str, body: str) -> str:
    return f"## {title}\n{body.strip()}\n"


def render_commands(config: dict) -> str:
    commands = {name: command for name, command in config.get("commands", {}).items() if command}
    if not commands:
        return ""
    lines = [f"- {name}: `{command}`" for name, command in commands.items()]
    return section("Project commands (use these exactly, do not substitute your own)", "\n".join(lines))


def merge_policy_line(config: dict) -> str:
    value = config.get("merge", {}).get("coordinator", "ask")
    if value == "auto":
        return ("- Merge policy: the coordinator may merge a slice once verify, review and CI pass "
                "(the merge guard checks). Subagents never merge.")
    line = '- Merge policy: merges wait for the owner\'s "merge <n>". Subagents never merge.'
    if value != "ask":
        line += f' WARNING: [merge] coordinator = {value!r} is not "ask" or "auto"; treated as "ask".'
    return line


def render_project_rules(config: dict) -> str:
    env = config.get("env", {})
    prefix = config.get("done", {}).get("branch_prefix", "claude/")
    lines = [f"- Slice branches are named `{prefix}<slice>`; only those are checked as finished slices at Stop."]
    if scratch := env.get("scratch"):
        lines.append(
            f"- All scratch (scripts, renders, logs, repo copies) goes under `{scratch}/<job-id>/`. "
            "Never write to the home directory, `/tmp` or `~/.cache`. Delete your scratch before you stop."
        )
    if sink := env.get("audio_sink"):
        lines.append(
            f"- Never play audio on the default output. Run anything that makes sound with "
            f"`env PIPEWIRE_NODE={sink} PULSE_SINK={sink} ...` and prefer offline renders."
        )
    lines.append(merge_policy_line(config))
    lines.extend(f"- {note}" for note in config.get("rules", {}).get("notes", []))
    return section("This project", "\n".join(lines))


def state_freshness(root: Path, relative: str, text: str) -> str:
    """One warning line when the local state file is not what the remote default branch has.

    The local file is still the one printed: a coordinator's edits stay local until merged. But a
    stale main checkout prints an old state, so say so. Offline or slow: say nothing.
    """
    default = default_branch(root)
    if git_out(["fetch", "--quiet", "origin", default], root, timeout=FETCH_TIMEOUT_S)[0] != 0:
        return ""
    code, remote_text = git_out(["show", f"origin/{default}:./{relative}"], root)
    if code == 0 and remote_text == text.strip():
        return ""
    main = main_root(root) or root
    code, behind = git_out(["rev-list", "--count", f"HEAD..origin/{default}"], main)
    if code != 0:
        where = "it is unknown whether the main checkout is behind"
    elif behind == "0":
        where = f"the main checkout's HEAD is not behind origin/{default}, so these are local edits not yet merged"
    else:
        where = f"the main checkout's HEAD is {behind} commit(s) behind origin/{default}"
    return f"WARNING: this {relative} differs from origin/{default}:{relative}; {where}."


def render_state(config: dict, root: Path, check_fresh: bool = False) -> str:
    relative = config.get("state", {}).get("file")
    if not relative:
        return ""
    path = root / relative
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    body = "\n".join(lines[:STATE_MAX_LINES])
    if len(lines) > STATE_MAX_LINES:
        body += f"\n[truncated: {len(lines) - STATE_MAX_LINES} more lines in {relative}]"
    if check_fresh and (warning := state_freshness(root, relative, text)):
        body = f"{warning}\n{body}"
    return section(f"Current state ({relative})", body)


def render_snapshot(config: dict, root: Path, session_id: str) -> str:
    if not session_id:
        return ""
    try:
        text = snapshot_path(config, root, session_id).read_text(encoding="utf-8", errors="replace")
    except OSError:  # compacted in a session that started before snapshots existed
        return ""
    return section("Snapshot from before the compaction", text)


def ran_coordinator(transcript_path: str) -> bool:
    """Did this session invoke the coordinator skill? Only typed commands and Skill tool calls count,
    so a builder whose prompt or tool output mentions the skill is not taken for the coordinator."""
    if not transcript_path:
        return False
    try:
        with open(transcript_path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if "nonslop:coordinator" in line and coordinator_entry(line):
                    return True
    except OSError:
        return False
    return False


def coordinator_entry(line: str) -> bool:
    try:
        entry = json.loads(line)
    except json.JSONDecodeError:
        return False
    message = entry.get("message") if isinstance(entry, dict) else None
    if not isinstance(message, dict):
        return False
    content = message.get("content")
    if entry.get("type") == "user":
        return isinstance(content, str) and bool(COORDINATOR_INVOKED.search(content))
    if entry.get("type") == "assistant" and isinstance(content, list):
        return any(isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "Skill"
                   and (block.get("input") or {}).get("skill") == "nonslop:coordinator" for block in content)
    return False


def render_slices(config: dict, root: Path) -> str:
    """What the slice records say is open. Local files only: this hook has ten seconds."""
    lines = []
    for record in slices.all_records(config, root):
        status = record.get("status")
        if status not in slices.OPEN:
            continue
        verify, review = record.get("verify") or {}, slices.last_review(record)
        line = (f"- {record['branch']}: {status}; verify "
                f"{'none' if not verify else 'ok' if verify.get('ok') else 'FAILED'} "
                f"{str(verify.get('sha', ''))[:9]}; review {review.get('verdict', 'none')} {str(review.get('sha', ''))[:9]}")
        if status == "released":
            line += "  <- let go with finish checks failing; not done"
        lines.append(line)
    if not lines:
        return ""
    lines.append("Run `nonslop status` for pull requests, CI and worktrees before acting on these.")
    return section("Slices in flight (from the slice records)", "\n".join(lines))


def render(config: dict, root: Path, with_state: bool, hook_input: dict | None = None) -> str:
    """`hook_input` is the SessionStart payload; without one (subagent, `nonslop rules`) nothing is
    fetched and no compaction extras are printed."""
    hook_input = hook_input or {}
    # A subagent's own compaction may carry its parent's session id and transcript; it is not the
    # coordinator, and the snapshot is the parent's. `agent_id` marks hooks fired inside a subagent.
    compacted = hook_input.get("source") == "compact" and not hook_input.get("agent_id")
    parts = [
        RESUME_LINE if compacted and ran_coordinator(hook_input.get("transcript_path", "")) else "",
        "# nonslop",
        (PLUGIN_ROOT / "rules" / "core.md").read_text(encoding="utf-8"),
        render_commands(config),
        render_project_rules(config),
        render_state(config, root, check_fresh=bool(hook_input)) if with_state else "",
        render_snapshot(config, root, hook_input.get("session_id", "")) if compacted else "",
        render_slices(config, root) if with_state else "",
    ]
    return "\n".join(part for part in parts if part)


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    hook_input = {} if mode == "--print" else read_hook_input()
    loaded = load_config(start_dir(hook_input))
    if loaded is None:
        return 0
    config, root = loaded
    if mode == "--subagent":
        text = render(config, root, with_state=False)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": text}}))
    else:
        if mode != "--print":
            record_session_start(config, root, start_dir(hook_input), hook_input.get("session_id", ""))
        print(render(config, root, with_state=True, hook_input=hook_input))
    return 0


if __name__ == "__main__":
    sys.exit(main())
