#!/usr/bin/env python3
"""Check that no setup's own files reached the snapshots of a finished run.

Usage: snapshot_check.py <results>. Snapshots are what the hidden tests and quality metrics read.
"""

import sys
from pathlib import Path

SETUP_FILES = (".nonslop.toml", "CLAUDE.md", "HANDOVER.md", ".gitignore", ".claude", ".git")


def main(results):
    wrong, seen = [], 0
    for snapshot in sorted(results.glob("*/*/attempt-*/*/checkpoint_*/snapshot")):
        seen += 1
        wrong += [f"{snapshot}: holds {name}" for name in SETUP_FILES if (snapshot / name).exists()]
    if wrong or not seen:
        sys.exit("\n".join(wrong) or f"no snapshot under {results}")
    print(f"ok: {seen} snapshots, no setup file in any")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
