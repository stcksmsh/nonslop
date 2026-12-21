"""Deny hand-written CI polling (R1): `gh ... --watch`, a loop that sleeps between CI reads, and a
foreground sleep. Each poll is a turn or a screen of output in the agent's context, while
`nonslop ci <pr>` waits in one background command.

guard.py parses the command and passes the parser in; this module only judges what it returns.
"""
from __future__ import annotations

import importlib
import re

SH = importlib.import_module("shellcmd")  # guard.py put slopstop on the path

LIMIT = 5  # seconds a foreground sleep may take
UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
CI_PATH = re.compile(r"(?:^|/)(?:check-runs|check-suites|status|statuses|actions/runs)(?=/|\?|$)")
# options of `gh pr checks|view` and `gh run list|view|watch` whose next word is their value
GH_VALUED = {"-R", "--repo", "-i", "--interval", "-q", "--jq", "--json", "-t", "--template", "-L", "--limit", "-b",
             "--branch", "-w", "--workflow", "-j", "--job", "-s", "--status", "-c", "--commit", "-e", "--event",
             "-u", "--user", "-a", "--attempt"}
FALSE = {"0", "f", "F", "false", "FALSE", "False"}
# a loop keyword, or `done`, as a word of its own
LOOP_WORD = re.compile(r"(?<![\w$./-])(while|until|for|done)(?![\w./=-])")
BEFORE_COMMAND = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "time"}
MARK = "NONSLOP\x00LOOP"
CLOSERS = {"}", "done", "fi", "esac"}
BACKGROUND = "with run_in_background: true"


def gh_words(argv: list[str], api_valued: set[str]) -> list[str]:
    """The words of a `gh` call that are not options or their values."""
    words, skip = [], False
    for arg in argv[1:]:
        if skip:
            skip = False
        elif arg.startswith("-") and len(arg) > 1:
            # under `pr`, `-w` (--web) and `-c` (--comments) are switches; `run list` gives them values
            switches = {"-w", "-c"} if words[:1] == ["pr"] else set()
            valued = api_valued if words[:1] == ["api"] else GH_VALUED - switches
            skip = arg in valued
        else:
            words.append(arg)
    return words


def ci_read(simple, api_valued: set[str]) -> tuple[str, str | None] | None:
    """(`pr` or `run`, the number the command names) for a `gh` call that reads CI state."""
    if simple.prog != "gh":
        return None
    words = gh_words(simple.argv, api_valued)
    group, sub, target = [*words, "", "", ""][:3]
    if group == "pr" and sub in ("checks", "view"):
        number = re.fullmatch(r"#?(\d+)|https://\S+/pull/(\d+)\S*", target)
        return "pr", number and (number[1] or number[2])
    if group == "run" and sub in ("list", "view"):
        return "run", target if sub == "view" and target.isdigit() else None
    if group == "api" and any(CI_PATH.search(word) for word in words[1:]):
        return "run", None
    return None


def watching(argv: list[str]) -> bool:
    """Whether the last `--watch` option of a gh call is on."""
    on = False
    for arg in argv:
        name, eq, value = arg.partition("=")
        if name == "--watch":
            on = not eq or value not in FALSE
    return on


def sleeps(simple) -> float | None:
    """Seconds a `sleep` command waits; None for another program. An operand the shell fills in
    (a variable or a substitution) counts as endless."""
    if simple.prog != "sleep":
        return None
    total = 0.0
    for arg in simple.argv[1:]:
        if match := re.fullmatch(r"(\d+(?:\.\d*)?|\.\d+)([smhd]?)", arg):
            total += float(match[1]) * UNITS[match[2]]
        elif not arg or "$" in arg or arg in ("inf", "infinity"):
            total = float("inf")
    return total


def watched(argv: list[str]) -> str:
    """The shell command `watch` runs over and over."""
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        i += 2 if argv[i] in ("-n", "--interval", "-q", "--equexit") else 1
        if argv[i - 1] == "--":
            break
    return " ".join(argv[i:])


