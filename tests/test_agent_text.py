"""Agent, skill and rule text must not name GraphQL-backed `gh pr` subcommands (cloud sessions refuse them). Run: python3 tests/test_agent_text.py"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BAD = re.compile(r"gh pr (view|diff|checks|list|merge|create|ready|edit|status|close|comment|review)\b")


def main() -> int:
    hits = [
        f"{p.relative_to(ROOT)}:{n}: {line.strip()[:100]}"
        for d in ("agents", "skills", "rules")
        for p in sorted((ROOT / d).rglob("*.md"))
        for n, line in enumerate(p.read_text().splitlines(), 1)
        if BAD.search(line)
    ]
    print("\n".join(hits) or "test_agent_text: ok")
    return 1 if hits else 0


sys.exit(main())
