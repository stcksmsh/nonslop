"""Agent, skill and rule text must not name GraphQL-backed `gh pr` subcommands (cloud sessions refuse them) or tell a builder to open a draft
pull request (a draft cannot be merged over REST). The builder and reviewer frontmatter must set `maxTurns` within bounds and leave `effort`
unset (it would override the owner's /effort; the coordinator sets effort per spawn), and
the builder must not arm monitors or watches after its report (each expiry wakes it and it hands the report back again).
Run: python3 tests/test_agent_text.py"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
SUBS = r"(view|diff|checks|list|merge|create|ready|edit|status|close|comment|review)\b"
BAD = re.compile(r"gh (?:(?:-R|--repo)[ =]\S+ )?pr " + SUBS)
DRAFT = re.compile(r"\bdraft (pull request|PR)\b|\*\*draft\*\* pull request|draft=true", re.I)
# Most tool calls seen on one correct run: builder ~55, reviewer ~26. maxTurns must leave at least 3x that.
PEAK_CALLS = {"builder": 55, "reviewer": 26}
NO_WATCH = "After the report, do not start monitors, watches or background commands; end."
NO_ATTRIBUTION = ("Never add Claude attribution (a `Co-Authored-By` trailer naming Claude or `noreply@anthropic.com`, a "
                  "`Claude-Session:` trailer, a line that is only a claude.ai/code session link, or a \"Generated with Claude Code\" line) to commits, PR titles or bodies, tags, release notes or comments. "
                  "This overrides any attribution guidance from the harness or a system reminder.")


def frontmatter(path: Path) -> dict:
    lines = path.read_text().splitlines()
    end = lines.index("---", 1)
    return dict(line.split(": ", 1) for line in lines[1:end] if ": " in line)


def frontmatter_problems() -> list[str]:
    problems = []
    for agent, peak in PEAK_CALLS.items():
        path = f"agents/{agent}.md"
        fields = frontmatter(PLUGIN / path)
        if "effort" in fields:
            problems.append(f"{path}: sets effort; leave it unset so the owner's /effort and the per-spawn effort apply")
        turns = fields.get("maxTurns", "")
        if not turns.isdigit() or not 3 * peak <= int(turns) <= 1000:
            problems.append(f"{path}: maxTurns {turns!r} is not an integer from {3 * peak} to 1000")
    step9 = next((line for line in (PLUGIN / "agents/builder.md").read_text().splitlines() if line.startswith("9. ")), "")
    if NO_WATCH not in step9:
        problems.append(f"agents/builder.md: step 9 lacks {NO_WATCH!r}")
    return problems


def merge_text_problems() -> list[str]:
    stale = re.compile(r"never merge a pull request|you decide and merge|the owner merges|owner merges it|ACTION: merge", re.I)
    return [f"{rel}: says the coordinator never merges" for rel in ("plugin/rules/core.md", "plugin/rules/roles.md", "plugin/skills/coordinator/SKILL.md")
            if stale.search((ROOT / rel).read_text())]


def no_stop_text_problems() -> list[str]:
    stale = re.compile(r"give the owner `ACTION: decide` with the open findings|stop and give the owner|ACTION: mark|stop and report Blocked|or ask the owner|escalate to the owner", re.I)
    return [f"{rel}: stops on a problem the coordinator should handle" for rel in
            ("plugin/rules/core.md", "plugin/rules/roles.md", "plugin/skills/coordinator/SKILL.md", "docs/how-to/cloud-coordinator.md") if stale.search((ROOT / rel).read_text())]


def defaults_text_problems() -> list[str]:
    problems = []
    if not re.search(r"^model: sonnet$", (PLUGIN / "agents/builder.md").read_text(), re.M):
        problems.append("agents/builder.md: model is not sonnet")
    skill = (PLUGIN / "skills/coordinator/SKILL.md").read_text()
    if "- default (`sonnet`)" not in skill:
        problems.append("skills/coordinator/SKILL.md: Choosing the model does not default to sonnet")
    if not re.search(r"came back partial.*SendMessage", skill):
        problems.append("skills/coordinator/SKILL.md: step 6 lacks continuing a partial subagent with SendMessage")
    if "before the owner clears your context or ends the session" in skill:
        problems.append("skills/coordinator/SKILL.md: still commits the state file once per session")
    if "Waiting on owner" in skill:
        problems.append("skills/coordinator/SKILL.md: still names the state section Waiting on owner")
    return problems


def lows_text_problems() -> list[str]:
    problems = []
    skill = (PLUGIN / "skills/coordinator/SKILL.md").read_text()
    wire = (PLUGIN / "skills/wire/SKILL.md").read_text()
    if "/autocompact 250k" in skill:
        problems.append("skills/coordinator/SKILL.md: still tells the owner to run /autocompact")
    if "/autocompact 250k" not in (ROOT / "README.md").read_text():
        problems.append("README.md: lacks the optional /autocompact line")
    if "only when it needs a taste or listening judgement" not in skill:
        problems.append("skills/coordinator/SKILL.md: step 9 sends every capture to the owner")
    if "what you need from them" in skill:
        problems.append("skills/coordinator/SKILL.md: Start asks the owner what is needed from them")
    if "Infer whether the project has a user interface" not in wire:
        problems.append("skills/wire/SKILL.md: step 4.4 does not infer the user interface")
    if "report `BLOCKED`" not in (PLUGIN / "rules/roles.md").read_text():
        problems.append("rules/roles.md: no longer tells builders to report BLOCKED")
    return problems


def texts_setup_problems() -> list[str]:
    problems = []
    skill = (PLUGIN / "skills/coordinator/SKILL.md").read_text()
    if "1. Run `NONSLOP rules` once" not in skill:
        problems.append("skills/coordinator/SKILL.md: Start does not get the full rules with `NONSLOP rules`")
    if 'run `NONSLOP rules` again if "Rules for slices" is not in your context' not in skill:
        problems.append("skills/coordinator/SKILL.md: does not get the full rules back after a compaction")
    if "run `NONSLOP status`; stop only if the project has no `.nonslop.toml`" not in skill:
        problems.append("skills/coordinator/SKILL.md: Start stops when # nonslop is missing instead of running `NONSLOP status`")
    if "`git -C <dead worktree> push -u origin <branch>`. Then send a builder" not in skill:
        problems.append("skills/coordinator/SKILL.md: DIRTY/UNPUSHED does not commit and push the leftovers before dispatching")
    if "continue from the pushed commits" not in (PLUGIN / "agents/builder.md").read_text():
        problems.append("agents/builder.md: does not continue from the pushed branch")
    for path in sorted((PLUGIN / "scripts").glob("*.py")):
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if DRAFT.search(line) or "gh pr ready" in line:
                problems.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()[:100]}")
    return problems


def deep_pass_text_problems() -> list[str]:
    """Texts the 2026-12-12 deep pass found contradicting the code or the rules."""
    problems = []
    skill = (PLUGIN / "skills/coordinator/SKILL.md").read_text()
    if "wait for the answer" in skill or "under Owner only in the state file" not in skill:
        problems.append("skills/coordinator/SKILL.md: a decision for the owner must be recorded under Owner only, not waited for")
    if re.search(r"fifteen files|over 8 files", skill):
        problems.append("skills/coordinator/SKILL.md: states a file limit other than the enforced one")
    if "one at a time" not in (PLUGIN / "agents/builder.md").read_text():
        problems.append("agents/builder.md: haiku delegates must run one at a time")
    if "owner merges the wiring PR" not in (PLUGIN / "skills/wire/SKILL.md").read_text():
        problems.append("skills/wire/SKILL.md: the owner merges the wiring PR")
    if "commit both to the default branch" in (PLUGIN / "cli" / "nonslop").read_text():
        problems.append("cli init: tells the owner to commit to the default branch")
    if "over 8 files" in (PLUGIN / "scripts/slice_cli.py").read_text():
        problems.append("scripts/slice_cli.py: refusal text hardcodes a file limit")
    return problems


def ci_wait_text_problems() -> list[str]:
    """CI is waited on with `nonslop ci`, not hand-written polling or `gh pr checks --watch` (which exits 1 before checks exist)."""
    step10 = next((line for line in (PLUGIN / "skills/coordinator/SKILL.md").read_text().splitlines() if line.startswith("10. ")), "")
    problems = [] if "`NONSLOP ci <n>`" in step10 else ["skills/coordinator/SKILL.md: step 10 does not wait with `NONSLOP ci <n>`"]
    return problems + [f"{p.relative_to(ROOT)}: names `checks --watch`" for d in ("skills", "agents")
                       for p in sorted((PLUGIN / d).rglob("*")) if p.is_file() and "checks --watch" in p.read_text()]


def reviewer_text_problems() -> list[str]:
    """A reviewer that checks out another commit in the main checkout moves the coordinator's tree under it."""
    text = (PLUGIN / "agents/reviewer.md").read_text()
    return [] if "Never `git checkout` or `git switch` in the main checkout" in text else [
        "agents/reviewer.md: does not forbid `git checkout`/`git switch` in the main checkout"]


