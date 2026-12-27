"""`nonslop undo`: go back to an earlier step of a session, with files, git and databases at the same moment."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import undo_client

WAIT = 600.0
ROWS = 12       # paths shown per group before "and N more"
UNITS = "qpm"
SIGNS = {"bring back": "+", "remove": "-", "change back": "~", "permissions": "~"}
EXAMPLES = """examples:
  nonslop undo                 show the recorded steps
  nonslop undo last            take back the newest step (asks first)
  nonslop undo to 12           go back to the moment before step 12
  nonslop undo to 12 src/a.py  only this file, as it was before step 12
  nonslop undo redo            take back the undo

Everything an undo replaces is kept until keep_days are over: `redo` brings it back.
Edits you made yourself stay in place or are saved as a copy whose path is printed;
what cannot be shown to be the agent's counts as yours."""


class Failed(Exception):
    """What to print, and exit 1."""


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="nonslop undo", description=__doc__, epilog=EXAMPLES,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    subs = top.add_subparsers(dest="command", metavar="COMMAND")

    def add(name: str, text: str) -> argparse.ArgumentParser:
        sub = subs.add_parser(name, help=text, description=text[0].upper() + text[1:] + ".")
        sub.add_argument("--json", action="store_true", help="print JSON")
        return sub

    top.add_argument("--json", action="store_true", help="print JSON")
    each = add("list", "show the recorded steps, newest last")
    each.add_argument("--all", action="store_true", help="also steps that changed nothing, and no limit")
    each.add_argument("-n", type=int, default=20, metavar="N", help="how many (default 20)")
    each = add("show", "show what one step changed")
    each.add_argument("step", type=int, metavar="STEP")
    each.add_argument("--diff", action="store_true", help="with the changed lines")
    for name, text in (("to", "go back to the moment before STEP"), ("last", "take back the newest step in effect"),
                       ("redo", "take back the last undo")):
        each = add(name, text)
        if name == "to":
            each.add_argument("step", type=int, metavar="STEP")
        if name != "redo":
            each.add_argument("paths", nargs="*", metavar="PATH", help="only these files or folders")
        each.add_argument("--dry-run", action="store_true", help="show what would happen and stop")
        each.add_argument("-y", "--yes", action="store_true", help="do not ask")
        each.add_argument("--force", action="store_true",
                          help="do what can be done when some paths cannot be put back, and close database"
                               " connections that are in the way")
        if name != "redo":
            each.add_argument("--everything", action="store_true",
                              help="also take back changes that no step made (your own edits); copies are saved")
        each.add_argument("--databases", action="store_true",
                          help="also put databases back that other programs use, as a whole, with what those wrote"
                               " since; copies are saved")
        if name != "redo":
            which = each.add_mutually_exclusive_group()
            which.add_argument("--only-session", action="store_true", help="keep what other sessions changed since")
            which.add_argument("--all-sessions", action="store_true", help="take back other sessions' changes too")
    add("status", "show what is covered, what is not, and the space used")
    each = add("clean", "forget old steps and free space")
    each.add_argument("--days", type=float, metavar="N", help="forget steps older than N days (default keep_days)")
    each.add_argument("--everything", action="store_true", help="forget all steps and saved copies")
    each.add_argument("-y", "--yes", action="store_true", help="do not ask")
    add("holds", "show requests to the outside that wait for your yes")
    for name, text in (("approve", "allow a held request once"), ("refuse", "refuse a held request")):
        each = add(name, text)
        each.add_argument("hold", type=int, metavar="NUMBER")
    each = subs.add_parser("gateway", help="run a command and hold the web requests that may change something outside",
                           description="Runs COMMAND behind a proxy on this computer. Web requests that are not known to"
                                       " only read wait until you approve them in another terminal. This is against"
                                       " accidents: a program that ignores the proxy settings is not seen.")
    each.add_argument("program", nargs=argparse.REMAINDER, metavar="COMMAND", help="the command and its arguments")
    each.set_defaults(json=False)
    return top


def cmd_undo(argv: list[str]) -> int:
    try:
        args = parser().parse_args(argv)
    except SystemExit as stop:
        return int(stop.code or 0)
    if args.command is None:
        args.command, args.all, args.n = "list", False, 20
    try:
        return {"to": go, "last": go, "redo": go, "clean": clean, "gateway": gateway}.get(args.command, read)(args)
    except (Failed, undo_client.NoKeeper) as error:
        if args.json:
            print(json.dumps({"error": str(error)}))
        else:
            sys.stderr.write(f"nonslop undo: {error}\n")
        return 1
    except KeyboardInterrupt:
        sys.stderr.write("\nstopped\n")
        return 1


