#!/usr/bin/env python3
"""nonslop prove: looks for bugs in a change and shows each one with a program that fails because of it."""
import argparse
import importlib
import json
import os
import shlex
import shutil
import signal
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "sandbox")]

import model
import prove_report
import prove_stack
import prove_target
from prove_review import DEPTHS, Review
from prove_run import Bench, clean
from prove_store import Fatal, Meter, Usage, digest, model_choice, opened, read_json, write_json

sandbox = importlib.import_module("sandbox")

STOPPED = "it was stopped"
EPILOG = """\
examples:
  nonslop prove                      the current branch against the default branch
  nonslop prove --dirty              the same, with changes that are not committed yet
  nonslop prove main..my-branch      a range
  nonslop prove 123                  pull request 123 of this repository (needs `gh`)
  nonslop prove 123 --post           the same, and write the result on the pull request

Proofs run in a sandbox without a network and without your files. A stopped review goes on where it was when
you give the same command again. Exit code: 0 no bug was shown, 1 a bug was shown or the review did not finish, 2 wrong
command, 130 stopped with Ctrl-C."""


def _positive(text: str) -> float:
    value = float(text)
    if not 0 < value < float("inf"):
        raise ValueError
    return value


_positive.__name__ = "amount"  # argparse says "invalid amount value"


def arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="nonslop prove", description=__doc__.partition(": ")[2] if __doc__ else "",
                                     epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", nargs="?", help="a range, a branch, or a pull request's number or address")
    parser.add_argument("--dirty", action="store_true", help="include changes that are not committed")
    parser.add_argument("--depth", choices=DEPTHS, default="normal", help="how many readers and attempts (default: normal)")
    parser.add_argument("--max-cost", type=_positive, default=10, metavar="USD",
                        help="stop before the model costs more than about this much at API list prices (default: 10)")
    parser.add_argument("--max-minutes", type=_positive, metavar="N", help="stop after this time")
    parser.add_argument("--model", help="the model to use, as `claude --model` takes it")
    parser.add_argument("--jobs", type=int, default=4, metavar="N", help="model calls at the same time (default: 4)")
    parser.add_argument("--allow-host", action="append", default=[], metavar="HOST",
                        help="let the installation of packages reach this host too")
    parser.add_argument("--fresh", action="store_true", help="start again and forget an earlier review of this change")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="print the result as JSON")
    output.add_argument("--markdown", action="store_true", help="print the result as Markdown for a pull request")
    parser.add_argument("--post", action="store_true", help="write the result as a comment on the pull request")
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("--jobs must be at least 1")
    return args


def on_signal(meter: Meter, say: Callable[[str], None]) -> None:
    """Ctrl-C ends the review in order: what is done is kept and shown. A second one ends the program at once."""
    def stop(number: int, _frame: object) -> None:
        signal.signal(number, signal.default_int_handler if number == signal.SIGINT else signal.SIG_DFL)
        meter.stop(STOPPED)
        say("stopping; press Ctrl-C again to end at once")
        threading.Thread(target=keep_ending, daemon=True).start()

    def keep_ending() -> None:
        while True:  # a call may just have been starting
            model.stop_all()
            sandbox.stop_all()
            time.sleep(0.5)

    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, stop)


def _check_tools() -> str:
    """The sandbox's name. Says what is missing before anything is spent."""
    program = shlex.split(os.environ.get("NONSLOP_MODEL_CMD") or "claude")[0]
    if shutil.which(program) is None:
        raise Fatal(f"`{program}` is not installed. Install Claude Code (https://claude.com/claude-code), then run `claude` once "
                    "and log in.")
    try:
        return sandbox.backend()
    except sandbox.SandboxUnavailable as e:
        raise Fatal(f"This runs a stranger's code only in a sandbox, and there is none here. {e}") from None


def _view(target: prove_target.Target, folder: Path) -> Path:
    """Both versions of the project as plain files."""
    view = folder / "view"
    kept = read_json(folder / "view.json")
    if kept is None:
        sandbox.remove_tree(view)
        kept = {"links": sorted({link for side, commit in (("head", target.head), ("base", target.base))
                                 for link in prove_target.export(target, commit, view / side)})}
        write_json(folder / "view.json", kept)
    if kept["links"]:
        target.notes.append(f"Links that lead out of the project were left out: {', '.join(kept['links'][:10])}")
    return view


