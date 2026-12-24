#!/usr/bin/env python3
"""Start a hook that runs before or after a tool call: `launch.py <script under the plugin> [args]`.

Python keeps a compiled copy of an imported module, never of the script it is started with, so the two
large hooks (guard.py, slop.py) are imported from here instead of compiled again on every tool call. In a
read-only plugin folder nothing is cached and everything else is the same.

This file must load on any Python 3 and with any other file of the plugin broken.
"""
import importlib
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
def walk_up(cwd: Path, names: tuple) -> bool:
    """Whether a file in `names` is in `cwd` or above it inside its repository, or, outside every repository,
    directly below `cwd`."""
    for directory in (cwd, *cwd.parents):
        if any((directory / name).is_file() for name in names):
            return True
        if (directory / ".git").exists():
            return False
    return any((child / name).is_file() for child in cwd.iterdir() for name in names)


def linked_elsewhere(cwd: Path) -> bool:
    """wired_elsewhere of nonslop_config, for when that file is the broken one: a linked worktree whose main
    checkout or origin's default branch has the config."""
    top = next((d for d in (cwd, *cwd.parents) if (d / ".git").exists()), None)
    if top is None or not (top / ".git").is_file():
        return False
    gitdir = (top / ".git").read_text(encoding="utf-8").partition(":")[2].strip()  # <main>/.git/worktrees/<name>
    return ((top / gitdir).resolve().parents[2] / ".nonslop.toml").is_file() or any(
        subprocess.run(["git", "-C", str(top), "cat-file", "-e", f"origin/{branch}:.nonslop.toml"],
                       capture_output=True, check=False).returncode == 0 for branch in ("HEAD", "main", "master"))


def wired(hook_input: dict, slop: bool) -> bool:
    """Whether the hook that failed to load would have judged a call here."""
    cwd = Path(hook_input.get("cwd") or os.getcwd())
    try:
        config = importlib.import_module("nonslop_config")
        start = config.start_dir(hook_input)
        found = config.find_config(start) is not None or config.wired_elsewhere(start) is not None
    except Exception:  # the broken file can be this one
        import logging  # here and below only: a hook that loads does not pay for it

        logging.getLogger("launch").exception("cannot ask nonslop_config whether this project is wired")
        found = walk_up(cwd, (".nonslop.toml",)) or linked_elsewhere(cwd)
    return found or slop and (os.environ.get("SLOP_ALL") == "1" or walk_up(cwd, (".slop.toml",)))


def not_loaded(name: str, args: list, error: Exception) -> int:
    """A hook that cannot be imported: before a tool call it denies in a wired project, after one it never blocks."""
    slop = name == "slop"
    try:
        hook_input = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        hook_input = {}
    try:
        if not wired(hook_input if isinstance(hook_input, dict) else {}, slop):
            return 0
    except OSError:
        return 0
    detail = f"{type(error).__name__}: {error}"
    prefix = "slopstop" if slop else "nonslop"
    print(f"{prefix} internal error: {detail}", file=sys.stderr)
    if (slop and args[:2] != ["hook", "pre"]) or os.environ.get("SLOP_FAIL_OPEN") == "1":
        return 0
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": f"{prefix}: internal error, so this call was not checked ({detail}). "
                                    "Do not retry it in another form; report it to the user."}}))
    return 0


def main() -> int:
    target, args = PLUGIN_ROOT / sys.argv[1], sys.argv[2:]
    # the hook sees what it would if started itself
    sys.argv = [str(target), *args]
    sys.path[0] = str(target.parent)
    try:
        importlib.import_module("tomllib")
    except ImportError:  # Python < 3.11: each script has its own answer, given only when it is the script run
        runpy.run_path(str(target), run_name="__main__")
        return 0
    try:
        module = importlib.import_module(target.stem)
    except Exception as error:  # whatever stops a load: an uncaught one would let the call through
        import logging

        logging.getLogger("launch").exception("%s.py failed to load", target.stem)
        return not_loaded(target.stem, args, error)
    return module.main(args) if target.stem == "slop" else module.main()


if __name__ == "__main__":
    sys.exit(main())
