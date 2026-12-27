"""Replays the record and says what changed, once per change, with what the requests say about it."""
import re
import time

from keep_learn import is_open_check, last_line
from keep_marks import changed_words, judge, tokens
from keep_replay import NO_SERVER
from keep_run import run_checks
from keep_store import Store, call_of, digest, first_line
from keep_trust import settings_trusted, untrusted, waiting

NOTHING_RAN, SOME_NOT_RUN = 3, 4  # exit codes
LATE = "not reached in time"
SHOWN = 4  # names of checks with the same change
SHORT = 12  # lines of a list that is cut in the middle of a longer report
FOR_AGENT = "Whether they may run is for the user to decide; say in your report that these were not checked"
TO_TRUST = "To let them run here, type `nonslop keep check --trust` in a terminal of your own: it shows each one and asks"


def stated_mark(check: dict) -> str:
    """Changes with what the check runs or with what its request states."""
    return digest([call_of(check), [step.get("shown") for step in check["step"]], check.get("shown_files")])[:16]


def cannot_run(seen: dict) -> bool:
    return any(step.get("exit") in (126, 127) or step.get("reply") == NO_SERVER for step in seen["steps"])


def replay(store: Store, names: list[str] | None = None, *, budget: float | None = None) -> dict:
    """Runs the checks in force, those that failed or were not reached last time first. The report has no text in it:
    `groups` of changes, `unmet` and `met` examples, `unsteady`, `skipped`, `late`, `build`, `unreadable`."""
    started = time.monotonic()
    active = store.active()
    chosen = {name: active[name] for name in (active if names is None else names)}
    remembered = store.on_branch("last")
    last = store.state(remembered)
    urgent = set(last.get("urgent", ()))
    met = {name: mark for state in [*store.merged("last"), last] for name, mark in state.get("met", {}).items()
           if name in active}
    # an example never met yet comes last: it takes three runs and tells the least
    order = sorted(chosen.values(), key=lambda check: (
        check["id"] not in urgent, is_open_check(check) and check["id"] not in met, check["id"]))
    done = run_checks(store, order, budget=budget) if order else {"results": {}, "build": "", "skipped": {}}
    report: dict = {"total": len(chosen), "passed": 0, "groups": [], "unmet": [], "met": [], "unsteady": [],
                    "sides": {}, "skipped": done["skipped"], "late": [], "build": done["build"],
                    "unreadable": store.broken, "conflicts": store.conflicts}
    changes = []
    for name, check in chosen.items():
        result = done["results"].get(name)
        if result is None:
            if name not in done["skipped"] and not done["build"]:
                report["late"].append(name)
            continue
        if "error" in result:
            changes.append({"id": name, "title": check["title"],
                            "found": [{"where": "check", "lines": ["+ " + result["error"]]}]})
            continue
        found, seen = result["found"], result["seen"]
        other = store.others.get(name)
        if other is not None and call_of(other) == call_of(check):
            side = "ours" if not found else "theirs" if not judge(other, seen) else ""
            if side:
                report["sides"][name] = side
                found = []
        one = {"id": name, "title": check["title"], "found": found}
        if is_open_check(check):
            one["found"] = found = found or failed(check, seen)
            if not found:
                met[name] = stated_mark(check)
                report["met"].append(name)
            elif met.get(name) == stated_mark(check):
                changes.append(one)
            else:
                report["unmet"].append({**one, "cannot_run": cannot_run(seen)})
        elif found:
            changes.append(one)
        else:
            report["passed"] += 1
        if result["unsteady"] and not found:
            report["unsteady"].append({**one, "found": result["unsteady"]})
    report["groups"] = grouped(store, changes)
    report["seconds"] = round(time.monotonic() - started, 2)
    if names is None:
        store.save_state(remembered, {"met": met, "urgent": [*(one["id"] for one in changes), *report["late"]]})
    return report


def failed(check: dict, seen: dict) -> list[dict]:
    """What is wrong with the run of an example whose result its request does not state: it has to end well."""
    for step, now in zip(check["step"], seen["steps"], strict=True):
        if step.get("quiet") or step.get("shown"):
            continue
        if now.get("exit") or now.get("crash") or now.get("status", 0) >= 500:
            said = last_line(now.get("err") or now.get("raises") or now.get("reply") or now.get("out", ""))
            code = f"exit code {now['exit']}: " if now.get("exit") else ""
            return [{"where": "output", "lines": [f"+ {code}{said}"]}]
    return []


