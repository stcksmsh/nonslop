#!/usr/bin/env python3
"""Time two hook commands on the same hook input, started directly without a shell.

    python3 tools/hook_latency.py --old "<command>" --new "<command>" [-n 200]

The input is a Read call in the current directory. A `/bin/true` row shows what a spawn costs by itself.
"""
import argparse
import json
import math
import os
import shlex
import subprocess
import sys
import time

WARM_UP = 10
TIMEOUT_S = 60


def spawn_ms(command: list[str], stdin: bytes) -> float:
    started = time.perf_counter()
    result = subprocess.run(command, input=stdin, capture_output=True, timeout=TIMEOUT_S, check=False)
    elapsed = time.perf_counter() - started
    if result.returncode:  # a command that fails is fast or slow for the wrong reason
        sys.exit(f"{shlex.join(command)}: exit {result.returncode}: {result.stderr.decode(errors='replace').strip()}")
    return elapsed * 1000


def percentile(ordered: list[float], percent: int) -> float:
    return ordered[math.ceil(len(ordered) * percent / 100) - 1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--old", required=True)
    parser.add_argument("--new", required=True)
    parser.add_argument("-n", type=int, default=200, help="timed runs per command")
    args = parser.parse_args()
    if args.n < 1:
        parser.error("-n must be at least 1")
    stdin = json.dumps({"tool_name": "Read", "tool_input": {"file_path": "x"}, "cwd": os.getcwd()}).encode()
    commands = {"old": shlex.split(args.old), "new": shlex.split(args.new)}
    floor = ["/bin/true"]
    times: dict[str, list[float]] = {"old": [], "new": [], "/bin/true": []}
    try:
        for _ in range(WARM_UP):
            for command in commands.values():
                spawn_ms(command, stdin)
        for _ in range(args.n):  # alternating, so a slow moment on the machine hits both
            for name, command in commands.items():
                times[name].append(spawn_ms(command, stdin))
        for _ in range(args.n):
            times["/bin/true"].append(spawn_ms(floor, stdin))
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"cannot run: {error}", file=sys.stderr)
        return 1
    print(f"{args.n} runs each, ms")
    print(f"{'':<10}{'p50':>9}{'p95':>9}{'max':>9}")
    for name, measured in times.items():
        ordered = sorted(measured)
        print(f"{name:<10}{percentile(ordered, 50):>9.2f}{percentile(ordered, 95):>9.2f}{ordered[-1]:>9.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
