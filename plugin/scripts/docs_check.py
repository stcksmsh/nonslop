"""The docs gate `slice verify` runs: code a doc covers must update the doc or say why not, and the index stays
the complete and true map of the docs.

The docs index (default docs/INDEX.md) has a **Code** column of path globs per doc. Every file a slice
changes that a doc's globs match needs that doc changed in the same slice, or a commit trailer
`Docs-unchanged: <doc path from the repo root>: <reason of three words or more>`. The index is read from the head,
so a slice that changes the index is judged by its own new map. Every doc under the index's folder must be in the
index, every indexed doc opens with its row's `> **Covers:** ... **Read when:** ...` line, and a changed doc links to
no missing file. `nonslop docs uncovered` lists the code no Code glob matches. Only git is read: no network.
"""

import posixpath
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.parse import unquote

from nonslop_config import CONFIG_NAME, ConfigError, apply_profile, git_out, load_config, usage_error, worktree_root
from slices import glob_match

DEFAULT_INDEX = "docs/INDEX.md"
LINK = re.compile(r"""\[[^\]]+\]\(([^)\s]+)(?:\s+(?:"[^"]*"|'[^']*'))?\)""")
GLOB = re.compile(r"`([^`]+)`")
TRAILER = re.compile(r"^docs-unchanged:\s*(\S+?):\s+(.*\S)\s*$", re.IGNORECASE | re.MULTILINE)
SHOWN = 3
HEADER_EXEMPT = ["CHANGELOG.md", "THIRD_PARTY.md"]
HEADER = re.compile(r"^> \*\*Covers:\*\* (.*?) \*\*Read when:\*\* (.*)$")
FENCE = re.compile(r"^\s*(```+|~~~+)")
CODE_SPAN = re.compile(r"`[^`]*`")
SKIPPED_LINK = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)  # any scheme: https:, mailto:, tel:, ftp:, ...
FOUND = 10
SNIPPETS = 3
LINE_MAX = 160


def settings(config: dict) -> tuple[bool, str]:
    """`[docs] check` and `[docs] index`. ConfigError when any `[docs]` key has the wrong type."""
    docs = config.get("docs", {})
    if not isinstance(docs, dict):
        raise ConfigError("[docs] must be a table")
    check = docs.get("check", True)
    if not isinstance(check, bool):
        raise ConfigError(f"[docs].check must be true or false, got {check!r}")
    index = docs.get("index", DEFAULT_INDEX)
    if not isinstance(index, str) or not index:
        raise ConfigError(f"[docs].index must be a path, got {index!r}")
    header_exempt(docs)
    uncovered_ignore(docs)
    return check, index


def path_globs(value: object, key: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(glob, str) and glob for glob in value):
        raise ConfigError(f"[docs].{key} must be a list of path globs, got {value!r}")
    return value


def header_exempt(docs: dict) -> list[str]:
    return path_globs(docs.get("header_exempt", HEADER_EXEMPT), "header_exempt")


def uncovered_ignore(docs: dict) -> list[str]:
    return path_globs(docs.get("uncovered_ignore", []), "uncovered_ignore")


def matches(path: str, globs: list[str]) -> bool:
    return any(glob_match(path.split("/"), glob.split("/")) for glob in globs)


def cells(line: str) -> list[str]:
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip())[1:-1]]


Row = tuple[str, list[str], str | None, str | None]


def parse_index(text: str, index: str) -> tuple[list[Row], list[str]]:
    """(doc path from the repo root, its Code globs, its Covers cell, its Read when cell) per row, and the rows that
    cannot be read. A cell is None when its table has no such column."""
    rows, failures = [], []
    code_col = covers_col = read_col = None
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
            covers_col = row.index("Covers") if "Covers" in row else None
            read_col = row.index("Read when") if "Read when" in row else None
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
        covers, read = (row[col].replace("\\|", "|") if col is not None and col < len(row) else None
                        for col in (covers_col, read_col))
        if (covers_col is not None and not covers) or (read_col is not None and not read):
            failures.append(f"docs: {index}:{number} row lacks Covers/Read when")
        rows.append((path, globs, covers, read))
    return rows, failures


def trailers(cwd: Path, base: str, head: str) -> set[str] | None:
    """The docs named by a `Docs-unchanged:` trailer with a reason of three words or more in base..head.
    Only git's trailer block (the message's last paragraph) counts, not a line in the body."""
    code, out = git_out(["log", "--format=%(trailers:key=Docs-unchanged,unfold)%x1e", f"{base}..{head}"], cwd)
    if code != 0:
        return None
    return {doc for doc, reason in TRAILER.findall(out) if len(reason.split()) >= 3}