def grouped(store: Store, changes: list[dict]) -> list[dict]:
    """The changes by what changed, the ones seen in most checks first, each with a requirement that may ask for it."""
    groups: dict[object, dict] = {}
    for one in changes:
        lines = [line for part in one["found"] for line in part["lines"]]
        crash = crash_line(one["found"])
        mark: object = crash or (frozenset(part["where"].split(" ")[-1] for part in one["found"]), changed_words(lines))
        group = groups.setdefault(mark, {"checks": [], "found": one["found"]})
        shorter = sum(len(part["lines"]) for part in one["found"]) < sum(len(part["lines"]) for part in group["found"])
        if shorter:
            group["found"] = one["found"]
        group["checks"].insert(0 if shorter else len(group["checks"]), {"id": one["id"], "title": one["title"]})
    for group in groups.values():
        proves = {name for one in group["checks"] for name in store.checks[one["id"]].get("proves", [])}
        group["asked_by"] = "" if crash_line(group["found"]) else hint(store, group["found"], proves)
        group["proves"] = sorted(proves)
    return sorted(groups.values(), key=lambda group: -len(group["checks"]))


def crash_line(found: list[dict]) -> str:
    lines = [line for part in found for line in part["lines"]
             if part["where"].endswith("crashes") or re.match(r"\+ (?:raises )?[\w.]*(?:Error|Exception)\b", line)]
    return lines[-1] if lines else ""


def hint(store: Store, found: list[dict], proves: set[str]) -> str:
    """The latest requirement that holds the new words and is not why these checks exist; "" when none does."""
    sides: dict[str, set[str]] = {"+ ": set(), "- ": set()}
    for part in found:
        for line in part["lines"]:
            sides.get(line[:2], set()).update(
                word.lower() for word in tokens(line[2:]) if len(word) > 2 and re.search(r"[^\W\d]", word))
    new = sides["+ "] - sides["- "]
    known = {name.partition("#")[0]: int(name.partition("#")[2]) for name in sorted(proves, key=lambda name: (
        name.partition("#")[0], int(name.partition("#")[2])))}
    best, most = "", 1
    for name, one in store.requirements().items():
        request, _, number = name.partition("#")
        if int(number) <= known.get(request, 0) or {"retired", "replaced"} & one.keys():
            continue  # what was asked along with a behaviour or before it does not ask to change it
        said = set(tokens(f"{one['text']} {one.get('shows', '')}".lower()))
        if len(new & said) >= most:  # the later one of two that fit alike
            best, most = name, len(new & said)
    return best


def held_back(store: Store, report: dict) -> list[str]:
    """The checks that did not run because the user has not let them."""
    return sorted(report["skipped"].keys() & untrusted(store, store.active().values()))


def not_run(store: Store, report: dict) -> tuple[int, str]:
    """How many of the checks did not run, and one line about them. After a failed build it is all of them."""
    held = len(held_back(store, report))
    cannot = len(report["skipped"]) - held + sum(one["cannot_run"] for one in report["unmet"])
    late = len(report["late"])
    number = report["total"] if report["build"] else held + cannot + late
    parts = [text for some, text in (
        (held, f"{held} may not run without a sandbox or your yes, for which you type `nonslop keep check --trust` in "
               "a terminal of your own"),
        (late, f"{late} {LATE}, first in line next time"),
        (cannot, f"{cannot} cannot run on this machine")) if some]
    return number, f"{number} of {count(report['total'], 'check')} not run: {'; '.join(parts)}" if parts else ""


def exit_code(report: dict, number: int, *, bad: bool) -> int:
    """1 for a finding, else 0 only when everything ran; `number` is how many checks did not."""
    if bad:
        return 1
    return NOTHING_RAN if number == report["total"] else SOME_NOT_RUN if number else 0


# -- as text


def bullet_lines(found: list[dict], indent: str) -> list[str]:
    lines = []
    for part in found:
        lines.append(f"{indent}{part['where']}")
        lines += [f"{indent}  {line}" for line in part["lines"]]
    return lines


def requirement_line(store: Store, name: str) -> str:
    one = store.requirements().get(name)
    if one is None:
        return name
    shows = f" gives {first_line(one['shows'])!r}" if one.get("shows") else ""
    text = first_line(one["text"])
    return f"{name} `{text}`{shows}" if one["kind"] == "example" else f'{name} "{text}"'


def group_text(store: Store, number: int, group: dict) -> list[str]:
    first, *rest = group["checks"]
    lines = [f"{number}. {first['title']}"]
    if rest:
        more = f" and {len(rest) - SHOWN} more" if len(rest) > SHOWN else ""
        lines.append(f"   the same change in: {'; '.join(one['title'] for one in rest[:SHOWN])}{more}")
    lines += bullet_lines(group["found"], "   ")
    if group["proves"]:
        lines.append(f"   recorded for {requirement_line(store, group['proves'][0])}")
    if group["asked_by"]:
        lines.append(f"   this may ask for it: {requirement_line(store, group['asked_by'])}")
    lines.append(f"   ids: {' '.join(one['id'] for one in group['checks'])}")
    return lines


