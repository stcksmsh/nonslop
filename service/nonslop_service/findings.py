"""Findings from the engine are untrusted data: this checks their shape and size before anything uses them."""
import hashlib
import json
import re
from pathlib import PurePosixPath

SEVERITIES = ("high", "medium", "low")
MAX_FINDINGS = 100
MAX_PROOF = 200_000
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]")


class BadFindings(Exception):
    """The engine's answer does not follow the findings contract."""


def text(value: object, limit: int) -> str:
    """Bounded text without control characters; Postgres refuses NUL, and terminals act on the rest."""
    if not isinstance(value, str):
        raise BadFindings(f"expected text, got {type(value).__name__}")
    value = CONTROL.sub("", value.replace("\r\n", "\n")).strip()
    return value if len(value) <= limit else value[:limit - 1] + "…"


def repo_path(value: object) -> str:
    path = PurePosixPath(text(value, 500).replace("\n", ""))
    if path.is_absolute() or ".." in path.parts or ".git" in path.parts or not path.parts:
        raise BadFindings(f"not a path inside the repository: {str(path)!r}")
    return str(path)


def fingerprint(file: str, title: str) -> str:
    words = " ".join(re.findall(r"\w+", title.lower()))
    return hashlib.sha256(f"{file}\n{words}".encode()).hexdigest()[:16]


def exact(value: str) -> str:
    """Files and commands of a proof must stay as they are, or the proof no longer runs."""
    if "\x00" in value or any("\ud800" <= ch <= "\udfff" for ch in value):
        raise BadFindings("a proof holds bytes that are not text")
    return value


def proof_of(raw: object) -> dict:
    if not isinstance(raw, dict):
        raise BadFindings("a finding has no proof")
    files, command = raw.get("files") or {}, raw.get("command") or []
    if not isinstance(files, dict) or not all(isinstance(body, str) for body in files.values()):
        raise BadFindings("proof.files is not a map of path to text")
    if not isinstance(command, list) or not all(isinstance(word, str) for word in command) or len(command) > 200:
        raise BadFindings("proof.command is not a list of words")
    if sum(map(len, files.values())) + sum(map(len, command)) > MAX_PROOF:
        raise BadFindings("a proof is too large")
    proven = raw.get("status") == "proven" and bool(command)
    return {"files": {repo_path(path): exact(body) for path, body in files.items()},
            "command": [exact(word) for word in command], "status": "proven" if proven else "unproven",
            "output_head": text(raw.get("output_head") or "", 8000), "output_base": text(raw.get("output_base") or "", 8000)}


def one(raw: object) -> dict:
    if not isinstance(raw, dict):
        raise BadFindings("a finding is not an object")
    line, severity = raw.get("line"), raw.get("severity")
    file, title = repo_path(raw.get("file")), text(raw.get("title"), 200).replace("\n", " ")
    if severity not in SEVERITIES:
        raise BadFindings(f"unknown severity {severity!r}")
    if not title:
        raise BadFindings("a finding has no title")
    return {"title": title, "severity": severity, "file": file,
            "line": line if type(line) is int and 0 < line < 10_000_000 else None,
            "why": text(raw.get("why") or "", 4000), "fix": text(raw.get("fix") or "", 4000) or None,
            "proof": proof_of(raw.get("proof")), "fingerprint": fingerprint(file, title)}


def parse(raw: object) -> list[dict]:
    """The engine prints a list of findings, or an object with the list under `findings`."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as error:
            raise BadFindings("the engine did not print JSON") from error
    listed = raw.get("findings") if isinstance(raw, dict) else raw
    if not isinstance(listed, list):
        raise BadFindings("the engine printed no list of findings")
    found = {item["fingerprint"]: item for item in map(one, listed[:MAX_FINDINGS])}
    return sorted(found.values(), key=lambda item: SEVERITIES.index(item["severity"]))
