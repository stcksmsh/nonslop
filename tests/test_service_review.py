"""Tests for the hosted service, from a webhook to the comment on the pull request, with GitHub, Claude and Docker faked.

Run: python3 tests/test_service_review.py
"""
import importlib.util
import json
import sys
import threading
import time
from pathlib import Path

import harness

passed = failed = 0


def check(name: str, ok: object, detail: object = "") -> None:
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {name}{f': {detail}' if detail != '' else ''}")


def bodies(posted: list[dict]) -> str:
    return "\n".join([post["body"] for post in posted] + [line["body"] for post in posted for line in post.get("comments", ())])


def test_bug_found_fixed_merged(work: Path) -> None:
    """The whole life of a bug: found with a proof, commented on, fixed by a push, counted when the change is merged."""
    site = Site(work)
    repo, pull = site.broken(private=True)
    key = repo["id"], pull["number"]
    check("a pull request is queued and nothing is posted yet", not site.github.checks and not site.github.reviews)
    check("the review runs, then it is published", site.drain() == ["review", "publish"], site.db.all("SELECT * FROM jobs"))
    run, posts = site.check(pull), site.github.reviews.get(key, [])
    check("the check fails and says how many bugs", (run["status"], run["conclusion"]) == ("completed", "failure")
          and run["output"]["title"] == "1 proven bug", run)
    check("one review is posted, with the bug on its line", len(posts) == 1 and
          [(line["path"], line["line"]) for line in posts[0]["comments"]] == [("calc.py", 2)], posts)
    said = bodies(posts)
    check("the comment holds the command and the test", "python3 proof_add.py" in said and "assert calc.add(1, -1) == 0" in said)
    review = site.db.one("SELECT * FROM reviews")
    check("the cost is what the model's usage says",
          0 < review["cost"] == site.db.value("SELECT SUM(cost) AS v FROM usage") and review["state"] == "done", dict(review))
    check("the real key reached the model, not the review",
          [seen[0].get("x-api-key") or seen[0].get("X-Api-Key") for seen in site.claude.seen] == [site.claude.KEY])

    site.claude.say = {"findings": []}
    site.push(repo, pull, {"calc.py": GOOD + "\n# fixed\n"})
    site.drain()
    bug = site.db.one("SELECT * FROM bugs")
    check("the push that repairs it settles the bug", (bug["state"], bug["checked_sha"]) == ("fixed", pull["head"]["sha"]), dict(bug))
    run = site.check(pull)
    check("the check turns green and mentions the repair", run["conclusion"] == "success"
          and "1 earlier bug of this pull request no longer fails" in run["output"]["summary"], run)
    check("no second comment", len(site.github.reviews[key]) == 1)

    pull |= {"state": "closed", "merged": True}
    site.deliver(*site.github.pull_event("closed", repo, pull))
    site.drain()
    numbers = site.service.numbers(site.account("olga")["id"], {repo["id"]})
    check("the bug counts as fixed before the merge", (numbers["fixed"], numbers["settled"], numbers["share"]) == (1, 1, 1.0), numbers)
    site.close()


def test_bug_that_stays(work: Path) -> None:
    """The model overlooks a known bug on the next push, but its proof still fails; then the change is merged with it."""
    site = Site(work)
    repo, pull = site.broken()
    site.drain()
    site.claude.say = {"findings": []}
    site.push(repo, pull, {"other.py": "x = 1\n"})
    site.drain()
    check("the bug is still reported by the check", site.check(pull)["conclusion"] == "failure", site.check(pull))
    check("but not commented on again", len(site.github.reviews[repo["id"], 1]) == 1)

    site.claude.say = {"findings": [FINDING | {"title": "Negative numbers are added with the wrong sign", "line": 3}]}
    site.push(repo, pull, {"other.py": "x = 2\n"})
    site.drain()
    check("the same bug under a new title is not a second bug", site.db.value("SELECT COUNT(*) AS v FROM bugs") == 1)

    pull["head"]["sha"] = site.github.commit(repo, {"other.py": "x = 3\n"}, pull["head"]["sha"])
    pull |= {"state": "closed", "merged": True}
    checks = len(site.github.checks)
    site.deliver(*site.github.pull_event("closed", repo, pull))
    site.drain()
    check("a last look at the merged commit says it shipped", site.db.one("SELECT state FROM bugs")["state"] == "shipped")
    check("and that look posts nothing", len(site.github.checks) == checks)
    site.close()


