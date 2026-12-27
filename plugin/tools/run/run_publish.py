"""What happens to a slice that is ready, when the owner asked for more than a branch: the pull request, its CI, the
merge. Only `--pr` and `--merge` lead here. Everything can be done twice: a resume goes through it again.
"""

import contextlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import ci_wait
import run_checks
import run_pack
import run_roles
import run_tree
import slice_cli
import slices
from nonslop_config import attribution_lines, git_out
from run_build import by_slug, failed, record_of
from run_model import Job
from run_project import NeedsPerson, Project, committed
from run_words import plain

CI_FAILURES = 2  # after so many the owner is asked: what passes here and not there is seldom the change's fault
CI_FILES = re.compile(r"^(\.github/workflows/.+\.ya?ml|\.circleci/config\.yml|\.travis\.yml|azure-pipelines\.yml|Jenkinsfile"
                      r"|\.buildkite/.+|\.gitlab-ci\.yml)$")
PULLS = "repos/{owner}/{repo}/pulls"  # gh fills in the repository of the folder it runs in


def on_origin(job: Job) -> bool:
    return job.project.base_ref.startswith("origin/")


def wanted(job: Job, item: dict) -> bool:
    """Whether --pr or --merge still has something to do for this commit."""
    options = job.run.data["options"]
    return bool(options.get("pr") or options.get("merge")) and item.get("published") != item["head"]


def merge_settings(config: dict | None, key: str) -> list[object]:
    """What the file says for `[merge] key`, then what each of its profiles does. Which profile counts is only an
    environment variable, so the strictest of them holds."""
    config = config or {}
    profiles = config.get("profile")
    tables = [config, *(profiles.values() if isinstance(profiles, dict) else [])]
    merges = [table.get("merge", {}) for table in tables if isinstance(table, dict)]
    return [merge.get(key) if isinstance(merge, dict) else merge for merge in merges]


def owner_merges(config: dict | None) -> bool:
    """Whether merging waits for the owner. As at session start, a policy that is not known is taken for the strict one."""
    return any(policy not in (None, "auto") for policy in merge_settings(config, "coordinator"))


def merge_refusal(project: Project) -> str:
    """Why this program may not merge here, or "". An origin's pull request, CI and rules are never gone around by
    merging on this machine, and whoever starts an agent has not thereby said yes to a merge."""
    if project.ruled_by.problem:
        return f"{project.ruled_by.problem}, so whether the owner allows this merge is not known. Try again, or leave --merge out"
    # The default branch decides. What is checked out, and the base where it is another branch, can only be stricter.
    configs = [project.ruled_by.config, project.config, *(committed(project.main, ref) for ref in (project.base_ref, "HEAD"))]
    if any(map(owner_merges, configs)) and (os.environ.get("CLAUDECODE") or not sys.stdin.isatty()):
        return ('this project leaves merging to its owner ([merge] coordinator is not "auto"). Leave --merge out (--pr opens a '
                "pull request), or have the owner run this in their own terminal")
    if project.base_ref.startswith("origin/"):
        return ""
    remotes = git_out(["remote"], project.main)[1].split()
    if "origin" in remotes:
        return f"--merge needs `{project.base}` on origin as it is here: push it first, or leave --merge out"
    if remotes:
        return (f"--merge merges through a remote named origin, or on this machine when there is no remote at all; here "
                f"there is {', '.join(remotes)}. Leave --merge out and push the branch yourself")
    return ""


def leave(item: dict, note: str) -> None:
    """Done with this commit as far as this run goes. `note` is what the owner has to know; a resume tries again."""
    item |= {"published": item["head"], "note": note}


def publish(job: Job, item: dict) -> None:
    project, main, head = job.project, job.project.main, item["head"]
    item["note"] = ""
    project.refresh()
    if run_tree.tip(main, item["branch"]) != head or not run_tree.contains(main, head, project.base_ref):
        item["stage"] = "verify"  # the base moved on: what is merged has to be what was checked
        return None
    if not on_origin(job):
        return merge_here(job, item, head)
    if not push(job, item, head) or not (item.get("pr") or open_pull(job, item)):
        return None
    return after_ci(job, item, watch(job, item))


# ---------------------------------------------------------------- pull request

