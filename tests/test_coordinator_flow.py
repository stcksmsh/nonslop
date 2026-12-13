"""The coordinator flow instructions: state file once per session, pipelined slices, one fix round,
follow-up reviews on the slice's own changes since the last reviewed sha, agent compaction windows.
Run: python3 tests/test_coordinator_flow.py"""
import sys

from harness import ROOT

SKILL = "plugin/skills/coordinator/SKILL.md"
WORKFLOW = "docs/reference/workflow.md"
PRESENT = [
    (SKILL, "commit it through a state PR after each merged slice; it merges through the same auto path"),
    (SKILL, "do not commit it defensively"),
    (SKILL, "Write each owner decision to Decisions in the same turn it is made"),
    (SKILL, "run `NONSLOP status` and read the state file's Decisions section (it is not re-injected)"),
    (SKILL, "A WARNING about the state file is not a prompt to commit it."),
    (SKILL, "never prefer origin's copy over them"),
    (SKILL, "Never `git checkout origin/<default> -- <state file>`"),
    (SKILL, "commits not on origin, `git -C <root> merge origin/<default>`"),
    (SKILL, "uncommitted edits only, `git -C <root> checkout --merge --detach origin/<default>`"),
    (SKILL, "no edits, `git -C <root> checkout --detach origin/<default>`"),
    (WORKFLOW, "Commits not on origin: `git -C <root> merge origin/<default>` (on a state file conflict keep both sides' content)"),
    (WORKFLOW, "Uncommitted edits only: `git -C <root> checkout --merge --detach origin/<default>`"),
    (WORKFLOW, "No edits: `git -C <root> checkout --detach origin/<default>`"),
    (WORKFLOW, "Never `git checkout origin/<default> -- <state file>`"),
    (SKILL, "While a slice waits on review or CI, dispatch the next ready slice instead of waiting"),
    (SKILL, "if `slice new` refuses it as overlapping or past `max_in_flight`, wait; do not raise the limit"),
    (SKILL, "capped by `[slice] max_review_rounds` (default 2): every re-review is diff-only since the last reviewed sha"),
    (SKILL, "`ACTION: decide #<pr or branch>: merge now (owner merges on GitHub) + follow-up slice for the open findings, or one more round`"),
    (SKILL, "Do not re-slice or park it on your own"),
    ("plugin/agents/reviewer.md", "review only `git diff <sha>..<head>`, plus a file outside that diff only when the diff breaks it"),
    (SKILL, "Send every open minor you want fixed with the must-fix findings in the same round"),
    (SKILL, "never send minors as a separate round after a clean or minor verdict"),
    (SKILL, "it reviews only the slice's own changes since that sha, not code merged in from the default branch"),
    (SKILL, "ask for a full review only when those changes touch files outside the earlier findings or the builder's merge of the default branch resolved conflicts"),
    ("plugin/agents/builder.md", "Right before the final push of every round, `git fetch origin` and `git merge origin/<default>`"),
    ("plugin/agents/builder.md", "name a merge that resolved conflicts under `decisions:`"),
    ("plugin/agents/reviewer.md", "review only the slice's own changes since the last reviewed sha your prompt gives"),
    ("plugin/agents/reviewer.md", "compare `git diff origin/<default>...<last reviewed sha>` with `git diff origin/<default>...<head>`"),
    ("plugin/agents/reviewer.md", "Code merged in from the default branch is out of scope"),
    ("plugin/agents/reviewer.md", "review the whole pull request only when your prompt asks for a full review"),
]
ABSENT = [
    (SKILL, "(three must-fix rounds)"),
    (SKILL, "or after three must-fix rounds"),
    (SKILL, 'whenever "In flight" or "Waiting on owner" changes'),
    (SKILL, "commit it once per session, through one state PR"),
    (SKILL, "run these Start steps again"),
    (SKILL, "Update the state file after every finished slice"),
    (SKILL, "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"),
    (SKILL, "/autocompact 250k"),
    (SKILL, "say so to the owner"),
    (SKILL, "unless the WARNING says the main checkout is behind"),
    ("plugin/agents/reviewer.md", "git diff <last reviewed sha>..<head>"),
    (SKILL, "merge both versions by hand"),
]
FRONTMATTER = ["plugin/agents/builder.md", "plugin/agents/reviewer.md"]
failed = 0
for path, text, want in [(*case, True) for case in PRESENT] + [(*case, False) for case in ABSENT]:
    ok = (text in (ROOT / path).read_text(encoding="utf-8")) == want
    failed += not ok
    print(("ok   " if ok else "FAIL ") + f"{path}: {'' if want else 'absent: '}{text[:50]}")
for path in FRONTMATTER:
    parts = (ROOT / path).read_text(encoding="utf-8").split("---\n", 2)
    ok = len(parts) == 3 and not parts[0] and "autoCompactWindow: 200000" in parts[1].splitlines()
    failed += not ok
    print(("ok   " if ok else "FAIL ") + f"{path}: frontmatter sets autoCompactWindow: 200000")
print(f"{len(PRESENT) + len(ABSENT) + len(FRONTMATTER) - failed} passed, {failed} failed")
sys.exit(1 if failed else 0)
