"""Asks a model for a simpler version of one part at a time and keeps the ones that behave the same."""
import dataclasses
import difflib
import json
import math
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import simplify_code
import simplify_compare
import simplify_rank
import simplify_report
from simplify_compare import CannotRun, Options, Workspace

WHOLE_FILE = 60_000  # characters of the file shown to the model
SHOWN = 3  # differences told to the model
NO_CHANCE = 3  # refused parts looked at for each one asked for, before giving up
SCHEMA = {
    "type": "object", "required": ["possible", "why", "definitions", "imports"], "additionalProperties": False,
    "properties": {
        "possible": {"type": "boolean"}, "why": {"type": "string"},
        "definitions": {"type": "array", "items": {
            "type": "object", "required": ["name", "code"], "additionalProperties": False,
            "properties": {"name": {"type": "string"}, "code": {"type": "string"}}}},
        "imports": {"type": "array", "items": {"type": "string"}}}}
PROMPT = """Rewrite one part of the file {file} so that it is simpler: less code, and easier to read. The part is {names}.

Rules:
- Everything a caller can see stays the same for every input, also for strange ones: results and their types, the type and
  text of exceptions, the order of results, changes to arguments, what is printed, what is evaluated lazily and when, and
  what happens on a second call. Keep odd behaviour too, even if it looks like a mistake.
- It must not get slower on large inputs.
- Simpler means less code. Joining lines, shortening names or packing more into an expression is not a simplification and
  will be rejected. So will be code that is nested deeper or branches more than before.
- Keep docstrings and the comments that say why. Keep the signature and the annotations.
- Use the standard library and what the file imports already; nothing new.
- Give the full code of every definition of the part that stays, as {language} source at the left edge, with its
  decorators. A helper of the part that you leave out is deleted. A new helper needs a name the file does not use yet.
  A method goes by the name "Class.method" and its code starts at the left edge as well.
- `imports` lists import lines that the new code needs in addition; leave it empty for JavaScript.
- If the part is fine as it is, answer possible = false and say why. That is a good answer.

{hints}{before}The part:

{part}

{rest}"""


@dataclasses.dataclass
class Choices:
    most: int = 5
    tries: int = 3
    budget: float = 5.0
    only: tuple[str, ...] = ()
    tests: str | None = None
    model: str | None = None


@dataclasses.dataclass
class Attempt:
    file: str
    name: str
    lines_before: int
    outcome: str = "failed"  # one of simplify_report.OUTCOMES
    why: str = ""
    lines_after: int | None = None
    tries: int = 0
    commit: str = ""
    tests: str = ""
    lost_comments: list[str] = dataclasses.field(default_factory=list)
    patch: str = ""  # only of a rewrite that was not committed
    result: dict | None = None


@dataclasses.dataclass
class Rewrite:
    source: str
    lines_after: int
    lost_comments: list[str]
    why: str


def git(folder: Path, *command: str, text: str | None = None) -> str:
    done = subprocess.run(["git", "-C", str(folder), *command], capture_output=True, text=True, input=text, check=False)
    if done.returncode:
        raise CannotRun(f"git {command[0]} failed: {(done.stderr or done.stdout).strip()[-800:]}")
    return done.stdout.strip()


def read(path: Path) -> tuple[str, str]:
    """The text with plain line ends, and the line end the file uses."""
    text = path.read_bytes().decode("utf-8")
    return text.replace("\r\n", "\n"), "\r\n" if "\r\n" in text else "\n"