def gh(job: Job, method: str, path: str, body: dict) -> tuple[dict, str]:
    """GitHub's answer to a change, and what went wrong."""
    try:
        done = subprocess.run(["gh", "api", "-X", method, path, "--input", "-"], cwd=job.project.main, input=json.dumps(body),
                              capture_output=True, text=True, timeout=90, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {}, str(error)
    answer = None
    with contextlib.suppress(json.JSONDecodeError):
        answer = json.loads(done.stdout)
    answer = answer if isinstance(answer, dict) else {}
    if done.returncode == 0:
        return answer, ""
    details = [entry.get("message", "") for entry in answer.get("errors") or [] if isinstance(entry, dict)]
    return answer, "; ".join(filter(None, [done.stderr.strip()[-300:], *details])) or f"gh exited {done.returncode}"


def push(job: Job, item: dict, head: str) -> bool:
    code, _, error = run_tree.git(["push", "-q", "origin", f"{head}:refs/heads/{item['branch']}"], job.project.main)
    if code != 0:
        leave(item, f"it could not be pushed: {error[-300:]}")
    return code == 0


def open_pull(job: Job, item: dict) -> bool:
    """Find or open the pull request of the pushed branch."""
    pulls, error = slice_cli.pull_requests(job.project.main)
    if pulls is None:
        leave(item, f"it was pushed, but GitHub could not be read, so no pull request was opened: {error}")
        return False
    known = pulls.get(item["branch"])
    if known and known["state"] == "OPEN":
        item["pr"] = known["number"]
        return True
    answer, error = gh(job, "POST", PULLS, {"title": plain(item["title"]), "head": item["branch"], "base": job.project.base,
                                            "body": pull_body(job, item)})
    if error or not answer.get("number"):
        leave(item, f"it was pushed, but the pull request could not be opened: {error or 'GitHub gave no number'}")
        return False
    item |= {"pr": answer["number"], "url": answer.get("html_url", "")}
    job.say(f"Pull request #{item['pr']}: {item['url']}")
    job.run.save()
    return True


def pull_body(job: Job, item: dict) -> str:
    """One line per "Done means" item with what the review found for it, as a builder's pull request has."""
    evidence = (item.get("verdict") or {}).get("evidence", {})
    request = job.run.data["requests"][item["request"]]
    siblings = [other for other in job.run.data["slices"] if other["request"] == item["request"]]
    lines = [slices.sections(item["brief"])["task"].strip(), "", "Done means:"]
    lines += [f"{number}. {text}" + (f" ({evidence[str(number)]})" if evidence.get(str(number)) else "")
              for number, text in enumerate(item["done"], 1)]
    lines += ["", "Checked: " + ("; ".join(f"`{command}`" for command in job.project.commands()) or "scope and slop checks")]
    for title, entries in (("Files added while building:", item.get("extra")),
                           ("Remarks of the review, left open:", item.get("minor")),
                           ("Findings of the review the owner accepted:", item.get("accepted") and item["findings"]),
                           ("Follows:", [by_slug(job, slug)["title"] for slug in item["after"]])):
        if entries:
            lines += ["", title, run_roles.bullets(entries)]
    lines = plain("\n".join(lines)).splitlines()  # before the one reference that is meant
    if request.get("issue"):
        lines += ["", f"{'Closes' if len(siblings) == 1 else 'Part of'} {request['issue']}"]
    lines += ["", "Outside the slice: none"]
    text = "\n".join(lines)
    credits = set(attribution_lines(text))
    return "\n".join(line for line in text.splitlines() if line.strip() not in credits)


# ---------------------------------------------------------------- CI

def has_ci(job: Job) -> bool:
    return any(CI_FILES.match(path) for path in run_tree.must(
        ["ls-tree", "-r", "--name-only", job.project.base_ref], job.project.main).splitlines())


def watch(job: Job, item: dict) -> int:
    """How CI ended, in the exit codes of ci_wait; 4 when GitHub could not be read."""
    job.say(f"Waiting for CI on #{item['pr']}")
    try:
        # Without a CI file here some service may still report; it gets a moment.
        return ci_wait.wait(item["pr"], 1800.0, 30.0, ci_wait.GRACE if has_ci(job) else 15.0)
    except ci_wait.Unreadable as error:
        item["note"] = str(error)
        return 4


def after_ci(job: Job, item: dict, code: int) -> None:
    number = item["pr"]
    if code == 6:
        return merged(job, item)
    if code == 1:
        return ci_failed(job, item)
    on_file, *by_profile = merge_settings(job.project.ruled_by.config, "allow_no_ci")
    allowed = on_file is True and all(word in (None, True) for word in by_profile) or not (job.project.wired or has_ci(job))
    if job.run.data["options"].get("merge") and (code == 0 or (code == 3 and allowed)):
        return merge_there(job, item)
    return leave(item, {0: "", 2: f"CI on #{number} has not finished yet", 3: f"no CI check passed on #{number}: none ran",
                        4: f"CI on #{number} could not be read: {item['note']}",
                        5: f"#{number} was closed without being merged"}[code])


def ci_failed(job: Job, item: dict) -> None:
    logs = failing_logs(job, item["head"])
    item["ci_failures"] = item.get("ci_failures", 0) + 1
    if item["ci_failures"] >= CI_FAILURES:
        item["feedback"] = f"CI failed, though the checks passed locally:\n{logs}"
        raise NeedsPerson("ci", f"CI on #{item['pr']} failed again, while the same commit passes the checks here:\n"
                          f"{run_pack.cut(logs, 1200)}\nSay what to do, or have the same CI run looked at once more.", ["try again"])
    failed(job, item, f"CI failed on #{item['pr']}", f"CI failed, though the checks passed locally:\n{logs}")


def failing_logs(job: Job, head: str) -> str:
    """What the failed checks said, cut down to the lines around each failure."""
    out = []
    try:
        runs = ci_wait.pages(f"{ci_wait.BASE}/commits/{head}/check-runs", "check_runs")
        statuses = ci_wait.pages(f"{ci_wait.BASE}/commits/{head}/status", "statuses")
    except ci_wait.Unreadable as error:
        return f"(the failed checks could not be read: {error})"
    for _, name, state, url in ci_wait.classify(runs, statuses):
        if state != "fail":
            continue
        text = ""
        if found := re.search(r"/job/(\d+)", url or ""):
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                text = subprocess.run(["gh", "api", f"repos/{{owner}}/{{repo}}/actions/jobs/{found[1]}/logs"],
                                      cwd=job.project.main, capture_output=True, text=True, errors="replace", timeout=90,
                                      check=False).stdout
        lines = [re.sub(r"^\S+Z ", "", line) for line in run_checks.COLOUR.sub("", text).splitlines()]
        out.append(f"check `{name}` failed ({url})\n{run_checks.windows(lines, run_checks.SHOWN // 2)}".rstrip())
    return "\n\n".join(out)


# ---------------------------------------------------------------- merge

def blockers(job: Job, item: dict, head: str) -> list[str]:
    return slices.merge_blockers(record_of(job, item), head, ["verify", "review"], against=job.project.base_ref)


def merge_there(job: Job, item: dict) -> None:
    """Merge the pull request at exactly the commit that was checked and reviewed."""
    main, number, head = job.project.main, item["pr"], item["head"]
    if why := blockers(job, item, head):
        return leave(item, f"#{number} was not merged: {'; '.join(why)}")
    job.project.refresh()
    if why := merge_refusal(job.project):
        return leave(item, f"#{number} was not merged: {why}")
    if not run_tree.contains(main, head, job.project.base_ref):
        item["stage"] = "verify"
        return None
    _, error = gh(job, "PUT", f"{PULLS}/{number}/merge", {"merge_method": "squash", "sha": head,
                                                          "commit_title": f"{plain(item['title'])} (#{number})"})
    if error:
        return leave(item, f"GitHub did not merge #{number}: {error}")
    return merged(job, item)


def merge_here(job: Job, item: dict, head: str) -> None:
    """Move the local base branch on to the checked commit. It contains the base, so nothing else can get in."""
    project = job.project
    if why := merge_refusal(project) or "; ".join(blockers(job, item, head)):
        return leave(item, f"it was not merged: {why}")
    before = project.base_sha
    at = next((entry["path"] for entry in slice_cli.worktree_entries(project.main) if entry["branch"] == project.base), None)
    if at:
        code, _, error = run_tree.git(["merge", "--ff-only", "-q", head], Path(at))
    else:
        code, _, error = run_tree.git(["update-ref", "-m", "run", f"refs/heads/{project.base}", head, before], project.main)
    if code != 0:
        return leave(item, f"it could not be merged into {project.base}: {error[-300:]}")
    return merged(job, item)


def merged(job: Job, item: dict) -> None:
    """The slice is in the base branch, whoever merged it."""
    item |= {"stage": "done", "note": "", "waits": ""}
    slices.touch(job.project.config, job.project.main, item["branch"], status="merged")
    job.project.refresh()
    job.say(f"Merged into {job.project.base}: {item['title']}")
