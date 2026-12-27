"""Which advisories are worth a developer's time. Standard library, no model.

Only advisories come here, never a blocking finding. `worth_saying` drops the matches of a rule that
eval/precision/ showed people leave alone (a smoke test without an assertion, `|| true` after grep);
`joined` turns many repeats of lint advice in a file into one line; `first_things_first` puts the
rules people act on ahead of the others, so a cut at `max_findings` loses the least.
"""
from __future__ import annotations

import ast
import re
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from typing import TypeVar

FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
COMMENT = {"python": "#", "bash": "#", "ruby": "#", "lua": "--"}
ASSERTION = re.compile(r"_?(?:assert|expect|check|verify|validate|raises|warns|fail)")
Placed = TypeVar("Placed", bound=ast.stmt | ast.expr | ast.excepthandler)


def comment_of(line: str, mark: str) -> str:
    """What follows `mark` outside a string."""
    quote = ""
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "\"'`":
            quote = ch
        elif line.startswith(mark, i) and (i == 0 or line[i - 1] != ":"):
            return line[i + len(mark):]
        i += 1
    return ""


@dataclass
class Place:
    """The changed file a finding points into."""
    path: str
    lang: str | None
    lines: list[str]
    added: dict[int, str]
    removed: int           # number of lines the change took out
    test: bool
    limit: int             # `large_file_lines`

    @cached_property
    def tree(self) -> list[ast.AST]:
        try:
            with warnings.catch_warnings():  # an odd escape in the file is not this tool's message
                warnings.simplefilter("ignore")
                return list(ast.walk(ast.parse("\n".join(self.lines))))
        except (SyntaxError, ValueError, RecursionError):
            return []

    def line(self, n: int) -> str:
        return self.lines[n - 1] if 0 < n <= len(self.lines) else ""

    @cached_property
    def held(self) -> dict[tuple[type, ...], dict[int, ast.AST]]:
        return {}

    def around(self, n: int, kinds: tuple[type[Placed], ...]) -> Placed | None:
        """The innermost node of `kinds` that holds line n."""
        if kinds not in self.held:  # one walk for the file, not one for each finding
            by_line = self.held[kinds] = {}
            for x in sorted((x for x in self.tree if isinstance(x, kinds)), key=lambda x: x.lineno, reverse=True):
                for k in range(x.lineno, (x.end_lineno or x.lineno) + 1):
                    by_line.setdefault(k, x)
        return self.held[kinds].get(n)

    @cached_property
    def tried(self) -> dict[ast.AST | None, ast.Try]:
        """The `try` of each `except`."""
        return {h: t for t in self.tree if isinstance(t, ast.Try) for h in t.handlers}

    @cached_property
    def cells(self) -> bool:
        """A script that a notebook program shows cell by cell."""
        return self.lang == "python" and any(CELL.match(t) for t in self.lines)

    @cached_property
    def by_a_tool(self) -> bool:
        return any(BY_A_TOOL.search(t[:500]) and re.match(r"\s*(?:[#*;]|//|/\*|<!--|--)", t) for t in self.lines[:20])

    def comment(self, n: int) -> str:
        return comment_of(self.line(n), COMMENT.get(self.lang or "", "//")).strip()

    def explained(self, n: int) -> bool:
        """A comment of three words or more on the line, or alone on the one above."""
        above = self.comment(n - 1) if n > 1 and self.line(n - 1).strip().startswith(("#", "//", "--")) else ""
        return len(self.comment(n).split()) > 2 or len(above.split()) > 2


# --------------------------------------------------------------------------- one question per rule: is this match one people leave alone?

UNFINISHED = re.compile(r"not\s+(?:yet\s+)?(?:been\s+)?implemented|\byet\b|\blater\b|\bsoon\b|todo|placeholder|unfinished", re.I)


