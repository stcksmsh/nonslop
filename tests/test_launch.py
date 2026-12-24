"""The launcher of the tool-call hooks: cached compiled files, and what a hook that cannot load answers.

Runs the commands hooks.json names against copies of the plugin. Run: python3 tests/test_launch.py
"""
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, run

HOOKS = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:600]}")


def command(event: str, script: str) -> list[str]:
    """The arguments after `python3` of the one hooks.json command of `event` that names `script`."""
    found = [hook["command"] for entry in HOOKS[event] for hook in entry["hooks"] if script in hook["command"]]
    assert len(found) == 1, found
    return shlex.split(found[0])[1:]


GUARD = command("PreToolUse", "guard.py")
SLOP_PRE = command("PreToolUse", "slop.py")
SLOP_POST = command("PostToolUse", "slop.py")


def environment(**extra: str) -> dict:
    dropped = ("PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX", "SLOP_ALL", "SLOP_FAIL_OPEN")
    return {**{key: value for key, value in os.environ.items() if key not in dropped}, **extra}


def hook(plugin: Path, args: list[str], payload: dict, env: dict | None = None,
         *flags: str) -> subprocess.CompletedProcess:
    line = [arg.replace("${CLAUDE_PLUGIN_ROOT}", str(plugin)) for arg in args]
    return subprocess.run([sys.executable, *flags, *line], input=json.dumps(payload), capture_output=True,
                          text=True, check=False, env=env or environment())


def decision(result: subprocess.CompletedProcess) -> str:
    return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] if result.stdout.strip() else ""


def copy_plugin(work: Path, name: str) -> Path:
    plugin = work / name
    shutil.copytree(PLUGIN, plugin, ignore=shutil.ignore_patterns("__pycache__"))
    return plugin


def payloads(project: Path) -> tuple:
    base = {"cwd": str(project), "session_id": "s", "hook_event_name": "PreToolUse"}
    push = {**base, "tool_name": "Bash", "tool_input": {"command": "git push --force origin main"}}
    write = {**base, "tool_name": "Write",
             "tool_input": {"file_path": str(project / "a.py"), "content": "import os  # noqa\n"}}
    return (GUARD, push), (SLOP_PRE, write)


def test_cached(work: Path, project: Path) -> None:
    plugin, locked = copy_plugin(work, "cached"), copy_plugin(work, "read-only")
    folders = [path for path in (locked, *locked.rglob("*")) if path.is_dir()]
    for folder in folders:
        folder.chmod(0o555)
    try:
        for (args, payload), compiled in zip(payloads(project), ("scripts/__pycache__/guard",
                                                                  "tools/slopstop/__pycache__/slop"), strict=True):
            first = hook(plugin, args, payload)
            cached = list(plugin.glob(f"{compiled}.*.pyc"))
            check(f"{compiled}: the first call writes the compiled file", len(cached) == 1 and decision(first) == "deny",
                  first.stdout + first.stderr)
            second = hook(plugin, args, payload, None, "-v")
            check(f"{compiled}: the second call loads it", cached != [] and str(cached[0]) in second.stderr
                  and f"wrote {str(cached[0])!r}" not in second.stderr and second.stdout == first.stdout,
                  second.stderr[-600:])
            # the plugin's own folder is in the message of some refusals
            read_only = hook(locked, args, payload)
            check(f"{compiled}: a read-only plugin folder gives the same verdict",
                  read_only.stdout.replace(str(locked), str(plugin)) == first.stdout
                  and read_only.returncode == first.returncode and not list(locked.rglob("*.pyc")),
                  read_only.stdout + read_only.stderr)
    finally:
        for folder in folders:
            folder.chmod(0o755)


def test_old_python(work: Path, project: Path, unwired: Path) -> None:
    shadow = work / "old"
    shadow.mkdir()
    (shadow / "tomllib.py").write_text("raise ImportError('Python 3.10 has none')\n", encoding="utf-8")
    env = environment(PYTHONPATH=str(shadow))
    push = payloads(project)[0][1]
    wired = hook(PLUGIN, GUARD, push, env)
    check("old Python, wired: the guard refuses and says why", decision(wired) == "deny"
          and "nonslop needs Python 3.11+" in wired.stdout and "internal error" not in wired.stdout,
          wired.stdout + wired.stderr)
    silent = hook(PLUGIN, GUARD, {**push, "cwd": str(unwired)}, env)
    check("old Python, unwired: silent", silent.returncode == 0 and silent.stdout == "", silent.stdout + silent.stderr)


