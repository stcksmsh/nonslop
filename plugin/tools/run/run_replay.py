"""`nonslop run replay`: what does a change cost that is really accepted? Measured on the repository's own merged changes.

  nonslop run replay build --out <folder> --key <file>     make the tasks and seal the newest third
  nonslop run replay run <folder> --setup <setup> ...      say what trying them would cost at most; --spend starts it
  nonslop run replay score <folder>                        dollars per accepted change, failed attempts included

A task is the repository as it was before a merged change, what was asked for as an issue said it before the work, and
the tests that came with the change. An attempt is given only the first two. It is accepted when it ended by itself
with a result and the project then passes the hidden tests, which run in a sandbox.
Setups: `run` (this command), `plain` (one agent, no plugin), `workflow` (the coordinator skill, in a project with a
.nonslop.toml), or `<name>=<command>`, which is run in the repository with the request's file in REPLAY_REQUEST and the
dollars it may use in REPLAY_BUDGET, and may end by printing {"cost_usd": <number>}.
"""

import argparse
import contextlib
import json
import math
import os
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

import run_seal
import run_state
import run_tasks
import run_tree
from gates import ending_signals
from nonslop_config import ConfigError, load_config, write_json
from run_model import contract, duration, end_leftovers, models, program_missing
from run_project import Stop, open_project
from run_publish import owner_merges

RUN = [sys.executable, str(Path(__file__).resolve().parent / "run_cli.py")]
NO_REQUEST = "no text from before the work says what was asked for"
SEALED_SHARE = 3  # one task in three, the newest
KNOWN = ("run", "plain", "workflow")
PLACE = "NONSLOP_REPLAY_PLACE"  # marks every process of an attempt
TURNS = {"plain": 200, "workflow": 500}
PLAIN = """Make the change below in this repository, with tests, and check that the project's tests pass. Work until it is \
done: nobody can answer questions. Leave the result in the working directory; committing is not needed.

"""
WORKFLOW = """/nonslop:coordinator

You are the coordinator of this project, and the owner's goal is below. Nobody can answer questions. There is no GitHub \
here: origin is a repository on this machine, so there are no pull requests and no CI. Do every other step as always, \
with builders, `slice verify` and a fresh review. Once a slice is verified and reviewed, merge its branch into the local \
branch `main` in this checkout and push it. You are done when `main` holds the whole goal.

"""