class Run:
    def __init__(self, root: Path, inside: Path, options: Options, choices: Choices,
                 note: Callable[[str], None], progress: Callable[[str], None]) -> None:
        self.root, self.inside, self.options, self.choices = root, inside, options, choices
        self.notes: list[str] = []
        self.tell, self.progress = note, progress
        self.attempts: list[Attempt] = []
        self.asked, self.cost, self.unpriced = 0, 0.0, 0
        self.stopped = ""  # why the run ended before its work was done
        try:
            self.base = git(root, "rev-parse", "HEAD")
        except CannotRun as error:
            raise CannotRun("rewriting needs a git repository with at least one commit, because every rewrite becomes a "
                            "commit on a new branch") from error
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.branch = f"nonslop/simplify-{stamp}"
        shared = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
        self.records = Path(shared) / "nonslop-simplify" / stamp
        self.model = simplify_compare.sibling("prove", "model")

    def note(self, text: str) -> None:
        self.notes.append(text)
        self.tell(text)

    def kept(self) -> list[Attempt]:
        return [each for each in self.attempts if each.outcome == "kept"]

    def as_dict(self) -> dict:
        return {
            "project": self.root.name, "branch": self.branch if self.kept() else "", "base": self.base,
            "attempts": [dataclasses.asdict(each) for each in self.attempts], "asked": self.asked,
            "cost_usd": round(self.cost, 4), "unpriced": self.unpriced, "stopped": self.stopped,
            "tests_command": self.choices.tests, "notes": self.notes,
            "ran_in": "in a sandbox without network" if self.options.sandbox else
                      "directly on this machine, without a sandbox (--no-sandbox)",
            "records": str(self.records)}

    def go(self) -> None:
        if git(self.root, "status", "--porcelain", "--", str(self.inside)):
            self.note("Changes that are not committed yet were left out; the work is based on the last commit.")
        with tempfile.TemporaryDirectory(prefix="simplify-tree-") as area:
            self.tree = Path(area, "tree")
            git(self.root, "worktree", "add", "--quiet", "-b", self.branch, str(self.tree), self.base)
            try:
                with Workspace(self.tree, self.options, self.note, packages=self.root) as self.space:
                    self.check_tests()
                    self.work_through(self.parts())
            finally:  # also when it is interrupted: what was kept so far is worth having
                git(self.root, "worktree", "remove", "--force", str(self.tree))
                if not self.kept():
                    git(self.root, "branch", "-d", self.branch)
                self.record()

    def parts(self) -> list[simplify_rank.Part]:
        inside = self.tree / self.inside.relative_to(self.root)
        if not inside.exists():
            raise CannotRun(f"{self.inside} is not in the last commit")
        only = self.choices.only
        chosen = [part for part in simplify_rank.rank(self.tree, inside, self.note)
                  if not only or part.name in only or part.name.rpartition(".")[2] in only]
        if only and not chosen:
            raise CannotRun(f"no part named {' or '.join(only)} found; --rank lists the parts")
        return chosen

    def check_tests(self) -> None:
        if not self.choices.tests:
            return
        self.progress(f"running the project's tests: {self.choices.tests}")
        ran = self.space.run_tests(self.choices.tests)
        if ran.code:
            raise CannotRun("the project's tests fail before anything was changed, so they could not judge a rewrite:\n"
                            + (ran.out + ran.err)[-1500:])

    def work_through(self, parts: list[simplify_rank.Part]) -> None:
        asked = refused = 0
        for part in parts:
            if asked >= self.choices.most:
                break
            if not self.may_ask():
                break
            if refused >= NO_CHANCE * self.choices.most:
                self.stop(f"{refused} parts could not be compared well enough")
                break
            attempt = self.attempt(part)
            if attempt:
                self.attempts.append(attempt)
                self.progress(f"  {simplify_report.OUTCOMES[attempt.outcome]}: {attempt.why}")
                asked, refused = asked + bool(attempt.tries), refused + (attempt.outcome == "refused")

    def stop(self, why: str) -> None:
        if not self.stopped:
            self.stopped = f"Stopped before the end: {why}."
            self.note(self.stopped)

    def may_ask(self) -> bool:
        if self.choices.budget == math.inf:
            return True
        if self.unpriced:
            self.stop("the last request to the model came back without a price, so the limit set with --budget-usd cannot "
                      "be kept; --budget-usd none asks without a limit")
        elif self.cost >= self.choices.budget:
            self.stop(f"the model has cost ${self.cost:.2f}, and the limit set with --budget-usd is "
                      f"${self.choices.budget:.2f}")
        return not self.stopped

    def attempt(self, part: simplify_rank.Part) -> Attempt | None:
        source, _ = read(self.tree / part.file)
        try:
            before = "\n\n\n".join(simplify_code.text_of(part.file, source, name) for name in part.names)
        except KeyError:
            return None  # an earlier rewrite removed it
        attempt = Attempt(part.file, part.name, simplify_code.measure(part.file, before).lines)
        self.progress(f"{part.file}: {part.name}, {attempt.lines_before} lines; seeing how well faults in it get noticed")
        screened = self.space.compare(part.file, None, set(part.names))
        if screened["verdict"] == "refused":
            attempt.outcome, attempt.why, attempt.result = "refused", screened["reason"], screened
            return attempt
        said = ""
        for number in range(1, self.choices.tries + 1):
            if number > 1 and not self.may_ask():
                break
            attempt.tries = number
            self.progress(f"  asking for a simpler version ({number} of {self.choices.tries})")
            said = self.one_try(attempt, part, source, before, said)
            if not said:
                break
        return attempt

    def one_try(self, attempt: Attempt, part: simplify_rank.Part, source: str, before: str, said: str) -> str:
        """Fills in `attempt`; returns what to tell the model for another try, or nothing when it is settled."""
        attempt.lines_after, attempt.lost_comments, attempt.patch, attempt.result = None, [], "", None
        answer = self.ask(part, source, before, said)
        if isinstance(answer, str):
            attempt.outcome, attempt.why = "failed", answer
            return ""
        if not answer["possible"]:
            attempt.outcome, attempt.why = "impossible", f"The model sees nothing to simplify: {answer['why']}"
            return ""
        try:
            rewrite = self.put_in(part, source, before, answer)
        except simplify_code.Unusable as error:
            attempt.outcome, attempt.why = "rejected", f"The rewrite was not accepted: {error}."
            return f"Your last version was not accepted: {error}."
        attempt.lines_after, attempt.lost_comments = rewrite.lines_after, rewrite.lost_comments
        self.progress(f"  comparing old and new, about {self.options.seconds:.0f} s")
        attempt.result = self.space.compare(part.file, rewrite.source)
        return self.judge(attempt, rewrite, source, attempt.result)

    def judge(self, attempt: Attempt, rewrite: Rewrite, source: str, result: dict) -> str:
        found = result.get("differences", [])
        if result["verdict"] == "no difference found":
            return self.keep(attempt, rewrite)
        attempt.patch = "".join(difflib.unified_diff(
            source.splitlines(keepends=True), rewrite.source.splitlines(keepends=True),
            f"a/{attempt.file}", f"b/{attempt.file}"))
        if found and all(each["side"] == "old" for each in found):
            attempt.outcome = "decide"
            attempt.why = "The rewrite behaves differently, and it is the old code that looks wrong. Nothing was committed."
            return ""
        attempt.outcome, attempt.why = "rejected", simplify_report.headline(result)
        if result["verdict"] == "refused":
            return ""
        told = [f"{each['input']}\n  {each['what']}, old: {simplify_report.cut(each['old'])}\n"
                f"  {each['what']}, yours: {simplify_report.cut(each['new'])}" for each in found[:SHOWN]]
        return "Your last version behaves differently from the old code, which has to be matched exactly:\n\n" + \
            "\n\n".join(told) if told else f"Your last version was not accepted: {attempt.why}"

    def keep(self, attempt: Attempt, rewrite: Rewrite) -> str:
        """Runs the project's tests with the rewrite and commits it."""
        copy = self.space.area / "old" / attempt.file
        earlier = copy.read_text(encoding="utf-8")
        copy.write_text(rewrite.source, encoding="utf-8")
        if self.choices.tests:
            self.progress(f"  running the project's tests: {self.choices.tests}")
            ran = self.space.run_tests(self.choices.tests)
            if ran.code:
                copy.write_text(earlier, encoding="utf-8")
                attempt.outcome = "rejected"
                attempt.why = "No difference was found, but the project's own tests fail with the rewrite."
                return f"The project's tests fail with your last version:\n{(ran.out + ran.err)[-2000:]}"
            attempt.tests = f"The project's tests ({self.choices.tests}) pass before and after."
        attempt.outcome, attempt.why = "kept", rewrite.why
        path = self.tree / attempt.file
        path.write_bytes(rewrite.source.replace("\n", read(path)[1]).encode("utf-8"))
        try:
            git(self.tree, "add", "--", attempt.file)
            git(self.tree, "commit", "--quiet", "-F", "-", text=simplify_report.commit_message(dataclasses.asdict(attempt)))
        except CannotRun as error:
            git(self.tree, "restore", "--staged", "--worktree", "--", attempt.file)
            copy.write_text(earlier, encoding="utf-8")
            attempt.outcome, attempt.why = "failed", f"No difference was found, but it could not be committed: {error}"
            return ""
        attempt.commit = git(self.tree, "rev-parse", "HEAD")
        return ""

    def ask(self, part: simplify_rank.Part, source: str, before: str, said: str) -> dict | str:
        """The model's answer, or why there is none."""
        language = "Python" if simplify_code.is_python(part.file) else "JavaScript or TypeScript"
        hints = "".join(f"- line {hint.line}: {hint.what}\n" for hint in part.hints)
        rest = f"The whole file, for context:\n\n{source}" if len(source) <= WHOLE_FILE else ""
        prompt = PROMPT.format(
            file=part.file, names=", ".join(part.names), language=language, part=before, rest=rest,
            hints=f"Signs that it could be shorter:\n{hints}\n" if hints else "", before=f"{said}\n\n" if said else "")
        self.asked += 1
        self.unpriced += 1  # until a price is known: a request that fails may have cost something too
        try:
            answer = self.model.ask(prompt, cwd=self.tree, tools=[], schema=SCHEMA, max_turns=5, model=self.choices.model)
        except (RuntimeError, OSError, ValueError, getattr(self.model, "ModelError", RuntimeError)) as error:
            return f"The model gave no answer: {error}"
        if answer.cost_usd and answer.cost_usd > 0:
            self.cost += answer.cost_usd
            self.unpriced -= 1
        data = answer.data
        if not isinstance(data, dict) or not isinstance(data.get("possible"), bool):
            return "The model's answer did not have the form asked for."
        return {"why": "", "imports": [], "definitions": [], **data}

    def put_in(self, part: simplify_rank.Part, source: str, before: str, answer: dict) -> Rewrite:
        pieces = {each["name"]: each["code"] for each in answer["definitions"]}
        after = simplify_code.splice(part.file, source, part.names, pieces, answer["imports"])
        if simplify_code.is_python(part.file):
            after = simplify_code.without_unused_imports(source, after, lambda name: self.used_elsewhere(part.file, name))
            simplify_code.parse(after)
        fresh = "\n\n\n".join(code.strip("\n") for code in pieces.values())
        reasons = simplify_code.not_simpler(part.file, before, fresh)
        if reasons:
            raise simplify_code.Unusable("it is no simplification: " + "; ".join(reasons))
        return Rewrite(after, simplify_code.measure(part.file, fresh).lines,
                       simplify_code.lost_comments(part.file, before, fresh), answer["why"])

    def used_elsewhere(self, file: str, name: str) -> bool:
        """Whether another file may take this imported name from here."""
        path = Path(file)
        if path.name == "__init__.py":
            return True
        texts = (other.read_text(encoding="utf-8", errors="replace") for other in self.tree.rglob("*.py")
                 if other != self.tree / file)
        return any(path.stem in text and name in text for text in texts)

    def record(self) -> None:
        self.records.mkdir(parents=True, exist_ok=True)
        (self.records / "run.json").write_text(json.dumps(self.as_dict(), indent=2), encoding="utf-8")
        simplify_report.save(simplify_report.run_page(self.as_dict()), self.records / "report.md")
        for number, each in enumerate(self.attempts, 1):
            if each.patch:
                (self.records / f"{number}-{each.name}.patch").write_text(each.patch, encoding="utf-8")