def review(args: argparse.Namespace, target: prove_target.Target, folder: Path, say: Callable[[str], None]) -> dict:
    backend, began = _check_tools(), time.monotonic()
    view = _view(target, folder)
    files = prove_target.changes(target)
    if not files:
        raise Fatal("The two versions are the same, so there is nothing to review.")
    stacks = {}
    for side, names in (("head", [file.path for file in files]), ("base", [file.old_path for file in files])):
        stacks[side], left_out = prove_stack.detect(view / side, names)
        if left_out and side == "head":
            target.notes.append(f"This change touches many projects. These were not installed: {', '.join(left_out)}")
    if not stacks["head"]:
        target.notes.append("No package manager's file (such as package.json or pyproject.toml) was found for the changed files, "
                            "so nothing was installed.")
    meter = Meter(folder, args.max_cost, args.max_minutes, args.model)
    if meter.spent:
        say(f"going on with an earlier review, which cost ${meter.spent:.2f} so far")
    bench = Bench(folder, view, stacks, meter, say, tuple(args.allow_host))
    run = Review(target, files, view, bench, meter, say, args.depth, args.jobs)
    before = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}
    on_signal(meter, say)
    try:
        stopped = run.run()
    except sandbox.SandboxUnavailable as e:
        raise Fatal(f"The sandbox stopped working: {e}") from None
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
    report = prove_report.build(run, stopped, time.monotonic() - began, backend, args.depth)
    if not stopped:
        bench.clear()  # it can be gigabytes, and a finished review does not need it again
    return report


def _show(args: argparse.Namespace, report: dict, proofs: Path) -> None:
    if args.json:
        print(json.dumps(report, indent=2))
    elif args.markdown:
        print(prove_report.markdown(report), end="")
    else:
        print(prove_report.terminal(report, proofs, min(shutil.get_terminal_size((100, 24)).columns, 110)))


def _made_with(args: argparse.Namespace) -> str:
    """Everything beside the change that a result depends on. This program's own text is part of it: it has the prompts."""
    program = [path.read_text(encoding="utf-8") for path in sorted(HERE.glob("*.py"))]
    box = sorted(item for item in os.environ.items() if item[0].startswith("NONSLOP_SANDBOX"))
    return digest(args.depth, model_choice(args.model), args.allow_host, box, program)


def cmd_prove(argv: list[str]) -> int:
    args = arguments(argv)
    began = time.monotonic()

    def say(text: str) -> None:
        minutes, seconds = divmod(int(time.monotonic() - began), 60)
        # One write, so that lines of several threads do not mix.
        print(f"[{minutes:02}:{seconds:02}] {clean(text)}\n", end="", file=sys.stderr, flush=True)

    try:
        target = prove_target.find(Path.cwd(), args.what, args.dirty)
        if args.post and not target.pull:
            print("nonslop prove: --post needs a pull request: give its number or address.", file=sys.stderr)
            return 2
        say(f"reviewing {target.label}")
        with opened(target.key, args.fresh) as folder:
            wanted = _made_with(args)
            kept = read_json(folder / "report.json")
            if kept and kept["options"] == wanted and kept["report"]["complete"]:
                report = kept["report"]
                say("this change was reviewed before and here is the result; use --fresh to review it again")
            else:
                report = review(args, target, folder, say)
                write_json(folder / "report.json", {"options": wanted, "report": report})
            prove_report.save_proofs(report, folder / "proofs")
            _show(args, report, folder / "proofs")
        if args.post and report["stopped"] == STOPPED:
            say("not written to the pull request, because the review was stopped")
        elif args.post:
            address = prove_report.post(target, prove_report.markdown(report))
            say(f"written to {address}" if address else "not written to the pull request: a finished review is there already, and "
                "this one is not finished")
    except Fatal as e:
        print(f"nonslop prove: {e}", file=sys.stderr)
        return 2 if isinstance(e, Usage) else 1
    except KeyboardInterrupt:
        print("nonslop prove: stopped. The same command goes on from here.", file=sys.stderr)
        return 130
    if not report["complete"]:
        say("the same command goes on from here" + (", with a higher --max-cost" if "spending limit" in report["stopped"] else ""))
        if report["stopped"] == STOPPED:
            return 130
    shown = any(prove_report.group(finding) in prove_report.SHOWN for finding in report["findings"])
    return 1 if shown or not report["complete"] else 0


if __name__ == "__main__":
    sys.exit(cmd_prove(sys.argv[1:]))