def blobs(cwd: Path, head: str, paths: list[str]) -> dict[str, str]:
    """The text at `head` of each path that is a file there, read with one git call. OSError when git fails."""
    result = subprocess.run(["git", "cat-file", "--batch"], cwd=cwd, input="".join(f"{head}:{p}\n" for p in paths).encode(),
                            capture_output=True, timeout=20, check=False)
    if result.returncode != 0:
        raise OSError(result.stderr.decode("utf-8", "replace").strip() or f"git cat-file exited {result.returncode}")
    out, at, texts = result.stdout, 0, {}
    for path in paths:  # each answer is `<sha> <type> <size>\n<content>\n`, or `<name> missing\n`
        end = out.index(b"\n", at)
        header = out[at:end].split()
        at = end + 1
        if len(header) == 3 and header[2].isdigit():
            size = int(header[2])
            if header[1] == b"blob":
                texts[path] = out[at:at + size].decode("utf-8", "replace")
            at += size + 1
    return texts


def project_config(cwd: Path, head: str, default: str | None) -> dict:
    """The config that judges the slice, as `slice verify` picks it: the default branch's, else the head's."""
    for ref in (default, head):
        if ref and (shown := git_out(["show", f"{ref}:{CONFIG_NAME}"], cwd))[0] == 0:
            try:
                return apply_profile(tomllib.loads(shown[1]))
            except tomllib.TOMLDecodeError as error:
                raise ConfigError(f"{ref}:{CONFIG_NAME}: {error}") from None
    return {}


def header_failure(path: str, text: str, covers: str | None, read: str | None, index: str) -> str | None:
    """The doc's first non-blank line after its H1 must be the header, with the index row's two sentences."""
    lines = text.splitlines()
    h1 = next((n for n, line in enumerate(lines) if line.startswith("# ")), None)
    following = next((line.strip() for line in lines[h1 + 1:] if line.strip()), "") if h1 is not None else ""
    if not following.startswith("> **Covers:**"):
        return f"docs: {path} header missing"
    found = HEADER.match(following)
    if (not found or (covers is not None and found[1].strip() != covers.strip())
            or (read is not None and found[2].strip() != read.strip())):
        return f"docs: {path} header differs from {index}"
    return None


def link_failures(path: str, text: str, known: set[str]) -> list[str]:
    """Each relative link outside code that points at none of the `known` files and folders."""
    failures, fence = [], None
    for number, line in enumerate(text.splitlines(), 1):
        opened = FENCE.match(line)
        if opened:  # a fence closes only on its own marker, so `~~~` inside a ``` block is text
            if fence is None:
                fence = opened[1][0]
            elif opened[1][0] == fence:
                fence = None
            continue
        if fence:
            continue
        for target in LINK.findall(CODE_SPAN.sub("", line)):
            bare = unquote(re.split(r"[#?]", target)[0])
            if not bare or SKIPPED_LINK.match(target):
                continue
            joined = bare.lstrip("/") if bare.startswith("/") else posixpath.join(posixpath.dirname(path), bare)
            resolved = posixpath.normpath(joined)
            if resolved not in known:
                failures.append(f"docs: {path}:{number} links to {target}, which does not exist")
    return failures


def docs_failures(cwd: Path, base: str, head: str, index: str = DEFAULT_INDEX, default: str | None = None) -> list[str]:
    """One failure per doc that a changed file's Code glob points at and that the slice neither
    updated nor excused, plus every dead Code glob and broken link in the head's index, every doc under the
    index's folder the index does not list, every indexed doc whose header is missing or differs from its row,
    and every broken relative link in a doc the slice changed. An index missing at head is skipped, unless
    `default` (the default branch's ref) has it: deleting the index must not switch the check off."""
    if git_out(["cat-file", "-e", f"{head}:{index}"], cwd)[0] != 0:
        if default and git_out(["cat-file", "-e", f"{default}:{index}"], cwd)[0] == 0:
            return [f"docs: {index} exists on {default} but not at the slice head"]
        return []
    try:
        config = project_config(cwd, head, default)
        settings(config)
        exempt = header_exempt(config.get("docs", {}))
    except ConfigError as error:
        return [f"{CONFIG_NAME}: {error}"]
    state = config.get("state", {})
    state_file = state.get("file") if isinstance(state, dict) else None
    code, text = git_out(["show", f"{head}:{index}"], cwd)
    code_files, tracked = git_out(["ls-tree", "-r", "--full-tree", "--name-only", head], cwd)
    code_diff, diff = git_out(["diff", "--name-only", "--no-renames", f"{base}..{head}"], cwd)
    excused = trailers(cwd, base, head)
    if code or code_files or code_diff or excused is None:
        return [f"docs: could not read {index}, the files or the commits of {base}..{head}"]
    rows, failures = parse_index(text, index)
    present = set(tracked.splitlines())
    files = [path.split("/") for path in present]
    for path, globs, _, _ in rows:
        if path not in present:
            failures.append(f"docs: {index} links to {path}, which does not exist")
        failures += [f"docs: {path} Code glob {glob} matches no file" for glob in globs
                     if not any(glob_match(parts, glob.split("/")) for parts in files)]
    changed = diff.splitlines()
    doc_paths = {row[0] for row in rows}
    folder = posixpath.dirname(index)
    failures += [f"docs: {file} is not in {index}" for file in sorted(present)
                 if file.endswith(".md") and (not folder or file.startswith(folder + "/")) and file not in doc_paths]
    # The plugin's shipped files and docs outside the repository keep their own format.
    headed = [row for row in rows if row[0] in present and row[0] != state_file and not matches(row[0], exempt)
              and not row[0].startswith("plugin/")]
    linked = [file for file in changed if file.endswith(".md") and file in present]
    try:
        texts = blobs(cwd, head, [row[0] for row in headed] + linked)
    except (OSError, subprocess.TimeoutExpired) as error:
        return failures + [f"docs: could not read the docs at {head}: {error}"]
    failures += [failure for path, _, covers, read in headed
                 if (failure := header_failure(path, texts.get(path, ""), covers, read, index))]
    dirs = {"."} | {"/".join(parts[:n]) for parts in files for n in range(1, len(parts))}
    for file in linked:
        # The index's row links are already checked above, once per missing doc.
        known = present | dirs | (doc_paths if file == index else set())
        failures += link_failures(file, texts.get(file, ""), known)
    covered: dict[str, list[str]] = {}
    for file in changed:
        if file in doc_paths:
            continue
        for path, globs, _, _ in rows:
            if (any(glob_match(file.split("/"), glob.split("/")) for glob in globs)
                    and path not in changed and path not in excused and file not in covered.get(path, [])):
                covered.setdefault(path, []).append(file)
    for path, hits in covered.items():
        named = ", ".join(hits[:SHOWN]) + (f" and {len(hits) - SHOWN} more" if len(hits) > SHOWN else "")
        failures.append(f"docs: {named} is covered by {path}: update {path}, "
                        f"or add a commit trailer `Docs-unchanged: {path}: <reason>`")
    return failures


