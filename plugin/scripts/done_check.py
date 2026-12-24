#!/usr/bin/env python3
"""Stop / SubagentStop hook: refuse to finish a slice that is not actually done.

Deterministic, no model. Active only when:
  - the project has a .nonslop.toml, and
  - the current branch starts with [done].branch_prefix (default "claude/").
So a coordinator sitting on the default branch is never blocked. A Stop without
agent_id (the main session) is also skipped as a slice in a linked worktree and on a
branch no slice record names, such as a cloud session's own `claude/...` branch.

A plain session gets smaller checks instead ([done].plain, default true; slop_stop.py runs
the slop one): a main
session on a branch no slice record names, which is not a coordinator, started in the
checkout it stops in and changed it, has the [done].run gates run, and no other check here.
They share PLAIN_BUDGET_S, a gate that does not end in it never blocks and is not
started again, one set of failing gates blocks once per session and never while
stop_hook_active is set. It writes no slice record.

When every remote's URL shows it is not on GitHub (a local path, `file://`, or a known other
host), there is no pull request to look up: that check is skipped with a note. An unknown
host, which may be GitHub Enterprise, is checked as GitHub.

Order: cheap git checks first, then the project's gates ([done].run), then
free disk. When everything passes and [done].auto_clean is set, the hook runs
the project's clean command itself, so agents do not have to remember it.

An agent whose final message starts with BLOCKED is asking a question, not
claiming to be done, and is let through. A BLOCKED SubagentHandback must first
carry `tried:`, `needs:` and, when the owner has to act, `run:` (rule R29,
`[rules] self_fix`, default true); one without them is refused, and let
through after the same number of denials as a failing slice, with a line naming the
missing fields appended to the report for the coordinator.

Exit 2 with the failures on stderr keeps the agent working. When a gate fails and the slice
record has a scope, the message names each failing gate and the scope: a cause inside it is the
agent's to fix, even one older than its change, and BLOCKED is only for a cause outside it. Once the same set
of failures has come back more than [done].stop_retries times on a branch (in
a row or not: A-B-A-B counts) the hook lets the agent stop, so it cannot loop
forever. The count is per agent and starts over after a release, so a fix-round
builder gets its own retries. That is a release, not a pass: it is written to the slice record as
`released` with the failures, where the coordinator, `nonslop status` and the
merge guard see it. A subagent that ends on a branch without the slice prefix
is not skipped: it has left its slice, and that is a failure, unless HEAD is
exactly the tip of one remote slice branch (a worktree that pushed with
`HEAD:<prefix><slice>`), in which case it is checked as that slice.

A subagent's report names its branch (`branch: <name>`, or `BLOCKED <branch> <sha>`). When the hook's
cwd is the main checkout on the default branch, as in a cloud session whose builder made its own
worktree, the worktree of the same repository checked out on that branch is judged instead. With no
such worktree cwd is judged as before, and a refusal says no worktree was found for the branch. A
branch one agent handed back from the clone is held for it until its turn ends, for at most two hours
and only in its session; another agent naming
it is judged in cwd. In a linked worktree or on any other branch cwd is judged, whatever the report names.

A builder that reports through the SubagentHandback tool has delivered its
report before SubagentStop fires, so a block there reaches nobody. The same
check therefore also runs as a PreToolUse hook on SubagentHandback, where exit 2
withholds the report and shows the failures to the builder. The report is read
from the tool input. Only nonslop:builder hand-backs are checked, as on
SubagentStop. After [nonslop_config.HANDBACK_DENIALS] denied hand-backs the
next one is let through as a release, because Claude Code drops the report of
a subagent whose hand-back keeps being denied. A released hand-back carries its
open findings, done-check's and slop-stop's, appended to the report through the
hook's updatedInput, so they reach the coordinator. The SubagentStop that follows a
checked hand-back does not check again; one that follows an unchecked hand-back
logs its failures as `undelivered` and does not block.
"""

import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nonslop_config import TOO_OLD  # noqa: E402

if TOO_OLD and __name__ == "__main__":  # only a wired project gets here; exit 0 lets the session stop
    print(json.dumps({"systemMessage": f"{TOO_OLD}, so the slice checks did not run."}))
    sys.exit(0)
import slices  # noqa: E402
from gates import DEADLINE_S, cannot_run, config_error, run_gate, run_gates, shell_error  # noqa: E402
from log_event import OWNERS, append, worktree_branches, worktree_stamp  # noqa: E402
from nonslop_config import (BUILDER, FINAL_REPORT, HANDBACK_DENIALS, ConfigError, branch_pulls_path,  # noqa: E402
                            default_branch, git_out, handback_checked, handback_denials, handback_report,
                            last_handback, load_checked_config, load_config, main_root, missing_base, note_handback,
                            pull_from_rest, read_hook_input, read_json, released_by, scratch_dir, self_fix,
                            session_file, start_dir, started_here, state_dir, tree_state, unchanged_since_start,
                            with_findings, worktree_root, write_json)

