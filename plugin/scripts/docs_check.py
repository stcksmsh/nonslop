"""The docs gate `slice verify` runs: code a doc covers must update the doc or say why not.

The docs index (default docs/INDEX.md) has a **Code** column of path globs per doc. Every file a slice
changes that a doc's globs match needs that doc changed in the same slice, or a commit trailer
`Docs-unchanged: <doc path from the repo root>: <reason of three words or more>`. The index is read from the head,
so a slice that changes the index is judged by its own new map. Only git is read: no network.
"""

import posixpath
import re
from pathlib import Path

from nonslop_config import ConfigError, git_out
from slices import glob_match

DEFAULT_INDEX = "docs/INDEX.md"
LINK = re.compile(r"\[[^\]]+\]\(([^)\s]+)\)")
GLOB = re.compile(r"`([^`]+)`")
TRAILER = re.compile(r"^docs-unchanged:\s*(\S+?):\s+(.*\S)\s*$", re.IGNORECASE | re.MULTILINE)
SHOWN = 3


def settings(config: dict) -> tuple[bool, str]:
    """`[docs] check` and `[docs] index`. ConfigError when either has the wrong type."""
    docs = config.get("docs", {})
    if not isinstance(docs, dict):
        raise ConfigError("[docs] must be a table")
    check = docs.get("check", True)
    if not isinstance(check, bool):
        raise ConfigError(f"[docs].check must be true or false, got {check!r}")
    index = docs.get("index", DEFAULT_INDEX)
    if not isinstance(index, str) or not index:
        raise ConfigError(f"[docs].index must be a path, got {index!r}")
    return check, index


def cells(line: str) -> list[str]:
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip())[1:-1]]


def parse_index(text: str, index: str) -> tuple[list[tuple[str, list[str]]], list[str]]:
    """(doc path from the repo root, its Code globs) per row, and the rows that cannot be read."""
    rows, failures = [], []
    code_col = None
    lines = text.splitlines()
    for number, line in enumerate(lines, 1):
        if not line.lstrip().startswith("|"):
            continue
        row = cells(line)
        if all(re.fullmatch(r":?-+:?", cell) for cell in row):
            continue
        previous = lines[number - 2].lstrip() if number > 1 else ""
        if not previous.startswith("|"):  # the header of a new table
            code_col = row.index("Code") if "Code" in row else None
            if code_col is None:
                failures.append(f"docs: {index}:{number} cannot be read: the table has no Code column")
            continue
        if code_col is None:  # a table without a Code column, reported once at its header
            continue
        link = LINK.fullmatch(row[0]) if row else None
        code = row[code_col] if code_col < len(row) else None
        globs = GLOB.findall(code or "")
        if (not link or code is None
                or (code != "-" and ", ".join(f"`{g}`" for g in globs) != code)):
            failures.append(f"docs: {index}:{number} cannot be read")
            continue
        target = re.split(r"[#?]", link.group(1))[0]
        path = posixpath.normpath(posixpath.join(posixpath.dirname(index), target))
        rows.append((path, globs))
    return rows, failures


def trailers(cwd: Path, base: str, head: str) -> set[str] | None:
    """The docs named by a `Docs-unchanged:` trailer with a reason of three words or more in base..head.
    Only git's trailer block (the message's last paragraph) counts, not a line in the body."""
    code, out = git_out(["log", "--format=%(trailers:key=Docs-unchanged,unfold)%x1e", f"{base}..{head}"], cwd)
    if code != 0:
        return None
    return {doc for doc, reason in TRAILER.findall(out) if len(reason.split()) >= 3}


def docs_failures(cwd: Path, base: str, head: str, index: str = DEFAULT_INDEX, default: str | None = None) -> list[str]:
    """One failure per doc that a changed file's Code glob points at and that the slice neither
    updated nor excused, plus every dead Code glob and broken link in the head's index. An index
    missing at head is skipped, unless `default` (the default branch's ref) has it: deleting the
    index must not switch the check off."""
    if git_out(["cat-file", "-e", f"{head}:{index}"], cwd)[0] != 0:
        if default and git_out(["cat-file", "-e", f"{default}:{index}"], cwd)[0] == 0:
            return [f"docs: {index} exists on {default} but not at the slice head"]
        return []
    code, text = git_out(["show", f"{head}:{index}"], cwd)
    code_files, tracked = git_out(["ls-tree", "-r", "--full-tree", "--name-only", head], cwd)
    code_diff, diff = git_out(["diff", "--name-only", "--no-renames", f"{base}..{head}"], cwd)
    excused = trailers(cwd, base, head)
    if code or code_files or code_diff or excused is None:
        return [f"docs: could not read {index}, the files or the commits of {base}..{head}"]
    rows, failures = parse_index(text, index)
    present = set(tracked.splitlines())
    files = [path.split("/") for path in present]
    for path, globs in rows:
        if path not in present:
            failures.append(f"docs: {index} links to {path}, which does not exist")
        failures += [f"docs: {path} Code glob {glob} matches no file" for glob in globs
                     if not any(glob_match(parts, glob.split("/")) for parts in files)]
    changed = diff.splitlines()
    doc_paths = {path for path, _ in rows}
    covered: dict[str, list[str]] = {}
    for file in changed:
        if file in doc_paths:
            continue
        for path, globs in rows:
            if (any(glob_match(file.split("/"), glob.split("/")) for glob in globs)
                    and path not in changed and path not in excused and file not in covered.get(path, [])):
                covered.setdefault(path, []).append(file)
    for path, hits in covered.items():
        named = ", ".join(hits[:SHOWN]) + (f" and {len(hits) - SHOWN} more" if len(hits) > SHOWN else "")
        failures.append(f"docs: {named} is covered by {path}: update {path}, "
                        f"or add a commit trailer `Docs-unchanged: {path}: <reason>`")
    return failures
