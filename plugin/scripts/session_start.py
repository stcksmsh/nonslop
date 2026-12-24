#!/usr/bin/env python3
"""Print the rules and project wiring into a fresh context.

  session_start.py              SessionStart hook: plain text on stdout, for the main session.
                                Runs on startup, /clear and compaction. Includes the state file and
                                a warning when it differs from the remote default branch. After a
                                coordinator's compaction it prints a short handover instead: a line
                                telling it to resume, the open slices as they are now, and the state
                                file's working sections. Claude Code shows only a 2 KB preview of
                                hook output above its inline cap, so the full rules would push all
                                of that out of the context.
  session_start.py --subagent   SubagentStart hook: the same rules as additionalContext JSON, so
                                builders and reviewers start with them. No state file: a subagent
                                gets its task from its prompt.
  session_start.py --resume     SessionStart hook on resume: takes anew what slop-stop compares a plain
                                session's changes with. Prints nothing.
  session_start.py --print      Plain text for a human (`nonslop rules`).
  session_start.py --subagent-stop
                                SubagentStop hook: marks the agent's scratch directory finished, for
                                `nonslop clean --apply` to remove. Prints nothing.

The main session and each subagent get a scratch directory of their own, `<scratch>/main/` and
`<scratch>/<agent id>/` in the main checkout; the scratch root is listed in .git/info/exclude.

Silent in projects without .nonslop.toml.
"""

# annotations stay unevaluated, so an older Python loads this far and the hook can say it is too old
from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nonslop_config import (  # noqa: E402
    TOO_OLD,
    ConfigError,
    config_notes,
    default_branch,
    find_config,
    git_deadline,
    git_out,
    load_checked_config,
    main_root,
    read_hook_input,
    record_session_resume,
    record_session_start,
    remote_session,
    session_file,
    start_dir,
    started_here,
)

if TOO_OLD and __name__ == "__main__":  # the modules below may not load on this Python: one line instead of a traceback
    _mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if _mode != "--late" and find_config(start_dir({} if _mode == "--print" else read_hook_input())) is not None:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": TOO_OLD}})
              if _mode == "--subagent" else TOO_OLD)
    sys.exit(0)
import slices  # noqa: E402
from log_event import append  # noqa: E402
from slice_cli import (  # noqa: E402
    disk_size,
    human,
    managed,
    prefix_of,
    remote_head,
    worktree_entries,
    worktrees,
)

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
STATE_MAX_LINES = 80
FETCH_TIMEOUT_S = 4
RESUME_LINE = ("You are the coordinator. Continue where you were: run the coordinator skill's Start steps "
               "(`nonslop status`, reconcile), then carry on with the step in progress.")
# How Claude Code records a typed `/nonslop:coordinator` in the transcript.
COORDINATOR_INVOKED = re.compile(r"<command-name>/?nonslop:coordinator</command-name>")
# The same command as a UserPromptSubmit hook sees it: the prompt text as typed.
COORDINATOR_PROMPT = re.compile(r"\s*/nonslop:coordinator\b")
# Claude Code caps hook stdout at 10,000 characters; above it only a preview lands
# (code.claude.com/docs/en/hooks).
MAX_BYTES = 9000
GIT_TIMEOUT_S = 2
# All git calls of one hook run end by then: the hooks have ten seconds, and Python's start takes some.
GIT_BUDGET_S = 6
DISK_SIZE_S = 1
HANDOVER_SECTIONS = ("in flight", "next", "waiting on owner", "owner only")


def section(title: str, body: str) -> str:
    return f"## {title}\n{body.strip()}\n"


def render_commands(config: dict) -> str:
    commands = {name: command for name, command in config.get("commands", {}).items() if command}
    if not commands:
        return ""
    lines = [f"- {name}: `{command}`" for name, command in commands.items()]
    return section("Project commands (use these exactly, do not substitute your own)", "\n".join(lines))


