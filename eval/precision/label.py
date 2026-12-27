#!/usr/bin/env python3
"""Step 6: the share of warnings worth fixing, judged by readers who do not know which version wrote them.

  python3 label.py sample --linked DIR --findings OLD.jsonl --findings NEW.jsonl --n 200 --tasks T.jsonl --key K.json
  python3 label.py score --key K.json --labels A.jsonl --labels B.jsonl [--json FILE]

`sample` gives every warning one random rank and takes the N lowest of each version, so each version gets a
fair random sample and a warning that two versions share is read once. T.jsonl holds what a reader needs
(message and code, no version); K.json holds the versions and stays away from the readers.
Each reader writes one line per task, {"id": ..., "label": "act" | "pointless" | "wrong", "why": "..."}:
  act        the author should change the code because of it
  pointless  true, but the code is fine as it is
  wrong      what the message says is not so
"""
from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score import WHOLE, load, pct, resampled

LABELS = ("act", "pointless", "wrong")
AROUND = 14
DIFF_LINES = 90


def git(clone: str, *args: str) -> str:
    return subprocess.run(["git", "-C", clone, *args], capture_output=True, text=True, errors="replace").stdout


def excerpt(clone: str, pr: dict, f: dict) -> str:
    """The code around the warning, added lines marked `+`; for a warning about a whole file, its diff."""
    if f["rule"] in WHOLE:
        diff = git(clone, "diff", "--no-ext-diff", "--no-textconv", pr["base"], pr["state"], "--", f["file"]).splitlines()
        return "\n".join(x[:300] for x in diff[:DIFF_LINES])
    lines, added = git(clone, "show", f"{pr['state']}:{f['file']}").splitlines(), pr["lines"].get(f["file"], ())
    first, last = max(1, f["line"] - AROUND), min(len(lines), f["line"] + AROUND)
    return "\n".join(f"{'>' if n == f['line'] else ' '}{'+' if n in added else ' '}{n:5} {lines[n - 1][:300]}"
                     for n in range(first, last + 1))


def warning_id(repo: str, number: int, f: dict) -> str:
    return "\0".join(map(str, (repo, number, f["rule"], f["file"], f["line"])))


def sample(a: argparse.Namespace) -> int:
    prs, found, texts = load(a.linked, a.part), {}, {}
    for file in a.findings:
        rows = [r for r in map(json.loads, file.read_text().splitlines())
                if "findings" in r and (r["repo"], r["number"]) in prs]
        found[file.stem] = {(r["repo"], r["number"]): r["findings"] for r in rows}
    both = set.intersection(*(set(f) for f in found.values()))
    ids = {name: {warning_id(*k, f) for k in both for f in fs[k]} for name, fs in found.items()}
    for fs in found.values():  # the later version's words, where two versions flag the same line for the same reason
        texts |= {warning_id(*k, f): (k, f) for k in both for f in fs[k]}
    order = sorted(set().union(*ids.values()))
    random.Random(a.seed).shuffle(order)
    rank = {w: i for i, w in enumerate(order)}
    chosen = {name: sorted(ws, key=rank.get)[:a.n] for name, ws in ids.items()}
    tasks = sorted(set().union(*chosen.values()), key=rank.get)
    names = {w: f"w{i:04}" for i, w in enumerate(tasks)}
    clones = {d["repo"]: d["clone"] for d in map(json.loads, (p.read_text() for p in sorted(a.linked.glob("*.json"))))}
    with a.tasks.open("w") as fh:
        for w in tasks:
            (repo, number), f = texts[w]
            more = f" Also on lines {', '.join(map(str, f['also']))}." if f.get("also") else ""
            fh.write(json.dumps({"id": names[w], "file": f["file"], "line": f["line"], "check": f["rule"],
                                 "message": f["msg"] + (f" -> {f['hint']}" if f.get("hint") else "") + more,
                                 "code": excerpt(clones[repo], prs[repo, number], f)}) + "\n")
    a.key.write_text(json.dumps({
        "versions": {name: [names[w] for w in ws] for name, ws in chosen.items()},
        "all": {name: len(ws) for name, ws in ids.items()}, "pull_requests": len(both),
        "warnings": {names[w]: {"repo": texts[w][0][0], "number": texts[w][0][1], "rule": texts[w][1]["rule"],
                                "sev": texts[w][1]["sev"]} for w in tasks}}, indent=1))
    print(f"{len(tasks)} warnings to read; {a.n} at most from each of {len(ids)} versions, on {len(both)} pull requests")
    return 0