# talking to the undo process

def call(name: str, **request: object) -> dict:
    root = undo_client.find_root(os.getcwd())
    if undo_client.too_broad(root):
        raise Failed(f"nothing is recorded for {root}: it is a whole home, disk or temp folder. Put a .nonslop.toml"
                     " into the folder of the project itself.")
    if not os.path.exists(os.path.join(undo_client.store_dir(root), "ledger.db")):
        wired, above = undo_client.is_wired(os.getcwd()), undo_client.store_above(root)
        raise Failed(f"nothing is recorded for {root} yet. " + (
            f"There are steps of {above}, which this folder is in: run the command there to see them." if above else
            "Steps are recorded while a Claude Code session with the nonslop plugin works here." if wired else
            "Recording needs the nonslop plugin and a .nonslop.toml in the project; `nonslop init` makes one."))
    body = json.dumps({"do": name, **request}).encode()
    answer = json.loads(undo_client.ask(root, "call", body, WAIT) or b'{"error": "the undo process gave no answer"}')
    if answer.get("notice"):
        sys.stderr.write(f"note: {answer['notice']}\n")
    if "error" in answer:
        raise Failed(answer["error"])
    return answer


# words

def plural(count: int, one: str, many: str = "") -> str:
    return f"{count:,} {one if count == 1 else many or one + 's'}"


def amount(size: float) -> str:
    for unit in ("bytes", "KB", "MB"):
        if size < 1000:
            return f"{size:.0f} {unit}" if unit == "bytes" or size >= 10 else f"{size:.1f} {unit}"
        size /= 1000
    return f"{size:.1f} GB"


def moment(stamp: float) -> str:
    then = time.localtime(stamp)
    form = "%H:%M:%S" if then[:3] == time.localtime()[:3] else "%b %d %H:%M"
    return time.strftime(form, then)


def clear(text: str) -> str:
    """File names and commands can hold control characters, which a terminal would obey."""
    return "".join(c if c.isprintable() else "?" for c in text.encode("utf-8", "replace").decode())


def name_of(path: str, root: str) -> str:
    if path.startswith("db:"):
        return clear(f"database {path.rsplit('/', 1)[-1]} ({path[3:].split('://')[0]})")
    return clear(os.path.relpath(path, root) if undo_client.under(path, root) else path)


def in_git(path: str) -> bool:
    return f"{os.sep}.git{os.sep}" in path


def headline(step: dict) -> str:
    if step["tool"] in ("undo", "redo"):
        return f"{step['tool']} of step {step['target']}"
    return clear(f"{step['tool']}: {step['summary']}" if step["summary"] else step["tool"])


def cut_to(text: str, width: int) -> str:
    return text if len(text) <= width else text[:max(1, width - 3)] + "..."


# reading

def read(args: argparse.Namespace) -> int:
    if args.command in ("approve", "refuse"):
        return decide(args)
    request = {"list": lambda: {"all": args.all, "limit": 0 if args.all else args.n},
               "show": lambda: {"step": args.step, "diff": args.diff}}.get(args.command, dict)()
    answer = call(args.command, **request)
    if args.json:
        print(json.dumps(answer, indent=2))
    else:
        {"list": print_list, "show": print_show, "status": print_status, "holds": print_holds}[args.command](answer)
    return 0


def print_list(answer: dict) -> None:
    steps = answer["steps"]
    if not steps:
        print("No step has changed anything yet.")
        return
    width = os.get_terminal_size().columns if sys.stdout.isatty() else 110
    sessions = {step["session"] for step in steps if step["session"]}
    letters = {session: chr(65 + index % 26) for index, session in enumerate(sorted(
        sessions, key=lambda each: next(s["id"] for s in steps if s["session"] == each)))}
    for step in steps:
        marks = [plural(step["changed"], "change")] if step["changed"] else []
        if step["undone"]:
            marks.append("undone")
        if step["state"] == "open" and step["tool"] not in ("undo", "redo"):
            marks.append("running")
        if len(sessions) > 1 and step["session"]:
            marks.append(f"session {letters[step['session']]}")
        if step["note"]:
            marks.append(clear(step["note"]))
        tail = "  " + ", ".join(marks) if marks else ""
        head = f"{step['id']:>5}  {moment(step['started']):<12}  "
        print(head + cut_to(headline(step), max(20, width - len(head) - len(tail))) + tail)
    if answer["hidden"]:
        print(f"\n{plural(answer['hidden'], 'step')} changed nothing and "
              f"{'is' if answer['hidden'] == 1 else 'are'} not shown (--all shows them).")
    print("\nGo back with `nonslop undo to STEP` (the moment before that step) or `nonslop undo last`.")


