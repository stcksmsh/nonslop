"""What the owner typed, turned into requests: text, an issue, a file or a list of those."""

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from run_project import Stop

INSIDERS = ("OWNER", "MEMBER", "COLLABORATOR")
ISSUE = re.compile(r"^(?:#?(\d+)|https?://github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)[\w/?#=-]*)$")
BULLET = re.compile(r"^\s*(?:[-*+]\s+(?:\[[ xX]\]\s+)?|\d+[.)]\s+)")
COMMENTS = 30


def one(said: str, main: Path) -> dict:
    """The request that `said` stands for. Stop when it stands for nothing."""
    said = said.strip()
    if found := ISSUE.match(said):
        return issue(main, found[2] or "", int(found[1] or found[3]))
    if said == "-":
        said = sys.stdin.read()
    elif "\n" not in said and len(said) < 250 and Path(said).is_file():
        said = read(said)
    if not said.strip():
        raise Stop("the request is empty")
    return {"text": said.strip()}


def listed(name: str, main: Path) -> list[dict]:
    """One request per line. Blank lines and `# comments` are skipped; `#12` is an issue."""
    lines = (sys.stdin.read() if name == "-" else read(name)).splitlines()
    wanted = [BULLET.sub("", line).strip() for line in lines if not re.match(r"\s*#+\s", line)]
    if not any(wanted):
        raise Stop(f"{name} lists no request")
    return [one(line, main) for line in wanted if line]


def read(name: str) -> str:
    try:
        return Path(name).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise Stop(f"{name} could not be read: {error}") from None


def ask_github(main: Path, path: str, *fields: str) -> Any:
    try:
        done = subprocess.run(["gh", "api", path, *fields], cwd=main, capture_output=True, text=True, timeout=60, check=False)
        if done.returncode != 0:
            raise Stop(f"GitHub could not be asked: {done.stderr.strip()[-300:]}")
        return json.loads(done.stdout)
    except FileNotFoundError:
        raise Stop("reading from GitHub takes its `gh` program, which is not installed. Give the text instead") from None
    except (subprocess.TimeoutExpired, json.JSONDecodeError) as error:
        raise Stop(f"GitHub could not be asked: {error}") from None


def issue(main: Path, repo: str, number: int) -> dict:
    """An issue with what the project's own people said under it. Anyone can write one, so who did is kept: a
    stranger's text is only worked on after the owner agreed. Who belongs to another repository (`repo`) says nothing
    about this one, and an issue there is not this change's to close."""
    if repo and is_here(main, repo):
        repo = ""
    where = f"repos/{repo or '{owner}/{repo}'}/issues/{number}"
    found = ask_github(main, where)
    if not isinstance(found, dict) or "title" not in found:
        raise Stop(f"GitHub has no issue {number}")
    if found.get("pull_request"):
        raise Stop(f"#{number} is a pull request, not an issue")
    said = ask_github(main, f"{where}/comments?per_page={COMMENTS}") if found.get("comments") and not repo else []
    inside = [f"Comment by {entry['user']['login']}:\n{entry['body']}" for entry in said
              if isinstance(entry, dict) and entry.get("author_association") in INSIDERS]
    name = f"{repo}#{number}" if repo else f"#{number}"
    out = {"text": "\n\n".join([found["title"], found.get("body") or "", *inside]).strip(), "source": f"issue {name}"}
    if not repo:
        out["issue"] = name
    if repo or found.get("author_association") not in INSIDERS:
        out["outside"] = (found.get("user") or {}).get("login", "someone")
    if found.get("state") == "closed":
        out["note"] = f"issue {name} is closed already"
    return out


def is_here(main: Path, repo: str) -> bool:
    """Whether `repo` is the one worked on, by the name GitHub has for it now. Not when that cannot be told."""
    try:
        here = ask_github(main, "repos/{owner}/{repo}")
    except Stop:
        return False
    return isinstance(here, dict) and str(here.get("full_name", "")).lower() == repo.lower()
