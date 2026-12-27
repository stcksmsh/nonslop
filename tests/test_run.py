#!/usr/bin/env python3
"""`nonslop run` in a plain repository with a scripted model: from a request to a reviewed branch, what goes back to a
builder and when it gets a fuller context, the questions a run asks, its budget and its reports.
Run: python3 tests/test_run.py
"""
import json
import shutil
import sys
from pathlib import Path

from harness import run
from run_fake import BAD, BASE, GOOD, Case, builds, change, finding, git, plans, repo, reviews

passed = failed = 0
BRANCH = "nonslop/add-a-shout-function"


def check(name: str, ok: bool, detail: object = "") -> None:
    global passed, failed
    passed, failed = passed + ok, failed + (not ok)
    print(f"{'pass' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n      {str(detail)[-3000:]}"))


def seen(case: Case) -> list[str]:
    return [call["role"] for call in case.calls()]


def test_happy(work: Path) -> None:
    case = Case(work, {"planner": [plans()], "builder": [builds()], "reviewer": [reviews(findings=[
        finding("Name it `loud`", "minor")])]})
    (case.repo / "greet.py").write_text("# my own unfinished edit\n")
    (case.repo / "notes.txt").write_text("mine\n")
    before = git(case.repo, "status", "--porcelain")
    out = case.run("add", "a", "shout", "function")
    check("a request ends as a branch with one commit on the base", out.returncode == 0
          and git(case.repo, "log", "--format=%s", f"main..{BRANCH}") == "Add a shout function", out.stdout + out.stderr)
    check("... holding what the builder wrote", git(case.repo, "show", f"{BRANCH}:greet.py") + "\n" == GOOD["greet.py"])
    check("... with one call per role", seen(case) == ["planner", "builder", "reviewer"], seen(case))
    check("the owner's checkout is as it was", git(case.repo, "status", "--porcelain") == before
          and git(case.repo, "branch", "--show-current") == "main")
    check("no worktree is left", len(git(case.repo, "worktree", "list").splitlines()) == 1)
    check("the end names the branch, the way to take it, the remark and the cost",
          all(text in out.stdout for text in (BRANCH, f"git switch main && git merge {BRANCH}", "Name it `loud`",
                                              "Cost: $0.30 for 3 model calls and 9 turns")), out.stdout)
    builder, reviewer = case.calls("builder")[0], case.calls("reviewer")[0]
    check("the builder is given the files and cannot run commands", "def greet(name)" in builder["prompt"]
          and "Edit" in " ".join(builder["argv"]) and "Bash" not in " ".join(builder["argv"]), builder["argv"])
    check("the reviewer reads the diff and cannot edit", "+def shout" in reviewer["prompt"]
          and "Edit" not in reviewer["argv"][reviewer["argv"].index("--tools") + 1], reviewer["argv"])
    status = case.run("--status")
    check("--status lists the run with its branch", "done" in status.stdout and BRANCH in status.stdout, status.stdout)
    git(case.repo, "checkout", "-q", "--", "greet.py")
    git(case.repo, "merge", "-q", BRANCH)
    again = case.run("--resume")
    check("a resume after the owner merged sees that", again.returncode == 0 and "Merged into main" in again.stdout,
          again.stdout + again.stderr)