def test_rechecks(work: Path) -> None:
    """With reviews on push turned off, a push runs only the proofs, which costs nothing."""
    site = Site(work)
    new = {"id": "f2", "title": "half fails for odd numbers", "severity": "medium", "file": "half.py", "line": 2, "why": "x",
           "proof": {"files": {"p2.py": "import half\nassert half.half(3) == 1.5\n"}, "command": ["python3", "p2.py"],
                     "status": "unproven", "result": "new-code"}}
    site.claude.say = {"findings": [FINDING, new, FINDING | {"title": "Only a hunch", "proof": {"status": "unproven"}}]}
    repo = site.project()
    pull = site.pull(repo, files={"calc.py": BROKEN, "half.py": "def half(a):\n    return a // 2\n"})
    site.drain()
    said = bodies(site.github.reviews[repo["id"], 1])
    check("a bug in new code says what its proof shows", "there is no old version to compare with" in said)
    check("a suspicion is listed in the check, not commented", "Only a hunch" not in said and
          "1 suspicion without proof" in site.check(pull)["output"]["summary"], site.check(pull))
    account = site.account("olga")["id"]
    site.db.run("UPDATE accounts SET settings = ? WHERE id = ?", json.dumps({"on_push": False}), account)
    asked = len(site.claude.seen)
    site.push(repo, pull, {"half.py": "def half(a):\n    return a / 2\n"})
    site.drain()
    states = {bug["title"]: bug["state"] for bug in site.db.all("SELECT title, state FROM bugs")}
    check("each proof decides about its own bug", states == {FINDING["title"]: "open", new["title"]: "fixed"}, states)
    run = site.check(pull)
    check("the check names what is left", (run["conclusion"], run["output"]["title"]) == ("failure", "1 earlier bug still there"), run)
    site.push(repo, pull, {"calc.py": GOOD})
    site.drain()
    check("without bugs left the check does not claim a review", site.check(pull)["conclusion"] == "neutral", site.check(pull))
    check("no model call for any of it", len(site.claude.seen) == asked)
    site.push(repo, pull, {"calc.py": GOOD + "# more\n"})
    check("with nothing to run again a push starts nothing", site.drain() == [])
    site.close()


def test_unfinished(work: Path) -> None:
    site = Site(work)
    site.claude.say = {"findings": [], "complete": False, "stopped": "it reached the spending limit",
                       "notes": ["This change touches many projects."]}
    repo = site.project()
    pull = site.pull(repo)
    site.drain()
    run = site.check(pull)
    check("a review that was cut short does not turn the check green", run["conclusion"] == "neutral"
          and run["output"]["title"] == "The review did not finish" and "spending limit" in run["output"]["summary"]
          and "many projects" in run["output"]["summary"], run)
    for said in ("no json at all", {"findings": [{"title": "x"}]}, {"findings": [FINDING | {"file": "../../etc/passwd"}]}):
        site.claude.say = said
        site.push(repo, pull, {"n.py": f"{len(json.dumps(said))}\n"})
        site.drain(later=3600)
        run = site.check(pull)
        check(f"an answer that breaks the contract is no verdict: {str(said)[:30]}", run["conclusion"] == "neutral"
              and run["output"]["title"] == "The review could not run", run)
    site.close()


