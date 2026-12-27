#!/usr/bin/env python3
"""Let another coding agent ask the guards before a tool call: `adapter.py codex|gemini|cursor|opencode|json`.

Reads that agent's hook input on stdin, puts the call to guard.py and slop.py as Claude Code would send it, and
answers in the agent's own form. `json` is the neutral form, for any other agent:

    in   {"cwd": "/repo", "tool": "shell", "input": {"command": "git status"}, "session": "s1"}
    out  {"decision": "allow"}  or  {"decision": "deny", "reason": "..."}

`tool` is one of KINDS. A tool the adapter does not know is refused by name, never let through: the user can add
`--harmless <name or pattern>` to the hook's command. An error of any kind ends in a refusal, exit code 2.
`--config` prints what to put into the agent's settings.
"""
import argparse
import fnmatch
import json
import logging
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
HOOKS = (("tools/slopstop/slop.py", "hook", "pre"), ("scripts/guard.py",))
SECONDS = 100  # for all hooks of one call; the agents' own limit must be longer, as some let a call through at it
KINDS = ("shell", "read", "search", "write", "edit", "patch", "delete", "harmless")


def names(**kinds: str) -> dict:
    return {name: kind for kind, listed in kinds.items() for name in listed.split()}


TOOLS = {
    "json": {kind: kind for kind in KINDS},
    "codex": names(shell="Bash", patch="apply_patch", read="view_image",
                   harmless="update_plan spawn_agent send_input wait_agent close_agent"),
    "gemini": names(shell="run_shell_command", read="read_file", write="write_file", edit="replace",
                    search="read_many_files grep_search search_file_content",
                    harmless="glob list_directory ask_user write_todos activate_skill get_internal_docs enter_plan_mode "
                             "exit_plan_mode tracker_create_task tracker_update_task tracker_get_task "
                             "tracker_list_tasks tracker_add_dependency tracker_visualize update_topic "
                             "google_web_search web_fetch complete_task list_mcp_resources"),
    "cursor": names(shell="Shell", read="Read", write="Write", search="Grep", delete="Delete", harmless="Task"),
    "opencode": names(shell="bash shell", read="read", write="write", edit="edit", search="grep",
                      patch="patch apply_patch",
                      harmless="glob list todowrite todoread webfetch websearch question skill task subagent"),
}
PATHS = ("file_path", "filePath", "path", "absolute_path", "target_file")
FOLDERS = ("dir_path", "workdir", "working_directory")
PATCH_FILE = ("*** Add File: ", "*** Update File: ", "*** Delete File: ")


class Refused(Exception):
    """The call cannot be put to the guards."""


def first(given: dict, keys: tuple, what: str, needed: bool = True) -> str:
    for key in keys:
        if given.get(key) is not None:
            if not isinstance(given[key], str):
                raise Refused(f"its `{key}` is not text")
            return given[key]
    if needed:
        raise Refused(f"it names no {what} (it has: {', '.join(sorted(map(str, given))) or 'nothing'})")
    return ""


def patch_calls(text: str, cwd: str) -> list:
    """The file changes of a `*** Begin Patch` text, each as the edit, write or removal it amounts to."""
    calls, path, old, new, adding = [], None, [], [], False

    def flush() -> None:
        if path is not None and (old or new or adding):
            change = {"content": "\n".join(new) + "\n"} if adding else {
                "old_string": "\n".join(old), "new_string": "\n".join(new)}
            calls.append(("Write" if adding else "Edit", {"file_path": os.path.join(cwd, path), **change}))
        old.clear()
        new.clear()

    for line in text.splitlines():
        if line.startswith(PATCH_FILE):
            flush()
            head, path = line.split(": ", 1)
            path, adding = path.strip(), head == "*** Add File"
            if head == "*** Delete File":
                calls.append(("Bash", {"command": shlex.join(["rm", path])}))
                path = None
        elif line.startswith("*** Move to: "):
            if path is None:
                raise Refused("its patch moves a file it does not name")
            calls.append(("Bash", {"command": shlex.join(["mv", path, line.split(": ", 1)[1].strip()])}))
        elif line.startswith("@@"):
            flush()
        elif line.startswith("***"):
            if line.strip() not in ("*** Begin Patch", "*** End Patch", "*** End of File"):
                raise Refused(f"its patch has a line this adapter does not know: {line[:60]}")
        elif path is not None:
            if line[:1] != "+":
                old.append(line[1:])
            if line[:1] != "-":
                new.append(line[1:])
    flush()
    if not calls:
        raise Refused("its patch changes no file this adapter can see")
    return calls