DEFAULT_REQUIRE = ["clean_tree", "pushed", "pr"]
PLAIN_BUDGET_S = 120  # all the gates of one plain stop: it comes after every turn, so it must stay short
PLAIN = "plain session"  # the log reason that separates these decisions from a slice's


def run(args: list[str], cwd: Path, timeout: int = 30) -> tuple[int, str]:
    try:
        result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, str(error)
    return result.returncode, result.stdout.strip()


def check_clean_tree(cwd: Path) -> str | None:
    code, out = run(["git", "status", "--porcelain"], cwd)
    if code != 0:
        return "git status failed"
    return "uncommitted or untracked files remain: commit them or delete them" if out else None


def check_pushed(cwd: Path) -> str | None:
    code, _ = run(["git", "rev-parse", "--abbrev-ref", "@{upstream}"], cwd)
    if code != 0:
        return "branch has no upstream: push it"
    code, out = run(["git", "rev-list", "--count", "@{upstream}..HEAD"], cwd)
    if code != 0:
        return "could not compare with upstream"
    return f"{out} commit(s) not pushed" if out != "0" else None


def upstream_branch(cwd: Path, base: str = "") -> str:
    """The remote branch HEAD's branch tracks, or "" when it tracks none, a local branch, the default branch or
    the slice's `base` (a branch created off origin/<base> and pushed without -u still tracks it)."""
    code, upstream = run(["git", "rev-parse", "--abbrev-ref", "@{upstream}"], cwd)
    if code != 0:
        return ""
    remotes = [r for r in git_out(["remote"], cwd)[1].splitlines() if upstream.startswith(f"{r}/")]
    if not remotes:
        return ""
    pushed = upstream[len(max(remotes, key=len)) + 1:]
    return "" if pushed in (default_branch(cwd), base) else pushed


# hosts that cannot be GitHub; any host not listed may be a GitHub Enterprise one
OTHER_HOSTS = ("gitlab.com", "bitbucket.org", "codeberg.org", "git.sr.ht", "dev.azure.com", "ssh.dev.azure.com")


def off_github(url: str) -> str:
    """What `url` is when it alone shows it is not on GitHub, else ""."""
    if "://" in url:
        try:
            parts = urlsplit(url)
            host = parts.hostname or ""
        except ValueError:  # an unreadable URL names no known host: checked as GitHub
            return ""
        if parts.scheme == "file":
            return "a local path"
    elif url.startswith(("/", "./", "../", "~")) or re.match(r"[A-Za-z]:[\\/]", url):
        return "a local path"
    else:
        # `[user@]host:path` is ssh; any other form, an `insteadOf` shorthand included, may be GitHub
        head, colon, _ = url.split("/", 1)[0].partition(":")
        host = head.rsplit("@", 1)[-1].lower() if colon else ""
    return f"on {host}" if host in OTHER_HOSTS or host.startswith("gitlab.") else ""


def non_github_origin(cwd: Path) -> str:
    """What origin is when there is one and every remote's URL shows it is not on GitHub, else "".

    URLs are read as configured: `url.*.insteadOf` rewrites where git connects, not which forge is named. Any
    remote or push URL can be where the pull request is opened, so one that may be GitHub keeps the check."""
    out = git_out(["config", "--get-regexp", r"^remote\..*\.(url|pushurl)$"], cwd)[1]
    urls = [line.partition(" ") for line in out.splitlines()]
    found = [off_github(url) for _, _, url in urls]
    origin = [what for (key, _, _), what in zip(urls, found) if key == "remote.origin.url"]
    return origin[0] if origin and all(found) else ""


def check_pr(cwd: Path, branch: str, base: str = "") -> tuple[str | None, bool]:
    """(problem, merged): `merged` when the PR is merged and HEAD holds nothing it did not carry."""
    if non_github_origin(cwd):
        return None, False
    if shutil.which("gh") is None:
        return "gh not installed, cannot verify the pull request", False
    # Named by the branch pushed to, then the local name, so a worktree on another local branch still finds
    # the slice's PR. Over REST, as the merge guard does: cloud sessions refuse the GraphQL that `gh pr view` uses.
    names = [branch]
    if (pushed := upstream_branch(cwd, base)) and pushed != branch:
        names.insert(0, pushed)
    for name in names:
        code, out = run(["gh", "api", branch_pulls_path("repos/{owner}/{repo}", "{owner}", name)], cwd)
        try:
            listed = json.loads(out) if code == 0 else None
        except json.JSONDecodeError:
            return None, False
        pr = pull_from_rest(listed)
        if pr is not None or not (code == 0 and listed == []):
            break
    if pr is None:
        return ("no pull request for this branch: open the pull request (ready, not draft): `gh api repos/{owner}/{repo}/pulls -f draft=false`" if code == 0 and listed == []
                else "could not look the pull request up over the GitHub REST API (`gh api`)"), False
    state = pr.get("state")
    if state == "MERGED" and merged_already(cwd, pr.get("headRefOid") or ""):
        return None, True
    return (None if state == "OPEN" else f"the pull request for this branch is {state}: open a new pull request (ready, not draft)"), False