def print_show(answer: dict) -> None:
    step = answer["step"]
    print(f"Step {step['id']}, {moment(step['started'])}: {headline(step)}")
    if step["note"]:
        print(clear(step["note"]))
    if not answer["files"] and not answer["git_objects"]:
        print("It changed nothing.")
    inside = [item["path"] for item in answer["files"] if in_git(item["path"])]
    for item in answer["files"]:
        if in_git(item["path"]):
            continue
        shared =f"  (or step {', '.join(map(str, item['with']))}, which ran at the same time)" if item["with"] else ""
        size = f"  {amount(item['size'])}" if item["kind"] in "f" + UNITS and item["what"] != "permissions" else ""
        print(f"  {item['what']:<11} {name_of(item['path'], answer['root'])}{size}{shared}")
        if item.get("diff"):
            print("\n".join("      " + clear(line) for line in item["diff"].splitlines()))
    if inside or answer["git_objects"]:
        objects = plural(answer["git_objects"], "new object") if answer["git_objects"] else ""
        print("  git: " + ", ".join(filter(None, (git_words(inside) if inside else "", objects))))


FLAWS = {"big": "larger than max_file_mb", "limit": "over the limit of the store", "unreadable": "cannot be read",
         "waiting": "still being written to", "torn": "written to all the time", "locked": "locked by a program", "copying": "being copied right now"}


def print_status(answer: dict) -> None:
    root = answer["root"]
    print(f"Project   {root}")
    print(f"Covered   {plural(answer['files'], 'path')}, {plural(answer['steps'], 'step')}"
          + (f" since {moment(answer['oldest'])}" if answer["oldest"] else ""))
    for extra in answer["roots"][1:]:
        print(f"          also {extra}")
    print(f"Store     {amount(answer['bytes'])} of {amount(answer['limit'])}, {answer['store']}")
    print(f"Notices   {answer['watcher']}"
          + (f", {plural(answer['unwatched'], 'folder')} looked at on every step instead" if answer["unwatched"] else ""))
    for base in answer["databases"]:
        state = "covered" if base["covered"] else base["trouble"] or "not covered yet"
        print(f"Database  {clear(base['name'])} ({base['label'] or 'elsewhere'}): {state}"
              + (f", {amount(base['size'])}" if base["size"] else ""))
        for remark in base["remarks"]:
            print(f"          {clear(remark)}")
    for flaw, found in answer["flaws"].items():
        print(f"Not covered: {plural(found['count'], 'path')} {FLAWS.get(flaw, flaw)}")
        for path in found["first"]:
            print(f"          {name_of(path, root)}")
    for path in answer["left_out"]:
        print(f"Left out: {name_of(path, root)}")
    if answer["git_outside"]:
        print(f"Git history is not covered: the repository {clear(answer['git_outside'])} is outside the project")


def print_holds(answer: dict) -> None:
    if not answer["holds"]:
        print("No request is waiting.")
    for hold in reversed(answer["holds"]):
        print(f"{hold['id']:>5}  {moment(hold['at'])}  {hold['state']:<8}  it {clear(hold['reason'])}")
        print("       " + "\n       ".join(clear(line) for line in hold["request"].splitlines()))


# changing

NOTHING = "Nothing to do: all of it is as it was then already."
NOTHING_MORE = "Nothing was changed: apart from what is named above, all of it is as it was then already."
TROUBLE = "some paths cannot be put back, so nothing was changed. --force does the rest."


def confirm(question: str) -> bool:
    sys.stdout.write(question + " [y/N] ")
    sys.stdout.flush()
    return sys.stdin.readline().strip().lower() in ("y", "yes")