def merge_policy_line(config: dict) -> str:
    value = config.get("merge", {}).get("coordinator", "auto")
    if value == "auto":
        return ("- Merge policy: the coordinator merges after verify passes, the separate review is clean or minor "
                "at the head, and CI is green. Subagents never merge.")
    line = '- Merge policy: merges wait for the owner\'s "merge <n>". Subagents never merge.'
    if value != "ask":
        line += f' WARNING: [merge] coordinator = {value!r} is not "ask" or "auto"; treated as "ask".'
    return line


def render_project_rules(config: dict) -> str:
    env = config.get("env", {})
    prefix = config.get("done", {}).get("branch_prefix", "claude/")
    lines = [f"- Slice branches are named `{prefix}<slice>`; only those are checked as finished slices at Stop."]
    scratch = slices.scratch_relative(config)
    lines.append(
        f"- Scratch: `{scratch}/<agent id>/` in the main checkout (`main/` for the main session), not home or `/tmp`. "
        "Only what can be deleted at any time without loss; what must survive goes in the repo or the state file."
    )
    if sink := env.get("audio_sink"):
        lines.append(
            f"- Never play audio on the default output. Run anything that makes sound with "
            f"`env PIPEWIRE_NODE={sink} PULSE_SINK={sink} ...` and prefer offline renders."
        )
    lines.append(merge_policy_line(config))
    lines.extend(f"- {note}" for note in config.get("rules", {}).get("notes", []))
    return section("This project", "\n".join(lines))


def state_freshness(root: Path, relative: str, text: str) -> str:
    """One warning line when the local state file is not what the remote default branch has.

    The local file is still the one printed: a coordinator's edits stay local until one state PR per
    session, so they may be the only copy of the last session's state. A main checkout that is behind
    (nothing pulls it) is told to update keeping those edits, never to prefer origin's copy.
    Offline or slow: say nothing.
    """
    default = default_branch(root)
    if git_out(["fetch", "--quiet", "origin", default], root, timeout=FETCH_TIMEOUT_S)[0] != 0:
        return ""
    code, remote_text = git_out(["show", f"origin/{default}:./{relative}"], root)
    if code == 0 and remote_text == text.strip():
        return ""
    main = main_root(root) or root
    code, behind = git_out(["rev-list", "--count", f"HEAD..origin/{default}"], main)
    if code != 0:
        return (f"WARNING: this {relative} differs from origin/{default}:{relative} and it is unknown whether "
                f"the main checkout is behind; keep any local edits, they may be the only copy.")
    if behind == "0":
        return (f"WARNING: this {relative} has uncommitted or unmerged edits; trust it over "
                f"origin/{default}:{relative}.")
    lag = f"the main checkout's HEAD is {behind} commit(s) behind origin/{default}"
    if git_out(["rev-list", "--count", f"origin/{default}..HEAD", "--", relative], root)[1] not in ("", "0"):
        return (f"WARNING: this {relative} has commits not on origin/{default} and {lag}: run "
                f"`git -C {main} merge origin/{default}` (keeps the commits; on a {relative} conflict keep both "
                f"sides' content), then trust the local file.")
    if git_out(["diff", "--quiet", "HEAD", "--", relative], root)[0] != 0:
        return (f"WARNING: this {relative} has uncommitted edits and {lag}: run "
                f"`git -C {main} checkout --merge --detach origin/{default}` (merges the edits in; on a conflict "
                f"resolve the markers keeping both sides), then trust the local file.")
    return f"WARNING: {lag}: run `git -C {main} checkout --detach origin/{default}`, then read {relative} again."


def cut(text: str, budget: int, note: str) -> str:
    """`text` cut at a line to fit `budget` bytes, ending with `note`; unchanged when it fits."""
    if len(text.encode()) <= budget:
        return text
    kept = text.encode()[:max(budget - len(note.encode()) - 1, 0)].decode(errors="ignore")
    return kept[:kept.rfind("\n") + 1] + note + "\n"