def test_comments(work: Path) -> None:
    site = Site(work)
    site.claude.say = {"findings": [FINDING]}
    repo = site.project()
    for login, level in (("wes", "write"), ("rita", "read")):
        site.github.user(login)
        site.github.access[repo["id"], login] = level
    pull = site.pull(repo, author="eve", fork=True)
    site.drain()
    run = site.check(pull)
    check("a stranger's fork waits for a yes", run["conclusion"] == "neutral" and "comes from a fork" in run["output"]["summary"]
          and not site.claude.seen, run)

    def say(login: str, body: str) -> list[str]:
        site.deliver(*site.github.comment_event(repo, pull, login, body))
        return site.drain()

    for login in ("eve", "rita"):
        say(login, "/nonslop review")
        check(f"{login} cannot start a review", not site.claude.seen)
    say("eve", "/nonslop help")
    check("and gets no answer", not site.github.comments)
    check("words around the command are no command", say("wes", "I would not run /nonslop review here") == [])
    check("someone who can write starts it", say("wes", "/nonslop review") == ["command", "review", "publish"])
    check("the review says who asked", site.db.one("SELECT cause FROM reviews WHERE state = 'done'")["cause"] == "asked by wes")
    said = bodies(site.github.reviews[repo["id"], 1])
    word = said.partition("/nonslop false-alarm ")[2].partition("`")[0]
    say("rita", f"/nonslop false-alarm {word}")
    check("a reader cannot mark a false alarm", site.check(pull)["conclusion"] == "failure")
    say("wes", f"/nonslop false-alarm {word}")
    answers = site.github.comments[repo["id"], 1]
    check("a false alarm is answered and turns the check green", len(answers) == 1 and "Marked as a false alarm" in
          answers[0]["body"] and site.check(pull)["conclusion"] == "success", (answers, site.check(pull)))
    say("wes", "/nonslop false-alarm %")
    check("a wrong id is said to be wrong", "no bug with that id" in site.github.comments[repo["id"], 1][-1]["body"])
    say("wes", "/nonslop review")
    check("the same bug is not reported again", len(site.github.reviews[repo["id"], 1]) == 1
          and site.check(pull)["conclusion"] == "success")
    say("wes", "/nonslop help")
    check("help lists the commands", "/nonslop stop" in site.github.comments[repo["id"], 1][-1]["body"])
    event, payload = site.github.comment_event(repo, pull, "wes", "/nonslop review")
    payload["sender"] = {"id": 1, "login": "bot", "type": "Bot"}
    site.deliver(event, payload)
    check("bots are not obeyed", site.drain() == [])
    site.close()


def test_settings(work: Path) -> None:
    site = Site(work)
    repo = site.project()
    draft = site.pull(repo, draft=True)
    check("a draft is left alone, without a check", site.drain() == [] and site.check(draft)["status"] is None)
    draft["draft"] = False
    site.deliver(*site.github.pull_event("ready_for_review", repo, draft))
    site.drain()
    check("until it is ready", site.check(draft)["conclusion"] == "success")
    site.deliver(*site.github.pull_event("reopened", repo, draft))
    check("a commit that was reviewed is not reviewed again by itself", site.drain() == [])
    site.db.run("UPDATE accounts SET settings = ?", json.dumps({"drafts": True, "outside_forks": "never"}))
    fork = site.pull(repo, author="eve", fork=True, files={"a.py": "1\n"})
    check("with forks turned off nothing is said there", site.drain() == [] and site.check(fork)["status"] is None)
    second = site.pull(repo, draft=True, files={"b.py": "1\n"})
    site.drain()
    check("with drafts turned on they are reviewed", site.check(second)["conclusion"] == "success")
    site.close()


