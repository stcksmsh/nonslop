#!/usr/bin/env python3
"""Append a hook event to a JSONL log in the project scratch dir.

Used for PermissionDenied: the log shows which calls auto mode refused, so the
allow list can be extended from data instead of guesses. The gate scripts
import `append` to log their own decisions the same way.

`worktree-owner` runs after Bash instead: when a subagent's command was a
`git worktree add`, it records which agent made which worktree, so a cloud
hand-back is redirected only to a worktree its own builder made (done_check.handback_tree).
Usage: log_event.py <event-name>   (hook JSON on stdin)
"""

import json
import shlex
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nonslop_config import (git_out, load_config, read_hook_input, read_json, start_dir, state_dir,  # noqa: E402
                            write_json)

OWNERS = "worktree-owners.json"
FRESH_NS = 120 * 10**9  # a worktree whose stamp is older than this when the hook runs was not made by its command
SKEW_NS = 5 * 10**9  # a stamp this far ahead of the hook's clock still counts as just made


def append(config: dict, root: Path, event: str, record: dict) -> None:
    """Add one line to <scratch>/nonslop/<event>.jsonl in the main checkout, so what a builder's
    hooks logged is still there after its worktree is removed. A log that cannot be written must
    not change what the calling hook decides, so the failure is dropped."""
    record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event, **record}
    try:
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with (state_dir(config, root) / f"{event}.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(line)
    except (OSError, TypeError, ValueError):
        pass


def worktree_stamp(tree: Path) -> int | None:
    """When the linked worktree at `tree` was added: the mtime of its admin dir's `commondir`, which git writes
    once at `worktree add` and `worktree move` keeps. A worktree removed and added again gets a new stamp. None
    for the main checkout or a folder that is no worktree."""
    code, out = git_out(["rev-parse", "--absolute-git-dir"], tree)
    try:
        return (Path(out) / "commondir").stat().st_mtime_ns if code == 0 and out else None
    except OSError:
        return None


def added_worktree_words(command: str) -> list[str]:
    """The words after `worktree add` in a shell command, or [] when it adds no worktree."""
    if "worktree" not in command:
        return []
    try:
        words = shlex.split(command)
    except ValueError:
        return []
    for n in range(len(words) - 1):
        if words[n] == "worktree" and words[n + 1] == "add":
            return words[n + 2:]
    return []


def worktree_branches(cwd: Path) -> list[tuple[str, str]]:
    """(branch, path) of each worktree of the repository at `cwd` that has a branch checked out."""
    code, out = git_out(["worktree", "list", "--porcelain"], cwd)
    found, path = [], ""
    for line in out.splitlines() if code == 0 else []:
        if line.startswith("worktree "):
            path = line.removeprefix("worktree ")
        elif line.startswith("branch refs/heads/"):
            found.append((line.removeprefix("branch refs/heads/"), path))
    return found


def named_worktrees(cwd: Path, words: list[str]) -> list[tuple[str, str]]:
    """(branch, path) of each worktree on a branch whose branch or path is one of `words`."""
    paths = {(cwd / word).resolve() for word in words if not word.startswith("-")}
    return [(branch, path) for branch, path in worktree_branches(cwd)
            if branch in words or Path(path).resolve() in paths]


def record_worktree_owner(hook_input: dict) -> None:
    """After a subagent's `git worktree add`, record it as the maker of each linked worktree whose branch or path
    the command names and that the command made. The worktree list after the command is the truth, so `-b`, `-B`,
    quoting and `--detach` need no parsing here. A worktree counts as made by the command only when its stamp is
    at most FRESH_NS old by the hook's clock, so a failed add naming an existing branch or path, or a start point
    `claude/x` in `-b claude/y ../y claude/x`, takes nothing over. A record is replaced only by a new, fresh
    stamp: a worktree added again gets one, so the latest maker wins."""
    tool_input = hook_input.get("tool_input")
    agent, command = hook_input.get("agent_id"), tool_input.get("command") if isinstance(tool_input, dict) else None
    if not agent or not isinstance(command, str) or not (words := added_worktree_words(command)):
        return
    cwd = start_dir(hook_input)
    loaded = load_config(cwd)
    if loaded is None or not (made := named_worktrees(cwd, words)):
        return
    owners_file = state_dir(loaded[0], cwd) / OWNERS
    with owners_file.with_suffix(".lock").open("a") as handle:
        try:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        except ImportError:
            pass
        owners = read_json(owners_file)
        before, now = dict(owners), time.time_ns()
        for branch, path in made:
            stamp = worktree_stamp(Path(path))
            known = owners.get(branch)
            if (stamp is None or not -SKEW_NS <= now - stamp <= FRESH_NS
                    or (isinstance(known, dict) and known.get("made") == stamp)):
                continue
            owners[branch] = {"path": path, "made": stamp, "agent": agent,
                              "session": hook_input.get("session_id", ""), "ts": round(time.time())}
        if owners != before:
            write_json(owners_file, owners)


def main() -> int:
    event = sys.argv[1] if len(sys.argv) > 1 else "event"
    hook_input = read_hook_input()
    if event == "worktree-owner":
        # A failed record must not fail the Bash call it follows: it is logged, not raised.
        try:
            record_worktree_owner(hook_input)
        except (OSError, ValueError) as error:
            try:
                loaded = load_config(start_dir(hook_input))
            except (OSError, ValueError):
                loaded = None
            if loaded is not None:
                append(*loaded, "worktree-owner", {"error": repr(error), "agent": hook_input.get("agent_id", "")})
        return 0
    loaded = load_config(start_dir(hook_input))
    if loaded is None:
        return 0
    config, root = loaded
    append(config, root, event, {"input": hook_input})
    return 0


if __name__ == "__main__":
    sys.exit(main())
