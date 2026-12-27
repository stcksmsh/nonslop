"""`nonslop run`: from a request to a checked, reviewed branch that is ready to merge.

  nonslop run "<what you want changed>"      also: an issue number or link, a file, or `-` for standard input
  nonslop run --list <file>                  one request per line
  nonslop run --resume [run]                 go on with a run that stopped; the latest one when none is named
  nonslop run --answer "<text>"              answer the question a run is waiting on, and go on
  nonslop run --status                       the last runs and what they wait for
  nonslop run replay build|run|score         measure setups on the repository's own merged changes

A program does the coordinating: it plans the change into slices, gives a model only what each one needs to know, runs
the project's checks, sends back what failed, has a fresh reviewer read the result, and writes down every step and its
cost. Nothing is pushed or merged unless --pr or --merge says so.
Exit 0 every change is ready; 1 it stopped or waits for you; 2 usage error.
"""

import argparse
import contextlib
import json
import math
import os
import shutil
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "scripts")]

import run_engine
import run_input
import run_report
import run_state
import run_tree
from done_check import non_github_origin
from gates import ending_signals
from nonslop_config import ConfigError, load_config, main_root, read_json
from run_model import Caller, Job, OverBudget, contract, end_leftovers, models, program_missing
from run_project import Project, Stop, open_project

BUDGET = 10.0
USAGE = (__doc__ or "").split("\n\n")[1]


