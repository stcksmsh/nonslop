"""Runs one comparison: `python3 oldnew_engine.py JOB.json RESULT.json`. Needs only the oldnew folder beside it, so both
can be copied into a sandbox. `--worker` is how the engine starts its second interpreter."""
import json
import mmap
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oldnew import compare, controls, programs, worker  # noqa: E402


def serve(orders: int, answers: int, memory: int) -> None:
    version = worker.read_message(orders)
    worker.serve(version, controls.World(), orders, answers, mmap.mmap(memory, mmap.PAGESIZE))


def main(argv: list[str]) -> int:
    if argv[:1] == ["--worker"]:
        serve(*(int(number) for number in argv[1:]))
        return 0
    if len(argv) != 2:
        print("usage: oldnew_engine.py JOB.json RESULT.json", file=sys.stderr)
        return 2
    job = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    if job.get("programs"):
        Path(argv[1]).write_text(json.dumps(programs.run_job(job), indent=1), encoding="utf-8")
        return 0
    if os.environ.get("PYTHONHASHSEED") != "0":  # the same order of sets in every run makes a result repeatable
        os.execve(sys.executable, [sys.executable, "-P", "-s", __file__, *argv], {**os.environ, "PYTHONHASHSEED": "0"})
    result = compare.run_job(job)
    Path(argv[1]).write_text(json.dumps(result, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
