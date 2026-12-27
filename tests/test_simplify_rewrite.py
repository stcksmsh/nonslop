"""Rewriting with a scripted model on a throwaway repository: what is committed, what is rejected and what is told to the
model. Run: python3 tests/test_simplify_rewrite.py"""
import importlib
import json
import subprocess
import sys
import types
from pathlib import Path

from harness import run
from simplify_command import Checks, tool

simplify_report = importlib.import_module("simplify_report")

check = Checks()
SOURCE = '''"""Little helpers."""


def tally(words: list[str]) -> dict[str, int]:
    """How often each word comes."""
    counts = {}
    for word in words:
        # a word seen before
        if word in counts:
            counts[word] = counts[word] + 1
        else:
            counts[word] = 1
    return counts


def shorten(text: str, most: int) -> str:
    if len(text) <= most:
        return text
    else:
        kept = text[:most]
        kept = kept.rstrip()
        return kept + "..."


def biggest(values: list[int]) -> int:
    found = None
    for value in values:
        if found is None or value > found:
            found = value
    if found is None:
        return 0
    return found
'''
TESTS = '''from tools.words import biggest, shorten, tally

assert tally(["a", "b", "a"]) == {"a": 2, "b": 1}
assert shorten("hello world", 6) == "hello..."
assert biggest([1, 3, 2]) == 3
'''
TALLY = '''def tally(words: list[str]) -> dict[str, int]:
    """How often each word comes."""
    counts = {}
    for word in words:
        counts[word] = counts.get(word, 0) + 1
    return counts
'''
SHORTEN_WRONG = '''def shorten(text: str, most: int) -> str:
    if len(text) < most:
        return text
    return text[:most].rstrip() + "..."
'''
SHORTEN = '''def shorten(text: str, most: int) -> str:
    if len(text) <= most:
        return text
    return text[:most].rstrip() + "..."
'''
BIGGEST_SQUEEZED = '''def biggest(values: list[int]) -> int:
    found = None
    for value in values:
        if found is None or value > found: found = value
    return 0 if found is None else found
'''
DEAF = '''def note(text: str) -> None:
    size = len(text) + 1
    size = size * 2
    if size > 5:
        size = 7
    if size > 6:
        size = size + 1
    else:
        size = size - 1
    size = size * 3
'''
OPTIONS = ["--no-sandbox", "--seconds", "12", "--min-caught", "0.6"]


class Model:
    """Stands in for prove/model.py: gives the scripted answers for a part in order and keeps the prompts."""

    def __init__(self, answers: dict[str, list[dict]], cost: float | None = 0.01) -> None:
        self.answers, self.cost, self.prompts = answers, cost, []

    def ask(self, prompt: str, *, cwd: Path, tools: list[str], schema: dict | None = None, max_turns: int = 30,
            model: str | None = None) -> types.SimpleNamespace:
        self.prompts.append(prompt)
        name = prompt.partition("The part is ")[2].partition(".\n")[0]
        if not self.answers[name]:
            raise RuntimeError(f"asked once too often about {name}: {prompt.partition('The part:')[0][-1500:]}")
        return types.SimpleNamespace(text="", data=self.answers[name].pop(0), cost_usd=self.cost, input_tokens=1,
                                     output_tokens=1, turns=1)


def rewrite(name: str, code: str) -> dict:
    return {"possible": True, "why": "less to read", "definitions": [{"name": name, "code": code}], "imports": []}


def git(repo: Path, *command: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *command], capture_output=True, text=True, check=True).stdout


def project(folder: Path) -> Path:
    for name, text in {"tools/__init__.py": "", "tools/words.py": SOURCE, "check_words.py": TESTS}.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
    git(folder, "init", "-q", "-b", "main")
    git(folder, "config", "user.email", "test@example.com")
    git(folder, "config", "user.name", "Test")
    git(folder, "config", "commit.gpgsign", "false")
    git(folder, "add", "tools/__init__.py", "tools/words.py", "check_words.py")
    git(folder, "commit", "-qm", "start")
    return folder


