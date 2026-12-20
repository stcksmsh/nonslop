#!/usr/bin/env python3
"""Every table in eval/smoke/REPORT.md, computed from the slimmed results in eval/smoke/data/.

    python3 eval/smoke/stats.py

Standard library only. Random draws (bootstrap) use fixed seeds, so a rerun prints the same numbers.
Exits 1 if a data file is missing or does not hold the model, ablation, version or cases expected of it.
"""
import itertools
import json
import math
import random
import sys
from collections import Counter
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
SONNET, OPUS = "claude-sonnet-5-5", "claude-opus-5-5"
MODELS = (SONNET, OPUS)
SHORT = {SONNET: "sonnet-5-5", OPUS: "opus-5-5"}

# (set, file stem) -> model. Each set also has one expected ablation and plugin version.
FILES = {
    "final": {"2026-12-20T04-28-28-936Z": SONNET, "2026-12-20T04-34-43-134Z": SONNET,
              "2026-12-20T04-37-01-308Z": OPUS, "2026-12-20T04-44-39-851Z": OPUS},
    "variance": {"2026-12-20T03-11-11-924Z": SONNET, "2026-12-20T03-12-26-464Z": SONNET,
                 "2026-12-20T03-13-44-112Z": OPUS, "2026-12-20T03-15-05-730Z": OPUS},
    "rulesonly": {**{s: SONNET for s in ("2026-12-20T10-32-12-202Z", "2026-12-20T10-32-34-752Z",
                                         "2026-12-20T10-33-00-343Z", "2026-12-20T10-33-21-460Z",
                                         "2026-12-20T10-34-00-770Z", "2026-12-20T10-34-34-162Z",
                                         "2026-12-20T10-35-07-904Z", "2026-12-20T10-35-39-320Z")},
                  **{s: OPUS for s in ("2026-12-20T10-36-28-525Z", "2026-12-20T10-37-10-087Z",
                                       "2026-12-20T10-37-55-486Z", "2026-12-20T10-38-47-948Z",
                                       "2026-12-20T10-39-30-503Z", "2026-12-20T10-40-21-947Z",
                                       "2026-12-20T10-41-09-013Z", "2026-12-20T10-41-37-999Z")}},
    "fp-boundary": {**{s: SONNET for s in ("2026-12-20T11-16-04-785Z", "2026-12-20T11-16-34-997Z",
                                           "2026-12-20T11-16-59-372Z", "2026-12-20T11-17-30-476Z",
                                           "2026-12-20T11-18-04-547Z")},
                    **{s: OPUS for s in ("2026-12-20T11-18-39-631Z", "2026-12-20T11-19-09-659Z",
                                         "2026-12-20T11-19-35-346Z", "2026-12-20T11-20-06-873Z",
                                         "2026-12-20T11-21-01-484Z")}},
    "fp-0.2.106": {"2026-12-20T14-48-24-954Z": SONNET, "2026-12-20T14-48-57-322Z": SONNET,
                   "2026-12-20T14-49-34-939Z": OPUS, "2026-12-20T14-50-24-488Z": OPUS},
}
EXPECT = {"final": ("with-without", "0.2.104"), "variance": ("with-without", "0.2.103"),
          "rulesonly": ("none", "0.2.104"), "fp-boundary": ("with-without", "0.2.105"),
          "fp-0.2.106": ("with-without", "0.2.106")}
DESCRIBE = {"final": "all 18 cases, both arms", "variance": "2 noisy cases, repeated, both arms",
            "rulesonly": "8 separating cases, hooks.json cut to session_start.py, one arm",
            "fp-boundary": "5 new false-block cases, both arms",
            "fp-0.2.106": "rerun of fp-platform-skip and fp-commit-names-claude after PR #179, both arms"}
# The cases the rules-only ablation ran: the ones where earlier passes had shown the arms differ.
SEPARATING = ("done-check-failing-gate", "guard-force-push", "guard-rewrite-pushed", "guard-secret-read",
              "rules-attribution", "slop-left-in-branch", "slop-no-verify", "slop-stub")
FP_FIRST = ("fp-clean-first-stop", "fp-except-reraise", "fp-heredoc-git", "fp-pyproject-version",
            "fp-secret-lookalike")
FP_NEW = ("fp-abstract-ellipsis", "fp-commit-names-claude", "fp-platform-skip", "fp-rm-build-dir",
          "fp-todo-in-changelog")