def test_gate_failures(work: Path) -> None:
    case = Case(work, {"planner": [plans()], "builder": [builds(BAD), builds(BAD), builds(BAD), builds(GOOD)],
                       "reviewer": [reviews()]})
    out = case.run("add a shout function")
    prompts = [call["prompt"] for call in case.calls("builder")]
    check("a change that fails its tests is built again until it passes", out.returncode == 0 and len(prompts) == 4,
          out.stdout + out.stderr)
    check("the next try is shown the failing assertion and its own diff", "'A?' != 'A!'" in prompts[1]
          and "+def shout" in prompts[1], prompts[1][-3000:])
    argv = [call["argv"] for call in case.calls("builder")]
    models = [line[line.index("--model") + 1] if "--model" in line else "" for line in argv]
    turns = [int(line[line.index("--max-turns") + 1]) for line in argv]
    check("after two failures the better model gets more turns", models[0] == models[1] != models[2] == models[3]
          and turns[1] < turns[2], (models, turns))
    check("the review comes only after the checks pass", seen(case)[-1] == "reviewer" and seen(case).count("reviewer") == 1)
    data = json.loads(case.run("--status", "--json").stdout)[-1]
    check("failed tries are part of the cost of the change", data["cost"]["by_change"]["add-a-shout-function"]["calls"] == 5
          and abs(data["cost"]["cost_usd"] - 0.6) < 1e-6, data["cost"])


def test_stuck(work: Path) -> None:
    case = Case(work, {"planner": [plans()], "builder": [builds(BAD)] * 4 + [builds(GOOD)], "reviewer": [reviews()]})
    out = case.run("add a shout function")
    check("four failures end in a question, not a fifth try", out.returncode == 1 and len(case.calls("builder")) == 4
          and "--answer" in out.stdout, out.stdout + out.stderr)
    check("... and nothing was reviewed or called ready", "reviewer" not in seen(case) and "Ready" not in out.stdout)
    out = case.run("--answer", "end it with an exclamation mark")
    check("the answer reaches the builder and the change is finished", out.returncode == 0
          and "end it with an exclamation mark" in case.calls("builder")[-1]["prompt"], out.stdout + out.stderr)


def test_review_rejection(work: Path) -> None:
    fixed = {**GOOD, "greet.py": GOOD["greet.py"].replace("def shout(text):", "def shout(text):\n    # Loud on purpose.")}
    case = Case(work, {"planner": [plans()], "builder": [builds(), builds(fixed, "Say why shouting is loud")],
                       "reviewer": [reviews(findings=[finding("The reason is not said")]), reviews()]})
    out = case.run("add a shout function")
    check("a must-fix finding goes back to a builder and is reviewed again", out.returncode == 0
          and seen(case) == ["planner", "builder", "reviewer", "builder", "reviewer"], out.stdout + out.stderr)
    check("the builder is told the finding", "The reason is not said" in case.calls("builder")[1]["prompt"])
    second = case.calls("reviewer")[-1]["prompt"]
    check("the second review gets the finding and what changed since", "The reason is not said" in second
          and "+    # Loud on purpose." in second, second[-2500:])
    check("both commits are on the branch", git(case.repo, "rev-list", "--count", f"main..{BRANCH}") == "2")


def test_review_cap(work: Path) -> None:
    versions = [{**GOOD, "greet.py": GOOD["greet.py"] + f"# {n}\n"} for n in range(6)]
    case = Case(work, {"planner": [plans()], "builder": [builds(files) for files in versions],
                       "reviewer": [reviews("fail")] * 6})
    out = case.run("add a shout function")
    rounds = len(case.calls("reviewer"))
    check("a change rejected over and over is put to the owner", out.returncode == 1 and "one more round" in out.stdout
          and rounds < 6, (rounds, out.stdout + out.stderr))
    out = case.run("--answer", "one more round")
    check("one more round is one more", len(case.calls("reviewer")) == rounds + 1 and out.returncode == 1, out.stdout)
    out = case.run("--answer", "accept")
    check("accepting says that it was accepted by the owner", out.returncode == 0 and "accepted by you" in out.stdout,
          out.stdout + out.stderr)


def test_incomplete_review(work: Path) -> None:
    two = change(done=["shout('a') returns 'A!'", "greet is unchanged"])
    case = Case(work, {"planner": [plans(two)], "builder": [builds()], "reviewer": [reviews(items=1), reviews(items=2)]})
    out = case.run("add a shout function")
    check("a review that skips an item is asked again", out.returncode == 0 and len(case.calls("reviewer")) == 2,
          out.stdout + out.stderr)