def simplify(model: Model, *arguments: str) -> tuple[int, dict, str]:
    module = types.ModuleType("model")
    vars(module).update(ask=model.ask)
    sys.modules["model"] = module
    code, out, err = tool(Path.cwd(), *arguments, "--json")
    return code, json.loads(out) if out else {}, err


def whole_run(work: Path) -> None:
    repo = project(work / "whole")
    model = Model({
        "tally": [rewrite("tally", TALLY)],
        "shorten": [rewrite("shorten", SHORTEN_WRONG), rewrite("shorten", SHORTEN)],
        "biggest": [rewrite("biggest", BIGGEST_SQUEEZED), {"possible": False, "why": "it is fine", "definitions": [],
                                                           "imports": []}]})
    report = work / "report.html"
    code, data, told = simplify(model, str(repo / "tools"), *OPTIONS, "--tests", f"{sys.executable} check_words.py",
                                "--report", str(report))
    by_name = {each["name"]: each for each in data.get("attempts", [])}
    check("the run ends well", code == 0, (code, told))
    check("all three parts were tried", set(by_name) == {"tally", "shorten", "biggest"}, by_name.keys())
    check("a rewrite that behaves the same is kept", by_name["tally"]["outcome"] == "kept", by_name["tally"])
    check("the dropped comment is named", by_name["tally"]["lost_comments"] == ["a word seen before"],
          by_name["tally"]["lost_comments"])
    check("the second version is kept after a wrong first one", by_name["shorten"]["outcome"] == "kept"
          and by_name["shorten"]["tries"] == 2, by_name["shorten"])
    second = next(prompt for prompt in model.prompts if "shorten" in prompt and "behaves differently" in prompt)
    check("the model is shown an input that differs", "shorten(" in second.partition("The part:")[0], second[:1500])
    check("squeezed lines are refused before any comparison", any(
        "no simplification" in prompt for prompt in model.prompts), len(model.prompts))
    check("a part the model leaves alone is said to be so", by_name["biggest"]["outcome"] == "impossible", by_name["biggest"])
    log = git(repo, "log", "--format=%s", f"main..{data['branch']}").splitlines()
    check("one commit for each kept part", sorted(log) == ["simplify shorten in tools/words.py",
                                                         "simplify tally in tools/words.py"], log)
    body = git(repo, "log", "-1", "--format=%b", data["branch"])
    check("the commit says what was tried and that it is no proof",
          "generated inputs" in body and "planted" in body and "not proof" in body, body)
    committed = git(repo, "show", f"{data['branch']}:tools/words.py")
    check("the branch holds the new code and leaves the rest alone",
          "counts.get(word, 0)" in committed and "def biggest" in committed and "found = None" in committed, committed)
    check("the checkout is untouched", not git(repo, "status", "--porcelain") and git(
        repo, "branch", "--show-current").strip() == "main", git(repo, "status", "--porcelain"))
    check("no worktree is left behind", len(git(repo, "worktree", "list").splitlines()) == 1)
    check("the records are kept", (Path(data["records"]) / "run.json").is_file(), data["records"])
    page = report.read_text(encoding="utf-8")
    check("the report shows both outcomes", "Rewritten and committed" in page and "Left alone" in page, page[:500])


