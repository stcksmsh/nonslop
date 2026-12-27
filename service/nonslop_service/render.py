"""The Markdown posted to GitHub. The service and the GitHub Action share it, so it imports only the standard library.

Titles and explanations come from a model that read the pull request, so they are escaped: they cannot mention people,
make links or load pictures.
"""
import re
import shlex
from collections.abc import Callable
from typing import NamedTuple

LIMIT = 60_000
SPECIAL = re.compile(r"([\\*_{}\[\]()#!|~<>&$])")
CODE_SPAN = re.compile(r"(`[^`\n]+`)")
SHOWS = {"proven": "This command fails with the pull request and passes without it",
         "new-code": "This command fails with the pull request and passes with the suggested fix. The code is new, so there is "
                     "no old version to compare with"}


def prose(value: str) -> str:
    """Escapes everything but `code spans`, in which GitHub neither mentions nor links."""
    parts = CODE_SPAN.split(value)
    for index in range(0, len(parts), 2):
        plain = SPECIAL.sub(r"\\\1", parts[index].replace("`", "'"))
        parts[index] = plain.replace("://", ":\u200b//").replace("www.", "www\u200b.").replace("@", "@\u200b")
    return "".join(parts)


def fence(value: str, language: str = "") -> str:
    ticks = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", value)), default=0))
    return f"{ticks}{language}\n{value}\n{ticks}"


def code(value: str) -> str:
    return f"`{value.replace('`', '')}`"


def cut(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit] + "\n(cut, too long for GitHub)"


def folded(title: str, body: str) -> str:
    return f"<details><summary>{title}</summary>\n\n{body}\n</details>"


def count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def finding_body(finding: dict, footer: str = "") -> str:
    """Every part is cut on its own, so no fence or <details> is left open."""
    proof = finding["proof"]
    blocks = [f"**{prose(finding['title'])}** ({finding['severity']})", prose(finding["why"])]
    if proof["command"]:
        command = fence(cut(shlex.join(proof["command"]), 4000), "sh")
        blocks.append(f"{SHOWS[proof['status']]}:\n\n{command}")
    if proof["files"]:
        share = 24_000 // len(proof["files"])
        blocks.append(folded("The test", "\n\n".join(f"{code(path)}\n\n{fence(cut(body, share))}"
                                                     for path, body in proof["files"].items())))
    if proof["output_head"]:
        blocks.append(folded("What it printed", fence(cut(proof["output_head"], 6000))))
    if finding.get("fix"):
        blocks.append(folded("Suggested fix", fence(finding["fix"])))
    return "\n\n".join(filter(None, [*blocks, footer]))


class Outcome(NamedTuple):
    conclusion: str  # as GitHub's checks name it
    title: str


def outcome(state: str, bugs: int, recheck: bool = False, stopped: bool = False) -> Outcome:
    """What an ended review says about its pull request, everywhere: comment, check, dashboard and Action.

    A bug that was proven keeps failing until a run shows it fixed, whatever became of the review. Only a whole review
    that looked for bugs and finished may give an all-clear.
    """
    done = state == "done"
    if bugs:
        return Outcome("failure", count(bugs, "proven bug") if done and not recheck else
                       f"{count(bugs, 'earlier bug')} still there" if done else f"{count(bugs, 'earlier bug')} not shown fixed")
    if done and stopped:
        return Outcome("neutral", "The review did not finish")
    if done and recheck:
        return Outcome("neutral", "No earlier bug is left")
    if done:
        return Outcome("success", "No proven bugs")
    return {"cancelled": Outcome("cancelled", "Review stopped"), "skipped": Outcome("neutral", "Not reviewed")}.get(
        state, Outcome("neutral", "The review could not run"))


def place(bug: dict) -> str:
    return code(f"{bug['file']}:{bug['line']}" if bug["line"] else bug["file"])


def listing(bugs: list[dict], most: int = 40) -> str:
    lines = [f"- {place(bug)} {prose(bug['title'])} ({bug['severity']})" for bug in bugs[:most]]
    return "\n".join([*lines, f"- and {len(bugs) - most} more"] if len(bugs) > most else lines)


def summary(bugs: list[dict], unproven: list[dict], fixed: int = 0, stopped: str = "", notes: list[str] | None = None) -> str:
    """The text of the check: what is proven now, what got fixed, and what the engine suspects but could not prove."""
    blocks = [f"This review did not finish: {prose(stopped)}. What is below was finished."] if stopped else []
    blocks.append(listing(bugs) if bugs else "No bug was proven until then." if stopped else
                  "Nothing in this pull request could be shown to break.")
    if fixed:
        blocks.append(f"{count(fixed, 'earlier bug')} of this pull request no longer {'fails' if fixed == 1 else 'fail'}.")
    if unproven:
        blocks.append(folded(f"{count(len(unproven), 'suspicion')} without proof", listing(unproven)))
    blocks += [prose(note) for note in notes or ()]
    return "\n\n".join(blocks)


def review(bugs: list[dict], lines: dict[str, set[int]], marker: str,
           footer: Callable[[dict], str]) -> tuple[str, list[dict]]:
    """The review's text and its inline comments. A bug on a line GitHub takes no comment on goes into the text."""
    inline, text = [], [f"**{count(len(bugs), 'proven bug')}** in this pull request. Each one comes with a command that shows it."]
    left = 0
    for bug in bugs:
        body = finding_body(bug, footer(bug))
        if bug["line"] in lines.get(bug["file"], ()):
            inline.append({"path": bug["file"], "line": bug["line"], "side": "RIGHT", "body": body})
        elif sum(map(len, text)) + len(body) < LIMIT:
            text.append(f"{place(bug)}\n\n{body}")
        else:
            left += 1
    if left:
        text.append(f"{count(left, 'more bug')} did not fit here; the check lists all of them.")
    return "\n\n".join([*text, marker]), inline