def claude_calls(kind: str, given: dict, cwd: str) -> list:
    """The call as the (tool, input) pairs Claude Code would send for it."""
    if kind == "harmless":
        return []
    if kind == "shell":
        command = given.get("command")
        if isinstance(command, list) and all(isinstance(word, str) for word in command):
            given = {**given, "command": shlex.join(command)}
        command, folder = first(given, ("command",), "command"), first(given, FOLDERS, "folder", needed=False)
        return [("Bash", {"command": f"cd {shlex.quote(folder)} && {command}" if folder else command,
                          "run_in_background": bool(given.get("is_background") or given.get("background"))})]
    if kind == "patch":
        return patch_calls(first(given, ("command", "patchText", "patch"), "patch"), cwd)
    if kind == "search":
        base = first(given, ("path", "dir_path"), "folder", needed=False)
        globs = [given[key] for key in ("glob", "include", "include_pattern") if given.get(key)]
        globs = [glob for listed in globs for glob in (listed if isinstance(listed, list) else [listed])]
        if not all(isinstance(glob, str) for glob in globs):
            raise Refused("its file pattern is not text")
        return [("Grep", {"path": base, "glob": glob}) for glob in globs or [""]]
    path = os.path.join(cwd, os.path.expanduser(first(given, PATHS, "file")))
    if kind == "read":
        return [("Read", {"file_path": path})]
    if kind == "delete":
        return [("Bash", {"command": shlex.join(["rm", path])})]
    if kind == "write":
        return [("Write", {"file_path": path, "content": first(given, ("content", "contents"), "content")})]
    return [("Edit", {"file_path": path, "old_string": first(given, ("old_string", "oldString"), "old text"),
                      "new_string": first(given, ("new_string", "newString"), "new text"),
                      "replace_all": bool(given.get("replaceAll") or given.get("allow_multiple"))})]


def ask(hook: tuple, call: dict, until: float) -> str:
    """Why this hook refuses the call, or "" when it does not."""
    start = [sys.executable, str(SCRIPTS / "launch.py")] if os.name == "nt" else ["sh", str(SCRIPTS / "hook.sh")]
    done = subprocess.run([*start, *hook], input=json.dumps(call), capture_output=True, text=True, encoding="utf-8",
                          cwd=call["cwd"], timeout=max(until - time.monotonic(), 1), check=False)
    if done.returncode:
        raise Refused(f"{hook[0]} failed with exit code {done.returncode}: {done.stderr.strip()[-300:]}")
    if not done.stdout.strip():
        return ""
    answer = json.loads(done.stdout).get("hookSpecificOutput") or {}
    if answer.get("permissionDecision") in ("deny", "ask"):  # these agents have no working "ask"
        return answer.get("permissionDecisionReason") or f"{hook[0]} refused it"
    return ""


