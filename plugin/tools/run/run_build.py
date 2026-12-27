"""Building one slice: its record and branch, the calls that write the code, and the commit of what they may change.

A builder only edits files. This program decides what of that is kept, commits it and moves the branch, so nothing a
model writes reaches a branch without passing here.
"""

import re
import textwrap
from pathlib import Path

import docs_check
import run_checks
import run_pack
import run_plan
import run_roles
import run_tree
import slice_cli
import slices
import slop
from guard import is_secret
from nonslop_config import attribution_lines, git_out
from run_model import Job
from run_project import NeedsPerson, Stop
from run_words import plain

EDIT = ["Read", "Edit", "Write", "Grep", "Glob"]
SMALL_TRIES, FULL_TRIES = 2, 2     # failures with a small context, then with a full one and the better model
SMALL_TURNS, FULL_TURNS = 25, 60
DIFF_SHOWN = 60_000
# What stops a commit without being the change's fault: a new try would fail the same way.
NOT_THE_HOOK = re.compile(r"gpg|sign the data|signing|identity unknown|No space left|Permission denied|Read-only file", re.IGNORECASE)


class Waiting(Exception):
    """The slice goes on once something outside this run has happened."""


# ---------------------------------------------------------------- records and worktrees

def by_slug(job: Job, slug: str) -> dict:
    return next(item for item in job.run.data["slices"] if item["slug"] == slug)


def record_of(job: Job, item: dict) -> dict:
    return slices.load(job.project.config, job.project.main, item["branch"])


def write_record(job: Job, item: dict) -> None:
    """The slice's record, which verify and the merge guard read, as `slice new` would write it."""
    brief = job.run.folder / f"{item['slug']}.md"
    brief.write_text(item["brief"], encoding="utf-8")
    fields = {key: item[key] for key in run_plan.KEPT} | {"base": job.project.base}
    slices.update(job.project.config, job.project.main, item["branch"],
                  lambda current: slice_cli.dispatched(current, fields, str(brief)))


def fresh_tree(job: Job, item: dict, at: str) -> Path:
    """A new worktree for the slice. `unsafe` stands until it is whole, so a crash in between throws it away."""
    main = job.project.main
    run_tree.drop_tree(main, item.get("tree", ""))
    path = run_tree.free_path(main, item["slug"])
    item |= {"tree": str(path), "unsafe": True}
    job.run.save()
    run_tree.open_tree(main, path, at)
    item["unsafe"] = False
    job.run.save()
    return path


def kept_tree(job: Job, item: dict, at: str) -> Path:
    """The slice's worktree with the edits of its last try, or a new one when it cannot be trusted."""
    path = Path(item.get("tree") or "/nowhere")
    if item.get("unsafe") or not path.is_dir():
        return fresh_tree(job, item, at)
    if run_tree.commit_of(path, "HEAD") != at:
        if holds_work(job, item):
            job.say(f"  the branch has moved, so this starts from it; the edits made before are kept in {path}")
            item["tree"] = ""
        return fresh_tree(job, item, at)
    run_tree.unlock(path)
    return path


def holds_work(job: Job, item: dict) -> bool:
    """Whether the slice's worktree has edits or a commit that no branch has."""
    tree, main = Path(item.get("tree") or "/nowhere"), job.project.main
    if not tree.is_dir():
        return False
    head = run_tree.commit_of(tree, "HEAD")
    known = (run_tree.tip(main, item["branch"]), job.project.base_ref)
    return bool(run_tree.changes(tree)) or not any(ref and run_tree.contains(main, ref, head) for ref in known)


def leave_tree(job: Job, item: dict) -> None:
    run_tree.drop_tree(job.project.main, item.get("tree", ""))
    item |= {"tree": "", "unsafe": False}


# ---------------------------------------------------------------- open

def start(job: Job, item: dict) -> None:
    """Write the slice down where other sessions see it, once nothing stands in its way."""
    project = job.project
    for slug in list(item["after"]):
        earlier = by_slug(job, slug)
        if earlier["stage"] == "dropped":
            raise NeedsPerson("after", f"This change was planned to follow \"{earlier['title']}\", which was dropped. "
                              "Build it without that?", ["yes", "no"])
        head = earlier.get("head", "")
        if not (earlier["stage"] == "done" or head and run_tree.merged_into(project.main, project.base_ref, head)):
            raise Waiting(f"it builds on \"{earlier['title']}\": merge `{earlier['branch']}`, then resume")
    if not item.get("busy_ok") and (why := in_the_way(job, item)):
        raise NeedsPerson("busy", f"{why} Build \"{item['title']}\" now all the same? Without an answer it waits, and "
                          "is looked at again at every resume.", ["yes", "stop"])
    write_record(job, item)
    item |= {"from": project.base_sha, "stage": "build"}


