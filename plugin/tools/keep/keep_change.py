"""Adds single behaviours to the record, and changes it: a wanted difference is accepted, a wrong or dropped behaviour
is retired. Nothing is deleted: the file says when, why and by which words of a request."""
import json
import os
import re

from keep_learn import last_line, make_check, mark_requirement, plain, unfit
from keep_marks import is_open, judge
from keep_run import record, run_checks
from keep_store import KeepError, Store, call_of, digest, git, name_step, slug, today

STATED = ("exit", "out", "status", "reply", "raises", "contains")
ITEM = {"run": str, "request": str, "python": str, "stdin": str, "headers": dict, "body": str, "exit": int, "out": str,
        "status": int, "reply": str, "raises": str, "contains": str, "exit_only": bool, "quiet": bool}
CHECK = {"step": list, "files": dict, "shown_files": dict, "proves": list, "bug": str, "before": str, "timeout": int}
QUOTE = 3  # words an agent has to quote at least: fewer are found in any text


# -- adding


def checked_item(item: object) -> dict:
    """One entry of a batch, its steps under `step`. Raises KeepError on anything it does not know."""
    if not isinstance(item, dict):
        raise KeepError(f"each check is an object, not {json.dumps(item)[:60]}")
    steps = item.get("step") or [{name: part for name, part in item.items() if name in ITEM}]
    rest = {name: part for name, part in item.items() if name not in ITEM or item.get("step")}
    for given, known in ((rest, CHECK), *((step, ITEM) for step in steps)):
        for name, part in given.items() if isinstance(given, dict) else [("step", given)]:
            if name not in known or type(part) is not known[name]:
                raise KeepError(f"`{name}` is not known here or has the wrong type. Per check: {', '.join(CHECK)}; per "
                                f"step: {', '.join(ITEM)}")
    if any(len({"run", "request", "python"} & step.keys()) != 1 for step in steps):
        raise KeepError("each step needs one of run, request and python")
    for step in steps:
        if "request" in step and not re.fullmatch(r"[A-Z]+ /\S*", step["request"]):
            raise KeepError(f"a request is a method and a path, such as `GET /tasks`, not {step['request']!r}")
    return {**rest, "step": steps}


def item_check(store: Store, item: dict) -> tuple[dict, dict[int, str]]:
    """The check that `item` describes, and the text each step's output has to contain."""
    known = store.requirements()
    for name in item.get("proves", []):
        if name not in known:
            raise KeepError(f"no requirement is called {name}; `nonslop keep list` shows them")
    steps, contains = [], {}
    for number, step in enumerate(item["step"]):
        shown = {name: step[name] for name in STATED if name in step and name != "contains"}
        if "contains" in step:
            contains[number] = step["contains"]
        kept = {name: part for name, part in step.items() if name not in STATED}
        if re.search(r"\s(?:--help|-h|help)$", step.get("run", "")):  # its text changes with every added option
            kept["exit_only"] = True
        steps.append(kept | ({"shown": shown} if shown else {}))
    origin = "bug" if item.get("bug") else "request" if item.get("proves") else "observed"
    return make_check(steps, origin=origin, proves=[*item.get("proves", [])], files=item.get("files"),
                      shown_files=item.get("shown_files"), timeout=item.get("timeout", 0)), contains


def keep_only(steps: list[dict], contains: dict[int, str]) -> tuple[str, list[str]]:
    """Reduces the output of each step to the text that was asked for; why not, and the output, when it is not there."""
    for number, text in contains.items():
        step = steps[number]
        fields = ("reply",) if "request" in step else ("out", "err")
        field = next((name for name in fields if text in step.get(name, "")), None)
        if field is None:
            said = "\n".join(step[name] for name in fields if step.get(name))
            return f"its output does not contain {text!r}", ["+ " + line for line in said.split("\n")[:12]]
        for name in fields:
            step.pop(name, None)
            if name != field:
                step[name] = "<<any file>>"
        step[field] = f"<<any file>>{text}<<any file>>"
    return "", []


