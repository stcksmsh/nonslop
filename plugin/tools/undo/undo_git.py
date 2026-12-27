"""What the undo needs to know about git's own files. Nothing here runs git, so it is cheap enough for a hook."""
from __future__ import annotations

import hashlib
import os
import struct

MARKER = f"{os.sep}.git{os.sep}"


def split(path: str) -> tuple[str, str] | None:
    """(git directory, path inside it with forward slashes) for a file of git's own."""
    at = path.find(MARKER)
    if at < 0:
        return None
    return path[:at + len(MARKER) - 1], path[at + len(MARKER):].replace(os.sep, "/")


def is_object(rel: str) -> bool:
    if rel == "objects" or rel.startswith("objects/"):
        return True
    return rel.startswith("modules/") and "/objects/" in rel and "/refs/" not in rel and "/logs/" not in rel


def is_index(path: str) -> bool:
    return os.path.basename(path) == "index" and MARKER in path and "/refs/" not in path and "/logs/" not in path


def index_listing(data: bytes) -> bytes:
    """A digest of what an index lists, without the file times it also keeps: `git status` rewrites those.
    An index this cannot read gives a digest of all its bytes."""
    whole = hashlib.sha256(data).digest()
    if data[:4] != b"DIRC" or len(data) < 32:
        return whole
    version, count = struct.unpack_from(">II", data, 4)
    width = 32 if hashlib.sha256(data[:-32]).digest() == data[-32:] else 20
    if version not in (2, 3, 4):
        return whole
    digest = hashlib.sha256()
    pos, fixed = 12, 40 + width + 2
    try:
        for _ in range(count):
            flags = data[pos + 40 + width]
            start = pos + fixed + (2 if version >= 3 and flags & 0x40 else 0)
            if version == 4:
                name = start
                while data[name] & 0x80:
                    name += 1
                end = data.index(b"\0", name + 1)
                following = end + 1
            else:
                end = data.index(b"\0", start)
                following = pos + ((end - pos + 8) & ~7)
            digest.update(data[pos + 24:pos + 28] + data[pos + 40:end] + b"\0")  # mode, then hash, flags and name
            pos = following
        while pos < len(data) - width:
            name, size = struct.unpack_from(">4sI", data, pos)
            if name == b"link":  # a split index: most of the list is in another file
                return whole
            pos += 8 + size
    except (IndexError, ValueError, struct.error):
        return whole
    return digest.digest()


def first_line(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as handle:
            return handle.readline().strip()
    except OSError:
        return ""


def linked_worktrees(root: str) -> dict[str, str]:
    """Folder of each linked worktree of the repository at `root` -> its git directory."""
    found = {}
    top = os.path.join(root, ".git", "worktrees")
    try:
        names = os.listdir(top)
    except OSError:
        return found
    for name in names:
        own = os.path.join(top, name)
        git_file = first_line(os.path.join(own, "gitdir"))
        if git_file:
            found[os.path.dirname(os.path.normpath(os.path.join(own, git_file)))] = own
    return found


def branch_of(git_dir: str) -> str:
    """The ref checked out there, such as refs/heads/main; empty when detached."""
    line = first_line(os.path.join(git_dir, "HEAD"))
    return line[5:].strip() if line.startswith("ref: ") else ""


def lane_of(path: str, root: str, trees: dict[str, str], lanes: set[str]) -> str | None:
    """Which of `lanes` (checkouts with a command running) a path inside the shared git directory belongs to;
    None when it could be any."""
    found = split(path)
    if found is None:
        return None
    rel = found[1]
    folders = {own: folder for folder, own in trees.items()}
    if rel.startswith("worktrees/"):
        own = os.path.join(root, ".git", *rel.split("/")[:2])
        lane = folders.get(own)
        return lane if lane in lanes else None
    ref = rel.removeprefix("logs/")
    if ref.startswith("refs/heads/"):
        for lane in lanes:
            if branch_of(trees.get(lane) or os.path.join(root, ".git")) == ref:
                return lane
        return None
    if rel in ("HEAD", "index", "logs/HEAD", "ORIG_HEAD", "COMMIT_EDITMSG", "MERGE_HEAD", "MERGE_MSG"):
        return root if root in lanes else None
    return None
