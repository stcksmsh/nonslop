"""Measures the comparison behind the simplify tool, with no model:

    python3 eval/simplify/run.py [--seconds N] [--jobs N] [--only TEXT] [--save FILE.json]

Runs modules/*/new.py (correct rewrites: any difference is a false alarm), every entry of wrong.py (subtly wrong
rewrites: anything but a difference is a miss) and both sorts for modules of Python itself (borrowed.py), and prints
counts for each kind.
"""
import argparse
import dataclasses
import json
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from borrowed import BORROWED, CORRECT, text
from wrong import WRONG

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parents[1] / "plugin" / "tools" / "simplify" / "oldnew_engine.py"


@dataclasses.dataclass
class Case:
    kind: str
    module: str
    why: str
    old: str
    new: str


def own_cases() -> Iterator[Case]:
    """Stops when an entry of wrong.py no longer fits its module."""
    versions = {folder.name: [(folder / name).read_text(encoding="utf-8") for name in ("old.py", "new.py")]
                for folder in sorted((HERE / "modules").iterdir())}
    for module, (old, new) in versions.items():
        yield Case(CORRECT, module, "the correct rewrite", old, new)
    for kind, module, why, before, after in WRONG:
        old, new = versions[module]
        if new.count(before) != 1:
            sys.exit(f"wrong.py: {module}, {why}: the text to replace is there {new.count(before)} times")
        yield Case(kind, module, why, old, new.replace(before, after))


def borrowed_cases() -> Iterator[Case]:
    for kind, module, why, before, after in BORROWED:
        old = text(module)
        if old.count(before) == 1:  # another name, or the engine's own imports would find this file
            yield Case(kind, f"{module}_copy", why, old, old.replace(before, after))
        else:
            print(f"left out, not in this Python: {module}, {why}")


def compare(case: Case, seconds: float) -> dict:
    named = {"kind": case.kind, "module": case.module, "why": case.why}
    path = f"{case.module}.py"
    with tempfile.TemporaryDirectory() as area:
        root = Path(area, "old")
        root.mkdir()
        (root / path).write_text(case.old, encoding="utf-8")
        old = {"root": str(root), "module": case.module, "path": path}
        job, answer = Path(area, "job.json"), Path(area, "result.json")
        job.write_text(json.dumps({"old": old, "new": {**old, "overlay": {path: case.new}}, "seconds": seconds}),
                       encoding="utf-8")
        start = time.monotonic()
        done = subprocess.run([sys.executable, str(ENGINE), str(job), str(answer)], capture_output=True, text=True,
                              check=False)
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
    chosen = [case for case in (*own_cases(), *borrowed_cases())
              if args.only in f"{case.kind} {case.module} {case.why}"]
    with ThreadPoolExecutor(args.jobs) as pool:
        for result in pool.map(lambda case: compare(case, args.seconds), chosen):
            results.append(result)
            strength = result.get("strength") or {}
            unusual = len(result.get("on_unusual_inputs") or [])
            print(f"{result['kind'][:24]:24} {result['module']:13} {result['verdict']:20} {result['wall']:6.1f} s "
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
