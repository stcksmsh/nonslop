#!/usr/bin/env python3
"""PreCompact hook: tell the summary what to keep. Stdout becomes the compaction's summary instructions.

Writes nothing: SessionStart builds the coordinator's slice list live after the compaction. A
snapshot written here went stale when Claude Code compacted ahead of time, and builders wrote it
too, since their hooks carry the parent's session id.

Never blocks: a compaction the context limit forced fails the request if a hook blocks it.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nonslop_config import load_config, read_hook_input, start_dir  # noqa: E402

INSTRUCTIONS = """\
Summary instructions from nonslop. After this compaction the session start hook restores, from disk:
the state file's working sections, a pointer to the rules and project commands, and a list built
then of every open slice: its branch, head commit, verify result and review verdict. Do not repeat
those lines or the state file's content in the summary.

Keep, verbatim where short and compact otherwise:
1. The owner's latest instructions, and every owner answer or decision not yet written to the state
   file.
2. Review findings, builder reports and BLOCKED questions not yet acted on or written to the state
   file. Nothing on disk keeps a finding's text, only the verdict.
3. What is being waited on: which pull request numbers, which agent (name or id), which check.
4. The step in progress and the next action you had planned.
"""


def main() -> int:
    hook_input = read_hook_input()
    if load_config(start_dir(hook_input)) is None:
        return 0
    print(INSTRUCTIONS, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