def test_budget(work: Path) -> None:
    case = Case(work, {"planner": [plans()], "builder": [builds(BAD, cost=0.5), builds(cost=0.5)], "reviewer": [reviews()]})
    out = case.run("--budget", "0.6", "add a shout function")
    check("the run stops when the budget is used up", out.returncode == 1 and len(case.calls("builder")) == 1
          and "budget" in out.stdout and "--budget" in out.stdout, out.stdout + out.stderr)
    caps = [float(call["argv"][call["argv"].index("--max-budget-usd") + 1]) for call in case.calls()]
    check("no call may spend more than is left", caps[0] <= 0.6 and caps[1] <= 0.5 + 1e-6, caps)
    refused = case.run("--resume")
    check("a resume without more money spends nothing", refused.returncode == 1 and len(case.calls()) == 2, refused.stdout)
    out = case.run("--resume", "--budget", "5")
    check("with more it goes on where it was", out.returncode == 0 and len(case.calls("planner")) == 1, out.stdout + out.stderr)


def test_cut_off(work: Path) -> None:
    half = {"greet.py": GOOD["greet.py"]}
    case = Case(work, {"planner": [plans()], "builder": [builds(half, stop="error_max_turns"),
                                                         builds({"test_greet.py": GOOD["test_greet.py"]})],
                       "reviewer": [reviews()]})
    out = case.run("add a shout function")
    check("a builder that ran out of turns is followed by one that sees its work", out.returncode == 0
          and "+def shout" in case.calls("builder")[-1]["prompt"], out.stdout + out.stderr)
    check("... and both parts are committed", git(case.repo, "show", f"{BRANCH}:greet.py") + "\n" == GOOD["greet.py"])


def test_scope(work: Path) -> None:
    files = {**GOOD, "other.py": "x = 1\n", "more.py": "y = 1\n"}
    case = Case(work, {"planner": [plans()], "reviewer": [reviews()], "builder": [
        builds(files, extra_files=[{"path": "more.py", "reason": "the test imports it"}])]})
    out = case.run("add a shout function")
    changed = git(case.repo, "diff", "--name-only", f"main...{BRANCH}").split()
    check("an edit outside the scope is left out, an explained one stays",
          changed == ["greet.py", "more.py", "test_greet.py"], (changed, out.stdout + out.stderr))
    check("the reviewer judges the reason and the owner is told", "the test imports it" in case.calls("reviewer")[0]["prompt"]
          and "the test imports it" in out.stdout, out.stdout)


def test_gate_file(work: Path) -> None:
    files = {**BASE, "ruff.toml": "line-length = 100\n"}
    edit = {**GOOD, "ruff.toml": "line-length = 300\n"}
    case = Case(work / "no", {"planner": [plans()], "builder": [builds(edit), builds({})], "reviewer": [reviews()]}, files)
    out = case.run("add a shout function")
    check("changing a lint config needs the owner", out.returncode == 1 and "ruff.toml" in out.stdout, out.stdout + out.stderr)
    out = case.run("--answer", "no")
    check("no puts it back and the change is finished without it", out.returncode == 0
          and git(case.repo, "diff", "--name-only", f"main...{BRANCH}").split() == ["greet.py", "test_greet.py"],
          out.stdout + out.stderr)
    case = Case(work / "yes", {"planner": [plans()], "builder": [builds(edit)], "reviewer": [reviews()]}, files)
    case.run("add a shout function")
    out = case.run("--answer", "1")
    check("yes keeps it, without paying for the change again", out.returncode == 0 and len(case.calls("builder")) == 1
          and "ruff.toml" in git(case.repo, "diff", "--name-only", f"main...{BRANCH}"), out.stdout + out.stderr)


