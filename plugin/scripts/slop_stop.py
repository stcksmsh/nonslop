#!/usr/bin/env python3
"""Run slopstop's Stop check on slice branches, and a narrower check on a plain session.

slopstop's own Stop hook checks every session. A coordinator sits on the
default branch in a checkout full of untracked notes, where a full check is
slow and reports files nobody is shipping. This wrapper passes the hook
through unchanged when the branch starts with [done].branch_prefix.

A main session that is on no slice and no coordinator (done_check.plain_session)
is judged only on the files it changed itself since its start: those of commits
it made and of files whose content differs from what was uncommitted then.
Blocking findings there keep it working once per set; `gate-tampered` does not
count, since the user can approve a gate edit in such a session. `function-growth`
is only a warning, but counts too, once per function. Every other
session is let through in silence.

A builder that reports through the SubagentHandback tool has delivered its
report before SubagentStop fires, so the check also runs as a PreToolUse hook
on a nonslop:builder's SubagentHandback, where exit 2 withholds the report and
shows the findings to the builder. slopstop counts a repeat only when
`stop_hook_active` is set, which a PreToolUse payload lacks, so it is set here
once this agent has had a hand-back denied by this check. After
[nonslop_config.HANDBACK_DENIALS] denied hand-backs the next one is let through
as a release; the findings it was released with are noted for done-check, which
appends them to the report. A function-growth warning alone denies no hand-back; `slice verify` notes it. The SubagentStop after a checked hand-back does not check again;
one after an unchecked, delivered hand-back logs a block as `undelivered` and exits 0.
"""

import contextlib
import itertools
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nonslop_config import TOO_OLD  # noqa: E402

if TOO_OLD and __name__ == "__main__":  # only a wired project gets here; exit 0 lets the session stop
    print(json.dumps({"systemMessage": f"{TOO_OLD}, so the slop check did not run."}))
    sys.exit(0)
import slices  # noqa: E402
from done_check import PLAIN, handback_tree, not_the_main_sessions_slice, plain_session  # noqa: E402
from log_event import append  # noqa: E402
from nonslop_config import (BUILDER, FINAL_REPORT, HANDBACK_DENIALS, default_branch, dirty_files,  # noqa: E402
                            file_mark, git_out, handback_checked, handback_denials, handback_report, last_handback, load_config,
                            note_handback, read_hook_input, read_json, session_file, start_dir, tree_state,
                            unchanged_since_start, worktree_root, write_json)

PLAIN_LIMIT_S = 60  # a plain session stops after every turn, so its one check must stay short
PLAIN_SHOWN = 8
# A finding as slopstop prints it; group 1 is set on an advisory.
FINDING = re.compile(r"^  \S.*?:\d+  \[[^\]]+\]( \(advisory\))? ")
# How git words a HEAD reflog entry for a commit made in this checkout, not one a pull or merge moved onto.
MADE_HERE = re.compile(r"^(commit\b|cherry-pick:|revert:|am:)|\((pick|reword|squash|fixup|continue)\)")


# What a failing machine (no git, a full disk) or bad data raises here. Anything else keeps its traceback.
FAILURES = (AttributeError, LookupError, OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError)


def main() -> int:
    """A failure of this hook lets the agent stop, and says in one line that nothing was checked."""
    try:
        return run_hook()
    except FAILURES as error:
        why = " ".join(f"{type(error).__name__}: {error}".split())
        print(json.dumps({"systemMessage": f"nonslop: the slop check did not run: {why}"}))
        return 0