def merged_already(cwd: Path, head: str) -> bool:
    """True when HEAD is the merged PR's head commit or an ancestor of it."""
    return bool(head) and git_out(["merge-base", "--is-ancestor", "HEAD", head], cwd)[0] == 0


def remote_slice_tips(cwd: Path, prefix: str) -> list[str]:
    """Slice branches on origin whose tip is exactly HEAD, as `<prefix><slice>`."""
    code, out = git_out(["for-each-ref", "--points-at", "HEAD", "--format=%(refname:strip=3)", "refs/remotes/origin/"], cwd)
    return [name for name in out.splitlines() if name.startswith(prefix)] if code == 0 else []


def check_free_space(cwd: Path, done: dict) -> str | None:
    minimum = done.get("min_free_gb")
    if not minimum:
        return None
    free_gb = shutil.disk_usage(cwd).free / 1e9
    if free_gb < minimum:
        return f"only {free_gb:.0f} GB free on this disk (minimum {minimum}): clean up and tell the coordinator"
    return None


def changed_files(cwd: Path, against: str = "") -> list[str]:
    """Paths this branch changes relative to where it left its base (`against`; the default branch if none)."""
    code, base = git_out(["merge-base", f"origin/{against or default_branch(cwd)}", "HEAD"], cwd)
    if code != 0:
        return []
    # core.quotePath=false: git would list é.py as "\303\251.py", outside any scope
    code, out = git_out(["-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", f"{base}..HEAD"], cwd)
    return out.splitlines() if code == 0 else []


def check_scope(config: dict, cwd: Path, branch: str) -> str | None:
    record = slices.load(config, cwd, branch)
    against = record.get("base", "")
    if against and git_out(["rev-parse", "--verify", "-q", f"origin/{against}"], cwd)[0] != 0:
        return (f"the slice's base `origin/{against}` is not in this clone, so its scope cannot be checked: "
                f"`git fetch origin {against}`")
    if problem := missing_base(cwd, against):
        return problem
    stray = slices.outside_scope(record, changed_files(cwd, against)) if record else []
    if not stray:
        return None
    shown = ", ".join(stray[:8]) + (f" (+{len(stray) - 8} more)" if len(stray) > 8 else "")
    return (f"changed outside the slice's scope ({', '.join(record['scope_in'])}): {shown}. "
            "Take those changes out, or end with BLOCKED and say why the slice needs them")


GATE_FAILED = re.compile(r"gate '([^']+)' (?:failed \(exit|exited 0 but)")
GATE_STALLED = re.compile(r"gate '([^']+)' (?:timed out|cut off|could not start)")


def named_gates(gates: list[str]) -> str:
    return ("Gate " if len(gates) == 1 else "Gates ") + ", ".join(f"`{gate}`" for gate in gates)


def fix_first(failures: list[str], scope: list[str]) -> str:
    """Tells a builder that a failing gate's cause in its scope is its own to fix, or "".
    A gate that timed out, was cut off or could not start is not told so: a missing tool or a slow
    machine is a fair BLOCKED. Next to a gate that failed, it is named with the old wording."""
    gates = [m.group(1) for problem in failures if (m := GATE_FAILED.match(problem))]
    if not gates or not scope:
        return ""
    lead = "fails. If its cause" if len(gates) == 1 else "fail. If a cause"
    advice = (f"{named_gates(gates)} {lead} is in your scope ({', '.join(scope)}), fix it, even if it failed "
              "before your change. Report BLOCKED only if the cause is outside that scope, and name the file.")
    if stalled := [m.group(1) for problem in failures if (m := GATE_STALLED.match(problem))]:
        advice += (f" {named_gates(stalled)} did not run to the end. If you cannot resolve this, end with a "
                   "report that starts with BLOCKED.")
    return advice


def collect_failures(config: dict, cwd: Path, log_dir: Path, branch: str, mapped: bool = False) -> list[str]:
    """`mapped`: HEAD was found as the tip of origin/<branch> while on another local branch, so it is pushed."""
    done = config.get("done", {})
    failures = []
    if problem := check_scope(config, cwd, branch):
        failures.append(problem)
    require = done.get("require", DEFAULT_REQUIRE)
    pr_problem, merged = check_pr(cwd, branch, slices.load(config, cwd, branch).get("base", "")) if "pr" in require else (None, False)
    # A merged PR's branch is usually deleted on merge, so a finished slice has no upstream left.
    checks = {"clean_tree": lambda: check_clean_tree(cwd),
              "pushed": lambda: None if mapped or merged else check_pushed(cwd),
              "pr": lambda: pr_problem}
    for name in require:
        check = checks.get(name)
        if check is None:
            failures.append(f"unknown check '{name}' in [done].require")
        elif problem := check():
            failures.append(problem)
    if not failures:  # gates are slow; do not run them on a slice that is visibly unfinished
        failures.extend(run_gates(config, cwd, log_dir))
    if problem := check_free_space(cwd, done):
        failures.append(problem)
    return failures


