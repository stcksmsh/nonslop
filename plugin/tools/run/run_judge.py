"""Judging a slice: the project's checks in a clean worktree, then a review by someone who has not seen it written.

Both are the same as for a coordinator's slice. The verdict of a review is worked out here from the findings, so a
reviewer cannot call a change clean and list a must-fix finding in the same answer.
"""

from pathlib import Path

import run_checks
import run_pack
import run_plan
import run_roles
import run_tree
import slice_cli
import slices
from run_build import SMALL_TRIES, failed, fresh_tree, land, leave_tree, log_messages, merge_message, record_of
from run_model import Job
from run_project import NeedsPerson, Stop

REVIEW_TURNS = 30
PROSE = (".md", ".rst", ".txt")


class Gone(Exception):
    """The slice's branch is no longer there."""


def head_of(job: Job, item: dict) -> str:
    head = run_tree.tip(job.project.main, item["branch"])
    if not head:
        raise Gone(item["branch"])
    return head


# ---------------------------------------------------------------- verify

def verify(job: Job, item: dict) -> None:
    """Every gate, the slop checks, scope and commit messages, at the branch's head with the base merged in."""
    project, main = job.project, job.project.main
    leave_tree(job, item)
    project.refresh()
    head = head_of(job, item)
    if not run_tree.contains(main, head, project.base_ref):
        return bring_in_base(job, item, head)
    record = record_of(job, item)
    if passed(record, head):
        item["stage"] = "review"
        return None
    if project.optional:
        run_checks.check_base(job)
    job.say("Checking: " + ("; ".join(project.commands()) or "slop checks and scope"))
    failures, notes = run_checks.verify(job, record, head)
    if not failures:
        job.say("  all checks pass")
        item |= {"stage": "review", "notes": notes, "failures": 0, "gate": ""}
        return None
    gate = next(filter(None, map(run_checks.gate_of, failures)), "")
    item["gate"] = gate
    told = "\n\n".join(run_checks.focus(job, failure) for failure in failures)
    if gate and run_checks.run_on_base(job, [gate])[gate]:
        told += (f"\n\n`{gate}` fails on the base branch too, without your change. If putting that right is no part of "
                 "this change, answer `blocked` and ask.")
    return failed(job, item, failures[0].splitlines()[0][:200], run_pack.cut(told, 2 * run_checks.SHOWN))


def passed(record: dict, head: str) -> bool:
    known = record.get("verify") or {}
    return bool(known.get("ok")) and known.get("sha") == head


def bring_in_base(job: Job, item: dict, head: str) -> None:
    """Merge the base in: what is checked has to be what the owner gets. A conflict is a builder's to solve."""
    job.say(f"Bringing in the latest {job.project.base}")
    tree = fresh_tree(job, item, head)
    conflicts = run_tree.merge(tree, job.project.base_ref, merge_message(job, item))
    if conflicts is None:
        item["before"] = head
        return land(job, item, run_tree.commit_of(tree, "HEAD"))
    job.say(f"  conflict in {', '.join(conflicts)}")
    item |= {"merging": conflicts, "stage": "build", "feedback": ""}
    return None


# ---------------------------------------------------------------- review

def review(job: Job, item: dict) -> None:
    project = job.project
    head, record = head_of(job, item), record_of(job, item)
    if not passed(record, head):
        item["stage"] = "verify"
        return
    verdict = item.get("verdict") or {}
    if verdict.get("sha") != head:
        last = slices.last_review(record)
        if last and last.get("verdict") != "must-fix" and slices.review_holds(project.main, record, head, against=project.base_ref):
            item["stage"] = "passed"  # only the base was merged in since
            return
        verdict = ask_reviewer(job, item, head, last.get("sha", ""))
        item["verdict"] = verdict
        job.run.save()  # paid for: a crash from here on does not ask again
    record = slice_cli.record_review(project.config, project.main, item["branch"], head, verdict["verdict"])
    for remark in verdict["minor"]:
        if remark not in item.setdefault("minor", []):
            item["minor"].append(remark)
    if verdict["verdict"] != "must-fix":
        item |= {"stage": "passed", "findings": []}
        return
    item["findings"] = verdict["problems"]
    rounds, most = slices.must_fix_rounds(record), slice_cli.review_cap(project.judged_by) + item.get("extra_rounds", 0)
    if rounds >= most:
        raise NeedsPerson("review", f"Review sent \"{item['title']}\" back {rounds} times. Still open:\n"
                          + run_roles.bullets(item["findings"])
                          + "\nTake it as it is, or say what to do in one more round.", ["accept", "one more round", "stop"])
    send_back(item)


