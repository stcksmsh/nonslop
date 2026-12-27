"""Asks the model through the user's own Claude Code login: `ask(prompt, cwd=..., tools=[...]) -> Answer`.

NONSLOP_MODEL_CMD replaces the `claude` program (tests use a fake). It gets the same arguments, the prompt on stdin, and
must print the same JSON as `claude -p --output-format json`.
"""
import json
import math
import os
import re
import shlex
import signal
import subprocess
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

READ_ONLY = {"Read", "Grep", "Glob"}
WRITERS = {"Edit", "Write", "NotebookEdit"}
# Set by a Claude Code session around this process; they would make the new one act as part of it.
SESSION_VARIABLES = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT", "CLAUDE_CODE_SESSION_ID",
                     "CLAUDE_CODE_CHILD_SESSION")


@dataclass
class Answer:
    text: str
    data: dict | list | None
    # As Claude Code reports it: list price, also under a subscription where nothing extra is billed. None when the reply
    # named no usable price: count such a call at the most it was allowed to cost, never as free.
    cost_usd: float | None
    input_tokens: int
    output_tokens: int
    turns: int
    session_id: str = ""


class ModelError(RuntimeError):
    """The call gave no usable answer. `answer` is what came back; without one nobody knows what the call cost."""

    def __init__(self, message: str, answer: Answer | None = None) -> None:
        super().__init__(message)
        self.answer = answer


class RanOut(ModelError):
    """The turns or the money given to this call were used up before it had its answer."""


class BadForm(ModelError):
    """An answer came, but not in the form asked for."""


class ModelUnusable(ModelError):
    """No call can work until the user installs, updates or logs in."""


class UsageLimit(ModelError):
    """The account may not ask more for now."""


NOT_LOGGED_IN = re.compile(r"/login|not logged in|invalid api key|failed to authenticate|API Error: 401", re.IGNORECASE)
USED_UP = re.compile(r"(usage|session|weekly|opus|sonnet) limit|hit your .{0,20}limit|credit balance", re.IGNORECASE)


def _failure(message: str, answer: Answer | None = None) -> ModelError:
    if NOT_LOGGED_IN.search(message):
        return ModelUnusable(f"Claude Code is not logged in. Run `claude` once and log in. It said: {message}", answer)
    return (UsageLimit if USED_UP.search(message) else ModelError)(message, answer)


def _command(tools: list[str], schema: dict | None, max_turns: int, model: str | None, max_usd: float | None,
             effort: str | None, resume: str | None, keep_session: bool, trusted: bool) -> list[str]:
    names = [re.sub(r"\(.*", "", t, flags=re.DOTALL) for t in tools]
    argv = [*shlex.split(os.environ.get("NONSLOP_MODEL_CMD") or "claude"), "-p", "--output-format", "json",
            "--max-turns", str(max_turns), "--tools", ",".join(dict.fromkeys(names))]
    # Reading inside the working directory needs no grant; granting Read by name would open the whole disk.
    granted = [t for t, name in zip(tools, names, strict=True) if name not in READ_ONLY | WRITERS or "(" in t]
    if granted:
        argv += ["--allowedTools", *granted]
    argv += ["--permission-mode", "acceptEdits" if WRITERS & set(names) else "dontAsk"]
    if not trusted:
        argv += ["--restricted", "--safe-mode", "--strict-mcp-config"]
    if schema:
        argv += ["--json-schema", json.dumps(schema)]
    if max_usd is not None:
        argv += ["--max-budget-usd", f"{max_usd:.4f}"]
    for flag, value in (("--model", model), ("--effort", effort), ("--resume", resume)):
        if value:
            argv += [flag, value]
    return argv if keep_session or resume else [*argv, "--no-session-persistence"]


def _json_in(text: str) -> dict | list | None:
    """The JSON value a model wrote as text: the whole reply, or its last fenced block."""
    for candidate in [text, *reversed(re.findall(r"```(?:json)?\s*\n(.*?)```", text, re.DOTALL))]:
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict | list):
            return value
    return None


def _parse(stdout: str) -> dict:
    try:
        reply = json.loads(stdout)
    except ValueError:
        return {}
    if isinstance(reply, list):  # --verbose prints every message, the result last
        reply = next((m for m in reversed(reply) if isinstance(m, dict) and m.get("type") == "result"), {})
    return reply if isinstance(reply, dict) else {}


def _price(value: object) -> float | None:
    known = isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value) and value >= 0
    return float(value) if known else None


