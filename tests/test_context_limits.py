"""The context-limit instructions are present in the agent and rule files. Run: python3 tests/test_context_limits.py"""
import sys

from harness import ROOT

CASES = [
    ("agents/builder.md", "The report is at most 40 lines."),
    ("agents/builder.md", "never pasted output"),
    ("agents/reviewer.md", "The report is at most 40 lines"),
    ("agents/reviewer.md", "`file:line <rule broken> <input that shows it>`"),
    ("agents/reviewer.md", "Never cut a must-fix finding"),
    ("agents/reviewer.md", "`+N minor findings not listed`"),
    ("rules/core.md", "Read files over ~300 lines with offset/limit or grep"),
    ("rules/core.md", "read the tail or the failing part"),
    ("skills/coordinator/SKILL.md", "spawn a fresh builder with the findings and the branch name instead of resuming it"),
    ("skills/coordinator/SKILL.md", "Edit it with Edit, not by rewriting it through a script"),
    ("skills/coordinator/SKILL.md", "send the findings to the same builder, unless its context is long"),
]
failed = 0
for path, text in CASES:
    ok = text in (ROOT / path).read_text()
    failed += not ok
    print(("ok   " if ok else "FAIL ") + f"{path}: {text[:50]}")
print(f"{len(CASES) - failed} passed, {failed} failed")
sys.exit(1 if failed else 0)