def at_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def go(args: argparse.Namespace) -> int:
    request = {"to": getattr(args, "step", args.command), "cwd": os.getcwd(), "only": getattr(args, "paths", []),
               "everything": getattr(args, "everything", False), "force": args.force,
               "databases": args.databases,
               "sessions": "one" if getattr(args, "only_session", False) else
                           "all" if getattr(args, "all_sessions", False) else ""}
    if args.yes and not args.dry_run:
        return go_at_once(request, args.json)
    found = call("preview", **request)
    if args.json:
        print(json.dumps(found, indent=2))
        return 0 if args.dry_run else 1
    while True:
        print_preview(found)
        if not found["actions"] and not found["trouble"]:
            print(nothing(found))
            return 0
        if args.dry_run:
            return 0
        if found["trouble"] and not args.force:
            raise Failed(TROUBLE)
        if not at_terminal():
            raise Failed("nothing was changed: this is not a terminal, so it cannot ask. Add --yes to do it.")
        if not confirm("Do it?"):
            print("Nothing was changed.")
            return 1
        # The step number settles what was agreed to, also when a new step came in while the person was reading.
        fixed = request["to"] if request["to"] == "redo" else found["step"]["id"]
        done = call("undo", **{**request, "to": fixed, "seal": found["seal"]})
        if not done.get("changed_meanwhile"):
            break
        print("\nSomething changed while you were reading. This is what would happen now:\n")
        found = done
    if done.get("refused"):
        raise Failed(TROUBLE)
    print_done(done)
    return 0


def go_at_once(request: dict, as_json: bool) -> int:
    """With --yes there is nobody to show a preview to first, and a second look at every file takes time."""
    done = call("undo", **request)
    if as_json:
        print(json.dumps(done, indent=2))
        return 1 if done.get("refused") else 0
    print_preview(done)
    if done.get("refused"):
        raise Failed(TROUBLE)
    if done["done"]:
        print_done(done)
    else:
        print(nothing(done))
    return 0


def nothing(found: dict) -> str:
    text = NOTHING_MORE if found["kept"] or found["warnings"] else NOTHING
    earlier = f" The step before it that changed something is {found['further']}." if found["further"] else ""
    return text + earlier


def print_preview(found: dict) -> None:
    step, root = found["step"], found["root"]
    if found["verb"] == "redo":
        print(f"Take back the undo of step {step['target']}, done {moment(step['started'])}")
    else:
        more = f" and {plural(found['after'], 'step')} after it" if found["after"] else ""
        print(f"Back to before step {step['id']} ({moment(step['started'])}, {cut_to(headline(step), 70)}){more}")
    groups: dict[str, list[dict]] = {}
    whole = [action for action in found["actions"] if action["whole"]]
    for action in found["actions"]:
        if not action["whole"]:
            groups.setdefault("git" if in_git(action["path"]) else action["what"], []).append(action)
    for what in ("bring back", "remove", "change back", "permissions"):
        rows = groups.get(what, [])
        for row in rows[:ROWS]:
            size = f"  {amount(row['size'])}" if row["kind"] in "f" + UNITS and what[0] in "bc" else ""
            print(f"  {SIGNS[what]} {what:<11}  {name_of(row['path'], root)}{size}")
        if len(rows) > ROWS:
            print(f"    and {plural(len(rows) - ROWS, 'more path')} to {what}"
                  f"{' (--json lists all)' if what != 'permissions' else ''}")
    if "git" in groups:
        print("  ~ git: " + git_words([row["path"] for row in groups["git"]]))
    for action in whole:
        print(f"  ~ {action['what']:<11}  {name_of(action['path'], root)}: as a whole, with whatever any program wrote"
              " to it since")
    if found["kept"]:
        print("Stays as it is:")
        for path, why in found["kept"][:ROWS]:
            print(f"    {name_of(path, root)}: {why}")
        if len(found["kept"]) > ROWS:
            print(f"    and {plural(len(found['kept']) - ROWS, 'more path')}")
    if found["copies"]:
        shown = ", ".join(name_of(path, root) for path in found["copies"][:5])
        print(f"A copy is saved first of: {shown}" + (" and others" if len(found["copies"]) > 5 else ""))
    if found["trouble"]:
        print("Cannot be put back:")
        for path, why in found["trouble"][:ROWS]:
            print(f"    {name_of(path, root)}: {why}")
    for warning in found["warnings"]:
        print(f"Careful: {clear(warning)}")
    if found["running"]:
        print(f"Careful: step {', '.join(map(str, found['running']))} is still running and may write again.")