def add_item(store: Store, item: dict) -> dict:
    """Runs what `item` describes and records it when the program does what the item states. The outcome holds `id`
    and `note`, or `why` and `lines` when it was not recorded."""
    item = checked_item(item)
    check, contains = item_check(store, item)
    store.trust([digest(call_of(check))])
    one = record(store, [check])[check["id"]]
    why, lines = (one["why"], []) if one["why"] else unfit(check, one["runs"])
    if not why:
        why, lines = keep_only(one["step"], contains)
    for step in one["step"]:
        if step.get("quiet") and step.get("exit"):
            why = f"the step before it, `{name_step(step)}`, ends with exit code {step['exit']}"
    old = store.checks.get(check["id"], {})
    in_force = bool(old) and "retired" not in old
    if not why and in_force and (found := settled_otherwise(old, one["runs"])):
        why = (f"it is recorded with another result. If the change is wanted: nonslop keep accept {check['id']} "
               '--because "the words of the request that ask for it"')
        lines = [line for part in found for line in part["lines"]]
    if why:
        return {"why": why, "lines": lines, "check": check}
    proves = list(dict.fromkeys([*old.get("proves", []), *check.get("proves", [])]))
    check = {**{name: part for name, part in check.items() if name != "shown_files"}, "step": one["step"],
             "wrote": one["wrote"], "proves": proves, "changed": old.get("changed", [])}
    note = ""
    if item.get("bug"):
        note = shows_bug(store, check, item.get("before", ""))
        check["proves"].append(note_bug(store, item["bug"]))
    if in_force and old["step"] != check["step"] and not any(is_open(step) or "shown" in step for step in old["step"]):
        tell_user(store, f"`{old['title']}`: recorded anew, with other parts of its result compared than before")
    store.save_check(check)
    return {"id": check["id"], "check": check, "again": bool(old), "note": note}


def settled_otherwise(old: dict, runs: list[dict]) -> list[dict]:
    """How the runs differ from what is recorded, [] when one of them does not: recording a call a second time is no
    way to change what is expected of it."""
    found = [judge(old, run) for run in runs]
    return found[0] if found and all(found) else []


def shows_bug(store: Store, check: dict, before: str) -> str:
    """Replays the check on the code before the fix. "" when it differs there, as it has to, else a note; an error when
    the caller named the version."""
    revision = before or ("HEAD" if git(["status", "--porcelain", "--untracked-files=no"], store.root) else "HEAD~1")
    try:
        done = run_checks(store, [check], revision=revision)
    except KeepError:
        if before:
            raise
        return "no earlier version was there to show that the check fails without the fix"
    result = done["results"].get(check["id"])
    if done["build"] or result is None or result.get("found"):
        return ""
    text = f"{revision} already does the same, so this check does not show the bug"
    if before:
        raise KeepError(text)
    return text + "; name the version before the fix with --before"


def note_bug(store: Store, title: str) -> str:
    name = f"bug-{slug(title)}"
    if name not in store.requests:
        store.save_request({"name": name, "source": "", "learned": today(),
                            "requirement": [{"id": 1, "kind": "bug", "text": title}]})
    return f"{name}#1"


# -- the words that ask for a change


def inside_agent() -> bool:
    return bool(os.environ.get("CLAUDECODE"))


def asked(store: Store, words: str, but: list[str]) -> str:
    """Where a request says `words`: a requirement's id, a file or "your messages", "" when there is no request at all.
    Raises KeepError when none says them, or when they belong to a requirement in `but`, which the check stands for."""
    quote = plain(words)
    known = store.requirements()
    prompts = store.state("prompts").get("said", [])
    if len(quote.split()) >= QUOTE:
        says = [name for name, one in known.items() if quote in plain(f"{one['text']} {one.get('shows', '')}")]
        for name in says:
            if name in but:
                raise KeepError(f"{words!r} is {name}, which asks for the recorded behaviour. Quote what asks for the new "
                                "one; if nothing does, the difference is a break: fix the code, or ask the user")
        if says:
            return says[-1]
    for said in prompts:
        if quote == plain(said["text"]) or len(quote.split()) >= QUOTE and quote in plain(said["text"]):
            return "your messages"
    if len(quote.split()) >= QUOTE:
        for request in store.requests.values():
            path = store.root / request.get("source", "")
            if path.is_file() and quote in plain(path.read_text(encoding="utf-8", errors="replace")):
                return request["source"]
    if not prompts and not known:
        return ""
    raise KeepError(f"no request says {words!r}. Quote at least {QUOTE} words in a row that ask for this change, from the "
                    "user's messages or a learned request. If nothing asks for it, the difference is a break: fix the "
                    "code, or ask the user")


def reason(store: Store, check: dict, because: str, old_was_wrong: str) -> dict:
    """The entry that a change leaves in the record. A person's word is taken; an agent has to quote one."""
    if old_was_wrong:
        if inside_agent() and check["from"] != "observed":
            raise KeepError(f"{check['id']} comes from a {check['from']}, so its behaviour was asked for. Quote the words "
                            "that change it with --because, or ask the user")
        return {"when": today(), "because": f"the old behaviour was wrong: {old_was_wrong}"}
    entry = {"when": today(), "because": because}
    where = asked(store, because, check.get("proves", [])) if inside_agent() else ""
    return entry | ({"request": where} if where else {})