def kappa(a: dict[str, bool], b: dict[str, bool]) -> float:
    """Agreement of two readers beyond what their own rates give by luck."""
    ids = sorted(a.keys() & b.keys())
    same = sum(a[i] == b[i] for i in ids) / len(ids)
    pa, pb = (sum(x[i] for i in ids) / len(ids) for x in (a, b))
    luck = pa * pb + (1 - pa) * (1 - pb)
    return (same - luck) / (1 - luck) if luck < 1 else 1.0


def share(ids: list[str], yes: dict[str, bool], key: dict) -> dict:
    repos: dict[str, list[int]] = {}
    for i in ids:
        r = repos.setdefault(key["warnings"][i]["repo"], [0, 0])
        r[0] += yes[i]
        r[1] += 1
    k = sum(r[0] for r in repos.values())
    return {"act": k, "read": len(ids), "range": resampled(repos, 0, 1) if ids else (0.0, 1.0), "repos": len(repos)}


def score(a: argparse.Namespace) -> int:
    key, readers = json.loads(a.key.read_text()), []
    for file in a.labels:
        got = {r["id"]: r["label"] for r in map(json.loads, file.read_text().splitlines())}
        odd = [f"{i}: {v}" for i, v in got.items() if v not in LABELS or i not in key["warnings"]]
        missing = key["warnings"].keys() - got.keys()
        if odd or missing:
            print(f"{file}: {len(missing)} warnings without a label {sorted(missing)[:5]}; not understood: {odd[:5]}", file=sys.stderr)
            return 1
        readers.append(got)
    act = [{i: v == "act" for i, v in got.items()} for got in readers]
    views = {f"reader {n + 1}": x for n, x in enumerate(act)}
    if len(act) > 1:
        views |= {"both": {i: all(x[i] for x in act) for i in act[0]}, "either": {i: any(x[i] for x in act) for i in act[0]}}
        print(f"agreement: {sum(len({x[i] for x in act}) == 1 for i in act[0])} of {len(act[0])}, kappa {kappa(act[0], act[1]):.2f}")
    out = {}
    for name, ids in key["versions"].items():
        print(f"\n{name}: {key['all'][name]} warnings on {key['pull_requests']} pull requests, {len(ids)} read")
        groups = {"all": ids, "advice": [i for i in ids if key["warnings"][i]["sev"] == "warn"],
                  "blocking": [i for i in ids if key["warnings"][i]["sev"] == "block"]}
        out[name] = {g: {v: share(some, yes, key) for v, yes in views.items()} for g, some in groups.items()}
        for g, by_view in out[name].items():
            print(f"  {g:9}" + "  ".join(f"{v}: {x['act']}/{x['read']} = {pct(x['act'] / max(1, x['read']))} "
                                         f"({pct(x['range'][0])}-{pct(x['range'][1])})" for v, x in by_view.items()))
        for rule, n in Counter(key["warnings"][i]["rule"] for i in ids).most_common():
            mine = [i for i in ids if key["warnings"][i]["rule"] == rule]
            print(f"    {rule:32}{n:>4}" + "".join(f"{sum(x[i] for i in mine):>5}" for x in act))
    if a.json:
        a.json.write_text(json.dumps(out, indent=1))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="action", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--linked", type=Path, required=True)
    s.add_argument("--findings", type=Path, action="append", required=True)
    s.add_argument("--part", choices=("tune", "check", "all"), default="all")
    s.add_argument("--n", type=int, default=200)
    s.add_argument("--seed", type=int, default=1)
    s.add_argument("--tasks", type=Path, required=True)
    s.add_argument("--key", type=Path, required=True)
    c = sub.add_parser("score")
    c.add_argument("--key", type=Path, required=True)
    c.add_argument("--labels", type=Path, action="append", required=True)
    c.add_argument("--json", type=Path)
    a = ap.parse_args()
    return sample(a) if a.action == "sample" else score(a)


if __name__ == "__main__":
    sys.exit(main())
