#!/usr/bin/env python3
"""Scores findings files on ReviewBench's 25-task practice set, with the benchmark's own prompts.

The score is our own and unofficial: another program runs the judge, and a repeated finding is never counted as a new bug.

Usage: score.py FINDINGS_DIR --bench CLONE [--model M] [--max-cost USD] [--jobs N] [--json]

CLONE is a clone of https://github.com/review-bench/review-bench. Only corpus/test is read, never golden/.
"""
import argparse
import importlib
import json
import re
import statistics
import sys
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plugin" / "tools" / "prove"))

store = importlib.import_module("prove_store")
prove_target = importlib.import_module("prove_target")
prove_cli = importlib.import_module("prove_cli")
model = importlib.import_module("model")

# Their answers were seen while this tool was being designed, so every score is also given without them.
SEEN = {"PierreJanineh/TechDebtMCP#135", "DisciplinedSoftware/Codebase-Conversion#1", "ardevd/jadx-collaboration#3",
        "simnaut/emdash#2"}
UNOFFICIAL = "Unofficial score, made with our own script. It is not a ReviewBench result."
CHUNK = 10
DIFF_LIMIT = 100_000
MATCHES = {"type": "object", "required": ["reasoning", "candidateFindings"], "properties": {
    "reasoning": {"type": "string"},
    "candidateFindings": {"type": "array", "items": {
        "type": "object", "required": ["index", "matchedGoldenIndices"],
        "properties": {"index": {"type": "integer"},
                       "matchedGoldenIndices": {"type": "array", "items": {"type": "integer"}}}}}}}
READY = {"type": "object", "required": ["ready"], "properties": {"ready": {"type": "boolean"}}}
TEXTS = ("tp_fp_justification", "severity_justification", "category", "category_justification", "scope", "difficulty",
         "context_required")
LABELS = {"type": "object", "required": ["tp_fp", "severity", *TEXTS], "properties": {
    "tp_fp": {"enum": ["tp", "fp"]}, "severity": {"enum": ["high", "medium", "low"]},
    **{name: {"type": "string"} for name in TEXTS}}}
SETUP = """## PR Context

**Repository:** {nwo}
**URL:** {pr_url}
**SHA:** {head}
**Title:** {title}

**Description:**
{body}

## Diff

```diff
{diff}
```

---

I have {count} finding(s) to classify on this PR. Please orient yourself to the change — read relevant files as needed \
to understand the context — then let me know when you're ready and I'll send the first finding."""
CLASSIFY = """## Finding {number}/{count}

<finding>
<file>{file}</file>
<lines>{start_line}-{end_line}</lines>
<message>{message}</message>
</finding>

---

Classify this finding. Use tools to verify the claim if needed. After your investigation, you MUST end your response \
with EXACTLY a JSON object in this format — no text after it:

{{"tp_fp": "...", "tp_fp_justification": "...", "severity": "...", "severity_justification": "...", "category": "...", \
"category_justification": "...", "scope": "...", "difficulty": "...", "context_required": "..."}}"""


class Unjudged(RuntimeError):
    """One pull request could not be judged. The others can."""


# ---- the benchmark's files ----

def judge_prompts(bench: Path) -> tuple[str, str]:
    """The matcher's and the classifier's instructions, taken from the clone so that they are always its current ones."""
    def text(file: str) -> str:
        try:
            return (bench / file).read_text(encoding="utf-8")
        except OSError:
            raise store.Fatal(f"{bench} has no {file}. Give --bench a clone of github.com/review-bench/review-bench.") from None

    def template(file: str, name: str) -> str:
        found = re.search(rf"export const {name} = `((?:\\.|[^`\\])*)`;", text(file))
        if not found or "${" in found[1]:
            raise store.Fatal(f"{file} no longer holds {name} as plain text, so this script must be adapted to it.")
        return re.sub(r"\\(.)", r"\1", found[1])

    rule = re.search(r"FINDINGS_DATA_INSTRUCTION =\s*((?:\"(?:\\.|[^\"\\])*\"[\s+]*)+);", text("scripts/eval/prompt-format.ts"))
    if not rule:
        raise store.Fatal("scripts/eval/prompt-format.ts has changed, so this script must be adapted to it.")
    ending = "".join(json.loads(part) for part in re.findall(r"\"(?:\\.|[^\"\\])*\"", rule[1]))
    return (template("scripts/eval/matcher.ts", "MATCHER_SYSTEM_PROMPT") + ending,
            template("scripts/classifier/prompts.ts", "CLASSIFIER_SYSTEM_PROMPT") + ending)


def key_of(pull: dict) -> str:
    return f"{pull['nwo'].replace('/', '_')}_{pull['pr_number']}-{pull['head'][:8]}"


