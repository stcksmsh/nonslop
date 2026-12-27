"""Measures `nonslop keep` on the small projects of keep_projects.py: how many breaks of earlier behaviour a replay
shows, and how many recorded behaviours it wrongly shows after a change that the user asked for.

The projects, the correct code and the breaks were written for this test, by the author of the tool. Each break is
first shown to be one without the tool: a script of its own gives another output on the broken program.
"""
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

from harness import PLUGIN, run
from keep_projects import PROJECTS, Break, Project

sys.path.insert(0, str(PLUGIN / "tools" / "keep"))
from keep_change import accept, add_item  # noqa: E402
from keep_check import replay  # noqa: E402
from keep_cli import step_of  # noqa: E402
from keep_learn import freeze_all, learn_text, open_checks  # noqa: E402
from keep_store import KeepError, Store  # noqa: E402
from keep_trust import change_settings  # noqa: E402

passed, failed = 0, 0
# by project, and whether the commands that the agent tried are recorded too: the breaks that keep catches of those in
# tests/keep_projects/, and the changes that the user asked for and that it shows all the same
EXPECTED = {
    ("todo", False): (8, 3), ("shop", False): (3, 2), ("report", False): (8, 5), ("span", False): (8, 2),
    ("todo", True): (11, 5), ("shop", True): (9, 4), ("report", True): (8, 5), ("span", True): (9, 3)}
CHANGES = re.compile(r"[0-9a-f]{8}-[0-9a-f-]{27}|\d{4}-\d\d-\d\dT[\d:.+]+")


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"PASS  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}  {detail}")


def edited(code: str, edits: list[dict[str, str]]) -> str:
    for old, new in ((edit["old"], edit["new"]) for edit in edits):
        if old and code.count(old) != 1:
            raise ValueError(f"the edit fits {code.count(old)} places, not one: {old!r}")
        code = code.replace(old, new) if old else new
    return code


def witness(project: Project, code: str, script: str, folder: Path) -> str:
    """What the script shows of the program, without any part of the tool."""
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir()
    (folder / project.file).write_text(code)
    if not project.serve:
        done = subprocess.run(["sh", "-c", script], cwd=folder, capture_output=True, text=True, check=False, timeout=20)
        return done.stdout + done.stderr
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = subprocess.Popen(project.serve.split(), cwd=folder, env={**os.environ, "PORT": str(port)})
    try:
        said = []
        for call in script.split(" ; "):
            method, path, *text = call.split(" ", 2)
            link = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            for _ in range(200):
                try:
                    link.request(method, path, text[0] if text else None)
                    break
                except ConnectionRefusedError:
                    link.close()
                    time.sleep(0.02)
            reply = link.getresponse()
            said.append(f"{reply.status} {CHANGES.sub('X', reply.read().decode())}")
        return "\n".join(said)
    finally:
        server.kill()
        server.wait()


def tried(command: str) -> dict:
    """A command an agent would run while it works, as an entry of `keep add --batch`."""
    if command.startswith("python: "):
        return {"step": [{"python": "from span import *"}, {"python": command.removeprefix("python: ")}]}
    *before, last = map(step_of, command.split(" ; "))
    return {"step": [*({**step, "quiet": True} for step in before), last]}


def shown(report: dict) -> set[tuple[str, str]]:
    return {(one["id"], json.dumps(group["found"])) for group in report["groups"] for one in group["checks"]}


def practise(project: Project, folder: Path, with_tried: bool) -> Counter:
    """Goes through the steps the way an agent does: read the message, change the code, replay, accept, record."""
    folder.mkdir()
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    store = Store(folder)
    if project.serve:
        change_settings(store, serve=project.serve)
    seen: Counter = Counter()
    code, late = "", 0
    for number, step in enumerate(project.steps, 1):
        learn_text(store, f"step-{number}", "", step.asks)
        store.save_state("prompts", {"said": [{"text": step.asks}]})  # as the hook does
        code = edited(code, step.edits)
        (folder / project.file).write_text(code)
        names = list(store.active())
        right = shown(replay(store, names)) if names else set()
        for one in step.breaks:
            caught = broken(project, store, one, code, right, number, seen)
            late += caught and number >= 4 and one.since == 1
        (folder / project.file).write_text(code)
        report = replay(store)
        flagged = sorted({name for name, _ in right})
        seen["replays of recorded behaviour on correct code"] += report["passed"] + len(flagged)
        seen["steps that showed a wanted change"] += bool(flagged)
        for name in flagged:
            seen["wanted changes flagged"] += 1
            print(f"      flagged, though wanted: {project.name} step {number}: {store.checks[name]['title']}")
            [outcome] = accept(store, [name], step.asks)
            check(f"{project.name} step {number}: the change of {name} is accepted", not outcome["why"], outcome)
        outcomes = freeze_all(store, open_checks(store))
        seen["examples"] += len(outcomes)
        missed = [f"{store.checks[name]['title']}: {why} {lines}" for name, (why, lines) in outcomes.items() if why]
        check(f"{project.name} step {number}: the correct code meets every example of the message", not missed, missed)
        for command in step.tried if with_tried else []:
            try:
                add_item(store, tried(command))
            except KeepError as error:
                check(f"{command} can be recorded", False, error)
        quiet = replay(store)
        check(f"{project.name} step {number}: nothing is shown once the change is recorded",
              not quiet["groups"] and not quiet["unmet"], quiet)
    if with_tried:
        check(f"{project.name}: a break of step 1's behaviour in step 4 or later is caught", late > 0, late)
    least, most = EXPECTED[project.name, with_tried]
    check(f"{project.name}: at least {least} of {seen['breaks']} breaks are caught", seen["breaks caught"] >= least, seen)
    check(f"{project.name}: at most {most} wanted changes are flagged", seen["wanted changes flagged"] <= most, seen)
    seen["behaviours recorded at the end"] = len(store.active())
    return seen


def broken(project: Project, store: Store, one: Break, code: str, right: set, number: int, seen: Counter) -> bool:
    bad = edited(code, one.edits)
    folder = store.root.parent / "witness"
    before, after = (witness(project, text, one.script, folder) for text in (code, bad))
    if before == after:
        check(f"{project.name} step {number}: `{one.what}` is a break", False, before)
        return False
    (store.root / project.file).write_text(bad)
    report = replay(store, list(store.active()))
    caught = bool(shown(report) - right)
    seen["breaks"] += 1
    seen["breaks caught"] += caught
    if not caught:
        print(f"      missed: {project.name} step {number}: {one.what} (asked for in step {one.since})")
    return caught


def body(work: Path) -> None:
    os.environ["XDG_STATE_HOME"] = str(work / "state")  # not the real one
    projects = [project for project in PROJECTS if not project.needs or shutil.which(project.needs)]
    for with_tried in (False, True):
        total: Counter = Counter()
        for project in projects:
            total += practise(project, work / f"{project.name}-{with_tried}", with_tried)
        print(f"\nrecorded from {'the messages and the commands tried' if with_tried else 'the messages alone'}: "
              f"{len(projects)} projects, {sum(len(project.steps) for project in projects)} steps, "
              + ", ".join(f"{number} {name}" for name, number in total.items()) + "\n")


if __name__ == "__main__":
    sys.exit(run("keep-practice-", body, lambda: (passed, failed)))
