"""Measures the comparison behind the simplify tool, with no model:

    python3 eval/simplify/run.py [--seconds N] [--jobs N] [--only TEXT] [--save FILE.json]

Runs modules/*/new.py (correct rewrites: any difference is a false alarm) and every entry of wrong.py (subtly wrong
rewrites: anything but a difference is a miss), and prints counts for each kind.
"""
import argparse
import json
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from wrong import WRONG

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parents[1] / "plugin" / "tools" / "simplify" / "oldnew_engine.py"


def cases(only: str) -> list[tuple[str, str, str, str]]:
    """(kind, module, why, new source); stops when an entry of wrong.py no longer fits its module."""
    found = [("correct", folder.name, "the correct rewrite", (folder / "new.py").read_text(encoding="utf-8"))
             for folder in sorted((HERE / "modules").iterdir())]
    correct = {name: source for _, name, _, source in found}
    for kind, module, why, before, after in WRONG:
        if correct[module].count(before) != 1:
            sys.exit(f"wrong.py: {module}, {why}: the text to replace is there {correct[module].count(before)} times")
        source = correct[module].replace(before, after)
        compile(source, module, "exec")
        found.append((kind, module, why, source))
    return [case for case in found if only in " ".join(case[:3])]


def compare(case: tuple[str, str, str, str], seconds: float) -> dict:
    kind, module, why, source = case
    named = {"kind": kind, "module": module, "why": why}
    with tempfile.TemporaryDirectory() as area:
        root = Path(area, "old")
        root.mkdir()
        old_source = (HERE / "modules" / module / "old.py").read_text(encoding="utf-8")
        (root / f"{module}.py").write_text(old_source, encoding="utf-8")
        old = {"root": str(root), "module": module, "path": f"{module}.py"}
        job, answer = Path(area, "job.json"), Path(area, "result.json")
        job.write_text(json.dumps({"old": old, "new": {**old, "overlay": {f"{module}.py": source}},
                                   "seconds": seconds, "area": area}), encoding="utf-8")
        start = time.monotonic()
        done = subprocess.run([sys.executable, str(ENGINE), str(job), str(answer)], capture_output=True, text=True)
        spent = round(time.monotonic() - start, 1)
        if done.returncode or not answer.exists():
            return {**named, "wall": spent, "verdict": "engine failed", "reason": done.stderr[-2000:]}
        return {**named, "wall": spent, **json.loads(answer.read_text(encoding="utf-8"))}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--only", default="", help="run only cases with this text in their kind, module or reason")
    parser.add_argument("--save", help="write every full result to this JSON file")
    args = parser.parse_args()
    results = []
    with ThreadPoolExecutor(args.jobs) as pool:
        for result in pool.map(lambda case: compare(case, args.seconds), cases(args.only)):
            results.append(result)
            strength = result.get("strength") or {}
            unusual = len(result.get("on_unusual_inputs") or [])
            print(f"{result['kind'][:24]:24} {result['module']:9} {result['verdict']:20} {result['wall']:6.1f} s "
                  f"{strength.get('caught', '-')}/{strength.get('planted', '-')} {result['why']}"
                  f"{f' [{unusual} on unusual inputs]' if unusual else ''}", flush=True)
            if args.save:
                Path(args.save).write_text(json.dumps(results, indent=1), encoding="utf-8")
    kinds: dict[str, Counter] = {}
    for result in results:
        kinds.setdefault(result["kind"], Counter())[result["verdict"]] += 1
    print()
    for kind, verdicts in kinds.items():
        print(f"{kind:50}", ", ".join(f"{count} {verdict}" for verdict, count in verdicts.most_common()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