def retries_exhausted(state_file: Path, key: str, failures: list[str], limit: int, agent: str) -> bool:
    """Count how often each exact failure set has come back for this branch, in a row or not.
    Each agent on the branch (a fix round, a re-dispatch) keeps its own count, so interleaved
    agents do not reset each other."""
    digest = hashlib.sha256("\n".join(failures).encode()).hexdigest()
    state = load_state(state_file)
    agents = state.get(key, {}).get("agents", {})
    counts = agents.setdefault(agent, {})
    counts[digest] = counts.get(digest, 0) + 1
    state[key] = {"agents": agents, "failures": failures}
    write_json(state_file, state)
    return counts[digest] > limit


def load_state(state_file: Path) -> dict:
    try:
        return json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def clear_state(state_file: Path, key: str, agent: str | None = None) -> None:
    """Drop the key, or only `agent`'s count under it (the key goes with its last agent)."""
    state = load_state(state_file)
    entry = state.get(key)
    if entry is None:
        return
    agents = entry.get("agents", {})
    agents.pop(agent, None)
    if agent is None or not agents:
        del state[key]
    write_json(state_file, state)


def auto_clean(config: dict, cwd: Path) -> None:
    command = config.get("commands", {}).get("clean")
    if not (config.get("done", {}).get("auto_clean") and command):
        return
    code, out = run(shlex.split(command), cwd, timeout=600)
    if code != 0:
        print(f"nonslop: clean command failed: `{command}`: {out[-300:]}", file=sys.stderr)


def not_the_main_sessions_slice(config: dict, cwd: Path, branch: str) -> str:
    """Why a Stop without agent_id (the main session) must not judge `branch` as a slice, or "".

    A cloud session runs on a `claude/...` branch of its own that no slice record names, and a coordinator
    that cd's into a builder's worktree would otherwise block itself and spend that builder's retries."""
    top, main = worktree_root(cwd), main_root(cwd)
    if top and main and top.resolve() != main.resolve():
        return "a builder's worktree"
    if not slices.load(config, cwd, branch):
        return "no slice record for this branch"
    return ""


def plain_session(config: dict, root: Path, cwd: Path, branch: str, session: str) -> bool:
    """Whether this main-session Stop, which is no slice's, gets the plain checks: the gates here and the slop
    check in slop_stop.py. A mistyped [commands] or [done] means no: they must not become a new way to crash or
    trap a session that had no check before. Shell syntax in a command is not one: plain_stop refuses that gate
    alone, and the other gates and the slop check still run."""
    if config_error(config, syntax=False) or config.get("done", {}).get("plain", True) is not True:
        return False
    if branch and slices.load(config, cwd, branch):
        return False
    top, main = worktree_root(cwd), main_root(cwd)
    if not (top and main and started_here(config, root, session)) or session_file(config, root, session, ".coord").exists():
        return False
    top, main = top.resolve(), main.resolve()
    if top == main or not (main / ".git").is_dir():
        return True
    # A linked worktree counts when the session started in it, not when it moved there from the main checkout.
    return not started_here(config, main / root.resolve().relative_to(top), session)


def plain_let_go(record: Path, state: dict, ran: bool = False, forgot: bool = False) -> int:
    """Lets a plain session stop, telling the user once what was left failing or not run. `ran`: the gates ran
    at this stop. `forgot`: a failure was dropped from `state`, which must be written even with nothing to say."""
    lines = []
    if failing := state.pop("failing", []):
        lines.append(f"{named_gates(failing)} still failing." if ran else
                     f"{named_gates(failing)} failed when last run on this tree, and was not run again.")
    lines += [f"{problem}: not blocking, and not run again in this session." for problem in state.pop("tell", [])]
    if lines or forgot:
        try:
            write_json(record, state)
        except OSError as error:
            lines.append(f"(could not record that this was said: {error})")
    if lines:
        print(json.dumps({"systemMessage": "nonslop: " + " ".join(lines)}))
    return 0