def run_hook() -> int:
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
    except Exception:
        crashed = True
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
    head = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=work, capture_output=True, text=True, check=False
    )
    branch = head.stdout.strip()
    # Cheap checks before unchanged_since_start, which fingerprints the whole tree.
    reason = ("not a slice branch" if not branch.startswith(prefix)
              else "" if agent else not_the_main_sessions_slice(config, cwd, branch))
    if reason:
        if not agent and not on_handback:
            try:
                if plain_session(config, root, cwd, branch if head.returncode == 0 else "", session):
                    return plain_slop(config, root, cwd, hook_input, log)
            except OSError as error:  # an unusable scratch holds no start record to judge from
                print(f"nonslop slop-stop: nothing was checked, the scratch directory cannot be used: {error}",
                      file=sys.stderr)
                return 0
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
    crash = ""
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
        # A function-growth warning in the block is one not yet shown, which the approved gates must not
        # swallow; the findings on those gates are dropped, or the builder would revert approved work.
        growth = [line for line in result.stderr.splitlines() if "  [function-growth] (advisory) " in line]
        if not growth or on_handback:
            log("pass", branch=branch, code=0, reason="owner-approved gate change")
            print(json.dumps({"systemMessage": "nonslop: " + "; ".join(notes)}))
            note_release(config, work, branch)
            return 0
        head = ("slopstop: a function this branch changed became much more complex. This stops you once per "
                "function: fix it, or if it is right to be that long, say why.")
        result.stderr = "\n".join([head, *growth, *(f"nonslop: {note}" for note in notes)]) + "\n"
    if result.returncode == 2 and on_handback and not crash and only_advisories(result.stderr):
        # A warning alone must not spend a denial that a blocker needs; `slice verify` notes it instead.
        log("pass", branch=branch, code=0, reason="advisory only")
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
    # "not blocking again" on a warning is no release, so it stays out of the report
    if on_handback and result.returncode == 0 and not only_advisories(note := slop_release(result.stdout)):
        released.append(note)
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    if result.returncode == 2 and not on_handback:  # a denied hand-back is sent again whole
        print(FINAL_REPORT, file=sys.stderr)
    log("block" if result.returncode == 2 else "pass", branch=branch, code=result.returncode)
    note_release(config, work, branch)
    return result.returncode


def session_changes(top: Path, start: dict) -> tuple[str, set[str], set[str]]:
    """The diff base, the files the session changed since `start` (nonslop_config's `.start` record) and the
    files that also changed in commits since then that are not its own.

    After a branch switch or a rebase the start's HEAD is no ancestor, and only uncommitted work counts."""
    code, head = git_out(["rev-parse", "-q", "--verify", "HEAD"], top)
    head = head if code == 0 else ""
    began = start["head"]
    ancestor = not began or (head != "" and git_out(["merge-base", "--is-ancestor", began, head], top)[0] == 0)
    base = began if ancestor else head
    if not base:  # no commit to compare with: everything is new
        base = git_out(["hash-object", "-t", "tree", os.devnull], top)[1]
    changed = set(dirty_files(top) or {})
    others: set[str] = set()
    if ancestor and head and head != began:
        mine, others = committed_files(top, f"{began}..{head}" if began else head, start["since"])
        changed |= mine
    before = start["files"]
    return base, {name for name in changed if name not in before or before[name] != file_mark(top / name)}, others


def committed_files(top: Path, span: str, since: int) -> tuple[set[str], set[str]]:
    """Files of the commits in `span`: those the session is to answer for, and those of the other commits.

    Its own were made since its start, are not on the remote default branch, and are either on no remote or
    made in this checkout, so what a pull brought in is not its."""
    default = f"origin/{default_branch(top)}"
    known = git_out(["rev-parse", "-q", "--verify", default], top)[0] == 0
    # log.showSignature would put the signature's text between the lines read here
    listed = git_out(["log", "--no-merges", "--no-show-signature", "--format=%H %ct", span,
                      *([f"^{default}"] if known else [])], top)[1]
    recent = [words[0] for line in listed.splitlines()
              if len(words := line.split()) == 2 and words[1].isdigit() and int(words[1]) >= since]
    judged: set[str] = set()
    if recent:
        unpushed = set(git_out(["rev-list", span, "--not", "--remotes"], top)[1].split())
        log = git_out(["log", "-g", "-n", "500", "--no-show-signature", "--date=unix", "--format=%H%x09%gd%x09%gs",
                       "HEAD"], top)[1]
        moves = [parts for line in log.splitlines() if len(parts := line.split("\t", 2)) == 3]
        made = {sha for sha, _, what in moves if MADE_HERE.search(what)}
        # a pull from a URL or a path leaves what it brought on no remote ref
        for (new, when, what), (old, _, _) in itertools.pairwise(moves):
            if what.startswith("pull") and not MADE_HERE.search(what) and int(re.sub(r"\D", "", when) or 0) >= since:
                unpushed -= set(git_out(["rev-list", f"{old}..{new}"], top)[1].split())
        judged = {sha for sha in recent if sha in unpushed or sha in made}
    rest = set(git_out(["rev-list", "--no-merges", span], top)[1].split()) - judged
    return commit_files(top, judged), commit_files(top, rest)


