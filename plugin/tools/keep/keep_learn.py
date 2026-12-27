"""Turns a request into the ledger: one requirement per example, rule and edge case, and a check for each example.

An example the program meets is recorded as it runs today; one it does not meet yet keeps only what the request
states, and is compared with that until the program meets it. When a later request shows another result for the same
call, the check follows the later request and the earlier requirement is marked as replaced.
"""
from pathlib import Path

from keep_marks import is_open, judge
from keep_requests import Example, read_request
from keep_replay import NO_SERVER
from keep_run import record
from keep_store import CALL, KeepError, Store, check_id, digest, first_line, name_step, slug, title, today
from keep_trust import trust_like
from keep_user import note_unvouched, plain, quoted, vouched_file

CHAIN = 20  # steps of earlier examples that are tried as the preparation of a later one


def make_check(steps: list[dict], *, origin: str, proves: list[str], files: dict | None = None,
               shown_files: dict | None = None, timeout: int = 0) -> dict:
    check = {"from": origin, "recorded": today(), "proves": proves, "timeout": timeout, "files": files or {},
             "step": steps, "shown_files": shown_files or {}}
    check = {name: item for name, item in check.items() if item or name in ("step", "from", "recorded")}
    return named(check)


def named(check: dict) -> dict:
    return {**check, "title": title(check), "id": check_id(check)}


# -- the program's answer to a check


def unfit(check: dict, runs: list[dict]) -> tuple[str, list[str]]:
    """Why what the program did cannot be recorded for this check, and the lines that show it; "" when it can."""
    for run in runs:
        for step, seen in zip(check["step"], run["steps"], strict=True):
            name = name_step(step)
            if seen.get("reply") == NO_SERVER:
                return NO_SERVER, []
            if step.get("quiet") and seen.get("raises"):
                return f"`{name}` fails", ["+ " + seen["raises"]]
            if step.get("quiet") and not seen.get("crash") and seen.get("exit") not in ("timeout", 126, 127):
                continue
            if seen.get("exit") == "timeout":
                return f"`{name}` did not end in time", []
            if seen.get("exit") in (126, 127) and "exit" not in step.get("shown", {}):
                return f"`{name}` cannot run here", ["+ " + last_line(seen["err"])]
            if seen.get("crash"):
                said = seen.get("err") or seen.get("raises") or seen.get("reply", "")
                return f"`{name}` crashes", ["+ " + last_line(said)]
            stated = step.get("shown", {})
            if not stated and seen.get("exit"):
                return (f"`{name}` ends with exit code {seen['exit']}; if that is right, add it with "
                        f"--expect-exit {seen['exit']}"), ["+ " + last_line(seen["err"] or seen["out"])]
        found = judge(check, run) if any("shown" in step for step in check["step"]) else []
        if found:
            return "the program gives something else", [line for one in found for line in one["lines"]]
    return "", []


def last_line(text: str) -> str:
    return text.strip().split("\n")[-1]


def keep_only(check: dict, steps: list[dict]) -> tuple[str, list[str]]:
    """Reduces the output of each step to the text that was asked for; why not, and the output, when it is not there."""
    for asked, step in zip(check["step"], steps, strict=True):
        text = asked.get("shown", {}).get("contains")
        if text is None:
            continue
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


def freeze(store: Store, checks: list[dict]) -> dict[str, tuple[str, list[str]]]:
    """Records what the program does for the checks it satisfies. For each other one: why not."""
    if not checks:
        return {}
    outcomes = {}
    for name, one in record(store, checks).items():
        check = next(check for check in checks if check["id"] == name)
        why, lines = (one["why"], []) if one["why"] else unfit(check, one["runs"])
        if not why:
            why, lines = keep_only(check, one["step"])
        if not why:
            kept = {key: item for key, item in check.items() if key not in ("shown_files", "wrote")}
            if check.get("shown_files"):
                kept["exact"] = list(check["shown_files"])
            store.save_check({**kept, "step": one["step"], "wrote": one["wrote"], "recorded": today()})
        outcomes[name] = why, lines
    return outcomes


# -- examples that build on the ones before them


def chained(store: Store, check: dict) -> tuple[dict, list[dict]] | None:
    """The check with the examples that stand before it in its request run first, and the checks of those; None when
    there are none."""
    place = next((one for one in check.get("proves", []) if "#" in one), "")
    request, _, number = place.partition("#")
    if not number:
        return None
    steps = [step for step in check["step"] if not step.get("quiet")]
    before = []
    for other in store.active().values():
        places = [int(one.partition("#")[2]) for one in other.get("proves", []) if one.partition("#")[0] == request]
        if places and min(places) < int(number) and other["id"] != check["id"] and leaves_something(other):
            before.append((min(places), other))
    before.sort(key=lambda pair: pair[0])
    quiet, files = [], {}
    for _, other in before:
        quiet += [{**call(step), "quiet": True} for step in other["step"] if not step.get("quiet")]
        files |= other.get("files", {})
    if not quiet or len(quiet) > CHAIN:
        return None
    longer = named({**check, "step": [*quiet, *steps], "files": {**files, **check.get("files", {})}})
    return (longer, [other for _, other in before]) if longer["id"] != check["id"] else None


