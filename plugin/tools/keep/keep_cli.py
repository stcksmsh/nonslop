"""`nonslop keep`: records what the program does right, and says what changed when it is run again."""
import argparse
import json
import re
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import keep_sources  # noqa: E402
from keep_change import accept, add_item, checked_item, item_check, retire  # noqa: E402
from keep_check import (FOR_AGENT, NOTHING_RAN, SHORT, SOME_NOT_RUN, TO_TRUST, count, exit_code,  # noqa: E402
                        missing_lines, not_run, not_run_lines, notes, problems, replay, requirement_line, unmet_text)
from keep_learn import freeze_all, is_open_check, learn_file, learn_text, open_checks, to_ask  # noqa: E402
from keep_marks import visible  # noqa: E402
from keep_run import allow  # noqa: E402
from keep_store import KEEP, KeepError, Store, dump, find_root, slug  # noqa: E402
from keep_trust import ask_user, by_hand, change_settings, untrusted, waiting  # noqa: E402
from keep_user import inside_agent, messages, tell_user  # noqa: E402

SPECS = r"(?:readme|spec\w*|requirements?|prd|usage|task|request)\.(?:md|markdown|rst|txt)"
NOT_SPECS = {"requirements.txt"}

ABOUT = """Remembers what the program does right, and says so when it no longer does.

  nonslop keep learn README.md     record the examples of a request, and list its rules
  nonslop keep add -- COMMAND      record what one command does now
  nonslop keep check               run everything again and show only what changed
"""
ADD = """Records what one call of the program does now: output, exit code and files written.

  nonslop keep add -- python3 todo.py list --done
  nonslop keep add --step "python3 todo.py add milk" -- python3 todo.py list
  nonslop keep add --request 'POST /tasks {"title": "milk"}' --step 'POST /tasks {"title": "tea"}'
  nonslop keep add --python "from todo import parse" --python "parse('a, b')"
  nonslop keep add --proves spec#4 --expect-exit 2 --contains "no such task" -- python3 todo.py done 9
  nonslop keep add --bug "done crashes on an empty list" --before HEAD~1 -- python3 todo.py done 1

Each check starts from a fresh copy of the project; what steps write is gone afterwards."""
BATCH = """--batch reads a JSON list of checks from a file, or from standard input with `-`:

  [{"run": "python3 todo.py done 9", "exit": 2, "contains": "no such task", "proves": ["spec#4"]},
   {"step": [{"run": "python3 todo.py add milk", "quiet": true}, {"run": "python3 todo.py list"}],
    "files": {"todo.json": "[]"}}]

Per step one of run, request, python; with stdin, headers, body; expected exit, out, status, reply, raises,
contains; exit_only to leave the output out; quiet for a step that only prepares."""


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="nonslop keep", description=ABOUT,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = top.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name: str, text: str, about: str = "", epilog: str = "") -> argparse.ArgumentParser:
        one = commands.add_parser(name, help=text, description=about or text, epilog=epilog,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
        one.add_argument("--json", action="store_true", help="print the result as JSON")
        return one

    def settings(one: argparse.ArgumentParser) -> None:
        one.add_argument("--serve", metavar="COMMAND", help="how the server starts, on the port given in $PORT. "
                         "Kept in .nonslop/keep/keep.toml")
        one.add_argument("--build", metavar="COMMAND", help="how the project is built before checks run. Kept too")

    one = command("learn", "record from requests, and from what already runs",
                  "Records the examples of requests as checks and lists their rules. Without arguments it tries the "
                  "examples that were not met yet again and lists the requirements that have no check; the first time "
                  "it reads the README or spec in the project's folder.")
    one.add_argument("files", nargs="*", metavar="FILE", help="a request, spec or README; `-` for standard input")
    one.add_argument("--name", help="what to call the request read from standard input")
    one.add_argument("--functions", action="append", default=[], metavar="FILE.py",
                     help="record what the public functions of a Python file return")
    one.add_argument("--session", nargs="?", const="", metavar="TRANSCRIPT",
                     help="record the calls of the program made in the latest Claude Code session here")
    one.add_argument("--bugs", nargs="?", const=10, type=int, metavar="N",
                     help="list the last N commits that fixed a bug as requirements (10)")
    one.add_argument("--with-model", action="store_true",
                     help="let Claude write checks for the requirements without one (uses your login)")
    settings(one)

    one = command("add", "record what one call of the program does now", ADD, BATCH)
    one.add_argument("--step", action="append", default=[], metavar="CALL", help="run this first; repeatable")
    one.add_argument("--request", metavar="'METHOD /PATH [BODY]'", help="an HTTP call instead of a command")
    one.add_argument("--header", action="append", default=[], metavar="'NAME: VALUE'")
    one.add_argument("--python", action="append", default=[], metavar="LINE",
                     help="a line at a Python prompt instead of a command; repeatable, the last one counts")
    one.add_argument("--stdin", metavar="TEXT", help="what the command reads")
    one.add_argument("--file", action="append", default=[], metavar="NAME=PATH",
                     help="put a copy of PATH beside the program as NAME; files of the project are there already")
    one.add_argument("--proves", action="append", default=[], metavar="REQUIREMENT",
                     help="tie the check to a requirement, such as spec#4")
    one.add_argument("--expect-exit", type=int, metavar="CODE", help="record only if it ends with this exit code")
    one.add_argument("--expect-out", metavar="TEXT", help="record only if it prints exactly this")
    one.add_argument("--expect-status", type=int, metavar="CODE", help="record only if it answers with this status")
    one.add_argument("--contains", metavar="TEXT", help="keep only this part of the output")
    one.add_argument("--exit-only", action="store_true", help="keep only exit code and files, not the output")
    one.add_argument("--bug", metavar="TITLE", help="a fixed bug that this check would have caught")
    one.add_argument("--before", metavar="REVISION", help="the version with the bug, where the check has to fail")
    one.add_argument("--batch", metavar="FILE", help="record many checks from JSON, see below")
    settings(one)
    one.add_argument("words", nargs="*", metavar="-- COMMAND", help="the command to record")

    one = command("check", "run the record again and show what changed",
                  "Runs the record again. Exit code 0 when all of it ran and nothing changed, 1 when a recorded behaviour "
                  "changed, 3 when nothing could be run, 4 when some of it could not.")
    one.add_argument("ids", nargs="*", metavar="ID", help="only these checks")
    one.add_argument("--strict", action="store_true",
                     help="also fail when an example is not met or a requirement has no check")
    one.add_argument("--trust", action="store_true",
                     help="show what came from elsewhere, and let it run on this machine without the sandbox (asks "
                          "you, in a terminal)")

    one = command("accept", "record a changed behaviour as wanted",
                  "Records a changed behaviour as wanted. The words you give are kept in the record, which is committed "
                  "with the project.")
    one.add_argument("ids", nargs="+", metavar="ID", help="ids from `nonslop keep check`, or `all` that changed")
    why = one.add_mutually_exclusive_group()
    why.add_argument("--because", default="", metavar="WORDS", help="the words of the request that ask for it")
    why.add_argument("--old-was-wrong", default="", metavar="WHY", help="the recorded behaviour was a bug")
    why.add_argument("--unsteady", action="store_true", help="it changes from run to run: mask what changes")

    one = command("retire", "stop checking a behaviour that is wrong or no longer needed")
    one.add_argument("ids", nargs="+", metavar="ID", help="checks or requirements")
    one.add_argument("--because", required=True, metavar="WHY")

    one = command("list", "show requirements and their checks")
    one.add_argument("ids", nargs="*", metavar="ID", help="show these in full")
    one.add_argument("--open", action="store_true", help="only requirements without a check and examples not met")
    one.add_argument("--retired", action="store_true", help="also what is no longer in force")
    return top


def cmd_keep(argv: list[str]) -> int:
    # the recorded command comes after `--` as it is, whatever options it has
    split = argv.index("--") if "--" in argv else len(argv)
    try:
        args = parser().parse_args(argv[:split])
    except SystemExit as stop:
        return int(stop.code or 0)
    after = argv[split + 1:]
    if after and args.command != "add":
        args.ids = [*getattr(args, "ids", []), *after]
    args.after = after
    run = {"learn": cmd_learn, "add": cmd_add, "check": cmd_check, "accept": cmd_accept, "retire": cmd_retire,
           "list": cmd_list}[args.command]
    try:
        store = Store(find_root(Path.cwd()))
        for name in ("serve", "build"):
            if getattr(args, name, None):
                change_settings(store, **{name: getattr(args, name)})
        return run(store, args)
    except KeepError as error:
        print(json.dumps({"error": str(error)}) if args.json else f"nonslop keep: {error}",
              file=sys.stdout if args.json else sys.stderr)
        return 2


def say(args: argparse.Namespace, data: object, lines: list[str]) -> None:
    text = "\n".join(lines).rstrip("\n")  # what a check or the program says may hold codes that a terminal acts on
    print(json.dumps(data, indent=2, ensure_ascii=False) if args.json else "\n".join(map(visible, text.split("\n"))))


def need_record(store: Store) -> None:
    if not store.checks and not store.requests and not store.broken:
        raise KeepError("nothing is recorded here yet. Start with `nonslop keep learn README.md` or "
                        "`nonslop keep add -- COMMAND`")


# -- learn


def cmd_learn(store: Store, args: argparse.Namespace) -> int:
    files = [Path(name) for name in args.files]
    other = args.functions or args.session is not None or args.bugs is not None or args.with_model
    if not files and not other and not store.checks and not store.requests:
        files = sorted(path for path in store.root.iterdir()
                       if re.fullmatch(SPECS, path.name, re.IGNORECASE) and path.name not in NOT_SPECS)
        if not files:
            raise KeepError("name a file with requests or examples: `nonslop keep learn spec.md`. No README or spec "
                            f"was found in {store.root}")
    reports = []
    for path in files:
        if str(path) == "-":
            reports.append(learn_text(store, slug(args.name or "request"), args.name or "", sys.stdin.read(),
                                      not (inside_agent() and messages(store))))
        else:
            reports.append(learn_file(store, path))
    lines = [line for report in reports for line in learned(store, report)]
    for report in reports:
        tell_changes(store, report)
    data: dict = {"requests": reports}
    if args.bugs is not None:
        data["bugs"] = new = keep_sources.learn_bugs(store, args.bugs)
        lines.append(f"{count(len(new), 'fixed bug')} found in the history")
    # all that would run is collected first, so that the user is asked once
    unmet = open_checks(store)
    functions = {name: keep_sources.functions_plan(store, project_file(store, name)) for name in args.functions}
    calls = session_calls(store, args.session) if args.session is not None else []
    items, refused, cost = keep_sources.model_plan(store) if args.with_model else ([], [], 0.0)
    found = [*(check for plans, _ in functions.values() for check in plans.values()), *calls]
    allow(store, [*to_ask(store, unmet), *(item_check(store, checked_item(item)) for item in items), *found])
    if functions:
        data["functions"] = {}
    for name, (plans, without) in functions.items():
        kept, failed = keep_sources.learn_functions(store, project_file(store, name), plans)
        data["functions"][name] = {"kept": kept, "without": without | failed}
        lines += [f"{name}: recorded {count(len(kept), 'function')}",
                  *(f"  not {function}: {why}" for function, why in (without | failed).items())]
    if args.session is not None:
        done = keep_sources.learn_commands(store, calls)
        data["session"] = outcomes(done)
        lines += ["calls made in the session:", *outcome_lines(titles(store, calls), done, "not recorded")]
    done = freeze_all(store, unmet)
    data["examples"] = outcomes(done)
    held = untrusted(store, unmet) & {name for name, (why, _) in done.items() if why}
    tried = {name: one for name, one in done.items() if name not in held}
    if tried:
        lines += outcome_lines(titles(store, unmet), tried, "of the requests not met yet (- is what the request says)")
    if held:
        lines += held_lines([check for check in unmet if check["id"] in held], "example",
                            "`nonslop keep check --trust`: it")
    if args.with_model:
        made, more = keep_sources.learn_items(store, items)
        data["model"] = {"made": made, "refused": [*refused, *more], "cost_usd": cost}
        lines += model_lines(made, [*refused, *more], cost)
    if held := [check for check in found if check["id"] in untrusted(store, found)]:
        lines += held_lines(held, "call", "the same command: without a sandbox it")
    missing = store.unproven()
    data["without_check"] = list(missing)
    lines += missing_lines(store, missing)
    say(args, data, lines or ["everything is recorded: no example is waiting, and every requirement has a check"])
    return 0


def learned(store: Store, report: dict) -> list[str]:
    name = store.requests.get(report["request"], {}).get("source") or report["request"]
    new = [count(report["examples"], "example")] * bool(report["examples"])
    new += [count(len(report["rules"]), "rule")] * bool(report["rules"])
    known = f"{report['known']} known already" if report["known"] else ""
    lines = [f"{name}: {', '.join([*new, known] if known else new) or 'no example or rule was found'}"]
    for one in report["changed"]:
        entry = store.checks[one]["changed"][-1]
        lines.append(f"  changes a recorded behaviour: {store.checks[one]['title']} (now {entry['request']})")
    for one in report["refused"]:
        lines.append(f"  not changed: `{store.checks[one]['title']}` ({one}) is recorded with another result, and the user "
                     "neither wrote the new one nor named this text as it is now. If they asked for it: "
                     f'nonslop keep accept {one} --because "their words". If not, ask them')
    lines += [f"  no longer in it: {requirement_line(store, one)}" for one in report["gone"]]
    lines += [f"  not used: {one}" for one in report["left_out"]]
    return lines


def tell_changes(store: Store, report: dict) -> None:
    """What an agent changed by learning a text is never only between the agent and the record."""
    for one in report["changed"]:
        entry = store.checks[one]["changed"][-1]
        tell_user(store, f"`{store.checks[one]['title']}`: another result is expected now, because {entry['request']} "
                         f"says so: {entry['because']}")
    for one in report["gone"]:
        tell_user(store, f"no longer asked for, because {report['request']} was learned again without it: "
                         f"{requirement_line(store, one)}")


def project_file(store: Store, name: str) -> str:
    path = Path(name).resolve()
    if not path.is_relative_to(store.root):
        raise KeepError(f"{name} is outside the project {store.root}")
    return path.relative_to(store.root).as_posix()


def session_calls(store: Store, name: str) -> list[dict]:
    path = Path(name) if name else keep_sources.newest_transcript(store.root)
    if not path.is_file():
        raise KeepError(f"there is no transcript {path}")
    return keep_sources.session_plan(store, path)


def held_lines(checks: list[dict], thing: str, how: str) -> list[str]:
    """What waits for the user's yes, and what to type for it."""
    return [f"{count(len(checks), thing)} not run without a sandbox or the user's yes: {waiting(checks)}",
            f"  {FOR_AGENT}" if inside_agent() else f"  For that, type {how} shows each one and asks, in a terminal"]


def titles(store: Store, checks: list[dict]) -> dict[str, str]:
    return {check["id"]: check["title"] for check in (*checks, *store.checks.values())}


def outcomes(done: dict) -> list[dict]:
    return [{"id": name, "why": why, "lines": lines} for name, (why, lines) in done.items()]


def outcome_lines(names: dict[str, str], done: dict, label: str) -> list[str]:
    kept = [name for name, (why, _) in done.items() if not why]
    lines = [f"recorded {count(len(kept), 'behaviour')}"] if kept else []
    missed = {name: one for name, one in done.items() if one[0]}
    if missed:
        lines.append(f"{count(len(missed), 'example') if 'request' in label else len(missed)} {label}:")
        alike: dict[tuple, list[str]] = {}
        for name, (why, shown) in missed.items():
            alike.setdefault((why, *shown), []).append(names[name])
        for (why, *shown), which in alike.items():
            lines += [f"  {'; '.join(which)}: {why}", *(f"    {line}" for line in shown)]
    return lines or ["nothing new to record"]


def model_lines(made: list[dict], refused: list[str], cost: float) -> list[str]:
    kept = [one for one in made if "id" in one and not one.get("held")]
    lines = [f"the model wrote {count(len(kept), 'check')} that the program passes ({cost:.2f} USD at list price)"]
    if held := [one["check"] for one in made if one.get("held")]:
        lines += held_lines(held, "check", "`nonslop keep check --trust`: it")
    for one in made:
        if "why" in one and not one["held"]:
            lines += [f"  may be a bug: {one['check']['title']}: {one['why']}", *(f"    {line}" for line in one["lines"])]
    return lines + [f"  not run: {why}" for why in refused]


# -- add


def step_of(text: str) -> dict:
    """A step written on the command line: an HTTP call with its body, else a command."""
    found = re.fullmatch(r"([A-Z]+ /\S*)(?:\s+([\s\S]+))?", text)
    if not found:
        return {"run": text}
    return {"request": found[1], **({"body": found[2]} if found[2] else {})}


def cmd_add(store: Store, args: argparse.Namespace) -> int:
    if args.batch:
        try:
            text = sys.stdin.read() if args.batch == "-" else Path(args.batch).read_text(encoding="utf-8")
            items = json.loads(text)
        except (OSError, ValueError) as error:
            raise KeepError(f"the batch cannot be read: {error}") from error
        items = items if isinstance(items, list) else [items]
    else:
        items = [described(args)]
    results = []
    for item in items:
        try:
            results.append(add_item(store, item, typed=by_hand() and not args.batch))
        except KeepError as error:
            if not args.batch:
                raise
            results.append({"why": str(error), "lines": [], "check": {"title": json.dumps(item)[:80]}})
    lines = []
    held = [one for one in results if one.get("held")]
    for one in results:
        if one.get("held") and "id" in one:
            lines.append(f"kept as it is stated, not run yet: {one['check']['title']}  ({one['id']}): {one['note']}")
        elif "why" in one:
            lines += [f"not recorded: {one['check']['title']}: {one['why']}", *(f"  {line}" for line in one["lines"])]
        else:
            lines += [f"{'recorded again' if one['again'] else 'recorded'}: {one['check']['title']}  ({one['id']})",
                      *(f"  {line}" for line in seen_lines(one["check"])),
                      *([f"  note: {one['note']}"] * bool(one["note"]))]
    if held:
        lines.append(FOR_AGENT if inside_agent() else TO_TRUST)
    say(args, [{name: part for name, part in one.items() if name != "check"} for one in results], lines)
    if any("why" in one and one not in held for one in results):
        return 1
    return NOTHING_RAN if held and len(held) == len(results) else SOME_NOT_RUN if held else 0


def described(args: argparse.Namespace) -> dict:
    """The options of `add` as one entry of a batch."""
    words = args.after or args.words
    kinds = [bool(words), bool(args.request), bool(args.python)]
    if sum(kinds) != 1:
        raise KeepError("name one thing to record: `nonslop keep add -- COMMAND`, --request or --python")
    if words:
        last = {"run": words[0] if len(words) == 1 else shlex.join(words)}
    elif args.request:
        last = step_of(args.request)
        if "request" not in last:
            raise KeepError(f"a request is a method and a path, such as 'GET /tasks', not {args.request!r}")
    else:
        last = {"python": args.python[-1]}
    before = [*map(step_of, args.step), *({"python": line} for line in args.python[:-1])]
    headers = {}
    for header in args.header:
        name, colon, text = header.partition(":")
        if not colon:
            raise KeepError(f"a header is 'NAME: VALUE', not {header!r}")
        headers[name.strip()] = text.strip()
    if headers:
        for step in (*before, last):
            if "request" in step:
                step["headers"] = headers
    for name, given in (("stdin", args.stdin), ("exit", args.expect_exit), ("out", args.expect_out),
                        ("status", args.expect_status), ("contains", args.contains)):
        if given is not None:
            last[name] = given
    if args.exit_only:
        last["exit_only"] = True
    files = {}
    for pair in args.file:
        name, _, path = pair.partition("=")
        try:
            files[name] = Path(path or name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise KeepError(f"{path or name} cannot be read: {error}") from error
    item: dict = {"step": [*({**step, "quiet": True} for step in before), last]}
    item |= {name: part for name, part in (("files", files), ("proves", args.proves), ("bug", args.bug),
                                           ("before", args.before)) if part}
    return item


def seen_lines(check: dict) -> list[str]:
    """What was recorded for the last step, short."""
    step = check["step"][-1]
    head = [f"{name} {step[name]}" for name in ("exit", "status", "raises") if step.get(name)]
    text = [line for name in ("out", "err", "reply") for line in step.get(name, "").rstrip("\n").split("\n") if line]
    more = [f"... {len(text) - SHORT} more lines"] if len(text) > SHORT else []
    files = [f"writes {', '.join(check['wrote'])}"] if check.get("wrote") else []
    return [*head, *(f"| {line}" for line in text[:SHORT]), *more, *files] or ["no output"]


# -- check, accept, retire


def cmd_check(store: Store, args: argparse.Namespace) -> int:
    if not args.trust:  # the settings can wait for a yes before there is a check
        need_record(store)
    names = None
    if args.ids:
        names = [name for name in map(store.find, args.ids) if name in store.active()]
        if not names:
            raise KeepError("these are requirements or retired checks; none of them runs")
    if args.trust:
        chosen = [store.checks[name] for name in names or store.active()]
        waited = [check for check in chosen if check["id"] in untrusted(store, chosen) and is_open_check(check)]
        if not ask_user(store, to_ask(store, chosen)):
            raise KeepError("nothing was let in")
        freeze_all(store, waited)  # what is only stated yet is recorded in full, now that it can run
        names = names and ([name for name in names if name in store.active()] or None)
    report = replay(store, names)
    missing = store.unproven() if args.strict else {}
    bad = bool(report["build"] or report["groups"] or report["unreadable"])
    if args.strict:
        report["without_check"] = list(missing)
        bad = bad or bool(report["unmet"] or missing or report["skipped"] or report["late"])
    parts = [part for part in (problems(store, report), unmet_text(report)) if part]
    if missing:
        parts.append("\n".join(missing_lines(store, missing)))
    good = report["passed"] + len(report["met"])
    report["not_run"], _ = not_run(store, report)
    parts.append("\n".join([f"{count(good, 'behaviour')} unchanged ({report['seconds']:.1f} s)",
                            *not_run_lines(store, report, agent=inside_agent()), *notes(report)]))
    say(args, report, parts)
    return exit_code(report, report["not_run"], bad=bad)


def cmd_accept(store: Store, args: argparse.Namespace) -> int:
    need_record(store)
    if args.ids == ["all"]:
        if inside_agent():
            raise KeepError("`all` is for people. Name the checks whose change was asked for")
        names = [one["id"] for group in replay(store)["groups"] for one in group["checks"]]
        if not names:
            raise KeepError("nothing changed, so there is nothing to accept")
    else:
        names = list(dict.fromkeys(map(store.find, args.ids)))
    wrong = [name for name in names if name not in store.active()]
    if wrong:
        raise KeepError(f"{', '.join(wrong)}: a requirement or a retired check has no behaviour to accept")
    done = accept(store, names, args.because, old_was_wrong=args.old_was_wrong, unsteady=args.unsteady)
    lines = []
    for one in done:
        check = store.checks[one["id"]]
        if one["why"]:
            lines.append(f"not accepted: {check['title']}: {one['why']}")
        else:
            lines += [f"recorded as wanted: {check['title']}", *(f"  {line}" for line in seen_lines(check))]
    say(args, done, lines)
    return 1 if any(one["why"] for one in done) else 0


def cmd_retire(store: Store, args: argparse.Namespace) -> int:
    need_record(store)
    names = list(dict.fromkeys(map(store.find, args.ids)))
    done = [{"id": name, "title": retire(store, name, args.because)} for name in names]
    say(args, done, [f"retired: {one['title']}" for one in done])
    return 0


# -- list


def cmd_list(store: Store, args: argparse.Namespace) -> int:
    need_record(store)
    if args.ids:
        shown = {name: store.checks.get(name) or store.requirements()[name] for name in map(store.find, args.ids)}
        say(args, shown, [line for name, one in shown.items() for line in in_full(store, name, one)])
        return 0
    checks = store.checks if args.retired else store.active()
    waiting = {name for name, check in checks.items() if is_open_check(check) and "retired" not in check}
    missing = store.unproven()
    lines, rows = [], []

    def state_of(name: str, one: dict, tied: list[str]) -> str:
        if "retired" in one:
            return "retired"
        if "replaced" in one and not tied:
            return f"replaced by {one['replaced']}"
        if name in missing:
            return "no check"
        return "not met" if waiting & set(tied) else "checked"

    for request in store.requests.values():
        block = []
        for one in request["requirement"]:
            name = f"{request['name']}#{one['id']}"
            tied = [check for check, data in checks.items() if name in data.get("proves", [])]
            state = state_of(name, one, tied)
            if state.startswith(("retired", "replaced")) and not args.retired or args.open and state not in (
                    "no check", "not met"):
                continue
            rows.append({"id": name, "kind": one["kind"], "text": one["text"], "state": state, "checks": tied})
            block.append(f"  {requirement_line(store, name).removeprefix(request['name'])}")
            block.append(f"      {state}{': ' + ' '.join(tied) if tied else ''}")
        if block:
            source = request.get("source", "")
            lines += [f"{request['name']}{f' ({source})' if source and source != request['name'] else ''}", *block, ""]
    loose = {name: check for name, check in checks.items() if not check.get("proves")}
    if loose and not args.open:
        lines += ["seen in the running program", *(
            f"  {check['title']}  ({name}){' retired' if 'retired' in check else ''}" for name, check in loose.items()), ""]
    active = store.active()
    parts = [count(len(active), "check"), *([f"{len(waiting)} not met"] * bool(waiting)),
             *([f"{count(len(missing), 'requirement')} without a check"] * bool(missing))]
    lines += [", ".join(parts), *store.broken]
    say(args, {"requirements": rows, "checks": [
        {"id": name, "title": check["title"], "from": check["from"], "retired": "retired" in check}
        for name, check in checks.items()], "unreadable": store.broken}, lines)
    return 0


def in_full(store: Store, name: str, one: dict) -> list[str]:
    if name in store.checks:
        path = f"{KEEP}/checks/{name}.toml"
        return [path, "", *(store.root / path).read_text(encoding="utf-8").rstrip("\n").split("\n"), ""]
    tied = [check for check, data in store.checks.items() if name in data.get("proves", [])]
    return [name, "", *dump({key: part for key, part in one.items() if key != "request"}).rstrip("\n").split("\n"),
            f"checks: {', '.join(tied) or 'none'}", ""]