def in_the_way(job: Job, item: dict) -> str:
    """The two rules of `slice new` about other sessions' slices: no shared files, and a limit on how many."""
    project, others = job.project, run_plan.others_open(job)
    if clashes := slices.overlapping(item, others, run_plan.all_files(job)):
        return " ".join(f"`{branch}`, which is not merged yet, changes the same files ({', '.join(shared[:4])})."
                        for branch, shared in clashes.items())
    most = slice_cli.max_in_flight(project.judged_by)
    running = [record["branch"] for record in others if record["status"] == "open"]
    if project.wired and len(running) >= most:
        return f"{len(running)} other slice(s) are open ({', '.join(running[:4])}) and this project's limit is {most}."
    return ""


# ---------------------------------------------------------------- build

def failed(job: Job, item: dict, why: str, feedback: str) -> None:
    """One try that did not work. The next one gets `feedback`, and the ones after it only the short `why`."""
    item["failures"] = item.get("failures", 0) + 1
    item.setdefault("tried", []).append(why)
    item |= {"feedback": feedback, "stage": "build"}
    job.say(f"  not accepted: {why}")


def build(job: Job, item: dict) -> None:
    """One try at writing the change, by a worker that knows only its brief, the pack and what failed last."""
    project, main = job.project, job.project.main
    failures = item.get("failures", 0)
    if failures >= SMALL_TRIES + FULL_TRIES:
        raise stuck(job, item)
    if failures >= SMALL_TRIES:
        item["full"] = True
    full = item.get("full", False)
    before = run_tree.tip(main, item["branch"]) or item["from"]
    tree = kept_tree(job, item, before)
    if item.get("merging") and not run_tree.merging(tree):
        item["merging"] = run_tree.merge(tree, project.base_ref, merge_message(job, item)) or []
        if not item["merging"]:  # the base moved again, and the conflict with it
            item |= {"before": before, "answer": {}, "stage": "commit"}
            return
    job.caller.cap("builder")  # before the tree is marked: no money, no edits lost
    item |= {"before": before, "unsafe": True}
    job.run.save()
    model = job.caller.models["strong" if full else "builder"]
    job.say(f"Building: {item['title']}" + (f" (try {failures + 1})" if failures else "")
            + (f", with the full context and {model or 'the default model'}" if full else ""))
    reply = job.caller.ask("builder", item["slug"], prompt_for(job, item, tree, full), cwd=tree, tools=EDIT,
                           schema=run_roles.BUILD, turns=FULL_TURNS if full else SMALL_TURNS, strong=full)
    job.say(f"  {reply.note}")
    item |= {"answer": reply.data, "cut": reply.cut, "unsafe": False, "stage": "commit"}


def prompt_for(job: Job, item: dict, tree: Path, full: bool) -> str:
    project, merging = job.project, item.get("merging") or []
    task = f"{item['title']}\n{item['brief']}\n{item.get('feedback', '')}"
    pack = run_pack.for_builder(tree, task, item["scope_in"], slices.in_scope, project.rules(), full)
    # In a merge the diff shown is the change alone, which is what has to survive it.
    span = run_tree.must(["merge-base", project.base_ref, "HEAD"], tree).strip() + ("..HEAD" if merging else "")
    paths = run_tree.must(["diff", "--name-only", "--no-renames", span], tree).splitlines()
    diff, left_out = run_tree.diff_text(tree, span, paths, DIFF_SHOWN)
    if left_out:
        diff += f"\n(also changed, too long to show: {', '.join(left_out)})"
    check, index = docs_check.settings(project.judged_by)
    return run_roles.build_prompt(
        item["brief"], pack, subject=run_plan.subject_max(job), docs_index=index if check else "", diff=diff,
        feedback=item.get("feedback", ""), tried=item.get("tried", [])[:-1], guidance=item.get("guidance", []),
        conflicts=merging)


def stuck(job: Job, item: dict) -> NeedsPerson:
    """The question after the last try, with what the owner needs to answer it."""
    text = f"{item['failures']} tries did not get this change accepted. The last one failed because: {item['tried'][-1]}."
    gate = item.get("gate", "")
    if gate and run_checks.run_on_base(job, [gate])[gate]:
        text += f" The check `{gate}` also fails on {job.project.base_ref} without this change."
    places = [f"on `{item['branch']}`"] if run_tree.tip(job.project.main, item["branch"]) else []
    if holds_work(job, item):
        places.append(f"in {item['tree']}, not committed")
    where = f" What there is so far is {' and '.join(places)}." if places else ""
    return NeedsPerson("stuck", f"{text}{where} Say what to do differently, or stop.")


