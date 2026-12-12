"""`nonslop ci`: wait until every check on a pull request's head has finished, then say how it went.

  nonslop ci <pr> [--timeout SECONDS] [--interval SECONDS]

Reads the pull request and its head's check runs and commit statuses over the GitHub REST API
(`gh api`; `gh pr` uses GraphQL, which cloud sessions refuse), every --interval seconds (default 30,
at least 5). Prints one line when a check finishes or the number still running changes, not one per poll.
Exit 0 every check passed, or the pull request is merged; 1 a check failed; 2 --timeout (default 1800)
passed with checks still running; 3 no check appeared within GRACE seconds of the head; 4 GitHub could
not be read; 5 the pull request is closed unmerged; 64 usage error (2 already means timeout); 130 Ctrl-C.
"""

import json
import math
import subprocess
import sys
import time

from nonslop_config import pull_from_rest, usage_error

USAGE = "usage: nonslop ci <pr> [--timeout SECONDS] [--interval SECONDS]"
GRACE = 120  # right after a push, GitHub has not created the check runs yet
TRIES = 3
BASE = "repos/{owner}/{repo}"  # gh fills in the repository of the working directory

# Module-level so the tests can run the loop on a fake clock; the command has no flag for them.
clock = time.monotonic
sleep = time.sleep


class Unreadable(Exception):
    pass


def classify(runs: list, statuses: list) -> list[tuple[str, str, str, str]]:
    """(key, name, state, url) per check, state pass, fail or pending.
    Twin of `Guard.ci_problem` in scripts/guard.py: keep both classifications the same."""
    checks = [(f"run {r.get('id', r.get('name'))}", str(r.get("name")),
               "pending" if r.get("status") != "completed" else
               "pass" if r.get("conclusion") in ("success", "neutral", "skipped") else "fail",
               str(r.get("details_url") or r.get("html_url") or ""))
              for r in runs if isinstance(r, dict)]
    checks += [(f"status {s.get('context')}", str(s.get("context")),
                {"success": "pass", "pending": "pending"}.get(str(s.get("state")), "fail"), str(s.get("target_url") or ""))
               for s in statuses if isinstance(s, dict)]
    return checks


def api(path: str) -> object:
    """One REST answer, retried on failure; raises Unreadable with gh's error after the last try."""
    error = ""
    for attempt in range(TRIES):
        if attempt:
            sleep(5)
        try:
            result = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=40, check=False)
        except FileNotFoundError:
            raise Unreadable("gh is not installed") from None
        except subprocess.TimeoutExpired:
            error = f"gh api {path} timed out"
            continue
        if result.returncode == 0:
            try:
                return json.loads(result.stdout)
            except json.JSONDecodeError:
                error = f"gh api {path} did not return JSON"
                continue
        error = result.stderr.strip() or f"gh api {path} exited {result.returncode}"
        if "HTTP 404" in error:
            break  # another try will not make it exist
    raise Unreadable(error)


def pages(path: str, key: str) -> list:
    items: list = []
    for page in range(1, 11):
        data = api(f"{path}?per_page=100&page={page}")
        if not isinstance(data, dict) or not isinstance(data.get(key), list):
            raise Unreadable(f"gh api {path}: no {key} list in the answer")
        items += data[key]
        if len(data[key]) < 100:
            return items
    raise Unreadable(f"gh api {path}: more than 1000 {key}")


def closed(pr: int, pull: dict | None) -> int | None:
    """The exit code when the pull request is no longer open, else None."""
    if pull is None:
        raise Unreadable(f"#{pr}: the pull request answer has no head")
    if pull["state"] == "MERGED":
        print(f"nonslop ci: #{pr} is merged")
        return 0
    if pull["state"] == "CLOSED":
        print(f"nonslop ci: #{pr} is closed without merging")
        return 5
    return None


def report(checks: list, seen: dict) -> None:
    """One line per check that finished since the last poll (a re-run that finishes again prints again)."""
    for key, name, state, url in checks:
        if state != "pending" and seen.get(key) != state:
            print(f"pass  {name}" if state == "pass" else f"FAIL  {name}  {url}".rstrip(), flush=True)
        seen[key] = state


def verdict(pr: int, head: str, checks: list) -> int:
    failed = sum(state == "fail" for _, _, state, _ in checks)
    if failed:
        print(f"nonslop ci: #{pr} at {head[:9]}: {failed} of {len(checks)} checks failed")
        return 1
    print(f"nonslop ci: #{pr} at {head[:9]}: all {len(checks)} checks passed")
    return 0


def wait(pr: int, timeout: float, interval: float, grace: float = GRACE) -> int:
    start = clock()
    head, since, seen, running = "", start, {}, -1
    while True:
        pull = pull_from_rest(api(f"{BASE}/pulls/{pr}"))
        if (code := closed(pr, pull)) is not None:
            return code
        if pull["headRefOid"] != head:
            word = "head moved to" if head else "waiting on"
            head, since, seen, running = pull["headRefOid"], clock(), {}, -1
            print(f"nonslop ci: #{pr} {word} {head[:9]}", flush=True)
        checks = classify(pages(f"{BASE}/commits/{head}/check-runs", "check_runs"),
                          pages(f"{BASE}/commits/{head}/status", "statuses"))
        report(checks, seen)
        pending = [name for _, name, state, _ in checks if state == "pending"]
        if checks and not pending:
            return verdict(pr, head, checks)
        if not checks and clock() - since >= grace:
            print(f"nonslop ci: #{pr} at {head[:9]}: no checks ran within {grace:g}s")
            return 3
        if clock() - start >= timeout:
            print(f"nonslop ci: #{pr} at {head[:9]}: timed out after {timeout:g}s; still running:")
            print("\n".join(f"  {name}" for name in pending) or "  (no checks yet)")
            return 2
        if pending and len(pending) != running:
            running = len(pending)
            print(f"nonslop ci: {running} still running", flush=True)
        sleep(interval)


def cmd_ci(args: list[str]) -> int:
    rest, timeout, interval = list(args), 1800.0, 30.0
    try:
        pr = int(rest.pop(0))
        while rest:
            arg = rest.pop(0)
            if arg == "--timeout":
                timeout = float(rest.pop(0))
            elif arg == "--interval":
                interval = float(rest.pop(0))
            else:
                raise ValueError
        if pr <= 0 or not math.isfinite(timeout) or timeout <= 0 or not math.isfinite(interval) or interval < 5:
            raise ValueError
    except (IndexError, ValueError):
        usage_error(USAGE, 64)  # 2 already means timeout
    try:
        return wait(pr, timeout, interval)
    except Unreadable as error:
        print(f"nonslop ci: could not read #{pr} from GitHub: {error}", file=sys.stderr)
        return 4
    except KeyboardInterrupt:
        print()
        return 130
