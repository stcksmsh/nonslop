#!/usr/bin/env python3
"""Step 5: precision and recall per check, from what people did to the flagged lines.

  python3 score.py --linked DIR --findings OLD.jsonl [--findings NEW.jsonl ...] [--part tune|check|all] [--json]

Precision here is a stand-in: the share of warnings whose line was changed in review or by a later fix.
A flagged line can be changed for another reason, and a real problem can stay, so every rate is printed
beside `chance`, the same share for a line picked at random from the same file of the same change. A check
at chance level points at nothing. `label.py` holds the other measure, where a reader judges each warning.
Recall is the share of the later fixes to AI-written lines that a warning pointed at (within one line).
Warnings about a whole file or change have no line to follow: they are counted, not scored.
Ranges: 95%, Wilson per check; for totals, repositories are drawn again 1000 times (warnings from one
repository are alike).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
from collections import defaultdict
from pathlib import Path

WHOLE = {"file-too-large", "gate-tampered", "test-deleted", "test-removed", "test-weakened", "dependency-added",
         "file-grew", "function-grew", "test-moved"}
ACTED = "rf"


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if not n:
        return 0.0, 1.0
    p = k / n
    mid, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (mid - half) / (1 + z * z / n), (mid + half) / (1 + z * z / n)


def part_of(repo: str) -> str:
    """Open repositories are split once more: `tune` may shape a check, `check` only measures it."""
    return "tune" if int(hashlib.sha256(repo.encode()).hexdigest(), 16) % 10 < 6 else "check"


def events(pr: dict) -> list[tuple[str, int, int]]:
    """Runs of added lines that were later fixed: (path, first line, last line)."""
    out = []
    for path, fate in pr["fate"].items():
        run: list[int] = []
        for n in sorted(int(k) for k, v in fate.items() if v in ACTED):
            if run and n > run[-1] + 2:
                out.append((path, run[0], run[-1]))
                run = []
            run.append(n)
        if run:
            out.append((path, run[0], run[-1]))
    return out


def places(f: dict) -> list[int]:
    """The lines a warning is about: one that joins repeats names the others in `also`."""
    return [f["line"], *f.get("also", ())]


def judged(pr: dict, f: dict) -> dict | None:
    """One warning with what became of its line; None for a warning that has no added line.
    A warning about several lines was acted on if at least half of them were changed."""
    fate, mine = pr["fate"].get(f["file"], {}), pr["lines"].get(f["file"], ())
    codes = [fate.get(str(n), "kept") for n in places(f) if n in mine]
    codes = [c for c in codes if c != "g"]
    if f["rule"] in WHOLE or not codes:
        return None
    return {"acted": 2 * sum(c in ACTED for c in codes) >= len(codes),
            "chance": sum(v in ACTED for v in fate.values()) / len(mine),
            "commented": any(abs(c[0] - n) <= 2 for c in pr["commented"].get(f["file"], ()) for n in places(f))}


def load(linked: Path, part: str) -> dict[tuple[str, int], dict]:
    prs = {}
    for file in sorted(linked.glob("*.json")):
        d = json.loads(file.read_text())
        if part in ("all", part_of(d["repo"])):
            for pr in d["prs"]:
                pr["lines"] = {p: set(ns) for p, ns in pr["added"].items()}
                pr["events"] = events(pr)
                prs[d["repo"], pr["number"]] = pr
    return prs


def size_guess(pr: dict, n: int) -> list[dict]:
    """The trivial rival: the same number of warnings, on the largest additions to the files fixed most before."""
    runs = []
    for path, ns in pr["added"].items():
        start = prev = ns[0]
        for x in [*ns[1:], None]:
            if x != prev + 1:
                runs.append((pr["fixes_before"].get(path, 0), prev - start + 1, path, (start + prev) // 2))
                start = x
            prev = x
    return [{"rule": "guess", "sev": "warn", "file": p, "line": m} for _, _, p, m in sorted(runs, reverse=True)[:n]]


def tally(prs: dict, found: dict) -> dict:
    rules = defaultdict(lambda: {"n": 0, "block": 0, "judged": 0, "acted": 0, "chance": 0.0, "commented": 0, "hits": 0})
    per_repo = defaultdict(lambda: [0, 0, 0, 0, 0.0])  # acted, judged, events hit, events, chance
    for key, fs in found.items():
        pr = prs[key]
        repo = per_repo[key[0]]
        hit = set()
        near = defaultdict(list)
        for i, (path, a, b) in enumerate(pr["events"]):
            near[path].append((i, a - 1, b + 1))
        by_rule_hits = defaultdict(set)
        for f in fs:
            r = rules[f["rule"]]
            r["n"] += 1
            r["block"] += f["sev"] == "block"
            if j := judged(pr, f):
                r["judged"] += 1
                r["acted"] += j["acted"]
                r["chance"] += j["chance"]
                r["commented"] += j["commented"]
                repo[0] += j["acted"]
                repo[1] += 1
                repo[4] += j["chance"]
                by_rule_hits[f["rule"]] |= {i for i, a, b in near[f["file"]] if any(a <= n <= b for n in places(f))}
        for rule, hits in by_rule_hits.items():
            rules[rule]["hits"] += len(hits)
            hit |= hits
        repo[2] += len(hit)
        repo[3] += len(pr["events"])
    return {"rules": rules, "repos": per_repo, "prs": len(found)}


def resampled(per_repo: dict, top: int, bottom: int) -> tuple[float, float]:
    rng, repos, out = random.Random(1), list(per_repo.values()), []
    for _ in range(1000):
        pick = rng.choices(repos, k=len(repos))
        down = sum(r[bottom] for r in pick)
        out.append(sum(r[top] for r in pick) / down if down else 0.0)
    out.sort()
    return out[25], out[974]


def pct(x: float) -> str:
    return f"{100 * x:.0f}%" if x >= .1 else f"{100 * x:.1f}%"


def report(name: str, t: dict) -> dict:
    rows, all_events = [], sum(r[3] for r in t["repos"].values())
    print(f"\n{name}: {t['prs']} pull requests, {len(t['repos'])} repositories, {all_events} later fixes")
    print(f"{'check':34}{'warnings':>9}{'block':>6}{'judged':>7}{'acted on':>9}{'range':>13}{'chance':>8}{'x':>6}"
          f"{'commented':>10}{'recall':>8}")
    for rule, r in sorted(t["rules"].items(), key=lambda kv: -kv[1]["n"]):
        j, lo_hi = r["judged"], wilson(r["acted"], r["judged"])
        row = {"rule": rule, **{k: r[k] for k in ("n", "block", "judged", "acted", "commented", "hits")},
               "range": lo_hi, "chance": r["chance"] / j if j else None,
               "recall": r["hits"] / all_events if all_events else None}
        rows.append(row)
        cells = (f"{pct(r['acted'] / j):>9}{pct(lo_hi[0]) + '-' + pct(lo_hi[1]):>13}{pct(row['chance']):>8}"
                 f"{r['acted'] / r['chance'] if r['chance'] else 0:>6.1f}{r['commented']:>10}{pct(row['recall'] or 0):>8}"
                 if j else f"{'no line':>9}")
        print(f"{rule[:33]:34}{r['n']:>9}{r['block']:>6}{j:>7}{cells}")
    acted, judged_n, hits, n_events, chance = (sum(r[i] for r in t["repos"].values()) for i in range(5))
    total = {"warnings": sum(r["n"] for r in t["rules"].values()), "judged": judged_n, "acted": acted,
             "precision_range": resampled(t["repos"], 0, 1), "chance": chance / judged_n if judged_n else None,
             "events": n_events, "hit": hits, "recall_range": resampled(t["repos"], 2, 3)}
    if judged_n and n_events:
        a, b = total["precision_range"], total["recall_range"]
        print(f"all: {total['warnings']} warnings ({total['warnings'] / t['prs']:.1f} per pull request); acted on {acted} of "
              f"{judged_n} = {pct(acted / judged_n)} ({pct(a[0])}-{pct(a[1])}), chance {pct(total['chance'])}; "
              f"recall {hits} of {n_events} = {pct(hits / n_events)} ({pct(b[0])}-{pct(b[1])})")
    return {"name": name, "total": total, "rules": rows}


def chosen(findings: list[dict], sev: str | None, split: bool) -> list[dict]:
    fs = [f for f in findings if sev in (None, f["sev"])]
    return [{**f, "line": n, "also": []} for f in fs for n in places(f)] if split else fs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--linked", type=Path, required=True)
    ap.add_argument("--findings", type=Path, action="append", required=True)
    ap.add_argument("--part", choices=("tune", "check", "all"), default="tune")
    ap.add_argument("--sev", choices=("block", "warn"), help="score only blocking findings, or only advice")
    ap.add_argument("--split", action="store_true", help="count a warning that joins repeats once per line")
    ap.add_argument("--json", type=Path, help="also write the numbers here")
    a = ap.parse_args()
    prs = load(a.linked, a.part)
    found = {}
    for file in a.findings:
        rows = map(json.loads, file.read_text().splitlines())
        found[file.stem] = {(r["repo"], r["number"]): chosen(r["findings"], a.sev, a.split) for r in rows
                            if "findings" in r and (r["repo"], r["number"]) in prs}
    both = set.intersection(*(set(f) for f in found.values()))  # versions are compared on the same changes
    found = {name: {k: v for k, v in f.items() if k in both} for name, f in found.items()}
    last = list(found.values())[-1]
    found["trivial guess"] = {k: size_guess(prs[k], sum(judged(prs[k], f) is not None for f in v)) for k, v in last.items()}
    out = [report(name, tally(prs, f)) for name, f in found.items()]
    if a.json:
        a.json.write_text(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
