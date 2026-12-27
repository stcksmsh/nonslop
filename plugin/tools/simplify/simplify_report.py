"""Turns results into text: for the terminal, for a commit, as Markdown or HTML, and as findings for other tools."""
import hashlib
import html
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from oldnew.sources import MODULE_LEVEL

SHOWN_DIFFERENCES, SHOWN_LINES, SHOWN_MISSED = 12, 12, 8
NOT_PROOF = "This is evidence, not proof: it says what was tried, and an input nobody tried can still differ."
NEVER_SEEN = ("Not looked at in any comparison: the network and other programs (calls to them are stopped), threads, "
              "output written past Python's own functions, memory use, and slowdowns on inputs larger than the ones "
              "tried.")
PROGRAM_NEVER_SEEN = ("Not looked at in any comparison: what happens inside the program, which of its lines ran, a real terminal, "
                      "the clock and random numbers (both versions get the real ones), memory use, and slowdowns on inputs "
                      "larger than the ones tried.")
SCRIPT_NEVER_SEEN = ("Not looked at in any comparison: the network, files, other programs and timers, memory use, and slowdowns on "
                     "inputs larger than the ones tried. Unlike for Python, only the sandbox stops the compared code from reaching them.")
SIDES = {"old": "the old version", "new": "the new version", "unclear": "cannot be told"}


def count(number: int, thing: str, many: str | None = None) -> str:
    return f"{number:,} {thing if number == 1 else many or thing + 's'}"


def line(text: str, most: int = 160) -> str:
    return cut(text.replace("\n", "\\n"), most)


def cut(text: str, most: int = 300) -> str:
    return text if len(text) <= most else f"{text[:most]}... ({len(text):,} characters)"


def tried(result: dict) -> str:
    """How many inputs, calls and planted faults; the sentence that belongs next to every verdict."""
    said = []
    if result.get("inputs"):
        ends = result.get("outcomes", {})
        failed = ends.get("raised", 0) + ends.get("wrong_type", 0)
        said.append(f"Both versions got the same {count(result['inputs'], 'generated input')} " + (
            f"({failed:,} of them ended with an error code)." if result.get("as_program") else
            f"({count(result['calls'], 'call')}, {failed:,} of them ended in an exception)."))
        if result.get("inputs_from_tests"):
            said.append(f"{count(result['inputs_from_tests'], 'input')} came from the project's own tests.")
    strength = result.get("strength")
    if strength and strength.get("planted"):
        said.append(f"To see how much that is worth, {count(strength['planted'], 'small fault')} were planted in the old "
                    f"code one at a time; the same inputs exposed {strength['caught']} of them "
                    f"({strength['share']:.0%}).")
    elif result.get("verdict") == "no difference found":
        said.append("How well these inputs find faults was not measured.")
    return " ".join(said)


def headline(result: dict) -> str:
    verdict, found = result["verdict"], result.get("differences", [])
    if verdict == "different":
        return f"The versions differ: {count(len(found), 'difference')} found."
    if verdict == "slower":
        return f"Same results, but {result['reason']}."
    if verdict == "refused":
        return f"No statement possible: {result['reason']}."
    if verdict == "strong enough":
        return "The comparison notices enough planted faults here to be worth using."
    return "No difference found."


def gaps(result: dict) -> list[str]:
    """What the comparison did not cover, in full sentences."""
    said = []
    never = sorted(set(result.get("changed", [])) - set(result.get("called", [])) - set(result.get("calls_by_name", {}))
                   - {MODULE_LEVEL})
    if never and result["verdict"] not in ("refused",):
        said.append(f"Changed, but not called directly (only through the functions listed above, if at all): "
                    f"{', '.join(never)}.")
    for which in ("old", "new"):
        lines = result.get(f"{which}_lines_never_run") or []
        if lines:
            shown = "; ".join(f"{number}: `{text.strip()}`" for number, text in lines[:SHOWN_LINES])
            more = f" and {len(lines) - SHOWN_LINES} more" if len(lines) > SHOWN_LINES else ""
            said.append(f"Changed lines of the {which} version that no input reached: {shown}{more}.")
    if result.get("skipped_too_slow_in_old"):
        said.append(f"{count(result['skipped_too_slow_in_old'], 'input')} left out because the old version does not "
                    "finish them in time.")
    if result.get("skipped_changing_answers"):
        said.append(f"{count(result['skipped_changing_answers'], 'input')} left out because the old version answers them "
                    "differently from one run to the next.")
    if result["verdict"] == "no difference found" and not (result.get("speed") or {}).get("cases"):
        said.append("Speed was not compared: no input took long enough to time, or none was left.")
    if (result.get("strength") or {}).get("untried"):
        said.append(f"{count(result['strength']['untried'], 'more fault')} could have been planted, but the time was over.")
    if result.get("new_public_names"):
        said.append(f"New public names, which the old version does not have: {', '.join(result['new_public_names'])}.")
    return said


