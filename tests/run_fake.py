#!/usr/bin/env python3
"""A model program for the tests of `nonslop run`, and what they share. Run as a program it answers like
`claude -p --output-format json`, from the script a test wrote (run_all's glob does not match this file).

The script is {role: [entry, ...]}; a call takes the first entry of its role that was not used yet and whose `for`, if
it has one, is in the prompt. An entry may hold: `answer` (the structured output), `files` {path: text} written to the
working directory, `cost`, `turns`, `stop` (an error subtype), `fail` (text on standard error, no answer), `sleep`,
`kill` (ends the asking process as `kill -9` does), `push` (a clone whose main branch is pushed meanwhile), `repeat`
(is never used up). A `cost` of None is an answer that does not say what it cost.
"""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import harness

ROOT = Path(__file__).resolve().parent.parent
RUN = ROOT / "plugin" / "tools" / "run"
ROLES = (("You plan one request", "planner"), ("You make one change", "builder"), ("Make the change below", "plain"),
         ("/nonslop:coordinator", "workflow"))

# The command without the wait for a quiet machine, which the other test files would keep it in.
PROGRAM = f"""import sys
sys.path[:0] = [{str(RUN)!r}, {str(RUN.parents[1] / "scripts")!r}]
import gate
gate.evaluate = lambda path: 0
import run_cli, run_replay
run_replay.RUN = [sys.executable, sys.argv[0]]
sys.exit(run_cli.cmd_run(sys.argv[1:]))
"""

# What `run` needs of plugin/tools/prove/model.py, for a copy that does not have it yet.
STAND_IN = '''import json, os, shlex, signal, subprocess
from types import SimpleNamespace
class ModelError(RuntimeError):
    def __init__(self, message, answer=None):
        super().__init__(message)
        self.answer = answer
def ask(prompt, *, cwd, tools, schema=None, max_turns=30, model=None, max_usd=None, timeout=1800, **_):
    argv = [*shlex.split(os.environ["NONSLOP_MODEL_CMD"]), "-p", "--output-format", "json", "--max-turns",
            str(max_turns), "--tools", ",".join(tools), "--json-schema", json.dumps(schema),
            "--max-budget-usd", str(max_usd), "--model", str(model)]
    done = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, start_new_session=True)
    try:
        out, err = done.communicate(prompt, timeout=timeout)
    finally:
        if done.returncode is None:
            os.killpg(done.pid, signal.SIGKILL)
            done.communicate()
    if not out:
        raise ModelError(f"the model program failed with code {done.returncode}: {err}")
    reply = json.loads(out)
    answer = SimpleNamespace(data=reply.get("structured_output"), cost_usd=reply["total_cost_usd"] or 0.0, input_tokens=1,
                             output_tokens=1, turns=reply["num_turns"])
    if reply["is_error"]:
        raise ModelError({"error_max_turns": f"it used all {max_turns} turns",
                          "error_max_budget_usd": "it reached the cost cap"}[reply["subtype"]], answer)
    return answer
'''


def main() -> int:
    prompt = sys.stdin.read()
    folder = Path(os.environ["FAKE_MODEL"])
    role = next((name for start, name in ROLES if prompt.startswith(start)), "reviewer")
    asked = len(list(folder.glob("call-*.json"))) + 1
    call = folder / f"call-{asked:03}.new"
    call.write_text(json.dumps({"role": role, "prompt": prompt, "argv": sys.argv[1:], "cwd": os.getcwd()}))
    call.rename(call.with_suffix(".json"))  # a test may be waiting to read it
    used = folder / "used.json"
    gone = json.loads(used.read_text()) if used.is_file() else []
    entries = json.loads((folder / "script.json").read_text()).get(role, [])
    number = next((n for n, entry in enumerate(entries) if [role, n] not in gone and entry.get("for", "") in prompt), None)
    if number is None:
        print(f"the script has no answer left for a {role}", file=sys.stderr)
        return 1
    entry = entries[number]
    if not entry.get("repeat"):
        used.write_text(json.dumps([*gone, [role, number]]))
    for path, text in entry.get("files", {}).items():
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text)
    if "push" in entry:
        subprocess.run(["git", "push", "-q", "origin", "main"], cwd=entry["push"], check=True)
    time.sleep(entry.get("sleep", 0))
    if entry.get("kill"):
        os.kill(os.getppid(), signal.SIGKILL)
    if "fail" in entry:
        print(entry["fail"], file=sys.stderr)
        return 1
    stop = entry.get("stop", "")
    print(json.dumps({"type": "result", "subtype": stop or "success", "is_error": bool(stop), "result": "",
                      "structured_output": entry.get("answer"), "total_cost_usd": entry.get("cost", 0.1),
                      "num_turns": entry.get("turns", 3), "session_id": "s",
                      "usage": {"input_tokens": 1000, "output_tokens": 100}}))
    return 0


# ---------------------------------------------------------------- checks

counts = {"passed": 0, "failed": 0}