def count(number: int, thing: str) -> str:
    return f"{number} {thing}" if number == 1 else f"{number} {thing}s"


WHAT_NOW = """Lines with - are recorded, lines with + are what the program does now. For each one decide which it is:
  a break     nothing asked for it: fix the program, then run `nonslop keep check`
  wanted      nonslop keep accept {ids} --because "the words of the request that ask for it"
  not needed  nonslop keep retire {ids} --because "why this behaviour can go"
"""


def problems(store: Store, report: dict) -> str:
    """What broke, "" when nothing did."""
    lines: list[str] = []
    if report["build"]:
        lines += ["The project does not build, so none of its recorded behaviour works:",
                  *("  " + line for line in report["build"].split("\n")), ""]
    if report["groups"]:
        checks = sum(len(group["checks"]) for group in report["groups"])
        ways = len(report["groups"])
        lines += [f"{count(checks, 'recorded behaviour')} changed{f', in {ways} ways' if 1 < ways else ''}.", ""]
        for number, group in enumerate(report["groups"], 1):
            lines += [*group_text(store, number, group), ""]
        names = " ".join(one["id"] for group in report["groups"] for one in group["checks"])
        # one change in a few checks: the lines can be copied as they are
        lines.append(WHAT_NOW.format(ids=names if ways == 1 and checks <= SHOWN else "IDS"))
    if report["unreadable"]:
        lines += [*report["unreadable"], ""]
    return "\n".join(lines)


def unmet_text(report: dict) -> str:
    """The examples of requests that the program does not meet, "" when there are none."""
    unmet = [one for one in report["unmet"] if not one["cannot_run"]]
    if not unmet:
        return ""
    lines = [f"{count(len(unmet), 'example')} of the requests not met yet (- is what the request says):"]
    for one in unmet:
        lines += [f"  {one['title']}  ({one['id']})", *bullet_lines(one["found"], "    ")]
    return "\n".join(lines) + "\n"


def missing_lines(store: Store, missing: dict[str, dict]) -> list[str]:
    if not missing:
        return []
    lines = [f"{count(len(missing), 'requirement')} without a check:",
             *(f"  {requirement_line(store, name)}" for name in list(missing)[:SHORT])]
    if len(missing) > SHORT:
        lines.append(f"  and {len(missing) - SHORT} more: nonslop keep list --open")
    return [*lines, f"Tie a check to one with `nonslop keep add --proves {next(iter(missing))} -- COMMAND`; one that no "
            "run can show: `nonslop keep retire ID --because WHY`"]


def not_run_lines(store: Store, report: dict, *, agent: bool) -> list[str]:
    """What did not run and why, in full, for the user or for an agent."""
    lines = []
    cannot: dict[str, list[str]] = {}
    for one in report["unmet"]:
        if one["cannot_run"]:
            cannot.setdefault(one["found"][0]["lines"][-1].removeprefix("+ "), []).append(one["title"])
    lines += [f"cannot run here: {'; '.join(titles)}: {why}" for why, titles in cannot.items()]
    reasons: dict[str, list[str]] = {}
    for name, why in report["skipped"].items():
        reasons.setdefault(why, []).append(name)
    for why, names in reasons.items():
        lines.append(f"not run: {count(len(names), 'check')}: {why}")
        if held := [name for name in names if name in held_back(store, report)]:
            settings = "" if settings_trusted(store) else "the settings in .nonslop/keep/keep.toml and "
            lines.append(f"  {settings}what {count(len(held), 'check')} would run was never let in on this machine: "
                         f"{waiting([store.checks[name] for name in held])}. {FOR_AGENT if agent else TO_TRUST}")
    if report["late"]:
        lines.append(f"{LATE}: {count(len(report['late']), 'check')}, first in line next time")
    return lines


def notes(report: dict) -> list[str]:
    """One line for each thing that is no break but worth knowing."""
    lines = []
    if report["met"]:
        lines.append(f"{count(len(report['met']), 'example')} now met: `nonslop keep learn` records the full output")
    for one in report["unsteady"]:
        lines.append(f"unsteady, passed on another run: {one['title']} (`nonslop keep accept {one['id']} --unsteady` "
                     "masks what changes)")
    if report["conflicts"]:
        settled = (f"; `nonslop keep accept {' '.join(report['sides'])}` keeps the side that the program follows"
                   if report["sides"] else "")
        lines.append(f"merge conflict in {', '.join(report['conflicts'])}{settled}")
    return lines