def plain_stop(config: dict, root: Path, cwd: Path, hook_input: dict, log) -> int:
    """The finish check of a plain session: only the [done].run gates, run in the project directory."""
    session = hook_input["session_id"]
    record = session_file(config, root, session, ".plain")
    state = read_json(record)
    # the start record was taken in the session's folder, which a later `cd` into the project leaves
    reverted = unchanged_since_start(config, root, root, session) or unchanged_since_start(config, root, cwd, session)
    if reverted or state.get("tree") == tree_state(root):
        log("skip", reason=f"{PLAIN}: unchanged")
        # back at the start state, what failed belonged to changes that are gone
        forgot = reverted and bool(state.pop("failing", None))
        return plain_let_go(record, state, forgot=forgot)
    done = config["done"]
    deadline = time.monotonic() + PLAIN_BUDGET_S
    log_dir = scratch_dir(config, root)
    stalled_before = state.get("stalled", [])
    failed: dict[str, str] = {}
    stalled: dict[str, str] = {}
    timeout, expects = done.get("gate_timeout_s", 1800), done.get("expect", {})
    for name in done["run"]:
        if name in stalled_before:
            continue
        command = config.get("commands", {}).get(name)
        refused = shell_error(command or "")
        problem = f"[commands].{name} {refused}" if refused else cannot_run(
            name, command, root, timeout, expects) or run_gate(
            name, command, root, log_dir, timeout, expects.get(name), deadline, re.sub(r"[^A-Za-z0-9_-]", "_", session))
        if problem and GATE_FAILED.match(problem):
            failed[name] = problem
        elif problem and not problem.startswith(f"gate '{name}' not run:"):  # one never reached gets its turn later
            # run_gate words a cut-off by the slice check's shared deadline, not by this shorter one
            stalled[name] = problem.replace(f"deadline of {DEADLINE_S} s", f"deadline of {PLAIN_BUDGET_S} s")
    blocked = state.get("blocked", [])
    block = bool(failed) and not hook_input.get("stop_hook_active") and sorted(failed) not in blocked
    state = {"tree": tree_state(root), "blocked": blocked + ([sorted(failed)] if block else []),
             "stalled": stalled_before + list(stalled), "failing": list(failed),
             "tell": state.get("tell", []) + list(stalled.values())}
    try:
        write_json(record, state)
    except OSError as error:  # a block that cannot be remembered would repeat: let go instead
        print(f"nonslop done-check: cannot write {record}: {error}", file=sys.stderr)
        block = False
    log("fail" if block else "released" if failed else "pass", reason=PLAIN, failures=[*failed.values()],
        stalled=list(stalled))
    if not block:
        return plain_let_go(record, state, ran=True)
    print("nonslop done-check: a project gate fails:", file=sys.stderr)
    for problem in failed.values():
        print(f"  - {problem}", file=sys.stderr)
    print("Fix it if your change caused it or the fix is part of the task; otherwise tell the user which gate "
          "fails and why, then stop.", file=sys.stderr)
    print(FINAL_REPORT, file=sys.stderr)
    return 2


def note_blocked(config: dict, cwd: Path, agent: str) -> None:
    """Record that a slice stopped to ask, and whether it left unsaved work behind."""
    code, branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd)
    if code != 0 or not branch.startswith(config.get("done", {}).get("branch_prefix", "claude/")):
        return
    if not agent and not_the_main_sessions_slice(config, cwd, branch):
        return
    dirty = bool(run(["git", "status", "--porcelain"], cwd)[1])
    slices.touch(config, cwd, branch, status="blocked",
                 blocked={"sha": git_out(["rev-parse", "HEAD"], cwd)[1], "uncommitted": dirty, "worktree": str(cwd)})


def main() -> int:
    started = time.time()
    hook_input = read_hook_input()
    report = handback_report(hook_input)
    if hook_input.get("hook_event_name") == "PreToolUse" and (report is None or hook_input.get("agent_type") != BUILDER):
        return 0
    released: list[str] = []
    code = check(hook_input, report, released)
    if hook_input.get("hook_event_name") == "SubagentStop" and code != 2:
        try:
            loaded = load_config(start_dir(hook_input))
        except (OSError, ValueError):
            loaded = None
        if loaded is not None:
            release_branches(loaded[0], start_dir(hook_input), hook_input.get("agent_id", ""))
    if report is not None:
        cwd = start_dir(hook_input)
        try:
            loaded = load_config(cwd)
        except (OSError, ValueError):
            loaded = None
        if loaded is not None:
            previous = note_handback(loaded[0], cwd, "done-check", hook_input, denied=code == 2, started=started,
                                     released="\n".join(released))
            if code == 0 and not report.lstrip().startswith("BLOCKED"):
                attach_findings(loaded[0], cwd, hook_input, (started, previous), released)
            elif code == 0 and released:
                # A BLOCKED report is not held to the slice's findings, so slop-stop's are not waited for
                print(json.dumps({"hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "permissionDecision": "allow",
                    "permissionDecisionReason": "nonslop: BLOCKED report released without its rule R29 fields",
                    "updatedInput": with_findings(hook_input.get("tool_input") or {},
                                                  [f"- done-check: {line}" for line in released])}}))
    return code


def release_note(failures: list[str]) -> str:
    return (f"nonslop: this slice was let go with its finish checks still failing ({len(failures)}); "
            "it is recorded as released, not done.")


def attach_findings(config: dict, cwd: Path, hook_input: dict, runs: tuple[float, float],
                    failures: list[str]) -> None:
    """Append the findings a released hand-back still has, this check's and slop-stop's, to its report.
    `runs`: when this run and done-check's run on the previous hand-back began.

    A systemMessage reaches the user, not the coordinator waiting on the report. The hooks docs do not
    say how several hooks' updatedInput on one call combine, so done-check alone rewrites the report."""
    slop = released_by(config, cwd, "slop-stop", hook_input, *runs)
    findings = [f"- done-check: {failure}" for failure in failures]
    if slop and slop.strip():
        first, *rest = slop.strip().splitlines()
        findings += [f"- slop-stop: {first}", *rest]
    if not findings:
        return
    output: dict = {"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "allow",
        "permissionDecisionReason": "nonslop: released with open finish-check findings",
        "updatedInput": with_findings(hook_input.get("tool_input") or {}, findings)}}
    if failures:
        output["systemMessage"] = release_note(failures)
    print(json.dumps(output))