def check(name: str, ok: object, detail: object = "") -> None:
    counts["passed" if ok else "failed"] += 1
    print(f"{'pass' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n      {str(detail)[-3500:]}"), flush=True)


def run_tests(prefix: str, found: dict) -> int:
    """Run every `test_*` among a test file's globals, each in a folder of its own."""
    def body(work: Path) -> None:
        for name, test in list(found.items()):
            if name.startswith("test_"):
                (work / name).mkdir()
                test(work / name)
    return harness.run(prefix, body, lambda: (counts["passed"], counts["failed"]))


# ---------------------------------------------------------------- answers

def change(title: str = "Add a shout function", files: tuple = ("greet.py", "test_greet.py"), **more: object) -> dict:
    return {"title": title, "task": f"{title} to the project.", "files": list(files),
            "done": ["shout('a') returns 'A!'"], **more}


def plans(*changes: dict, **more: object) -> dict:
    entry = {"cost": more.pop("cost")} if "cost" in more else {}
    return {**entry, "answer": {"changes": list(changes) or [change()], **more}}


def builds(files: dict | None = None, subject: str = "Add a shout function", **more: object) -> dict:
    keys = ("for", "cost", "turns", "stop", "fail", "sleep", "kill", "repeat")
    entry = {key: more.pop(key) for key in keys if key in more}
    return {**entry, "files": GOOD if files is None else files,
            "answer": {"status": "done", "subject": subject, "body": "Asked for by the owner.", **more}}


def reviews(result: str = "pass", findings: list | None = None, items: int = 1, **more: object) -> dict:
    return {**more, "answer": {"done": [{"item": n, "result": result, "where": f"test_greet.py proves item {n}"}
                                        for n in range(1, items + 1)], "findings": findings or []}}


def finding(text: str, severity: str = "must-fix", file: str = "greet.py", line: int = 1) -> dict:
    return {"file": file, "line": line, "severity": severity, "text": text}


BASE = {"greet.py": 'def greet(name):\n    return f"hello {name}"\n',
        "test_greet.py": "import unittest\n\nfrom greet import greet\n\n\nclass Greet(unittest.TestCase):\n"
                         "    def test_greet(self):\n        self.assertEqual(greet('bo'), 'hello bo')\n"}
SHOUT = "\n\ndef shout(text):\n    return text.upper() + '!'\n"
TESTED = "\n    def test_shout(self):\n        self.assertEqual(shout('a'), 'A!')\n"
GOOD = {"greet.py": BASE["greet.py"] + SHOUT,
        "test_greet.py": BASE["test_greet.py"].replace("import greet", "import greet, shout") + TESTED}
BAD = {**GOOD, "greet.py": BASE["greet.py"] + SHOUT.replace("'!'", "'?'")}


# ---------------------------------------------------------------- repositories and runs

def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "init.defaultBranch=main", *args], cwd=cwd, capture_output=True, text=True,
                          check=True).stdout.strip()


def repo(path: Path, files: dict | None = None) -> Path:
    """A plain personal repository with one commit and no nonslop config."""
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "config", "user.name", "Owner")
    git(path, "config", "user.email", "owner@example.com")
    for name, text in (BASE if files is None else files).items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    git(path, "add", "--", *(BASE if files is None else files))
    git(path, "commit", "-qm", "First")
    return path


class Case:
    """One repository with a scripted model."""

    def __init__(self, work: Path, script: dict, files: dict | None = None, path: Path | None = None) -> None:
        self.repo = path or repo(work / "repo", files)
        self.model = work / "model"
        self.model.mkdir(parents=True)
        self.script(script)
        self.program = work / "program.py"
        self.program.write_text(PROGRAM)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith(("CLAUDE", "GIT_", "NONSLOP"))}
        self.env |= {"NONSLOP_MODEL_CMD": f"{sys.executable} {Path(__file__).resolve()}", "FAKE_MODEL": str(self.model),
                     "PYTHONDONTWRITEBYTECODE": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
        if not (ROOT / "plugin" / "tools" / "prove" / "model.py").is_file():
            (work / "stand_in").mkdir()
            (work / "stand_in" / "model.py").write_text(STAND_IN)
            self.env["PYTHONPATH"] = str(work / "stand_in")

    def script(self, entries: dict) -> None:
        (self.model / "script.json").write_text(json.dumps(entries))
        (self.model / "used.json").unlink(missing_ok=True)

    def run(self, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(self.program), *args], cwd=self.repo, env=self.env, input=stdin,
                              capture_output=True, text=True, timeout=240, check=False)

    def calls(self, role: str = "") -> list[dict]:
        found = [json.loads(path.read_text()) for path in sorted(self.model.glob("call-*.json"))]
        return [call for call in found if role in ("", call["role"])]

    def state(self) -> dict:
        """What the latest run remembers."""
        return json.loads(sorted(self.repo.glob(".claude/**/state.json"))[-1].read_text())


if __name__ == "__main__":
    sys.exit(main())