# -- changing


def tell_user(store: Store, line: str) -> None:
    """Leaves a line for the user, which the stop hook shows once: an agent took something out of the record."""
    if inside_agent():
        lines = store.state("tell").get("lines", [])
        store.save_state("tell", {"lines": [*lines, line][-20:]})


def accept(store: Store, names: list[str], because: str = "", *, old_was_wrong: str = "",
           unsteady: bool = False) -> list[dict]:
    """Records what the checks' calls give now as what is wanted. One outcome per check, `why` when it was not done.

    A check whose file holds a merge conflict needs no reason when the program does what one of its sides says.
    """
    entries, other_sides = {}, {}
    for name in names:
        check = store.checks[name]
        if name in store.others and not old_was_wrong and not because:
            other_sides[name] = store.others[name]
        elif unsteady:
            entries[name] = {"when": today(), "because": "it changes from run to run"}
        elif because or old_was_wrong:
            entries[name] = reason(store, check, because, old_was_wrong)
        else:
            raise KeepError(f"say why {name} may change, with --because")
    outcomes = []
    for name, one in record(store, [store.checks[name] for name in names], times=10 if unsteady else 5).items():
        check = store.checks[name]
        why = one["why"] or crashed(check, one["runs"])
        if name in other_sides:
            other = other_sides[name]
            if not why and all(any(judge(side, run) for run in one["runs"]) for side in (check, other)):
                why = "the program does what neither side of the merge says; give the reason with --because"
            if not why:
                store.save_check({**check, "step": one["step"], "wrote": one["wrote"], "recorded": today(),
                                  **{key: joined(check, other, key) for key in ("proves", "changed")}})
            outcomes.append({"id": name, "why": why})
            continue
        if not why and unsteady and all(judge(check, run) for run in one["runs"]):
            why = "none of 10 runs gave what is recorded, so this is a change and not chance"
        open_yet = any(is_open(step) or "shown" in step for step in check["step"])
        if not why and not unsteady and not open_yet and not any(judge(check, run) for run in one["runs"]):
            why = "it already gives what is recorded"
        if why:
            outcomes.append({"id": name, "why": why})
            continue
        kept = {key: part for key, part in check.items() if key not in ("wrote", "shown_files", "retired")}
        store.save_check({**kept, "step": one["step"], "wrote": one["wrote"], "recorded": today(),
                          "changed": [*check.get("changed", []), entries[name]]})
        if old_was_wrong:
            tell_user(store, f"`{check['title']}`: recorded anew, because the old behaviour was wrong: {old_was_wrong}")
        outcomes.append({"id": name, "why": ""})
    return outcomes


def joined(ours: dict, theirs: dict, key: str) -> list:
    mine = ours.get(key, [])
    return [*mine, *(one for one in theirs.get(key, []) if one not in mine)]


def crashed(check: dict, runs: list[dict]) -> str:
    """Why no result of the program can be wanted: it crashes, hangs or cannot start."""
    for run in runs:
        for step, seen in zip(check["step"], run["steps"], strict=True):
            if seen.get("exit") == "timeout":
                return f"`{name_step(step)}` did not end in time"
            if seen.get("crash") or seen.get("exit") == 127:
                said = last_line(seen.get("err") or seen.get("raises") or seen.get("reply", ""))
                return f"`{name_step(step)}` crashes: {said}"
    return ""


def retire(store: Store, name: str, because: str) -> str:
    """Takes a check or a requirement out of force. Returns its title."""
    entry = {"when": today(), "because": because}
    known = store.requirements()
    if name in store.checks:
        check = store.checks[name]
        if "retired" in check:
            raise KeepError(f"{name} is already retired: {check['retired']['because']}")
        if check["from"] != "observed":  # somebody asked for it, so an agent has to show who no longer does
            entry = reason(store, check, because, "")
        store.save_check({**check, "retired": entry})
        for one in check.get("proves", []):
            if known.get(one, {}).get("kind") in ("example", "bug"):
                mark_requirement(store, one, retired=entry)
        text = check["title"]
    else:
        mark_requirement(store, name, retired=entry)
        text = known[name]["text"]
    tell_user(store, f"`{text}`: retired, because {because}")
    return text
