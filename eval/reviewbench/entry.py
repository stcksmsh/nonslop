#!/usr/bin/env python3
"""Reviews the one pull request that ReviewBench mounts into this container and writes the findings file it wants.

The rules are in AGENT_CONTRACT.md of https://github.com/review-bench/review-bench. Everything arrives in RB_* variables.
"""
import importlib
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plugin" / "tools" / "prove"))

cli = importlib.import_module("prove_cli")
prove_target = importlib.import_module("prove_target")
prove_report = importlib.import_module("prove_report")
prove_store = importlib.import_module("prove_store")

SETTINGS = {"model": "", "depth": "normal", "max-cost": "10", "max-minutes": "50", "findings": "all"}


def settings() -> dict[str, str]:
    return {name: os.environ.get(f"RB_CONFIG_{name.upper().replace('-', '_')}") or default
            for name, default in SETTINGS.items()}


def message(finding: dict) -> str:
    """What is wrong and why, and what our own run of the proof said. The judge reads nothing else."""
    text = f"{finding['title'].strip().rstrip('.')}. {finding['why'].strip()}"
    said = next((line for line in finding["proof"]["output_head"].splitlines() if "NONSLOP-BUG" in line), "")
    said = cli.clean(said.partition("NONSLOP-BUG")[2]).strip(": ")[:500]
    return f"{text}\n\nA test that was run against this commit shows it: {said}" if said else text


def findings(report: dict, which: str, agent: str) -> list[dict]:
    return [{"file": finding["file"], "start_line": max(1, finding["line"]),
             "end_line": max(1, finding["line"], finding["end_line"]), "message": message(finding), "producer": agent}
            for finding in report["findings"] if which == "all" or prove_report.group(finding) in prove_report.SHOWN]


def review(pull: dict, wanted: dict[str, str]) -> dict:
    options = ["--depth", wanted["depth"], "--max-cost", wanted["max-cost"], "--max-minutes", wanted["max-minutes"]]
    if wanted["model"]:
        options += ["--model", wanted["model"]]
    args = cli.arguments(options)
    began = time.monotonic()

    def say(text: str) -> None:
        print(f"[{time.monotonic() - began:5.0f}s] {cli.clean(text)}", file=sys.stderr, flush=True)

    where = Path(os.environ.get("RB_REPO") or "/work/repo")
    target = prove_target.find(where, f"{os.environ['RB_BASE']}...{os.environ['RB_HEAD']}", False)
    target.title, target.body = pull.get("title") or "", pull.get("body") or ""
    with prove_store.opened(target.key, False) as folder:
        return cli.review(args, target, folder, say)


def main() -> int:
    wanted = settings()
    if wanted["findings"] not in ("all", "proven"):
        print(f"RB_CONFIG_FINDINGS must be all or proven, not {wanted['findings']!r}", file=sys.stderr)
        return 2
    # The benchmark looks in this output for every setting's value.
    print("settings:", " ".join(f"{name}={value or 'default'}" for name, value in wanted.items()), flush=True)
    if address := os.environ.get("RB_MODEL_BASE_URL"):
        os.environ["ANTHROPIC_BASE_URL"] = address.rstrip("/").removesuffix("/v1")
    pull = json.loads(Path(os.environ["RB_PR_JSON"]).read_text(encoding="utf-8"))
    agent = os.environ["RB_AGENT"]
    result: dict = {"pr": {"repo": f"https://github.com/{os.environ['RB_NWO']}", "pr_number": int(os.environ["RB_PR_NUMBER"]),
                           "base": os.environ["RB_BASE"], "head": os.environ["RB_HEAD"]}, "agent": agent, "findings": []}
    if Path(os.environ["RB_DIFF"]).read_bytes().strip():
        try:
            report = review(pull, wanted)
        except prove_store.Fatal as e:
            print(f"the review could not be made: {e}", file=sys.stderr)
            return 1
        cost = report["cost"]
        if not report["complete"]:
            # A normal file would claim a full review, and be scored as one.
            print(prove_report.terminal(report, Path("proofs"), 110))
            print(f"no result file was written: the review is not finished: {report['stopped']}", file=sys.stderr)
            return 1
        result["findings"] = findings(report, wanted["findings"], agent)
        result["usage"] = {"time_in_ms": round(report["seconds"] * 1000), "cost_usd": cost["usd"],
                           "prompt_tokens": cost["input_tokens"], "completion_tokens": cost["output_tokens"]}
        print(prove_report.terminal(report, Path("proofs"), 110))
    prove_store.write_json(Path(os.environ["RB_OUT"]), result)
    print(f"{len(result['findings'])} findings written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
