"""Tests for the hosted service: workers that die in the middle of their work.

Run: python3 tests/test_service_crashes.py
"""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

from service_checks import check, main
from service_fakes import BROKEN, FINDING, Site

TESTS = Path(__file__).resolve().parent


class Killed(BaseException):
    """Stands for the end of the process: nothing after it runs, and the open transaction is lost."""


def test_killed_at_every_step(work: Path) -> None:
    """The worker dies before or after any one call to GitHub or the database; another one finishes the work once."""
    from service.nonslop_service.api import Api
    from service.nonslop_service.db import Database
    site = Site(work)
    site.claude.say = {"findings": [FINDING]}
    repo = site.project()
    left = [0]
    originals = {(owner, name): getattr(owner, name) for owner, name in ((Api, "call"), (Database, "run"), (Database, "insert"))}

    def count_down(moment: str) -> None:
        left[0] -= 1
        if left[0] <= 0:  # and nothing works from then on: a dead program cleans nothing up
            raise Killed(moment)

    def fragile(real):
        def step(*args, **kwargs):
            if threading.current_thread() is not threading.main_thread():
                return real(*args, **kwargs)  # the gateway is another program
            count_down("before")
            answer = real(*args, **kwargs)
            count_down("after")
            return answer
        return step

    # The containers write nothing to the database or to GitHub, so one answer of theirs serves all steps.
    site.pull(repo, files={"calc.py": f"{BROKEN}# first\n"})
    answers, runner = [], site.worker.runner
    real_run = runner.run
    with patch.object(runner, "run", side_effect=lambda *args: answers.append(real_run(*args)) or answers[-1]):
        site.drain()
    canned = patch.object(runner, "run", return_value=answers[0])
    canned.start()
    point = wrong = 0
    while point < 400:
        point += 1
        pull = site.pull(repo, files={"calc.py": f"{BROKEN}# {point}\n"})
        for (owner_, name), real in originals.items():
            setattr(owner_, name, fragile(real))
        left[0] = point
        alive = False
        try:
            site.drain()
            alive = True
        except Killed:
            pass
        finally:
            for (owner_, name), real in originals.items():
                setattr(owner_, name, real)
        if not alive:
            site.db.close()
        for n in range(1, 5):
            site.drain(later=7200 * n)
        key = repo["id"], pull["number"]
        posts = site.github.reviews.get(key, [])
        runs = [run for run in site.github.checks.values() if run["head_sha"] == pull["head"]["sha"]]
        bugs = site.db.value("SELECT COUNT(*) AS v FROM bugs WHERE pr = ?", pull["number"])
        jobs = site.db.value("SELECT COUNT(*) AS v FROM jobs WHERE pr = ? AND state IN ('queued', 'running')", pull["number"])
        found = len(posts), bugs, jobs, [(run["status"], run.get("conclusion")) for run in runs]
        if found != (1, 1, 0, [("completed", "failure")]):
            wrong += 1
            check(f"one comment, one bug and one check after a kill at step {point}", ok=False, detail=found)
        if alive:
            break
    check(f"every one of the {point} steps was tried", 30 < point < 400 and not wrong, point)
    canned.stop()
    check("no token of a dead worker is left", site.db.value("SELECT COUNT(*) AS v FROM model_tokens") == 0)
    site.close()


def test_a_job_that_was_lost(work: Path) -> None:
    """What a worker says about a job that another one has by now changes nothing."""
    site = Site(work)
    site.project()
    queue = site.service.queue
    queue.add("command", site.account("olga")["id"], 1, 1)
    first = queue.claim(("command",))
    second = queue.claim(("command",), now=time.time() + 90000)
    if second is None:  # it rests a little before the next try
        second = queue.claim(("command",), now=time.time() + 180000)
    check("a job of a dead worker is given out again",
          first and second and second["id"] == first["id"] and second["attempts"] == 2, second)
    check("the first worker can neither end it, nor renew it, nor give it back",
          (queue.finish(first), queue.beat(first), queue.retry(first, "x")) == (False, False, "lost"))
    check("the second one can", queue.beat(second) and queue.finish(second))
    site.close()


def test_killed_workers(work: Path) -> None:
    """Real worker processes on one database, some of them killed with SIGKILL while they work."""
    site = Site(work, NONSLOP_WORKERS="2")
    site.claude.say = {"findings": [FINDING]}
    repo = site.project()
    env = {**os.environ, "PYTHONPATH": str(TESTS.parent / "service"), "NONSLOP_DATA": str(site.config.data),
           "NONSLOP_URL": site.config.url, "NONSLOP_WEBHOOKS": "push", "NONSLOP_GITHUB_URL": site.github.url,
           "NONSLOP_GITHUB_API": site.github.url, "NONSLOP_ANTHROPIC_API": site.claude.url,
           "NONSLOP_ANTHROPIC_API_KEY": site.claude.KEY, "NONSLOP_DATABASE_URL": site.config.database_url or "",
           "NONSLOP_DOCKER": site.config.docker, "NONSLOP_RELAY": "test-relay-1", "NONSLOP_PACKAGES": "test-packages-1",
           "NONSLOP_RELAY_ADDRESS": site.config.relay_address, "NONSLOP_PUSH_DELAY": "0", "NONSLOP_WORKERS": "2",
           "NONSLOP_JOB_DISK": "64m", "NONSLOP_ENGINE": site.config.engine}
    log = (work / "workers.log").open("w")

    def start() -> subprocess.Popen:
        return subprocess.Popen([sys.executable, "-m", "nonslop_service", "worker"], env=env, stdout=log, stderr=log)

    pulls = [site.pull(repo, files={"calc.py": f"{BROKEN}# {n}\n"}) for n in range(9)]
    workers = [start() for _ in range(3)]
    try:
        for n in range(6):
            time.sleep(0.7)
            workers[n % 3].kill()
            workers[n % 3].wait()
            workers[n % 3] = start()
        end = time.time() + 120
        while time.time() < end and site.db.value("SELECT COUNT(*) AS v FROM jobs WHERE state IN ('queued', 'running')"):
            now = time.time()  # the rest a dead worker's job takes is not worth the wait
            site.db.run("UPDATE jobs SET run_after = ? WHERE state = 'queued' AND run_after > ?", now, now)
            dead = site.db.all("SELECT id FROM jobs WHERE state = 'running' AND lease < ?", now + 60)
            for job in dead if now > end - 90 else ():
                site.db.run("UPDATE jobs SET lease = 0 WHERE id = ?", job["id"])
            time.sleep(0.5)
    finally:
        for worker in workers:
            worker.terminate()
        for worker in workers:
            worker.wait(60)
        log.close()
    left = [dict(row) for row in site.db.all("SELECT kind, state, attempts, error FROM jobs WHERE state IN ('queued', 'running')")]
    check("all the work is done", not left, left or (work / "workers.log").read_text()[-800:])
    posts = {pull["number"]: len(site.github.reviews.get((repo["id"], pull["number"]), ())) for pull in pulls}
    check("each pull request has its comment once", set(posts.values()) == {1}, posts)
    check("and its check fails", {site.check(pull)["conclusion"] for pull in pulls} == {"failure"},
          [site.check(pull)["conclusion"] for pull in pulls])
    site.close()


if __name__ == "__main__":
    sys.exit(main("service-crashes-", globals()))
