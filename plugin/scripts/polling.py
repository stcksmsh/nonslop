"""Deny hand-written CI polling (R1): `gh ... --watch`, a loop that sleeps between CI reads, and a
foreground sleep. Each poll is a turn or a screen of output in the agent's context, while
`nonslop ci <pr>` waits in one background command.

guard.py parses the command and passes the parser in; this module only judges what it returns.
"""
from __future__ import annotations

import functools
import importlib
import re
import time
from collections import Counter

SH = importlib.import_module("shellcmd")  # guard.py put slopstop on the path

LIMIT = 5  # seconds a foreground sleep may take
BUDGET = 3  # seconds the whole polling check may take before it gives up
UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
CI_PATH = re.compile(r"(?:^|/)(?:commits/[^?]*/(?:status|statuses)|check-runs|check-suites|actions/runs"
                     r"|actions/workflows/[^/?]+/runs)(?=/|\?|$)")
API_REPO = re.compile(r"(?:https://api\.github\.com)?/?repos/([^/{}:$]+/[^/{}?$]+)/")
PULL_URL = re.compile(r"https://([^/\s]+)/([^/\s]+/[^/\s]+)/pull/\d+\S*")
FOR_VAR = re.compile(r"for\s+([A-Za-z_]\w*)\s+in\b")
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


def named_repo(simple, words: list[str]) -> str | None:
    """The repository a gh call names itself: `-R`, a pull request or API URL, or `GH_REPO=`."""
    args = simple.argv[1:]
    for i, arg in enumerate(args):
        if arg in ("-R", "--repo") and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith("--repo="):
            return arg.removeprefix("--repo=")
        if arg.startswith("-R") and len(arg) > 2:
            return arg[2:].removeprefix("=")
    for word in words[1:]:
        if url := PULL_URL.fullmatch(word):
            return url[2] if url[1] == "github.com" else f"{url[1]}/{url[2]}"
        if words[0] == "api" and (found := API_REPO.match(word)):
            return found[1]
    return simple.env.get("GH_REPO")


def writes(argv: list[str]) -> bool:
    """Whether a `gh api` call sends something instead of reading."""
    method, fields = None, False
    for i, arg in enumerate(argv):
        if arg in ("-X", "--method") and i + 1 < len(argv):
            method = argv[i + 1]
        elif given := re.match(r"(?:-X=?|--method=)(.+)", arg):
            method = given[1]
        elif re.match(r"-[fF]|--(?:raw-)?field\b|--input\b", arg):
            fields = True
    return method.upper() != "GET" if method else fields


def ci_read(simple, api_valued: set[str]) -> tuple[str, str | None, str | None] | None:
    """(`pr` or `run`, the number the command names, the repository it names) for a `gh` call that
    reads CI state."""
    if simple.prog != "gh" or "--help" in simple.argv:
        return None
    words = gh_words(simple.argv, api_valued)
    group, sub, target = [*words, "", "", ""][:3]
    if group == "pr" and sub in ("checks", "view"):
        number = re.fullmatch(r"#?(\d+)|https://\S+/pull/(\d+)\S*", target)
        return "pr", number and (number[1] or number[2]), named_repo(simple, words)
    if group == "run" and sub in ("list", "view"):
        return "run", target if sub == "view" and target.isdigit() else None, named_repo(simple, words)
    if group == "api" and any(CI_PATH.search(word) for word in words[1:]) and not writes(simple.argv):
        return "run", None, named_repo(simple, words)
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
        option = argv[i]
        i += 2 if option in ("-n", "--interval", "-q", "--equexit") else 1
        if option == "--":
            break
    return " ".join(argv[i:])


def command_words(text: str) -> list[re.Match]:
    """The loop keywords in `text` that stand at a command start: not inside quotes, a comment, a heredoc
    or a substitution, and not an argument. One lex of the whole text, each keyword marked by number."""
    matches = list(LOOP_WORD.finditer(text))
    parts = LOOP_WORD.split(text)
    # the closing NUL keeps a marker from merging with what follows it: `done\1` is not marker 1
    marks = {f"{MARK}{i}\x00": match for i, match in enumerate(matches)}
    parts[1::2] = marks
    found, start = [], True
    for kind, word in SH._lex("".join(parts))[0]:
        if kind != "w":
            start = kind == "o" and word in SH.SEPARATORS
            continue
        if match := marks.get(word):
            word = match[1]
            if start:
                found.append(match)
        start = start and word in BEFORE_COMMAND
    return found


def loops(texts: list[str], shell_body, check) -> list[str]:
    """The source of every `for`, `while` and `until` loop in `texts`, their substitutions and the
    scripts they hand to a shell."""
    found, todo, seen = [], list(texts), set()
    while todo:
        text = todo.pop()
        if text in seen:
            continue
        seen.add(text)
        check()
        todo += SH._lex(text)[1]
        todo += [body for simple in SH.parse(text) if (body := shell_body(simple)) is not None]
        starts = []
        for match in command_words(text):
            if match[1] != "done":
                starts.append(match.start())
            elif starts:
                found.append(text[starts.pop():match.end()])
    return found


