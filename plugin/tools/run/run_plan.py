"""From a request to slices: a brief is read as it is, anything else goes to a planner, and its answer is held to the
same rules as a coordinator's brief before a line is built.
"""

import re
import sys
import time
from pathlib import PurePosixPath

import run_checks
import run_pack
import run_roles
import run_tree
import slice_cli
import slices
from gates import FAILURE
from guard import is_secret
from nonslop_config import git_out
from run_model import Job
from run_project import NeedsPerson, Stop
from run_words import plain
from run_state import slug

sys.path.insert(1, str(slices.SLOP.parent))
import slop

LOOK = ["Read", "Grep", "Glob"]
PLAN_TURNS = 15
STARTING = 6 * 3600
KEPT = ("title", "branch", "scope_in", "scope_out", "done", "gate_files")  # what a brief says, as a record holds it


def slop_config(job: Job) -> dict:
    """What the slop checks count as a gate file here: read from the branch that sets the rules."""
    project = job.project
    return (slop.load_config(project.main, project.ruled_by.ref) if slice_cli.has_config(project.main, project.ruled_by.ref)
            else dict(slop.DEFAULTS))


def all_files(job: Job) -> list[str]:
    return git_out(["-c", "core.quotePath=false", "ls-tree", "-r", "--name-only", job.project.base_ref], job.project.main,
                   timeout=60)[1].splitlines()


def plan(job: Job, index: int) -> None:
    """Add the slices of request `index` to the run. NeedsPerson when the owner has to say something first."""
    request = job.run.data["requests"][index]
    if request.get("outside") and not request.get("outside_ok"):
        who = "who does not belong to this repository" if request.get("issue") else "in another repository than this one"
        raise NeedsPerson("outside", f"{request['source']} was written by {request['outside']}, {who}. Its text would "
                                     "go to a model that edits files here. Work on it?", ["yes", "no"])
    if is_brief(request["text"]):
        fields = [from_brief(job, request["text"])]
    else:
        fields = [as_slice(job, change) for change in planned_changes(job, request)]
    known = job.run.data["slices"]
    first = len(known)
    for new in fields:
        after = [known[first + number - 1]["slug"] for number in new.pop("after")]
        # Two changes to one file are made one after the other: the second starts from the first one's result.
        after += [old["slug"] for old in known if old["stage"] != "dropped" and set(old["scope_in"]) & set(new["scope_in"])]
        branch = free_branch(job, new["branch"])  # two changes of one plan may have asked for the same name
        known.append({**new, "branch": branch, "brief": new["brief"].replace(f"`{new['branch']}`", f"`{branch}`", 1),
                      "slug": free_slug(job, branch), "request": index, "after": list(dict.fromkeys(after)), "stage": "open"})
    request["planned"] = True
    job.run.save()
    for new in known[first:]:
        waits = f", after {', '.join(new['after'])}" if new["after"] else ""
        files = ", ".join(new["scope_in"][:4]) + (" ..." if len(new["scope_in"]) > 4 else "")
        job.say(f"  planned: {new['title']} ({files}{waits})")


def is_brief(text: str) -> bool:
    return {"scope", "done means"} <= slices.sections(text).keys()


def free_slug(job: Job, branch: str) -> str:
    """A short name for a slice, which `--about` and the file of its brief use."""
    taken = {item["slug"] for item in job.run.data["slices"]}
    name = slug(branch.removeprefix(job.project.prefix)) or "change"
    return next(n for n in (name, *(f"{name}-{i}" for i in range(2, 1000))) if n not in taken)


def from_brief(job: Job, text: str) -> dict:
    """A request that is a slice prompt already. What is wrong with it is said before anything is paid for."""
    project = job.project
    fields, problems = slices.parse_brief(text, project.prefix, project.main)
    if fields["base"] and fields["base"] != project.base:
        problems.append(f"it builds on `{fields['base']}`: run it with --base {fields['base']}")
    if fields["branch"] and free_branch(job, fields["branch"]) != fields["branch"]:
        problems.append(f"its branch `{fields['branch']}` is taken already: name another one")
    if problems:
        raise Stop("this brief cannot be built yet:\n" + "\n".join(f"  - {problem}" for problem in problems))
    return {key: fields[key] for key in KEPT} | {"brief": text, "after": []}


