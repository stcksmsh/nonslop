#!/usr/bin/env python3
"""Run slopstop's Stop check, but only on slice branches.

slopstop's own Stop hook checks every session. A coordinator sits on the
default branch in a checkout full of untracked notes, where a full check is
slow and reports files nobody is shipping. This wrapper passes the hook
through unchanged when the branch starts with [done].branch_prefix and is
silent otherwise.

A builder that reports through the SubagentHandback tool has delivered its
report before SubagentStop fires, so the check also runs as a PreToolUse hook
on a nonslop:builder's SubagentHandback, where exit 2 withholds the report and
shows the findings to the builder. slopstop counts a repeat only when
`stop_hook_active` is set, which a PreToolUse payload lacks, so it is set here
once this agent has had a hand-back denied by this check. After
[nonslop_config.HANDBACK_DENIALS] denied hand-backs the next one is let through
as a release; the findings it was released with are noted for done-check, which
appends them to the report. The SubagentStop after a checked hand-back does not check again;
one after an unchecked, delivered hand-back logs a block as `undelivered` and exits 0.
"""

import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import slices  # noqa: E402
from done_check import handback_tree, not_the_main_sessions_slice  # noqa: E402
from log_event import append  # noqa: E402
from nonslop_config import (BUILDER, HANDBACK_DENIALS, default_branch, git_out, handback_checked,  # noqa: E402
                            handback_denials, handback_report, last_handback, load_config, note_handback,
                            read_hook_input, read_json, start_dir, unchanged_since_start)


def main() -> int:
    started = time.time()
    hook_input = read_hook_input()
    report = handback_report(hook_input)
    if hook_input.get("hook_event_name") == "PreToolUse" and (report is None or hook_input.get("agent_type") != BUILDER):
        return 0
    cwd = start_dir(hook_input)
    loaded = load_config(cwd)
    if loaded is None:
        return 0
    released: list[str] = []
    code = 1
    crashed = False
    try:
        code = check(hook_input, report is not None, *loaded, released)
    except Exception as error:
        crashed = True
        sys.stderr.write(f"nonslop slop-stop crashed, the slop checks did not run: {type(error).__name__}: {error}\n")
        raise
    finally:
        # Even after a crash: done-check waits for this note on every hand-back until it appears. A crash
        # is noted as not passed, so the SubagentStop after it runs the checks instead of skipping them.
        if report is not None:
            note_handback(loaded[0], cwd, "slop-stop", hook_input, denied=code == 2 or crashed, started=started,
                          released="\n".join(released))
    return code


def check(hook_input: dict, on_handback: bool, config: dict, root: Path, released: list[str]) -> int:
    """`released` receives the findings of a hand-back this run lets through as a release."""
    start = time.monotonic()
    cwd = start_dir(hook_input)
    session = hook_input.get("session_id", "")
    agent = hook_input.get("agent_id", "")

    def log(decision: str, **extra: object) -> None:
        ms = int((time.monotonic() - start) * 1000)
        append(config, root, "slop-stop", {"session": session, "decision": decision, "ms": ms, **extra})

    handback = last_handback(hook_input) if not on_handback and agent else ""
    if not on_handback and agent and handback_checked(config, cwd, "slop-stop", agent, handback):
        log("skip", reason="hand-back already checked")
        return 0
    prefix = config.get("done", {}).get("branch_prefix", "claude/")
    # Judge the folder done-check judges: in the cloud the clone sits on the default branch and the
    # builder's worktree is named by its report. State below stays keyed by the session's cwd.
    message = hand_back_message(hook_input, on_handback)
    work = handback_tree(cwd, message, agent, session)[0] if agent else cwd
    branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=work, capture_output=True, text=True, check=False
    ).stdout.strip()
    # Cheap checks before unchanged_since_start, which fingerprints the whole tree.
    if not branch.startswith(prefix):
        log("skip", reason="not a slice branch", branch=branch)
        return 0
    if not agent and (reason := not_the_main_sessions_slice(config, cwd, branch)):
        log("skip", reason=reason, branch=branch)
        return 0
    if unchanged_since_start(config, root, work, session):
        log("skip", reason="unchanged")
        return 0
    slop_input = hook_input
    if on_handback:
        slop_input = {**hook_input, "stop_hook_active": handback_denials(config, cwd, agent, ("slop-stop",)) > 0}
    if work != cwd:
        slop_input = {**slop_input, "cwd": str(work)}
    result = subprocess.run(slop_command(config, work, branch), input=json.dumps(slop_input), text=True,
                            capture_output=True, check=False)
    if result.returncode not in (0, 2):  # a crash ran no checks, so it must not read as a pass
        crash = f"nonslop: slopstop crashed (exit {result.returncode}): " + \
                (result.stderr.strip().splitlines() or ["no output"])[-1]
        if slop_input.get("stop_hook_active"):  # blocked once already: a crash that recurs must not trap the agent
            log("crash-released", branch=branch, code=result.returncode)
            if on_handback:
                released.append(crash)
            print(json.dumps({"systemMessage": f"{crash}. This change was not slop-checked; check it by hand."}))
            return 0
        result = subprocess.CompletedProcess(result.args, 2, result.stdout, f"{crash}\n{result.stderr[-1500:]}")
    if result.returncode == 2 and (notes := approved_gates_only(config, work, branch)):
        log("pass", branch=branch, code=0, reason="owner-approved gate change")
        print(json.dumps({"systemMessage": "nonslop: " + "; ".join(notes)}))
        note_release(config, work, branch)
        return 0
    if result.returncode == 2 and handback:
        # The report went out before this SubagentStop: a block would reach nobody.
        log("undelivered", branch=branch, code=result.returncode)
        return 0
    earlier = handback_denials(config, cwd, agent, current=hook_input.get("tool_use_id", "")) if on_handback else 0
    if result.returncode == 2 and earlier >= HANDBACK_DENIALS:
        slices.touch(config, work, branch, status="released",
                     slop_released={"ts": round(time.time()), "session": session,
                                    "sha": git_out(["rev-parse", "HEAD"], work)[1], "output": result.stderr})
        log("released", branch=branch, code=result.returncode)
        released.append(result.stderr)
        print(json.dumps({"systemMessage": "nonslop: slopstop findings were still open when the builder handed "
                                           "back; the slice is recorded as released, not done."}))
        return 0
    if on_handback and result.returncode == 0:
        released.append(slop_release(result.stdout))
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    log("block" if result.returncode == 2 else "pass", branch=branch, code=result.returncode)
    note_release(config, work, branch)
    return result.returncode