def _answer(reply: dict) -> Answer:
    usage = reply.get("usage") or {}
    text = reply.get("result") or ""
    data = reply.get("structured_output")
    return Answer(text=text, data=_json_in(text) if data is None else data,
                  cost_usd=_price(reply.get("total_cost_usd")),
                  input_tokens=sum(int(usage.get(k) or 0) for k in
                                   ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
                  output_tokens=int(usage.get("output_tokens") or 0), turns=int(reply.get("num_turns") or 0),
                  session_id=reply.get("session_id") or "")


def _fits(data: object, schema: dict) -> bool:
    """Whether the outermost level is what was asked for. Code that reads the answer relies on no more than that."""
    if schema.get("type") != "object":
        return data is not None
    lists = [name for name, rule in schema.get("properties", {}).items() if rule.get("type") == "array"]
    return (isinstance(data, dict) and all(name in data for name in schema.get("required", []))
            and all(isinstance(data[name], list) for name in lists if name in data))


_running: set[int] = set()


def _parents() -> dict[int, int]:
    """The parent of every process of this machine."""
    if not Path("/proc/self/stat").exists():
        table = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, check=False).stdout
        return {int(pid): int(parent) for pid, parent in (line.split() for line in table.splitlines())}
    parents = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            with suppress(OSError):  # it ended meanwhile
                # The name in brackets may hold spaces and brackets itself.
                parents[int(entry.name)] = int((entry / "stat").read_text(errors="replace").rsplit(")", 1)[1].split()[1])
    return parents


def _stop(pid: int) -> None:
    """Ends a call's program with all it started, also what moved to a session of its own."""
    parents, family = _parents(), [pid]
    for member in family:
        family += [child for child, parent in parents.items() if parent == member]
    with suppress(ProcessLookupError):
        os.killpg(pid, signal.SIGKILL)
    for member in family[1:]:
        with suppress(ProcessLookupError):
            os.kill(member, signal.SIGKILL)


def stop_all() -> None:
    """Ends every call other threads of this program are waiting for; their `ask` raises ModelError."""
    for pid in list(_running):
        _stop(pid)


def ask(prompt: str, *, cwd: Path, tools: list[str], schema: dict | None = None, max_turns: int = 30,
        model: str | None = None, max_usd: float | None = None, timeout: float = 1800, effort: str | None = None,
        resume: str | None = None, keep_session: bool = False, trusted: bool = False) -> Answer:
    """One model call. Raises ModelError when it fails, runs out of turns or budget, or breaks `schema`'s JSON.

    tools         tool names, or rules such as "Bash(git diff *)". File tools are confined to `cwd`. A plain "Bash"
                  runs on this machine as this user: never give it for a project that is not the user's own.
    model         also settable for every call with NONSLOP_MODEL
    max_usd       stop when the call has cost this much
    keep_session  keep the conversation, so that a later call can go on from it with `resume=answer.session_id`
    trusted       load the user's and the project's settings, hooks, CLAUDE.md and servers. Off by default: a hook in
                  a stranger's repository would otherwise run on this machine.
    """
    argv = _command(tools, schema, max_turns, model or os.environ.get("NONSLOP_MODEL"), max_usd, effort, resume,
                    keep_session, trusted)
    env = {k: v for k, v in os.environ.items() if k not in SESSION_VARIABLES}
    # Files, not pipes: a pipe stays open, and reading it blocks, for as long as anything the program started lives.
    with tempfile.TemporaryFile() as asked, tempfile.TemporaryFile() as printed, tempfile.TemporaryFile() as errors:
        asked.write(prompt.encode("utf-8", "replace"))
        asked.seek(0)
        try:
            proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=asked, stdout=printed, stderr=errors,
                                    start_new_session=True)
        except FileNotFoundError:
            raise ModelUnusable(f"{argv[0]} is not installed. Install Claude Code, then run `claude` once and log in."
                                ) from None
        _running.add(proc.pid)
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            raise ModelError(f"no answer within {timeout:.0f} seconds") from None
        finally:
            if proc.returncode is None:  # timed out, or the user pressed Ctrl-C
                _stop(proc.pid)
                proc.wait()
            _running.discard(proc.pid)
        printed.seek(0)
        errors.seek(0)
        out, err = (stream.read().decode("utf-8", "replace") for stream in (printed, errors))
    reply = _parse(out)
    if not reply:
        said = (err.strip() or out.strip())[-500:] or "it printed nothing"
        if "unknown option" in said:
            raise ModelUnusable(f"This needs a newer Claude Code: run `claude update`. It said: {said}")
        raise _failure(f"the model program failed with code {proc.returncode}: {said}")
    answer = _answer(reply)
    subtype = reply.get("subtype") or ""
    if reply.get("is_error") or subtype.startswith("error"):
        why = {"error_max_turns": f"it used all {max_turns} turns", "error_max_budget_usd": "it reached the cost cap"}
        if subtype in why:
            raise RanOut(why[subtype], answer)
        raise _failure(answer.text[:500] or subtype or "unknown error", answer)
    if schema and not _fits(answer.data, schema):
        raise BadForm("the answer was not in the requested form", answer)
    return answer