def search(root: Path, index: str, words: list[str]) -> int:
    """Docs the index lists whose row (path, Covers, Read when) holds every word, then the others whose text does,
    read from the working tree so unsaved edits are found. Words are literal and case-insensitive."""
    try:
        text = (root / index).read_text(encoding="utf-8", errors="replace")
    except OSError:
        print(f"nonslop: no {index} in the working tree", file=sys.stderr)
        return 2
    given, words = words, [word.lower() for word in words]
    first, second = [], []
    for path, _, covers, read in parse_index(text, index)[0]:
        try:
            lines = (root / path).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue  # verify reports a row whose doc is missing
        row = f"{path} {covers or ''} {read or ''}".lower()
        if all(word in row for word in words):
            first.append((-sum(row.count(word) for word in words), path, covers or ""))
        elif all(word in "\n".join(lines).lower() for word in words):
            hits = [(number, line) for number, line in enumerate(lines, 1) if any(word in line.lower() for word in words)]
            second.append((-sum(line.lower().count(word) for _, line in hits for word in words), path, hits[:SNIPPETS]))
    if not first and not second:
        print(f"no doc matches: {' '.join(given)}")
        return 1
    first.sort()
    second.sort()
    for _, path, covers in first[:FOUND]:
        print(f"{path}  {covers}")
    for _, path, hits in second[:max(FOUND - len(first), 0)]:
        print(path)
        for number, line in hits:
            print(f"  {number}: {line.strip()[:LINE_MAX]}")
    return 0


def cmd_docs(args: list[str]) -> int:
    """`nonslop docs uncovered` lists the code no Code glob matches (advisory); `nonslop docs <words>` searches."""
    if not args:
        usage_error("usage: nonslop docs uncovered | nonslop docs <word> [<word>...]")
    root = worktree_root(Path.cwd())
    if root is None:
        sys.exit("nonslop: not inside a git repository")
    try:
        loaded = load_config(Path.cwd())
        config = loaded[0] if loaded else {}
        _, index = settings(config)
        ignore = uncovered_ignore(config.get("docs", {}))
    except ConfigError as error:
        sys.exit(f"nonslop: {CONFIG_NAME}: {error}")
    if args != ["uncovered"]:
        return search(root, index, args)
    code, text = git_out(["show", f"HEAD:{index}"], root)
    if code != 0:
        print(f"nonslop: no {index} at HEAD", file=sys.stderr)
        return 2
    code, tracked = git_out(["ls-tree", "-r", "--full-tree", "--name-only", "HEAD"], root)
    if code != 0:
        sys.exit("nonslop: could not list the files at HEAD")
    globs = [glob for row in parse_index(text, index)[0] for glob in row[1]]
    left = [file for file in tracked.splitlines()
            if not file.endswith(".md") and not file.startswith("eval/") and not matches(file, ignore) and not matches(file, globs)]
    if not left:
        print("all code is covered")
        return 0
    groups: dict[str, list[str]] = {}
    for file in sorted(left):
        groups.setdefault(file.split("/")[0] + "/" if "/" in file else "./", []).append(file)
    print(f"{len(left)} files no Code glob in {index} matches:")
    for group, members in sorted(groups.items()):
        print(f"{group} ({len(members)})")
        for file in members:
            print(f"  {file}")
    return 0