def test_new_push_stops_review(work: Path) -> None:
    from service.nonslop_service import runner
    site = Site(work)
    site.claude.say = "SLEEP 60"
    repo = site.project()
    pull = site.pull(repo)
    beat, runner.BEAT = runner.BEAT, 0.3
    try:
        thread = threading.Thread(target=site.drain, args=(1,))
        started = time.monotonic()
        thread.start()
        while not site.claude.seen and time.monotonic() - started < 30:
            time.sleep(0.1)
        old = dict(pull["head"])
        site.claude.say = {"findings": []}
        site.push(repo, pull, {"n.py": "1\n"})
        thread.join(30)
    finally:
        runner.BEAT = beat
    check("the running review is stopped within seconds", not thread.is_alive() and time.monotonic() - started < 40)
    rows = site.db.all("SELECT state, reason FROM reviews ORDER BY created")
    check("it is cancelled with the reason", [row["state"] for row in rows] == ["cancelled", "queued"]
          and "newer commit" in rows[0]["reason"], [dict(row) for row in rows])
    site.drain()
    runs = {run["head_sha"]: run["conclusion"] for run in site.github.checks.values()}
    check("both commits end with a finished check", runs == {old["sha"]: "cancelled", pull["head"]["sha"]: "success"}, runs)
    check("no container, network or model token stays behind", not list((site.docker / "containers").glob("*"))
          and not list((site.docker / "networks").glob("*")) and not site.db.all("SELECT * FROM model_tokens"))
    site.close()


def test_crashes(work: Path) -> None:
    """A worker may die or lose an answer at any point; nothing is posted or charged twice."""
    site = Site(work)
    repo, pull = site.broken()
    job = site.claim()
    check("a job that is held is not given out again", site.service.queue.claim(("review",)) is None)
    check("a dead worker's job first rests a little", site.service.queue.claim(("review",), now=time.time() + 600) is None)
    again = site.claim(later=700)
    check("a dead worker's job goes to another one", again["id"] == job["id"] and again["attempts"] == 2, again)
    site.worker.work(job)
    check("the worker that lost its job saves nothing", not site.db.all("SELECT * FROM bugs"))
    site.worker.work(again)
    check("the new one does", len(site.db.all("SELECT * FROM bugs")) == 1)

    site.github.trouble[r"POST /repos/.*/reviews"] = ["lose", 502, "drop"]
    site.drain(later=0)
    for _ in range(4):
        site.drain(later=36000)
    posts = site.github.reviews[repo["id"], 1]
    check("a post whose answer got lost is found, not repeated", len(posts) == 1, posts)
    check("and the job ends", not site.db.all("SELECT * FROM jobs WHERE state IN ('queued', 'running')"),
          [dict(row) for row in site.db.all("SELECT * FROM jobs")])
    check("one check per review", len(site.github.checks) == 1, site.github.checks)

    review = site.db.one("SELECT * FROM reviews")
    site.service.queue.add("publish", review["account_id"], repo["id"], 1, review["id"])
    cost = site.db.value("SELECT SUM(cost) AS v FROM usage")
    site.drain()
    check("publishing twice changes nothing", len(posts) == 1 and len(site.github.checks) == 1
          and site.db.value("SELECT SUM(cost) AS v FROM usage") == cost)

    site.github.trouble[r"check-runs$"] = ["lose"]
    site.push(repo, pull, {"n.py": "1\n"})
    for _ in range(3):
        site.drain(later=36000)
    check("a check whose number got lost is found again", len(site.github.checks) == 2
          and site.check(pull)["conclusion"] == "failure", site.github.checks)
    site.close()


def test_retries(work: Path) -> None:
    site = Site(work)
    repo = site.project()
    (site.docker / "refuse").touch()
    pull = site.pull(repo)
    check("a broken Docker host is tried again later", site.drain() == ["review"] and
          site.db.one("SELECT state FROM jobs")["state"] == "queued", [dict(row) for row in site.db.all("SELECT * FROM jobs")])
    (site.docker / "refuse").unlink()
    site.drain(later=3600)
    check("and the review goes through when it is back", site.check(pull)["conclusion"] == "success", site.check(pull))
    (site.docker / "refuse").touch()
    site.push(repo, pull, {"n.py": "1\n"})
    for _ in range(4):
        site.drain(later=36000)
    run = site.check(pull)
    check("after the last try the pull request says so", (run["status"], run["conclusion"]) == ("completed", "neutral")
          and "no space left" not in json.dumps(run), run)
    (site.docker / "refuse").unlink()
    site.github.trouble[r"GET /repos/.*/pulls/1$"] = [500, 401, 403]
    site.push(repo, pull, {"n.py": "2\n"})
    for _ in range(4):
        site.drain(later=36000)
    check("trouble at GitHub is waited out, a refusal is not", site.db.one(
        "SELECT state FROM reviews ORDER BY created DESC")["state"] == "failed")
    site.close()