def parser() -> argparse.ArgumentParser:
    out = argparse.ArgumentParser(prog="nonslop run replay", description=__doc__, allow_abbrev=False,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    steps = out.add_subparsers(dest="step", required=True, metavar="build|run|score")
    build = steps.add_parser("build", help="make tasks from merged changes", allow_abbrev=False)
    build.add_argument("--out", metavar="FOLDER", help="where the tasks go, outside the repository")
    build.add_argument("--key", metavar="FILE", help="where the new key to the sealed third goes: not with the tasks")
    build.add_argument("--list", action="store_true", help="only show which changes would do; runs and writes nothing")
    build.add_argument("--from", dest="source", default="", metavar="SOURCE",
                       help="`history` for the commits of the base branch, or a JSON file of pull requests; default: GitHub "
                            "where origin is there, else history")
    build.add_argument("--base", metavar="BRANCH", help="the branch the changes were merged into")
    build.add_argument("--newest", type=int, metavar="N", help="only look at the newest N changes")
    build.add_argument("--test", metavar="CMD", help="the command that judges; `{tests}` stands for the hidden test files "
                                                     "(default: the project's own checks)")
    build.add_argument("--prepare", metavar="CMD", help="run before it with access to package registries, e.g. `npm ci`")
    build.add_argument("--own-text", action="store_true",
                       help="where no issue says what was asked for, take the text of the change itself. It is written after "
                            "the work and may tell how it was done")
    build.add_argument("--timeout", type=float, default=900, metavar="SECONDS", help="for one run of the tests (default 900)")
    run = steps.add_parser("run", help="let setups try the tasks", allow_abbrev=False)
    run.add_argument("folder")
    run.add_argument("--setup", action="append", default=[], metavar="SETUP", help="what tries the tasks; may be given more than once")
    run.add_argument("--tasks", type=int, default=10, metavar="N", help="how many tasks, the newest first (default 10)")
    run.add_argument("--each", type=float, default=5.0, metavar="USD", help="the most one attempt may cost (default 5)")
    run.add_argument("--spend", type=float, metavar="USD", help="start, and stop before all attempts in this folder together could pass this sum")
    run.add_argument("--sealed", action="store_true", help="use the sealed tasks; every opening is written down")
    run.add_argument("--key", metavar="FILE", help="the key to them")
    run.add_argument("--model", action="append", default=[], metavar="[ROLE=]NAME", help="as for `nonslop run`")
    run.add_argument("--check", action="append", default=[], metavar="CMD", help="a check the setup `run` is given")
    score = steps.add_parser("score", help="what the attempts came to", allow_abbrev=False)
    score.add_argument("folder")
    score.add_argument("--json", action="store_true")
    return out


def cmd_replay(argv: list[str]) -> int:
    options = parser()
    args = options.parse_args(argv)
    sums = [value for name in ("each", "spend", "timeout") if (value := getattr(args, name, None)) is not None]
    if not all(value > 0 and math.isfinite(value) for value in sums):
        options.error("--each, --spend and --timeout take a number above 0")
    if any(count is not None and count < 1 for count in (getattr(args, "tasks", 1), getattr(args, "newest", 1))):
        options.error("--tasks and --newest take a number of 1 or more")
    if args.step == "build" and not args.list and not (args.out and args.key):
        options.error("build takes --out <folder> and --key <file>, or --list to look first")
    if args.step == "run":
        if wrong := wrong_setups(args.setup) or ("--sealed takes --key <file>" if args.sealed and not args.key else ""):
            options.error(wrong)
        try:
            models(args.model)
        except ValueError as error:
            options.error(str(error))
    try:
        run_tree.environment()
        with ending_signals():
            return {"build": build, "run": attempts, "score": score}[args.step](args)
    except (Stop, run_state.Busy) as stop:
        print(f"nonslop run replay: {stop}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted. What was finished is kept; the same command goes on from there.", file=sys.stderr)
        return 130


def wrong_setups(setups: list[str]) -> str:
    if not setups:
        return "name what tries the tasks, for example --setup run --setup plain"
    names = [setup.partition("=")[0] for setup in setups]
    if len(set(names)) < len(names):
        return "two setups have the same name"
    for setup in setups:
        name, equals, command = setup.partition("=")
        if equals and (name in KNOWN or not command.strip() or not re.fullmatch(r"[\w.-]+", name)):
            return f"a setup of your own is <name>=<command>, with a name other than {', '.join(KNOWN)}; got {setup!r}"
        if not equals and name not in KNOWN:
            return f"there is no setup `{name}`: use {', '.join(KNOWN)} or <name>=<command>"
    return ""


def say(text: str) -> None:
    print(text, flush=True)


# ---------------------------------------------------------------- build

def build(args: argparse.Namespace) -> int:
    project = open_project(Path.cwd(), args.base, [args.test] if args.test else None)
    main, ref = project.main, project.base_ref
    changes = run_tasks.merged(main, project.base, ref, args.source)[-(args.newest or 0):]
    left_out: dict[str, int] = {}
    usable, dropped = [], 0
    for change in changes:
        why = run_tasks.unusable(main, ref, change)
        if not why:
            change["text"], change["from"], fewer = run_tasks.request_of(main, change, args.own_text)
            why, dropped = "" if change["text"] else NO_REQUEST, dropped + fewer
        if why:
            left_out[why] = left_out.get(why, 0) + 1
        else:
            usable.append(change)
    say(f"{len(changes)} merged changes on {ref}, {len(usable)} may make a task")
    if run_tree.must(["rev-parse", "--is-shallow-repository"], main).strip() == "true":
        say("  note: this copy holds only the latest history, so older changes are left out. For all: git fetch --unshallow")
    if left_out.get(NO_REQUEST):
        say(f"  note: {left_out[NO_REQUEST]} name no issue whose text is known to be older than the work on them. To use the text "
            "of the change itself there, which is written after the work and may tell how it was done: --own-text")
    if own := sum(change["from"] == run_tasks.OWN_WORDS for change in usable):
        say(f"  note: {own} have their own text as the request. It was written after the work and may tell how it was done")
    if dropped:
        say(f"  note: {dropped} comments on issues are left out, because they were written or edited after the work began")
    if args.list:
        for change in usable:
            say(f"  {change['merged_at'][:10]}  #{change['number']}  {change['title']}")
        tell_left_out(left_out)
        return 0

    out, key = Path(args.out).expanduser().resolve(), Path(args.key).expanduser().resolve()
    if (out / "tasks.json").exists():
        raise Stop(f"{out} holds tasks already. Tasks are not changed once made: give another folder")
    if out.is_relative_to(main):
        raise Stop("an agent that works in the repository must not come across the tasks: give a folder outside it")
    run_seal.check_key_place(key, out, main)
    setup = [project.judged_by["commands"][name] for name in project.judged_by.get("verify", {}).get("setup", [])]
    how = {"test": args.test or joined(project.commands()), "timeout": args.timeout, "prepare": args.prepare or joined(setup)}
    if not how["test"]:
        raise Stop("no test command found. Name it with --test '<command>'")
    say(f"Checking each: its tests must fail before the change and pass after it\n  tests: {how['test']}"
        + (f"\n  first: {how['prepare']}" if how["prepare"] else ""))
    tasks, answers = [], {}
    for number, (change, hidden, why) in enumerate(checked(main, usable, how, out), 1):
        # Nothing about why a test failed is shown: the newest of these are about to be sealed.
        say(f"  {number}/{len(usable)}  #{change['number']}  {why or 'a task'}")
        if why:
            left_out[why] = left_out.get(why, 0) + 1
            continue
        name = f"{'pr' if 'ask' in change else 'change'}-{change['number']}"
        tasks.append({"id": name, "title": change["title"], "merged_at": change["merged_at"], "request": change["text"],
                      "request_from": change["from"], "start": run_tree.commit_of(main, f"{change['commit']}^1")})
        answers[name] = hidden
    tell_left_out(left_out)
    if len(tasks) < SEALED_SHARE:
        raise Stop(f"{len(tasks)} usable tasks are too few to seal a third of them and try the rest")
    sealed = [task["id"] for task in tasks[-math.ceil(len(tasks) / SEALED_SHARE):]]
    digest = run_seal.seal(out, key, {name: answers[name] for name in sealed})
    write_json(out / "open.json", {name: held for name, held in answers.items() if name not in sealed})
    write_json(out / "tasks.json", {"repository": str(main), "how": how, "made": time.strftime("%Y-%m-%d"),
                                    "sealed_sha256": digest, "left_out": left_out, "comments_left_out": dropped,
                                    "tasks": [{**task, "sealed": task["id"] in sealed} for task in tasks]})
    (out / "checked.jsonl").unlink(missing_ok=True)
    say(f"\n{len(tasks)} tasks in {out}\n  open     {len(tasks) - len(sealed)}, for building and trying out\n"
        f"  sealed   {len(sealed)}, the newest: {tasks[-len(sealed)]['merged_at'][:10]} and later\n"
        f"  hash     {digest}\n  key      {key}\nKeep the key away from whoever works on the setups.")
    return 0


def joined(commands: list[str]) -> str:
    return " && ".join(f"({command})" for command in commands) if len(commands) > 1 else "".join(commands)


def tell_left_out(left_out: dict[str, int]) -> None:
    if left_out:
        say("Left out:\n" + "\n".join(f"  {count:4}  {why}" for why, count in sorted(left_out.items(), key=lambda x: -x[1])))


def checked(main: Path, changes: list[dict], how: dict, out: Path):
    """Each change with its hidden tests and why it makes no task. This may take hours, so it goes on where it stopped."""
    out.mkdir(parents=True, exist_ok=True)
    known = {(line["commit"], json.dumps(line["how"])): line["why"] for line in lines(out / "checked.jsonl")}
    for change in changes:
        hidden = run_tasks.answer(main, change["commit"])
        why = known.get((change["commit"], json.dumps(how)))
        if why is None:
            why = run_tasks.proves_nothing(main, hidden, how)
            append(out / "checked.jsonl", {"commit": change["commit"], "how": how, "why": why})
        yield change, hidden, why


def lines(path: Path) -> list[dict]:
    """The entries of a file that is only appended to. A line cut short by a crash is passed over."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines() if path.is_file() else ():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def append(path: Path, entry: dict) -> None:
    whole = not path.is_file() or path.read_bytes()[-1:] in (b"", b"\n")
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(("" if whole else "\n") + json.dumps(entry) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


# ---------------------------------------------------------------- run

def load(folder: str) -> tuple[Path, dict]:
    path = Path(folder).expanduser().resolve()
    try:
        return path, json.loads((path / "tasks.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise Stop(f"{path} holds no finished tasks ({error}). Make them with: nonslop run replay build") from None


def history(folder: Path) -> list[dict]:
    """One entry per attempt. One that was cut off has no `outcome` and no cost: it cost something nobody knows."""
    found: dict[int, dict] = {}
    for line in lines(folder / "attempts.jsonl"):
        found.setdefault(line["attempt"], {}).update(line)
    return list(found.values())


def counted(attempt: dict) -> bool:
    """Whether the setup had its chance. What the machine or the login broke says nothing about it."""
    return attempt.get("outcome") in ("accepted", "refused")


def attempts(args: argparse.Namespace) -> int:
    folder, data = load(args.folder)
    with run_state.Run(folder, {}).held():
        return try_tasks(args, folder, data)


def price(attempt: dict) -> float:
    """What an attempt cost at most: one that was cut off, or made a call without a price, the most it was allowed."""
    return max(attempt["each"], attempt.get("cost_usd", 0.0)) if attempt.get("unpriced", True) else attempt["cost_usd"]


def config_at(source: Path, commit: str) -> dict | None:
    code, text = run_tree.git(["show", f"{commit}:.nonslop.toml"], source)[:2]
    try:
        return tomllib.loads(text) if code == 0 else None
    except tomllib.TOMLDecodeError:
        return {}


def out_of_reach(folders: list[Path]) -> tuple[list[str], str]:
    """What to put before a command so that it finds `folders` empty and sees no process but its own, or why that is not
    possible here. The second `unshare` gives up the right to undo the first."""
    folders = [folder for folder in folders if not any(folder != other and folder.is_relative_to(other) for other in folders)]
    hide = " && ".join(['mount -t tmpfs tmpfs "$1" && shift'] * len(folders))
    try:
        prefix = ["unshare", "--user", "--map-root-user", "--mount", "--pid", "--fork", "--kill-child", "--mount-proc", "--",
                  "sh", "-c", f"{hide} && exec unshare --user --map-user={os.getuid()} --map-group={os.getgid()} -- \"$@\"", "sh",
                  *map(str, folders)]
        done = subprocess.run([*prefix, "ls", "-A", *map(str, folders)], cwd="/", capture_output=True, text=True, timeout=30,
                              check=False)
    except (AttributeError, OSError, subprocess.TimeoutExpired) as error:  # Windows has no user numbers
        return [], str(error)
    empty = not [line for line in done.stdout.splitlines() if line and not line.endswith(":")]
    return (prefix, "") if done.returncode == 0 and empty else ([], done.stderr.strip()[-200:] or "the folders could still be read")


def try_tasks(args: argparse.Namespace, folder: Path, data: dict) -> int:
    source, chosen = Path(data["repository"]), sorted(args.model)
    tasks = [task for task in data["tasks"] if task["sealed"] == args.sealed][-args.tasks:]
    earlier = history(folder)
    done = {(entry["task"], entry["setup"], tuple(entry["models"])) for entry in earlier if counted(entry)}
    # Task by task, so that a budget that runs out leaves setups that tried the same ones.
    wanted = [(task, setup) for task in reversed(tasks) for setup in args.setup if (task["id"], setup, tuple(chosen)) not in done]
    if not all(run_tree.commit_of(source, task["start"]) for task in tasks):
        raise Stop(f"the repository the tasks were made from is not at {source} any more, or has lost their commits")
    for setup, unfit, why in (("workflow", lambda config: config is None, "the project had no .nonslop.toml yet"),
                              ("run", lambda config: owner_merges(config or {}),
                               "the project leaves merging to its owner, whom a replay cannot ask")):
        out = [pair for pair in wanted if pair[1] == setup and unfit(config_at(source, pair[0]["start"]))]
        wanted = [pair for pair in wanted if pair not in out]
        if out:
            say(f"{len(out)} tasks are not for `{setup}`: {why}")
    kind = "sealed" if args.sealed else "open"
    if not wanted:
        say(f"Nothing is left to try with these {len(tasks)} {kind} tasks. See: nonslop run replay score {args.folder}")
        return 0
    spent = sum(map(price, earlier))
    most = len(wanted) * args.each
    say(f"{len(wanted)} attempts: {len({task['id'] for task, _ in wanted})} {kind} tasks, setups "
        f"{', '.join(setup.partition('=')[0] for setup in args.setup)}\n  at most ${args.each:.2f} each, ${most:.2f} together"
        + (f"\n  on top of up to ${spent:.2f} for the attempts already made in this folder" if spent else ""))
    if args.spend is None:
        say(f"Nothing was started. This asks a paid model: to start it, add --spend {math.ceil(spent + most)} (or a smaller sum "
            "to stop at)")
        return 1
    if why := program_missing():
        raise Stop(why)
    contract()
    if not run_tasks.boxed("true", folder, 60)[0]:
        raise Stop("the sandbox works, but could not run a plain command in the tasks' folder")
    for entry in earlier:  # what attempts that were killed left behind
        if "outcome" not in entry and Path(entry["place"]).name.startswith("replay-"):
            end_leftovers(entry["place"], PLACE, Path(entry["place"]))
            shutil.rmtree(entry["place"], ignore_errors=True)
    trees = [line.removeprefix("worktree ") for line in run_tree.must(["worktree", "list", "--porcelain"], source).splitlines()
             if line.startswith("worktree ")]
    args.hide, why = out_of_reach([folder, *(tree for tree in map(Path, trees) if tree.is_dir())])
    if why:
        say(f"  note: agents with a shell could read the answers in {folder} and the repository at {source}: they cannot be "
            f"kept out of reach here ({why})")
    if args.sealed:
        hidden = run_seal.unseal(folder, Path(args.key).expanduser(), data["sealed_sha256"], " ".join(args.setup))
    else:
        hidden = json.loads((folder / "open.json").read_text(encoding="utf-8"))
    last = max((entry["attempt"] for entry in earlier), default=0)
    for number, (task, setup) in enumerate(wanted, 1):
        if spent + args.each > args.spend + 1e-9:
            say(f"\nStopped before attempt {number} of {len(wanted)}: up to ${spent:.2f} of ${args.spend:.2f} is spent, and one "
                f"more may cost ${args.each:.2f}. To go on from here, give the same command with a higher --spend")
            return 1
        say(f"\n{number}/{len(wanted)}  {task['id']} with {setup.partition('=')[0]}: {task['title']}")
        entry = attempt(folder, source, task, hidden[task["id"]], setup, args, data["how"], last + number)
        spent += price(entry)
        say(f"  {entry['outcome']}: {' '.join(entry['why'].split())[:300] or 'the hidden tests pass'}\n  {'cost unknown, at most ' if entry['unpriced'] else ''}"
            f"${price(entry):.2f}, {duration(entry['seconds'])}")
        if entry["outcome"] == "broken":
            raise Stop("the attempt says nothing about the setup and will be made again. Put this right, then give the "
                       f"same command: {' '.join(entry['why'].split())}")
    say("")
    return score(args)


def attempt(folder: Path, source: Path, task: dict, hidden: dict, setup: str, args: argparse.Namespace, how: dict,
            number: int) -> dict:
    """Let one setup try one task in a folder of its own, judge what it left, and write both down."""
    log = folder / "attempts.jsonl"
    with tempfile.TemporaryDirectory(prefix="replay-", ignore_cleanup_errors=True) as place:
        entry = {"attempt": number, "task": task["id"], "sealed": task["sealed"], "setup": setup, "models": sorted(args.model),
                 "each": args.each, "place": place, "hidden": bool(args.hide), "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        append(log, entry)
        repo = run_tasks.cut(source, task["start"], Path(place) / "project")
        request = Path(place) / "request.txt"
        request.write_text(task["request"], encoding="utf-8")
        (Path(place) / "gh").mkdir()
        started, before = time.monotonic(), dict(os.environ)
        os.environ.clear()
        os.environ.update(shut_off(before, Path(place)))
        if args.hide and setup in KNOWN:
            os.environ["NONSLOP_MODEL_CMD"] = f"{shlex.join(args.hide)} {before.get('NONSLOP_MODEL_CMD') or 'claude'}"
        try:
            result = SETUPS.get(setup, own_command)(repo, request, setup, args)
        finally:
            os.environ.clear()
            os.environ.update(before)
            end_leftovers(place, PLACE, Path(place))
        result = {"why": "", "first": None, "unpriced": False, "turns": 0, **result, "seconds": round(time.monotonic() - started, 1)}
        # Written down before the judging, which can fail too: this much is known and paid for.
        append(log, {"attempt": number, "cost_usd": result["cost_usd"], "unpriced": result["unpriced"]})
        run_tree.must(["add", "-A"], repo)
        (folder / f"attempt-{number}.diff").write_text(run_tree.must(["diff", "--cached", "--binary", task["start"]], repo),
                                                       encoding="utf-8")
        if result["outcome"] == "ended":
            passes, said = run_tasks.judge(repo, hidden, how)
            result["outcome"] = "accepted" if passes else "refused"
            result["why"] = "" if passes else "the hidden tests fail"
            # What a sealed test says would give it away.
            if not passes and not task["sealed"]:
                (folder / f"attempt-{number}.log").write_text(said, encoding="utf-8")
    append(log, {"attempt": number, **result})
    return {**entry, **result}


def shut_off(env: dict[str, str], place: Path) -> dict[str, str]:
    """The environment of an attempt: none of the logins that lead to GitHub, nothing that names the repository
    the task is from, and git only for repositories on this machine. The network itself stays open, because the model is on it."""
    kept = {name: value for name, value in env.items() if not name.startswith(("GH_", "GITHUB_", "GIT_"))
            and name not in ("SSH_AUTH_SOCK", "SSH_ASKPASS", "CLAUDECODE", "CLAUDE_PROJECT_DIR", "PWD", "OLDPWD")}
    return {**kept, "GH_CONFIG_DIR": str(place / "gh"), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "file", "GIT_TERMINAL_PROMPT": "0", PLACE: str(place)}


# Each takes the repository, the file with the request, its own name and the options, and gives {outcome, cost_usd, ...}:
# "ended" to be judged, "refused" for giving up, "broken" when it had no chance.

def with_run(repo: Path, request: Path, setup: str, args: argparse.Namespace) -> dict:
    more = [part for name, values in (("--model", args.model), ("--check", args.check)) for value in values for part in (name, value)]
    # Not through a pipe: progress goes on to the terminal, and the state it writes says more than its output.
    done = subprocess.run([*RUN, str(request), "--merge", "--budget", str(args.each), "--json", *more], cwd=repo,
                          stdout=subprocess.PIPE, text=True, check=False)
    try:
        config = (load_config(repo) or ({},))[0]
    except ConfigError:
        config = {}
    runs = run_state.load_all(config, repo)
    try:
        said = json.loads(done.stdout)
    except json.JSONDecodeError:
        said = {}
    if not runs:
        return {"outcome": "broken", "why": said.get("reason") or f"it ended with code {done.returncode}", "cost_usd": 0.0}
    calls, data = runs[-1].calls(), runs[-1].data
    cost = run_state.totals(calls)
    per_change = [[call["role"] for call in calls if call.get("slice") == item["slug"]] for item in data["slices"]]
    why = data.get("reason", "") or "; ".join(question["text"].splitlines()[0] for question in said.get("questions", []))
    broken = "the model could not be asked" in why or not said
    outcome = "ended" if done.returncode == 0 else "broken" if broken else "refused"
    return {"outcome": outcome, "why": why, "cost_usd": cost["cost_usd"], "unpriced": bool(cost["calls_without_a_price"]),
            "turns": cost["turns"], "roles": {role: part["cost_usd"] for role, part in cost["by_role"].items()},
            "first": bool(per_change) and all(roles == ["builder", "reviewer"] for roles in per_change)}


def asked(prompt: str, repo: Path, args: argparse.Namespace, turns: int, tools: list[str], trusted: bool = False) -> dict:
    """One agent that does the whole task in one go."""
    ask, model_error = contract()
    name = models(args.model)["builder"] if args.model or os.environ.get("NONSLOP_MODEL") else None
    outcome, why = "ended", ""
    try:
        answer = ask(prompt, cwd=repo, tools=tools, max_turns=turns, model=name, max_usd=args.each, timeout=4 * 3600,
                     **({"trusted": True} if trusted else {}))
    except model_error as error:
        # Out of turns or money it had its chance; without an answer it had none.
        answer, why = getattr(error, "answer", None), str(error)
        outcome = "refused" if re.search(r"used all .*turns|cost cap|no answer within", why) else "broken"
    cost = answer.cost_usd if answer else 0.0  # a price that is missing arrives as 0 too
    return {"outcome": outcome, "why": why, "cost_usd": cost, "unpriced": not cost,
            "turns": answer.turns if answer else 0}


def plain(repo: Path, request: Path, setup: str, args: argparse.Namespace) -> dict:
    return asked(PLAIN + request.read_text(encoding="utf-8"), repo, args, TURNS[setup],
                 ["Read", "Grep", "Glob", "Edit", "Write", "Bash"])


def workflow(repo: Path, request: Path, setup: str, args: argparse.Namespace) -> dict:
    """The way of working the coordinator skill describes, with a repository on this machine as its origin."""
    origin = repo.parent / "origin.git"
    run_tree.must(["clone", "-q", "--bare", str(repo), str(origin)], repo.parent)
    run_tree.must(["remote", "add", "origin", str(origin)], repo)
    run_tree.must(["fetch", "-q", "origin"], repo)
    run_tree.must(["remote", "set-head", "origin", "main"], repo)
    return asked(WORKFLOW + request.read_text(encoding="utf-8"), repo, args, TURNS[setup],
                 ["Read", "Grep", "Glob", "Edit", "Write", "Bash", "Agent", "Skill", "SendMessage"], trusted=True)


def own_command(repo: Path, request: Path, setup: str, args: argparse.Namespace) -> dict:
    done = subprocess.run([*args.hide, "sh", "-c", setup.partition("=")[2]], cwd=repo, stdout=subprocess.PIPE, text=True, check=False,
                          env={**os.environ, "REPLAY_REQUEST": str(request), "REPLAY_BUDGET": str(args.each)})
    cost = None
    with contextlib.suppress(json.JSONDecodeError, KeyError, TypeError, IndexError, ValueError):
        said = float(json.loads(done.stdout.strip().splitlines()[-1])["cost_usd"])
        cost = said if 0 <= said < math.inf else None
    return {"outcome": "refused" if done.returncode else "ended", "cost_usd": cost or 0.0, "unpriced": cost is None,
            "why": f"it ended with code {done.returncode}" if done.returncode else ""}


SETUPS = {"run": with_run, "plain": plain, "workflow": workflow}


# ---------------------------------------------------------------- score

def score(args: argparse.Namespace) -> int:
    folder, data = load(args.folder)
    entries = history(folder)
    rows = []
    for sealed in (False, True):
        for setup, names in dict.fromkeys((entry["setup"], tuple(entry["models"])) for entry in entries if entry["sealed"] == sealed):
            mine = [entry for entry in entries if (entry["sealed"], entry["setup"], tuple(entry["models"])) == (sealed, setup, names)]
            rows.append(row(sealed, setup, names, mine))
    if getattr(args, "json", False):
        print(json.dumps({"tasks": len(data["tasks"]), "openings": run_seal.openings(folder), "setups": rows}, indent=2))
        return 0
    if not rows:
        say(f"No attempts yet. Start with: nonslop run replay run {args.folder} --setup run --setup plain")
        return 1
    for sealed, title in ((False, "Open tasks (seen while the setups were built)"), (True, "Sealed tasks")):
        if part := [found for found in rows if found["sealed"] == sealed]:
            say(title)
            for found in part:
                say(told(found))
            if len({tuple(found["tried"]) for found in part}) > 1:
                say("  These setups did not try the same tasks, so their numbers do not compare.")
    say(f"Accepted: it ended with a result and the hidden tests pass. Failed attempts are in the cost.\n"
        f"Not measured: whether a change needed a later fix. The sealed tasks were opened {run_seal.openings(folder)} time(s).")
    return 0


def row(sealed: bool, setup: str, names: tuple[str, ...], entries: list[dict]) -> dict:
    tried = [entry for entry in entries if counted(entry)]
    accepted = [entry for entry in tried if entry["outcome"] == "accepted"]
    cost = sum(entry.get("cost_usd", 0.0) for entry in entries)
    most = sum(map(price, entries))
    first = [entry["first"] for entry in tried if entry.get("first") is not None]
    return {"sealed": sealed, "setup": setup, "models": list(names), "tried": sorted(entry["task"] for entry in tried),
            "accepted": len(accepted), "cost_usd": round(cost, 6),
            "at_most_usd": round(most, 6),
            "usd_per_accepted": round(cost / len(accepted), 6) if accepted else None,
            "at_most_usd_per_accepted": round(most / len(accepted), 6) if accepted else None,
            "passed_first_time": sum(first) if first else None,
            "median_seconds": statistics.median(entry["seconds"] for entry in tried) if tried else None,
            "cut_off_or_broken": len(entries) - len(tried),
            "answers_in_reach": sum(not entry.get("hidden") for entry in entries),
            "without_a_price": sum(entry.get("unpriced", True) for entry in entries)}


def told(found: dict) -> str:
    tries = len(found["tried"])
    most = "at most " if found["without_a_price"] else ""
    each = found["at_most_usd_per_accepted"]
    out = [f"  {found['setup']}" + (f" ({', '.join(found['models'])})" if found["models"] else ""),
           f"    accepted             {found['accepted']} of {tries}",
           f"    cost                 {most}${found['at_most_usd']:.2f}",
           "    per accepted change  " + ("none was accepted" if each is None else f"{most}${each:.2f}")]
    if found["passed_first_time"] is not None:
        out.append(f"    first time           {found['passed_first_time']} of {tries} passed checks and review without a second try")
    if tries:
        out.append(f"    time                 {duration(found['median_seconds'])} (median)")
    if found["without_a_price"]:
        out.append(f"    but                  {found['without_a_price']} attempt(s) with calls of unknown cost, each counted at its cap; "
                   f"${found['cost_usd']:.2f} is known")
    if found["answers_in_reach"]:
        out.append(f"    but                  {found['answers_in_reach']} attempt(s) could read the answers on this machine")
    if found["cut_off_or_broken"]:
        out.append(f"    also                 {found['cut_off_or_broken']} cut off or broken, not counted as tried; their cost is in the sum")
    return "\n".join(out)