def leaves_something(check: dict) -> bool:
    """Whether a later example can depend on this one: it wrote a file, sent data, or is not known to do neither."""
    return bool(check.get("wrote")) or is_open_check(check) or any(
        "python" in step or not step.get("request", "GET").startswith("GET") for step in check["step"])


def call(step: dict) -> dict:
    return {key: step[key] for key in CALL if key in step}


def same_example(store: Store, check: dict) -> dict:
    """The check with the preparation that an earlier request's check of the same call has, if this request does the
    same before it; else the check itself."""
    chain = chained(store, check)
    if check["id"] in store.checks or not chain:
        return check
    before = [call(step) for step in chain[0]["step"]]
    asked = [call(step) for step in check["step"]]
    for old in store.active().values():
        quiet = [step for step in old["step"] if step.get("quiet")]
        rest = iter(before)
        if quiet and [call(step) for step in old["step"] if not step.get("quiet")] == asked and all(
                call(step) in rest for step in quiet):  # in the same order
            prepared = named({**check, "step": [*quiet, *check["step"]], "files": old.get("files", {})})
            trust_like(store, prepared, [check, old])
            return prepared
    return check


def to_ask(store: Store, checks: list[dict]) -> list[dict]:
    """The checks and those that `freeze_all` may put before them, so that one question covers it all."""
    return [*checks, *(other for check in checks if (found := chained(store, check)) for other in found[1])]


def freeze_all(store: Store, checks: list[dict]) -> dict[str, tuple[str, list[str]]]:
    """`freeze`, and once more after the examples before it for each check that does not stand alone."""
    outcomes = freeze(store, checks)
    longer = {}
    for check in checks:
        if outcomes[check["id"]][0] and (found := chained(store, check)):
            chain, borrowed = found
            trust_like(store, chain, [check, *borrowed])
            longer[chain["id"]] = check, chain
    for name, (why, _) in freeze(store, [chain for _, chain in longer.values()]).items():
        if not why:
            store.remove_check(longer[name][0]["id"])
            outcomes.pop(longer[name][0]["id"])
            outcomes[name] = "", []
    return outcomes


# -- requests


def seen_as(check: dict) -> dict:
    """A recorded check as if it had just been replayed, to compare a new example with it."""
    empty = {"run": {"exit": 0, "out": "", "err": ""}, "python": {"out": "", "raises": ""},
             "request": {"status": 200, "type": "", "location": "", "reply": ""}}
    steps = [{**next(blank for kind, blank in empty.items() if kind in step), **step} for step in check["step"]]
    return {"steps": steps, "wrote": check.get("wrote", {}), "files": {}}


def agrees(old: dict, new: dict) -> bool:
    """Whether a recorded check already holds what a new example of the same call states."""
    pairs = list(zip(old["step"], new["step"], strict=True))
    if any("shown" in step for step in old["step"]):
        return all(a.get("shown") == b.get("shown") for a, b in pairs)
    return not judge(new, seen_as(old))


def put(store: Store, check: dict, proof: str, may_change: bool = True) -> tuple[str, str]:
    """Adds the check of a new example. Returns `new`, `known`, `changed`, or `refused` when it is recorded with
    another result that may not change, and the check's id."""
    check = same_example(store, check)
    old = store.checks.get(check["id"])
    if old is None:
        store.save_check(check)
        return "new", check["id"]
    if "retired" in old:
        store.save_check({**check, "changed": old.get("changed", [])})
        return "new", check["id"]
    if agrees(old, check):
        store.save_check({**old, "proves": list(dict.fromkeys([*old.get("proves", []), proof]))})
        return "known", check["id"]
    if not may_change:
        return "refused", check["id"]
    known = store.requirements()
    earlier = [one for one in old.get("proves", []) if known.get(one, {}).get("kind") == "example"]
    for one in earlier:
        mark_requirement(store, one, replaced=proof)
    asked = known[proof]
    gives = " gives " + first_line(asked["shows"]) if asked.get("shows") else ""
    entry = {"when": today(), "because": first_line(asked["text"]) + gives, "request": proof}
    store.save_check({**check, "proves": [*(one for one in old.get("proves", []) if one not in earlier), proof],
                      "changed": [*old.get("changed", []), entry]})
    return "changed", check["id"]


def mark_requirement(store: Store, name: str, **fields: object) -> None:
    request, _, number = name.partition("#")
    for one in store.requests[request]["requirement"]:
        if str(one["id"]) == number:
            one.update(fields)
    store.save_request(store.requests[request])


