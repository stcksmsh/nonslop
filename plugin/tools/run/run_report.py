"""What a run tells its owner: the state of every change, what it cost, and the exact command that goes on from there."""

import shlex
import time

import run_engine
from run_model import duration
from run_state import Busy, Run, totals

STATES = {"open": "Not started", "build": "Being built", "commit": "Being built", "verify": "Being checked",
          "review": "Being reviewed", "passed": "Ready", "ready": "Ready", "done": "Merged", "dropped": "Dropped"}


def command(run: Run, *more: str) -> str:
    return " ".join(["nonslop run --resume", run.id, *more])


def state(run: Run) -> str:
    """What the run came to: `done` when every change is ready, merged or dropped and nothing is left to do."""
    data = run.data
    planned = all(request.get("planned") or request.get("dropped") for request in data["requests"])
    settled = all(item["stage"] in ("ready", *run_engine.OVER) and not item.get("note") for item in data["slices"])
    return "done" if planned and settled and not run_engine.open_questions(data) else "waiting"


def now(run: Run) -> str:
    """The status at this moment: a run nobody works on that says `running` was cut off."""
    if run.data["status"] != "running":
        return run.data["status"]
    try:
        with run.held():
            return "interrupted"
    except Busy:
        return "running"


def count(number: int, thing: str) -> str:
    return f"{number} {thing}{'' if number == 1 else 's'}"


def money(run: Run) -> str:
    cost = totals(run.calls())
    parts = ", ".join(f"{role} ${part['cost_usd']:.2f}" for role, part in cost["by_role"].items())
    unknown = cost["calls_without_a_price"]
    return (f"${cost['cost_usd']:.2f} for {count(cost['calls'], 'model call')} and {count(cost['turns'], 'turn')}"
            + (f" ({parts})" if parts else "")
            + (f"; {count(unknown, 'call')} ended before saying what it cost and {'is' if unknown == 1 else 'are'} counted at "
               f"the cap: at most ${cost['at_most_usd']:.2f} together" if unknown else ""))


def change(item: dict, base: str, run: Run) -> list[str]:
    """One change, with what the owner can do about it."""
    head = f"{STATES[item['stage']]}: {item['title']}"
    if item["stage"] == "dropped":
        return [f"{head} ({item.get('why', '')})"]
    if item["stage"] != "ready":
        return [head, *([f"  waiting: {item['waits']}"] if item.get("waits") else [])]
    return [head, *ready(item, base, run)]


def ready(item: dict, base: str, run: Run) -> list[str]:
    branch = item["branch"]
    verdict = (item.get("verdict") or {}).get("verdict", "")
    review = "accepted by you with open findings" if item.get("accepted") else {
        "clean": "clean", "minor": "nothing that has to be fixed; it remarks"}.get(verdict, verdict)
    remarks = [*(item["findings"] if item.get("accepted") else []), *item.get("minor", [])]
    lines = [f"  branch   {branch} at {item['head'][:9]}", f"  review   {review}",
             *(f"           - {' '.join(text.split())}" for text in remarks)]
    if item.get("extra"):
        lines += ["  added    files beyond the plan", *(f"           - {text}" for text in item["extra"])]
    lines.append(f"  see it   git diff {base}...{branch}")
    if item.get("pr"):
        lines.append(f"  pull     #{item['pr']} {item.get('url', '')}".rstrip())
    else:
        lines.append(f"  take it  git switch {base.removeprefix('origin/')} && git merge {branch}")
        if base.startswith("origin/"):
            lines.append(f"  or open a pull request: {command(run, '--pr')}")
    return [*lines, *([f"  but      {item['note']}"] if item.get("note") else [])]


def questions(run: Run) -> list[str]:
    asked = run_engine.open_questions(run.data)
    if not asked:
        return []
    lines = ["A question for you:" if len(asked) == 1 else f"{len(asked)} questions for you:"]
    for name, holder in asked:
        lines += ["", *asking(holder["question"])]
        about = ["--about", name] if len(asked) > 1 else []
        sample = (holder["question"]["options"] or ["<your answer>"])[0]
        lines.append(f"  answer with: {command(run, *about, '--answer', shlex.quote(sample))}")
    return [*lines, "", "The answer can also be your own words, or `stop` to drop the change."]


def asking(question: dict) -> list[str]:
    return [*(f"  {line}" for line in question["text"].splitlines()),
            *(f"    {number}. {option}" for number, option in enumerate(question["options"], 1))]


def final(run: Run, base: str) -> str:
    data = run.data
    blocks = ["\n".join(change(item, base, run)) for item in data["slices"] if not item.get("question")]
    blocks.append("\n".join(questions(run)))
    if data["status"] == "stopped":
        more = [f"--budget {data['options']['budget'] * 2:g}"] if data.get("over_budget") else []
        blocks.append(f"Stopped: {data['reason']}\nTo go on: {command(run, *more)}")
    elif data["status"] == "waiting" and not run_engine.open_questions(data):
        blocks.append(f"To go on: {command(run)}")
    return "\n" + "\n\n".join(filter(None, [*blocks, f"Cost: {money(run)}"]))


def result(run: Run) -> dict:
    """The same for a program."""
    data = run.data
    keys = ("title", "branch", "stage", "head", "accepted", "minor", "extra", "pr", "url", "note", "waits", "why")
    return {"run": run.id, "status": now(run), "reason": data.get("reason", ""), "title": data["title"],
            "base": data["base"], "seconds": round(data.get("seconds", 0), 1), "budget_usd": data["options"]["budget"],
            "cost": totals(run.calls()),
            "changes": [{key: item[key] for key in keys if item.get(key)}
                        | {"verdict": (item.get("verdict") or {}).get("verdict", "")} for item in data["slices"]],
            "questions": [{"about": name, **{key: holder["question"][key] for key in ("kind", "text", "options")}}
                          for name, holder in run_engine.open_questions(data)]}


def overview(runs: list[Run], limit: int = 10) -> str:
    """The last runs, the newest at the end, where a terminal shows it."""
    if not runs:
        return 'No runs yet. Start one: nonslop run "<what you want changed>"'
    out = []
    for run in runs[-limit:]:
        status, age = now(run), duration(max(0.0, time.time() - run.data["updated"]))
        cost = totals(run.calls())
        most = "at most " if cost["calls_without_a_price"] else ""
        out.append(f"{run.id}\n  {status}, {age} ago, {most}${cost['at_most_usd']:.2f}: {run.data['title']}")
        out += [f"  {STATES[item['stage']].lower()}{', asks you' if item.get('question') else ''}: {item['title']} "
                f"({item['branch']})" for item in run.data["slices"] if item["stage"] not in run_engine.OVER]
        if asked := questions(run):
            out += ["", *(f"  {line}".rstrip() for line in asked), ""]
        elif status in ("waiting", "stopped", "interrupted"):
            out.append(f"  to go on: {command(run)}")
    return "\n".join(out)
