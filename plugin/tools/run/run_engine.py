"""The loop of a run. Every slice is taken from stage to stage, and the run is written down after each, so whatever
ends the process, the next one goes on from there. A question to the owner holds up only the slice it is about.
"""

import contextlib
import threading
import time
from collections.abc import Callable, Iterator

import run_build
import run_judge
import run_plan
import run_publish
import run_tree
import slices
from run_build import Waiting
from run_judge import Gone
from run_model import Job, duration
from run_project import NeedsPerson

Step = Callable[[Job, dict], None]
OVER = ("done", "dropped")
QUIET = 60.0  # seconds after which a step that says nothing is shown to be alive
YES, NO = ("yes", "y", "ok", "allow"), ("no", "n")


def advance(job: Job) -> None:
    """Take every request as far as it goes without a person."""
    data = job.run.data
    moved = True
    while moved:
        moved = False
        for index, request in enumerate(data["requests"]):
            if not (request.get("planned") or request.get("dropped") or request.get("question")):
                moved = True
                headline(job, len(data["requests"]), f"Request {index + 1} of {len(data['requests'])}")
                job.project.refresh()
                attempt(job, request, lambda index=index: run_plan.plan(job, index))
            for item in [item for item in data["slices"] if item["request"] == index]:
                moved |= carry(job, item)


def headline(job: Job, many: int, text: str) -> None:
    """Tells the lines of one change from those of the next, where there is more than one."""
    if many > 1:
        job.say(f"\n{text}")


@contextlib.contextmanager
def signs_of_life(job: Job) -> Iterator[None]:
    """A model or a test suite can take many minutes; without a word a run looks as if it hangs."""
    over, started = threading.Event(), time.monotonic()

    def tell() -> None:
        while not over.wait(QUIET):
            job.say(f"  still at it, {duration(time.monotonic() - started)}")

    threading.Thread(target=tell, daemon=True).start()
    try:
        yield
    finally:
        over.set()


def attempt(job: Job, holder: dict, step: Callable[[], None]) -> None:
    """One step. A question it raises is kept with the request or slice it is about."""
    try:
        with signs_of_life(job):
            step()
    except NeedsPerson as asked:
        holder["question"] = {"kind": asked.kind, "text": asked.text, "options": asked.options}
        job.say("  a question for you came up (see the end)")
    job.run.save()


def finished(job: Job, item: dict) -> bool:
    """Whether nothing is left to do for this slice in this run."""
    if item["stage"] in OVER:
        return True
    return item["stage"] == "ready" and not run_publish.wanted(job, item)


def carry(job: Job, item: dict) -> bool:
    """Take one slice on until it is finished, asks or waits. Whether it moved at all."""
    moved, told, item["waits"] = False, False, ""
    while not (finished(job, item) or item.get("question")):
        if not told and item["stage"] != "open":
            told = True
            headline(job, len(job.run.data["slices"]), f"Change: {item['title']}")
        try:
            attempt(job, item, lambda: STEPS[item["stage"]](job, item))
        except Waiting as why:
            item["waits"] = str(why)
            job.run.save()
            break
        except Gone:
            drop(job, item, f"its branch `{item['branch']}` is gone")
        moved = True
    return moved


def settle(job: Job, item: dict) -> None:
    """The slice passed everything. Its commit is written down, so a later change to the branch is seen."""
    run_build.leave_tree(job, item)
    item |= {"head": run_judge.head_of(job, item), "stage": "ready"}


STEPS: dict[str, Step] = {"open": run_build.start, "build": run_build.build, "commit": run_build.commit,
                          "verify": run_judge.verify, "review": run_judge.review, "passed": settle,
                          "ready": run_publish.publish}


def drop(job: Job, item: dict, why: str) -> None:
    if run_build.holds_work(job, item):
        why = f"{why}; its edits that are not committed are kept in {item['tree']}"
        item["tree"] = ""
    run_build.leave_tree(job, item)
    item |= {"stage": "dropped", "why": why, "question": None}
    if run_build.record_of(job, item):
        slices.touch(job.project.config, job.project.main, item["branch"], status="closed")
    job.say(f"  dropped: {item['title']} ({why})")
    job.run.save()


