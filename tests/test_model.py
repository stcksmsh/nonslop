"""model.ask against a fake `claude`: the arguments it builds, the reply it reads, and each way a call can fail.
Run: python3 tests/test_model.py
"""
import importlib
import json
import os
import shlex
import signal
import sys
import time
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "tools" / "prove"))
model = importlib.import_module("model")

passed = failed = 0
FAKE = """import json, os, pathlib, subprocess, sys, time
here = pathlib.Path(__file__).parent
(here / "seen.json").write_text(json.dumps({"argv": sys.argv[1:], "prompt": sys.stdin.read(), "cwd": os.getcwd(),
                                            "env": dict(os.environ)}))
if os.environ.get("FAKE_LEFTOVER"):  # a server of its own session that keeps this program's output open
    left = subprocess.Popen(["sleep", "30"], start_new_session=True)
    (here / "left.pid").write_text(str(left.pid))
time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
sys.stderr.write(os.environ.get("FAKE_ERR", ""))
print((here / "reply.txt").read_text())
"""
GOOD = {"type": "result", "subtype": "success", "is_error": False, "result": "hi", "total_cost_usd": 0.25,
        "num_turns": 3, "session_id": "s1", "usage": {"input_tokens": 1, "cache_creation_input_tokens": 10,
                                                     "cache_read_input_tokens": 100, "output_tokens": 7}}


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:600]}")


def failure(**options) -> tuple[str, float]:
    try:
        model.ask("x", **options)
    except model.ModelError as e:
        return str(e), e.answer.cost_usd if e.answer else 0
    return "", 0


def kind(**options) -> type | None:
    try:
        model.ask("x", **options)
    except model.ModelError as e:
        return type(e)
    return None