def render_state(config: dict, root: Path, check_fresh: bool = False) -> str:
    relative = config.get("state", {}).get("file")
    if not relative:
        return ""
    path = root / relative
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    body = "\n".join(lines[:STATE_MAX_LINES])
    if len(lines) > STATE_MAX_LINES:
        body += f"\n[truncated: {len(lines) - STATE_MAX_LINES} more lines in {relative}]"
    if check_fresh and (warning := state_freshness(root, relative, text)):
        body = f"{warning}\n{body}"
    return section(f"Current state ({relative})", body)


def coordinator_invoked_now(hook_input: dict) -> bool:
    """UserPromptSubmit or PostToolUse input that is the coordinator skill being invoked, judged the way
    coordinator_entry judges a transcript line."""
    if hook_input.get("hook_event_name") == "PostToolUse":
        tool_input = hook_input.get("tool_input")
        return (hook_input.get("tool_name") == "Skill" and isinstance(tool_input, dict)
                and tool_input.get("skill") == "nonslop:coordinator")
    prompt = hook_input.get("prompt")
    return isinstance(prompt, str) and bool(COORDINATOR_PROMPT.match(prompt))


def mark_coordinator(config: dict, root: Path, hook_input: dict) -> None:
    """A cloud session has no transcript for ran_coordinator to read, so the invocation is recorded in scratch."""
    if not coordinator_invoked_now(hook_input):
        return
    with contextlib.suppress(OSError):  # no scratch: behaves as it did without a marker
        marker = session_file(config, root, hook_input["session_id"], ".coord")
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("", encoding="utf-8")