def test_questions(work: Path) -> None:
    asks = {"answer": {"changes": [], "question": "Loud or very loud?", "options": ["loud", "very loud"]}}
    case = Case(work, {"planner": [asks, plans()], "builder": [
        {"answer": {"status": "blocked", "subject": "", "question": "Which mark?", "options": ["!", "?"]}}, builds()],
        "reviewer": [reviews()]})
    out = case.run("add a shout function")
    check("a planner's question reaches the owner with its choices", out.returncode == 1 and "Loud or very loud?" in out.stdout
          and "very loud" in out.stdout and "builder" not in seen(case), out.stdout + out.stderr)
    data = json.loads(case.run("--status", "--json").stdout)[-1]
    check("... also as JSON", [question["options"] for question in data["questions"]] == [["loud", "very loud"]], data)
    out = case.run("--answer", "2")
    check("an answer by number is passed on in words", "Answer: very loud" in case.calls("planner")[-1]["prompt"]
          and "Which mark?" in out.stdout, out.stdout + out.stderr)
    out = case.run("--answer", "!")
    check("a builder's question is answered the same way", out.returncode == 0, out.stdout + out.stderr)
    nothing = case.run("--answer", "again")
    check("an answer to nothing is refused", nothing.returncode == 1 and "Traceback" not in nothing.stderr, nothing.stderr)


def test_several(work: Path) -> None:
    second = change("Add a whisper function", ("quiet.py", "test_quiet.py"), done=["whisper('A') returns 'a'"])
    files = {"quiet.py": "def whisper(text):\n    return text.lower()\n",
             "test_quiet.py": BASE["test_greet.py"].replace("from greet import greet", "from quiet import whisper")
             .replace("greet('bo'), 'hello bo'", "whisper('A'), 'a'")}
    third = change("Use the shout function", done=["greet shouts"], after=[1])
    loud = {"greet.py": GOOD["greet.py"].replace('return f"hello {name}"', 'return shout(f"hello {name}")'),
            "test_greet.py": GOOD["test_greet.py"].replace("'hello bo'", "'HELLO BO!'")}
    case = Case(work, {"planner": [plans(change(), second, third)], "reviewer": [{**reviews(), "repeat": True}], "builder": [
        {**builds(), "for": "Add a shout"}, {**builds(files, "Add a whisper function"), "for": "Add a whisper"},
        {**builds(loud, "Use the shout function"), "for": "Use the shout"}]})
    out = case.run("make it loud and quiet")
    branches = git(case.repo, "branch", "--format=%(refname:short)").split()
    check("independent changes get a branch each and a dependent one waits", out.returncode == 1 and branches == [
        "main", BRANCH, "nonslop/add-a-whisper-function"], out.stdout + out.stderr)
    git(case.repo, "merge", "-q", BRANCH)
    out = case.run("--resume")
    check("after the merge the dependent one is built on it", out.returncode == 0
          and "return shout(" in git(case.repo, "show", "nonslop/use-the-shout-function:greet.py"), out.stdout + out.stderr)


def test_list_and_brief(work: Path) -> None:
    case = Case(work, {"planner": [plans()], "builder": [builds()], "reviewer": [reviews()]})
    listed = work / "todo.md"
    listed.write_text("# Wishes\n\n- [ ] add a shout function\n")
    out = case.run("--list", str(listed))
    check("a list is one request per line", out.returncode == 0 and len(case.calls("planner")) == 1
          and "add a shout function\n" in case.calls("planner")[0]["prompt"], out.stdout + out.stderr)
    git(case.repo, "merge", "-q", BRANCH)
    brief = work / "brief.md"
    brief.write_text("# Add a murmur\n\n## Task\nAdd it.\n\n## Branch\n`nonslop/murmur` from origin/main\n\n"
                     "## Scope\nIn: `murmur.py`\n\n## Done means\n1. murmur('a') returns 'a'\n")
    case.script({"builder": [builds({"murmur.py": "def murmur(text):\n    return text\n"}, "Add a murmur")],
                 "reviewer": [reviews()]})
    out = case.run(str(brief))
    check("a file that is a brief already needs no planner", out.returncode == 0 and "nonslop/murmur" in out.stdout
          and len(case.calls("planner")) == 1, out.stdout + out.stderr)