def stub_is_a_refusal(p: Place, n: int) -> bool:
    """`raise NotImplementedError` that asks a subclass for the method or refuses an input, not unfinished work."""
    if "NotImplementedError" not in p.line(n):
        return False
    raised = p.around(n, (ast.Raise,))
    said = " ".join(c.value for c in ast.walk(raised) if isinstance(c, ast.Constant) and isinstance(c.value, str)) if raised else ""
    if said:
        return not UNFINISHED.search(said)
    return p.around(n, (ast.ClassDef,)) is not None


SMOKE = re.compile(r"import|smoke|(?:does|should|must|will)[ _]?(?:not|n'?t)[ _](?:raise|crash|throw|fail|error|panic)|"
                   r"no[ _](?:error|crash|exception)|without[ _](?:error|crash|raising|exception)|doesnt|noop|no_op|runs|benchmark|perf", re.I)


def test_means_no_crash(p: Place, n: int) -> bool:
    """A test that says it only has to run, or a function that no runner collects."""
    fn = p.around(n, FUNCS)
    if not p.test:
        return True
    if fn is None:
        return False
    end = fn.end_lineno or fn.lineno
    said = " ".join([fn.name, ast.get_docstring(fn) or "", *(p.comment(k) for k in range(fn.lineno, end + 1))])
    return bool(SMOKE.search(said))