def visits_items(loop: str, reads: list) -> bool:
    """Whether `loop` is a `for` loop whose every CI read uses its variable: it reads each item once."""
    if not (head := FOR_VAR.match(loop)):
        return False
    use = re.compile(rf"\$\{{?[#!]?{head[1]}(?!\w)")
    # a substitution leaves an empty word, so the variable may be inside it
    filled = any(use.search(sub) for sub in SH._lex(loop)[1])
    return all(use.search(" ".join([*simple.argv, *simple.env.values()])) or (filled and "" in simple.argv)
               for simple in reads)


def checkout(repo: str | None) -> str:
    # `nonslop ci` reads the repository of its directory, and no `GH_REPO=` prefix passes for a subagent
    return f" from a checkout of {repo}" if repo else ""


def run_watch(run: str, repo: str | None) -> str:
    return f"`gh run watch {run} --exit-status{f' -R {repo}' if repo else ''}`"


def poll_reason(reads: list[tuple], exported: str | None) -> str:
    pr = next((read for read in reads if read[0] == "pr" and read[1]), None)
    repo = next((read[2] for read in ([pr] if pr else reads) if read[2]), exported)
    reason = (f"Do not poll CI by hand: run `nonslop ci {pr[1] if pr else '<pr>'}`{checkout(repo)} {BACKGROUND} "
              "and wait for its notification.")
    if pr:
        return reason
    run = next((n for kind, n, _ in reads if kind == "run" and n), "<run-id>")
    return reason + f" For a run that has no pull request (the default branch), run {run_watch(run, repo)} the same way."


def watch_reason(simple, background: bool, api_valued: set[str], exported: str | None) -> str | None:
    """A `gh` call that itself waits: `pr checks --watch`, or `run watch` in the foreground."""
    if simple.prog != "gh" or "--help" in simple.argv:
        return None
    words = gh_words(simple.argv, api_valued)
    group, sub, target = [*words, "", "", ""][:3]
    if group == "pr" and sub == "checks" and watching(simple.argv):
        return poll_reason([ci_read(simple, api_valued)], exported)
    if group == "run" and sub == "watch" and not background:
        repo = named_repo(simple, words) or exported
        return (f"Run {run_watch(target if target.isdigit() else '<run-id>', repo)} {BACKGROUND}, not in the "
                f"foreground. For a pull request, run `nonslop ci <pr>`{checkout(repo)} that way.")
    return None


def sleep_reason(simples: list, reads: list, shell_body, exported: str | None) -> str | None:
    """A foreground sleep beside a CI read, or on its own."""
    if reads and any((sleeps(s) or 0) > LIMIT for s in simples):
        return poll_reason(reads, exported)
    # `bash -c 'sleep 30'` is only a sleep too; the `}` of a group is no command
    ran = [s for s in simples if s.argv and s.prog not in CLOSERS and shell_body(s) is None]
    waits = [sleeps(s) for s in ran]
    if ran and None not in waits and any(LIMIT < w < float("inf") for w in waits):
        return (f"A foreground sleep only holds the turn: run it {BACKGROUND}, "
                "or to wait for CI run `nonslop ci <pr>` that way.")
    return None


def check_time(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise TimeoutError


def outside(simples: list, visits: list) -> list:
    """`simples` without the sleeps and gh calls of the loops in `visits`. By command, not by source
    text: in `bash -c "... \\$p"` the loop is not a substring of the command."""
    spare = Counter(tuple(s.argv) for inside in visits for s in inside if s.prog in ("sleep", "gh"))
    rest = []
    for simple in simples:
        if spare[tuple(simple.argv)]:
            spare[tuple(simple.argv)] -= 1
        else:
            rest.append(simple)
    return rest


def reason(command: str, scripts: list[str], background: bool, read, shell_body, api_valued: set[str],
           deadline: float) -> str | None:
    """Why `command` is refused as CI polling, or None. `read` gives the simple commands of a text and
    `scripts` are the heredoc scripts the command runs. TimeoutError past `deadline`."""
    check = functools.partial(check_time, deadline)

    def commands(text: str) -> tuple[list, list]:
        """The commands of `text`, and those that `watch` repeats."""
        check()
        simples = read(text)
        repeated = [s for simple in simples if simple.prog == "watch" for s in read(watched(simple.argv))]
        return simples + repeated, repeated

    def reads_of(simples: list) -> list[tuple]:
        return [hit for simple in simples if (hit := ci_read(simple, api_valued))]

    texts = [command, *scripts]
    parsed = [commands(text) for text in texts]
    simples = [s for found, _ in parsed for s in found]
    exported = next((arg.removeprefix("GH_REPO=") for s in simples if s.prog == "export"
                     for arg in s.argv[1:] if arg.startswith("GH_REPO=")), None)
    if hit := next(filter(None, (watch_reason(s, background, api_valued, exported) for s in simples)), None):
        return hit
    if reads := reads_of([s for _, repeated in parsed for s in repeated]):
        return poll_reason(reads, exported)
    visits = []  # loops over items with a long sleep, which the foreground rule must not count
    for loop in loops(texts, shell_body, check):
        inside = commands(loop)[0]
        waits = [wait for s in inside if (wait := sleeps(s)) is not None]
        if not (reads := reads_of(inside)) or not waits:
            continue
        if not visits_items(loop, [s for s in inside if ci_read(s, api_valued)]):
            return poll_reason(reads, exported)
        if max(waits) > LIMIT:
            visits.append(inside)
    simples = outside(simples, visits)
    return None if background else sleep_reason(simples, reads_of(simples), shell_body, exported)