# slopstop's Stop hook takes no base and finds the default branch's itself, so a slice with another base
# hands it one here; its retries, release and hit log stay slopstop's own.
ON_BASE = ("import sys; sys.path.insert(0, sys.argv[1]); import slop; base = sys.argv[2]; "
           "slop.resolve_base = lambda root, cfg: base; sys.exit(slop.main(['hook', 'stop']))")


def slop_command(config: dict, cwd: Path, branch: str) -> list[str]:
    against = slices.base_of(slices.load(config, cwd, branch), cwd)
    if against == default_branch(cwd):
        return [sys.executable, str(slices.SLOP), "hook", "stop"]
    code, base = git_out(["merge-base", f"origin/{against}", "HEAD"], cwd)
    # An unreadable base is passed on by name: slopstop then fails and blocks, rather than checking nothing.
    # -I: `-c` would otherwise import from the hook's cwd, which is the tree being judged, ahead of the stdlib.
    return [sys.executable, "-I", "-c", ON_BASE, str(slices.SLOP.parent), base if code == 0 else f"origin/{against}"]


def hand_back_message(hook_input: dict, on_handback: bool) -> str:
    """The builder's report, as done-check reads it: the SubagentHandback call's, else the last message."""
    report = handback_report(hook_input)
    return report if on_handback and report is not None else hook_input.get("last_assistant_message") or ""


def approved_gates_only(config: dict, cwd: Path, branch: str) -> list[str]:
    """When the slice's brief has `## Gate files` and every blocking finding is `gate-tampered` on one
    of them, a note per approved path; else []. slopstop's hook prints text, so the findings come from
    `slop.py check --json` against the same base, as `nonslop slice verify` reads them."""
    record = slices.load(config, cwd, branch)
    if not record.get("gate_files"):
        return []
    default = default_branch(cwd)
    base = git_out(["merge-base", f"origin/{slices.base_of(record, cwd)}", "HEAD"], cwd)[1]
    notes: list[str] = []
    # The default branch's config judges, as in `slice verify`: the branch's own could approve itself.
    # A default branch not wired yet has none, and slopstop refuses a ref without one.
    wired = git_out(["show", f"origin/{default}:.nonslop.toml"], cwd)[0] == 0
    config_ref = ["--config-ref", f"origin/{default}"] if wired else []
    if not base or slices.slop_failures_with_approved_gates(cwd, base, config_ref, record, notes):
        return []
    return notes


def slop_release(stdout: str) -> str:
    """The findings slopstop printed when it let the agent go after repeated identical findings, or ""."""
    try:
        shown = json.loads(stdout)
    except ValueError:
        return ""
    return str(shown.get("systemMessage") or "") if isinstance(shown, dict) else ""


def note_release(config: dict, cwd: Path, branch: str) -> None:
    """slopstop lets an agent go after repeated identical findings and notes it in its own state.
    Copy that into the slice record, which outlives the worktree. slopstop never removes the entry, so a
    release is copied once: copying it again would undo a later verify that proved the same commit."""
    code, git_dir = git_out(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd)
    released = read_json(Path(git_dir) / "slopstop" / "released.json").get(branch) if code == 0 else None
    head = git_out(["rev-parse", "HEAD"], cwd)[1]
    if not released or released.get("sha") != head:
        return
    record = slices.load(config, cwd, branch)
    held = record.get("slop_released") or {}
    verify = record.get("verify") or {}
    if (held.get("ts"), held.get("sha")) == (released.get("ts"), head) or (verify.get("ok") and verify.get("sha") == head):
        return
    slices.touch(config, cwd, branch, status="released", slop_released=released)


if __name__ == "__main__":
    sys.exit(main())