def look_again(job: Job) -> None:
    """At a resume: what happened to the branches while the run was not working."""
    main, project = job.project.main, job.project
    for item in job.run.data["slices"]:
        if (item.get("question") or {}).get("kind") in ("busy", "after"):
            item["question"] = None  # asked again if what was in the way still is
        if item["stage"] != "ready":
            continue
        item["published"] = ""  # a pull request or merge that did not go through is tried again
        head = run_tree.tip(main, item["branch"])
        if run_tree.merged_into(main, project.base_ref, item["head"]):
            run_publish.merged(job, item)
        elif not head:
            drop(job, item, f"its branch `{item['branch']}` was deleted and is not in {project.base_ref}")
        elif head != item["head"]:
            job.say(f"`{item['branch']}` has new commits: checking and reviewing it again")
            item |= {"stage": "verify", "accepted": False}
    job.run.save()


# ---------------------------------------------------------------- questions and answers

def open_questions(job_data: dict) -> list[tuple[str, dict]]:
    """(the name `--about` takes, the request or slice that asks), in the order they came up."""
    asking = [(f"request-{number}", request) for number, request in enumerate(job_data["requests"], 1)]
    asking += [(item["slug"], item) for item in job_data["slices"]]
    return [(name, holder) for name, holder in asking if holder.get("question")]


def answer(job: Job, holder: dict, text: str) -> None:
    """Act on what the owner said. ValueError when it is no answer to this question."""
    question = holder["question"]
    options, said = question["options"], " ".join(text.split())
    if said.isdigit() and 1 <= int(said) <= len(options):
        said = options[int(said) - 1]
    if not said:
        raise ValueError("the answer is empty")
    if said.lower() == "stop":
        stop(job, holder)
    else:
        ANSWERS[question["kind"]](job, holder, said)
    holder["question"] = None
    job.run.save()


def stop(job: Job, holder: dict) -> None:
    if "slug" in holder:
        drop(job, holder, "you said stop")
    else:
        holder["dropped"] = True


def yes_or_drop(flag: str) -> Callable[[Job, dict, str], None]:
    def act(job: Job, holder: dict, said: str) -> None:
        if said.lower() in YES:
            holder[flag] = True
        elif said.lower() in NO:
            stop(job, holder)
        else:
            raise ValueError("answer yes or no")
    return act


def to_plan(job: Job, request: dict, said: str) -> None:
    request.setdefault("answers", []).append(f"Asked: {request['question']['text']}\n  Answer: {said}")


def about_plan_gates(job: Job, request: dict, said: str) -> None:
    if said.lower() in YES:
        request["gates_ok"] = True
        return
    request["plan"] = None
    to_plan(job, request, "no: plan it without changing them" if said.lower() in NO else said)


def about_after(job: Job, item: dict, said: str) -> None:
    yes_or_drop("alone")(job, item, said)
    if item.pop("alone", False):
        item["after"] = [slug for slug in item["after"] if run_build.by_slug(job, slug)["stage"] != "dropped"]


def about_gate(job: Job, item: dict, said: str) -> None:
    paths = item.pop("asks_for")
    if said.lower() in YES:
        item["gate_files"] = [*item["gate_files"], *paths]
        item["scope_in"] = [*item["scope_in"], *(p for p in paths if not slices.in_scope(p, item["scope_in"]))]
        item.setdefault("extra", []).append(f"{', '.join(paths)}: the owner allowed this")
        run_build.write_record(job, item)
        return
    run_build.put_back(item, paths)
    item.setdefault("guidance", []).append(f"Do not change {', '.join(paths)}."
                                           + ("" if said.lower() in NO else f" {said}"))
    item["stage"] = "build"


def about_blocked(job: Job, item: dict, said: str) -> None:
    item.setdefault("guidance", []).append(f"Asked: {item['question']['text']}\n  Answer: {said}")
    item["stage"] = "build"


def about_stuck(job: Job, item: dict, said: str) -> None:
    run_judge.again_with(item, said)


def about_review(job: Job, item: dict, said: str) -> None:
    if said.lower() in ("accept", "accepted", *YES):
        item |= {"stage": "passed", "accepted": True}
        return
    item["extra_rounds"] = item.get("extra_rounds", 0) + 1
    run_judge.send_back(item)
    if said.lower() != "one more round":
        run_judge.again_with(item, said)


def about_ci(job: Job, item: dict, said: str) -> None:
    item["ci_failures"] = 0
    if said.lower() != "try again":
        run_judge.again_with(item, said)


ANSWERS: dict[str, Callable[[Job, dict, str], None]] = {
    "outside": yes_or_drop("outside_ok"), "plan": to_plan, "gates": about_plan_gates, "busy": yes_or_drop("busy_ok"),
    "after": about_after, "gate": about_gate, "blocked": about_blocked, "stuck": about_stuck, "review": about_review,
    "ci": about_ci}
