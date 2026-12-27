#!/usr/bin/env python3
"""Claude Code hook entries of `nonslop keep`; hooks.json beside this file holds the lines that wire them.

    keep_hook.py prompt   UserPromptSubmit: remembers the user's words, which a wanted change has to quote
    keep_hook.py stop     Stop, SubagentStop and a builder's SubagentHandback: replays the record

`stop` says nothing when nothing broke. When something did, it sends the agent back with what changed, and lets it end
after that, telling the user instead. It only acts in a project with a record and writes nothing into the project.
Exit 2 sends the agent back; a failure of the hook itself lets the agent stop and is told in one line.
"""
import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
from nonslop_config import TOO_OLD  # noqa: E402

if TOO_OLD and __name__ == "__main__":  # exit 0 lets the session stop
    print(json.dumps({"systemMessage": f"{TOO_OLD}, so the recorded behaviour was not checked."}))
    sys.exit(0)

from nonslop_config import (BUILDER, git_deadline, handback_report, last_handback, read_hook_input,  # noqa: E402
                            start_dir, tree_state)

sys.path.insert(0, str(PLUGIN_ROOT / "tools" / "keep"))
from keep_check import count, missing_lines, not_run, notes, problems, replay, stated_mark, unmet_text  # noqa: E402
from keep_learn import learn_text  # noqa: E402
from keep_marks import visible  # noqa: E402
from keep_replay import snapshot  # noqa: E402
from keep_run import LINKED, ignored, the_sandbox  # noqa: E402
from keep_store import KEEP, KeepError, Local, Store, digest, find_root, git, slug, title  # noqa: E402
from keep_trust import lines_of, settings_trusted  # noqa: E402
from keep_user import tell  # noqa: E402

BUDGET_S = 20  # for the replay; `budget` in the settings changes it, up to what hooks.json allows the hook
LONGEST_S = 90
SENT_BACK = 2  # times per turn for the same broken behaviours, when the agent changed something in between
SENT_BACK_IN_ALL = 6  # times per turn whatever broke, for a program whose failures move about
PROMPTS = 20
PROMPT_SIZE = 100_000
KEPT_S = 14 * 24 * 3600  # how long the state of a session stays
NO_BUILD = "the project still does not build, so none of its recorded behaviour was checked"
NO_RECORD = "nothing was checked, as the record cannot be used"
GOOD = 20  # states of the project in which everything ran and nothing was broken
ASKED = ("unmet:", "open:")  # what a request asks for and was never there is told once
MADE_BY_MACHINE = re.compile(r"\s*<(?:task-notification|system-reminder|local-command|command-name|wake\b)")
FAILURES = (AttributeError, KeepError, LookupError, OSError, RuntimeError, TypeError, ValueError,
            subprocess.SubprocessError)


def project(folder: Path) -> Path | None:
    """The project around `folder` when it has a record."""
    root = find_root(folder)
    return root if (root / KEEP).is_dir() else None


def session_state(hook_input: dict, root: Path) -> str:
    return "session-" + digest([hook_input.get("session_id", ""), str(root)])[:16]


def tree_of(root: Path) -> str:
    """Changes whenever the project does. Where git has nothing to compare with, by the sizes and times of the files."""
    if git(["rev-parse", "--verify", "-q", "HEAD"], root) and not ignored(root):
        return tree_state(root)
    return digest(sorted(snapshot(root, (*LINKED, ".claude")).items()))


def shown(text: str) -> str:
    return "\n".join(map(visible, text.split("\n")))


# -- when the user writes


def on_prompt(hook_input: dict) -> int:
    root = project(start_dir(hook_input))
    text = hook_input.get("prompt")
    if root is None or not isinstance(text, str):
        return 0
    store = Store(root)
    lines = []
    name = session_state(hook_input, root)
    state = store.state(name)
    of_user = bool(text.strip()) and not MADE_BY_MACHINE.match(text)
    if state and not of_user:
        return 0
    if of_user:
        said = store.state("prompts").get("said", [])
        again = any(one["text"] == text[:PROMPT_SIZE] for one in said)
        store.save_state("prompts", {"said": [*said, {"text": text[:PROMPT_SIZE], "when": time.time()}][-PROMPTS:]})
        if store.settings.get("learn_prompts") and settings_trusted(store) and not again:
            lines = entered(store, text)
    # taken after the request was entered, which is no change the agent made
    tree = tree_of(root)
    if not state:
        forget_old(store)
        behaviours = count(len(store.active()), "behaviour")
        lines.insert(0, f"This project keeps a record of what it already does right ({KEEP}, {behaviours}). "
                        "`nonslop keep check` replays it and shows only what changed.")
        state = {"start": tree}  # never moved: a turn that was broken off may have left something broken
    if tree != state.get("judged"):  # changed between the turns, perhaps repaired: a break from here on is a new one
        state |= {"let_go": {}, "told_at": ""}
    if state.get("branch") != (branch := store.on_branch("")):
        state |= {"files": store.files(), "branch": branch}
    store.save_state(name, {**state, "began": tree, "sent": [], "broken": []})
    if lines:
        print(shown("\n".join(lines)))
    return 0