NEEDS = ("decision", "secret", "spend", "public", "irreversible", "physical", "scope")
OWNER_RUNS = ("secret", "spend", "public", "irreversible", "physical")  # the owner acts: hand them a command


def blocked_missing(config: dict, report: str) -> list[str]:
    """What a BLOCKED hand-back lacks under `[rules] self_fix` (rule R29): a `tried:` line, one `needs:` value,
    and for an owner action a `run:` line or fenced block. A mistyped self_fix keeps the rule on."""
    try:
        if not self_fix(config):
            return []
    except ConfigError:
        pass
    lines = report.splitlines()

    def values(name: str) -> list[tuple[int, str]]:
        return [(n, line.split(":", 1)[1].strip()) for n, line in enumerate(lines)
                if line.lstrip().lower().startswith(f"{name}:")]

    def followed_by(n: int, start: str) -> bool:
        rest = [line.strip() for line in lines[n + 1:] if line.strip()]
        return bool(rest) and rest[0].startswith(start)

    missing = []
    if not any(value or followed_by(n, "-") for n, value in values("tried")):
        missing.append("`tried:` a line naming what you did to fix it yourself, or `tried: nothing applies` "
                       "and why")
    allowed = ", ".join(NEEDS)
    needs = values("needs")
    if not needs:
        missing.append(f"`needs:` exactly one of {allowed}")
        return missing
    if len(needs) > 1 or needs[0][1].lower() not in NEEDS:
        given = "; ".join(value for _, value in needs)
        missing.append(f"`needs:` takes exactly one of {allowed}; got `{given}`")
        return missing
    need = needs[0][1].lower()
    if need in OWNER_RUNS and not any(value or followed_by(n, "```") for n, value in values("run")):
        missing.append(f"`run:` the ready-to-run command for the owner, on the line or in a fenced block "
                       f"below it: `needs: {need}` means the owner acts, so hand them the command, not steps")
    return missing


def report_branch(message: str) -> str:
    """The branch a builder's report names: its `branch:` line, else the second word of `BLOCKED <branch> <sha>`."""
    lines = message.strip().splitlines()
    for line in lines:
        if line.strip().lower().startswith("branch:"):
            return line.split(":", 1)[1].strip().strip("`")
    words = lines[0].split() if lines else []
    return words[1].strip("`") if len(words) > 1 and words[0] == "BLOCKED" and ":" not in words[1] else ""


def handback_tree(cwd: Path, message: str, agent: str, session: str) -> tuple[Path, str]:
    """The folder a subagent's report is judged in, and why it is `cwd` when the report names another branch.

    Only the cloud case is redirected: cwd is the main checkout on the default branch while the builder
    worked in a worktree it made itself. A builder's own worktree, or any other branch, is judged as it is,
    so a report cannot point the check at a sibling slice. A worktree that log_event recorded as made by an
    agent in this session is judged only for that agent. One with no record (made by hand, by the main
    session, or before 0.2.95) is held by the first agent to hand it back from the clone until its turn
    ends (see release_branches) or the hold goes stale; another agent naming it meanwhile is not redirected."""
    branch = report_branch(message)
    if not branch:
        return cwd, ""
    top, main = worktree_root(cwd), main_root(cwd)
    current = git_out(["rev-parse", "--abbrev-ref", "HEAD"], cwd)
    if not (top and main and top.resolve() == main.resolve()) or current != (0, default_branch(cwd)):
        return cwd, ""
    tree = next((Path(path) for name, path in worktree_branches(cwd) if name == branch and Path(path).is_dir()), None)
    if tree is None:
        return cwd, (f"no worktree was found for `{branch}`, the branch your report names, in this repository, "
                     f"so {cwd} was judged")
    maker = worktree_maker(cwd, branch, tree, session)
    if maker == agent:
        return tree, ""
    if maker:
        return cwd, (f"the worktree of `{branch}`, the branch your report names, was made by another builder "
                     f"({maker}), so {cwd} was judged: name the branch you worked on")
    owner = claim_branch(cwd, branch, agent, session)
    if owner:
        return cwd, (f"`{branch}`, the branch your report names, is being handed back by another builder "
                     f"({owner}), so {cwd} was judged: name the branch you worked on")
    return tree, ""


def worktree_maker(cwd: Path, branch: str, tree: Path, session: str) -> str:
    """The agent recorded as having made `tree` for `branch` in this session, or "". The record is matched by
    branch and stamp, not path, so a moved worktree keeps its maker. A record from another session, or for a
    worktree since removed and added again by hand, does not count."""
    try:
        loaded = load_config(cwd)
    except (OSError, ValueError):
        loaded = None
    if loaded is None:
        return ""
    record = read_json(state_dir(loaded[0], cwd) / OWNERS).get(branch)
    if not (isinstance(record, dict) and record.get("session") == session and record.get("agent")
            and record.get("made") == worktree_stamp(tree)):
        return ""
    return str(record["agent"])