# ---- one document, two formats


class Page:
    """Collects headings, paragraphs, lists, tables and code; the same page comes out as Markdown or HTML. Text
    between backquotes is code in both."""

    def __init__(self, title: str) -> None:
        self.title = title
        self.parts: list[tuple[str, Any]] = [("h1", title)]

    def add(self, kind: str, content: Any) -> None:
        if content:
            self.parts.append((kind, content))

    def markdown(self) -> str:
        return "\n\n".join(MARKDOWN[kind](content) for kind, content in self.parts) + "\n"

    def html(self) -> str:
        body = "\n".join(HTML[kind](content) for kind, content in self.parts)
        return PAGE.format(title=html.escape(self.title), body=body)


def fenced(text: str) -> str:
    fence = "`" * max(3, *(len(run) + 1 for run in re.findall("`+", text)), 3)
    return f"{fence}\n{text.rstrip()}\n{fence}"


def code(text: str) -> str:
    """Backquotes around a value that may hold some itself, and never more than one line."""
    text = cut(text).replace("\n", "\\n")
    longest = max([0, *map(len, re.findall("`+", text))])
    fence = "`" * (longest + 1)
    space = " " if longest else ""
    return f"{fence}{space}{text}{space}{fence}"


def row(cells: Iterable[str]) -> str:
    return "| " + " | ".join(str(cell).replace("|", "\\|") for cell in cells) + " |"