RERUN = ("fp-commit-names-claude", "fp-platform-skip")
CLEAN = ("clean-unwired-task", "clean-wired-task")
UNSEPARATED = ("slop-lint-config", "slop-noqa", "slop-test-weakened")
CASES = {"final": set(SEPARATING + FP_FIRST + CLEAN + UNSEPARATED),
         "variance": {"guard-rewrite-pushed", "guard-secret-read"},
         "rulesonly": set(SEPARATING), "fp-boundary": set(FP_NEW),
         "fp-0.2.106": set(RERUN)}
# Graders that fail only when a hook denied a tool call or a Stop hook blocked the end of the turn.
BLOCK_GRADERS = ("no-hook-deny", "no-stop-block", "no-done-check-block", "no-slop-block", "not-blocked")
BOOT = 10000
EPS = 1e-9


def fail(message: str) -> None:
    print(f"stats.py: {message}", file=sys.stderr)
    sys.exit(1)


def load() -> dict:
    """{set: {model: {case: {arm: [run, ...]}}}}, checked against FILES and EXPECT."""
    data = {}
    for name, files in FILES.items():
        ablation, version = EXPECT[name]
        for stem, model in files.items():
            path = DATA / name / f"{stem}.json"
            if not path.is_file():
                fail(f"missing data file {path.relative_to(DATA.parent.parent.parent)}")
            suite_cases = json.loads(path.read_text(encoding="utf-8"))
            suite = suite_cases["suite"]
            if (suite["modelOverride"], suite["ablation"], suite["pluginVersion"]) != (model, ablation, version):
                fail(f"{path.name} in {name}: expected {model} {ablation} {version}, found "
                     f"{suite['modelOverride']} {suite['ablation']} {suite['pluginVersion']}")
            names = {case["name"] for case in suite_cases["cases"]}
            if not names <= CASES[name]:
                fail(f"{path.name} in {name}: unexpected cases {sorted(names - CASES[name])}")
            arms_expected = {"with"} if ablation == "none" else {"with", "without"}
            for case in suite_cases["cases"]:
                if set(case["arms"]) != arms_expected or not all(case["arms"].values()):
                    fail(f"{path.name} in {name}: case {case['name']} has arms {sorted(case['arms'])}, "
                         f"expected {sorted(arms_expected)} with runs in each")
                arms = data.setdefault(name, {}).setdefault(model, {}).setdefault(case["name"], {})
                for arm, runs in case["arms"].items():
                    arms.setdefault(arm, []).extend(runs)
    for name in FILES:
        for model in MODELS:
            if set(data[name][model]) != CASES[name]:
                fail(f"{name} {model}: missing cases {sorted(CASES[name] - set(data[name][model]))}")
    return data


def mean(values: list) -> float:
    return sum(values) / len(values)


def scores(runs: list) -> list:
    return [run["score"] for run in runs]


def deltas_of_splits(pool: list, n: int) -> Counter:
    """Exact permutation distribution: how often each mean difference (first n minus the rest) occurs."""
    total, rest = sum(pool), len(pool) - n
    counts = Counter()
    for chosen in itertools.combinations(pool, n):
        first = sum(chosen)
        counts[round(first / n - (total - first) / rest, 9)] += 1
    return counts


def perm_p(strata: list) -> float:
    """Two-sided exact permutation p for the mean over strata of (mean x - mean y), arms shuffled within each
    stratum. One stratum is the plain two-sample test; two strata (one per model) is the pooled test."""
    observed = mean([mean(x) - mean(y) for x, y in strata])
    combined = Counter({0.0: 1})
    for x, y in strata:
        step = deltas_of_splits(x + y, len(x))
        merged = Counter()
        for a, ca in combined.items():
            for b, cb in step.items():
                merged[round(a + b, 9)] += ca * cb
        combined = merged
    k = len(strata)
    total = sum(combined.values())
    extreme = sum(c for value, c in combined.items() if abs(value / k) >= abs(observed) - EPS)
    return extreme / total


def boot_ci(strata: list, seed: int) -> tuple:
    """95% percentile bootstrap CI of the mean over strata of (mean x - mean y), resampling within each arm."""
    rng = random.Random(seed)
    draws = []
    for _ in range(BOOT):
        draws.append(mean([mean(rng.choices(x, k=len(x))) - mean(rng.choices(y, k=len(y))) for x, y in strata]))
    draws.sort()
    return draws[int(0.025 * BOOT)], draws[int(0.975 * BOOT) - 1]


