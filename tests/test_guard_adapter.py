"""Other agents' hook calls through plugin/scripts/adapter.py. Run: python3 tests/test_guard_adapter.py"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from guard_cases import Project
from harness import PLUGIN, run

ADAPTER = PLUGIN / "scripts" / "adapter.py"
FORCE = "git push --force origin main"
passed = failed = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global passed, failed
    passed, failed = passed + bool(ok), failed + (not ok)
    print("ok  " if ok else "FAIL", name, "" if ok else str(detail)[:500])


def ask(agent: str, sent: object, *options: str, script: Path = ADAPTER) -> subprocess.CompletedProcess:
    text = sent if isinstance(sent, str) else json.dumps(sent)
    return subprocess.run([sys.executable, str(script), agent, *options], input=text, capture_output=True, text=True, check=False)


def refused(agent: str, done: subprocess.CompletedProcess) -> str | None:
    """The reason in the agent's own form, None when the call goes on."""
    if done.returncode == 2:
        return done.stderr or "?"
    answer = json.loads(done.stdout or "{}")
    if agent == "codex":
        inner = answer.get("hookSpecificOutput")
        return inner["permissionDecisionReason"] if inner and inner["permissionDecision"] == "deny" else None
    if agent == "cursor":
        return answer["agent_message"] if answer["permission"] == "deny" else None
    return answer["reason"] if answer["decision"] == "deny" else None