def alive(pid: int) -> bool:
    state = Path(f"/proc/{pid}/stat")
    if Path("/proc/self").exists():
        return state.exists() and state.read_text().rsplit(")", 1)[1].split()[0] != "Z"
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def body(work: Path) -> None:
    (work / "fake.py").write_text(FAKE)
    os.environ["NONSLOP_MODEL_CMD"] = shlex.join([sys.executable, str(work / "fake.py")])
    os.environ.pop("NONSLOP_MODEL", None)
    os.environ["CLAUDECODE"] = "1"

    def reply(value: object) -> None:
        (work / "reply.txt").write_text(value if isinstance(value, str) else json.dumps(value))

    def seen() -> dict:
        return json.loads((work / "seen.json").read_text())

    reply(GOOD)
    answer = model.ask("find it", cwd=work, tools=["Read", "Grep"])
    argv = seen()["argv"]
    check("reads the reply", answer == model.Answer("hi", None, 0.25, 111, 7, 3, "s1"), answer)
    check("the prompt goes through stdin, in the given directory",
          seen()["prompt"] == "find it" and Path(seen()["cwd"]) == work.resolve(), seen()["cwd"])
    check("a stranger's settings, hooks and servers stay off",
          {"--restricted", "--safe-mode", "--strict-mcp-config", "--no-session-persistence"} <= set(argv), argv)
    check("read tools are offered, not granted for the whole disk",
          argv[argv.index("--tools") + 1] == "Read,Grep" and "--allowedTools" not in argv
          and argv[argv.index("--permission-mode") + 1] == "dontAsk", argv)
    check("does not look like part of the calling session", "CLAUDECODE" not in seen()["env"])

    for name, price in (("null", None), ("negative", -0.1), ("not a number", "free"), ("a number as text", "0.25"),
                        ("true", True), ("infinite", float("inf")), ("NaN", float("nan"))):
        reply(GOOD | {"total_cost_usd": price})
        answer = model.ask("x", cwd=work, tools=[])
        check(f"a price that is {name} is unknown, not free", answer.cost_usd is None, answer)
    reply({name: value for name, value in GOOD.items() if name != "total_cost_usd"})
    check("so is a missing one", model.ask("x", cwd=work, tools=[]).cost_usd is None)
    check("also when the call failed", failure(cwd=work, tools=[], schema={"type": "object"})[1] is None)
    reply(GOOD | {"total_cost_usd": 0})
    check("a price of 0 is a price", model.ask("x", cwd=work, tools=[]).cost_usd == 0)

    schema = {"type": "object"}
    reply(GOOD | {"structured_output": {"a": 1}})
    answer = model.ask("x", cwd=work, tools=["Edit", "Bash(git diff *)"], model="opus", max_usd=1.5, max_turns=4,
                       resume="s1", trusted=True, schema=schema)
    argv = seen()["argv"]
    check("options reach the program", all(argv[argv.index(k) + 1] == v for k, v in {
        "--tools": "Edit,Bash", "--allowedTools": "Bash(git diff *)", "--permission-mode": "acceptEdits",
        "--model": "opus", "--max-budget-usd": "1.5000", "--max-turns": "4", "--resume": "s1",
        "--json-schema": '{"type": "object"}'}.items()), argv)
    check("a resumed session is kept, and trusted settings load",
          not {"--no-session-persistence", "--restricted", "--safe-mode"} & set(argv), argv)
    check("structured output is the data", answer.data == {"a": 1}, answer)
    reply(GOOD | {"result": 'Here:\n```json\n{"b": 2}\n```\n'})
    check("else the fenced JSON in the text is", model.ask("x", cwd=work, tools=[], schema=schema).data == {"b": 2})

    reply(GOOD)
    said, cost = failure(cwd=work, tools=[], schema=schema)
    check("text instead of JSON fails and keeps the cost", "requested form" in said and cost == 0.25, said)
    wanted = {"type": "object", "properties": {"findings": {"type": "array"}}, "required": ["findings"]}
    for name, value in (("without a required key", {"other": 1}), ("with text for a list", {"findings": "none"}),
                        ("that is a list", [])):
        reply(GOOD | {"structured_output": value})
        said, cost = failure(cwd=work, tools=[], schema=wanted)
        check(f"an answer {name} is not in the requested form", "requested form" in said and cost == 0.25, said)
    reply(GOOD | {"subtype": "error_max_budget_usd", "is_error": True})
    said, cost = failure(cwd=work, tools=[])
    check("reaching the cap fails and keeps the cost", "cost cap" in said and cost == 0.25, said)
    reply(GOOD | {"is_error": True, "result": "Please run /login"})
    said = failure(cwd=work, tools=[])[0]
    check("a missing login says what to do, with the program's own words", "log in" in said
          and said.endswith("Please run /login"), said)
    check("and counts as something no other call can pass", kind(cwd=work, tools=[]) is model.ModelUnusable)
    reply(GOOD | {"is_error": True, "result": "You've hit your session limit - resets 3pm"})
    check("a used up plan is told apart", kind(cwd=work, tools=[]) is model.UsageLimit)
    reply("")
    os.environ["FAKE_ERR"] = "error: unknown option '--restricted'"
    check("an old Claude Code is named", "claude update" in failure(cwd=work, tools=[])[0])
    os.environ["FAKE_SLEEP"] = "30"
    began = time.monotonic()
    said = failure(cwd=work, tools=[], timeout=1)[0]
    check("a call that hangs is stopped", "within 1 seconds" in said and time.monotonic() - began < 10, said)
    os.environ["FAKE_LEFTOVER"] = "1"
    began = time.monotonic()
    said = failure(cwd=work, tools=[], timeout=2)[0]
    left = int((work / "left.pid").read_text())
    check("also when a program it left behind keeps the output open", "within 2 seconds" in said
          and time.monotonic() - began < 10, (said, time.monotonic() - began))
    deadline = time.monotonic() + 5  # the kernel ends a killed program a moment later
    while alive(left) and time.monotonic() < deadline:
        time.sleep(0.05)
    check("and that program is stopped too", not alive(left), left)
    del os.environ["FAKE_SLEEP"], os.environ["FAKE_ERR"]
    reply(GOOD)
    began = time.monotonic()
    check("a finished call does not wait for such a program", model.ask("x", cwd=work, tools=[]).text == "hi"
          and time.monotonic() - began < 10, time.monotonic() - began)
    left = int((work / "left.pid").read_text())
    if alive(left):
        os.kill(left, signal.SIGKILL)
    del os.environ["FAKE_LEFTOVER"]
    os.environ["NONSLOP_MODEL_CMD"] = "no-such-claude"
    check("a missing program says what to install", "Install Claude Code" in failure(cwd=work, tools=[])[0])


if __name__ == "__main__":
    sys.exit(run("model-", body, lambda: (passed, failed)))
