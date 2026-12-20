#!/usr/bin/env python3
"""Slim one `claude plugin eval` aggregate-result.json down to what stats.py reads.

    python3 eval/smoke/slim.py <aggregate-result.json> <out.json>

Keeps per run the score, pass, turns, cost, duration and each grader's name, pass and weight; keeps the model,
the ablation and the plugin version from the suite. Everything else is dropped, because trace paths, the plugin
root and grader explanations hold local paths and are not needed for the numbers.
"""
import json
import sys

RUN_KEYS = ("score", "passed", "turns", "costUsd", "durationSeconds")
GRADER_KEYS = ("name", "passed", "weight")


def slim(aggregate: dict) -> dict:
    suite = aggregate["suite"]
    versions = {plugin["version"] for plugin in suite.get("plugins") or []}
    if len(versions) != 1:
        raise ValueError(f"expected one plugin version in the suite, found {sorted(versions)}")
    return {
        "suite": {"modelOverride": suite["modelOverride"], "ablation": suite["ablation"],
                  "pluginVersion": versions.pop()},
        "cases": [
            {"name": case["name"],
             "arms": {arm: [dict({k: run[k] for k in RUN_KEYS},
                                 graders=[{k: g[k] for k in GRADER_KEYS} for g in run["graders"]])
                            for run in runs]
                      for arm, runs in case["arms"].items()}}
            for case in aggregate["cases"]
        ],
    }


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    with open(sys.argv[1], encoding="utf-8") as source:
        slimmed = slim(json.load(source))
    with open(sys.argv[2], "w", encoding="utf-8") as out:
        json.dump(slimmed, out, indent=1)
        out.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