def is_assertion(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return isinstance(node, ast.Assert)
    return bool(ASSERTION.match(getattr(node.func, "attr", "") or getattr(node.func, "id", "")))


def swallow_is_cleanup(p: Place, n: int) -> bool:
    """An `except` around no assertion cannot hide a failed one."""
    if p.lang != "python":
        return False
    tried = p.tried.get(p.around(n, (ast.ExceptHandler,)))
    return tried is not None and not any(is_assertion(x) for s in tried.body for x in ast.walk(s))


def fallback_is_the_answer(p: Place, n: int) -> bool:
    """A named exception, or a yes-or-no question answered with no."""
    end = next((k for k in range(n, min(n + 8, len(p.lines)) + 1) if re.search(r"\breturn\b", p.line(k))), n)
    if re.search(r"\breturn\s+false\b", p.line(end), re.I):
        return True
    handler = p.around(n, (ast.ExceptHandler,)) if p.lang == "python" else None
    if handler is None or handler.type is None:
        return False
    caught = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return not any(getattr(c, "id", "") in ("Exception", "BaseException") for c in caught)


def words_are_about_the_product(p: Place, n: int) -> bool:
    """`placeholder` as the text or box of a user interface, and `should work` as what a test expects."""
    said = p.comment(n) or p.line(n)
    hedges = re.findall(r"for now|for simplicity|should work|placeholder|\bversion\b|rest of|remaining|\byou\b", said, re.I)
    if any(h.lower() not in ("should work", "placeholder") for h in hedges):
        return False
    if re.search("should work", said, re.I) and not p.test:
        return False
    return not re.search(r"\b(?:just|only|is|as|return(?:s|ing)?)\s+(?:an?\s+)?placeholder\b"
                         r"|\bplaceholder\s+(?:implementation|logic|function|code|until|for\s+(?:future|actual|real))", said, re.I)


def in_a_long_string(p: Place, n: int) -> bool:
    """Line n is inside a string of several lines, such as a prompt with an example in it."""
    held = p.around(n, (ast.Constant, ast.JoinedStr))
    return held is not None and held.lineno < n <= (held.end_lineno or 0)


def emoji_is_in_a_string(p: Place, n: int) -> bool:
    return in_a_long_string(p, n) or p.comment(n).isascii() and not p.line(n).lstrip().startswith(("*", "/*", "{/*", "<!--", "//", "#"))


SENDS = re.compile(r"\.(?:send|try_send|send_\w+|focus|\w*write\w*|flush|kill|start_kill|notify\w*|set_\w+|abort|try_init|init|execute|emit|close)\s*\(")


def discard_is_usual(p: Place, n: int) -> bool:
    """A best-effort call whose failure has nobody to tell, or one a comment explains."""
    return p.test or p.explained(n) or bool(SENDS.search(p.line(n))) and p.lang == "rust" \
        or bool(re.search(r"=\s*(?:fmt\.Fprint|\w+(?:\.\w+)*\.(?:Close|Flush|Sync|Write\w*)\()", p.line(n))) and p.lang == "go"


# These answer "found nothing" or "was not running" with a failure.
NO_MATCH = re.compile(r"\b(?:grep|egrep|rg|diff|cmp|read|expr|kill|pkill|killall|umount|unset|deactivate|command\s+-v|which|type"
                      r"|git\s+(?:worktree|branch\s+-D|remote\s+remove)|docker\s+(?:rm|stop|kill|logs|compose\s+down|network\s+rm))\b")


CLEARS_AWAY = re.compile(r"\b(?:rm\s+-\w*f|rmdir|delete(?:-\w+)*)\b")


def shell_failure_is_usual(p: Place, n: int) -> bool:
    kept = re.search(r"\$\(.*\|\|\s*(?:true|:)\s*\)", p.line(n))  # the output is kept, so the script can look at it
    return p.explained(n) or bool(kept or NO_MATCH.search(p.line(n)) or CLEARS_AWAY.search(p.line(n)))


def reads_one_member(p: Place, n: int) -> bool:
    """`(x as any).name`: the types of a library leave the member out, and the cast goes no further."""
    return p.test or bool(re.search(r"\(\s*[\w$.?!]+ as any\s*\)\s*(?:\??\.|\[)", p.line(n)))


def file_was_already_large(p: Place, n: int) -> bool:
    """A small edit of a large file: it did not make the file large and cannot be asked to split it."""
    total, grown = len(p.lines), len(p.added) - p.removed
    return not (total - grown <= p.limit or grown >= 200 or grown >= total * 0.1)


def dependency_is_not_a_choice(p: Place, n: int) -> bool:
    """Types of a package that is there, a package of this repository, or one that came with another."""
    return bool(re.search(r"//\s*indirect|[\"']@types/|[\"'](?:file|link|workspace|portal):", p.line(n)))


CELL = re.compile(r"# (?:%%|In\[|COMMAND ---|Databricks notebook source)")


def shown_by_a_notebook(p: Place, n: int) -> bool:
    """A value alone on a line of a notebook cell: the notebook shows it."""
    fn = p.around(n, FUNCS)
    if fn is None:
        return p.cells
    marks = [d.func if isinstance(d, ast.Call) else d for d in fn.decorator_list]
    return any(isinstance(m, ast.Attribute) and m.attr == "cell" for m in marks)


LEAVE_ALONE: dict[str, Callable[[Place, int], bool]] = {
    "stub-added": stub_is_a_refusal,
    "py-stub-body": lambda p, n: p.path.endswith(".pyi"),
    "py-test-no-assert": test_means_no_crash,
    "assert-swallowed": swallow_is_cleanup,
    "py-except-fallback": fallback_is_the_answer,
    "js-catch-fallback-typescript": fallback_is_the_answer,
    "js-catch-fallback-tsx": fallback_is_the_answer,
    "js-catch-fallback-javascript": fallback_is_the_answer,
    "hedge-comment": words_are_about_the_product,
    "emoji-comment": emoji_is_in_a_string,
    "ts-as-any": reads_one_member,
    "ruff:B018": lambda p, n: p.test or shown_by_a_notebook(p, n),
    "rs-let-underscore-call": discard_is_usual,
    "go-blank-call": discard_is_usual,
    "sh-or-true": shell_failure_is_usual,
    "sh-swallow-stderr": shell_failure_is_usual,
    "file-too-large": file_was_already_large,
    "dependency-added": dependency_is_not_a_choice,
}
FALLBACKS = re.compile(r"^(?:py-except-fallback|js-catch-fallback)")


# The words code generators put at the top of what they write.
BY_A_TOOL = re.compile(r"@generated\b|\bauto(?:matically)?[- ]?generated\b|\bgenerated by\b.*\bdo not (?:edit|modify)|"
                       r"\bcode generated\b.*\bdo not edit", re.I)


def worth_saying(rule: str, n: int, place: Place, blocked: set[int]) -> bool:
    """`blocked`: the lines of this file with a blocking finding, which already says a fallback hides an error."""
    if FALLBACKS.match(rule) and blocked & set(range(n, n + 4)):
        return False
    if len(place.line(n)) > 1000:  # a packed file, not one people write
        return False
    check = LEAVE_ALONE.get(rule)
    return check is None or not check(place, n)


# --------------------------------------------------------------------------- many repeats, one line

REPEATS = 3


def joined(findings: list) -> list:
    """`findings` with repeats of lint advice in one file as one finding, because each is one decision and one
    command: every style code that ruff can fix itself together, any other code from three times on. So are the
    new dependencies of one manifest. `also` keeps the other lines."""
    groups: dict[tuple[str, str], list] = {}

    def key(f) -> tuple[str, str]:
        return ("" if fixes_itself(f) and STYLE.match(f.rule) else f.rule), f.file

    for f in findings:
        if f.tool == "ruff" and f.sev == "warn":
            groups.setdefault(key(f), []).append(f)
        elif f.rule == "dependency-added" and f.sev == "warn":
            groups.setdefault((f.rule, f.file), []).append(f)
    out = []
    for f in findings:
        same = groups.get(key(f), []) if f.sev == "warn" else []
        if f.rule == "dependency-added" and len(same) > 1:
            if f is same[0]:
                f.also = [x.line for x in same[1:]]
                f.msg = f"new dependencies {', '.join(f'`{x.text}`' for x in same)}"
                f.hint = "each is the owner's call: name them in your report, or reuse what is there"
                out.append(f)
            continue
        if len(same) < (2 if fixes_itself(f) else REPEATS):
            out.append(f)
        elif f is same[0]:
            codes = list(dict.fromkeys(x.rule.removeprefix("ruff:") for x in same))
            f.also = [x.line for x in same[1:]]
            f.msg = (f"{f.msg} (and {len(f.also)} more in this file)" if len(codes) == 1 else
                     f"{len(same)} places break the lint rules {', '.join(codes)}, and ruff can fix them all")
            if fixes_itself(f):
                f.hint = f"run `ruff check --select {','.join(codes)} --fix {f.file}`"
            out.append(f)
    return out


def fixes_itself(f) -> bool:
    return bool(getattr(f, "fix", False))


# --------------------------------------------------------------------------- what to read first

# How often people changed the flagged line, on the open repositories (eval/precision/README.md), in three
# steps. Where there were too few matches to count, the step is a judgement: 2 means the code does not do
# what it says, 0 means a matter of style.
WORTH = {
    "assert-swallowed": 2, "py-test-no-assert": 2,
    "ruff:F841": 2, "ruff:F821": 2, "ruff:ERA001": 2, "ruff:T100": 2, "ruff:RUF006": 2, "ruff:S113": 2,
    "file-too-large": 0, "function-growth": 0, "thin-wrapper": 0, "single-impl-trait": 0,
}
STYLE = re.compile(r"^ruff:(?:I|UP|LOG|PLR(?!0124)|B9|RET|SIM|ARG|C901|T20|PIE|FA|Q|E|W|D|N|COM|ANN|PT|PTH|TRY|EM)\d*")


def first_things_first(findings: list) -> list:
    """`findings` with the advisories people act on ahead of matters of style; otherwise in the order given."""
    return sorted(findings, key=lambda f: (f.sev != "block", -WORTH.get(f.rule, 0 if STYLE.match(f.rule) else 1)))
