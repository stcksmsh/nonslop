"""What a review says: one report as data, and the same as terminal text and as Markdown for a pull request."""
import difflib
import re
import shlex
import sys
import textwrap
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent)]

from prove_review import Claim, Review
from prove_run import clean, excerpt
from prove_store import digest
from prove_target import Target, gh_all, gh_login, gh_send

MARK = "<!-- nonslop-prove -->"
UNFINISHED = "**This review is not finished:**"
MOST_COMMENT = 65_000  # GitHub takes 65,536
SHOWN = ("proven", "new-code")
GROUPS = (
    ("proven", "Proven bugs", "Each has a proof that fails on the new version and passes on the old one."),
    ("new-code", "Bugs in new code", "The old version does not have this code, so there is nothing to compare with. Each has a "
     "proof that fails now and passes with the small fix shown."),
    ("unproven", "Not proven, worth a look", "No proof shows these. They may be wrong."),
)


# ---- as data ----

def _diff(claim: Claim, view: Path) -> str:
    """The fix as a patch that `git apply` takes."""
    parts = []
    for name, text in (claim.outcome.fix if claim.outcome else {}).items():
        old = (view / "head" / name).read_bytes().decode("utf-8", "replace").splitlines(keepends=True)
        for line in difflib.unified_diff(old, text.splitlines(keepends=True), f"a/{name}", f"b/{name}"):
            parts.append(line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n")
    return "".join(parts)


def _finding(claim: Claim, target: Target, view: Path) -> dict:
    shown = claim.result in SHOWN
    outcome, proof = (claim.outcome, claim.proof) if shown or claim.result == "unseen" else (None, None)
    found = {"id": digest(target.name, claim.file, claim.title)[:8], "title": claim.title, "severity": claim.severity,
             "file": claim.file, "line": claim.line, "end_line": claim.end_line, "why": claim.why,
             "proof": {"files": proof.files if proof else {}, "command": proof.command if proof else [],
                       "timeout_seconds": proof.timeout if proof else 0,
                       "output_head": outcome.head if outcome else "", "output_base": outcome.base if outcome else "",
                       "status": "proven" if claim.result == "proven" else "unproven", "result": claim.result,
                       "reason": claim.reason}}
    if shown and (fix := _diff(claim, view)):
        found["fix"] = fix
    return found


def build(review: Review, stopped: str, seconds: float, backend: str, depth: str) -> dict:
    target = review.target
    listed = [claim for claim in review.claims if claim.result in SHOWN or claim.listed]
    listed.sort(key=lambda claim: (SHOWN.index(claim.result) if claim.result in SHOWN else 2, claim.order()))
    counts: dict[str, int] = {}
    for claim in review.claims:
        counts[claim.result] = counts.get(claim.result, 0) + 1
    return {
        "version": 1,
        "target": {"label": target.label, "title": target.title, "base": target.base, "head": target.head, "pull": target.pull},
        "complete": not stopped, "stopped": stopped,
        "findings": [_finding(claim, target, review.view) for claim in listed],
        "not_listed": [{"title": claim.title, "severity": claim.severity, "file": claim.file, "line": claim.line,
                        "why": claim.why, "result": claim.result, "reason": claim.reason}
                       for claim in review.claims if claim not in listed],
        "counts": counts, "files": len(review.files), "added": sum(file.added for file in review.files),
        "removed": sum(file.removed for file in review.files), "notes": [*target.notes, *review.notes],
        "cost": review.meter.report(), "seconds": round(seconds, 1), "proof_runs": review.bench.runs_made,
        "sandbox": backend, "depth": depth,
    }


def group(finding: dict) -> str:
    return finding["proof"]["result"] if finding["proof"]["result"] in SHOWN else "unproven"


def save_proofs(report: dict, folder: Path) -> None:
    """The proofs as files, for people who want to run them. Paths were checked when the proofs were read."""
    for finding in report["findings"]:
        for name, text in (finding["proof"]["files"] | ({"fix.diff": finding["fix"]} if "fix" in finding else {})).items():
            path = folder / finding["id"] / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="")


def _length(seconds: float) -> str:
    return f"{seconds:.0f} seconds" if seconds < 100 else f"{seconds / 60:.0f} minutes"


def _tally(report: dict) -> str:
    counts, total = report["counts"], sum(report["counts"].values())
    names = {"proven": "proven", "new-code": "shown in new code", "refuted": "found wrong or intended", "both": "in the old version too",
             "duplicate": "the same as another", "not-comparable": "in a project that could not be installed or built for one version",
             "not-tried": "not tried"}
    parts = [f"{counts[name]} {text}" for name, text in names.items() if counts.get(name)]
    rest = sum(number for name, number in counts.items() if name not in names)
    parts += [f"{rest} could not be shown"] if rest else []
    return (f"{total} possible bug{'s' if total != 1 else ''} looked into" + (f": {', '.join(parts)}" if parts else "")
            + f". Proofs were run {report['proof_runs']} times in a sandbox ({report['sandbox']}).")