def git_words(paths: list[str]) -> str:
    """What a person knows of a repository's inside."""
    found = []
    for path in paths:
        inner = path.split(f"{os.sep}.git{os.sep}", 1)[1].replace(os.sep, "/")
        if inner.startswith("refs/heads/"):
            found.append(f"branch {inner[11:]}")
        elif inner.startswith("refs/tags/"):
            found.append(f"tag {inner[10:]}")
        elif inner in ("refs/stash", "logs/refs/stash"):
            found.append("the stash")
        elif inner == "HEAD":
            found.append("the checked out branch")
        elif inner == "index":
            found.append("the staging area")
        elif inner == "packed-refs":
            found.append("packed branches and tags")
        elif inner.startswith("worktrees/"):
            found.append(f"worktree {inner.split('/')[1]}")
        elif inner == "config":
            found.append("the settings")
    found = list(dict.fromkeys(found))
    rest = "" if found else plural(len(paths), "file")
    return clear(", ".join(found[:ROWS]) + (" and more" if len(found) > ROWS else "") + rest)


def print_done(done: dict) -> None:
    outside = sum(not in_git(action["path"]) for action in done["actions"])
    parts = [plural(outside, "path")] * bool(outside) + ["git"] * (outside < len(done["actions"]))
    print(f"\nDone in {done['seconds']:.2f} s: {' and '.join(parts)} put back. `nonslop undo redo` takes this back.")
    for saved in done["saved"]:
        print(f"Saved a copy of {name_of(saved['path'], done['root'])}: {clear(saved['copy'])}")
    replaced = done["replaced"]
    if replaced["count"]:
        print(f"What the undo replaced is in {clear(replaced['folder'])}, in case some of it was yours"
              + (f" (without {plural(replaced['left'], 'more file')}, which only `redo` brings back)"
                 if replaced["left"] else "") + ".")
    for note in done["notes"]:
        print(f"Note: {clear(note)}")


def clean(args: argparse.Namespace) -> int:
    if args.everything and not args.yes:
        if not at_terminal():
            raise Failed("nothing was changed: --everything forgets all steps and saved copies. Add --yes to do it.")
        if not confirm("Forget all recorded steps and saved copies? Nothing recorded so far can be undone then."):
            print("Nothing was changed.")
            return 1
    answer = call("clean", days=args.days, everything=args.everything)
    if args.json:
        print(json.dumps(answer, indent=2))
    else:
        print(f"Forgot {plural(answer['dropped'], 'step')}, freed {amount(answer['freed'])}."
              f" {plural(answer['left'], 'step')} left, {amount(answer['bytes'])}.")
    return 0


def gateway(args: argparse.Namespace) -> int:
    command = args.program[1:] if args.program[:1] == ["--"] else args.program
    if not command:
        sys.stderr.write("usage: nonslop undo gateway COMMAND ...\n")
        return 2
    import undo_gateway  # brings in ssl, which nothing else here needs

    call("holds")   # fails here, not at the first held request, when this project has no undo process

    def ask(name: str, **request: object) -> dict:
        try:
            return call(name, **request)
        except (Failed, undo_client.NoKeeper) as error:
            raise OSError(f"a request was not sent, because it could not be held: {error}") from error

    return undo_gateway.run(command, ask, undo_client.store_dir(undo_client.find_root(os.getcwd())))


def decide(args: argparse.Namespace) -> int:
    # Keeps an agent from saying yes in passing. One that sets out to can clear the variable and fake a terminal.
    if args.command == "approve" and (os.environ.get("CLAUDECODE") or not at_terminal()):
        raise Failed("approving is for a person: run this in a terminal of your own, outside the agent's session")
    if args.command == "approve":
        waiting = [hold for hold in call("holds")["holds"] if hold["id"] == args.hold and hold["state"] == "waiting"]
        if not waiting:
            raise Failed(f"no request is waiting under number {args.hold}; `nonslop undo holds` lists them")
        print_holds({"holds": waiting})
        if not confirm("This cannot be undone. Allow it once?"):
            print("It is still waiting.")
            return 1
    answer = call(args.command, hold=args.hold)
    if args.json:
        print(json.dumps(answer))
    else:
        print(f"Request {answer['hold']} is {answer['state']}."
              + (" It can run once within the next hour." if answer["state"] == "approved" else ""))
    return 0


if __name__ == "__main__":
    sys.exit(cmd_undo(sys.argv[1:]))