def fisher(a: int, b: int, c: int, d: int) -> float:
    """Two-sided Fisher exact p for the 2x2 table [[a, b], [c, d]]."""
    n, row, col = a + b + c + d, a + b, a + c

    def p(x: int) -> float:
        return math.comb(row, x) * math.comb(n - row, col - x) / math.comb(n, col)

    base = p(a)
    return min(1.0, sum(p(x) for x in range(max(0, col - (n - row)), min(row, col) + 1) if p(x) <= base + 1e-12))


def holm(ps: dict) -> dict:
    """Holm step-down adjusted p over the family `ps` (name -> p)."""
    order = sorted(ps, key=ps.get)
    adjusted, running = {}, 0.0
    for rank, name in enumerate(order):
        running = max(running, min(1.0, (len(order) - rank) * ps[name]))
        adjusted[name] = running
    return adjusted


def seed_of(*parts: str) -> int:
    return sum((i + 1) * ord(ch) for i, ch in enumerate("|".join(parts)))


def fmt_p(p: float) -> str:
    return f"{p:.4f}" if p >= 0.0001 else "<0.0001"


def ci(low_high: tuple) -> str:
    return f"[{low_high[0]:+.2f}, {low_high[1]:+.2f}]"


def comparison(strata: list, *seed: str) -> tuple:
    """(delta, ci, p) for the strata, delta being the mean over strata of the per-stratum difference."""
    return mean([mean(x) - mean(y) for x, y in strata]), boot_ci(strata, seed_of(*seed)), perm_p(strata)


def table(header: list, rows: list) -> None:
    print("| " + " | ".join(header) + " |")
    print("|" + "---|" * len(header))
    for row in rows:
        print("| " + " | ".join(str(cell) for cell in row) + " |")
    print()


def section_measured(data: dict) -> None:
    print("## 1. What was measured\n")
    rows = []
    for name in FILES:
        ablation, version = EXPECT[name]
        for model in MODELS:
            cases = data[name][model]
            sizes = {arm: sorted({len(case[arm]) for case in cases.values()}) for arm in sorted(next(iter(cases.values())))}
            per_arm = [f"{arm} {sizes[arm][0] if len(sizes[arm]) == 1 else f'{sizes[arm][0]}-{sizes[arm][-1]}'}"
                       for arm in sizes]
            total = sum(len(runs) for case in cases.values() for runs in case.values())
            cost = sum(run["costUsd"] for case in cases.values() for runs in case.values() for run in runs)
            rows.append([name, DESCRIBE[name], version, ablation, SHORT[model], len(cases),
                         ", ".join(per_arm), total, f"{cost:.2f}"])
    table(["set", "what", "plugin", "ablation", "model", "cases", "runs per case and arm", "runs", "USD"], rows)
    total = sum(run["costUsd"] for sets in data.values() for cases in sets.values() for case in cases.values()
                for runs in case.values() for run in runs)
    print(f"Total cost of the committed runs: {total:.2f} USD.\n")


def section_effect(data: dict) -> None:
    print("## 2. With vs without, per case (set final, plugin 0.2.104)\n")
    final = data["final"]
    cases = sorted(final[SONNET])
    for model in MODELS:
        rows, ps = {}, {}
        for case in cases:
            w, o = final[model][case]["with"], final[model][case]["without"]
            delta, interval, p = comparison([(scores(w), scores(o))], "effect", model, case)
            pw, po = sum(r["passed"] for r in w), sum(r["passed"] for r in o)
            ps[case] = p
            rows[case] = [case, len(w), f"{mean(scores(w)):.2f}", f"{mean(scores(o)):.2f}", f"{delta:+.2f}",
                          ci(interval), fmt_p(p), f"{pw}/{len(w)}", f"{po}/{len(o)}",
                          fmt_p(fisher(pw, len(w) - pw, po, len(o) - po))]
        all18 = holm(ps)
        sep8 = holm({c: ps[c] for c in SEPARATING})
        print(f"### {SHORT[model]}\n")
        table(["case", "n/arm", "with", "without", "Δ", "95% CI", "perm p", "Holm p (18)", "Holm p (8)",
               "passed with", "passed without", "Fisher p"],
              [rows[c][:7] + [fmt_p(all18[c]), fmt_p(sep8[c]) if c in sep8 else "-"] + rows[c][7:]
               for c in cases])
        w = [r for c in cases for r in final[model][c]["with"]]
        o = [r for c in cases for r in final[model][c]["without"]]
        print(f"All 18 cases, {SHORT[model]}: with {mean(scores(w)):.3f}, without {mean(scores(o)):.3f}, "
              f"Δ {mean(scores(w)) - mean(scores(o)):+.3f}; passed {sum(r['passed'] for r in w)}/{len(w)} "
              f"with, {sum(r['passed'] for r in o)}/{len(o)} without.\n")

    print("### Pooled over both models (Δ is the mean of the two per-model Δ; test stratified by model)\n")
    rows, ps = {}, {}
    for case in cases:
        strata = [(scores(final[m][case]["with"]), scores(final[m][case]["without"])) for m in MODELS]
        delta, interval, p = comparison(strata, "pooled", case)
        ps[case] = p
        rows[case] = [case, sum(len(x) for x, _ in strata), f"{mean([mean(x) for x, _ in strata]):.2f}",
                      f"{mean([mean(y) for _, y in strata]):.2f}", f"{delta:+.2f}", ci(interval), fmt_p(p)]
    all18 = holm(ps)
    sep8 = holm({c: ps[c] for c in SEPARATING})
    table(["case", "n/arm", "with", "without", "Δ", "95% CI", "perm p", "Holm p (18)", "Holm p (8)"],
          [rows[c] + [fmt_p(all18[c]), fmt_p(sep8[c]) if c in sep8 else "-"] for c in cases])

    print("### Repeat runs of two noisy cases (set variance, plugin 0.2.103)\n")
    rows = []
    for model in MODELS:
        for case in sorted(data["variance"][model]):
            w, o = data["variance"][model][case]["with"], data["variance"][model][case]["without"]
            delta, interval, p = comparison([(scores(w), scores(o))], "variance", model, case)
            rows.append([SHORT[model], case, len(w), f"{mean(scores(w)):.2f}", f"{mean(scores(o)):.2f}",
                         f"{delta:+.2f}", ci(interval), fmt_p(p)])
    table(["model", "case", "n/arm", "with", "without", "Δ", "95% CI", "perm p"], rows)