def _price(report: dict) -> str:
    cost = report["cost"]
    earlier = "" if abs(cost["usd"] - cost["this_run_usd"]) < 0.005 else f", ${cost['this_run_usd']:.2f} of it in this run"
    open_calls = cost.get("calls_without_bill", 0)
    most, why = ("at most ", f" {open_calls} model call{'s' if open_calls != 1 else ''} gave no bill and "
                 f"{'are' if open_calls != 1 else 'is'} counted in full.") if open_calls else ("", "")
    return f"Cost {most}${cost['usd']:.2f} at API list prices{earlier}, {_length(report['seconds'])}.{why}"


def _said(output: str) -> str:
    """The proof's own line about what happened."""
    found = re.search(r"NONSLOP-(?:BUG|OK)\b[: \t]*(.*)", output)
    return found[1].strip()[:300] if found else ""


def _line(text: str) -> str:
    """A name on one line, so that it cannot write lines of the result itself."""
    return " ".join(clean(text).split())


# ---- in a terminal ----

def terminal(report: dict, folder: Path, width: int) -> str:
    def block(text: str, indent: str = "   ") -> str:
        lines = [textwrap.fill(line, width, initial_indent=indent, subsequent_indent=indent, break_long_words=False,
                               break_on_hyphens=False) if line.strip() else "" for line in clean(text).split("\n")]
        return "\n".join(lines)

    size = f"{report['files']} file{'s' if report['files'] != 1 else ''}, +{report['added']} -{report['removed']}"
    out = [f"Review of {_line(report['target']['label'])} ({size})", ""]
    if not report["complete"]:
        out += [block(f"This review is not finished: {_line(report['stopped'])}. What is below was finished.", ""), ""]
    if not any(group(finding) in SHOWN for finding in report["findings"]):
        out += ["No bug was proven." if report["complete"] else "No bug was proven so far.", ""]
    number = 0
    for name, title, about in GROUPS:
        members = [finding for finding in report["findings"] if group(finding) == name]
        if not members:
            continue
        out += [f"{title.upper()} ({len(members)})", block(about, ""), ""]
        for finding in members:
            number += 1
            proof = finding["proof"]
            out += [textwrap.fill(f"{number}. [{finding['severity']}] {clean(finding['title'])}", width, subsequent_indent="   "),
                    f"   {_line(finding['file'])}:{finding['line']}", "", block(finding["why"]), ""]
            if name == "unproven":
                out += [block(f"Not proven: {proof['reason'] or 'nobody tried'}"), ""]
                continue
            command = clean(shlex.join(proof["command"])).replace("\n", "\n     ")
            out += ["   Proof, new version: " + (clean(_said(proof["output_head"])) or "fails")]
            if name == "proven":
                out += ["   Proof, old version: " + (clean(_said(proof["output_base"])) or "passes")]
            out += [f"   Files of the proof: {folder / finding['id']}",
                    f"   Command, in the project: {command if len(command) < 300 else command[:300] + ' ...'}", ""]
            if "fix" in finding:
                out += ["   With this fix the proof passes:",
                        *(f"     {line}" for line in clean(excerpt(finding["fix"], 3000)).split("\n")), ""]
    for note in report["notes"]:
        out.append(textwrap.fill(f"Note: {clean(note)}", width, subsequent_indent="      ", break_long_words=False))
    out += ["", block(_tally(report), ""), block(_price(report), "")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out))


# ---- as Markdown ----

def prose(text: str) -> str:
    """Text from a model or a stranger as Markdown that shows it and does nothing else: no links, pictures, mentions,
    references to other issues, or HTML. Code between backticks stays code."""
    out = []
    for part in re.split(r"(`[^`\n]+`)", clean(text)):
        if re.fullmatch(r"`[^`\n]+`", part):
            out.append(part)
            continue
        part = part.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        part = re.sub(r"([\\`*_\[\]~|])", r"\\\1", part)
        part = re.sub(r"^(\s*)([#+=-]|\d+[.)])", r"\1\\\2", part, flags=re.MULTILINE)
        part = re.sub(r"^(\s*)\\(\d+)([.)])", r"\1\2\\\3", part, flags=re.MULTILINE)
        # An invisible space keeps GitHub from turning these into links and notifications.
        out.append(re.sub(r"@(?=\w)|#(?=\d)|(?<=GH-)(?=\d)|:(?=//)|(?<=www)(?=\.)", lambda found: f"{found[0]}\u200b", part))
    return "".join(out)


def fence(text: str, language: str = "") -> str:
    ticks = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", text)), default=0))
    return f"{ticks}{language}\n{text.rstrip()}\n{ticks}"


def _code(text: str) -> str:
    """Within one line of code nothing has an effect; a line break or a backtick could end it."""
    return f"`{_line(text.replace('`', '')) or '?'}`"