def checkout(pull: dict) -> prove_target.Target:
    """The benchmark's own copy of the repository, as its judge sees it."""
    where = store.cache_root() / "reviewbench" / pull["nwo"].replace("/", "_")
    git = prove_target.git
    if not (where / ".git").is_dir():
        where.mkdir(parents=True, exist_ok=True)
        git(["init", "-q"], where)
        git(["remote", "add", "origin", f"https://github.com/review-bench/{where.name}.git"], where)
        git(["remote", "add", "upstream", f"https://github.com/{pull['nwo']}.git"], where)
    for remote in ("origin", "upstream"):
        try:
            git(["fetch", "-q", "--filter=blob:none", remote, pull["base"], pull["head"]], where, timeout=1800)
            break
        except store.Fatal:
            if remote == "upstream":
                raise
    git(["checkout", "-q", "--force", "--detach", pull["head"]], where, timeout=1800)  # gets all its files in one go
    return prove_target.Target(where, pull["nwo"], key_of(pull), pull["base"], pull["head"])


# ---- judging ----

def escaped(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;")


def _tag(role: str, index: int, finding: dict) -> str:
    file = escaped(finding["file"]).replace('"', "&quot;")
    return (f'<{role} index="{index}" file="{file}" lines="{finding["start_line"]}-{finding["end_line"]}">'
            f"{escaped(finding['message'])}</{role}>")


def _match_chunk(meter: store.Meter, rules: str, candidates: list[dict], golden: list[dict]) -> list[list[int]]:
    """For each candidate the golden findings it is about, by their place in the lists given."""
    prompt = "\n".join([f"{rules}\n\n## Candidate findings", *(_tag("candidate", i, f) for i, f in enumerate(candidates)),
                        "\n## Golden findings", *(_tag("golden", i, f) for i, f in enumerate(golden))])
    for stage in ("match", "match again"):
        answer = meter.ask(stage, prompt, cwd=meter.folder, schema=MATCHES, most=0.5, max_turns=4)
        entries = sorted(answer.data["candidateFindings"], key=lambda entry: entry["index"])
        if [entry["index"] for entry in entries] == list(range(len(candidates))) and all(
                0 <= place < len(golden) for entry in entries for place in entry["matchedGoldenIndices"]):
            return [entry["matchedGoldenIndices"] for entry in entries]
    raise Unjudged("the matcher twice gave an answer with missing or unknown numbers")


def match(meter: store.Meter, rules: str, candidates: list[dict], golden: list[dict]) -> list[set[int]]:
    """For each candidate the golden findings it matches. Only findings on the same file are compared."""
    matches: list[set[int]] = [set() for _ in candidates]
    for file in dict.fromkeys(finding["file"] for finding in candidates):
        ours = [i for i, finding in enumerate(candidates) if finding["file"] == file]
        theirs = [i for i, finding in enumerate(golden) if finding["file"] == file]
        for i in range(0, len(ours), CHUNK):
            for j in range(0, len(theirs), CHUNK):
                left, right = ours[i:i + CHUNK], theirs[j:j + CHUNK]
                found = _match_chunk(meter, rules, [candidates[n] for n in left], [golden[n] for n in right])
                for candidate, places in zip(left, found, strict=True):
                    matches[candidate].update(right[place] for place in places)
    return matches


def assign(matches: list[set[int]]) -> tuple[dict[int, int], set[int], dict[int, int]]:
    """Which golden finding each candidate is counted for, all that are covered, and which one the others only repeat.

    Each golden finding counts for one candidate only.
    """
    matched: dict[int, int] = {}
    repeats: dict[int, int] = {}
    for candidate, golden in enumerate(matches):
        free = golden - set(matched.values())
        if free:
            matched[candidate] = min(free)
        elif golden:
            repeats[candidate] = min(golden)
    return matched, set().union(*matches), repeats


def classify(meter: store.Meter, rules: str, pull: dict, findings: list[dict]) -> list[dict]:
    """Labels for findings that match nothing: they can still be true. One conversation, with the repository to read."""
    target = checkout(pull)
    diff = prove_target.git(["diff", f"{pull['base']}...{pull['head']}"], target.repo)
    if len(diff) > DIFF_LIMIT:
        diff = diff[:DIFF_LIMIT] + "\n\n... [diff truncated, use tools to read full files] ..."
    view = meter.folder / "views" / key_of(pull)
    if not view.is_dir():
        prove_target.export(target, pull["head"], view)
    options = {"cwd": view, "tools": ("Read", "Grep", "Glob")}
    setup = SETUP.format(**{**pull, "body": pull["body"] or "(no description)", "diff": diff, "count": len(findings)})
    session = meter.ask("classify", f"{rules}\n\n{setup}", schema=READY, most=2.0, **options).session_id
    return [meter.ask("classify", CLASSIFY.format(
        number=number, count=len(findings), start_line=finding["start_line"], end_line=finding["end_line"],
        file=escaped(finding["file"]), message=escaped(finding["message"])),
        schema=LABELS, most=1.0, resume=session, **options).data for number, finding in enumerate(findings, 1)]


# ---- scores ----

def ratios(counts: dict[str, int]) -> dict[str, float | None]:
    def share(part: int, whole: int) -> float | None:
        return part / whole if whole else None

    true = counts["matched"] + counts["new_true"]
    return {"precision": share(true, counts["candidates"]),
            "recall": share(counts["covered"], counts["golden"]),
            "recall_with_new": share(counts["covered"] + counts["new_true"], counts["golden"] + counts["new_true"]),
            "new_true_share": share(counts["new_true"], counts["candidates"])}


def score(golden: list[dict], matched: dict[int, int], covered: set[int], labels: list[dict],
          repeats: dict[int, int] | None = None) -> dict[str, dict[str, int]]:
    """Counts for one pull request: overall, and per severity and category under names such as `severity high`."""
    def counted(field: str, value: str) -> dict[str, int]:
        def fits(label: dict) -> bool:
            return not field or label[field] == value

        hits = sum(fits(golden[place]) for place in matched.values())
        again = sum(fits(golden[place]) for place in (repeats or {}).values())
        mine = [label for label in labels if fits(label)]
        return {"golden": sum(map(fits, golden)), "covered": sum(fits(golden[place]) for place in covered), "matched": hits,
                "repeated": again, "new_true": sum(label["tp_fp"] == "tp" for label in mine),
                "candidates": hits + again + len(mine)}

    strata = {f"{field} {label[field]}": counted(field, label[field])
              for field in ("severity", "category") for label in [*golden, *labels]}
    return {"overall": counted("", ""), **strata}


def total(scores: Iterable[dict[str, dict[str, int]]]) -> dict[str, dict]:
    """micro: all counts added up first. macro: the mean of the pull requests' own ratios."""
    scores = list(scores)
    out = {}
    for name in sorted({name for one in scores for name in one}, key=lambda name: (name != "overall", name)):
        parts = [one[name] for one in scores if name in one]
        counts = {field: sum(part[field] for part in parts) for field in parts[0]}
        each = [ratios(part) for part in parts]
        macro = {field: statistics.fmean(known) if (known := [one[field] for one in each if one[field] is not None]) else None
                 for field in each[0]}
        out[name] = {"counts": counts, "micro": ratios(counts), "macro": macro}
    return out


# ---- the run ----

def judge(meter: store.Meter, rules: tuple[str, str], pull: dict, golden: list[dict], candidates: list[dict]) -> dict:
    matched, covered, repeats = assign(match(meter, rules[0], candidates, golden))
    left = [finding for i, finding in enumerate(candidates) if i not in matched and i not in repeats]
    return score(golden, matched, covered, classify(meter, rules[1], pull, left) if left else [], repeats)


def _percent(value: float | None) -> str:
    return "    -" if value is None else f"{value * 100:4.0f}%"


def table(title: str, totals: dict[str, dict]) -> str:
    lines = [title, f"{'':28}{'golden':>7}{'found':>7}{'ours':>6}{'true':>6}{'again':>6}   {'pooled':^15}   {'mean per PR':^15}",
             f"{'':60}   {'precis.':>7} {'recall':>7}   {'precis.':>7} {'recall':>7}"]
    for name, row in totals.items():
        counts = row["counts"]
        lines.append(f"{name:28}{counts['golden']:7}{counts['covered']:7}{counts['candidates']:6}"
                     f"{counts['matched'] + counts['new_true']:6}{counts['repeated']:6}   {_percent(row['micro']['precision']):>7} "
                     f"{_percent(row['micro']['recall']):>7}   {_percent(row['macro']['precision']):>7} "
                     f"{_percent(row['macro']['recall']):>7}")
    return "\n".join(lines)


def show(report: dict) -> str:
    cost = report["judge_cost"]
    most = "at most " if cost["calls_without_bill"] else ""
    parts = [report["note"], f"{report['scored']} of {report['tasks']} pull requests scored. Judge: {report['judge']}. "
             f"Judging cost {most}${cost['this_run_usd']:.2f} in this run."]
    parts += [f"No findings file: {', '.join(report['missing'])}"] if report["missing"] else []
    parts += [f"Not judged: {key}: {why}" for key, why in report["not_judged"].items()]
    if report["scored"]:
        parts.append(table("ALL SCORED", report["all"]))
    if report["unseen"]:
        seen = report["answers_seen"]
        parts.append(table(f"WITHOUT THE {len(seen)} TASKS WHOSE ANSWERS WERE SEEN DURING DESIGN", report["unseen"]))
        parts.append(f"Their answers were seen: {', '.join(seen)}")
    if use := report["reviews"]:
        parts.append(f"A review took {use['median_minutes']:.1f} minutes and ${use['median_usd']:.2f} (medians of "
                     f"{use['count']}); all together ${use['total_usd']:.2f}.")
    return "\n\n".join(parts)


def used(files: Iterable[dict]) -> dict | None:
    usage = [file["usage"] for file in files if file.get("usage")]
    if not usage:
        return None
    return {"count": len(usage), "median_minutes": statistics.median(use["time_in_ms"] for use in usage) / 60_000,
            "median_usd": statistics.median(use["cost_usd"] for use in usage), "total_usd": sum(use["cost_usd"] for use in usage)}


def read_files(folder: Path, pulls: dict[str, dict]) -> dict[str, dict]:
    files = {}
    for key, pull in pulls.items():
        path = folder / f"{key}.json"
        if not path.is_file():
            continue
        file = store.read_json(path)
        if not file or file.get("pr", {}).get("head") != pull["head"] or not isinstance(file.get("findings"), list):
            raise store.Fatal(f"{path} is not a findings file for that pull request. Make it again or take it away.")
        files[key] = file
    if not files:
        raise store.Fatal(f"{folder} has no findings file for any task, such as {next(iter(pulls))}.json. "
                          "ReviewBench's scripts/try-agent.sh makes them.")
    return files


def scored(args: argparse.Namespace, meter: store.Meter) -> dict:
    rules = judge_prompts(args.bench)
    test = args.bench / "corpus" / "test"
    pulls = {key_of(pull): pull for pull in json.loads((test / "test.json").read_text(encoding="utf-8"))}
    golden = json.loads((test / "findings.json").read_text(encoding="utf-8"))
    files = read_files(args.findings, pulls)
    not_judged = {}

    def one(key: str) -> dict | None:
        print(f"judging {key}", file=sys.stderr, flush=True)
        try:
            return judge(meter, rules, pulls[key], golden[key], files[key]["findings"])
        except (Unjudged, model.ModelError, store.Stopped) as e:
            not_judged[key] = str(e)
            return None

    with ThreadPoolExecutor(args.jobs) as pool:
        scores = {key: result for key, result in zip(files, pool.map(one, files), strict=True) if result}
    unseen = [result for key, result in scores.items() if f"{pulls[key]['nwo']}#{pulls[key]['pr_number']}" not in SEEN]
    return {"note": UNOFFICIAL, "answers_seen": sorted(SEEN), "tasks": len(pulls), "scored": len(scores),
            "missing": [key for key in pulls if key not in files],
            "not_judged": not_judged, "judge": args.model, "judge_cost": meter.report(), "all": total(scores.values()),
            "unseen": total(unseen), "reviews": used(files.values()), "per_pull_request": scores}


def main() -> int:
    parser = argparse.ArgumentParser(description="Score findings files on ReviewBench's 25-task practice set.")
    parser.add_argument("findings", type=Path, help="directory with <owner>_<repo>_<number>-<head>.json files")
    parser.add_argument("--bench", type=Path, required=True, help="a clone of github.com/review-bench/review-bench")
    parser.add_argument("--model", default="claude-sonnet-5", help="the judge (default: %(default)s, as the benchmark's own)")
    parser.add_argument("--max-cost", type=float, default=20.0, help="stop when judging has cost this many dollars (default: 20)")
    parser.add_argument("--jobs", type=int, default=2, choices=range(1, 17), metavar="N", help="pull requests at a time (default: 2)")
    parser.add_argument("--json", action="store_true", help="print everything as JSON")
    args = parser.parse_args()
    try:
        # One place for all runs: an answer is kept by its whole prompt, so changed findings are judged again.
        with store.opened("reviewbench-judge", False) as folder:
            meter = store.Meter(folder, args.max_cost, None, args.model)
            meter.cap += meter.spent  # the limit is for this run, and the ledger goes on from earlier ones
            prove_cli.on_signal(meter, lambda text: print(text, file=sys.stderr))
            report = scored(args, meter)
    except store.Fatal as e:
        print(f"score.py: {e}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=1) if args.json else show(report))
    return 1 if report["not_judged"] else 0


if __name__ == "__main__":
    sys.exit(main())
