#!/usr/bin/env python3
"""PreCompact hook: save what the session is tracking, then tell the summary what to keep.

Writes `<scratch>/nonslop/compact-<session id>.md` in the main checkout: the local `nonslop status`
lines and every open slice record with its pull request, head, verify and review. SessionStart
prints it back after the compaction. Stdout becomes the compaction's summary instructions.

Never blocks: a compaction the context limit forced fails the request if a hook blocks it. Whatever
cannot be read (no git, no gh, no network) is left out of the snapshot.
"""

import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import slices  # noqa: E402
from log_event import append  # noqa: E402
from nonslop_config import load_config, main_root, read_hook_input, start_dir, state_dir  # noqa: E402
from slice_cli import pull_requests, remote_head, slice_lines  # noqa: E402

INSTRUCTIONS = """\
Summary instructions from nonslop. After this compaction the session start hook restores, from disk:
the rules, the project commands, the state file, and a snapshot taken just now of every open slice:
its branch, head commit, pull request, verify result and review verdict. Do not repeat those lines
or the state file's content in the summary.

Keep, verbatim where short and compact otherwise:
1. The owner's latest instructions, and every owner answer or decision not yet written to the state
   file.
2. Review findings, builder reports and BLOCKED questions not yet acted on or written to the state
   file. Nothing on disk keeps a finding's text, only the verdict.
3. What is being waited on: which pull request numbers, which agent (name or id), which check.
4. The step in progress and the next action you had planned.
"""


def snapshot_path(config: dict, root: Path, session_id: str) -> Path:
    return state_dir(config, root) / f"compact-{re.sub(r'[^A-Za-z0-9_-]', '_', session_id)}.md"


def record_lines(config: dict, root: Path) -> list[str]:
    main = main_root(root) or root
    prs = pull_requests(main) or {}
    lines = []
    for record in slices.all_records(config, main):
        if record.get("status") not in slices.OPEN:
            continue
        branch = record["branch"]
        pr = prs.get(branch)
        pr_text = f"#{pr['number']} {pr['state'].lower()}" if pr else "unknown"
        verify, review = record.get("verify") or {}, slices.last_review(record)
        lines.append(
            f"- {branch}: status {record.get('status')}; PR {pr_text}; "
            f"head {(remote_head(main, branch, fetch=False) or 'none')[:9]}; "
            f"verify {'none' if not verify else 'ok' if verify.get('ok') else 'FAILED'} {str(verify.get('sha', ''))[:9]}; "
            f"review {review.get('verdict', 'none')} {str(review.get('sha', ''))[:9]}")
    return lines


def snapshot(config: dict, root: Path) -> str:
    status = slice_lines(config, root, remote=False)
    records = record_lines(config, root)
    return "\n".join([
        f"Taken {time.strftime('%Y-%m-%d %H:%M:%S %z')}, before the compaction. Run `nonslop status` before acting on it.",
        "`nonslop status --no-remote`:",
        *(status or ["no slices in flight"]),
        "Open slice records:",
        *(records or ["none"]),
    ]) + "\n"


def main() -> int:
    hook_input = read_hook_input()
    loaded = load_config(start_dir(hook_input))
    if loaded is None:
        return 0
    config, root = loaded
    print(INSTRUCTIONS, flush=True)
    if session_id := hook_input.get("session_id", ""):
        # A malformed slice record or an unwritable scratch must not fail the hook or the compaction.
        try:
            snapshot_path(config, root, session_id).write_text(snapshot(config, root), encoding="utf-8")
        except (OSError, AttributeError, KeyError, TypeError, ValueError) as error:
            append(config, root, "pre-compact", {"session": session_id, "error": repr(error)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
