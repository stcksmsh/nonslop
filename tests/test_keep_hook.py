"""Tests for the hook entries of `nonslop keep`: silent when nothing broke, bounded, and never a trap for the agent."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import test_keep
from harness import PLUGIN, run
from test_keep import check, yes
from test_keep import keep as typed

HOOK = PLUGIN / "tools" / "keep" / "keep_hook.py"
KEEP_CLI = "import sys; sys.path.insert(0, sys.argv.pop(1)); from keep_cli import cmd_keep; sys.exit(cmd_keep(sys.argv[1:]))"
PROGRAM = """import random, sys, time
if sys.argv[1] == "add":
    print(int(sys.argv[2]) + int(sys.argv[3]))
elif sys.argv[1] == "sub":
    print(int(sys.argv[2]) - int(sys.argv[3]))
"""
SUM = "print(int(sys.argv[2]) + int(sys.argv[3]))"
DIFFERENCE = "print(int(sys.argv[2]) - int(sys.argv[3]))"
SUB = 'elif sys.argv[1] == "sub":'
MUL = 'elif sys.argv[1] == "mul":\n    '


def hook(folder: Path, entry: str, session: str = "s", **more: object) -> subprocess.CompletedProcess[str]:
    event = {"prompt": "UserPromptSubmit", "stop": "Stop"}[entry]
    given = {"session_id": session, "cwd": str(folder), "hook_event_name": event, **more}
    env = {**os.environ, "CLAUDECODE": "1"}
    env.pop("CLAUDE_PROJECT_DIR", None)
    return subprocess.run([sys.executable, str(HOOK), entry], input=json.dumps(given), cwd=folder, env=env, check=False,
                          capture_output=True, text=True)


def silent(done: subprocess.CompletedProcess[str]) -> bool:
    return (done.returncode, done.stdout, done.stderr) == (0, "", "")


def keep(folder: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    """The command as an agent runs it."""
    env = {**os.environ, "CLAUDECODE": "1"}
    return subprocess.run([sys.executable, "-c", KEEP_CLI, str(HOOK.parent), *argv], cwd=folder, env=env, check=False,
                          capture_output=True, text=True)


def git(folder: Path, *argv: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *argv], cwd=folder, check=True,
                          capture_output=True, text=True).stdout


def project(work: Path, name: str, settings: str = "", recorded: bool = True) -> Path:
    folder = work / name
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    (folder / "calc.py").write_text(PROGRAM)
    if settings:
        (folder / ".nonslop/keep").mkdir(parents=True)
        (folder / ".nonslop/keep/keep.toml").write_text(settings)
        yes(folder, "check", "--trust")  # as it was written by hand
    if recorded:
        typed(folder, "add", "--", "python3 calc.py add 1 2")
        typed(folder, "add", "--", "python3 calc.py sub 5 1")
    git(folder, "add", "--", *git(folder, "ls-files", "-o").split())
    git(folder, "commit", "-qm", "start")
    return folder


def edit(folder: Path, old: str, new: str) -> None:
    text = (folder / "calc.py").read_text()
    if old not in text:
        raise ValueError(f"{old!r} is not in calc.py")
    (folder / "calc.py").write_text(text.replace(old, new))


def test_silence(work: Path) -> None:
    folder = project(work, "none", recorded=False)
    check("a project without a record never hears of it",
          silent(hook(folder, "prompt", prompt="hi")) and silent(hook(folder, "stop")))
    check("and gets no files", git(folder, "status", "--porcelain") == "")

    folder = project(work, "silent")
    first = hook(folder, "prompt", prompt="add a mul command")
    check("the first message of a session tells the agent of the record",
          first.returncode == 0 and "2 behaviours" in first.stdout and "keep check" in first.stdout, first)
    check("later ones say nothing", silent(hook(folder, "prompt", prompt="and quickly")))
    check("a stop without a change is silent", silent(hook(folder, "stop")))
    edit(folder, SUB, MUL + "print(int(sys.argv[2]) * int(sys.argv[3]))\n" + SUB)
    done = hook(folder, "stop")
    check("a stop after a change that broke nothing is silent", silent(done), done)
    ran = work / "ran"
    edit(folder, "import random, sys, time\n", f"import random, sys, time\nopen({str(ran)!r}, 'a').write('x')\n")
    hook(folder, "stop")
    runs = len(ran.read_text())
    check("a stop runs the program only when something changed since the last one",
          silent(hook(folder, "stop")) and 0 < runs == len(ran.read_text()), (runs, ran.read_text()))
    check("the project's tree is untouched", git(folder, "status", "--porcelain").split() == ["M", "calc.py"],
          git(folder, "status", "--porcelain"))


def test_break(work: Path) -> None:
    folder = project(work, "break")
    hook(folder, "prompt", prompt="tidy the code")
    edit(folder, "+ int", "- int")
    done = hook(folder, "stop")
    check("a break sends the agent back with the difference", done.returncode == 2 and "- 3" in done.stderr
          and "+ -1" in done.stderr and "keep accept" in done.stderr and done.stdout == "", done)
    done = hook(folder, "stop")
    check("a second stop with nothing changed lets it end and tells the user", done.returncode == 0
          and "1 recorded behaviour changed" in json.loads(done.stdout)["systemMessage"], done)
    hook(folder, "prompt", prompt="something else now")
    edit(folder, "import random", "import  random")
    done = hook(folder, "stop")
    check("the same break is not brought up again in this session", done.returncode == 0, done)
    edit(folder, SUB + "\n    " + DIFFERENCE, SUB + "\n    print(0)")
    done = hook(folder, "stop")
    check("but a new one is", done.returncode == 2 and "calc.py sub 5 1" in done.stderr, done)
    other = hook(folder, "stop", session="another")
    check("another session hears of all of them", other.returncode == 2 and "add 1 2" in other.stderr, other)
    (folder / "calc.py").write_text(PROGRAM)
    check("the fix makes it silent", silent(hook(folder, "stop", session="another")))


def test_limits(work: Path) -> None:
    folder = project(work, "moving")
    hook(folder, "prompt", prompt="x")
    codes = []
    for number in range(6):
        (folder / "calc.py").write_text(PROGRAM.replace("+ int", f"- {number + 1} - int"))
        codes.append(hook(folder, "stop").returncode)
    check("the same behaviours send it back at most twice a turn", codes == [2, 2, 0, 0, 0, 0], codes)

    folder = project(work, "slow", settings="budget = 2\n")
    hook(folder, "prompt", prompt="x")
    edit(folder, 'if sys.argv[1] == "add"', 'time.sleep(30)\nif sys.argv[1] == "add"')
    started = time.monotonic()
    done = hook(folder, "stop")
    took = time.monotonic() - started
    check("a program that became very slow does not hold the stop up", took < 15 and "Traceback" not in done.stderr,
          (took, done))
    check("and what was not reached is said, not passed over", "in time" in done.stderr + done.stdout, done)


def test_trouble(work: Path) -> None:
    folder = project(work, "trouble")
    hook(folder, "prompt", prompt="x")
    (folder / ".nonslop/keep/keep.toml").write_text("budget = 'soon'\n")
    done = hook(folder, "stop")
    check("settings that cannot be used send the agent back once", done.returncode == 2 and "budget" in done.stderr, done)
    check("not twice", hook(folder, "stop").returncode == 0)
    (folder / ".nonslop/keep/keep.toml").unlink()
    done = subprocess.run([sys.executable, str(HOOK), "stop"], input="not json", cwd=folder, check=False,
                          capture_output=True, text=True)
    check("input that cannot be read lets the agent stop", done.returncode == 0 and "Traceback" not in done.stderr, done)
    edit(folder, "+ int", "- int")
    done = hook(folder, "stop", session="b", last_assistant_message="BLOCKED: x")
    check("an agent that is blocked is left alone", done.returncode == 0, done)


def test_subagents(work: Path) -> None:
    folder = project(work, "agents")
    edit(folder, "+ int", "- int")
    given = {"hook_event_name": "PreToolUse", "tool_name": "SubagentHandback", "tool_input": {"message": "DONE"},
             "agent_id": "a1"}
    done = hook(folder, "stop", agent_type="nonslop:builder", **given)
    check("a builder's hand-back is held when something broke", done.returncode == 2 and "add 1 2" in done.stderr, done)
    check("other agents hand back freely", silent(hook(folder, "stop", session="t", agent_type="Explore", **given)))


def test_messages(work: Path) -> None:
    folder = project(work, "messages")
    hook(folder, "prompt", prompt="From now on `add` prints the sum with two decimals, please.")
    edit(folder, SUM, 'print(f"{int(sys.argv[2]) + int(sys.argv[3]):.2f}")')
    done = hook(folder, "stop")
    [name] = [path.stem for path in (folder / ".nonslop/keep/checks").glob("*.toml") if "add" in path.stem]
    check("a wanted change is shown once, with the check's name", done.returncode == 2 and name in done.stderr, done)
    said = keep(folder, "accept", name, "--because", "prints the sum with two decimals")
    check("the agent accepts it with the words of the message", said.returncode == 0, said)
    check("then the stop is silent", silent(hook(folder, "stop")))
    [other] = [path.stem for path in (folder / ".nonslop/keep/checks").glob("*.toml") if "sub" in path.stem]
    keep(folder, "retire", other, "--because", "it seemed unused")
    done = hook(folder, "stop")
    check("what an agent takes out without a request is told to the user", done.returncode == 0
          and "it seemed unused" in done.stdout, done)
    check("once", silent(hook(folder, "stop")))
    path = folder / f".nonslop/keep/checks/{name}.toml"
    path.write_text(path.read_text().replace("3.00", "4.00"))
    edit(folder, "+ int(sys.argv[3])", "+ int(sys.argv[3]) + 1")
    done = hook(folder, "stop")
    check("so is a record edited by hand to fit", done.returncode == 0 and "by hand" in done.stdout and name in done.stdout, done)
    hook(folder, "prompt", session="later", prompt="x")
    path.unlink()
    done = hook(folder, "stop", session="later")
    check("and a check whose file was deleted", done.returncode == 0 and "by hand" in done.stdout, done)

    folder = project(work, "learning", settings="learn_prompts = true\nask_for_checks = true\n")
    text = "Add `mul`.\n\n```\n$ python3 calc.py mul 2 3\n6\n```\n\n- `mul` must refuse a word with an error.\n"
    done = hook(folder, "prompt", prompt=text)
    [ledger] = (folder / ".nonslop/keep/requests").glob("*.toml")
    check("with learn_prompts a message enters the ledger",
          "1 example" in done.stdout and "refuse a word" in ledger.read_text(), done)
    hook(folder, "prompt", prompt="<task-notification>`x` must be done</task-notification>")
    check("a notification is no request", len(list((folder / ".nonslop/keep/requests").glob("*.toml"))) == 1)
    check("and the user is told where the text of it now is", "requests/message-1" in hook(folder, "stop").stdout)
    yes(folder, "check", "--trust")
    edit(folder, SUB, MUL + SUM + "\n" + SUB)
    done = hook(folder, "stop")
    check("an example that is not met is told",
          done.returncode == 2 and "- 6" in done.stderr and "+ 5" in done.stderr, done)
    check("and, with ask_for_checks, a rule nothing checks", "refuse a word" in done.stderr, done)
    edit(folder, MUL + SUM, MUL + SUM.replace("+", "*"))
    done = hook(folder, "stop")
    check("each is said once", done.returncode == 0 and done.stderr == "", done)


def test_wiring() -> None:
    wired = json.loads((HOOK.parent / "hooks.json").read_text())["hooks"]
    entries = [(event, one.get("matcher", ""), call["command"].split()[-1], call["timeout"])
               for event, group in wired.items() for one in group for call in one["hooks"]]
    check("hooks.json wires every entry with a time limit", sorted(entries) == [
        ("PreToolUse", "^SubagentHandback$", "stop", 120), ("Stop", "", "stop", 120),
        ("SubagentStop", "^nonslop:builder$", "stop", 120), ("UserPromptSubmit", "", "prompt", 10)], entries)


def body(work: Path) -> None:
    os.environ["XDG_STATE_HOME"] = str(work / "state")  # not the real one
    for test in (test_silence, test_break, test_limits, test_trouble, test_subagents, test_messages):
        test(work)
    test_wiring()


if __name__ == "__main__":
    sys.exit(run("keep-hook-", body, lambda: (test_keep.passed, test_keep.failed)))