def request_name(store: Store, source: str) -> str:
    """The record's name for a request: its file's name, with its folder's when another request has that one."""
    path = Path(source)
    name = slug(path.stem) or "request"
    if store.requests.get(name, {"source": source}).get("source") != source:
        name = slug(f"{path.parent.name}-{path.stem}")
    return name


def stated(example: Example) -> dict[str, str]:
    """What the request says the example gives, to read and to quote, and a mark that changes with any part of it."""
    parts = []
    for step in example.step:
        shown = step.get("shown", {})
        parts += [f"{name} {shown[name]}" for name in ("exit", "status", "raises") if name in shown]
        parts += [shown[name] for name in ("out", "reply") if shown.get(name)]
    parts += [f"{name}:\n{text}" for name, text in example.shown_files.items()]
    mark = digest([example.step, example.files, example.shown_files])[:10]
    return {**({"shows": "\n".join(parts)} if parts else {}), "stated": mark}


def learn_text(store: Store, name: str, source: str, text: str, vouched: bool = True) -> dict:
    """Enters a request into the ledger and runs nothing. What is new: the counts, and ids of rules and checks.

    A text that the user does not stand behind (`vouched`) can add behaviours. It changes a recorded one only where
    the user's own messages show the example and its result."""
    found = read_request(text, store.root)
    request = store.requests.get(name) or {"name": name, "source": source, "learned": today(), "requirement": []}
    mine = request["requirement"]
    everywhere = {plain(one["text"]) for one in store.requirements().values() if "replaced" not in one}
    report: dict = {"request": name, "examples": 0, "rules": [], "changed": [], "known": 0, "gone": [],
                    "left_out": found.left_out, "refused": []}
    present = {plain(one.text) for one in found.examples} | {plain(text) for _, text, _ in found.rules}
    new: list[tuple[Example, dict, dict]] = []

    def number() -> int:
        return max((one["id"] for one in mine), default=0) + 1

    store.requests[name] = request
    for example in found.examples:
        old = next((one for one in mine if plain(one["text"]) == plain(example.text)), None)
        if old and old.get("stated") == stated(example)["stated"]:
            report["known"] += 1
            continue
        before = dict(old or {})
        if old:
            old.pop("retired", None)
            old |= stated(example)
        else:
            old = {"id": number(), "kind": "example", "text": example.text, **stated(example)}
            mine.append(old)
        new.append((example, old, before))
    for kind, words, _ in found.rules:
        if plain(words) in everywhere:
            report["known"] += 1
        elif all(plain(one["text"]) != plain(words) for one in mine):
            mine.append({"id": number(), "kind": kind, "text": words})
            report["rules"].append(f"{name}#{mine[-1]['id']}")
    for one in mine:
        if plain(one["text"]) not in present and one["kind"] != "bug" and not {"retired", "replaced"} & one.keys():
            one["retired"] = {"when": today(), "because": f"no longer in {source}"}
            report["gone"].append(f"{name}#{one['id']}")
    if mine:
        store.save_request(request)
    else:
        del store.requests[name]
    doubtful = set() if vouched else set(report["rules"])
    for example, one, before in new:
        proof = f"{name}#{one['id']}"
        check = make_check(example.step, origin="request", proves=[proof], files=example.files,
                           shown_files=example.shown_files)
        shown = vouched or quoted(store, example.text, one.get("shows", ""))
        what, check_name = put(store, check, proof, shown)
        if what == "refused":
            take_back(store, name, one, before)
            report["refused"].append(check_name)
            continue
        report["examples"] += 1
        if what == "changed":
            report["changed"].append(check_name)
        if not shown:
            doubtful.add(proof)
    note_unvouched(store, doubtful, {f"{name}#{one['id']}" for one in mine} if vouched else set())
    return report


def take_back(store: Store, name: str, one: dict, before: dict) -> None:
    """Sets a requirement to what it was before an example that was refused; `before` is empty for a new one."""
    request = store.requests[name]
    if before:
        one.clear()
        one.update(before)
    else:
        request["requirement"].remove(one)
    if request["requirement"]:
        store.save_request(request)
    else:
        store.remove_request(name)


def learn_file(store: Store, path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise KeepError(f"{path} cannot be read: {error}") from error
    vouched = vouched_file(store, path)
    path = path.resolve()
    source = path.relative_to(store.root).as_posix() if path.is_relative_to(store.root) else path.name
    return learn_text(store, request_name(store, source), source, text, vouched)


def is_open_check(check: dict) -> bool:
    """Whether the program did not meet this example of a request when it was last tried."""
    return any("shown" in step or is_open(step) for step in check["step"])


def open_checks(store: Store) -> list[dict]:
    return [check for check in store.active().values() if is_open_check(check)]
