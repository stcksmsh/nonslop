"""The context-limit instructions are present in the agent and rule files. Run: python3 tests/test_context_limits.py"""
import sys

from harness import ROOT

CASES = [
    ("plugin/agents/builder.md", "The report is at most 40 lines."),
    ("plugin/agents/builder.md", "never pasted output"),
    ("plugin/agents/reviewer.md", "The report is at most 40 lines"),
    ("plugin/agents/reviewer.md", "`file:line <rule broken> <input that shows it>`"),
    ("plugin/agents/reviewer.md", "Never cut a must-fix finding"),
    ("plugin/agents/reviewer.md", "`+N minor findings not listed`"),
    ("plugin/rules/roles.md", "Read files over ~300 lines with offset/limit or grep"),
    ("plugin/rules/core.md", "read the tail or the failing part"),
    ("plugin/rules/core.md", "do not grow an existing function around it"),
    ("plugin/rules/core.md", "go through the task's requirements and examples one by one"),
    ("plugin/skills/coordinator/SKILL.md", "spawn a fresh builder with the findings and the branch name instead of resuming it"),
    ("plugin/skills/coordinator/SKILL.md", "Edit it with Edit, not by rewriting it through a script"),
    ("plugin/skills/coordinator/SKILL.md", "send the findings to the same builder, unless its context is long"),
]
failed = 0
for path, text in CASES:
    ok = text in (ROOT / path).read_text()
    failed += not ok
    print(("ok   " if ok else "FAIL ") + f"{path}: {text[:50]}")
print(f"{len(CASES) - failed} passed, {failed} failed")
sys.exit(1 if failed else 0)
