"""Which advisories are worth reading, and in what order. Blocking findings pass through untouched.

`sorted_out` drops the advice people nearly always leave alone, makes one line of advice that is one
decision, and puts what people act on ahead of matters of style, so a cut at `max_findings` loses the least.
"""
from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

# --------------------------------------------------------------------------- advice people leave alone

# A test's name, docstring and comments.
SAID = re.compile(r'\bdef\s+(\w+)|:[ \t]*\n\s*(?:"""|\'\'\')(.*?)(?:"""|\'\'\')|#([^\n]*)', re.S)
SMOKE = re.compile(r"\bsmoke\b|\bbenchmark\b|\bimportable\b|^test imports?$|\b(?:no|without) (?:an? |any )?(?:errors?|crash|crashing|exceptions?|raising)\b|"
                   r"\b(?:not|n't|doesnt|never) (?:raise|crash|throw|error|panic)\b", re.I)


def only_has_to_run(test: str) -> bool:
    """A test without an assertion that says it checks for a crash and nothing else."""
    return any(SMOKE.search(said.replace("_", " ").strip()) for m in SAID.findall(test) for said in m)


OR_TRUE = r"\|\|\s*(?:true\b|:(?=[\s;)]|$))"
# One command, so a newline ends it unless it is quoted or escaped. The repeats are bounded because a text may start
# many greps, and each would read on to its end.
GREP_OR_TRUE = re.compile(r"(?:^|[|;&(`{!]|\b(?:do|then|else)\s)[ \t]*(?:\w+=\S{0,500}[ \t]+){0,9}(?:command[ \t]+|git[ \t]+)?"
                          r"(?:[efz]?grep|rg)[ \t](?:'[^']*'|\"[^\"]*\"|[<>]&|&>|\\\n|[^'\"|;&\n]){0,1000}" + OR_TRUE, re.MULTILINE)


def only_grep_may_fail(shell: str) -> bool:
    """Each `|| true` follows a grep, which fails when it finds nothing."""
    rest, found = GREP_OR_TRUE.subn("", shell)
    return found > 0 and not re.search(OR_TRUE, rest)


def was_large_before(total: int, grown: int, limit: int) -> bool:
    """The file was over `limit` before the change, and the change adds less than a tenth and under 200 lines."""
    return total - grown > limit and grown < min(200, total / 10)


# The words generators put at the top of what they write; a comment that only mentions generated things has others.
BY_A_TOOL = re.compile(r"^(?!.*\bgenerated\s+(?:by\s+hand|manually)\b)"
                       r"\s*(?:[#*;]|//|/\*|<!--|--)\W*(?:@generated\b|.*\bgenerated\b.*\bdo not (?:edit|modify)\b|"
                       r"(?:this|the) (?:file|code) (?:is|was|has been) (?:auto(?:matically)?[- ]?)?generated\b|"
                       r"auto(?:matically)?[- ]?generated(?: (?:file|code|by|from|with)\b|\W*$))", re.I)


# A header, which anyone can type, must not hide these: `function-growth` stops the agent although it is advice, two are
# about the checks themselves, and a person chose a new dependency even where a tool wrote the file.
DESPITE_HEADER = ("function-growth", "gate-tampered", "suppression-added", "dependency-added")


def written_by_a_tool(lines: list[str]) -> bool:
    return any(BY_A_TOOL.match(t[:500]) for t in lines[:20])


def left_alone(f, lines: list[str], diffs: dict, limit: int) -> bool:
    if f.rule == "py-test-no-assert" and only_has_to_run(f.text):
        return True
    if f.rule == "sh-or-true" and only_grep_may_fail(f.text):
        return True
    if f.rule == "file-too-large":
        change = diffs[f.file]
        if was_large_before(len(lines), len(change.added) - len(change.removed), limit):
            return True
    return f.rule not in DESPITE_HEADER and written_by_a_tool(lines)


# --------------------------------------------------------------------------- one decision, one line

def joined(findings: list) -> list:
    """`findings` with a ruff code repeated in a file, and the new dependencies of a manifest, as one finding each."""
    groups: dict[tuple[str, str], list] = {}
    for f in findings:
        if f.sev != "block" and (f.tool == "ruff" or f.rule == "dependency-added"):
            groups.setdefault((f.rule, f.file), []).append(f)
    out = []
    for f in findings:
        same = groups.get((f.rule, f.file), [f]) if f.sev != "block" else [f]
        if f is not same[0]:
            continue
        out.append(f)
        if len(same) == 1:
            continue
        if f.rule == "dependency-added":
            msg = f"new dependencies {', '.join(f'`{x.text}`' for x in same)}"
        else:
            at = [str(x.line) for x in same[1:]]
            msg = f"{f.msg} (and {len(at)} more, on line{'s' * (len(at) > 1)} {', '.join(at[:10])}{', ...' * (len(at) > 10)})"
        out[-1] = replace(f, msg=msg)
        out[-1].parts = same
    return out


# --------------------------------------------------------------------------- what to read first

LIKELY_MISTAKE = {"assert-swallowed", "py-test-no-assert", "ruff:ERA001"}
STYLE = re.compile(r"(?:file-too-large|function-growth|thin-wrapper|single-impl-trait|"
                   r"ruff:(?:E|W|I|N|D|Q|UP|SIM|ARG|RET|PIE|C90|T20|COM|ANN|PT|PTH|PLR|B9)\d+)$")


def sorted_out(findings: list, root: Path, diffs: dict, limit: int) -> list:
    """`findings` as a person should get them; `limit` is `large_file_lines`."""
    lines: dict[str, list[str]] = {}
    for f in findings:
        if f.sev != "block" and f.file not in lines:
            try:
                lines[f.file] = (root / f.file).read_text(errors="replace").splitlines()
            except OSError:
                lines[f.file] = []
    kept = [f for f in findings if f.sev == "block" or not left_alone(f, lines[f.file], diffs, limit)]
    return sorted(joined(kept), key=lambda f: (f.sev != "block") and 1 + (f.rule not in LIKELY_MISTAKE) + bool(STYLE.match(f.rule)))