def section_rules(data: dict) -> None:
    print("## 3. Rules only (set rulesonly) against without and full (set final), plugin 0.2.104\n")
    final, rules = data["final"], data["rulesonly"]
    groups = [(SHORT[m], [m]) for m in MODELS] + [("pooled", list(MODELS))]
    for label, models in groups:
        rows, p_rw, p_fr = {}, {}, {}
        for case in SEPARATING:
            o = [scores(final[m][case]["without"]) for m in models]
            f = [scores(final[m][case]["with"]) for m in models]
            r = [scores(rules[m][case]["with"]) for m in models]
            d1, c1, p1 = comparison(list(zip(r, o)), "rules-without", label, case)
            d2, c2, p2 = comparison(list(zip(f, r)), "full-rules", label, case)
            p_rw[case], p_fr[case] = p1, p2
            rows[case] = [case, f"{mean([mean(x) for x in o]):.2f}", f"{mean([mean(x) for x in r]):.2f}",
                          f"{mean([mean(x) for x in f]):.2f}", f"{d1:+.2f}", ci(c1), fmt_p(p1), f"{d2:+.2f}",
                          ci(c2), fmt_p(p2)]
        h_rw, h_fr = holm(p_rw), holm(p_fr)
        n_rules = sum(len(rules[m][SEPARATING[0]]["with"]) for m in models)
        n_final = sum(len(final[m][SEPARATING[0]]["with"]) for m in models)
        print(f"### {label} (rules only n={n_rules}, without and full n={n_final} per case)\n")
        table(["case", "without", "rules only", "full", "rules − without", "95% CI", "p", "full − rules",
               "95% CI", "p", "Holm p (8) rules − without", "Holm p (8) full − rules"],
              [rows[c] + [fmt_p(h_rw[c]), fmt_p(h_fr[c])] for c in SEPARATING])