def entered(store: Store, text: str) -> list[str]:
    """Enters the message into the ledger, and says what it holds."""
    number = max((int(found[1]) for one in store.requests if (found := re.match(r"message-(\d+)", one))), default=0) + 1
    # with some of its words, so that two branches do not both make a `message-7`
    name = "-".join([f"message-{number}", *slug(text[:200]).split("-")[:3]]).rstrip("-")
    report = learn_text(store, name, "your message", text)
    if not report["examples"] and not report["rules"]:
        return []
    line = (f"Your message was entered into the record as `{name}`: {count(report['examples'], 'example')}, "
            f"{count(len(report['rules']), 'rule')}.")
    if report["changed"]:
        line += f" It changes {count(len(report['changed']), 'recorded behaviour')}: " + "; ".join(
            title(store.checks[one]) for one in report["changed"][:4]) + "."
    tell(store, f"the text of your message is now in {KEEP}/requests/{name}.toml, which is committed with the project "
                "(setting `learn_prompts`)")
    return [line]


def forget_old(store: Store) -> None:
    for path in store.local().glob("session-*.json"):
        if path.stat().st_mtime < time.time() - KEPT_S:
            path.unlink(missing_ok=True)


# -- when the agent stops


def judged_folder(hook_input: dict) -> Path | None:
    """Where the agent that is stopping worked; None when there is nothing to judge or nobody left to tell."""
    report = handback_report(hook_input)
    if hook_input.get("hook_event_name") == "PreToolUse" and (report is None or hook_input.get("agent_type") != BUILDER):
        return None
    message = str(report if report is not None else hook_input.get("last_assistant_message") or "")
    if message.lstrip().startswith("BLOCKED"):
        return None
    cwd = start_dir(hook_input)
    agent = hook_input.get("agent_id", "")
    if not agent:
        return cwd
    if report is None and last_handback(hook_input):  # judged when it was sent, and the report is out
        return None
    from done_check import handback_tree  # only a subagent pays for this large module
    return handback_tree(cwd, message, agent, hook_input.get("session_id", ""))[0]


def on_stop(hook_input: dict) -> int:
    folder = judged_folder(hook_input)
    root = project(folder) if folder else None
    if root is None:
        return 0
    git_deadline(15)
    tree = tree_of(root)
    local = Local(root)  # readable when the record is not
    name = session_state(hook_input, root)
    state = local.state(name)
    once = []
    if state.get("branch") == local.on_branch("") and (edited := local.by_hand(state["files"])):
        once.append("changed without a keep command, by hand or by a merge: " + ", ".join(edited))
        state["files"] = local.files()
        local.save_state(name, state)
    now = digest([tree, local.files(), sorted(lines_of(local)), bool(the_sandbox())])
    good = local.state("good").get("states", [])
    if now in good:
        if state.get("told_at"):  # what was broken works again, so breaking it once more is a new break
            local.save_state(name, {**state, "let_go": {}, "told_at": "", "sent": []})
        return finish(local, once)
    if now == state.get("told_at") and (tree == state.get("began") or not state["late"]):  # nothing to learn from
        return finish(local, once + state["always"])                                       # another replay
    unchanged = tree in (state.get("start"), state.get("began"))
    let_go = state.get("let_go", {})
    try:
        seen = look(Store(root), let_go, new_examples=not unchanged)
    except KeepError as error:
        seen = Look(f"The record of what this project does cannot be used: {error}\n", {"settings": str(error)})
        if let_go.get("settings") == str(error):
            seen = Look(always=[f"{NO_RECORD}: {error}"], let_go=let_go)
    state |= {"judged": tree, "let_go": seen.let_go}
    sent, before, broken = state.get("sent", []), state.get("broken", []), seen.broken
    if broken and tree != state.get("start") and tree not in sent and (
            before.count(sorted(broken)) < SENT_BACK and len(sent) < SENT_BACK_IN_ALL):
        # saved first: an agent sent back by a hook that cannot remember it would never get to stop
        local.save_state(name, {**state, "sent": [*sent, tree], "broken": [*before, sorted(broken)]})
        print(shown(f"nonslop keep: {seen.text}"), file=sys.stderr)
        return 2
    once += [line for line in seen.once if line not in state.get("said", [])]
    state |= {"said": [*state.get("said", []), *once][-50:], "let_go": {**seen.let_go, **broken}}
    always = list(seen.always)
    if still := [mark for mark in state["let_go"] if mark not in ("build", "settings") and not mark.startswith(ASKED)]:
        always.insert(0, f"{count(len(still), 'recorded behaviour')} changed and not repaired or accepted; `nonslop "
                         "keep check` shows them")
    if broken.keys() & {"build", "settings"}:
        always.append(NO_BUILD if "build" in broken else f"{NO_RECORD}: {broken['settings']}")
    if not always:  # the only way for a state to become one that is not looked at again
        local.save_state("good", {"states": [*good, now][-GOOD:]})
    local.save_state(name, {**state, "told_at": now, "always": always, "late": seen.late})
    return finish(local, once + always)