def test_bad_plan(work: Path) -> None:
    case = Case(work, {"planner": [plans(change(files=("/etc/passwd", "../out.py"))), plans()], "builder": [builds()],
                       "reviewer": [reviews()]})
    out = case.run("add a shout function")
    check("a plan that leaves the repository goes back with the reason", out.returncode == 0
          and "/etc/passwd" in case.calls("planner")[-1]["prompt"], out.stdout + out.stderr)


def test_refusals(work: Path) -> None:
    case = Case(work, {})
    for name, args, code, text in (
            ("no request", [], 2, ""), ("a budget of nothing", ["--budget", "0", "x"], 2, "above 0"),
            ("an unknown role", ["--model", "cook=x", "x"], 2, "--model"),
            ("--check on a resume", ["--resume", "--check", "true"], 2, "--check"),
            ("nothing to resume", ["--resume"], 1, "no run"), ("an unknown run", ["--resume", "nope"], 1, "nope"),
            ("--pr without an origin", ["--pr", "x"], 1, "--pr"), ("an unknown base", ["--base", "nope", "x"], 1, "nope"),
            ("a check that is not installed", ["--check", "no-such-program", "x"], 1, "no-such-program")):
        out = case.run(*args)
        check(f"{name} is refused in words", out.returncode == code and text in out.stderr and out.stderr != ""
              and "Traceback" not in out.stderr, (out.returncode, out.stderr))
    check("... before the model is asked", not case.calls())
    bare = Case(work / "bare", {}, path=repo(work / "bare" / "repo", {"notes.txt": "x\n"}))
    out = bare.run("add tests")
    check("a repository with no tests is told how to name a check", out.returncode == 1 and "--check" in out.stderr, out.stderr)


def test_failing_model(work: Path) -> None:
    case = Case(work, {"planner": [{"fail": "Invalid API key: please run /login"}, plans()], "builder": [builds()],
                       "reviewer": [reviews()]})
    out = case.run("add a shout function")
    check("a model that cannot be asked stops the run with its words", out.returncode == 1 and "/login" in out.stdout
          and len(case.calls()) == 1, out.stdout + out.stderr)
    out = case.run("--resume")
    check("... and the run goes on once it can", out.returncode == 0, out.stdout + out.stderr)


def test_broken_base(work: Path) -> None:
    broken = {**BASE, "greet.py": BASE["greet.py"].replace("hello", "bye")}
    case = Case(work, {"planner": [plans()], "builder": [builds()], "reviewer": [reviews()]}, broken)
    out = case.run("add a shout function")
    check("a check that fails before anything is changed is said, and told the planner", "fail" in out.stdout.split("Planning")[0]
          and "fail before anything is changed" in case.calls("planner")[0]["prompt"], out.stdout + out.stderr)
    check("... and a change that puts it right passes", out.returncode == 0, out.stdout + out.stderr)


def test_json(work: Path) -> None:
    case = Case(work, {"planner": [plans()], "builder": [builds()], "reviewer": [reviews()]})
    out = case.run("--json", "add a shout function")
    data = json.loads(out.stdout)
    check("--json prints only JSON, progress goes to standard error", data["status"] == "done"
          and data["changes"][0]["branch"] == BRANCH and "Planning" in out.stderr, out.stdout)
    check("... with cost per role", set(data["cost"]["by_role"]) == {"planner", "builder", "reviewer"}
          and data["cost"]["turns"] == 9, data["cost"])
    out = case.run("--json", "--resume", "nope")
    check("... also when it is refused", isinstance(json.loads(out.stdout), dict) and out.returncode == 1, out.stdout)