def send_back(item: dict) -> None:
    """Another round, with the findings and nothing else of the review."""
    item.setdefault("tried", []).append("the review found: " + "; ".join(item["findings"])[:400])
    item |= {"stage": "build", "failures": 0, "feedback": "The review found this:\n" + run_roles.bullets(item["findings"])}


def ask_reviewer(job: Job, item: dict, head: str, last: str) -> dict:
    """The verdict at `head`. An answer that leaves an item out is no review: it is asked for once more."""
    job.say(f"Reviewing {head[:9]}" + (", what changed since the last round" if last else ""))
    tree = fresh_tree(job, item, head)
    try:
        prompt, prose = review_prompt(job, item, head, last)
        missing: list[int] = []
        for attempt in (1, 2):
            again = (f"\n\nYour last answer had no result for the items {', '.join(map(str, missing))}. Judge every item."
                     if missing else "")
            reply = job.caller.ask("reviewer", item["slug"], prompt + again, cwd=tree, tools=run_plan.LOOK,
                                   schema=run_roles.REVIEW, turns=REVIEW_TURNS * attempt)
            job.say(f"  {reply.note}")
            results = {entry["item"]: entry for entry in reply.data.get("done", [])}
            missing = [number for number in range(1, len(item["done"]) + 1) if number not in results]
            if not reply.cut and not missing:
                return {"sha": head, **decide(job, item, results, reply.data["findings"], prose)}
        raise Stop(f"the review of `{item['branch']}` did not come to an end in two tries")
    finally:
        leave_tree(job, item)


def decide(job: Job, item: dict, results: dict[int, dict], findings: list[dict], prose: bool) -> dict:
    """The verdict that follows from the answer: any must-fix finding, and any item not shown to be met."""
    problems = [f"Done item {number} ({item['done'][number - 1]}) is {'not met' if found['result'] == 'fail' else 'not proven'}: "
                + found["where"]
                for number, found in sorted(results.items()) if 1 <= number <= len(item["done"])
                # No test can fail for a change that only touches text.
                and found["result"] != "pass" and not (prose and found["result"] == "unverified")]
    told = [(f"{f['file']}:{f['line']}" if f["line"] else f["file"], f) for f in findings]
    problems += [f"{where} {f['text']}" for where, f in told if f["severity"] == "must-fix"]
    minor = [f"{where} {f['text']}" for where, f in told if f["severity"] == "minor"]
    verdict = "must-fix" if problems else "minor" if minor else "clean"
    job.say(f"  {verdict}" + (f": {len(problems)} to fix" if problems else f": {len(minor)} remark{'s' * (len(minor) > 1)}" if minor else ""))
    for problem in problems:
        job.say(f"  - {problem.splitlines()[0][:200]}")
    evidence = {str(number): " ".join(found["where"].split()) for number, found in results.items() if found["result"] == "pass"}
    return {"verdict": verdict, "problems": problems, "minor": minor, "evidence": evidence}


def review_prompt(job: Job, item: dict, head: str, last: str) -> tuple[str, bool]:
    """The prompt, and whether the change only touches text."""
    project, main = job.project, job.project.main
    paths = run_tree.changed_paths(main, project.base_ref, head)
    diff, left_out = run_tree.diff_text(main, f"{last}..{head}" if last else f"{project.base_ref}...{head}", paths)
    if last:  # files that did not change since then
        since = set(run_tree.must(["diff", "--name-only", "--no-renames", last, head], main).splitlines())
        left_out = [path for path in left_out if path in since]
    checks = "The project's own checks passed at this commit, in a clean checkout: " + (
        "; ".join(f"`{command}`" for command in project.commands()) or "no test command is set up here")
    if notes := item.get("notes"):
        checks += "\nNotes of the checks:\n" + run_roles.bullets(notes)
    brief = item["brief"] + "".join(f"\nDecided by the owner since: {said}" for said in item.get("guidance", []))
    return run_roles.review_prompt(
        brief=brief, head=head, base=project.base_ref, checks=checks, message=run_pack.cut(log_messages(job, head), 6000),
        diff=diff, left_out=left_out, extra=item.get("extra", []), earlier=item.get("findings", []), last=last,
        rules=project.rules()), all(Path(path).suffix.lower() in PROSE for path in paths)


def again_with(item: dict, said: str) -> None:
    """What the owner said goes to a builder with the full context: the short way has failed by now."""
    item.setdefault("guidance", []).append(said)
    item |= {"failures": SMALL_TRIES, "full": True, "stage": "build"}