def at_command_start(prefix: str) -> bool:
    """Whether a word written right after `prefix` is a command name or keyword of this text: not inside
    quotes, a comment, a heredoc or a substitution, and not an argument."""
    tokens = SH._lex(prefix + MARK)[0]
    if not tokens or tokens[-1] != ("w", MARK):
        return False
    before = len(tokens) - 2
    while before >= 0 and tokens[before][0] == "w" and tokens[before][1] in BEFORE_COMMAND:
        before -= 1
    return before < 0 or tokens[before][0] == "o" and tokens[before][1] in SH.SEPARATORS


def loops(texts: list[str], shell_body) -> list[str]:
    """The source of every `for`, `while` and `until` loop in `texts`, their substitutions and the
    scripts they hand to a shell."""
    found, todo, seen = [], list(texts), set()
    while todo:
        text = todo.pop()
        if text in seen:
            continue
        seen.add(text)
        todo += SH._lex(text)[1]
        todo += [body for simple in SH.parse(text) if (body := shell_body(simple)) is not None]
        starts = []
        for match in LOOP_WORD.finditer(text):
            if not at_command_start(text[:match.start()]):
                continue
            if match[1] != "done":
                starts.append(match.start())
            elif starts:
                found.append(text[starts.pop():match.end()])
    return found


def poll_reason(reads: list[tuple[str, str | None]]) -> str:
    number = next((n for kind, n in reads if kind == "pr" and n), None)
    reason = f"Do not poll CI by hand: run `nonslop ci {number or '<pr>'}` {BACKGROUND} and wait for its notification."
    if number:
        return reason
    run = next((n for kind, n in reads if kind == "run" and n), "<run-id>")
    return reason + f" For a run that has no pull request (the default branch), run `gh run watch {run}` the same way."


def watch_reason(simple, background: bool, api_valued: set[str]) -> str | None:
    """A `gh` call that itself waits: `pr checks --watch`, or `run watch` in the foreground."""
    if simple.prog != "gh":
        return None
    group, sub, target = [*gh_words(simple.argv, api_valued), "", "", ""][:3]
    if group == "pr" and sub == "checks" and watching(simple.argv):
        return poll_reason([ci_read(simple, api_valued)])
    if group == "run" and sub == "watch" and not background:
        run = target if target.isdigit() else "<run-id>"
        return (f"Run `gh run watch {run}` {BACKGROUND}, not in the foreground. "
                "For a pull request, run `nonslop ci <pr>` that way.")
    return None


def sleep_reason(simples: list, reads: list, shell_body) -> str | None:
    """A foreground sleep beside a CI read, or on its own."""
    if reads and any((sleeps(s) or 0) > LIMIT for s in simples):
        return poll_reason(reads)
    # `bash -c 'sleep 30'` is only a sleep too; the `}` of a group is no command
    ran = [s for s in simples if s.argv and s.prog not in CLOSERS and shell_body(s) is None]
    waits = [sleeps(s) for s in ran]
    if ran and None not in waits and any(LIMIT < w < float("inf") for w in waits):
        return (f"A foreground sleep only holds the turn: run it {BACKGROUND}, "
                "or to wait for CI run `nonslop ci <pr>` that way.")
    return None


def reason(command: str, scripts: list[str], background: bool, read, shell_body, api_valued: set[str]) -> str | None:
    """Why `command` is refused as CI polling, or None. `read` gives the simple commands of a text and
    `scripts` are the heredoc scripts the command runs."""
    def commands(text: str) -> tuple[list, list]:
        """The commands of `text`, and those that `watch` repeats."""
        simples = read(text)
        repeated = [s for simple in simples if simple.prog == "watch" for s in read(watched(simple.argv))]
        return simples + repeated, repeated

    def reads_of(simples: list) -> list[tuple[str, str | None]]:
        return [hit for simple in simples if (hit := ci_read(simple, api_valued))]

    texts = [command, *scripts]
    parsed = [commands(text) for text in texts]
    simples = [s for found, _ in parsed for s in found]
    if hit := next(filter(None, (watch_reason(s, background, api_valued) for s in simples)), None):
        return hit
    if reads := reads_of([s for _, repeated in parsed for s in repeated]):
        return poll_reason(reads)
    for loop in loops(texts, shell_body):
        inside = commands(loop)[0]
        if (reads := reads_of(inside)) and any(sleeps(s) is not None for s in inside):
            return poll_reason(reads)
    return None if background else sleep_reason(simples, reads_of(simples), shell_body)
