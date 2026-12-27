"""Every model call of a run goes through here: it is checked against the budget, written down before it starts and
priced when it ends, and one that fails for a passing reason is made once more.
"""

import contextlib
import os
import re
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from run_project import Project, Stop, other_tool
from run_state import Run

RUN_VARIABLE = "NONSLOP_RUN"  # marks the model programs of a run, so a resume finds one a crash left behind
STRONG = "opus"               # what builds after the usual model has failed; the agent files name the usual ones
AGENTS = Path(__file__).resolve().parents[2] / "agents"
ROLES = ("planner", "builder", "strong", "reviewer")
PASSING = re.compile(r"overloaded|rate.?limit|\b(429|5\d\d)\b|timed? ?out|no answer within|connection|network|ECONN", re.IGNORECASE)


class OverBudget(Stop):
    """The next call would go over the run's cap."""


@dataclass
class Reply:
    data: dict
    cut: bool = False  # stopped before it could answer: what it did to the files stands, `data` is empty
    note: str = ""     # turns and cost, for the progress line


def contract() -> tuple[Callable, type[Exception]]:
    """`ask` and its error from the shared model module."""
    model = other_tool("prove", "model")
    return model.ask, model.ModelError


def agent_model(name: str) -> str:
    """The model an agent file of this plugin names, so a run uses the ones a coordinator would."""
    found = re.search(r"^model:\s*(\S+)", (AGENTS / f"{name}.md").read_text(encoding="utf-8"), re.MULTILINE)
    return found[1] if found else ""


def models(chosen: list[str]) -> dict[str, str]:
    """The model per role. `--model name` sets them all, `--model role=name` sets one."""
    fixed = os.environ.get("NONSLOP_MODEL")
    out: dict[str, str] = {role: fixed for role in ROLES} if fixed else {
        "planner": agent_model("builder"), "builder": agent_model("builder"), "strong": STRONG,
        "reviewer": agent_model("reviewer")}
    for item in chosen:
        role, equals, name = item.rpartition("=")
        if equals and role not in ROLES or not name:
            raise ValueError(f"--model takes a model name, or one of {', '.join(ROLES)}, `=` and a name; got {item!r}")
        out |= {role: name} if equals else dict.fromkeys(ROLES, name)
    return out


def duration(seconds: float) -> str:
    for size, unit in ((86400, "days"), (3600, "h"), (60, "min")):
        if seconds >= 2 * size:
            return f"{seconds / size:.0f} {unit}"
    return f"{seconds:.0f} s"


def problem_with(data: object, schema: dict, where: str = "the answer") -> str:
    """Why `data` does not have the form `schema` asks for, or "". Only the parts of JSON Schema used here."""
    kinds = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}
    kind = kinds[schema["type"]]
    if not isinstance(data, kind) or (kind is int and isinstance(data, bool)):
        return f"{where} is not of type {schema['type']}"
    if "enum" in schema and data not in schema["enum"]:
        return f"{where} is not one of {', '.join(schema['enum'])}"
    parts: list[tuple] = []
    if isinstance(data, dict):
        for key in schema.get("required", []):
            if key not in data:
                return f"{where} has no `{key}`"
        parts = [(data[key], part, f"`{key}`") for key, part in schema["properties"].items() if key in data]
    elif isinstance(data, list):
        parts = [(item, schema["items"], f"an entry of {where}") for item in data]
    return next((why for part in parts if (why := problem_with(*part))), "")