# ---------------------------------------------------------------- commit

def merge_message(job: Job, item: dict) -> str:
    return f"Merge {job.project.base} into {item['branch']}"


def commit(job: Job, item: dict) -> None:
    """Keep what the slice may change, put the rest back, and commit it. Told apart from a commit that was made just
    before a crash by the worktree's HEAD."""
    tree = Path(item.get("tree") or "/nowhere")
    if not tree.is_dir():
        item["stage"] = "build"
        return
    run_tree.unlock(tree)
    head = run_tree.commit_of(tree, "HEAD")
    if head != item["before"]:
        return land(job, item, head)
    answer, merging = item.get("answer") or {}, item.get("merging") or []
    remarks = keep_allowed(job, item, tree, answer)
    paths = [path for _, path in run_tree.changes(tree)]
    if paths:
        run_tree.allow_running(tree, paths)
        # Staged at once: the next try is then shown new files too when this one is not accepted.
        run_tree.must(["add", "-A", "--", *[p for p in paths if p not in merging]], tree)
    trailers = docs_trailers(answer.get("docs_unchanged", []))
    if why := unfinished(item, answer, run_tree.still_marked(tree, merging), bool(paths or merging or trailers)):
        return failed(job, item, why[0], run_roles.join(why[1], "\n".join(remarks)))
    text = merge_message(job, item) if merging else message(job, item, answer, trailers)
    if error := run_tree.commit(tree, paths, text, empty=bool(trailers)):
        if NOT_THE_HOOK.search(error):
            raise Stop(f"git could not commit: {error[-600:]}")
        return failed(job, item, "the project's own commit hook refused it",
                      f"The commit was refused by the project's own git hook:\n{run_pack.cut(error, 6000)}")
    if remarks:
        item["remarks"] = remarks
    land(job, item, run_tree.commit_of(tree, "HEAD"))
    return None


def unfinished(item: dict, answer: dict, marked: list[str], something: bool) -> tuple[str, str] | None:
    """Why this try cannot be committed yet: in a few words, and as the next one is told."""
    if item.get("cut"):
        return "it ran out of turns before it was done", (
            "You ran out of turns. Your edits so far are kept and shown above: finish what is missing, then answer.")
    if answer.get("status") == "blocked":
        if question := answer.get("question", "").strip():
            raise NeedsPerson("blocked", question, answer.get("options", []))
        return "it said it was blocked and did not say by what", (
            "You answered `blocked` without a question. Ask one, or finish the change.")
    if marked:
        return "conflict markers are left", f"Conflict markers are still in: {', '.join(marked)}"
    if not something:
        return "it changed nothing", run_roles.join(
            "You changed no file. If nothing needs to change, or a finding is wrong, answer `blocked` and say why.",
            item.get("feedback", ""))
    return None


def land(job: Job, item: dict, head: str) -> None:
    """Move the branch to the new commit."""
    main, branch = job.project.main, item["branch"]
    now = run_tree.tip(main, branch)
    if now not in ("", head, item["before"]):
        raise Stop(f"`{branch}` was moved by someone else to {now[:9]} while this run worked on it. The run's own "
                   f"commit is {head[:9]}. Point the branch at what you want to keep, then resume")
    if now != head:
        run_tree.move_branch(main, branch, head, now)
    item |= {"stage": "verify", "merging": [], "answer": {}, "cut": False}


def keep_allowed(job: Job, item: dict, tree: Path, answer: dict) -> list[str]:
    """Put back every edit the slice may not make, and say which. NeedsPerson for a file that decides what is checked."""
    merging = item.get("merging") or []
    scope, reasons = item["scope_in"], {}
    for extra in answer.get("extra_files", []):
        if path := run_plan.clean_path(extra["path"]):
            reasons[path] = " ".join(extra["reason"].split())
    for path in map(run_plan.clean_path, answer.get("delete", [])):
        if path and (slices.in_scope(path, scope) or path in reasons) and ((tree / path).is_file() or (tree / path).is_symlink()):
            (tree / path).unlink()
    remarks, gates, taken = [], [], shared_files(job, item)
    config = run_plan.slop_config(job)
    for state, path in run_tree.changes(tree):
        # In a merge the files that came in from the base are staged and untouched: they are not the worker's.
        if path in merging or merging and state[1] == " ":
            continue
        if is_secret(path):
            why = "may hold secrets, so it was put back. Do without it."
        elif protected(job, tree, path, config) and not slices.approved_gate(path, item):
            gates.append(path)
            continue
        else:
            why = outside(job, item, path, path in reasons, taken)
        if why:
            run_tree.undo(tree, state, path, merging=bool(merging))
            remarks.append(f"`{path}` {why}")
        elif not slices.in_scope(path, item["scope_in"]):
            job.say(f"  added to the scope: {path} ({reasons[path][:100]})")
            item["scope_in"] = [*item["scope_in"], path]
            item.setdefault("extra", []).append(f"{path}: {reasons[path]}")
            write_record(job, item)
    if gates:
        item["asks_for"] = gates
        raise NeedsPerson("gate", f"The change to \"{item['title']}\" edits files that decide what is checked: "
                          f"{', '.join(gates)}. {' '.join(reasons.get(path, '') for path in gates).strip()} Allow that? "
                          "Instead of no you can say what to do without them.", ["yes", "no"])
    return remarks