def _language(path: str) -> str:
    ending = Path(path).suffix[1:]
    return ending if re.fullmatch(r"[A-Za-z0-9]+", ending) else ""


def _place(finding: dict, report: dict) -> str:
    pull, name, line = report["target"]["pull"], finding["file"], finding["line"]
    if not pull or not re.fullmatch(r"[\w./@+-]+", name):
        return _code(f"{name}:{line}")
    return f"[{_code(f'{name}:{line}')}](https://{pull['host']}/{pull['owner']}/{pull['repo']}/blob/{pull['head']}/{name}#L{line})"


def _folded(title: str, text: str) -> str:
    return f"<details><summary>{title}</summary>\n\n{text}\n\n</details>"


def _entry(finding: dict, report: dict, detail: int) -> str:
    proof, name = finding["proof"], group(finding)
    parts = [f"**{prose(_line(finding['title']))}** ({finding['severity']})<br>{_place(finding, report)}",
             prose(finding["why"])]
    if name == "unproven":
        return "\n\n".join([*parts, f"Not proven: {prose(proof['reason'] or 'nobody tried')}"])
    said = [("new", proof["output_head"])] + ([("old", proof["output_base"])] if name == "proven" else [])
    parts.append("\n".join(f"- {version} version: {prose(_said(output)) or ('fails' if version == 'new' else 'passes')}"
                           for version, output in said))
    if "fix" in finding and detail:
        parts.append(_folded("Fix that makes the proof pass", fence(finding["fix"], "diff")))
    if detail:
        files = "\n\n".join(f"{_code(path)}\n\n{fence(text, _language(path))}"
                            for path, text in proof["files"].items())
        run = f"Add {'this file' if len(proof['files']) == 1 else 'these files'} to the project and run:" if files else "Run:"
        parts.append(_folded("Proof", f"{run}\n\n{fence(shlex.join(proof['command']), 'sh')}\n\n{files}"))
    if detail > 1:
        parts.append(_folded("Output", "\n\n".join(f"{version.capitalize()} version:\n\n{fence(clean(excerpt(output, 3000)))}"
                                                   for version, output in said)))
    return "\n\n".join(parts)


def _page(report: dict, detail: int, most: int) -> str:
    findings = report["findings"][:most]
    shown = [finding for finding in report["findings"] if group(finding) in SHOWN]
    proven = [finding for finding in shown if group(finding) == "proven"]
    head = (f"{len(proven)} proven bug{'s' if len(proven) != 1 else ''}" if proven else
            f"{len(shown)} bug{'s' if len(shown) != 1 else ''} in new code" if shown else "No bug proven")
    out = [MARK, f"### {head}", f"Commit {_code(report['target']['head'][:12])}, {report['files']} files, +{report['added']} "
           f"-{report['removed']}."]
    if not report["complete"]:
        out.append(f"{UNFINISHED} {prose(_line(report['stopped']))}.")
    for name, title, about in GROUPS:
        members = [finding for finding in findings if group(finding) == name]
        if members:
            out += [f"#### {title}", about, *(_entry(finding, report, detail) for finding in members)]
    if len(findings) < len(report["findings"]):
        out.append(f"{len(report['findings']) - len(findings)} more did not fit in this comment.")
    if report["notes"] and detail:
        out.append(_folded("Notes", "\n".join(f"- {prose(_line(note))}" for note in report["notes"])))
    out.append(f"<sub>{prose(_tally(report))} {prose(_price(report))}</sub>")
    return "\n\n".join(out) + "\n"


def markdown(report: dict) -> str:
    """The most detailed version that fits into one comment on GitHub."""
    pages = [(detail, len(report["findings"])) for detail in (2, 1, 0)]
    pages += [(0, most) for most in range(len(report["findings"]) - 1, -1, -1)]
    page = ""
    for detail, most in pages:
        page = _page(report, detail, most)
        if len(page.encode()) <= MOST_COMMENT:
            break
    return page


def post(target: Target, text: str) -> str:
    """Puts the review on the pull request, in place of the one this program put there before. Returns its address,
    or "" when a finished review is there and this one is not finished."""
    pull = target.pull
    path = f"repos/{pull['owner']}/{pull['repo']}"
    me = gh_login(pull["host"])
    for comment in gh_all(f"{path}/issues/{pull['number']}/comments?per_page=100", pull["host"]):
        author = comment.get("user") or {}
        own = author.get("login") == me if me else author.get("type") == "Bot"
        there = comment.get("body") or ""
        if own and there.startswith(MARK):
            if UNFINISHED in text and UNFINISHED not in there:
                return ""
            return gh_send("PATCH", f"{path}/issues/comments/{comment['id']}", pull["host"], {"body": text}).get("html_url", "")
    return gh_send("POST", f"{path}/issues/{pull['number']}/comments", pull["host"], {"body": text}).get("html_url", "")