def test_leaving(work: Path) -> None:
    site = Site(work)
    repo = site.project()
    number = next(iter(site.github.installations))
    site.pull(repo)
    site.deliver(*site.github.install_event("deleted", number, "olga"))
    check("an uninstalled app stops its waiting reviews", site.db.one("SELECT state FROM reviews")["state"] == "cancelled")
    calls = len(site.github.calls)
    site.drain()
    check("and no longer calls GitHub for them", len(site.github.calls) == calls and not site.claude.seen)
    site.deliver(*site.github.comment_event(repo, {"number": 1}, "olga", "/nonslop review"))
    site.deliver(*site.github.pull_event("opened", repo, site.github.pulls[repo["id"], 1] | {"title": "late"}))
    check("late events of the old installation are ignored", site.drain() == [])
    days = (site.account("olga")["delete_after"] - time.time()) / 86400
    check("its data goes after thirty days", 29.9 < days < 30.1, days)
    del site.github.installations[number]
    back = site.github.install("olga", repo)
    site.deliver(*site.github.install_event("created", back, "olga"))
    check("unless it comes back", site.account("olga")["delete_after"] is None)
    pull = site.pull(repo, files={"z.py": "1\n"})
    site.drain()
    check("and then it works again", site.check(pull)["conclusion"] == "success", site.check(pull))

    payload = site.github.pull_event("removed", repo, site.github.pulls[repo["id"], 1])[1]
    payload["repositories_removed"] = [{"id": repo["id"]}]
    site.deliver("installation_repositories", payload)
    stopped = site.pull(repo, files={"y.py": "1\n"})
    check("a pull request event brings a repository back that GitHub sends events for",
          site.drain() == ["review", "publish"] and site.check(stopped)["status"] == "completed")
    site.close()


def test_what_a_review_gets(work: Path) -> None:
    """The commands given to Docker: no mount, no secret, no network but its own, nothing the pull request can choose."""
    site = Site(work)
    site.claude.say = {"findings": [FINDING]}
    repo = site.project(private=True)
    site.pull(repo, title="$(touch /tmp/x); --privileged", files={"calc.py": BROKEN, "--volume": "x"})
    site.drain()
    ran = site.ran()
    runs = [words for words in ran if words[0] == "run"]
    check("two containers for one review", [words[-1] for words in runs] == ["fetch", "engine"], ran)
    for words in runs:
        flat = " ".join(words)
        check(f"{words[-1]}: locked down", all(part in flat for part in (
            "--read-only", "--cap-drop ALL", "no-new-privileges", "--pids-limit", "--memory", "--cpus", "--pull never")))
        check(f"{words[-1]}: no mounts, no environment, no Docker socket", not any(part in flat for part in (
            "--volume", "-v ", "--mount", "--env", "-e ", "docker.sock", "--privileged", "--network host")), flat)
    engine = runs[1]
    network = engine[engine.index("--network") + 1]
    made = next(words for words in ran if words[:2] == ["network", "create"])
    check("the engine's network is closed and its own", made[-1] == network and "--internal" in made
          and any("isolated" in word for word in made), made)
    joined = [words[-1] for words in ran if words[:2] == ["network", "connect"]]
    check("only the relay and the package proxy are on it", joined == ["test-relay-1", "test-packages-1"], joined)
    given = json.loads((site.docker / "env").read_text())
    known = json.dumps(given) + json.dumps(ran)
    secrets = [site.claude.KEY, site.github.WEBHOOK_SECRET, "client-secret", "ghs_", "nsr_", "BEGIN RSA"]
    check("no secret in Docker's environment or command lines", not any(secret in known for secret in secrets), known)
    check("nothing names the repository or the title on a command line", "calc" not in json.dumps(ran) and "touch" not in known)
    site.db.run("UPDATE accounts SET settings = ?", json.dumps({"packages": False}))
    before = len(site.ran())
    site.pull(repo, files={"q.py": "1\n"})
    site.drain()
    joined = [words[-1] for words in site.ran()[before:] if words[:2] == ["network", "connect"]]
    check("without package downloads only the relay is", joined == ["test-relay-1"], joined)
    tokens = [one for one in site.github.tokens.values() if "contents" in one.get("permissions", {})]
    check("the token that fetches can read one repository and nothing else", tokens and all(
        one["repos"] == [repo["id"]] and "write" not in one["permissions"].values() for one in tokens), tokens)
    site.close()