def ran_coordinator(transcript_path: str, marker: Path | None = None) -> bool:
    """Did this session invoke the coordinator skill? Only typed commands and Skill tool calls count,
    so a builder whose prompt or tool output mentions the skill is not taken for the coordinator.
    The marker (see mark_coordinator) stands in for a transcript that is missing."""
    try:
        if marker is not None and marker.exists():
            return True
    except OSError:
        pass
    if not transcript_path:
        return False
    try:
        with open(transcript_path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if "nonslop:coordinator" in line and coordinator_entry(line):
                    return True
    except OSError:
        return False
    return False


def coordinator_entry(line: str) -> bool:
    try:
        entry = json.loads(line)
    except json.JSONDecodeError:
        return False
    message = entry.get("message") if isinstance(entry, dict) else None
    if not isinstance(message, dict):
        return False
    content = message.get("content")
    if entry.get("type") == "user":
        return isinstance(content, str) and bool(COORDINATOR_INVOKED.search(content))
    if entry.get("type") == "assistant" and isinstance(content, list):
        return any(isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "Skill"
                   and (block.get("input") or {}).get("skill") == "nonslop:coordinator" for block in content)
    return False


def render_slices(config: dict, root: Path) -> str:
    """What the slice records say is open. Local files only: this hook has ten seconds."""
    lines = []
    try:
        files = slices.record_files(config, root)
    except OSError:  # an unwritable scratch dir holds no records
        return ""
    for path, record in files:
        status = record.get("status")
        if status not in slices.OPEN:
            continue
        try:
            verify, review = record.get("verify") or {}, slices.last_review(record)
            line = (f"- {record['branch']}: {status}; verify "
                    f"{'none' if not verify else 'ok' if verify.get('ok') else 'FAILED'} "
                    f"{str(verify.get('sha', ''))[:9]}; review {review.get('verdict', 'none')} {str(review.get('sha', ''))[:9]}")
        except (AttributeError, KeyError, TypeError, IndexError):
            lines.append(f"- skipped a malformed slice record: {path}")
            continue
        if status == "released":
            line += "  <- let go with finish checks failing; not done"
        lines.append(line)
    if not lines:
        return ""
    lines.append("Run `nonslop status` for pull requests, CI and worktrees before acting on these.")
    return section("Slices in flight (from the slice records)", "\n".join(lines))


def unsaved_work(tree: Path) -> str:
    return "".join(f" {word}" for word in slices.unsaved(tree, timeout=GIT_TIMEOUT_S))


def render_disk(config: dict, root: Path) -> str:
    """One line when slice records marked merged or closed still have worktrees. Local files only and
    sized for at most a second (else counted only): this hook has ten seconds."""
    main = main_root(root)
    if main is None:
        return ""
    try:
        records = slices.all_records(config, main)
    except OSError:  # an unwritable scratch dir holds no records
        return ""
    finished = {record["branch"] for record in records
                if record.get("status") in ("merged", "closed") and isinstance(record["branch"], str)}
    prefix = prefix_of(config)
    trees = [entry["path"] for entry in worktree_entries(main)[1:]
             if entry["branch"] in finished and managed(main, entry, prefix)]
    if not trees:
        return ""
    deadline = time.monotonic() + DISK_SIZE_S
    sizes = [disk_size(tree, deadline) for tree in trees]
    size = "" if None in sizes else f" ({human(sum(sizes))})"
    return f"Disk: {len(trees)} finished worktree(s){size} can go: `nonslop clean --apply`\n"


def render_open_slices(config: dict, root: Path) -> str:
    """Built at compaction time: open slice records, and slice-branch worktrees holding work that is
    nowhere else but have no record. Other branches without a record are old, not in flight."""
    title = "Open slices (built after the compaction)"
    main = main_root(root)
    if main is None:
        return section(title, f"Could not read git in {root}. Run `nonslop status`.")
    trees = {branch: tree for branch, tree in worktrees(main).items() if tree != main}
    try:
        records = {record["branch"]: record for record in slices.all_records(config, main)}
        lines = []
        for branch in sorted(set(records) | set(trees)):
            record, tree = records.get(branch), trees.get(branch)
            # Skip what will not be shown before its git calls: the hook has ten seconds in all.
            if record is None and not branch.startswith(prefix_of(config)):
                continue
            if record is not None and record.get("status") not in slices.OPEN:
                continue
            unsaved = unsaved_work(tree) if tree else ""
            where = f"; worktree {tree}{unsaved}" if tree else ""
            if record is None:
                if unsaved:
                    lines.append(f"- {branch}: no slice record{where}")
                continue
            verify, review = record.get("verify") or {}, slices.last_review(record)
            verify_text = f"{'none' if not verify else 'ok' if verify.get('ok') else 'FAILED'} {str(verify.get('sha', ''))[:9]}"
            review_text = f"{review.get('verdict', 'none')} {str(review.get('sha', ''))[:9]}"
            lines.append(f"- {branch}: {record['status']}; head {(remote_head(main, branch, fetch=False) or 'none')[:9]}; "
                         f"verify {verify_text.strip()}; review {review_text.strip()}{where}")
    except (OSError, AttributeError, KeyError, TypeError, ValueError) as error:
        append(config, root, "session-start", {"error": repr(error)})
        return section(title, f"Could not read the slice records: {error!r}. Run `nonslop status`.")
    lines.append("Run `nonslop status` for pull requests and CI before acting on these." if lines else "none")
    return section(title, "\n".join(lines))


def handover_state(config: dict, root: Path, budget: int) -> str:
    """The state file's working sections, cut at a line to fit `budget` bytes."""
    relative = config.get("state", {}).get("file")
    if not relative or not (root / relative).is_file():
        return ""
    try:
        state = (root / relative).read_text(encoding="utf-8", errors="replace")
    except OSError as error:  # the handover goes on without the state rather than fail the compaction
        append(config, root, "session-start", {"error": repr(error)})
        return ""
    keep, parts = False, []
    for line in state.splitlines():
        # Only a `#` or `##` heading ends a section; `###` subheadings and lines like "#52 merged" are body.
        if heading := re.match(r"(#{1,2}) (.*)", line):
            keep = heading[1] == "##" and heading[2].strip().lower().startswith(HANDOVER_SECTIONS)
        if keep:
            parts.append(line)
    if not parts:
        return ""
    return cut("\n".join(parts).strip() + "\n", budget, f"[truncated: read {relative} for the rest]")


def print_compact(config: dict, root: Path) -> None:
    """Prints part by part: if the hook is killed at its timeout while git runs, the resume line,
    flushed before any git call, has still reached the context."""
    print(RESUME_LINE, flush=True)
    # Printed before the state, which is the part cut to fit: a coordinator that lost the merge rule
    # to a compaction would merge without the owner's word.
    merge_line = merge_policy_line(config)
    notes = "\n".join(config_notes(config, root))
    if notes:  # above the merge line, which can quote the config at any length
        print(notes, flush=True)
    print(merge_line, flush=True)
    relative = config.get("state", {}).get("file")
    pointer = ("Full rules, project commands and project rules: run `nonslop rules`."
               + (f" State file: {relative}." if relative else ""))
    open_slices = render_open_slices(config, root)
    print(open_slices, flush=True)
    # Each print adds a newline.
    budget = (MAX_BYTES - len(RESUME_LINE.encode()) - len(merge_line.encode()) - len(open_slices.encode())
              - len(notes.encode()) - len(pointer.encode()) - 6)
    if state := handover_state(config, root, budget):
        print(state)
    print(pointer)


def coordinator_compacted(config: dict, root: Path, hook_input: dict) -> bool:
    # A subagent's own compaction may carry its parent's session id and transcript; it is not the
    # coordinator. `agent_id` marks hooks fired inside a subagent.
    if hook_input.get("source") != "compact" or hook_input.get("agent_id"):
        return False
    try:
        marker = session_file(config, root, hook_input.get("session_id", ""), ".coord")
    except OSError:  # scratch cannot be created: the transcript alone decides
        marker = None
    return ran_coordinator(hook_input.get("transcript_path", ""), marker)


def render_rules(config: dict, notes: str = "") -> str:
    """The rules part of the start context. No git call: it is printed before any.

    `notes` (config_notes) go above every string taken from the config: Claude Code keeps only the start
    of a long hook output, and a cloned file must not be able to push them past it."""
    parts = [
        "# nonslop",
        notes,
        (PLUGIN_ROOT / "rules" / "core.md").read_text(encoding="utf-8"),
        render_commands(config),
        render_project_rules(config),
    ]
    return "\n".join(part for part in parts if part)


def render_tail(config: dict, root: Path, with_state: bool, hook_input: dict, budget: int | None) -> str:
    """What follows the rules. `hook_input` is the SessionStart payload; without one (subagent, `nonslop
    rules`) nothing is fetched. With a `budget`, the tail is cut at a line to stay within it in bytes, and
    its last line then says where to read the rest. `with_state` False (a subagent) gives no tail."""
    if not with_state:
        return ""
    parts = (
        render_state(config, root, check_fresh=bool(hook_input)),
        render_slices(config, root),
        render_disk(config, root) if hook_input.get("source") in ("startup", "clear") else "",
    )
    tail = "\n".join(part for part in parts if part)
    if budget is None:
        return tail
    relative = config.get("state", {}).get("file")
    note = ("[cut to fit the hook output: run `nonslop status`"
            + (f" or read {relative}" if relative else "") + " for the rest]")
    return cut(tail, budget, note)


def tail_budget(rules: str) -> int:
    return MAX_BYTES - len(rules.encode()) - 2  # the newline joining rules and tail, and print's own


def render(config: dict, root: Path, with_state: bool, hook_input: dict | None = None, extra: str = "",
           notes: str = "") -> str:
    """The rules, then `extra`, then the tail: the tail is what gets cut to fit, so `extra` never is."""
    rules = "\n".join(part for part in (render_rules(config, notes), extra) if part)
    tail = render_tail(config, root, with_state, hook_input or {}, tail_budget(rules))
    return "\n".join(part for part in (rules, tail) if part)


CLI_DIR = Path(__file__).resolve().parent.parent / "cli"


def put_cli_on_path() -> None:
    """Put `nonslop` on the Bash tool's PATH for this session. Claude Code runs the export lines that
    SessionStart hooks append to $CLAUDE_ENV_FILE before each Bash command. The CLI is not in the plugin's
    bin/ folder, because claude.ai refuses an account plugin with files there. Written in unwired projects
    too, as bin/ was, so `nonslop init` can run before a project is wired."""
    env_file = os.environ.get("CLAUDE_ENV_FILE")
    if not env_file:
        return
    line = f'export PATH={shlex.quote(str(CLI_DIR))}:"$PATH"\n'
    try:
        with open(env_file, "a+", encoding="utf-8") as handle:
            handle.seek(0)
            if line not in handle.read():
                handle.write(line)
    except OSError:
        return


def exclude_scratch(root: Path, relative: str) -> None:
    """List the scratch root in the main checkout's .git/info/exclude, which every worktree shares, once."""
    code, common = git_out(["rev-parse", "--path-format=absolute", "--git-common-dir"], root)
    if code != 0 or not common:
        return
    exclude, entry = Path(common) / "info" / "exclude", f"/{relative}/"
    text = exclude.read_text(encoding="utf-8", errors="replace") if exclude.is_file() else ""
    if {entry, f"{relative}/", f"/{relative}", relative} & {line.strip() for line in text.splitlines()}:
        return
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with open(exclude, "a", encoding="utf-8") as handle:
        handle.write(("\n" if text and not text.endswith("\n") else "") + entry + "\n")


def prepare_scratch(config: dict, root: Path, agent_id: str) -> str:
    """Make this agent's scratch directory (the main session's without an agent id) and keep the scratch
    root out of git. Returns what the start context says about it: for the main session only a warning."""
    relative = slices.scratch_relative(config)
    try:
        scratch = slices.agent_scratch(config, root, agent_id)
        if scratch is None:
            return f"No scratch directory: the agent id {agent_id!r} is not a plain name. Use `{relative}/main/`."
        scratch.mkdir(parents=True, exist_ok=True)
        # a resumed agent is running again: its old finished marker must not let `clean` remove its files
        (scratch / slices.FINISHED).unlink(missing_ok=True)
        exclude_scratch(root, relative)
        checkout = scratch.parent.parents[len(Path(relative).parts) - 1]  # scratch.parent is the scratch root
        link = slices.linked_root(checkout, relative)
    except OSError as error:  # an unwritable scratch must not cost the session its rules
        return f"Could not prepare the scratch directory: {error}"
    # the main session's path is in the rules; only a subagent, whose id it cannot know, is told
    line = f"Your scratch directory: `{scratch}`." if agent_id else ""
    if link:
        line += (f"\nWARNING: the scratch directory goes through the symlink `{link}`, so `nonslop scratch rm` "
                 "refuses every path in it and `nonslop clean` keeps every scratch. Make it a real directory.")
    return line.strip()


def mark_finished(config: dict, root: Path, agent_id: str) -> None:
    """SubagentStop: mark the agent's scratch finished, for `nonslop clean --apply` to remove."""
    if not agent_id:
        return
    with contextlib.suppress(OSError):
        scratch = slices.agent_scratch(config, root, agent_id)
        if scratch is not None and scratch.is_dir() and not scratch.is_symlink():
            (scratch / slices.FINISHED).write_text("", encoding="utf-8")


def late_start(config: dict, root: Path, hook_input: dict) -> int:
    """UserPromptSubmit and PostToolUse: give the session the start context once, when SessionStart missed it.

    A cloud session can start before its repository has finished cloning, so SessionStart finds nothing
    wired and adds no rules. The first prompt or tool call after the repository appears adds the same
    context; the session's start record, written then, keeps it to once. Subagents get theirs at
    SubagentStart. A session resumed under a new id (`--fork-session`) gets the context again once.
    """
    session_id = hook_input.get("session_id", "")
    event = hook_input.get("hook_event_name") or "UserPromptSubmit"
    # a linked worktree (its .git is a file) keeps its own scratch: the session's start record is in the
    # main checkout, so a session that moved into a worktree is not one that missed its start
    if (root / ".git").is_file():
        return 0
    # In a cloud session the context SessionStart adds does not reach the model, though the start record
    # is written. So there the start record does not count: whichever of the first prompt or the first
    # tool call comes first prints the context and writes the `.late` marker, and the other stays silent.
    # Printing on both kept a second copy (about 5.5 KB) in every later model call.
    cloud = remote_session()
    try:
        late_marker = session_file(config, root, session_id, ".late")
        if late_marker.exists() if cloud else started_here(config, root, session_id):
            return 0
    except OSError:  # no scratch to record the start in: this runs on every call, so it cannot add them once
        return 0
    notes = "\n".join(config_notes(config, root))
    text = "\n".join(filter(None, (render(config, root, with_state=True, hook_input=hook_input, notes=notes),
                                    prepare_scratch(config, root, ""))))
    # printed before the start is recorded: a run killed in between leaves the next call to print them
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}), flush=True)
    record_session_start(config, root, start_dir(hook_input), session_id)
    if cloud:
        with contextlib.suppress(OSError):
            late_marker.write_text("", encoding="utf-8")
    return 0