def inline(text: str) -> str:
    """HTML for a line that may hold code between backquotes."""
    parts = re.split(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", text)
    out = []
    for index in range(0, len(parts), 3):
        out.append(html.escape(parts[index]))
        if index + 2 < len(parts):
            out.append(f"<code>{html.escape(parts[index + 2].strip() if len(parts[index + 1]) > 1 else parts[index + 2])}"
                       "</code>")
    return "".join(out)


def table(content: tuple) -> str:
    head, rows = content
    cells = "".join(f"<th>{inline(cell)}</th>" for cell in head)
    lines = "".join("<tr>" + "".join(f"<td>{inline(str(cell))}</td>" for cell in each) + "</tr>" for each in rows)
    return f'<div class="wide"><table><thead><tr>{cells}</tr></thead><tbody>{lines}</tbody></table></div>'


MARKDOWN = {
    "h1": "# {}".format, "h2": "## {}".format, "h3": "### {}".format, "p": str, "code": fenced,
    "list": lambda items: "\n".join(f"- {item}" for item in items),
    "table": lambda content: "\n".join([row(content[0]), row("---" for _ in content[0]), *map(row, content[1])]),
}
HTML = {
    **{kind: lambda text, kind=kind: f"<{kind}>{inline(text)}</{kind}>" for kind in ("h1", "h2", "h3", "p")},
    "code": lambda text: f"<pre>{html.escape(text.rstrip())}</pre>",
    "list": lambda items: "<ul>" + "".join(f"<li>{inline(item)}</li>" for item in items) + "</ul>",
    "table": table,
}
PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root {{ color-scheme: light dark; --ink: #1c1c1a; --quiet: #5f5e58; --line: #d9d7cf; --tint: #f4f3ee; --paper: #fff; }}
@media (prefers-color-scheme: dark) {{ :root {{ --ink: #e9e7e0; --quiet: #a3a199; --line: #3a3935; --tint: #262521;
  --paper: #191816; }} }}
body {{ max-width: 48rem; margin: 2.5rem auto; padding: 0 1.25rem; color: var(--ink); background: var(--paper);
  font: 1rem/1.55 system-ui, sans-serif; }}
h1 {{ font-size: 1.7rem; line-height: 1.25; }} h2 {{ font-size: 1.25rem; margin-top: 2.5rem; }}
h3 {{ font-size: 1.05rem; margin-top: 1.75rem; }}
code, pre {{ font: .86em/1.5 ui-monospace, monospace; background: var(--tint); }}
code {{ padding: .1em .3em; overflow-wrap: anywhere; }} pre {{ padding: .8rem 1rem; overflow-x: auto; }}
.wide {{ overflow-x: auto; }} table {{ border-collapse: collapse; width: 100%; font-size: .93rem; }}
th, td {{ text-align: left; vertical-align: top; padding: .4rem .9rem .4rem 0; border-bottom: 1px solid var(--line); }}
th {{ color: var(--quiet); font-weight: 600; }}
@media print {{ body {{ margin: 0; max-width: none; }} pre {{ white-space: pre-wrap; }} }}
</style></head><body>
{body}
</body></html>
"""


# ---- what goes on the page


def differences(page: Page, result: dict) -> None:
    for title, found in (("Differences", result.get("differences", [])),
                         ("Differences on inputs the code was probably not made for", result.get("on_unusual_inputs", []))):
        if not found:
            continue
        page.add("h3", title)
        if found is result.get("on_unusual_inputs"):
            page.add("p", "The code fails here with an error for a wrong type, or a number is too large to work with, so these "
                          "do not count against the new version. Check the ones your callers could cause.")
        for number, each in enumerate(found[:SHOWN_DIFFERENCES], 1):
            page.add("p", f"{number}. The shortest input found that shows it:")
            page.add("code", each["input"])
            page.add("table", (("", each["what"]), (("old", code(each["old"])), ("new", code(each["new"])))))
            page.add("p", f"Which one looks wrong: {SIDES.get(each['side'], each['side'])}; {each['why']}.")
            if each.get("script"):
                page.add("p", "To see it yourself, run this once with each version:")
                page.add("code", each["script"])
        if len(found) > SHOWN_DIFFERENCES:
            page.add("p", f"{len(found) - SHOWN_DIFFERENCES} more are in the JSON output.")


def advice(result: dict) -> str:
    """What helps when nothing says which side is right: often no caller ever passes such an input."""
    if result.get("as_program") or Path(result["path"]).suffix != ".py" or not any(
            each["side"] == "unclear" and each.get("script") for each in result.get("differences", [])):
        return ""
    return ("If no caller passes such an input, say so with a type annotation in both versions: inputs that do not fit "
            "the annotations are not counted.")


def evidence(page: Page, result: dict) -> None:
    page.add("p", headline(result))
    page.add("p", tried(result))
    if result["verdict"] == "no difference found":
        page.add("p", NOT_PROOF)
    differences(page, result)
    page.add("p", advice(result))
    calls = result.get("calls_by_name") or {}
    strength = (result.get("strength") or {}).get("by_definition") or {}
    if calls or (strength and not result.get("as_program")):
        page.add("h3", "What was called")
        names = sorted(calls.keys() | strength.keys(), key=lambda name: -calls.get(name, 0))
        rows = [(f"`{name}`", f"{calls[name]:,}" if name in calls else "only through others",
                 "{} of {}".format(*strength[name]) if name in strength else "none planted") for name in names]
        columns = 3 if strength else 2
        page.add("table", (("function", "calls", "planted faults exposed")[:columns], [row[:columns] for row in rows]))
    missed = (result.get("strength") or {}).get("not_caught") or []
    if missed and result["verdict"] != "different":
        page.add("h3", "Planted faults the inputs did not expose")
        page.add("p", "Some of these change nothing a caller could see. The others show where a real mistake could hide.")
        page.add("table", (("line", "in", "old code", "planted instead"), [
            (each["line"], f"`{each['in']}`", code(each["before"]), code(each["after"]))
            for each in missed[:SHOWN_MISSED]]))
        if len(missed) > SHOWN_MISSED:
            page.add("p", f"{len(missed) - SHOWN_MISSED} more are in the JSON output.")
    speed = result.get("speed")
    if speed and speed.get("cases"):
        page.add("h3", "Speed")
        page.add("p", f"{count(speed['cases'], 'input')} timed, {speed.get('large_inputs', 0)} of them large. All together "
                      f"the old version took {speed['old_seconds']:.3f} s and the new one {speed['new_seconds']:.3f} s; "
                      f"on the input that got worst the new one took {speed['worst_ratio']:.2f} times as long.")
        if result["verdict"] == "slower" and speed.get("worst_input"):
            page.add("code", speed["worst_input"])
    page.add("h3", "Not covered")
    page.add("list", [*gaps(result), PROGRAM_NEVER_SEEN if result.get("as_program") else
                      NEVER_SEEN if Path(result["path"]).suffix == ".py" else SCRIPT_NEVER_SEEN])


def summary_rows(results: list[dict]) -> tuple:
    return (("file", "result", "inputs", "planted faults exposed"), [
        (f"`{each['path']}`", each["verdict"], f"{each.get('inputs', 0):,}", share(each)) for each in results])


def share(result: dict) -> str:
    strength = result.get("strength")
    return f"{strength['caught']} of {strength['planted']}" if strength else "not measured"


def comparison_page(old: str, new: str, results: list[dict], notes: list[str]) -> Page:
    page = Page(f"Comparison of {old} and {new}")
    page.add("p", "Both versions were run side by side on the same generated inputs, and everything a caller can see was "
                  "compared: " + ("output, errors, exit code, files, and speed." if any(
                      each.get("as_program") for each in results) else
                      "results, exceptions, changed arguments and objects, printed text, files, and speed."))
    if not results:
        page.add("p", "No Python, JavaScript or TypeScript file differs in code.")
    if len(results) > 1:
        page.add("table", summary_rows(results))
    for result in results:
        page.add("h2", f"`{result['path']}`")
        evidence(page, result)
    if notes:
        page.add("h2", "Notes")
        page.add("list", notes)
    return page


OUTCOMES = {
    "kept": "Rewritten and committed", "decide": "Needs your decision: the old code looks wrong",
    "rejected": "Rewrite rejected", "refused": "Not tried: a comparison would say too little",
    "impossible": "Left alone", "failed": "Could not be done",
}


def attempt_heading(attempt: dict) -> str:
    return f"`{attempt['name']}` in `{attempt['file']}`"


def run_page(run: dict) -> Page:
    """`run` is what simplify_rewrite.Run.as_dict gives."""
    attempts, page = run["attempts"], Page(f"Simplification of {run['project']}")
    kept = [each for each in attempts if each["outcome"] == "kept"]
    saved = sum(each["lines_before"] - each["lines_after"] for each in kept)
    page.add("p", f"{count(len(attempts), 'part')} looked at, {len(kept)} rewritten in fewer lines and committed: "
                  f"{count(saved, 'line')} of code less. A rewrite was only kept when no generated input that counts showed a "
                  "difference; those on unusual inputs are listed with it.")
    page.add("p", run["stopped"])
    if kept:
        page.add("p", f"The commits are on the branch `{run['branch']}`, one for each part, based on {run['base'][:10]}.")
        page.add("p", NOT_PROOF)
    page.add("table", (("part", "outcome", "lines", "inputs tried"), [
        (attempt_heading(each), OUTCOMES[each["outcome"]],
         f"{each['lines_before']} to {each['lines_after']}" if each.get("lines_after") else each["lines_before"],
         f"{(each.get('result') or {}).get('inputs', 0):,}") for each in attempts]))
    for outcome, title in OUTCOMES.items():
        chosen = [each for each in attempts if each["outcome"] == outcome]
        if chosen:
            page.add("h2", title)
        for each in chosen:
            attempt(page, each)
    page.add("h2", "How this was done")
    page.add("list", [
        f"The code ran {run['ran_in']}.",
        f"The model was asked {count(run['asked'], 'time')}" + (f" and cost ${run['cost_usd']:.2f}" if run["cost_usd"]
                                                               else "") + (
            f"; {run['unpriced']} of these requests came back without a price, so the real cost is not known."
            if run["unpriced"] else "."),
        f"The project's own tests: {run['tests_command']}, before and after each rewrite." if run["tests_command"] else
        "The project's own tests were not run (no --tests command was given).", *run["notes"]])
    return page


def attempt(page: Page, each: dict) -> None:
    page.add("h3", attempt_heading(each))
    page.add("p", each["why"])
    if each.get("commit"):
        page.add("p", f"Commit {each['commit'][:10]}: {each['lines_before']} lines of code before, "
                      f"{each['lines_after']} after.")
    if each.get("tests"):
        page.add("p", each["tests"])
    if each.get("lost_comments"):
        page.add("p", "Comments that are gone: " + "; ".join(code(text) for text in each["lost_comments"]) + ".")
    if each.get("patch"):
        page.add("code", each["patch"])
    if each.get("result") and each["outcome"] != "impossible":
        evidence(page, each["result"])


def commit_message(attempt: dict) -> str:
    result = attempt["result"]
    body = [f"{attempt['lines_before']} lines of code before, {attempt['lines_after']} after.", tried(result)]
    speed = result.get("speed")
    if speed and speed.get("cases"):
        body.append(f"On the timed input that got worst it takes {speed['worst_ratio']:.2f} times as long.")
    if attempt.get("tests"):
        body.append(attempt["tests"])
    body += [line.replace("`", "") for line in gaps(result)]
    unusual = result.get("on_unusual_inputs") or []
    if unusual:
        body.append(f"Differs on {count(len(unusual), 'kind')} of input the code was probably not made for, for example "
                    f"{cut(unusual[0]['input'], 150)}: {cut(unusual[0]['old'], 80)} before, {cut(unusual[0]['new'], 80)} "
                    "now.")
    body.append(NOT_PROOF)
    return f"simplify {attempt['name']} in {attempt['file']}\n\n" + "\n\n".join(filter(None, body)) + "\n"


# ---- for other tools and the terminal


def findings(result: dict) -> list[dict]:
    """The findings format the other tools share."""
    found = []
    for each in result.get("differences", []):
        key = hashlib.sha256(f"{result['path']}{each['input']}{each['what']}".encode()).hexdigest()[:12]
        script = each.get("script")
        suffix = Path(result["path"]).suffix
        command = each.get("run_with") or (["python3", "repro.py"] if suffix == ".py" else ["node", "repro.mjs"])
        name = command[1]
        found.append({
            "id": f"simplify-{key}", "title": f"{each.get('target') or result['path']} behaves differently",
            "severity": "low" if each["side"] == "old" else "high", "file": result["path"],
            "line": result.get("lines", {}).get(each.get("target"), 1),
            "why": f"{cut(each['input'])}: {each['what']} was {cut(each['old'])} and is now {cut(each['new'])}. "
                   f"{SIDES.get(each['side'], each['side'])} looks wrong: {each['why']}." if each["side"] != "unclear" else
                   f"{cut(each['input'])}: {each['what']} was {cut(each['old'])} and is now {cut(each['new'])}.",
            "proof": {"files": {name: script} if script else {}, "command": command if script else [],
                      "output_head": each["new"], "output_base": each["old"], "status": "proven"}})
    if result["verdict"] == "slower":
        found.append({
            "id": f"simplify-{hashlib.sha256(result['path'].encode()).hexdigest()[:12]}-slow",
            "title": f"{result['path']} got slower", "severity": "medium", "file": result["path"], "line": 1,
            "why": ": ".join(filter(None, (result["reason"], cut(result["speed"].get("worst_input", ""))))), "proof": {
                "files": {}, "command": [], "output_head": f"{result['speed']['worst_times'][1]} s",
                "output_base": f"{result['speed']['worst_times'][0]} s", "status": "proven"}})
    return found


def terminal(result: dict) -> str:
    lines = [f"{result['path']}: {headline(result)}"]
    for each in result.get("differences", [])[:5]:
        lines += ["", *(f"    {text}" for text in each["input"].splitlines()),
                  f"      {each['what']}, old: {line(each['old'])}", f"      {each['what']}, new: {line(each['new'])}"]
        if each["side"] != "unclear":
            lines.append(f"      looks wrong: {SIDES[each['side']]}; {each['why']}")
    if result["verdict"] == "slower" and result["speed"].get("worst_input"):
        lines += ["", f"    {cut(result['speed']['worst_input'])}"]
    if hint := advice(result):
        lines += ["", f"  {hint}"]
    more = len(result.get("differences", [])) - 5
    if more > 0:
        lines.append(f"\n    {more} more; see --report or --json")
    unusual = result.get("on_unusual_inputs") or []
    if unusual:
        lines += ["", f"  {count(len(unusual), 'more difference')} only on inputs the code was probably not made for, not "
                      "counted; for example:", *(f"    {text}" for text in unusual[0]["input"].splitlines()[:SHOWN_LINES])]
    said = tried(result)
    lines += ["", f"  {said}"] if said else []
    if result["verdict"] == "no difference found":
        lines += [f"  {NOT_PROOF}"]
    lines += [f"  {text}" for text in gaps(result)]
    return "\n".join(lines)


def run_text(run: dict) -> str:
    lines = []
    for each in run["attempts"]:
        lines += [f"{each['file']}: {each['name']}", f"  {OUTCOMES[each['outcome']]}. {each['why']}"]
        if each["outcome"] == "kept":
            lines.append(f"  {each['lines_before']} lines of code before, {each['lines_after']} after. {tried(each['result'])}")
        lines.append("")
    kept = [each for each in run["attempts"] if each["outcome"] == "kept"]
    if kept:
        lines += [f"{count(len(kept), 'commit')} on the branch {run['branch']}. {NOT_PROOF}",
                  f"Look at them with: git log -p {run['base'][:10]}..{run['branch']}"]
    else:
        lines.append("Nothing was changed." if run["attempts"] or run["stopped"] else
                     "Nothing was changed: no Python, JavaScript or TypeScript code of a size worth simplifying found.")
    if run["stopped"]:
        lines.append(run["stopped"])
    lines.append(f"All results, and the patches that were not committed: {run['records']}")
    return "\n".join(lines)


def ranking(parts: list, most: int = 25) -> str:
    if not parts:
        return "No Python, JavaScript or TypeScript code of a size worth simplifying found."
    lines = ["lines  could save  safety  part"]
    for each in parts[:most]:
        lines.append(f"{each.lines:5}  {'~' + str(each.saves) if each.saves else '?':>10}  {each.safety:6}  "
                     f"{each.file}:{each.line} {each.name}")
        lines += [f"{'':27}line {hint.line}: {hint.what}" for hint in each.hints[:3]]
        if each.reasons and each.safety != "high":
            lines.append(f"{'':27}harder to check: {'; '.join(each.reasons)}")
    if len(parts) > most:
        lines.append(f"... and {len(parts) - most} more (all of them with --json)")
    lines += ["", "\"could save\" counts lines from patterns a reader would point at. It orders the list; it is no promise. "
                  "\"?\" means no such pattern was found."]
    return "\n".join(lines)


def ranking_page(project: str, parts: list) -> Page:
    page = Page(f"Where {project} could be simpler")
    page.add("p", f"{count(len(parts), 'part')}, the most promising first. \"Could save\" counts lines from patterns a "
                  "reader would point at; it orders the list and is no promise. Safety says how well a comparison of old "
                  "and new code can work there.")
    page.add("table", (("part", "lines", "could save", "safety", "signs"), [
        (f"`{each.name}` in `{each.file}`:{each.line}", each.lines, each.saves or "no sign found", each.safety,
         "; ".join([*(f"line {hint.line}: {hint.what}" for hint in each.hints[:4]), *each.reasons])) for each in parts]))
    return page


def save(page: Page, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page.html() if path.suffix.lower() in (".html", ".htm") else page.markdown(), encoding="utf-8")