def test_webhook_receipt(work: Path) -> None:
    from service.nonslop_service import webhooks
    site = Site(work)
    repo = site.project()
    site.github.user("olga")
    pull = site.github.open_pull(repo, "olga", repo["base"], site.github.commit(repo, {"a.py": "1\n"}, repo["base"]))
    event, payload = site.github.pull_event("opened", repo, pull)
    check("a delivery is taken once", site.deliver(event, payload, "d-1") == "done")
    check("its repeat is not", site.deliver(event, payload, "d-1") == "repeat")
    check("nor is the same body under a new id", site.deliver(event, payload, "d-2") == "repeat")
    check("one review is queued", site.db.value("SELECT COUNT(*) AS v FROM reviews") == 1)
    check("an event the app does not use is ignored", site.deliver("star", {"action": "starred"}) == "ignored")
    before = site.db.value("SELECT COUNT(*) AS v FROM deliveries")
    for name, wrong in (("pull_request", {"action": "opened"}), ("installation", {}), ("issue_comment", {"action": "created"}),
                        ("pull_request", {**payload, "pull_request": None}), ("pull_request", [])):
        try:
            site.deliver(name, wrong)
            check(f"{name} without its fields is refused", False)
        except webhooks.BadPayload:
            check(f"{name} without its fields leaves no trace", site.db.value("SELECT COUNT(*) AS v FROM deliveries") == before)
    site.drain()

    pull["head"]["sha"] = site.github.commit(repo, {"a.py": "2\n"}, pull["head"]["sha"])
    site.github.keep(*site.github.pull_event("synchronize", repo, pull))
    check("polling finds what was never delivered", webhooks.poll(site.service) == 1 and webhooks.poll(site.service) == 0)
    site.drain()
    check("and acts on it", site.check(pull)["conclusion"] == "success")
    site.github.keep("pull_request", {"action": "opened"})
    check("a delivery that makes no sense does not stop polling", webhooks.poll(site.service) == 1 and webhooks.poll(site.service) == 0)
    site.close()


def test_limits(work: Path) -> None:
    from dataclasses import replace
    from service.nonslop_service import config
    plans = config.load({"NONSLOP_DATA": str(work)}).plans
    site = Site(work, plans={**plans, "self": replace(plans["self"], reviews_per_day=2, concurrent=1)})
    repo = site.project()
    pulls = [site.pull(repo, files={f"{n}.py": "1\n"}) for n in range(3)]
    first = site.claim()
    check("one review at a time on this plan", site.service.queue.claim(("review",)) is None)
    site.worker.work(first)
    site.drain()
    check("over the daily limit the check says when it goes on", "midnight UTC" in site.check(pulls[2])["output"]["summary"],
          site.check(pulls[2]))
    check("the others were reviewed", all(site.check(pull)["conclusion"] == "success" for pull in pulls[:2]))
    site.close()


TESTS = [value for name, value in globals().copy().items() if name.startswith("test_")]


def body(work: Path) -> None:
    for test in TESTS:
        if len(sys.argv) > 1 and sys.argv[1] not in test.__name__:
            continue
        folder = work / test.__name__
        folder.mkdir()
        test(folder)


if __name__ == "__main__":
    if importlib.util.find_spec("cryptography") is None:
        print("SKIPPED: the service needs the `cryptography` package (service/requirements.txt)")
        sys.exit(0)
    from service_fakes import BROKEN, FINDING, GOOD, Site
    sys.exit(harness.run("service-review-", body, lambda: (passed, failed)))
