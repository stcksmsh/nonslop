"""Agent, skill and rule text must not name GraphQL-backed `gh pr` subcommands (cloud sessions refuse them) or tell a builder to open a draft
pull request (a draft cannot be merged over REST). Run: python3 tests/test_agent_text.py"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUBS = r"(view|diff|checks|list|merge|create|ready|edit|status|close|comment|review)\b"
BAD = re.compile(r"gh (?:(?:-R|--repo)[ =]\S+ )?pr " + SUBS)
DRAFT = re.compile(r"\bdraft (pull request|PR)\b|\*\*draft\*\* pull request|draft=true", re.I)


def main() -> int:
    files = [p for d in ("agents", "skills", "rules") for p in sorted((ROOT / d).rglob("*.md"))] + [ROOT / "docs/workflow.md"]
    hits = [
        f"{p.relative_to(ROOT)}:{n}: {line.strip()[:100]}"
        for p in files
        for n, line in enumerate(p.read_text().splitlines(), 1)
        if BAD.search(line) or DRAFT.search(line)
    ]
    print("\n".join(hits) or "test_agent_text: ok")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