def as_slice(job: Job, change: dict) -> dict:
    """A checked change of a plan, with its branch and its brief."""
    project = job.project
    branch = free_branch(job, project.prefix + (slug(change["title"]) or "change"))
    brief = run_roles.compose_brief(change, branch, project.base, set(all_files(job)))
    fields, problems = slices.parse_brief(brief, project.prefix, project.main)
    if problems:
        raise Stop("the plan could not be written as a brief: " + "; ".join(problems))
    return {key: fields[key] for key in KEPT} | {"brief": brief, "after": change["after"]}


def free_branch(job: Job, wanted: str) -> str:
    main = job.project.main
    taken = {item["branch"] for item in job.run.data["slices"]} | {
        record["branch"] for record in slices.all_records(job.project.config, main) if record.get("status") in slices.OPEN}
    taken |= {ref.removeprefix("refs/heads/").removeprefix("refs/remotes/origin/") for ref in
              git_out(["for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes/origin"], main)[1].splitlines()}
    return next(name for name in (wanted, *(f"{wanted}-{n}" for n in range(2, 1000))) if name not in taken)


# ---------------------------------------------------------------- asking the planner

def planned_changes(job: Job, request: dict) -> list[dict]:
    """The planner's changes, checked. An answer that breaks a rule goes back once, to the better model."""
    if stored := request.get("plan"):
        if request.get("gates_ok"):
            return stored
        request["plan"] = None
    failing = {} if job.project.wired else run_checks.check_base(job)
    problems: list[str] = []
    files = all_files(job)
    with run_checks.base_checkout(job) as tree:
        pack = (run_pack.overview(tree, request["text"]) + "\n\n## How this project works\n"
                + run_pack.conventions(tree, job.project.rules()))
        for attempt in (1, 2):
            job.say(f"Planning: {request['text'].strip().splitlines()[0][:100]}")
            prompt = run_roles.plan_prompt(request["text"], request.get("source", ""), request.get("answers", []), pack,
                                           busy_text(job), failing_text(failing), problems, slices.MAX_SCOPE_FILES,
                                           subject_max(job))
            reply = job.caller.ask("planner", "", prompt, cwd=tree, tools=LOOK, schema=run_roles.PLAN,
                                   turns=PLAN_TURNS * attempt, strong=attempt == 2)
            job.say(f"  {reply.note}")
            if reply.cut:
                problems = ["you ran out of turns or budget before you answered: open fewer files"]
                continue
            if question := reply.data.get("question", "").strip():
                raise NeedsPerson("plan", question, reply.data.get("options", []))
            changes, problems = checked(job, reply.data["changes"], files)
            if not problems:
                return approve_gates(job, request, changes, files)
    raise NeedsPerson("plan", "No plan that can be built came out: " + "; ".join(problems[:4])
                      + ". Say more exactly what you want, or make the request smaller.")


def subject_max(job: Job) -> int:
    return slices.commit_settings(job.project.judged_by)[1]


def failing_text(failing: dict[str, str]) -> str:
    """The checks that fail before anything is changed, and the lines that say why."""
    return "\n".join(f"- `{name}`: " + run_pack.cut("\n  ".join(
        line for line in text.splitlines() if FAILURE.search(line)) or text, 1500) for name, text in failing.items())


def busy_text(job: Job) -> str:
    """What the unfinished slices of this run and of other sessions change."""
    rows = [(item["branch"], item["scope_in"]) for item in job.run.data["slices"] if item["stage"] not in ("done", "dropped")]
    rows += [(record["branch"], record.get("scope_in") or []) for record in others_open(job)]
    return "\n".join(f"- {branch}: {', '.join(scope)}" for branch, scope in rows if scope)


