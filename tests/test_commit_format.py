"""Commit message format: `slice verify` fails a slice commit whose subject is empty, too long, ends in a period,
starts in lower case (a type prefix such as `feat: ` and a word such as `iOS` aside) or says nothing ("wip",
"fix: wip", "fixup! ..."), and with `body = true` one that has no body besides trailers. Merge commits are skipped. `[commits] check`, `subject_max` and `body` tune it.
Run: python3 tests/test_commit_format.py"""
import sys
import time
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
import test_verify_trust as trust
from nonslop_config import ConfigError
from slices import commit_failures, commit_settings
from test_attribution import make_repo, slice_branch
from test_verify_trust import CONFIG as SHARED_CONFIG, check, git, nonslop

CONFIG = SHARED_CONFIG.replace("[commits]\ncheck = false\n", "")  # the shared one switches the rule off
WHY = "It explains why the change was made."
GOOD = ["Add the commit format check", WHY]
TRAILER = "Docs-unchanged: docs/a.md: it is a test only change"


def commit(repo: Path, *paragraphs: str) -> None:
    name = f"f{time.monotonic_ns()}.txt"
    (repo / name).write_text("x", encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "--allow-empty-message", *[arg for text in paragraphs for arg in ("-m", text)])


def failures_of(repo: Path, paragraphs: list[str], subject_max: int = 72, body: bool = True) -> list[str]:
    """Failures of one commit made on top of main, which is then dropped again."""
    commit(repo, *paragraphs)
    result = commit_failures(repo, "base", "HEAD", subject_max, body)
    git(repo, "reset", "-q", "--hard", "base")
    return result


def unit(work: Path) -> None:
    repo = work / "unit"
    git(work, "init", "-q", "-b", "main", str(repo))
    commit(repo, "base")
    git(repo, "tag", "base")
    cases = [("an empty subject", [""], "empty subject"),
             ("a subject over 72", ["A" * 73, WHY], "over 72"),
             ("a trailing period", ["Add a thing.", WHY], "ends with a period"),
             ("a lower-case start", ["add a thing", WHY], "capital letter"),
             ("wip", ["WIP", WHY], "says nothing"),
             ("a subject with trailing punctuation", ["Fix!", WHY], "says nothing"),
             ("a fixup! subject", ["fixup! x", WHY], "capital letter"),
             ("a capitalised Fixup! subject", ["Fixup! x", WHY], "says nothing"),
             ("a squash! subject", ["Squash! x", WHY], "says nothing"),
             ("no body", ["Add a thing"], "no body"),
             ("a body of only trailers", ["Add a thing", TRAILER], "no body"),
             ("add login", ["add login", WHY], "capital letter"),
             ("a type prefix with nothing after it", ["feat:", WHY], "capital letter"),
             ("fix: wip", ["fix: wip", WHY], "says nothing"),
             ("fix: fix", ["fix: fix", WHY], "says nothing"),
             ("a scoped fixup!", ["feat(api): fixup! x", WHY], "says nothing")]
    for word in ("wip", "fix", "fixes", "misc", "tmp", "temp", "test", "tests", "cleanup", "update", "updates", "changes",
                 "review fixes", "address review"):
        cases.append((f"the throwaway subject {word!r}", [word.capitalize(), WHY], "says nothing"))
    for prefix in ("Amend!", "Fixup!", "Squash!"):
        cases.append((f"a {prefix} prefix with a capitalised remainder", [f"{prefix} Add a thing", WHY], "says nothing"))
    for name, paragraphs, problem in cases:
        result = failures_of(repo, paragraphs)
        check(f"{name} fails", any(problem in line and line.startswith("commit ") for line in result), result)
    line = failures_of(repo, ["add a thing", WHY])[0]
    check("a failure line names the sha and quotes the subject",
          line.startswith("commit ") and line.endswith(': "add a thing"') and len(line.split()[1].rstrip(":")) == 9, line)
    check("a good commit passes", failures_of(repo, GOOD) == [])
    check("a one-sentence body passes", failures_of(repo, ["Add a thing", "Because."]) == [])
    check("a body with a trailer after it passes", failures_of(repo, ["Add a thing", WHY, TRAILER]) == [])
    check("a mid-message Key: value paragraph followed by prose is a body",
          failures_of(repo, ["Add a thing", "Reviewed-by: a person", "And then the reason."]) == [])
    check("a mid-message Key: value paragraph followed by a trailer paragraph is a body",
          failures_of(repo, ["Add a thing", "Reviewed-by: a person", TRAILER]) == [])
    for subject in ("feat: add login", "fix(api): handle a timeout", "npm: bump", "iOS: fix layout",
                    "refactor(core)!: drop the old parser"):
        result = failures_of(repo, [subject, WHY])
        check(f"{subject!r} passes", result == [], result)
    hint = failures_of(repo, ["add login", WHY])[-1]
    check("the advice asks for no rewrite", "new branch from base" in hint and "rebase" not in hint, hint)
    check("a digit or backtick first character passes",
          failures_of(repo, ["2 is enough", WHY]) == [] and failures_of(repo, ["`nonslop` runs", WHY]) == [])
    check("a non-ASCII upper-case first letter passes", failures_of(repo, ["Ärger vermeiden", WHY]) == [])
    check("a non-ASCII lower-case first letter fails", failures_of(repo, ["ärger vermeiden", WHY]) != [])
    check("subject_max = 100 allows a long subject", failures_of(repo, ["A" * 90, WHY], subject_max=100) == [])
    check("body = false drops the body rule", failures_of(repo, ["Add a thing"], body=False) == [])

    git(repo, "checkout", "-q", "-b", "feature", "base")
    commit(repo, *GOOD)
    git(repo, "checkout", "-q", "main")
    commit(repo, "Another main commit", WHY)
    git(repo, "checkout", "-q", "feature")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge main, bad subject", "main")
    check("a merge commit with a bad subject is skipped", commit_failures(repo, "base", "HEAD", 72, True) == [])

    check("commit settings default to on, 72, no body", commit_settings({}) == (True, 72, False))
    check("commit settings read the keys",
          commit_settings({"commits": {"check": False, "subject_max": 100, "body": False}}) == (False, 100, False))
    for bad in ({"check": "no"}, {"body": 1}, {"subject_max": "72"}, {"subject_max": 19}, {"subject_max": True}):
        try:
            commit_settings({"commits": bad})
            check(f"{bad} is a config error", False)
        except ConfigError as error:
            check(f"{bad} is a config error", "[commits]" in str(error), error)