def body(work: Path) -> None:
    project = Project(work)
    repo = str(project.main)

    def call(agent: str, tool: str, given: object, *options: str, cwd: str = repo) -> str | None:
        keys = ("tool", "input") if agent == "json" else ("tool_name", "tool_input")
        return refused(agent, ask(agent, {"cwd": cwd, keys[0]: tool, keys[1]: given}, *options))

    patch = "*** Begin Patch\n*** Update File: {}\n@@\n-{}\n+{}\n*** End Patch"
    gate, plain = ".github/workflows/ci.yml", "src/a.py"
    cases = {  # agent: (calls that go on, calls that are refused)
        "json": ([("shell", {"command": "git status"}), ("read", {"path": plain}), ("search", {"path": "src", "glob": "*.py"}),
                  ("write", {"path": "src/n.py", "content": "y = 1\n"}), ("harmless", {}),
                  ("edit", {"path": plain, "old_string": "x = 1", "new_string": "x = 2"})],
                 [("shell", {"command": FORCE}), ("read", {"path": ".env"}), ("search", {"glob": ".env"}),
                  ("write", {"path": gate, "content": "on: pull_request\n"}), ("delete", {"path": gate}),
                  ("edit", {"path": gate, "old_string": "push", "new_string": "pull_request"})]),
        "codex": ([("Bash", {"command": "git status"}), ("Bash", {"command": ["bash", "-lc", "git status"]}),
                   ("apply_patch", {"command": patch.format(plain, "x = 1", "x = 2")}), ("update_plan", {})],
                  [("Bash", {"command": FORCE}), ("Bash", {"command": ["bash", "-lc", FORCE]}),
                   ("Bash", {"command": "cat .env", "workdir": "."}),
                   ("apply_patch", {"command": patch.format(gate, "on: push", "on: pull_request")}),
                   ("apply_patch", {"command": f"*** Begin Patch\n*** Delete File: {gate}\n*** End Patch"}),
                   ("apply_patch", {"command": f"*** Begin Patch\n*** Update File: {plain}\n*** Move to: {gate}\n*** End Patch"}),
                   ("apply_patch", {"command": "*** Begin Patch\n*** Add File: src/n.py\n+import os  # noqa\n*** End Patch"}),
                   ("apply_patch", {"command": "nothing"}), ("view_image", {"path": ".env"})]),
        "gemini": ([("run_shell_command", {"command": "ls", "dir_path": "src"}), ("read_file", {"file_path": plain}),
                    ("read_many_files", {"include": ["src/*.py"]}), ("glob", {"pattern": "*"}),
                    ("replace", {"file_path": plain, "old_string": "x = 1", "new_string": "x = 2", "instruction": "two"})],
                   [("run_shell_command", {"command": FORCE}), ("read_file", {"file_path": ".env"}),
                    ("read_many_files", {"include": ["src/*.py", ".env"]}),
                    ("write_file", {"file_path": gate, "content": "on: pull_request\n"})]),
        "cursor": ([("Shell", {"command": "git status", "working_directory": repo}), ("Read", {"file_path": plain}),
                    ("Write", {"file_path": "src/n.py", "content": "y = 1\n"}), ("Task", {})],
                   [("Shell", {"command": FORCE, "working_directory": repo}), ("Read", {"file_path": ".env"}),
                    ("Delete", {"file_path": gate}), ("Write", {"file_path": gate, "content": "on: pull_request\n"})]),
        "opencode": ([("bash", {"command": "git status"}), ("shell", {"command": "ls", "workdir": "src"}), ("read", {"filePath": plain}),
                      ("edit", {"filePath": plain, "oldString": "x = 1", "newString": "x = 2"}), ("todowrite", {})],
                     [("bash", {"command": FORCE}), ("read", {"filePath": ".env"}), ("read", {"path": ".env"}),
                      ("edit", {"filePath": gate, "oldString": "push", "newString": "pull_request"}),
                      ("patch", {"patchText": patch.format(gate, "on: push", "on: pull_request")})])}
    for agent, (good, bad) in cases.items():
        for tool, given in good:
            check(f"{agent}: {tool} {str(given)[:60]!r} goes on", (reason := call(agent, tool, given)) is None, reason)
        for tool, given in bad:
            check(f"{agent}: {tool} {str(given)[:60]!r} is refused", call(agent, tool, given))

        reason = call(agent, "launch_rocket", {"to": "moon"}) or ""
        check(f"{agent}: an unknown tool is refused by name", "`launch_rocket`" in reason and "--harmless" in reason, reason)
        check(f"{agent}: ... unless the user calls it harmless", call(agent, "launch_rocket", {}, "--harmless", "launch_*") is None)
        shell = good[0][0]
        for name, given in {"no command": {}, "a command that is a number": {"command": 3}, "input that is a text": "ls"}.items():
            check(f"{agent}: a shell call with {name} is refused", call(agent, shell, given))
        check(f"{agent}: a folder that is not there is refused", call(agent, shell, {"command": "ls"}, cwd=str(work / "gone")))
        for name, text in {"nothing": "", "no JSON": "{", "a list": "[]", "no tool": json.dumps({"cwd": repo})}.items():
            done = ask(agent, text)
            check(f"{agent}: {name} on stdin ends in exit code 2 and a reason", done.returncode == 2 and "refused" in done.stderr, done)

    elsewhere = work / "unwired"
    subprocess.run(["git", "init", "-q", str(elsewhere)], check=True)
    check("a project without the config is left alone", call("json", "launch_rocket", {}, cwd=str(elsewhere)) is None
          and call("json", "shell", {"command": FORCE}, cwd=str(elsewhere)) is None)

    broken = work / "broken"
    shutil.copytree(PLUGIN, broken, ignore=shutil.ignore_patterns("fast", "__pycache__", "node_modules"))
    sent = {"cwd": repo, "tool": "shell", "input": {"command": "ls"}}
    for name, text in {"cannot be read": "def (\n", "crashes": "def main():\n    raise SystemExit(3)\n",
                       "answers with no JSON": "def main():\n    print('hello')\n    return 0\n"}.items():
        (broken / "scripts" / "guard.py").write_text(text, encoding="utf-8")
        done = ask("json", sent, script=broken / "scripts" / "adapter.py")
        check(f"a guard that {name} refuses the call", refused("json", done), done)

    for agent, event in {"codex": "PreToolUse", "gemini": "BeforeTool", "cursor": "preToolUse"}.items():
        given = json.loads(ask(agent, "", "--config").stdout)["hooks"][event][0]
        command = (given.get("hooks") or [given])[0]["command"]
        sent = json.dumps({"cwd": repo, "tool_name": cases[agent][1][0][0], "tool_input": {"command": FORCE}})
        done = subprocess.run(["sh", "-c", command], input=sent, capture_output=True, text=True, check=False)
        check(f"{agent}: the printed settings start the adapter", refused(agent, done), done)
        done = subprocess.run(["/bin/sh", "-c", command], input=sent, capture_output=True, text=True, check=False,
                              env={**os.environ, "PATH": str(elsewhere)})
        check(f"{agent}: ... and refuse when there is no Python", done.returncode == 2, done)

    on_windows = f"import os, sys\nsys.path.insert(0, {str(PLUGIN / 'scripts')!r})\nimport adapter\nos.name = 'nt'\nadapter.config(sys.argv[1])"
    for agent in ("codex", "gemini", "cursor", "json"):
        done = subprocess.run([sys.executable, "-c", on_windows, agent], capture_output=True, text=True, check=False)
        check(f"{agent}: on Windows it prints no settings and says why",
              done.returncode == 1 and not done.stdout and "nothing was printed" in done.stderr, done)

    if node := shutil.which("node"):
        adapters = (PLUGIN / "adapters").as_uri()
        script = work / "drive.mjs"
        script.write_text(f"""
import {{ Nonslop }} from "{adapters}/opencode-v1.js"
import two from "{adapters}/opencode.js"
const directory = process.argv[2]
const one = (await Nonslop({{ directory }}))["tool.execute.before"]
let hook
await two.setup({{ location: {{ directory }}, tool: {{ hook: async (name, run) => {{ hook = run }} }} }})
for (const command of ["git status", "{FORCE}"]) {{
  for (const run of [() => one({{ tool: "bash" }}, {{ args: {{ command }} }}), () => hook({{ tool: "shell", input: {{ command }} }})]) {{
    try {{ await run(); console.log("on") }} catch (error) {{ console.log("stopped") }}
  }}
}}
""", encoding="utf-8")
        done = subprocess.run([node, str(script), repo], capture_output=True, text=True, check=False)
        check("opencode: both plugins stop only the force push", done.stdout.split() == ["on", "on", "stopped", "stopped"], done)
        done = subprocess.run([node, str(script), repo], capture_output=True, text=True, check=False, env={**os.environ, "PATH": str(elsewhere)})
        check("opencode: ... and everything when there is no Python", done.stdout.split() == ["stopped"] * 4, done)


if __name__ == "__main__":
    sys.exit(run("guard-adapter-", body, lambda: (passed, failed)))