def commit_files(top: Path, shas: set[str]) -> set[str]:
    if not shas:
        return set()
    result = subprocess.run(["git", "diff-tree", "--stdin", "-r", "--root", "--no-renames", "--no-commit-id",
                             "--name-only", "-z"], cwd=top, input="".join(f"{sha}\n" for sha in shas).encode(),
                            capture_output=True, timeout=20, check=False)
    return {os.fsdecode(name) for name in result.stdout.split(b"\0") if name}


def plain_git_env() -> dict[str, str]:
    """The environment with git config that keeps `a/` and `b/` in diffs, which slopstop reads the names by."""
    env = dict(os.environ)
    given = env.get("GIT_CONFIG_COUNT", "")
    count = int(given) if given.isdigit() else 0
    for key in ("diff.mnemonicPrefix", "diff.noprefix"):
        env[f"GIT_CONFIG_KEY_{count}"], env[f"GIT_CONFIG_VALUE_{count}"] = key, "false"
        count += 1
    env["GIT_CONFIG_COUNT"] = str(count)
    return env


def slop_findings(top: Path, base: str) -> list[dict] | str:
    """slopstop's findings against `base`, or why there are none to go by: "limit" or a crash line."""
    # -I: the tree being judged must not get to stand in for a module of the check
    process = subprocess.Popen([sys.executable, "-I", str(slices.SLOP), "check", "--base", base, "--json"], cwd=top,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               errors="replace", start_new_session=True, env=plain_git_env())
    try:
        out, err = process.communicate(timeout=PLAIN_LIMIT_S)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):  # the group, so a linter it started does not run on
            if hasattr(os, "killpg"):
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        process.communicate()
        return "limit"
    try:
        found = json.loads(out) if process.returncode in (0, 1) else None
    except ValueError:
        found = None
    if isinstance(found, list) and all(isinstance(item, dict) for item in found):
        return found
    return f"exit {process.returncode}: " + (err.strip().splitlines() or ["no output"])[-1][:300]


def plain_mark(finding: dict) -> str:
    """What makes a finding the same one at the next stop: not line numbers, the finding's own or one in its
    message, which move with every edit above them."""
    rule, message = finding.get("rule"), str(finding.get("msg"))
    # function-growth blocks once per function, whose name opens the message, not once per pair of numbers
    what = message.split("`")[:2] if rule == "function-growth" else re.sub(r":\d+\b", ":N", message)
    return json.dumps([rule, finding.get("file"), what])