HOLD_SECONDS = 2 * 3600  # a hold older than this, or from another session, is stale: its holder never stopped


@contextmanager
def branch_holds(config: dict, cwd: Path):
    """Yields the branch holds under an exclusive lock and writes them back, so concurrent hand-backs do not
    lose each other's claims. Without fcntl (Windows) the file is not locked."""
    holds_file = state_dir(config, cwd) / "handback-branches.json"
    with (holds_file.parent / "handback-branches.lock").open("a") as handle:
        try:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        except ImportError:
            pass
        holds = read_json(holds_file)
        before = dict(holds)
        yield holds
        if holds != before:
            write_json(holds_file, holds)


def claim_branch(cwd: Path, branch: str, agent: str, session: str) -> str:
    """Hold `branch` for `agent`; the other agent that holds it, or "". A stale hold is replaced."""
    try:
        loaded = load_config(cwd)
    except (OSError, ValueError):
        loaded = None
    if loaded is None:
        return ""
    with branch_holds(loaded[0], cwd) as holds:
        hold = holds.get(branch)
        live = (isinstance(hold, dict) and hold.get("session") == session
                and isinstance(hold.get("ts"), (int, float)) and time.time() - hold["ts"] < HOLD_SECONDS)
        if live and hold.get("agent") != agent:
            return str(hold.get("agent"))
        holds[branch] = {"agent": agent, "session": session, "ts": round(time.time())}
    return ""


def release_branches(config: dict, cwd: Path, agent: str) -> None:
    """At an agent's SubagentStop: the branches it handed back from the clone are free for the next round."""
    with branch_holds(config, cwd) as holds:
        for branch in [b for b, hold in holds.items() if isinstance(hold, dict) and hold.get("agent") == agent]:
            del holds[branch]