def others_open(job: Job) -> list[dict]:
    """Slices other sessions have in flight. A record whose branch is gone or merged holds nobody up."""
    main, mine = job.project.main, {item["branch"] for item in job.run.data["slices"]}
    out = []
    for record in slices.all_records(job.project.config, main):
        if record["branch"] not in mine and record.get("status") in slices.OPEN:
            head = run_tree.tip(main, record["branch"]) or run_tree.commit_of(main, f"origin/{record['branch']}")
            # Without a branch it was either only just started or is long gone.
            recent = time.time() - (record.get("created") or 0) < STARTING
            if recent if not head else not run_tree.merged_into(main, job.project.base_ref, head):
                out.append(record)
    return out


# ---------------------------------------------------------------- holding a plan to the rules

def checked(job: Job, changes: list[dict], files: list[str]) -> tuple[list[dict], list[str]]:
    """The changes in the form a brief needs, and everything that keeps them from being built."""
    problems = [] if changes else ["it has no change in it and asks nothing"]
    out = []
    for number, raw in enumerate(changes, 1):
        change, wrong = one_checked(job, raw, files)
        if any(not 1 <= earlier < number for earlier in change["after"]):
            wrong.append("`after` may only name changes before it: put them in the order they are merged")
        problems += [f"change {number}: {why}" for why in wrong]
        out.append(change)
    if not problems:
        for change in out:
            text = run_roles.compose_brief(change, f"{job.project.prefix}x", job.project.base, set(files))
            problems += [f"`{change['title']}`: {why}" for why in slices.parse_brief(text, job.project.prefix, job.project.main)[1]]
    return out, problems


def one_checked(job: Job, raw: dict, files: list[str]) -> tuple[dict, list[str]]:
    title = tidy_subject(plain(raw["title"]))
    wrong = [f"title: {why}"] if (why := slices.commit_problem(title, "", "", subject_max(job), False)) else []
    scope = []
    for given in [*raw["files"], *raw.get("gate_files", [])]:
        path = clean_path(given)
        if not path:
            wrong.append(f"`{given}` is not a path inside the repository")
        elif is_secret(path):
            wrong.append(f"`{path}` may hold secrets: leave it out")
        elif path not in scope:
            scope.append(path)
    if not scope:
        wrong.append("it names no file")
    if (size := slices.scope_size(scope, files)) > slices.MAX_SCOPE_FILES:
        wrong.append(f"it covers {size} files, over {slices.MAX_SCOPE_FILES}: name single files, or split it")
    done = [item.strip() for item in raw["done"] if item.strip()]
    if not done or not raw["task"].strip():
        wrong.append("it needs a task and at least one `done` item")
    return {"title": title, "task": raw["task"], "files": scope, "done": done, "after": sorted(set(raw.get("after", []))),
            "leave_alone": [text for text in raw.get("leave_alone", []) if text.strip()], "gate_files": []}, wrong


def tidy_subject(text: str) -> str:
    """The slips in a subject that need no second question: a capital, a full stop, line breaks."""
    text = " ".join(text.split()).rstrip(". ")
    return text if slices.TYPE_PREFIX.match(text) else text[:1].upper() + text[1:]


def clean_path(path: str) -> str:
    """The path as git writes it, or "" when it is none inside the repository."""
    path = path.strip().strip("`")
    pure = PurePosixPath(path)
    if not path or pure.is_absolute() or {"..", ".git"} & set(pure.parts) or re.search(r"[\\\n`]", path):
        return ""
    return "" if str(pure) == "." else str(pure)


def approve_gates(job: Job, request: dict, changes: list[dict], files: list[str]) -> list[dict]:
    """Files that decide what is checked are only changed with the owner's yes. A new one is judged once it is there
    to be read."""
    config = slop_config(job)
    for change in changes:
        change["gate_files"] = [path for path in files
                                if slices.in_scope(path, change["files"]) and slop.is_protected(path, config)]
    gates = sorted({path for change in changes for path in change["gate_files"]})
    if not gates:
        return changes
    request["plan"] = changes
    job.run.save()
    why = "; ".join(change["title"] for change in changes if change["gate_files"])
    raise NeedsPerson("gates", f"The plan ({why}) changes files that decide what is checked: {', '.join(gates)}. "
                      "Allow that? Instead of no you can say what to do without them.", ["yes", "no"])