@dataclass
class Caller:
    run: Run
    models: dict[str, str]
    budget: float
    say: Callable[[str], None]
    pause: float = 20.0
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)  # calls at the same time share the budget
    _asking: int = field(default=0, init=False)
    _ask: Callable = field(init=False)
    _error: type[Exception] = field(init=False)

    def __post_init__(self) -> None:
        self._ask, self._error = contract()

    @contextlib.contextmanager
    def marked(self) -> Iterator[None]:
        """The mark is there for model programs only. A check or a commit may start a program for the whole machine
        (gpg-agent, a gradle daemon), which must not carry it."""
        with self._lock:
            self._asking += 1
            os.environ[RUN_VARIABLE] = self.run.mark
        try:
            yield
        finally:
            with self._lock:
                self._asking -= 1
                if not self._asking:
                    os.environ.pop(RUN_VARIABLE, None)

    def cap(self, role: str) -> float:
        """What the next call may cost. A rest that never yet paid for a call of this role would only be thrown away.
        Never all of it while there is much: a call that ends without a price is counted at its cap."""
        spent = self.run.spent()
        left = self.budget - spent
        before = [c["cost_usd"] for c in self.run.calls() if c.get("role") == role and c.get("cost_usd")]
        if left <= 0 or (before and left < min(before)):
            most = "at most " if any(not call.get("cost_usd") for call in self.run.calls()) else ""
            raise OverBudget(f"the budget of ${self.budget:.2f} is used up: {most}${spent:.2f} spent, and the next step "
                             f"({role}) does not fit in what is left")
        return max(left / 2, min(left, 1.0))

    def ask(self, role: str, change: str, prompt: str, *, cwd: Path, tools: list[str], schema: dict,
            turns: int, strong: bool = False) -> Reply:
        """The answer in the form of `schema`. Raises Stop when none can be had. `strong`: by the better model."""
        why, model = "", self.models["strong" if strong else role]
        for attempt in (1, 2):
            asked = prompt if attempt == 1 or not why else f"{prompt}\n\nYour last answer could not be used: {why}."
            with self._lock:
                cap = self.cap(role)
                number = self.run.start_call(role=role, slice=change, model=model or "default", prompt_chars=len(asked),
                                             cap_usd=cap)
            started, seconds, answer, why, passing = time.monotonic(), 0.0, None, "", False
            try:
                with self.marked():
                    answer = self._ask(asked, cwd=cwd, tools=tools, schema=schema, max_turns=turns,
                                       model=model or None, max_usd=cap)
            except self._error as error:
                answer, why = getattr(error, "answer", None), str(error)
                # The more special errors (not logged in, usage limit reached) do not pass by asking again.
                passing = type(error) is self._error and bool(PASSING.search(why))
            finally:
                # A price that is missing arrives as 0, and no answer of a model is free.
                known = {"cost_usd": answer.cost_usd or None, "input_tokens": answer.input_tokens, "turns": answer.turns,
                         "output_tokens": answer.output_tokens} if answer else {}
                seconds = time.monotonic() - started
                with self._lock:
                    self.run.end_call(number, seconds=round(seconds, 1), error=why[:300], **known)
            cost = f"${known['cost_usd']:.2f}" if known.get("cost_usd") else f"cost unknown, at most ${cap:.2f}"
            note = f"answered after {duration(seconds)}, " + (f"{known['turns']} turns, " if known else "") + cost
            # At the cost cap too, work that was paid for is kept. The next call is the one refused.
            if re.search(r"used all .*turns|cost cap", why):
                return Reply({}, cut=True, note=note)
            if why and not passing and "requested form" not in why:
                raise Stop(f"the model could not be asked: {why.strip()}")
            if not why and answer and not (why := problem_with(answer.data, schema)):
                return Reply(answer.data, note=note)
            self.say(f"  {role} call failed ({why.splitlines()[0][:160]})" + ("; trying once more" if attempt == 1 else ""))
            if passing and attempt == 1:
                time.sleep(self.pause)
        raise Stop(f"the {role} call failed twice: {why}")


@dataclass
class Job:
    """What every step of a run works with."""
    project: Project
    run: Run
    caller: Caller
    say: Callable[[str], None]


def end_leftovers(value: str, variable: str = RUN_VARIABLE, inside: Path | None = None) -> int:
    """Stop the model programs a killed run left behind: they go on spending, and writing to a folder nobody reads.
    `inside`: only those that work in this folder, where the mark is on more than model programs.
    Only where /proc shows which run a process belongs to; elsewhere they end by themselves."""
    stopped = 0
    mark = f"{variable}={value}".encode()
    for folder in Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(OSError, ValueError):
            pid = int(folder.name)
            if pid != os.getpid() and mark in (folder / "environ").read_bytes().split(b"\0") and (
                    inside is None or Path(os.readlink(folder / "cwd")).is_relative_to(inside.resolve())):
                os.kill(pid, signal.SIGKILL)
                stopped += 1
    return stopped


def program_missing() -> str:
    """Why no model can be asked on this machine, or ""."""
    if os.environ.get("NONSLOP_MODEL_CMD"):
        return ""
    try:
        subprocess.run(["claude", "--version"], capture_output=True, timeout=60, check=False)
    except FileNotFoundError:
        return "Claude Code is not installed: see https://claude.com/claude-code, then log in with `claude`"
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"`claude` does not run: {error}"
    return ""
