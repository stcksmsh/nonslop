"""`nonslop dispatch`: hand out queued jobs one at a time, at most one heavy job on the machine.

  nonslop dispatch next <queue.toml> --owner ID --pid PID
  nonslop dispatch done <queue.toml> <n>
  nonslop dispatch show <queue.toml>
  nonslop dispatch label <repo-dir> <pr> needs-device|cloud-ok

The queue is `[[job]]` tables with `repo` (path, relative to the queue file), `branch`, `pr`
(optional), `heavy` (default false) and `note`; file order is priority and jobs are numbered from 1.
`next` runs the gate (park: exit 2; a failing check: exit 1), then claims the first job that is not
done, not claimed by a live owner, not heavy while the heavy lock is held, and whose repo and branch
no other live owner holds. A claim records the owner id, the --pid and the time; it is live while
that pid runs, so give a process that outlives the job: a runner script's own pid, or from Claude
Code's Bash tool `--pid $PPID` (the tool's shell's parent is the long-lived claude process). A
reused pid can keep a dead claim alive. `done` does not check who holds the job. Claims, done marks
and the heavy lock live in `<queue>.state.json` beside the queue, so they can be committed with it.
Exit 1 when nothing can be claimed now; 2 on a usage error, and from `next` also on park.
"""

import json
import os
import subprocess
import sys
import time
import tomllib
from contextlib import contextmanager
from pathlib import Path

import gate
from nonslop_config import usage_error

LABELS = {"needs-device": "d93f0b", "cloud-ok": "0e8a16"}
USAGE = __doc__.split("\n\n")[1]


def pid_alive(pid: object) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def load_queue(path: Path) -> list[dict]:
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as error:
        sys.exit(f"nonslop dispatch: cannot read {path}: {error}")
    jobs = data.get("job", [])
    if not isinstance(jobs, list):
        sys.exit(f"nonslop dispatch: {path}: `job` must be [[job]] tables")
    for number, job in enumerate(jobs, 1):
        where = f"{path}: job {number}"
        if not isinstance(job, dict):
            sys.exit(f"nonslop dispatch: {where}: must be a [[job]] table")
        if not isinstance(job.get("repo"), str) or not isinstance(job.get("branch"), str):
            sys.exit(f"nonslop dispatch: {where}: `repo` and `branch` must be strings")
        if not isinstance(job.setdefault("heavy", False), bool):
            sys.exit(f"nonslop dispatch: {where}: `heavy` must be true or false")
        pr = job.get("pr")
        if pr is not None and (not isinstance(pr, int) or isinstance(pr, bool) or pr <= 0):
            sys.exit(f"nonslop dispatch: {where}: `pr` must be a positive number")
        if not isinstance(job.setdefault("note", ""), str):
            sys.exit(f"nonslop dispatch: {where}: `note` must be a string")
    return jobs


def state_path(queue: Path) -> Path:
    return queue.with_suffix(".state.json")


LOCK_NOTED = []


def lock(handle) -> None:
    """flock the queue file. Windows has no fcntl: there the lock is skipped, with one note per command."""
    try:
        import fcntl
    except ImportError:
        if not LOCK_NOTED:
            LOCK_NOTED.append(True)
            print("note: no fcntl on this platform, so the queue is not locked; run one dispatch command at a time",
                  file=sys.stderr)
        return
    fcntl.flock(handle, fcntl.LOCK_EX)


@contextmanager
def locked_state(queue: Path, jobs: list[dict]):
    """Yields the state under an exclusive lock on the queue file, so two `next` calls cannot both
    claim; writes it back atomically if the body returns."""
    with queue.open("rb") as handle:
        lock(handle)
        path = state_path(queue)
        try:
            state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except (OSError, json.JSONDecodeError) as error:
            sys.exit(f"nonslop dispatch: cannot read {path}: {error}")
        state.setdefault("jobs", {})
        state.setdefault("heavy", None)
        for key, record in state["jobs"].items():
            number = int(key) if key.isdigit() else 0
            job = jobs[number - 1] if 1 <= number <= len(jobs) else None
            if job is None or (record.get("repo"), record.get("branch")) != (job["repo"], job["branch"]):
                sys.exit(f"nonslop dispatch: {path}: job {key} does not match the queue "
                         "(was the queue reordered?); fix or remove the state file")
        yield state
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(path)


def release_stale(state: dict) -> None:
    for record in state["jobs"].values():
        owner = record.get("owner")
        if owner and not pid_alive(owner.get("pid")):
            record["owner"] = None
    heavy = state["heavy"]
    if heavy and not pid_alive(heavy.get("pid")):
        state["heavy"] = None


def repo_dir(queue: Path, job: dict) -> Path:
    return (queue.parent / job["repo"]).resolve()


def describe(queue: Path, number: int, job: dict) -> str:
    pr = f" pr #{job['pr']}" if job.get("pr") else ""
    return f"job {number}: {repo_dir(queue, job)} {job['branch']}{pr}{' heavy' if job['heavy'] else ''}  {job['note']}".rstrip()


