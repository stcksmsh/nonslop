"""The project's own checks as a run uses them: what already fails before any change, the full check of a slice, and
the part of a failure that a worker needs to see.
"""

import contextlib
import re
import time
from collections.abc import Iterator
from pathlib import Path

import run_tree
import slice_cli
from gates import FAILURE, run_gates
from run_model import Job
from run_pack import cut
from run_project import Stop

SHOWN = 8000
LOG = re.compile(r"\(?(?:full )?log: ([^\n]+?\.log)\)?")
GATE = re.compile(r"^gate '([^']+)'")
COLOUR = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# Nothing a builder writes can put these right.
NOT_THE_CHANGE = re.compile(r"^(machine gate:|setup '|\.nonslop\.toml:|\[done|\[verify|\[commands)|could not start:"
                            r"|shared deadline of|^slop checks: timed out|^gate '[^']+' is listed in|^the slice (record|was)")


@contextlib.contextmanager
def base_checkout(job: Job) -> Iterator[Path]:
    """A clean checkout of the base branch, for looking at it and running its checks."""
    main, data = job.project.main, job.run.data
    run_tree.drop_tree(main, data.get("base_tree", ""))
    path = run_tree.free_path(main, "base")
    data["base_tree"] = str(path)
    job.run.save()
    try:
        run_tree.open_tree(main, path, job.project.base_sha)
        yield path
    finally:
        run_tree.drop_tree(main, str(path))
        data["base_tree"] = ""
        job.run.save()


def run_on_base(job: Job, names: list[str]) -> dict[str, str]:
    """{check: how it fails} of `names` on the base branch as it is. Passing ones have ""; each is run once per commit."""
    known = job.run.data.setdefault("baseline", {}).setdefault(job.project.base_sha, {})
    if missing := [name for name in names if name not in known]:
        config, logs = job.project.judged_by, job.project.log_dir
        with base_checkout(job) as tree:
            if failed := run_gates(config, tree, logs, [], tree.name, config.get("verify", {}).get("setup", [])):
                raise Stop(f"the setup fails on {job.project.base_ref} before anything was changed:\n{focus(job, failed[0])}")
            for name in missing:
                failed = run_gates(config, tree, logs, [name], tree.name)
                known[name] = focus(job, failed[0]) if failed else ""
        job.run.save()
    return {name: known[name] for name in names}


def check_base(job: Job) -> dict[str, str]:
    """The checks of a project without config that fail before anything is changed. The ones that were only found,
    not asked for, are dropped when they do."""
    project = job.project
    fresh = project.base_sha not in job.run.data.get("baseline", {})
    if fresh:
        job.say("Checking the base branch first: " + "; ".join(project.commands()))
    failing = {name: text for name, text in run_on_base(job, project.gates).items() if text}
    dropped = [name for name in failing if name in project.optional]
    if dropped:
        verify = project.judged_by["verify"]
        verify["run"] = [name for name in verify["run"] if name not in dropped]
    if fresh:
        for name in dropped:
            job.say(f"  `{name}` fails there already, so it is not used to judge this run")
        for name in failing.keys() - set(dropped):
            job.say(f"  `{name}` fails there already; a change is only accepted once it passes")
        if not failing:
            job.say("  all pass")
    return {name: text for name, text in failing.items() if name not in dropped}


def verify(job: Job, record: dict, head: str) -> tuple[list[str], list[str]]:
    """(what failed, notes) of the full check, which is put in the slice's record. Stop when it could not be done."""
    project = job.project
    try:
        failures, notes, caveats = slice_cli.judge(project.config, project.main, record, head, project.base_ref,
                                                   project.ruled_by.ref, project.trusted)
    except SystemExit as error:
        if isinstance(error.code, str):
            raise Stop(error.code) from None
        raise
    verdict = {"sha": head, "base": project.base, "ok": not failures, "failures": failures, "notes": notes,
               "ts": int(time.time())}
    slice_cli.record_verify(project.config, project.main, record, verdict)
    if outside := next((text for text in failures if NOT_THE_CHANGE.search(text)), None):
        raise Stop(f"the checks could not be run properly: {focus(job, outside, 1500)}")
    return failures, [*notes, *caveats]


def gate_of(failure: str) -> str:
    found = GATE.match(failure)
    return found[1] if found else ""


def focus(job: Job, failure: str, limit: int = SHOWN) -> str:
    """The failing part. The report of a gate shows a few lines of its log; when the log is short a worker gets
    all of it, else the lines around each failure and the end."""
    found = LOG.search(failure)
    text = failure
    if found and Path(found[1]).is_file():
        lines = COLOUR.sub("", Path(found[1]).read_text(encoding="utf-8", errors="replace")).rstrip().splitlines()
        text = failure.splitlines()[0].replace(found[0], "").rstrip() + "\n" + windows(lines, limit)
    here = rf"{re.escape(str(job.project.log_dir))}/[0-9a-f]{{12}}-\d+/?"
    return cut(re.sub(here, "", text), limit + 500)


def windows(lines: list[str], limit: int) -> str:
    whole = "\n".join(lines)
    if len(whole) <= limit:
        return whole
    end = max(0, len(lines) - 15)
    kept = {number for number in range(end, len(lines))}
    size = sum(len(lines[number]) + 1 for number in kept)
    for hit in (number for number, line in enumerate(lines[:end]) if FAILURE.search(line)):
        near = [n for n in range(max(0, hit - 12), min(end, hit + 7)) if n not in kept]
        size += sum(min(len(lines[n]), 400) + 1 for n in near)
        if size > limit:
            break
        kept.update(near)
    out, last = [], -1
    for number in sorted(kept):
        if number != last + 1:
            out.append("...")
        out.append(lines[number][:400])
        last = number
    return "\n".join(out)
