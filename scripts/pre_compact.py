#!/usr/bin/env python3
"""PreCompact hook: save what the session is tracking, then tell the summary what to keep.

Writes `<scratch>/nonslop/compact-<session id>.md` in the main checkout: the local `nonslop status`
lines and every open slice record with its pull request, head, verify and review. SessionStart
prints it back after the compaction. Stdout becomes the compaction's summary instructions.

Never blocks: a compaction the context limit forced fails the request if a hook blocks it. Whatever
cannot be read (no git, no gh, no network) is left out of the snapshot.
"""

import contextlib
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import slices  # noqa: E402
from nonslop_config import load_config, main_root, read_hook_input, start_dir, state_dir  # noqa: E402
from slice_cli import pull_requests, remote_head, slice_lines  # noqa: E402

INSTRUCTIONS = """\
Summary instructions from nonslop. After this compaction the session start hook restores, from disk:
the rules, the project commands, the state file, the slice records, and a snapshot of every open
slice (branch, pull request, head, verify and review results) taken just now. Do not repeat any of
that in the summary: no slice lists, pull request numbers, review findings or state file contents.

Keep only:
1. The owner's latest instructions, and every decision he made that is not yet written to the state
   file, in his words where they are short.
2. The step in progress: what you were doing, what you were waiting on (a subagent, CI, the owner),
   and the next action you had planned.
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
    if session_id := hook_input.get("session_id", ""):
        with contextlib.suppress(OSError):  # the summary instructions still matter without a snapshot
            snapshot_path(config, root, session_id).write_text(snapshot(config, root), encoding="utf-8")
    print(INSTRUCTIONS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