def parser() -> argparse.ArgumentParser:
    out = argparse.ArgumentParser(prog="nonslop run", description=__doc__, usage="\n" + USAGE,
                                  formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    out.add_argument("request", nargs="*", help=argparse.SUPPRESS)
    out.add_argument("--list", metavar="FILE", help="take one request per line from FILE")
    out.add_argument("--check", action="append", default=[], metavar="CMD",
                     help="a command every change has to pass; may be given more than once")
    out.add_argument("--budget", type=float, metavar="USD",
                     help=f"the most the whole run may cost, by the prices the model program reports (default {BUDGET:g})")
    out.add_argument("--base", metavar="BRANCH", help="the branch to build on (default: the repository's main branch)")
    out.add_argument("--pr", action="store_true", default=None, help="push each finished change and open a pull request")
    out.add_argument("--merge", action="store_true", default=None,
                     help="merge each finished change, after its pull request's CI passed where there is an origin")
    out.add_argument("--model", action="append", default=[], metavar="[ROLE=]NAME",
                     help="the model for every role, or for one of planner, builder, strong, reviewer")
    out.add_argument("--resume", nargs="?", const="", metavar="RUN", help="go on with a run")
    out.add_argument("--answer", metavar="TEXT", help="answer a run's question: an option's number, its text or your own words")
    out.add_argument("--about", metavar="NAME", help="which question --answer is for, when there are several")
    out.add_argument("--status", action="store_true", help="show the last runs")
    out.add_argument("--json", action="store_true", help="print the result as JSON; progress goes to standard error")
    return out


def cmd_run(argv: list[str]) -> int:
    if argv[:1] == ["replay"] and (len(argv) == 1 or argv[1] in ("build", "run", "score", "-h", "--help")):
        from run_replay import cmd_replay
        return cmd_replay(argv[1:])
    options = parser()
    args = options.parse_args(argv)
    going_on = args.resume is not None or args.answer is not None
    if wrong := misuse(args, going_on):
        options.error(wrong)
    out = sys.stdout
    with contextlib.redirect_stdout(sys.stderr) if args.json else contextlib.nullcontext():
        try:
            run_tree.environment()
            if args.status:
                return status(args.json, out)
            run, job = (again if going_on else begin)(args)
            code = drive(run, job, args)
        except Stop as stop:
            if args.json:
                print(json.dumps({"status": "stopped", "reason": str(stop)}), file=out)
            print(f"nonslop run: {stop}", file=sys.stderr)
            return 1
        except run_state.Busy as busy:
            print(f"nonslop run: {busy}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(run_report.result(run), indent=2), file=out)
        else:
            print(run_report.final(run, run.data["base_ref"]), flush=True)
        return code


def misuse(args: argparse.Namespace, going_on: bool) -> str:
    """What is wrong with the way it was called, or ""."""
    if args.budget is not None and not (args.budget > 0 and math.isfinite(args.budget)):
        return "--budget takes a sum in dollars above 0"
    try:
        models(args.model)
    except ValueError as error:
        return str(error)
    if args.status:
        return "--status takes no request" if args.request or args.list or going_on else ""
    if going_on:
        if args.request or args.list:
            return "a run that goes on already has its request: leave it out, or start a new run without --resume"
        if args.base or args.check:
            return "--base and --check are settled when a run starts: start a new run to change them"
        return "--about goes with --answer" if args.about and args.answer is None else ""
    if args.about:
        return "--about goes with --answer"
    if bool(args.request) == bool(args.list):
        return "say what you want changed, for example: nonslop run \"add a --json flag to the export command\"" + (
            " (either as text or with --list, not both)" if args.list else "")
    return ""


def say(text: str) -> None:
    print(text, flush=True)


# ---------------------------------------------------------------- starting and going on

def begin(args: argparse.Namespace) -> tuple[run_state.Run, Callable[[], Job]]:
    """A new run. Everything that can be wrong without a model is found before anything is written or paid for."""
    say("Looking at the repository")
    project = open_project(Path.cwd(), args.base, args.check)
    requests = run_input.listed(args.list, project.main) if args.list else [run_input.one(" ".join(args.request), project.main)]
    os.chdir(project.main)  # the slice machinery reads the repository it stands in
    options = {"budget": args.budget or BUDGET, "pr": bool(args.pr), "merge": bool(args.merge), "models": args.model,
               "checks": args.check}
    allowed(project, options)
    if why := program_missing():
        raise Stop(why)
    contract()
    texts = {request["text"] for request in requests}
    for old in run_state.load_all(project.config, project.main):
        if left_over(old) and any(request["text"] in texts for request in old.data["requests"]):
            project.notes.append(f"an earlier run of the same request is not finished: {run_report.command(old)}")
    title = " ".join(requests[0]["text"].splitlines()[0].lstrip("# ").split())[:100]
    run = run_state.create(project.config, project.main, {
        "title": title + (f" (and {len(requests) - 1} more)" if len(requests) > 1 else ""), "base": project.base,
        "base_ref": project.base_ref, "options": options, "status": "running", "requests": requests, "slices": []})

    def ready() -> Job:
        say(f"Run {run.id}\n  builds on {project.base_ref} at {project.base_sha[:9]}\n"
            f"  checks: {'; '.join(project.commands()) or 'slop checks and scope only'}\n  budget: ${options['budget']:.2f}")
        for note in [*project.notes, *(request["note"] for request in requests if request.get("note"))]:
            say(f"  note: {note}")
        return Job(project, run, Caller(run, models(options["models"]), options["budget"], say), say)
    return run, ready


def left_over(run: run_state.Run) -> bool:
    """Whether a run still has something open."""
    return any(not (request.get("planned") or request.get("dropped")) for request in run.data["requests"]) or any(
        item["stage"] not in run_engine.OVER for item in run.data["slices"])


def known_runs() -> list[run_state.Run]:
    main = main_root(Path.cwd())
    if main is None:
        raise Stop(f"{Path.cwd()} is not in a git repository")
    try:
        found = load_config(Path.cwd())
    except ConfigError as error:
        raise Stop(str(error)) from None
    return run_state.load_all(found[0] if found else {}, main)


def chosen(args: argparse.Namespace) -> run_state.Run:
    """The run to go on with: the one named, else the latest with something open that --answer can be about."""
    runs = known_runs()
    if args.resume:
        named = [run for run in runs if run.id == args.resume] or [run for run in runs if args.resume in run.id]
        if len(named) != 1:
            raise Stop(f"`{args.resume}` names {len(named) or 'no'} run{'s' if named else ''}. See: nonslop run --status")
        return named[0]
    open_ones = sorted((run for run in runs if left_over(run)), key=lambda run: run.data["updated"])
    if args.answer is not None:
        open_ones = [run for run in open_ones if run_engine.open_questions(run.data)]
        if len(open_ones) > 1:
            raise Stop("more than one run waits for an answer. Say which with --resume <run>:\n"
                       + "\n".join(f"  {run.id}  {run.data['title']}" for run in open_ones))
    if not open_ones:
        raise Stop("no run waits for an answer" if args.answer is not None else
                   "there is no run to go on with. See: nonslop run --status")
    return open_ones[-1]


def again(args: argparse.Namespace) -> tuple[run_state.Run, Callable[[], Job]]:
    run = chosen(args)

    def ready() -> Job:
        run.data = read_json(run.folder / "state.json")  # another process may have worked on it until just now
        options = run.data["options"]
        options |= {key: value for key, value in (("budget", args.budget), ("pr", args.pr), ("merge", args.merge)) if value}
        options["models"] = [*options["models"], *args.model]
        project = open_project(Path.cwd(), run.data["base"], options["checks"])
        os.chdir(project.main)
        allowed(project, options)
        job = Job(project, run, Caller(run, models(options["models"]), options["budget"], say), say)
        say(f"Going on with {run.id}: {run.data['title']}")
        if stopped := end_leftovers(run.id):
            say(f"  ended {stopped} model program(s) the last try left behind")
        run.data |= {"status": "running", "reason": "", "over_budget": False, "base_ref": project.base_ref}
        run_tree.drop_tree(project.main, run.data.get("base_tree", ""))
        if args.answer is not None:
            give_answer(job, args.answer, args.about)
        run_engine.look_again(job)
        return job
    return run, ready


def give_answer(job: Job, text: str, about: str | None) -> None:
    asked = dict(run_engine.open_questions(job.run.data))
    if not asked:
        raise Stop("this run asks nothing. Go on with it without --answer")
    if about is None and len(asked) > 1:
        raise Stop(f"this run asks {len(asked)} questions. Say which one with --about: {', '.join(asked)}")
    holder = asked.get(about) if about else next(iter(asked.values()))
    if holder is None:
        raise Stop(f"nothing is asked about `{about}`. There is a question about: {', '.join(asked)}")
    try:
        run_engine.answer(job, holder, text)
    except ValueError as error:
        raise Stop(f"{error}. The question was:\n" + "\n".join(run_report.asking(holder["question"]))) from None


def allowed(project: Project, options: dict) -> None:
    """Whether --pr and --merge can and may be done here; said before the money is spent."""
    if not (options["pr"] or options["merge"]):
        return
    if not project.base_ref.startswith("origin/"):
        if options["pr"]:
            raise Stop(f"--pr needs `{project.base}` on origin as it is here: push it first, or leave --pr out")
        return
    if elsewhere := non_github_origin(project.main):
        raise Stop(f"--pr and --merge work with GitHub, and origin is {elsewhere}. Leave them out and push the branch yourself")
    if shutil.which("gh") is None:
        raise Stop("--pr and --merge take GitHub's `gh` program, which is not installed")
    policy = project.judged_by.get("merge", {}).get("coordinator", "auto")
    if options["merge"] and policy == "ask" and os.environ.get("CLAUDECODE"):
        raise Stop('this project leaves merging to its owner ([merge] coordinator = "ask"): use --pr')


# ---------------------------------------------------------------- the run itself

def drive(run: run_state.Run, ready: Callable[[], Job], args: argparse.Namespace) -> int:
    """Take the run as far as it goes, and leave it so that it can go on whatever ends this."""
    started, data = time.monotonic(), run.data
    before = data.get("seconds", 0)
    with run.held(), ending_signals():
        try:
            job = ready()
            run.save()
            run_engine.advance(job)
            while not args.json and ask_here(job):
                run_engine.advance(job)
            run.data["status"] = run_report.state(run)
        except OverBudget as stop:
            run.data |= {"status": "stopped", "reason": str(stop), "over_budget": True}
        except Stop as stop:
            run.data |= {"status": "stopped", "reason": str(stop)}
        except (KeyboardInterrupt, SystemExit) as ended:
            end_leftovers(run.id)
            run.data |= {"status": "stopped", "reason": "it was interrupted"}
            print(f"\nInterrupted. What was done is kept. To go on: {run_report.command(run)}", file=sys.stderr, flush=True)
            raise SystemExit(130 if isinstance(ended, KeyboardInterrupt) else ended.code) from None
        finally:
            run.data["seconds"] = before + time.monotonic() - started
            run.save()
    return 0 if run.data["status"] == "done" else 1


def ask_here(job: Job) -> bool:
    """Put the open questions to whoever sits at the terminal. Whether one was answered."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    answered = False
    for _, holder in run_engine.open_questions(job.run.data):
        print("\n" + "\n".join(run_report.asking(holder["question"])))
        while holder.get("question"):
            try:
                text = input("  Your answer (just Enter: later): ").strip()
            except EOFError:
                text = ""
            if not text:
                break
            try:
                run_engine.answer(job, holder, text)
                answered = True
            except ValueError as error:
                print(f"  {error}")
    return answered


def status(as_json: bool, out: TextIO) -> int:
    runs = known_runs()
    if as_json:
        print(json.dumps([run_report.result(run) for run in runs], indent=2), file=out)
    else:
        print(run_report.overview(runs))
    return 0


if __name__ == "__main__":
    sys.exit(cmd_run(sys.argv[1:]))