def verify(work: Path) -> None:
    repo = make_repo(work, "on", CONFIG)
    shas = slice_branch(repo, "bad", [["WIP"], GOOD])
    result = nonslop(repo, "slice", "verify", "claude/bad")
    out = result.stdout + result.stderr
    check("verify fails on a bad commit and prints the failure line",
          result.returncode == 1 and f'FAIL commit {shas[0][:9]}: subject says nothing about the change: "WIP"' in result.stdout, out)
    check("verify prints the hint", "new branch from origin/main" in result.stdout
          and "`[commits] check = false`" in result.stdout, out)
    check("verify does not name the good commit", f"commit {shas[1][:9]}" not in result.stdout, out)

    slice_branch(repo, "good", [GOOD])
    result = nonslop(repo, "slice", "verify", "claude/good")
    check("a well-formed commit passes verify", result.returncode == 0 and "commit " not in result.stdout, result.stdout + result.stderr)

    repo = make_repo(work, "off", CONFIG + "[commits]\ncheck = false\n")
    slice_branch(repo, "bad", [["WIP"]])
    result = nonslop(repo, "slice", "verify", "claude/bad")
    check("check = false skips the rule", result.returncode == 0 and "commit " not in result.stdout, result.stdout + result.stderr)

    repo = make_repo(work, "long", CONFIG + "[commits]\nsubject_max = 100\n")
    slice_branch(repo, "long", [["A" * 90, WHY]])
    result = nonslop(repo, "slice", "verify", "claude/long")
    check("subject_max = 100 passes a 90-character subject", result.returncode == 0, result.stdout + result.stderr)

    repo = make_repo(work, "nobody", CONFIG + "[commits]\nbody = false\n")
    slice_branch(repo, "nobody", [["Add a thing"]])
    result = nonslop(repo, "slice", "verify", "claude/nobody")
    check("body = false passes a commit with no body", result.returncode == 0, result.stdout + result.stderr)

    repo = make_repo(work, "body", CONFIG + "[commits]\nbody = true\n")
    slice_branch(repo, "body", [["Add a thing"]])
    result = nonslop(repo, "slice", "verify", "claude/body")
    check("body = true fails a commit with no body", result.returncode == 1 and "no body" in result.stdout,
          result.stdout + result.stderr)

    repo = make_repo(work, "typo", CONFIG + "[commits]\ncheck = 'no'\n")
    slice_branch(repo, "typo", [GOOD])
    result = nonslop(repo, "slice", "verify", "claude/typo")
    check("a check that is not a boolean fails verify naming the key",
          result.returncode == 1 and "FAIL .nonslop.toml: [commits].check must be true or false" in result.stdout,
          result.stdout + result.stderr)


def body(work: Path) -> None:
    unit(work)
    verify(work)


if __name__ == "__main__":
    sys.exit(run("test-commit-format-", body, lambda: (trust.passed, trust.failed)))