def test_moved_base(work: Path) -> None:
    whisper = "\n\ndef whisper(text):\n    return text.lower()\n"
    both = GOOD["greet.py"] + whisper
    asks = {"status": "blocked", "subject": "", "body": "", "question": "Which mark?"}
    case = Case(work, {"planner": [plans()], "reviewer": [{**reviews(), "repeat": True}], "builder": [
        {"answer": asks}, builds(), builds({"greet.py": GOOD["greet.py"] + "\n<<<<<<< HEAD\n"}), builds({"greet.py": both})]})
    case.run("add a shout function")
    (case.repo / "greet.py").write_text(BASE["greet.py"] + whisper)
    git(case.repo, "commit", "-qam", "Add a whisper")
    out = case.run("--answer", "!")
    prompts = [call["prompt"] for call in case.calls("builder")]
    check("a conflict with a base that moved on is put to a builder", len(prompts) == 4 and "greet.py" in prompts[2]
          and "def whisper" in prompts[2], out.stdout + out.stderr)
    check("... conflict markers are sent back, not committed", "onflict markers" in prompts[-1], prompts[-1])
    check("... and the branch holds both changes on the new base", out.returncode == 0
          and git(case.repo, "merge-base", "main", BRANCH) == git(case.repo, "rev-parse", "main")
          and git(case.repo, "show", f"{BRANCH}:greet.py") + "\n" == both, out.stdout + out.stderr)


def test_secret_file(work: Path) -> None:
    asked = [{"path": ".env", "reason": "the settings are kept there"}]
    case = Case(work, {"planner": [plans()], "builder": [builds({**GOOD, ".env": "KEY=1\n"}, extra_files=asked)],
                       "reviewer": [reviews()]})
    out = case.run("add a shout function")
    check("a file that may hold secrets is never committed, whatever the reason", out.returncode == 0
          and ".env" not in git(case.repo, "ls-tree", "--name-only", BRANCH).split(), out.stdout + out.stderr)


def test_merge_here(work: Path) -> None:
    case = Case(work, {"planner": [plans()], "builder": [builds()], "reviewer": [reviews()]})
    out = case.run("--merge", "add a shout function")
    check("--merge without an origin moves the local main branch and the checkout with it", out.returncode == 0
          and git(case.repo, "rev-parse", "main") == git(case.repo, "rev-parse", BRANCH)
          and (case.repo / "greet.py").read_text() == GOOD["greet.py"], out.stdout + out.stderr)
    murmur = GOOD["greet.py"] + "\n\ndef murmur(text):\n    return text\n"
    case.script({"planner": [plans(change("Add a murmur", ("greet.py",)))], "reviewer": [reviews()],
                 "builder": [builds({"greet.py": murmur}, "Add a murmur")]})
    (case.repo / "greet.py").write_text("# my own edit\n")
    out = case.run("--merge", "add a murmur")
    check("... and never writes over what the owner has not committed", out.returncode == 1
          and (case.repo / "greet.py").read_text() == "# my own edit\n" and "could not be merged" in out.stdout,
          out.stdout + out.stderr)


def test_no_program(work: Path) -> None:
    case = Case(work, {})
    programs = work / "bin"
    programs.mkdir()
    for name in ("git", "python3"):
        (programs / name).symlink_to(shutil.which(name) or name)
    del case.env["NONSLOP_MODEL_CMD"]
    case.env["PATH"] = str(programs)
    out = case.run("add a shout function")
    check("without Claude Code it says so before anything is written", out.returncode == 1
          and "Claude Code is not installed" in out.stderr and git(case.repo, "status", "--porcelain") == ""
          and not list(case.repo.glob(".claude/**/state.json")), out.stdout + out.stderr)


def body(work: Path) -> None:
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            (work / name).mkdir()
            test(work / name)


def main() -> int:
    return run("run-", body, lambda: (passed, failed))


if __name__ == "__main__":
    sys.exit(main())