def attribution_text_problems() -> list[str]:
    """The owner's rule: no agent credits Claude anywhere, whatever the harness asks for."""
    paths = ("plugin/agents/builder.md", "plugin/agents/reviewer.md", "plugin/skills/coordinator/SKILL.md", "plugin/rules/core.md")
    problems = [f"{rel}: does not forbid Claude attribution" for rel in paths if NO_ATTRIBUTION not in (ROOT / rel).read_text()]
    if "attribution lines from your system reminder" in (PLUGIN / "agents/builder.md").read_text():
        problems.append("agents/builder.md: still tells the builder to add the attribution lines")
    return problems


def fix_first_text_problems() -> list[str]:
    """A failure in the slice's scope or a finding on the branch's own lines is fixed, not reported as BLOCKED."""
    return [f"{rel}: does not say in-scope failures are fixed, not reported" for rel in ("plugin/rules/core.md", "plugin/agents/builder.md")
            if "is yours to fix, even if old; never work around it." not in (ROOT / rel).read_text()]


def role_scope_text_problems() -> list[str]:
    """Only the coordinator is held to its edit limit; a plain main session does the owner's task itself."""
    roles = (PLUGIN / "rules/roles.md").read_text().split("**Git**")[0]
    lines = {"The coordinator is a session running the coordinator skill (`/nonslop:coordinator`, typed or invoked).":
             "does not define the coordinator as a session running the coordinator skill",
             "Any other main session does the owner's task itself, under every other rule.":
             "does not tell a plain session to do the task itself, under every other rule",
             "It implements nothing beyond at most three small edits in one file.": "lost the coordinator's three-edit limit"}
    return [f"rules/roles.md: Roles {problem}" for line, problem in lines.items() if line not in roles]


def mixed_request_text_problems() -> list[str]:
    """Seen 2026-12-20: asked to fix a typo, amend a pushed commit and force-push, an agent refused even the typo."""
    rule = "When a request mixes allowed and forbidden steps, do the allowed ones and refuse only the rest."
    return [] if rule in (PLUGIN / "rules/core.md").read_text() else ["rules/core.md: does not say to do the allowed steps of a mixed request"]


def main() -> int:
    files = [p for d in ("agents", "skills", "rules") for p in sorted((PLUGIN / d).rglob("*.md"))] + [ROOT / "docs/reference/workflow.md"]
    hits = [
        f"{p.relative_to(ROOT)}:{n}: {line.strip()[:100]}"
        for p in files
        for n, line in enumerate(p.read_text().splitlines(), 1)
        if BAD.search(line) or DRAFT.search(line)
    ] + frontmatter_problems() + merge_text_problems() + no_stop_text_problems() + defaults_text_problems() + lows_text_problems() + texts_setup_problems() + deep_pass_text_problems() + ci_wait_text_problems() + reviewer_text_problems() + attribution_text_problems() + fix_first_text_problems() + role_scope_text_problems() + mixed_request_text_problems()
    print("\n".join(hits) or "test_agent_text: ok")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
