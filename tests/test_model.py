"""model.ask against a fake `claude`: the arguments it builds, the reply it reads, and each way a call can fail.
Run: python3 tests/test_model.py
"""
import importlib
import json
import os
import shlex
import sys
import time
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "tools" / "prove"))
model = importlib.import_module("model")

passed = failed = 0
FAKE = """import json, os, pathlib, sys, time
here = pathlib.Path(__file__).parent
(here / "seen.json").write_text(json.dumps({"argv": sys.argv[1:], "prompt": sys.stdin.read(), "cwd": os.getcwd(),
                                            "env": dict(os.environ)}))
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
    os.environ["NONSLOP_MODEL_CMD"] = "no-such-claude"
    check("a missing program says what to install", "Install Claude Code" in failure(cwd=work, tools=[])[0])


if __name__ == "__main__":
    sys.exit(run("model-", body, lambda: (passed, failed)))
