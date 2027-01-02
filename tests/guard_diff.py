"""One guard call, answered by the Python guard and compared with the Go one. harness.guard_command() starts this file
in the guard's place when NONSLOP_GUARD_DIFF names the Go binary:

    guard_diff.py <tally file> <Go binary> <command of the Python guard...>

Python runs first and the caller sees its output and exit code only. The Go guard then gets the same stdin, folder and
environment, and the plugin folder of the Python guard where the environment names none. Its whole answer and log line
are compared, and the lines it logged are taken out again. That needs a log which no other process writes, so a call
that logs outside <folder>, where the tally file is <folder>.tally, fails.
"""
import importlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

Answer = tuple[str, str, str]
GO_TIMEOUT = 10  # seconds
LOGS = ("guard.jsonl", "merge-guard.jsonl")
# The rules that Go does not have yet, by the name Python logs; "<rule> <tool>" is one it lacks for that tool only.
# Porting one removes its name here.
PENDING = ("slice-guard", "destructive-git", "merge-guard", "guard-timeout", "github-write")
# The refusals of a pending rule that Go has: destructive-git for a worktree with unsaved work, for what the git call
# itself shows, and for the files it takes, also when the call is what an alias stands for
PORTED = re.compile(
    r"nonslop: (`git [^`]*` is an alias for `.*?`: )*"
    r"(worktree `|checking worktree `|`[^`]*` here takes its paths from xargs or a variable, |[^\n]* moves git away from its hooks\. "
    r"|`git (send-pack|http-push)` pushes past |`git subtree push` writes |`[^`]*` set on the command line can make |GIT_CONFIG_\* variables can make "
    r"|could not read what `git |the remote's HEAD tells the hooks |`git add -f` commits files |`git reset --(hard|merge)` discards work\. "
    r"|`git clean` deletes untracked files, |the stash is shared between worktrees: |`git (checkout|restore) \.` discards every change in the tree\. "
    r"|a forced `git (checkout|switch)` discards uncommitted changes\. "
    r"|`[^`]*` is in the scratch directory `|`git (add|stage) [^`]*` adds everything, |`git (restore|checkout)` of `[^`]*` discards every change in it\. "
    r"|`[^`]*` is in the main checkout, but you work in the worktree `"
    # what an alias stands for is judged by the rules on files, links and secrets too
    r"|(?<=`: )[^\n]*( symlink|nonslop's (own state|slice records)|the machine owner's nonslop settings|installed nonslop plugin"
    r"|is in the main checkout, but you|holds? secrets|GitHub token, a secret))", re.DOTALL)
# Ported rules that Python asks after pending ones: Go may refuse by one of them what a pending rule refuses in Python.
LATE = ("secret-read", "destructive-git", "symlink-guard", "path-guard", "attribution", "heavy-build", "ci-polling", "stdin-wait")
# Words in a refusal that may differ: the group is the part of both reasons that is not compared. A Go
# `panic: ...` is a bug.
ACCEPTED = {
    "words of the TOML parser": r"^nonslop: \.nonslop\.toml: (.*)\. The guard cannot check calls until it parses[.;]",
    "words of an internal error": r"^nonslop: internal error, so this call was not checked \(((?!panic: ).*)\)\. Do not retry ",
    # Go's guard does not know which git call would be fine elsewhere (`hint` in guard.py) until it has the rules for git
    "the advice to run git with -C": r"^.*?((?:\na `cd` earlier in this command is not trusted: run `git -C [^\n]* as its own call\.)?)\Z"}
TOO_OLD = "nonslop needs Python 3.11+, found "  # Go has no such answer


def answer(stdout: str) -> Answer:
    """(decision, reason, the rest) of a guard's output."""
    if not stdout.strip():
        return "allow", "", ""
    whole = json.loads(stdout)
    output = whole["hookSpecificOutput"]
    return output.pop("permissionDecision"), output.pop("permissionDecisionReason"), json.dumps(whole, sort_keys=True)


def same_but(pattern: str, go: str, python: str) -> bool:
    """Whether two reasons differ only in what the group of pattern matches."""
    cut = [text[:match.start(1)] + text[match.end(1):] for text in (go, python)
           if (match := re.search(pattern, text, re.DOTALL))]
    return len(cut) == 2 and cut[0] == cut[1]


def same_log(go: list[dict], python: list[dict]) -> bool:
    """Whether two logs differ in the words of an error at most. A Go `panic: ...` is a bug here too."""
    return len(go) == len(python) and all(
        ours.keys() == theirs.keys() and {**ours, "error": ""} == {**theirs, "error": ""}
        and not str(ours.get("error")).startswith("panic: ") for ours, theirs in zip(go, python, strict=True))