def rejected_and_limits(work: Path) -> None:
    repo = project(work / "rejected")
    wrong = Model({"shorten": [rewrite("shorten", SHORTEN_WRONG)]})
    code, data, _ = simplify(wrong, str(repo), *OPTIONS, "--only", "shorten", "--tries", "1")
    each = data["attempts"][0]
    check("a wrong rewrite is rejected", each["outcome"] == "rejected" and code == 0, each)
    check("and its difference and patch are in the result", each["result"]["differences"] and "+    if len(text) < most" in each["patch"],
          each)
    check("nothing kept: no branch is left", git(repo, "branch", "--format=%(refname:short)").split() == ["main"],
          git(repo, "branch"))

    dear = Model({"shorten": [rewrite("shorten", SHORTEN_WRONG), rewrite("shorten", SHORTEN)]}, cost=3.0)
    code, data, _ = simplify(dear, str(repo), *OPTIONS, "--only", "shorten", "--budget-usd", "2")
    check("the budget stops further questions", data["asked"] == 1 and data["cost_usd"] == 3.0, data)

    check("a run cut short by the budget says so and is no success", code == 1 and "$3.00" in data["stopped"], [code, data])

    for price in (None, 0.0):
        free = Model({"shorten": [rewrite("shorten", SHORTEN_WRONG)]}, cost=price)
        code, data, told = simplify(free, str(repo), *OPTIONS, "--only", "shorten")
        check(f"an answer with the price {price} ends the questions, for the budget cannot be kept", data["asked"] == 1
              and data["unpriced"] == 1 and code == 1 and "without a price" in told, [code, data, told])
        check("and the report does not call it free", "real cost is not known" in simplify_report.run_page(data).markdown())
    broken = Model({"shorten": [], "tally": [], "biggest": []})
    code, data, _ = simplify(broken, str(repo), *OPTIONS)
    check("a request that failed may have cost something: no more are made", data["asked"] == 1 and code == 1, [code, data])
    free = Model({"shorten": [rewrite("shorten", SHORTEN_WRONG), rewrite("shorten", SHORTEN)]}, cost=None)
    code, data, _ = simplify(free, str(repo), *OPTIONS, "--only", "shorten", "--budget-usd", "none")
    check("without a budget no price is needed", data["asked"] == 2 and code == 0 and not data["stopped"], [code, data])

    (repo / "tools" / "deaf.py").write_text(DEAF, encoding="utf-8")
    git(repo, "add", "tools/deaf.py")
    git(repo, "commit", "-qm", "deaf")
    unasked = Model({})
    code, data, _ = simplify(unasked, str(repo), *OPTIONS, "--only", "note")
    check("a run in which every part was refused is no success", code == 1 and not unasked.prompts
          and [each["outcome"] for each in data["attempts"]] == ["refused"], [code, data])

    unused = Model({})
    code, _, told = simplify(unused, str(repo), *OPTIONS, "--only", "shorten", "--tests", "exit 3")
    check("tests that fail already stop the run", code == 2 and "before anything was changed" in told and not unused.prompts,
          told)
    code, _, told = simplify(unused, str(repo), *OPTIONS, "--only", "nothing_of_this_name")
    check("an unknown part name is an error", code == 2 and "no part named" in told, told)


def sandboxed(work: Path) -> None:
    """The default way to run code goes through sandbox/sandbox.py, and never past it."""
    calls = []

    class SandboxUnavailable(Exception):
        pass

    def start(command: list[str], workdir: Path, *, image: str | None = None, timeout: float = 300, network: bool = False,
              env: dict[str, str] | None = None) -> types.SimpleNamespace:
        calls.append((command, image, network))
        done = subprocess.run(command, cwd=workdir, capture_output=True, text=True, check=False, timeout=timeout)
        return types.SimpleNamespace(code=done.returncode, out=done.stdout, err=done.stderr, seconds=1.0, timed_out=False,
                                     backend="fake")

    def cannot(*_: object, **__: object) -> None:
        raise SandboxUnavailable("nothing here can isolate a program")

    old, new = work / "old.py", work / "new.py"
    old.write_text("def double(x: int) -> int:\n    return x + x\n", encoding="utf-8")
    new.write_text("def double(x: int) -> int:\n    return x * x\n", encoding="utf-8")
    module = types.ModuleType("sandbox")
    vars(module).update(run=start, SandboxUnavailable=SandboxUnavailable)
    sys.modules["sandbox"] = module
    code, data, _ = simplify(Model({}), "--check-only", str(old), str(new), "--seconds", "4")
    check("the comparison runs in the sandbox, without network", code == 1 and bool(calls) and not any(call[2] for call in calls)
          and data["results"][0]["verdict"] == "different", (code, calls, data))
    vars(module).update(run=cannot)
    code, data, told = simplify(Model({}), "--check-only", str(old), str(new), "--seconds", "4")
    check("no sandbox: nothing runs, and the way out is named", code == 2 and "--no-sandbox" in told and not data, told)


def body(work: Path) -> None:
    whole_run(work)
    rejected_and_limits(work)
    sandboxed(work)


if __name__ == "__main__":
    sys.exit(run("simplify-rewrite-", body, check.counts))
