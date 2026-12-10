"""The coordinator flow instructions: state file once per session, pipelined slices, one fix round,
follow-up reviews on the diff since the last reviewed sha. Run: python3 tests/test_coordinator_flow.py"""
import sys

from harness import ROOT

SKILL = "skills/coordinator/SKILL.md"
PRESENT = [
    (SKILL, "commit it once per session, through one state PR, before the owner clears your context or ends the session"),
    (SKILL, "leaves the local file on disk for the next Start: do not commit it defensively"),
    (SKILL, "Write each owner decision to Decisions in the same turn it is made"),
    (SKILL, "run only `NONSLOP status`, then carry on with the step in progress"),
    (SKILL, "is not a prompt to commit it: trust the local file over origin unless the WARNING says the main checkout is behind"),
    (SKILL, "While a slice waits on review or CI, dispatch the next ready slice instead of waiting"),
    (SKILL, "if `slice new` refuses it as overlapping, wait"),
    (SKILL, "Send every open minor you want fixed with the must-fix findings in the same round"),
    (SKILL, "never send minors as a separate round after a clean or minor verdict"),
    (SKILL, "On a later round also give it the last reviewed sha: it reviews the diff since that sha"),
    (SKILL, "ask for a full review only when that diff touches files outside the earlier findings or the builder's merge of the default branch resolved conflicts"),
    ("agents/builder.md", "Right before the final push of every round, `git fetch origin` and `git merge origin/<default>`"),
    ("agents/builder.md", "name a merge that resolved conflicts under `decisions:`"),
    ("agents/reviewer.md", "review `git diff <last reviewed sha>..<head>` with the sha your prompt gives, plus the earlier findings"),
    ("agents/reviewer.md", "review the whole pull request only when your prompt asks for a full review"),
    ("agents/builder.md", "\nautoCompactWindow: 200000\n---\n"),
    ("agents/reviewer.md", "\nautoCompactWindow: 200000\n---\n"),
    (SKILL, "the owner runs `/autocompact 250k` once"),
]
ABSENT = [
    (SKILL, 'whenever "In flight" or "Waiting on owner" changes'),
    (SKILL, "run these Start steps again"),
    (SKILL, "Update the state file after every finished slice"),
    (SKILL, "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"),
]
failed = 0
for path, text, want in [(*case, True) for case in PRESENT] + [(*case, False) for case in ABSENT]:
    ok = (text in (ROOT / path).read_text()) == want
    failed += not ok
    print(("ok   " if ok else "FAIL ") + f"{path}: {'' if want else 'absent: '}{text[:50]}")
print(f"{len(PRESENT) + len(ABSENT) - failed} passed, {failed} failed")
sys.exit(1 if failed else 0)