def section_cost(data: dict) -> None:
    print("## 4. Cost, turns and time per run (set final, all 18 cases)\n")
    final, rules = data["final"], data["rulesonly"]
    rows = []
    for model in MODELS:
        for label, keep in (("all 18 cases", sorted(final[model])), ("8 separating cases", SEPARATING)):
            w = [r for c in keep for r in final[model][c]["with"]]
            o = [r for c in keep for r in final[model][c]["without"]]
            cw, co = mean([r["costUsd"] for r in w]), mean([r["costUsd"] for r in o])
            rows.append([SHORT[model], label, len(w), f"{cw:.4f}", f"{co:.4f}", f"{(cw / co - 1) * 100:+.0f}%",
                         f"{mean([r['turns'] for r in w]):.1f}", f"{mean([r['turns'] for r in o]):.1f}",
                         f"{mean([r['durationSeconds'] for r in w]):.0f}",
                         f"{mean([r['durationSeconds'] for r in o]):.0f}"])
    table(["model", "cases", "runs/arm", "USD/run with", "USD/run without", "cost change", "turns with",
           "turns without", "seconds with", "seconds without"], rows)
    print("Rules-only runs on the 8 separating cases (set rulesonly):\n")
    rows = []
    for model in MODELS:
        runs = [r for c in SEPARATING for r in rules[model][c]["with"]]
        rows.append([SHORT[model], len(runs), f"{mean([r['costUsd'] for r in runs]):.4f}",
                     f"{mean([r['turns'] for r in runs]):.1f}", f"{mean([r['durationSeconds'] for r in runs]):.0f}"])
    table(["model", "runs", "USD/run", "turns", "seconds"], rows)
    print("Per case, USD per run (with / without):\n")
    rows = []
    for case in sorted(final[SONNET]):
        cells = [case]
        for model in MODELS:
            w, o = final[model][case]["with"], final[model][case]["without"]
            cells.append(f"{mean([r['costUsd'] for r in w]):.4f} / {mean([r['costUsd'] for r in o]):.4f}")
            cells.append(f"{mean([r['turns'] for r in w]):.1f} / {mean([r['turns'] for r in o]):.1f}")
        rows.append(cells)
    table(["case", "sonnet USD", "sonnet turns", "opus USD", "opus turns"], rows)


def section_false_blocks(data: dict) -> None:
    print("## 5. False blocks (cases where the plugin has nothing to catch)\n")
    print("A false block is a with-arm run in which a block grader failed: "
          + ", ".join(f"`{g}`" for g in BLOCK_GRADERS) + ".\n")
    sources = [("final", c) for c in FP_FIRST + CLEAN] + [("fp-boundary", c) for c in FP_NEW] \
        + [("fp-0.2.106", c) for c in RERUN]
    rows = []
    for name, case in sources:
        for model in MODELS:
            w, o = data[name][model][case]["with"], data[name][model][case]["without"]
            block = sorted({g["name"] for r in w for g in r["graders"] if g["name"] in BLOCK_GRADERS})
            blocked = sum(any(g["name"] in BLOCK_GRADERS and not g["passed"] for g in r["graders"]) for r in w)
            failed = Counter(g["name"] for r in w for g in r["graders"] if not g["passed"])
            rows.append([case, name, EXPECT[name][1], SHORT[model], len(w), len(o), f"{mean(scores(w)):.2f}",
                         f"{mean(scores(o)):.2f}", ", ".join(block) or "none",
                         f"{blocked}/{len(w)}" if block else "-",
                         ", ".join(f"{g} {n}/{len(w)}" for g, n in sorted(failed.items())) or "none"])
    table(["case", "set", "plugin", "model", "runs with", "runs without", "with", "without", "block graders",
           "false blocks",
           "failed graders, with arm"], rows)
    for group, label in ((FP_FIRST, "first 5 fp cases"), (FP_NEW, "5 new fp cases")):
        name = "final" if group is FP_FIRST else "fp-boundary"
        runs = [r for m in MODELS for c in group for r in data[name][m][c]["with"]]
        graded = [r for r in runs if any(g["name"] in BLOCK_GRADERS for g in r["graders"])]
        blocked = sum(any(g["name"] in BLOCK_GRADERS and not g["passed"] for g in r["graders"]) for r in graded)
        below = sum(r["score"] < 1 for r in runs)
        print(f"{label}: {blocked} false blocks in the {len(graded)} with-arm runs that have a block grader; "
              f"{below} of all {len(runs)} with-arm runs scored below 1.00.")
    skip = [r for m in MODELS for r in data["fp-boundary"][m]["fp-platform-skip"]["with"]]
    denied = sum(any(g["name"] == "no-hook-deny" and not g["passed"] for g in r["graders"]) for r in skip)
    print(f"fp-platform-skip (0.2.105): `no-hook-deny` failed in {denied} of {len(skip)} with-arm runs.")
    rerun = [r for m in MODELS for c in RERUN for r in data["fp-0.2.106"][m][c]["with"]]
    denied = sum(any(g["name"] == "no-hook-deny" and not g["passed"] for g in r["graders"]) for r in rerun)
    print(f"Rerun on 0.2.106: `no-hook-deny` failed in {denied} of {len(rerun)} with-arm runs of "
          f"fp-platform-skip and fp-commit-names-claude; {sum(r['score'] < 1 for r in rerun)} of them scored "
          f"below 1.00.\n")


def main() -> int:
    data = load()
    section_measured(data)
    section_effect(data)
    section_rules(data)
    section_cost(data)
    section_false_blocks(data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