def resume(hook_input: dict) -> int:
    """Only the start data of the plain slop check: nothing is printed and no other record changes."""
    session_id = hook_input.get("session_id")
    if not session_id or hook_input.get("agent_id"):  # a subagent carries its parent's session id
        return 0
    git_deadline(GIT_BUDGET_S)
    with contextlib.suppress(ConfigError):  # the other hooks report a broken config
        if loaded := load_checked_config(start_dir(hook_input)):
            record_session_resume(*loaded, start_dir(hook_input), session_id)
    return 0


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    hook_input = {} if mode == "--print" else read_hook_input()
    if mode == "--late" and (not hook_input.get("session_id") or hook_input.get("agent_id")):
        return 0  # before any config read: this runs on every tool call
    if mode == "--resume":
        return resume(hook_input)
    if mode != "--print":
        git_deadline(GIT_BUDGET_S)
    if mode not in ("--print", "--subagent", "--late"):
        put_cli_on_path()
    loaded = load_checked_config(start_dir(hook_input))
    if loaded is None:
        return 0
    config, root = loaded
    # A subagent's hooks carry its parent's session id: its compaction must not touch the parent's files.
    subagent = bool(hook_input.get("agent_id"))
    if (mode == "" and hook_input.get("source") in ("compact", "clear") and hook_input.get("session_id")
            and not subagent):
        # the estimate and the sent marker in context_budget.py count from the last compaction, and a
        # cloud session's first prompt or tool call after it carries the rules again (see late_start)
        with contextlib.suppress(OSError):  # an unwritable scratch dir must not cost the session its rules
            for suffix in (".context", ".late", ".sent"):
                session_file(config, root, hook_input["session_id"], suffix).unlink(missing_ok=True)
    if mode == "--late":
        mark_coordinator(config, root, hook_input)
        return late_start(config, root, hook_input)
    if mode == "--subagent-stop":
        mark_finished(config, root, hook_input.get("agent_id", ""))
        return 0
    if mode == "--subagent":
        agent_id = hook_input.get("agent_id", "")
        scratch = prepare_scratch(config, root, agent_id) if agent_id else ""
        text = render(config, root, with_state=False, extra=section("Your scratch", scratch) if scratch else "")
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": text}}))
    elif mode != "--print" and coordinator_compacted(config, root, hook_input):
        print_compact(config, root)
        record_session_start(config, root, start_dir(hook_input), hook_input.get("session_id", ""))
    else:
        # The rules go out before any git call: a hook killed at its timeout keeps what it printed.
        # no notes for `nonslop rules` (--print): it asks for the rules, and `doctor` says the notes
        rules = render_rules(config, "" if mode == "--print" or subagent else "\n".join(config_notes(config, root)))
        print(rules, flush=True)
        if mode != "--print" and not subagent and (warning := prepare_scratch(config, root, "")):
            print(warning, flush=True)
            rules += "\n" + warning  # for the budget below
        budget = None if mode == "--print" else tail_budget(rules)
        if tail := render_tail(config, root, not subagent, hook_input, budget):
            print(tail, flush=True)
        if mode != "--print" and not subagent:
            record_session_start(config, root, start_dir(hook_input), hook_input.get("session_id", ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
