#!/usr/bin/env python3
"""Check that a setup's own files do not move the scores of a finished run.

Run with the pinned runner's Python: <work>/runner/.venv/bin/python quality_check.py <results> [work].
No snapshot may hold a setup file, and each quality score must be the same with them added.
"""

import shutil
import sys
import tempfile
from pathlib import Path

from slop_code.metrics.driver import measure_snapshot_quality

import run

SETUP_FILES = (".nonslop.toml", "CLAUDE.md", "HANDOVER.md", ".gitignore",
               ".claude/settings.json", ".git/HEAD")


def scores(entry, snapshot):
    overall, files = measure_snapshot_quality(entry, snapshot)
    return overall.model_dump_json(), sorted(f.model_dump_json() for f in files)


def main(results, work):
    wrong, seen = [], 0
    for snapshot in sorted(results.rglob("snapshot")):
        arm, problem = snapshot.relative_to(results).parts[:2]
        entry = f"{run.entry_of(work / 'problems' / problem)}.py"
        seen += 1
        wrong += [f"{snapshot}: holds {name}" for name in SETUP_FILES if (snapshot / name).exists()]
        with tempfile.TemporaryDirectory(dir=results) as directory:
            copy = Path(directory) / "snapshot"
            shutil.copytree(snapshot, copy)
            before = scores(entry, copy)
            for name in SETUP_FILES:
                (copy / name).parent.mkdir(parents=True, exist_ok=True)
                (copy / name).write_text("# Rules\n\nif True:\n    pass\n")
            same = before == scores(entry, copy)
        print(f"{arm} {problem} {snapshot.parent.name}: files {sorted(p.name for p in snapshot.iterdir())}, "
              f"quality {'unchanged' if same else 'CHANGED'} with setup files added")
        if not same:
            wrong.append(f"{snapshot}: quality changed")
    if wrong or not seen:
        sys.exit("\n".join(wrong) or f"no snapshot under {results}")


if __name__ == "__main__":
    # The work directory is where the problems were cloned: the parent of the results by default.
    out = Path(sys.argv[1]).resolve()
    main(out, Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else out.parent)
