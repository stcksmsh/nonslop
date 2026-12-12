"""Filesystem helpers for guard.py: what a shell word names on disk, and which worktrees a removal reaches.

Stdlib only. Kept apart from guard.py so the guard's decision code stays readable.
"""

import glob
import os
import re
from pathlib import Path

from nonslop_config import ConfigError, find_config, git_out, main_root, wired_elsewhere
from slop import FIND_ACTIONS  # guard.py puts tools/slopstop on sys.path

HOME_VARIABLE = re.compile(r"\$(?:HOME\b|\{HOME\})")


def expand_home(raw: str) -> str:
    """`raw` with a leading `~` and every $HOME expanded, as the shell does before the write happens."""
    home = os.path.expanduser("~")  # the same lookup the shell does: the user's home directory
    return os.path.expanduser(HOME_VARIABLE.sub(lambda _: home, raw))


def removed_paths(simple) -> list[str]:
    """Paths `rm`, `rmdir`, `unlink`, `mv` (its sources) or `find` with a deleting action takes away, in
    whatever flag spelling. A word that may be a flag value (`mv -t dir`) is left out."""
    argv = simple.argv
    if simple.prog in ("rm", "rmdir", "unlink", "mv"):
        words, target, i = [], None, 1
        while i < len(argv):
            arg = argv[i]
            if arg == "--":
                words += argv[i + 1:]
                break
            if arg in ("-t", "--target-directory") and simple.prog == "mv":
                target, i = argv[i + 1] if i + 1 < len(argv) else "", i + 2
                continue
            if arg.startswith("--target-directory=") and simple.prog == "mv":
                target = arg.partition("=")[2]
            elif not arg.startswith("-") or arg == "-":
                words.append(arg)
            i += 1
        return words[:-1] if simple.prog == "mv" and target is None else words
    if simple.prog == "find" and FIND_ACTIONS & set(argv[1:]):
        starts = []
        for arg in argv[1:]:
            if arg.startswith(("-", "(", "!")):
                break
            starts.append(arg)
        return starts or ["."]
    return []


def worktrees_under(raw: str, cwd: Path) -> list[Path]:
    """The worktree tops at or below the path `raw` (a glob is expanded): git's list of this repository's
    worktrees, and `raw` itself when it is the top of any repository's linked worktree."""
    path = cwd / expand_home(raw)
    targets = [Path(p) for p in glob.glob(str(path))] if glob.has_magic(str(path)) else [path]
    targets = [Path(os.path.realpath(t)) for t in targets if t.is_dir()]
    if not targets:
        return []
    found = [t for t in targets if (t / ".git").is_file()]
    code, listing = git_out(["worktree", "list", "--porcelain"], cwd)
    if code == 0:
        for line in listing.splitlines():
            if line.startswith("worktree "):
                tree = Path(os.path.realpath(line.removeprefix("worktree ")))
                if any(tree == t or t in tree.parents for t in targets) and tree not in found:
                    found.append(tree)
    return found


def unchecked_reason(hook_input: dict, start: Path, error: ConfigError | None, edit_tools: set[str]) -> str | None:
    """Why a call is refused when the guard has no config to check it with: .nonslop.toml does not parse,
    or a subagent's linked worktree lost the file that its main checkout or origin still has. A guard that
    cannot read its config must not answer "allowed"."""
    if error is None:
        if not hook_input.get("agent_id") or not (where := wired_elsewhere(start)):
            return None
        return (f".nonslop.toml is missing from this worktree, but {where} has one, so this project is wired "
                "and the guard cannot check this call. Do not delete or move .nonslop.toml; report BLOCKED to "
                "the coordinator.")
    tool_input = hook_input.get("tool_input") or {}
    target = next((tool_input[key] for key in ("file_path", "path") if isinstance(tool_input, dict)
                   and isinstance(tool_input.get(key), str)), "")
    config = find_config(start)
    if (not hook_input.get("agent_id") and config is not None and target
            and hook_input.get("tool_name") in edit_tools | {"Read", "Grep"}
            and Path(os.path.realpath(start / target)) == config.resolve()
            and main_root(start) == config.parent.resolve()):
        return None  # the coordinator repairing the file in the main checkout
    if hook_input.get("agent_id"):
        return f"{error}. The guard cannot check calls until it parses; report BLOCKED to the coordinator."
    return (f"{error}. The guard cannot check calls until it parses. Fix .nonslop.toml in the main checkout "
            "(Read and Edit of that file are let through), or ask the owner to.")