def put_back(item: dict, paths: list[str]) -> None:
    """Undo the edits to `paths` in the slice's worktree."""
    tree = Path(item.get("tree") or "/nowhere")
    if tree.is_dir():
        for state, path in run_tree.changes(tree):
            if path in paths:
                run_tree.undo(tree, state, path, merging=bool(item.get("merging")))


def outside(job: Job, item: dict, path: str, explained: bool, taken: set[str]) -> str:
    """Why an edit to `path` goes too far for this slice, or ""."""
    if slices.in_scope(path, item["scope_in"]):
        return ""
    if path in taken:
        return "is being changed by another open change, so it was put back."
    if not explained:
        return ("is outside the scope, so it was put back. If the change truly needs it, list it in `extra_files` with "
                "the reason.")
    if slices.scope_size(item["scope_in"], run_plan.all_files(job)) >= slices.MAX_SCOPE_FILES:
        return "is outside the scope, which may not grow further, so it was put back."
    return ""


def protected(job: Job, tree: Path, path: str, config: dict) -> bool:
    """Whether changing `path` needs the owner. Test setup and a first config are fine when nothing was there."""
    if not slop.is_protected(path, config):
        return False
    full = tree / path
    text = full.read_text(encoding="utf-8", errors="replace") if full.is_file() else ""
    return not (full.is_file() and slop.new_gate_passes(tree, path, text, job.project.base_sha, config))


def shared_files(job: Job, item: dict) -> set[str]:
    """What other open changes, of this run and of others, work on."""
    others = [other["scope_in"] for other in job.run.data["slices"]
              if other is not item and other["stage"] not in ("done", "dropped")]
    others += [record.get("scope_in") or [] for record in run_plan.others_open(job)]
    globs = [glob for scope in others for glob in scope]
    return set(globs) | {path for path in run_plan.all_files(job) if slices.in_scope(path, globs)}


def docs_trailers(said: list[str]) -> list[str]:
    """The trailers that let a doc stay as it is. One without a real reason is left out, so the check still fails."""
    out = []
    for entry in said:
        doc, _, reason = " ".join(entry.split()).strip("`").partition(":")
        if run_plan.clean_path(doc) and len(reason.split()) >= 3:
            out.append(f"Docs-unchanged: {run_plan.clean_path(doc)}: {plain(reason.strip())}")
    return out


def message(job: Job, item: dict, answer: dict, trailers: list[str]) -> str:
    """A commit message the project's own rules accept: what is only a slip in form is put right here, for free."""
    _, most, need_body = slices.commit_settings(job.project.judged_by)
    subject = run_plan.tidy_subject(plain(answer.get("subject", "")))
    if attribution_lines(subject) or slices.commit_problem(subject, "", "", most, False):
        subject = item["title"]
    body = plain(answer.get("body", ""))
    credits = set(attribution_lines(body))
    body = "\n".join(line for line in body.splitlines() if line.strip() not in credits).strip()
    if need_body and not body:
        body = plain(slices.sections(item["brief"])["task"].split("\n\n")[0])
    paragraphs = [part if re.search(r"^\s*([-*#]|\d+[.)]|```|    )", part, re.MULTILINE) else textwrap.fill(part, 80)
                  for part in re.split(r"\n\s*\n", body) if part.strip()]
    return "\n\n".join([subject, *paragraphs, *(["\n".join(trailers)] if trailers else [])]) + "\n"


def log_messages(job: Job, head: str) -> str:
    return git_out(["log", "--no-merges", "--reverse", "--format=%h %B", f"{job.project.base_ref}..{head}"], job.project.main)[1]