def cmd_next(queue: Path, owner_id: str, pid: int) -> int:
    jobs = load_queue(queue)
    code = gate.evaluate(queue.parent)
    if code == 2:
        return 2
    if code != 0:
        print("nonslop dispatch: gate failed, nothing claimed")
        return 1
    with locked_state(queue, jobs) as state:
        release_stale(state)
        records = state["jobs"]
        held = {(repo_dir(queue, r), r["branch"]): r["owner"]["id"] for r in records.values() if r.get("owner")}
        for number, job in enumerate(jobs, 1):
            record = records.get(str(number), {})
            if record.get("done") or record.get("owner"):
                continue
            if job["heavy"] and state["heavy"]:
                continue
            holder = held.get((repo_dir(queue, job), job["branch"]))
            if holder is not None and holder != owner_id:
                continue
            claim = {"id": owner_id, "pid": pid, "time": int(time.time())}
            records[str(number)] = {"repo": job["repo"], "branch": job["branch"], "done": False, "owner": claim}
            if job["heavy"]:
                state["heavy"] = {"job": number, **claim}
            print(describe(queue, number, job))
            return 0
        open_jobs = sum(not records.get(str(n), {}).get("done") for n in range(1, len(jobs) + 1))
        print("nonslop dispatch: every job is done" if not open_jobs else
              f"nonslop dispatch: {open_jobs} job(s) not done, none claimable now (claimed, heavy lock or branch held)")
        return 1


def cmd_done(queue: Path, number: int) -> int:
    jobs = load_queue(queue)
    if not 1 <= number <= len(jobs):
        sys.exit(f"nonslop dispatch: no job {number} in {queue} (jobs 1-{len(jobs)})")
    job = jobs[number - 1]
    with locked_state(queue, jobs) as state:
        record = state["jobs"].setdefault(str(number), {"repo": job["repo"], "branch": job["branch"]})
        record.update(done=True, owner=None, done_at=int(time.time()))
        if state["heavy"] and state["heavy"].get("job") == number:
            state["heavy"] = None
    print(f"done {describe(queue, number, job)}")
    return 0


def cmd_show(queue: Path) -> int:
    jobs = load_queue(queue)
    path = state_path(queue)
    try:
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, json.JSONDecodeError) as error:
        sys.exit(f"nonslop dispatch: cannot read {path}: {error}")
    records, heavy = state.get("jobs", {}), state.get("heavy")
    rows = [("#", "repo", "branch", "pr", "heavy", "owner", "lock", "done", "note")]
    for number, job in enumerate(jobs, 1):
        record = records.get(str(number), {})
        owner = record.get("owner")
        who = f"{owner['id']} pid {owner['pid']}{'' if pid_alive(owner['pid']) else ' (dead)'}" if owner else "-"
        lock = "held" if heavy and heavy.get("job") == number else "-"
        if lock == "held" and not pid_alive(heavy.get("pid")):
            lock = "stale"
        rows.append((str(number), job["repo"], job["branch"], str(job.get("pr") or "-"),
                     "yes" if job["heavy"] else "no", who, lock, "yes" if record.get("done") else "no", job["note"]))
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]) - 1)]
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row[:-1], widths, strict=True)) + "  " + row[-1])
    return 0


def gh_api(repo: Path, *args: str) -> subprocess.CompletedProcess:
    # `{owner}/{repo}` is filled in by gh from the repository in the working directory.
    try:
        return subprocess.run(["gh", "api", *args], cwd=repo, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        sys.exit("nonslop dispatch: gh is not installed")


def cmd_label(repo: Path, pr: int, label: str) -> int:
    if not repo.is_dir():
        sys.exit(f"nonslop dispatch: {repo} is not a directory")
    other = next(name for name in LABELS if name != label)
    found = gh_api(repo, f"repos/{{owner}}/{{repo}}/labels/{label}")
    if found.returncode != 0:
        if "HTTP 404" not in found.stderr:
            sys.exit(f"nonslop dispatch: looking up label {label} failed: {found.stderr.strip()}")
        made = gh_api(repo, "-X", "POST", "repos/{owner}/{repo}/labels", "-f", f"name={label}", "-f", f"color={LABELS[label]}")
        if made.returncode != 0:
            sys.exit(f"nonslop dispatch: creating label {label} failed: {made.stderr.strip()}")
    added = gh_api(repo, "-X", "POST", f"repos/{{owner}}/{{repo}}/issues/{pr}/labels", "-f", f"labels[]={label}")
    if added.returncode != 0:
        sys.exit(f"nonslop dispatch: adding {label} to #{pr} failed: {added.stderr.strip()}")
    removed = gh_api(repo, "-X", "DELETE", f"repos/{{owner}}/{{repo}}/issues/{pr}/labels/{other}")
    if removed.returncode != 0 and "HTTP 404" not in removed.stderr:
        sys.exit(f"nonslop dispatch: removing {other} from #{pr} failed: {removed.stderr.strip()}")
    print(f"#{pr}: {label} set, {other} removed")
    return 0


def positive_int(text: str) -> int:
    if not text.isdigit() or int(text) <= 0:
        usage_error(USAGE)
    return int(text)


def cmd_dispatch(args: list[str]) -> int:
    if len(args) < 2:
        usage_error(USAGE)
    command, rest = args[0], args[1:]
    if command == "next":
        queue, options = Path(rest[0]), rest[1:]
        if len(options) % 2 or any(key not in ("--owner", "--pid") for key in options[::2]):
            usage_error(USAGE)
        values = dict(zip(options[::2], options[1::2], strict=True))
        if not values.get("--owner") or "--pid" not in values:
            usage_error(USAGE)
        return cmd_next(queue, values["--owner"], positive_int(values["--pid"]))
    if command == "done" and len(rest) == 2:
        return cmd_done(Path(rest[0]), positive_int(rest[1]))
    if command == "show" and len(rest) == 1:
        return cmd_show(Path(rest[0]))
    if command == "label" and len(rest) == 3 and rest[2] in LABELS:
        return cmd_label(Path(rest[0]), positive_int(rest[1]), rest[2])
    usage_error(USAGE)