def test_failing_import(work: Path, project: Path, unwired: Path) -> None:
    plugin = copy_plugin(work, "broken")
    for script in ("scripts/guard.py", "tools/slopstop/slop.py"):
        with (plugin / script).open("a", encoding="utf-8") as handle:
            handle.write("\ndef (\n")
    for (args, payload), prefix in zip(payloads(project), ("nonslop", "slopstop"), strict=True):
        wired = hook(plugin, args, payload)
        check(f"{prefix} cannot load, wired: denied", wired.returncode == 0 and decision(wired) == "deny"
              and f"{prefix}: internal error, so this call was not checked (SyntaxError" in wired.stdout,
              wired.stdout + wired.stderr)
        silent = hook(plugin, args, {**payload, "cwd": str(unwired)})
        check(f"{prefix} cannot load, unwired: silent", silent.returncode == 0 and silent.stdout == "",
              silent.stdout + silent.stderr)
    after = hook(plugin, SLOP_POST, {**payloads(project)[1][1], "hook_event_name": "PostToolUse"})
    check("slop.py cannot load after a tool call: nothing is blocked", after.returncode == 0 and after.stdout == ""
          and "internal error" in after.stderr, after.stdout + after.stderr)


def test_error_at_load(work: Path, project: Path, unwired: Path) -> None:
    plugin = copy_plugin(work, "raising")
    for script in ("scripts/guard.py", "tools/slopstop/slop.py"):
        with (plugin / script).open("a", encoding="utf-8") as handle:
            handle.write("\nnot_defined_anywhere\n")
    for (args, payload), prefix in zip(payloads(project), ("nonslop", "slopstop"), strict=True):
        wired = hook(plugin, args, payload)
        check(f"{prefix} raises NameError at load, wired: denied", decision(wired) == "deny"
              and "(NameError" in wired.stdout, wired.stdout + wired.stderr)
        silent = hook(plugin, args, {**payload, "cwd": str(unwired)})
        check(f"{prefix} raises NameError at load, unwired: silent", silent.returncode == 0 and silent.stdout == "",
              silent.stdout + silent.stderr)


def test_broken_config_module(work: Path) -> None:
    """A linked worktree that lost its own config is still wired when nonslop_config.py cannot load."""
    plugin = copy_plugin(work, "no-config-module")
    for script in ("scripts/guard.py", "scripts/nonslop_config.py"):
        with (plugin / script).open("a", encoding="utf-8") as handle:
            handle.write("\ndef (\n")
    for where in ("in-main", "on-origin", "nowhere"):
        main, tree = work / where, work / f"{where}-tree"
        git = ["git", "-C", str(main), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q", "-b", "main", str(main)], check=True)
        if where == "on-origin":
            (main / ".nonslop.toml").write_text("[commands]\n", encoding="utf-8")
            subprocess.run([*git, "add", ".nonslop.toml"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "Start"], check=True)
        if where == "on-origin":
            subprocess.run([*git, "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
        subprocess.run([*git, "worktree", "add", "-q", "-b", "claude/x", str(tree)], check=True)
        if where == "on-origin":
            (tree / ".nonslop.toml").unlink()
            (main / ".nonslop.toml").unlink()
        elif where == "in-main":
            (main / ".nonslop.toml").write_text("[commands]\n", encoding="utf-8")
        result = hook(plugin, GUARD, payloads(tree)[0][1])
        check(f"config module broken, linked worktree, config {where}",
              decision(result) == ("" if where == "nowhere" else "deny") and result.returncode == 0,
              result.stdout + result.stderr)


def run_tests(work: Path) -> None:
    project, unwired = work / "project", work / "unwired"
    for path in (project, unwired):
        subprocess.run(["git", "init", "-q", str(path)], check=True)
    (project / ".nonslop.toml").write_text("[commands]\n", encoding="utf-8")
    test_cached(work, project)
    test_old_python(work, project, unwired)
    test_failing_import(work, project, unwired)
    test_error_at_load(work, project, unwired)
    test_broken_config_module(work)


if __name__ == "__main__":
    sys.exit(run("launch-", run_tests, lambda: (passed, failed)))
