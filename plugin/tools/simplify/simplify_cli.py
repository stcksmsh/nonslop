"""The simplify command: ranks code by how much it could shrink, rewrites it, and compares old with new."""
import argparse
import json
import math
import os
import sys
from pathlib import Path

import simplify_compare
import simplify_programs
import simplify_rank
import simplify_report
import simplify_rewrite
from simplify_compare import CannotRun, Options

EPILOG = """examples:
  nonslop simplify src --rank                     where could code go? uses no model
  nonslop simplify src --tests "pytest -q"        rewrite the most promising parts, one commit each, on a new branch
  nonslop simplify --check-only HEAD~1 HEAD       did the last commit change what the code does? uses no model
  nonslop simplify --check-only old.py new.py --report result.html
  nonslop simplify --check-only old.sh new.sh --run "sh {program}"

exit code: 0 fine, 1 a difference, a refusal, a failure or an early stop, 2 the command cannot run"""


def positive(text: str) -> float:
    value = float(text)
    if not value > 0:
        raise argparse.ArgumentTypeError("has to be more than 0")
    return value


def budget(text: str) -> float:
    return math.inf if text == "none" else positive(text)


def whole(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("has to be 1 or more")
    return value


def share(text: str) -> float:
    value = float(text)
    if not 0 <= value <= 1:
        raise argparse.ArgumentTypeError("has to be a share between 0 and 1")
    return value


def parser() -> argparse.ArgumentParser:
    found = argparse.ArgumentParser(
        prog="nonslop simplify", epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Makes code smaller without changing what it does: a model proposes, a comparison of old and new on "
                    "many generated inputs decides.")
    found.add_argument("path", nargs="?", type=Path, help="file or folder to simplify")
    what = found.add_argument_group("what to do (default: rewrite)").add_mutually_exclusive_group()
    what.add_argument("--rank", action="store_true", help="only list the parts that could shrink; no model")
    what.add_argument("--check-only", nargs=2, metavar=("OLD", "NEW"),
                      help="only compare two versions: files, folders, git revisions or REVISION:PATH; no model")
    rewriting = found.add_argument_group("rewriting")
    rewriting.add_argument("--max-parts", type=whole, default=5, metavar="N", help="parts to rewrite (default 5)")
    rewriting.add_argument("--only", action="append", default=[], metavar="NAME", help="only this function or class")
    rewriting.add_argument("--tries", type=whole, default=3, metavar="N", help="versions to ask for per part (default 3)")
    rewriting.add_argument("--budget-usd", type=budget, default=5.0, metavar="X",
                           help="stop asking once the model has cost this much, or gives no price; none for no limit (default 5)")
    rewriting.add_argument("--tests", metavar="COMMAND", help="the project's test command, run after each rewrite")
    rewriting.add_argument("--model", metavar="NAME", help="model to ask")
    comparing = found.add_argument_group("comparing")
    comparing.add_argument("--seconds", type=positive, default=60.0, metavar="S",
                           help="time to aim for when one file is compared; slow code takes longer (default 60)")
    comparing.add_argument("--min-caught", type=share, default=0.8, metavar="SHARE",
                           help="planted faults that have to be noticed before 'no difference' counts (default 0.8)")
    comparing.add_argument("--max-slowdown", type=positive, default=2.0, metavar="X",
                           help="how many times slower the new version may be (default 2)")
    comparing.add_argument("--strict", action="store_true",
                           help="differences on inputs of a type the code is not made for count too")
    comparing.add_argument("--digits", type=whole, metavar="N",
                           help="compare floats to N digits; exact without this (Python only)")
    comparing.add_argument("--ignore", action="append", default=[], metavar="KIND",
                           help="kind of difference to leave out, as named in the output (Python only)")
    comparing.add_argument("--run", metavar="TEMPLATE",
                           help="with --check-only: compare as programs, started like this; {program} is the file")
    comparing.add_argument("--seed", type=int, default=1, metavar="N", help="for other generated inputs (default 1)")
    where = found.add_argument_group("where the code runs")
    where.add_argument("--no-sandbox", action="store_true",
                       help="run it directly on this machine; only for code you would run here anyway")
    where.add_argument("--image", help="container image for the sandbox, with the packages the code needs")
    where.add_argument("--python", metavar="PROGRAM", help="Python to run the code with")
    out = found.add_argument_group("output")
    out.add_argument("--json", action="store_true", help="machine-readable output")
    out.add_argument("--report", type=Path, metavar="FILE", help="also write a report; .html for HTML, else Markdown")
    return found


def options(args: argparse.Namespace) -> Options:
    return Options(seconds=args.seconds, seed=args.seed, min_caught=args.min_caught, max_slowdown=args.max_slowdown,
                   strict=args.strict, digits=args.digits, ignore=tuple(args.ignore), python=args.python,
                   image=args.image, sandbox=not args.no_sandbox)


def progress(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def finish(args: argparse.Namespace, data: dict, text: str, page: simplify_report.Page) -> None:
    if args.report:
        simplify_report.save(page, args.report)
        progress(f"report written to {args.report}")
    print(json.dumps(data, indent=2) if args.json else text)


def rank(args: argparse.Namespace) -> int:
    root = simplify_compare.project_root(args.path)
    parts = simplify_rank.rank(root, args.path.resolve(), progress)
    finish(args, {"parts": [part.as_dict() for part in parts]}, simplify_report.ranking(parts),
           simplify_report.ranking_page(root.name, parts))
    return 0


def check(args: argparse.Namespace) -> int:
    old, new = args.check_only
    notes: list[str] = []

    def note(text: str) -> None:
        notes.append(text)
        progress(text)

    if args.no_sandbox:
        note("The code ran directly on this machine, without a sandbox (--no-sandbox).")
    if args.run:
        results = [simplify_programs.check(old, new, args.run, options(args), note, progress)]
    else:
        results = simplify_compare.check(old, new, options(args), note, progress)
    text = "\n\n".join(map(simplify_report.terminal, results)) or \
        "No Python, JavaScript or TypeScript file differs in code."
    finish(args, {"results": results, "notes": notes,
                  "findings": [finding for result in results for finding in simplify_report.findings(result)]},
           text, simplify_report.comparison_page(old, new, results, notes))
    return int(any(result["verdict"] != "no difference found" for result in results))


def rewrite(args: argparse.Namespace) -> int:
    root = simplify_compare.project_root(args.path)
    run = simplify_rewrite.Run(root, args.path.resolve(), options(args), simplify_rewrite.Choices(
        args.max_parts, args.tries, args.budget_usd, tuple(args.only), args.tests, args.model), progress, progress)
    run.go()
    data = run.as_dict()
    outcomes = {each["outcome"] for each in data["attempts"]}
    decide = [each for each in data["attempts"] if each["outcome"] == "decide"]
    findings = [finding for each in decide for finding in simplify_report.findings(each["result"])]
    finish(args, {**data, "findings": findings}, simplify_report.run_text(data), simplify_report.run_page(data))
    return int(bool(data["stopped"] or outcomes & {"decide", "failed"} or outcomes == {"refused"}))


def cmd_simplify(argv: list[str]) -> int:
    try:
        args = parser().parse_args(argv)
    except SystemExit as stop:
        return int(stop.code or 0)
    wrong = "give a file or folder to simplify, or --check-only OLD NEW" if not args.path and not args.check_only else \
        "--check-only takes no further path" if args.path and args.check_only else \
        "--run needs --check-only" if args.run and not args.check_only else \
        f"{args.path} does not exist" if args.path and not args.path.exists() else ""
    if wrong:
        print(f"nonslop simplify: {wrong}. See nonslop simplify --help", file=sys.stderr)
        return 2
    try:
        code = rank(args) if args.rank else check(args) if args.check_only else rewrite(args)
        sys.stdout.flush()
        return code
    except BrokenPipeError:  # the reader, such as `head`, has seen enough; without this Python complains at exit
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except CannotRun as error:
        print(f"nonslop simplify: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(cmd_simplify(sys.argv[1:]))