@dataclass
class Look:
    text: str = ""  # to send the agent back with
    broken: dict[str, str] = field(default_factory=dict)  # a mark for each thing in `text`
    once: list[str] = field(default_factory=list)  # lines for the user
    always: list[str] = field(default_factory=list)  # the ones to repeat at every stop, as silence means that all is well
    let_go: dict[str, str] = field(default_factory=dict)
    late: bool = False


def look(store: Store, let_go: dict[str, str], *, new_examples: bool) -> Look:
    """Replays the record. The agent was let go with `let_go` before in this session, so that is left out of the text as
    long as it stays the same. Once it works again it is forgotten, and breaking it a second time is a new break.
    `new_examples` says whether an example that was never met is worth sending the agent back for."""
    if not store.checks and not store.requests and not store.broken:
        return Look()
    report = replay(store, budget=min(store.settings.get("budget", BUDGET_S), LONGEST_S))
    always = [line for line in [not_run(store, report)[1]] if line]
    now = {one["id"]: lost(group["found"]) for group in report["groups"] for one in group["checks"]}
    now |= dict.fromkeys(report["unreadable"], "unreadable")
    if report["build"]:  # times and sizes in what it says can differ on every run
        now["build"] = digest(re.sub(r"\d+", "", report["build"]))[:16]
    unknown = store.checks.keys() if report["build"] else {*report["late"], *report["skipped"]}
    let_go = {name: mark for name, mark in let_go.items() if now.get(name) == mark or name in unknown}
    marks = {}
    groups = []
    for group in report["groups"]:
        new = {one["id"]: now[one["id"]] for one in group["checks"]}
        if any(let_go.get(name) != mark for name, mark in new.items()):
            groups.append(group)
            marks |= new
    report["groups"] = groups
    if "build" in let_go:
        report["build"] = ""
        always.append(NO_BUILD)
    elif report["build"]:
        marks["build"] = now["build"]
    report["unreadable"] = [text for text in report["unreadable"] if text not in let_go]
    marks |= dict.fromkeys(report["unreadable"], "unreadable")
    text = problems(store, report)
    if groups:
        text += ("If only the user can decide, ask them and end your turn: this does not stop you again until you change "
                 "something.\n")
    ledger = store.on_branch("told")
    known = {name: mark for state in [*store.merged("told"), store.state(ledger)] for name, mark in state.items()}
    fresh = {f"unmet:{one['id']}": stated_mark(store.checks[one["id"]])
             for one in report["unmet"] if new_examples and not one["cannot_run"]}
    fresh = {name: mark for name, mark in fresh.items() if known.get(name) != mark}
    report["unmet"] = [one for one in report["unmet"] if one["cannot_run"] or f"unmet:{one['id']}" in fresh]
    if unmet := unmet_text(report):
        text += f"{unmet}Meet them, or say in your report why not. This is said once.\n"
    if store.settings.get("ask_for_checks") and new_examples:
        missing = {name: one for name, one in store.unproven().items() if f"open:{name}" not in known}
        if missing:
            text += "\n".join(missing_lines(store, missing)) + "\nThis is said once.\n"
            fresh |= dict.fromkeys((f"open:{name}" for name in missing), "told")
    if fresh:
        store.save_state(ledger, {**known, **fresh})
    return Look(text, marks | fresh, notes({**report, "met": []}), always, let_go, bool(report["late"]))


def lost(found: list[dict]) -> str:
    """A mark for what is recorded and no longer so. What is there instead can hold an id or a time that is new
    on every run."""
    return digest([[part["where"], [line for line in part["lines"] if line.startswith("-")]] for part in found])[:16]


def finish(local: Local, lines: list[str]) -> int:
    """Lets the agent stop, and shows the user `lines` and what the agent took out of the record."""
    lines = local.state("tell").get("lines", []) + lines
    if lines:
        print(json.dumps({"systemMessage": shown("nonslop keep: " + "\n".join(lines))}))
        local.save_state("tell", {})
    return 0


def main(argv: list[str]) -> int:
    entries = {"prompt": on_prompt, "stop": on_stop}
    if len(argv) != 1 or argv[0] not in entries:
        print(f"usage: keep_hook.py {'|'.join(entries)}", file=sys.stderr)
        return 1
    try:
        return entries[argv[0]](read_hook_input())
    except FAILURES as error:
        why = " ".join(f"{type(error).__name__}: {error}".split())
        print(json.dumps({"systemMessage": f"nonslop keep: the recorded behaviour was not checked: {why}"}))
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