def judge(agent: str, sent: dict, harmless: list) -> str:
    """Why the call is refused, or ""."""
    tool = sent.get("tool" if agent == "json" else "tool_name")
    given = sent.get("input" if agent == "json" else "tool_input")
    if not isinstance(tool, str) or not tool:
        raise Refused("the hook input names no tool")
    roots = sent.get("workspace_roots")
    cwd = sent.get("cwd") or (roots[0] if isinstance(roots, list) and roots else "")
    if not isinstance(cwd, str) or not os.path.isdir(cwd):
        raise Refused(f"the hook input for `{tool}` names no existing folder as `cwd`")
    if any(fnmatch.fnmatchcase(tool, pattern) for pattern in harmless):
        return ""
    base = {"cwd": cwd, "session_id": str(sent.get("session" if agent == "json" else "session_id")
                                          or sent.get("conversation_id") or ""),
            "agent_id": str(sent.get("agent") or "") if agent == "json" else "", "hook_event_name": "PreToolUse"}
    kind = TOOLS[agent].get(tool)
    try:
        if kind is None:
            raise Refused("this adapter does not know what it does. If it cannot change files, run commands or read "
                          f"secrets, the user can add `--harmless {shlex.quote(tool)}` to the hook's command")
        if kind != "harmless" and not isinstance(given, dict):
            raise Refused("its input is not an object")
        calls = claude_calls(kind, given, cwd)
    except Refused as error:
        import launch  # here only: a call that can be put to the guards does not need it

        if not launch.wired(base, True):
            return ""
        return f"nonslop: the tool `{tool}` was not checked, so it is refused: {error}."
    until = time.monotonic() + SECONDS
    for name, tool_input in calls:
        for hook in HOOKS[1:] if name in ("Read", "Grep") else HOOKS:
            if reason := ask(hook, {**base, "tool_name": name, "tool_input": tool_input}, until):
                return reason
    return ""


def answer(agent: str, reason: str) -> str:
    if agent == "codex":
        return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                  "permissionDecisionReason": reason}}) if reason else ""
    if agent == "cursor":
        return json.dumps({"permission": "deny", "user_message": reason, "agent_message": reason} if reason
                          else {"permission": "allow"})
    return json.dumps({"decision": "deny", "reason": reason} if reason else {"decision": "allow"})


def config(agent: str) -> str:
    """The agent's settings for this hook. `|| exit 2` refuses the call also when Python itself is missing."""
    if agent == "opencode":
        module = (SCRIPTS.parent / "adapters" / "opencode.js").as_uri()
        return (f"// .opencode/plugins/nonslop.js\nexport {{ default }} from {json.dumps(module)}\n"
                f"// OpenCode 1.x instead:\n// export {{ Nonslop }} from "
                f"{json.dumps(module.replace('opencode.js', 'opencode-v1.js'))}")
    if os.name == "nt":
        # neither the quoting nor `|| exit 2` below is safe in every shell an agent may use there, and a hook that
        # does not start lets the call through
        raise SystemExit("On Windows there are no settings for this agent yet, and a hook that is wrong there would let "
                         "calls through: nothing was printed. Run the agent inside WSL and ask again there.")
    command = f"python3 {shlex.quote(str(SCRIPTS / 'adapter.py'))} {agent} || exit 2"
    hook = {"type": "command", "command": command}
    files = {
        "codex": (".codex/hooks.json", {"hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [
            {**hook, "timeout": SECONDS + 20}]}]}}),
        "gemini": (".gemini/settings.json", {"hooks": {"BeforeTool": [{"matcher": ".*", "hooks": [
            {**hook, "name": "nonslop", "timeout": (SECONDS + 20) * 1000}]}]}}),
        "cursor": (".cursor/hooks.json", {"version": 1, "hooks": {"preToolUse": [
            {"command": command, "timeout": SECONDS + 20, "failClosed": True}]}}),
    }
    if agent not in files:
        return command
    print(f"put this into {files[agent][0]}:", file=sys.stderr)
    return json.dumps(files[agent][1], indent=2)


def main() -> int:
    parser = argparse.ArgumentParser(description="Ask the nonslop guards before another agent's tool call.")
    parser.add_argument("agent", choices=sorted(TOOLS))
    parser.add_argument("--harmless", action="append", default=[], help="a tool name or pattern to let through")
    parser.add_argument("--config", action="store_true", help="print the agent's settings for this hook")
    options = parser.parse_args()
    if options.config:
        print(config(options.agent))
        return 0
    try:
        sent = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(sent, dict):
            raise Refused("the hook input is not an object")
        sys.stdout.write(answer(options.agent, judge(options.agent, sent, options.harmless)))
        return 0
    except Refused as error:
        reason = str(error)
    except Exception as error:  # whatever it is: an agent reads any exit code but 2 as "go on"
        logging.getLogger("adapter").exception("the guards could not be asked")
        reason = f"{type(error).__name__}: {error}"
    print(f"nonslop: this call was not checked, so it is refused ({reason}). Do not retry it in another form; "
          "report it to the user.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
