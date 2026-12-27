"""Keeps the answers of the newest replay tasks shut away: encrypted in one file, the key somewhere else, and a line
in a log for every time they are opened.

Standard library only, so the cipher is SHAKE-256 as a key stream with an HMAC over the result. It is there to keep an
agent that works on the setups from reading the answers by accident or habit, not to withstand an attacker: whoever
has the repository, or the network where it is public, can look the changes up there.
"""

import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

from run_project import Stop

SEALED, OPENINGS = "sealed.bin", "openings.jsonl"
NONCE, TAG = 32, 32


def _part(key: bytes, use: str) -> bytes:
    return hmac.new(key, use.encode(), hashlib.sha256).digest()


def _stream(key: bytes, nonce: bytes, data: bytes) -> bytes:
    pad = hashlib.shake_256(_part(key, "cipher") + nonce).digest(len(data))
    return (int.from_bytes(data, "big") ^ int.from_bytes(pad, "big")).to_bytes(len(data), "big")


def check_key_place(path: Path, *outside: Path) -> None:
    """A key next to what it opens seals nothing."""
    if path.exists():
        raise Stop(f"{path} exists already; a key is only ever written to a new file")
    if any(path.resolve().is_relative_to(folder.resolve()) for folder in outside):
        raise Stop(f"the key must not lie with the tasks or in the repository: give another path than {path}")
    if not path.parent.is_dir():
        raise Stop(f"{path.parent} is not a folder")


def seal(folder: Path, key_file: Path, answers: dict) -> str:
    """Encrypt `answers` into `folder`, write the new key to `key_file`, and return the hash of what was sealed."""
    key, nonce = secrets.token_bytes(32), secrets.token_bytes(NONCE)
    body = nonce + _stream(key, nonce, json.dumps(answers).encode())
    whole = body + hmac.new(_part(key, "tag"), body, hashlib.sha256).digest()
    with open(os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="ascii") as handle:
        handle.write(key.hex() + "\n")
    (folder / SEALED).write_bytes(whole)
    return hashlib.sha256(whole).hexdigest()


def unseal(folder: Path, key_file: Path, recorded: str, why: str) -> dict:
    """The answers. The opening is written down first."""
    try:
        key, whole = bytes.fromhex(key_file.read_text(encoding="ascii").strip()), (folder / SEALED).read_bytes()
    except (OSError, ValueError) as error:
        raise Stop(f"the sealed tasks could not be opened: {error}") from None
    if hashlib.sha256(whole).hexdigest() != recorded:
        raise Stop(f"{folder / SEALED} is not the file that was sealed: its hash differs from the one in tasks.json")
    body, tag = whole[:-TAG], whole[-TAG:]
    if not hmac.compare_digest(tag, hmac.new(_part(key, "tag"), body, hashlib.sha256).digest()):
        raise Stop(f"{key_file} is not the key of these tasks")
    with open(folder / OPENINGS, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"opened": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "for": why}) + "\n")
    return json.loads(_stream(key, body[:NONCE], body[NONCE:]))


def openings(folder: Path) -> int:
    path = folder / OPENINGS
    return len(path.read_text(encoding="utf-8").splitlines()) if path.is_file() else 0
