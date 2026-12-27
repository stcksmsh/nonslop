"""`nonslop queue`: gets finished changes onto the main branch together, and runs only the tests a change can affect.

The commands are described in docs/tools/queue.md. Exit codes: 0 fine, 1 something failed or was set aside, 2 a
command that cannot be understood, 130 interrupted.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [folder for folder in (str(HERE), str(HERE.parents[1] / "scripts")) if folder not in sys.path]

import ci_wait
import gates
import hubq
import mergeq
import passes
import replay
import testpick
from nonslop_config import CONFIG_NAME, git_out, load_config, main_root, worktree_root

LAND_TRIES = 3
JUDGES = (".github", CONFIG_NAME)  # what decides how CI tests a branch
REASONS_SHOWN = 10


class Project:
    """Where a command runs: the checkout, its settings, and the records, opened first of all because that takes
    the signing key out of the environment."""

    def __init__(self, runs_tests: bool) -> None:
        cwd = Path.cwd()
        top = worktree_root(cwd)
        if top is None:
            raise mergeq.QueueError("this is not a git repository")
        self.config, self.root = load_config(cwd) or ({}, top)
        self.settings = testpick.Settings.of(self.config)
        self.folder = testpick.store_folder(self.config, cwd)
        self.store, self.no_key = passes.open_store(self.folder, runs_tests)

    def runner(self, settings: testpick.Settings) -> testpick.Runner:
        return testpick.Runner(self.root, settings, self.store, testpick.scratch_of(self.config), self.no_key)

    def logs(self) -> Path:
        return self.folder / "logs" / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"


def say(text: str) -> None:
    """Progress goes to stderr, so that stdout holds the answer alone."""
    print(text, file=sys.stderr, flush=True)


def as_json(value: object) -> None:
    print(json.dumps(value, indent=2))


# ---------------------------------------------------------------- the merge queue

def _named(repo: mergeq.Repo, name: str) -> mergeq.Change:
    if name.removeprefix("#").isdigit():
        return hubq.change_of(repo, int(name.removeprefix("#")))
    name = name.removeprefix("origin/")
    if not (sha := repo.branch_head(name)):
        raise mergeq.QueueError(f"there is no branch `{name}` here or on origin")
    if not repo.commit_of(sha) and git_out(["fetch", "-q", "origin", name], repo.root, 120)[0] != 0:
        raise mergeq.QueueError(f"cannot fetch `{name}` from origin")
    if name == repo.base:
        raise mergeq.QueueError(f"`{name}` is the main branch")
    return mergeq.Change(name, sha, git_out(["log", "-1", "--format=%s", sha], repo.root)[1])


def _unsaved(repo: mergeq.Repo, change: mergeq.Change) -> str:
    where = None if change.pr else repo.checkout_of(change.name)
    if where and git_out(["status", "--porcelain"], where)[1]:
        return f"  note: {where} has uncommitted changes, which are not part of it"
    return ""


def cmd_add(project: Project, args: argparse.Namespace) -> int:
    repo = mergeq.Repo(Path.cwd(), project.config, args.base)
    names = list(args.names)
    if args.github:
        repo.base_sha(fetch=True)
        waiting = [f"#{number}" for number in hubq.approved_pulls(repo)]
        if not waiting:
            print(f"no open pull request into {repo.base} is approved at its newest commit")
        names += waiting
    elif not names:
        code, here = git_out(["symbolic-ref", "--short", "-q", "HEAD"], Path.cwd())
        if code != 0:
            raise mergeq.QueueError("no branch is checked out here: name one")
        names = [here]
    refused = 0
    for name in names:
        try:
            change = _named(repo, name)
            how = repo.add(change)
        except mergeq.QueueError as error:
            print(f"not added: {error}")
            refused += 1
            continue
        print(f"{change.name} {how}: {change.sha[:9]} {change.title}".rstrip())
        if note := _unsaved(repo, change):
            print(note)
    return 1 if refused else 0


def cmd_list(project: Project, args: argparse.Namespace) -> int:
    changes = mergeq.Repo(Path.cwd(), project.config, args.base).waiting()
    if args.json:
        as_json([asdict(change) for change in changes])
    elif not changes:
        print("the queue is empty: `nonslop queue add <branch>` puts a finished branch in it")
    else:
        for change in changes:
            print(f"{'set aside' if change.aside else 'waiting':9}  {change.name}  {change.sha[:9]}  {change.title}  "
                  f"(added {testpick.ago(change.added)})")
            _print_why(change)
    return 0


def _print_why(change: mergeq.Change) -> None:
    if why := change.aside or change.flaky:
        print(f"    {why}")
    if change.log:
        print(f"    log: {change.log}")


def cmd_remove(project: Project, args: argparse.Namespace) -> int:
    wanted = {f"#{name}" if name.isdigit() else name.removeprefix("origin/") for name in args.names}
    with mergeq.Repo(Path.cwd(), project.config, args.base).editing() as changes:
        missing = wanted - {change.name for change in changes}
        changes[:] = [change for change in changes if change.name not in wanted]
    for name in sorted(wanted):
        print(f"{name}: {'was not in the queue' if name in missing else 'removed'}")
    return 1 if missing else 0


def cmd_run(project: Project, args: argparse.Namespace) -> int:
    if args.merge and os.environ.get("CLAUDECODE"):
        raise mergeq.QueueError("only the owner merges, and this shell belongs to a Claude Code session. For the owner to "
                                f"run in their own terminal:\n  nonslop queue {args.words}")
    repo = mergeq.Repo(Path.cwd(), project.config, args.base)
    with repo.running():
        run = _run(repo, args)
    if run is None:
        if args.json:
            as_json({"ready": [], "aside": []})
        else:
            print("the queue is empty: `nonslop queue add <branch>` puts a finished branch in it")
        return 0
    if args.json:
        as_json(asdict(run))
    else:
        _show(repo, run, args)
    return 1 if run.aside or run.flaky or run.trouble or not (run.ready or run.already) else 0


def _run(repo: mergeq.Repo, args: argparse.Namespace) -> mergeq.Run | None:
    if args.github:
        repo.base_sha(fetch=True)
        for number in hubq.approved_pulls(repo):
            try:
                repo.add(hubq.change_of(repo, number))
            except mergeq.QueueError as error:
                say(f"not added: {error}")
    run = _attempt(repo, args)
    for _ in range(LAND_TRIES - 1):
        if run is None or not run.again:
            return run
        say(f"{run.again} while the changes were tested: testing them again")
        run = _attempt(repo, args)
    if run and run.again:
        run.trouble = (f"{run.again}, and something moved during each of {LAND_TRIES} runs, so nothing was "
                       + ("merged" if args.merge else "decided"))
        run.ready, run.commit = [], ""
    return run


def _attempt(repo: mergeq.Repo, args: argparse.Namespace) -> mergeq.Run | None:
    base_sha = repo.base_sha(fetch=True)
    changes = [change for change in repo.waiting() if change.into in ("", repo.base)]
    if not changes:
        return None
    config = repo.base_config(base_sha)
    prefix = testpick.Settings.of(config).branch_prefix
    if args.ci:
        check, what = hubq.ci_check(repo, prefix, args.timeout, args.interval, say), "the repository's CI"
    else:
        check, what = mergeq.local_check(repo, config, args.cmd)

    def problem(change: mergeq.Change) -> str:
        if why := hubq.problem(repo, change, args.merge) if change.pr else repo.outdated(change):
            return why
        if own := args.ci and repo.git("diff", "--name-only", "--no-renames", f"{base_sha}...{change.sha}", "--", *JUDGES):
            return f"it changes {own.split()[0]}, so with --ci it would decide how it is tested: test it with the gates"
        lacks = repo.unproven(change, config)
        return f"not ready: {'; '.join(lacks)}" if lacks else ""

    say(f"testing on {repo.base} {base_sha[:9]} with: {what}")
    combiner = mergeq.Combiner(repo, base_sha, check, args.method == "squash", say)
    return mergeq.prepare(repo, changes, combiner, prefix, problem, args.merge)


def _show(repo: mergeq.Repo, run: mergeq.Run, args: argparse.Namespace) -> None:
    names = ", ".join(change.name for change in run.ready)
    for change in run.already:
        print(f"already in {run.base}: {change.name}")
    for change in run.aside:
        print(f"set aside: {change.name}")
        _print_why(change)
    for change in run.flaky:
        print(f"still waiting: {change.name}")
        _print_why(change)
    if run.landed:
        print(f"merged into {run.base}{' on origin' if repo.origin else ''}: {names}")
        pulls = [str(change.pr) for change in run.ready if change.pr]
        if args.method == "squash" and pulls:  # a merge commit has the pull request's own commit in it, a squash has not
            print("GitHub cannot tell that these pull requests are in, and shows them as open. To close them:")
            for number in pulls:
                print(f"  {shlex.join(['gh', 'pr', 'close', number, '--comment', f'Merged as part of {run.commit}'])}")
    elif run.ready:
        print(f"ready: {names}")
    print(f"{run.tests} combination(s) tested in {run.seconds:.0f} s")
    if run.trouble:
        print(f"stopped: {run.trouble}")
    elif run.ready and not run.landed:
        onto = (["git", "push", "origin", f"{run.commit}:refs/heads/{run.base}"] if repo.origin else
                ["git", "merge", "--ff-only", run.branch])
        where = "" if repo.origin else f", with {run.base} checked out"
        print(f"{run.base} is unchanged. The tested result is the local branch {run.branch} ({run.commit[:9]}).\n"
              f"To put exactly that on {run.base}{where}:\n  {shlex.join(onto)}\n"
              f"Or test and merge in one go:\n  nonslop queue {args.words} --merge")


# ---------------------------------------------------------------- test choice

def _chosen(project: Project, args: argparse.Namespace) -> testpick.Settings:
    """The [queue] table, with what the command line says on top. Asking for this command is asking for the choice,
    so where the table says nothing of it, it is on."""
    table = {"select": "only", "reuse": True, **project.config.get("queue", {})}
    for name, value in (("tests", args.tests), ("run", args.run), ("select", args.select), ("jobs", args.jobs)):
        if value is not None:
            table[name] = value
    return testpick.Settings.of({"queue": table})


def _line(one: testpick.Result) -> str:
    took = f"  {one.seconds:.1f} s" if one.result in ("pass", "fail") else ""
    return f"{one.result.upper() if one.result == 'fail' else one.result:4}  {one.unit}{took}  ({one.why})"


def cmd_test(project: Project, args: argparse.Namespace) -> int:
    settings = _chosen(project, args)
    if not settings.tests:
        print("nonslop queue test: which files are tests, and how is one run? Say it once in .nonslop.toml:\n\n"
              f"{testpick.EXAMPLE}\nor on the command line:\n\n"
              "  nonslop queue test --tests 'tests/test_*.py' --run 'python3 {test}'", file=sys.stderr)
        return 2
    mergeq.keep(project.folder)
    runner = project.runner(settings)
    if args.plan:
        return _plan(project, runner, args)
    report = runner.run(args.full, project.logs(), (lambda one: say(_line(one))) if args.json else
                        (lambda one: print(_line(one), flush=True)))
    if args.json:
        as_json({**asdict(report), "ok": report.ok})
        return 0 if report.ok else 1
    for one in report.results:
        if one.result == "fail":
            print(f"\n--- {one.unit}: {'; '.join(one.notes)}\n{one.log}")
    print(f"\n{report.summary()}")
    for line in report.disagreements:
        print(f"DISAGREEMENT {line}")
    for one in report.results:
        for note in one.notes if one.result == "pass" else ():
            print(f"{one.unit}: {note}")
    if report.trusted:
        print(f"used on your word ([queue].trust), not watched: {', '.join(report.trusted)}")
    if report.unrecorded:
        print(report.unrecorded)
    return 0 if report.ok else 1


def _plan(project: Project, runner: testpick.Runner, args: argparse.Namespace) -> int:
    plan, why_full = runner.plan(args.full)
    if args.json:
        as_json({"full": why_full, "tests": [{"unit": one.unit, "run": one.result != "skip", "why": one.why,
                                              "last_seconds": seconds} for one, seconds in plan]})
        return 0 if plan else 1
    for one, _ in plan:
        print(f"{one.result or 'run':4}  {one.unit}  ({one.why})")
    skipped = [seconds for one, seconds in plan if one.result]
    print(f"\n{len(plan) - len(skipped)} of {len(plan)} would run, {len(skipped)} would be skipped"
          + (f" ({sum(skipped):.0f} s when they last ran)" if skipped else "") + (f"; {why_full}" if why_full else ""))
    if project.no_key:
        print(project.no_key)
    return 0 if plan else 1


# ---------------------------------------------------------------- recorded passes

def cmd_passes(project: Project, args: argparse.Namespace) -> int:
    store, action = project.store, args.action
    if project.no_key and action != "forget":
        raise mergeq.QueueError(project.no_key)
    if action in ("export", "import", "forget") and not args.what:
        raise mergeq.QueueError(f"`nonslop queue passes {action}` needs a {'test' if action == 'forget' else 'file'}")
    if action != "list" and action != "export":
        mergeq.keep(project.folder)
    remote = args.what or "origin"
    if action == "export":
        print(f"{passes.export_file(store, Path(args.what))} pass(es) written to {args.what}")
    elif action == "import":
        return _taken(*passes.import_file(store, Path(args.what)), args.what)
    elif action == "push":
        print(f"{passes.push_ref(store, project.root, remote)} pass(es) shared at {passes.REF} of {remote}")
    elif action == "pull":
        added, refused, sha = passes.pull_ref(store, project.root, remote)
        if not sha:
            print(f"{remote} has no shared passes yet: `nonslop queue passes push {remote}` starts them")
            return 0
        return _taken(added, refused, remote)
    elif action == "forget":
        return _forget(store, args.what)
    else:
        _list(store, args.json)
    return 0


def _taken(added: int, refused: int, where: str) -> int:
    print(f"{added} new pass(es) from {where}")
    if refused:
        print(f"{refused} entry(ies) refused: not signed with this machine's {passes.KEY_NAME}, or changed since")
    return 1 if refused else 0


def _list(store: passes.Store, machine: bool) -> None:
    newest: dict[str, dict] = {}
    for record in sorted(store.all(), key=lambda record: record["when"]):
        newest[record["unit"]] = record
    always = store.note("always") or {}
    if machine:
        as_json([{"unit": unit, "when": record["when"], "seconds": record["seconds"], "tree": record["tree"],
                  "facts": len(record["facts"]), "always_runs": always.get(unit) or next(iter(record["doubts"].values()), "")}
                 for unit, record in sorted(newest.items())])
        return
    for unit, record in sorted(newest.items()):
        why = always.get(unit) or next(iter(record["doubts"].values()), "")
        print(f"{unit}  passed {testpick.ago(record['when'])} in {record['seconds']:.1f} s, "
              + (f"always runs: {why}" if why else f"uses {len(record['facts'])} paths"))
    if not newest:
        print("no pass is recorded yet: `nonslop queue test` records them")


def _forget(store: passes.Store, unit: str) -> int:
    always = store.note("always") or {} if store.key else {}
    known = store.path(unit).exists() or unit in always
    store.path(unit).unlink(missing_ok=True)
    if unit in always:
        store.note("always", {name: why for name, why in always.items() if name != unit})
    print(f"{unit}: {'forgotten, so it runs next time' if known else 'nothing was recorded'}")
    return 0 if known else 1


# ---------------------------------------------------------------- the replay report

def cmd_replay(project: Project, args: argparse.Namespace) -> int:
    settings = _chosen(project, args)
    if not settings.tests:
        raise mergeq.QueueError("replay needs to know the tests: set [queue].tests and run, or give --tests and --run")
    if project.no_key:
        raise mergeq.QueueError(project.no_key)
    mergeq.keep(project.folder)
    changes = replay.look(project.root, settings, project.store, args.last)
    checked = replay.sample(project.root, settings, project.store, project.folder,
                            mergeq.outside(main_root(project.root) or project.root, "replay"), testpick.scratch_of(project.config),
                            args.sample, args.minutes, say) if args.sample else []
    if args.json:
        as_json({"asked": args.last, "changes": [asdict(change) for change in changes],
                 "checked": [asdict(one) for one in checked]})
    else:
        _show_replay(args.last, changes, checked)
    return 1 if any(one.wrong for one in checked) else 0


def _show_replay(asked: int, changes: list[replay.Past], checked: list[replay.Checked]) -> None:
    for change in changes:
        print(f"{change.sha[:9]}  {len(change.skipped):3} of {change.tests:3} could be left out  {change.title}")
    total, skipped = sum(change.tests for change in changes), sum(len(change.skipped) for change in changes)
    print(f"\n{len(changes)} merged change(s)"
          + (f" ({asked} asked for; this clone has no more history)" if len(changes) < asked else "")
          + f": {skipped} of {total} test runs could have been left out"
          + (f", {100 * skipped / total:.0f}%" if total else "")
          + ".\nThis goes by what each test uses today; nothing was run for it.")
    if found := replay.reasons(changes):
        print("\nWhat made tests run most often:")
        for why, count in found[:REASONS_SHOWN]:
            print(f"  {count:5}  {why}")
    if checked:
        print(f"\nReally run, {len(checked)} change(s), every test each time:")
    for one in checked:
        print(f"{one.sha[:9]}  {one.predicted} of {one.tests} predicted to pass ({one.saved:.0f} of {one.seconds:.0f} s); "
              f"wrong: {', '.join(one.wrong) or 'none'}; other failures: {', '.join(one.failed) or 'none'}  {one.title}")


# ---------------------------------------------------------------- the command line

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nonslop queue", description="Merge queue, test choice and recorded passes. "
                                     "Nothing reaches the main branch without --merge.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name: str, does: str, run: Callable[[Project, argparse.Namespace], int]) -> argparse.ArgumentParser:
        found = commands.add_parser(name, help=does, description=does[0].upper() + does[1:] + ".")
        found.set_defaults(call=run)
        return found

    add = command("add", "put finished branches (or pull requests: 12) in the queue; without a name, this branch", cmd_add)
    add.add_argument("names", nargs="*", metavar="BRANCH")
    add.add_argument("--github", action="store_true", help="also every open pull request approved at its newest commit")
    listing = command("list", "show the queue", cmd_list)
    remove = command("remove", "take changes out of the queue", cmd_remove)
    remove.add_argument("names", nargs="+", metavar="BRANCH")
    run = command("run", "test the waiting changes together and set aside the ones that break", cmd_run)
    run.add_argument("--cmd", default="", metavar="COMMAND", help="test with this instead of the project's gates")
    run.add_argument("--github", action="store_true", help="first add every approved pull request")
    run.add_argument("--ci", action="store_true", help="test with the repository's CI, on a branch pushed for it")
    run.add_argument("--timeout", type=float, default=3600, metavar="S", help="how long to wait for CI (3600)")
    run.add_argument("--interval", type=float, default=20, metavar="S", help="how often to look at CI (20)")
    run.add_argument("--merge", action="store_true", help="owner only: then move the main branch to the tested result")
    run.add_argument("--method", choices=("merge", "squash"), default="merge", help="how changes are combined (merge)")
    test = command("test", "run the tests a change can affect", cmd_test)
    test.add_argument("--full", action="store_true", help="leave nothing out")
    test.add_argument("--plan", action="store_true", help="only say what would run, and why")
    old = command("replay", "report what test choice would have skipped in the last merged changes", cmd_replay)
    old.add_argument("--last", type=_count, default=60, metavar="N", help="how many changes to go over (60)")
    old.add_argument("--sample", type=_count, default=0, metavar="N", help="really run every test for the newest N of them")
    old.add_argument("--minutes", type=float, default=20, metavar="M", help="start no further change after this long (20)")
    for choice in (test, old):
        choice.add_argument("--tests", nargs="+", metavar="GLOB", help="the test files, instead of [queue].tests")
        choice.add_argument("--run", metavar="COMMAND", help="how one is run, with {test} in it, instead of [queue].run")
        choice.add_argument("--jobs", type=_count, metavar="N", help="how many run at once (one per CPU)")
        choice.add_argument("--select", choices=("off", "first", "only"),
                            help="only: leave out unaffected tests; first: run them last; off: no choice")
    shared = command("passes", "list, share or forget recorded passes", cmd_passes)
    shared.add_argument("action", nargs="?", default="list", choices=("list", "export", "import", "push", "pull", "forget"))
    shared.add_argument("what", nargs="?", default="", metavar="FILE|REMOTE|TEST")
    for one in (add, listing, remove, run):
        one.add_argument("--base", default="", metavar="BRANCH", help="the main branch, where it cannot be told")
    for one in (listing, run, test, old, shared):
        one.add_argument("--json", action="store_true", help="answer as JSON")
    return parser


def _count(text: str) -> int:
    if not text.isdigit():
        raise argparse.ArgumentTypeError(f"{text} is not a whole number")
    return int(text)


def cmd_queue(argv: list[str]) -> int:
    parser = _parser()
    args = parser.parse_args(argv or ["--help"])
    args.words = shlex.join(argv)  # for commands to paste: a shell must take every word as it was given
    if args.command == "run" and args.ci and args.cmd:
        parser.error("--ci and --cmd are two ways to test: choose one")
    try:
        with gates.ending_signals():
            return args.call(Project(args.command != "passes"), args)
    except testpick.ConfigError as error:
        print(f"nonslop queue: {error}", file=sys.stderr)
        return 2
    except FileNotFoundError as error:
        print(f"nonslop queue: there is no {error.filename}", file=sys.stderr)
        return 1
    except (mergeq.QueueError, passes.ShareError, replay.ReplayError, ci_wait.Unreadable, OSError) as error:
        print(f"nonslop queue: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("nonslop queue: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(cmd_queue(sys.argv[1:]))
