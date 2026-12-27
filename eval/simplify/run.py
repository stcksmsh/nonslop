"""Measures the comparison behind the simplify tool, with no model:

    python3 eval/simplify/run.py [--set later] [--seconds N] [--jobs N] [--only TEXT] [--save FILE.json]

Runs modules/*/new.py (correct rewrites: any difference is a false alarm), every entry of wrong.py (subtly wrong
rewrites: anything but a difference is a miss) and both sorts for modules of Python itself (borrowed.py), and prints
counts for each kind. `--set later` does the same for later/ and later.py.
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
from later import LATER
from wrong import WRONG

HERE = Path(__file__).resolve().parent
TOOL = HERE.parents[1] / "plugin" / "tools" / "simplify"
ENGINE = TOOL / "oldnew_engine.py"


@dataclasses.dataclass
class Case:
    kind: str
    module: str
    why: str
    old: str
    new: str
    suffix: str = ".py"


def own_cases(folder: str, wrong: list[tuple[str, str, str, str, str]]) -> Iterator[Case]:
    """Stops when an entry no longer fits its module."""
    versions = {}
    for module in sorted((HERE / folder).iterdir()):
        old, new = (next(module.glob(f"{name}.*")) for name in ("old", "new"))
        versions[module.name] = Case(CORRECT, module.name, "the correct rewrite", old.read_text(encoding="utf-8"),
                                     new.read_text(encoding="utf-8"), old.suffix)
    yield from versions.values()
    for kind, module, why, before, after in wrong:
        right = versions[module]
        if right.new.count(before) != 1:
            sys.exit(f"{module}, {why}: the text to replace is there {right.new.count(before)} times")
        yield dataclasses.replace(right, kind=kind, why=why, new=right.new.replace(before, after))


def borrowed_cases() -> Iterator[Case]:
    for kind, module, why, before, after in BORROWED:
        old = text(module)
        if old.count(before) == 1:  # another name, or the engine's own imports would find this file
            yield Case(kind, f"{module}_copy", why, old, old.replace(before, after))
        else:
            print(f"left out, not in this Python: {module}, {why}")


def compare(case: Case, seconds: float) -> dict:
    named = {"kind": case.kind, "module": case.module, "why": case.why}
    path = f"{case.module}{case.suffix}"
    with tempfile.TemporaryDirectory() as area:
        if case.suffix != ".py":
            return {**named, **compare_scripts(case, Path(area), seconds)}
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


def compare_scripts(case: Case, area: Path, seconds: float) -> dict:
    """JavaScript goes through the command itself: its preparation is part of the comparison."""
    for name, source in (("old", case.old), ("new", case.new)):
        (area / f"{name}{case.suffix}").write_text(source, encoding="utf-8")
    start = time.monotonic()
    done = subprocess.run([sys.executable, str(TOOL / "simplify_cli.py"), "--check-only", f"old{case.suffix}",
                           f"new{case.suffix}", "--no-sandbox", "--json", "--seconds", str(seconds)], cwd=area,
                          capture_output=True, text=True, check=False)
    spent = round(time.monotonic() - start, 1)
    if not done.stdout:
        return {"wall": spent, "verdict": "engine failed", "reason": done.stderr[-2000:]}
    return {"wall": spent, **json.loads(done.stdout)["results"][0]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--set", choices=("first", "later"), default="first", help="which rewrites to run")
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--only", default="", help="run only cases with this text in their kind, module or reason")
    parser.add_argument("--save", help="write every full result to this JSON file")
    args = parser.parse_args()
    results = []
    known = own_cases("later", LATER) if args.set == "later" else [*own_cases("modules", WRONG), *borrowed_cases()]
    chosen = [case for case in known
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