def judge(go: Answer, go_log: list[dict], python: Answer, python_log: list[dict]) -> tuple[str, str]:
    """("same", ""), ("pending", rule), ("accepted", name) or ("different", why)."""
    if go == python and go_log == python_log:
        return "same", ""
    last = python_log[-1] if python_log else {}
    rule = last.get("rule", "")
    pending = (rule in PENDING or f"{rule} {last.get('tool')}" in PENDING) and not PORTED.match(python[1])
    if pending and go[0] == python[0] == "deny" and [line.get("rule") in LATE for line in go_log] == [True]:
        return "pending", rule
    if go == ("allow", "", "") and not go_log:
        if pending:  # also a merge that Python let through and logged
            return "pending", rule
        if python[0] == "deny" and python[1].startswith(TOO_OLD):
            return "accepted", "Python is too old"
    if go[0] == python[0] == "deny" and go[2] == python[2] and same_log(go_log, python_log):
        for name, pattern in ACCEPTED.items():
            if same_but(pattern, go[1], python[1]):
                return "accepted", name
    return "different", f"python: {python} log {python_log}\n  go:     {go} log {go_log}"


def log_folder(stdin: str) -> Path | None:
    """Where both guards log this call, or None when they have no config to tell them."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugin" / "scripts"))
    config = importlib.import_module("nonslop_config")
    os.environ["PATH"] = os.defpath  # not the fake git of a test
    try:
        given = json.loads(stdin) if stdin.strip() else {}
        loaded = config.load_config(config.start_dir(given if isinstance(given, dict) else {}))
        if loaded is None:
            return None
        table, root = loaded
        top = config.main_root(root) or config.worktree_root(root) or root
        return top / table.get("env", {}).get("scratch", ".claude/tmp") / "nonslop"
    except (config.ConfigError, OSError, ValueError, TypeError, AttributeError):
        return None


def sizes(folder: Path | None) -> dict[Path, int]:
    return {path: path.stat().st_size for name in LOGS if folder and (path := folder / name).is_file()}


def added(folder: Path | None, before: dict[Path, int]) -> list[dict]:
    """The lines logged since `before`, each with its file and without its time."""
    lines = [(path.name, line) for path in sizes(folder) for line in path.read_bytes()[before.get(path, 0):].splitlines()]
    return [{"file": name, **{key: value for key, value in json.loads(line).items() if key != "ts"}} for name, line in lines]


def compare(binary: str, stdin: bytes, env: dict[str, str], folder: Path | None, python: Answer,
            python_log: list[dict]) -> tuple[str, str]:
    """Runs the Go guard and judges it. One that gives no proper answer differs."""
    before = sizes(folder)
    try:
        done = subprocess.run([binary, "guard"], input=stdin, env=env, capture_output=True, timeout=GO_TIMEOUT, check=False)
        if done.returncode:
            return "different", f"go: exit {done.returncode}: {done.stderr.decode(errors='replace')[-2000:]}"
        return judge(answer(done.stdout.decode()), added(folder, before), python, python_log)
    except (OSError, subprocess.TimeoutExpired, ValueError, LookupError, TypeError) as error:
        return "different", f"go: {type(error).__name__}: {error}"
    finally:
        for path, size in sizes(folder).items():
            if path not in before:
                path.unlink()
            elif size != before[path]:
                os.truncate(path, before[path])


def plugin_of(command: tuple[str, ...]) -> dict[str, str]:
    """The environment that tells the Go guard the plugin folder of the Python guard which this command starts."""
    script = Path(command[-1]).resolve()
    return {"CLAUDE_PLUGIN_ROOT": str(script.parent.parent)} if script.name == "guard.py" else {}


def main(tally: str, binary: str, *command: str) -> int:
    def note(kind: str, detail: str = "") -> None:
        with open(tally, "a", encoding="utf-8") as handle:
            handle.write(json.dumps([kind, detail]) + "\n")

    note("started")
    env, stdin = dict(os.environ), sys.stdin.buffer.read()
    folder = log_folder(stdin.decode(errors="replace"))
    own = Path(tally).with_suffix("").resolve()
    shared = folder is not None and not folder.resolve().is_relative_to(own)
    before = sizes(folder)
    python = subprocess.run(command, input=stdin, env=env, capture_output=True, check=False)
    try:
        if shared:
            raise ValueError(f"not compared, as it logs to {folder}, outside {own}")
        expected = answer(python.stdout.decode())
        kind, detail = compare(binary, stdin, {**plugin_of(command), **env}, folder, expected, added(folder, before))
    except (ValueError, LookupError, TypeError) as error:
        kind, detail = "different", f"python: {type(error).__name__}: {error}"
    note(kind, f"{stdin[:1000].decode(errors='replace')}\n  {detail}" if kind == "different" else detail)
    sys.stdout.buffer.write(python.stdout)
    sys.stderr.buffer.write(python.stderr)
    return python.returncode


def report(tally: Path) -> bool:
    """Prints what the calls of a test file came to. Returns whether Go gave the right answer to each."""
    notes = [json.loads(line) for line in tally.read_text(encoding="utf-8").splitlines()]
    count = Counter(kind for kind, _ in notes)
    for kind, detail in notes:
        if kind == "different":
            print(f"FAIL the Go guard differs on {detail}")
    lost = 2 * count["started"] - len(notes)
    if lost:
        print(f"FAIL {lost} guard calls were stopped before they were compared")
    named = [", ".join(f"{name} {n}" for name, n in sorted(Counter(d for k, d in notes if k == kind).items())) or "none"
             for kind in ("pending", "accepted")]
    print(f"guard diff: {count['started'] - lost} calls compared, {count['different']} different; "
          f"{count['pending']} not ported: {named[0]}; {count['accepted']} accepted: {named[1]}")
    return not lost and not count["different"]


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