def check(hook_input: dict, report: str | None, let_go: list[str] | None = None) -> int:
    """`report`: the SubagentHandback report this PreToolUse run is about; None on Stop and SubagentStop.
    `let_go` receives the failures of a hand-back this run lets through as a release; main reports them."""
    start = time.monotonic()
    session = hook_input.get("session_id", "")
    agent = hook_input.get("agent_id", "")
    cwd = start_dir(hook_input)
    message = report if report is not None else hook_input.get("last_assistant_message") or ""
    cwd, not_found = handback_tree(cwd, message, agent, session) if agent else (cwd, "")
    if message.lstrip().startswith("BLOCKED"):
        # A BLOCKED report passes whatever the slice's state; the log and the slice record need it.
        try:
            loaded = load_config(cwd)
        except (OSError, ValueError):
            loaded = None
        if loaded is not None and report is not None and (missing := blocked_missing(loaded[0], report)):
            current = hook_input.get("tool_use_id", "")
            if handback_denials(loaded[0], cwd, agent, current=current) < HANDBACK_DENIALS:
                append(*loaded, "done-check", {"session": session, "agent": agent,
                                               "decision": "fail", "reason": "BLOCKED report", "failures": missing})
                print("nonslop done-check: a BLOCKED report must show you tried to fix it yourself and say "
                      "what it needs (rule R29). Missing:", file=sys.stderr)
                for problem in missing:
                    print(f"  - {problem}", file=sys.stderr)
                if not_found:
                    print(f"  ({not_found})", file=sys.stderr)
                print("Your report was not delivered. Add those lines and call SubagentHandback again.",
                      file=sys.stderr)
                return 2
            # Claude Code drops a report whose hand-back keeps being denied: let this one go.
            append(*loaded, "done-check", {"session": session, "agent": agent,
                                           "decision": "released", "reason": "BLOCKED report", "failures": missing})
            if let_go is not None:
                let_go.append("BLOCKED report let through without the rule R29 fields it lacks: "
                              + "; ".join(missing))
        if loaded is not None:
            append(*loaded, "done-check", {"session": session, "agent": agent,
                                           "decision": "skip", "reason": "BLOCKED report"})
            note_blocked(loaded[0], cwd, agent)
            if report is None and agent:
                handback_checked(loaded[0], cwd, "done-check", agent, "")  # the turn is over: drop its notes
        return 0
    try:
        loaded = load_checked_config(cwd)
    except ConfigError as error:
        # exit 1 would let the session end unchecked; a config nobody can read blocks instead
        print(f"nonslop done-check: .nonslop.toml is invalid, so the slice cannot be checked: {error}",
              file=sys.stderr)
        if report is None:
            print(FINAL_REPORT, file=sys.stderr)
        return 2
    if loaded is None:
        return 0
    config, root = loaded

    def log(decision: str, **extra: object) -> None:
        ms = int((time.monotonic() - start) * 1000)
        append(config, root, "done-check", {"session": session, "agent": agent,
                                            "decision": decision, "ms": ms, **extra})

    handback = last_handback(hook_input) if report is None and agent else ""
    if report is None and agent and handback_checked(config, cwd, "done-check", agent, handback):
        log("skip", reason="hand-back already checked")
        return 0
    done = config.get("done", {})
    prefix = done.get("branch_prefix", "claude/")
    code, branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd)
    # Cheap checks before unchanged_since_start, which fingerprints the whole tree.
    if not agent:
        try:
            reason = ("not a slice branch" if code != 0 or not branch.startswith(prefix)
                      else not_the_main_sessions_slice(config, cwd, branch))
            plain = (bool(reason) and report is None and bool(done.get("run"))
                     and plain_session(config, root, cwd, branch if code == 0 else "", session))
        except OSError as error:  # an unusable scratch holds no slice record and no start record
            print(f"nonslop done-check: nothing was checked, the scratch directory cannot be used: {error}",
                  file=sys.stderr)
            return 0
        if reason:
            if plain:
                return plain_stop(config, root, cwd, hook_input, log)
            log("skip", reason=reason, branch=branch)
            return 0
    if unchanged_since_start(config, root, cwd, session):
        log("skip", reason="unchanged")
        return 0
    log_dir = scratch_dir(config, root)
    state_file = state_dir(config, cwd) / "done-check.json"
    tips = []
    if (code != 0 or not branch.startswith(prefix)) and agent:
        # A worktree on its own branch that pushed with `HEAD:<prefix><slice>` is that slice.
        tips = remote_slice_tips(cwd, prefix)
    if len(tips) == 1:
        branch = tips[0]
        key = branch
        failures = collect_failures(config, cwd, log_dir, branch, mapped=True)
    elif code != 0 or not branch.startswith(prefix):
        # A subagent that changed something and is not on a slice branch has left its slice.
        failures = [f"you are on `{branch or 'no branch'}`, not on a slice branch (`{prefix}<slice>`): "
                    "move your work to the branch named in your prompt, from the default branch on the remote"]
        if tips:
            failures[0] += f"; HEAD is the tip of several remote slice branches ({', '.join(tips)}), so none is assumed"
        key = f"{branch}:offbranch"
    else:
        key = branch
        failures = collect_failures(config, cwd, log_dir, branch)
    if failures and not_found:
        failures.append(not_found)
    sha = git_out(["rev-parse", "HEAD"], cwd)[1]
    if not failures:
        clear_state(state_file, key)
        auto_clean(config, cwd)
        slices.touch(config, cwd, branch, status="open", done_check={"sha": sha, "ok": True})
        where = non_github_origin(cwd) if "pr" in done.get("require", DEFAULT_REQUIRE) else ""
        log("pass", branch=branch, **({"pr_skipped": where} if where else {}))
        if where:
            note = f"nonslop: origin is {where}, not on GitHub, so the pull request check was skipped."
            # on a hand-back stdout belongs to main(), which may rewrite the report there
            if report is None:
                print(json.dumps({"systemMessage": note}))
            else:
                print(note, file=sys.stderr)
        return 0
    if handback:
        # The report went out before this SubagentStop: a block would reach nobody.
        log("undelivered", branch=branch, failures=failures)
        return 0
    released = retries_exhausted(state_file, key, failures, done.get("stop_retries", 2), agent)
    current = hook_input.get("tool_use_id", "")
    if report is not None and handback_denials(config, cwd, agent, current=current) >= HANDBACK_DENIALS:
        released = True
    if released:
        clear_state(state_file, key, agent)  # this agent's next round on the branch starts at retry 0
        if branch.startswith(prefix):
            slices.touch(config, cwd, branch, status="released",
                         done_check={"sha": sha, "ok": False, "failures": failures})
        log("released", branch=branch, failures=failures)
        if report is not None and let_go is not None:
            let_go.extend(failures)
        else:
            print(json.dumps({"systemMessage": release_note(failures)}))
        return 0
    log("fail", branch=branch, failures=failures)

    print("nonslop done-check: slice is not finished:", file=sys.stderr)
    for problem in failures:
        print(f"  - {problem}", file=sys.stderr)
    scope = (slices.load(config, cwd, branch) or {}).get("scope_in") or []
    if advice := fix_first(failures, scope):
        print(advice, file=sys.stderr)
        if report is not None:
            print("Your report was not delivered. Fix this and call SubagentHandback again; if the cause is "
                  "outside your scope, hand back a report that starts with BLOCKED, naming the file, with a "
                  "`tried:` line (what you did to fix it yourself) and a `needs:` line (what it needs).",
                  file=sys.stderr)
        else:
            print(FINAL_REPORT, file=sys.stderr)
        return 2
    if report is not None:
        print("Your report was not delivered. Fix this and call SubagentHandback again; if you cannot, "
              "hand back a report that starts with BLOCKED, with a `tried:` line (what you did to fix it "
              "yourself) and a `needs:` line (what it needs).", file=sys.stderr)
    else:
        print("If you cannot resolve this, end with a report that starts with BLOCKED.", file=sys.stderr)
        print(FINAL_REPORT, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