def plain_slop(config: dict, root: Path, cwd: Path, hook_input: dict, log) -> int:
    """The slop check of a plain session: only findings in files it changed, and one block per set of them."""
    session = hook_input["session_id"]
    start = read_json(session_file(config, root, session, ".start"))
    top = worktree_root(cwd)
    if str(hook_input.get("last_assistant_message") or "").lstrip().startswith("BLOCKED"):
        log("skip", reason=f"{PLAIN}: BLOCKED")
        return 0
    if (top is None or start.get("top") != str(top) or not isinstance(start.get("head"), str)
            or not isinstance(start.get("files"), dict) or type(start.get("since")) is not int):
        log("skip", reason=f"{PLAIN}: no start data")
        return 0
    record = session_file(config, root, session, ".plain-slop")
    state = read_json(record)

    def keep(message: str = "") -> bool:
        """Write `state`, then say `message`. False when it cannot be remembered."""
        kept = True
        try:
            write_json(record, state)
        except OSError as error:
            kept = False
            message = message and f"{message} (could not record that this was said: {error})"
        if message:
            print(json.dumps({"systemMessage": f"nonslop: {message}"}))
        return kept

    def left(lines: list[str]) -> str:
        more = f" (+{len(lines) - PLAIN_SHOWN} more)" if len(lines) > PLAIN_SHOWN else ""
        return "slop findings left in files this session changed: " + "; ".join(lines[:PLAIN_SHOWN]) + more

    # the start record was taken in the session's folder, which a later `cd` into the project leaves
    reverted = unchanged_since_start(config, root, root, session) or unchanged_since_start(config, root, cwd, session)
    # taken before the check, so a file written while it runs is judged at the next stop
    tree = "" if reverted or state.get("stalled") else tree_state(root)
    if reverted or state.get("stalled") or state.get("tree") == tree:
        log("skip", reason=f"{PLAIN}: {'over the time limit before' if state.get('stalled') else 'unchanged'}")
        if untold := state.pop("untold", []):
            # what a block named is still there, and the agent stops without a change
            state["told"] = state.get("blocked", [])
            keep("" if reverted else left(untold))
        return 0
    base, changed, others = session_changes(top, start)
    found = slop_findings(top, base) if changed else []
    state["tree"] = tree
    state.pop("untold", None)
    if found == "limit":
        state["stalled"] = True
        log("released", reason=f"{PLAIN}: time limit")
        keep(f"the slop check did not end in {PLAIN_LIMIT_S} s: not blocking, and not run again in this session.")
        return 0
    if isinstance(found, str):
        log("released", reason=f"{PLAIN}: slopstop crashed")
        told, state["crashed"] = state.get("crashed"), True
        keep("" if told else f"slopstop crashed, so this session's changes were not slop-checked ({found}).")
        return 0
    found = [f for f in found if f.get("file") in changed and f.get("rule") != "gate-tampered"
             and (f.get("sev") == "block" or f.get("rule") == "function-growth")]
    marks = {plain_mark(f) for f in found}
    # a finding that is gone is forgotten, so the same one written again blocks again
    for key in ("blocked", "told"):
        state[key] = sorted(marks & set(state.get(key, [])))
    if not found:
        log("pass", reason=PLAIN)
        keep()
        return 0
    lines = [f"{f.get('file')}:{f.get('line')} [{f.get('rule')}] {f.get('msg')}" for f in found]
    blocked = set(state.get("blocked", []))
    if marks - blocked and not hook_input.get("stop_hook_active"):
        state.update(blocked=sorted(blocked | marks), untold=lines)
        if not keep():  # a block that cannot be remembered would repeat: let go instead
            return 0
        log("block", reason=PLAIN, findings=len(found))
        print(f"nonslop slop-stop: {len(found)} slop finding(s) to act on in files this session changed:",
              file=sys.stderr)
        for finding, line in zip(found, lines, strict=True):
            print(f"  {line}" + (f"  -> {finding['hint']}" if finding.get("hint") else ""), file=sys.stderr)
        if older := sorted({f["file"] for f in found if f["file"] in start["files"] or f["file"] in others}):
            print("Also changed before this session or by commits that are not its own, and judged whole, so a "
                  f"finding there may be older than it: {', '.join(older)}", file=sys.stderr)
        print("Fix them before you finish; do not suppress them, skip tests or edit lint config. If the user asked "
              "for what is reported (a test deleted, a dependency added), do not undo it: tell the user what the "
              "check reports, then stop. Do the same for a finding you can show is wrong.", file=sys.stderr)
        if any(f.get("rule") == "function-growth" for f in found):
            print("function-growth is a heuristic: if a function is right to be that long, say why and finish; it "
                  "does not block again.", file=sys.stderr)
        print(FINAL_REPORT, file=sys.stderr)
        return 2
    log("released", reason=PLAIN, findings=len(found))
    told = set(state.get("told", []))
    state["told"] = sorted(told | marks)
    keep(left(lines) if marks - told else "")
    return 0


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
    if not base or slices.slop_failures(cwd, base, config_ref, record, notes):
        return []
    return [note for note in notes if note.startswith("owner-approved")]


def only_advisories(text: str) -> bool:
    """Whether `text` lists findings and every one of them is advisory, whatever else was printed with it."""
    found = [match for line in text.splitlines() if (match := FINDING.match(line))]
    return bool(found) and all(match[1] for match in found)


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

    def change(record: dict) -> dict | None:
        held = record.get("slop_released") or {}
        verify = record.get("verify") or {}
        if (held.get("ts"), held.get("sha")) == (released.get("ts"), head) or (verify.get("ok") and verify.get("sha") == head):
            return None
        return {**(record or slices.bare(branch)), "status": "released", "slop_released": released}

    slices.update(config, cwd, branch, change)


if __name__ == "__main__":
    sys.exit(main())
