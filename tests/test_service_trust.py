"""Tests for the hosted service: what a pull request is told is true, and nobody else's word or timing changes it.

Run: python3 tests/test_service_trust.py
"""
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

from service_checks import check, main
from service_fakes import BROKEN, FINDING, GOOD, Browser, Site

TESTS = Path(__file__).resolve().parent


def settings(site: Site, login: str, **more: object) -> None:
    site.db.run("UPDATE accounts SET settings = ? WHERE login = ?", json.dumps(more), login)


def states(site: Site) -> list[str]:
    return [row["state"] for row in site.db.all("SELECT state FROM reviews ORDER BY created")]


# Honest results

def test_only_a_whole_review_clears(work: Path) -> None:
    """Every way a review can end, on the check and the dashboard. The Action's cases are in test_service_action.py."""
    site = Site(work)
    repo, pull = site.broken()
    site.drain()
    olga, review = Browser(site, "olga"), site.db.one("SELECT * FROM reviews")
    ends = [(state, reason) for state in ("done", "skipped", "failed", "cancelled") for reason in (None, "a reason")]
    for (state, reason) in ends:
        for cause in ("opened", "recheck", "asked by olga"):
            for bug in (True, False):
                site.db.run("UPDATE reviews SET state = ?, reason = ?, cause = ?, open_bugs = ? WHERE id = ?", state, reason, cause,
                            json.dumps([row["id"] for row in site.db.all("SELECT id FROM bugs")] if bug else []), review["id"])
                site.db.run("UPDATE bugs SET state = ?", "open" if bug else "fixed")
                site.service.queue.add("publish", review["account_id"], repo["id"], 1, review["id"])
                site.drain()
                run, case = site.check(pull), f"{state}, {cause}, reason {reason}, bug {bug}"
                whole = (state, reason, bug) == ("done", None, False) and cause != "recheck"
                right = "failure" if bug else "success" if whole else run["conclusion"]
                check(f"the check's colour: {case}", run["conclusion"] == right and (whole or right != "success"), run)
                olga.get("/a/olga/reviews")
                for name, said in (("check", run["output"]["title"] + run["output"]["summary"]), ("list", olga.text)):
                    clear = "No proven bugs" in said or "could be shown to break" in said
                    check(f"an all-clear only from a whole review: {name}, {case}", clear == whole, said[-400:])
                check(f"the page has the same title as the check: {case}", run["output"]["title"] in olga.text, run["output"])
    site.close()


def test_a_proven_bug_keeps_failing(work: Path) -> None:
    """A required check must not open because the next commit was not looked at."""
    site = Site(work, NONSLOP_BILLING="off")
    repo, pull = site.broken()
    site.drain()

    def next_push(name: str) -> None:
        site.push(repo, pull, {"n.py": f"# {name}\n"})
        for _ in range(4):
            site.drain(later=36000)
        run = site.check(pull)
        check(f"the bug keeps the check failing: {name}", (run["status"], run["conclusion"]) == ("completed", "failure")
              and FINDING["title"][:20] in run["output"]["summary"], run)

    site.claude.say = "no json at all"
    next_push("the review fails")
    (site.docker / "refuse").touch()
    next_push("Docker is broken")
    (site.docker / "refuse").unlink()
    pull["draft"] = True
    settings(site, "olga", drafts=False)
    next_push("it became a draft")
    settings(site, "olga", on_push=False)
    next_push("only proofs run again")
    site.push(repo, pull, {"n.py": "# stopped\n"})
    site.deliver(*site.github.comment_event(repo, pull, "olga", "/nonslop review"))
    site.service.queue.cancel(repo["id"], 1, "olga stopped it")
    site.drain()
    check("stopping the review does not clear it", site.check(pull)["conclusion"] == "failure", site.check(pull))

    bug = site.db.one("SELECT * FROM bugs")
    site.service.set_false_alarm(bug, "olga", True)
    site.drain()
    check("a false alarm lifts it, but an unfinished review is still no all-clear",
          site.check(pull)["conclusion"] not in ("failure", "success"), site.check(pull))
    site.service.set_false_alarm(bug, "olga", False)
    site.drain()
    check("and taking that back fails it again", site.check(pull)["conclusion"] == "failure", site.check(pull))
    site.close()


def test_a_fix_counts_without_a_key(work: Path) -> None:
    """Running the old commands costs no model call, so it needs neither a key nor what is left of a plan."""
    for late in (False, True):
        fix_without_a_key(work / str(late), late)


def fix_without_a_key(work: Path, late: bool) -> None:
    """The key goes before the push, or `late`, when the review is already waiting."""
    work.mkdir()
    site = Site(work, NONSLOP_BILLING="off", NONSLOP_ANTHROPIC_API_KEY="")
    site.claude.say = {"findings": [FINDING]}
    repo = site.project()
    site.give_key("olga")
    pull = site.pull(repo)
    site.drain()
    steps = [lambda: site.db.run("UPDATE accounts SET model_key = NULL, model_key_hint = NULL"),
             lambda: site.push(repo, pull, {"calc.py": GOOD})]
    for step in reversed(steps) if late else steps:
        step()
    for _ in range(4):
        site.drain(later=36000)
    check("the fix is seen although no new review can run", site.db.value("SELECT state AS v FROM bugs") == "fixed",
          [tuple(row) for row in site.db.all("SELECT state, cause, reason FROM reviews")])
    run = site.check(pull)
    check("the check no longer fails, gives no all-clear and says why nobody looked", run["conclusion"] == "neutral"
          and "no model key" in run["output"]["summary"], run)
    check("only one check is posted for the commit", sum(one["head_sha"] == pull["head"]["sha"]
                                                         for one in site.github.checks.values()) == 1)
    site.close()


def test_history_needs_no_clock(work: Path) -> None:
    """A review shows the bugs that were open when it ended, also when every time in the database is the same."""
    site = Site(work)
    repo, pull = site.broken()
    site.drain()
    site.claude.say = {"findings": []}
    site.push(repo, pull, {"calc.py": GOOD})
    site.drain()
    site.db.run("UPDATE bugs SET created = 5, resolved = 5")
    site.db.run("UPDATE reviews SET finished = 5")
    olga = Browser(site, "olga")
    first, second = site.db.all("SELECT id FROM reviews ORDER BY created")
    olga.get(f"/a/olga/reviews/{first['id']}")
    check("the review that found the bug still shows it", FINDING["title"] in olga.text)
    olga.get(f"/a/olga/reviews/{second['id']}")
    check("the review that saw it fixed does not", FINDING["title"] not in olga.text and "No proven bugs" in olga.text, olga.text[-900:])
    site.close()


def test_a_late_post_is_about_its_commit(work: Path) -> None:
    """The first review's check is posted after a later commit repaired the bug; it still tells what the first commit had."""
    site = Site(work)
    repo, pull = site.broken()
    first, late = pull["head"]["sha"], site.service.queue
    site.drain(most=1)
    site.db.run("UPDATE jobs SET run_after = run_after + 5000 WHERE kind = 'publish'")
    site.claude.say = {"findings": []}
    site.push(repo, pull, {"calc.py": GOOD})
    site.drain()
    check("the repaired commit is clear", site.check(pull)["conclusion"] == "success", site.check(pull))
    while job := late.claim(now=late.db.value("SELECT MAX(run_after) AS v FROM jobs")):
        site.worker.work(job)
    run = [one for one in site.github.checks.values() if one["head_sha"] == first][-1]
    check("the broken one is not", run["conclusion"] == "failure", run)
    site.close()


# Other people's words

def test_strangers_markers(work: Path) -> None:
    """Our markers can be read on any public pull request, and guessed from the review's id."""
    site = Site(work)
    repo, pull = site.broken()
    review = site.db.value("SELECT id AS v FROM reviews")
    fake = {"id": 1, "user": {"login": "mallory", "type": "User"}, "body": f"<!-- nonslop:review:{review} -->"}
    other = fake | {"user": {"login": "other-app[bot]", "type": "Bot"}}
    posts = site.github.reviews.setdefault((repo["id"], 1), [])
    posts += [fake, other]
    site.drain()
    check("a copied marker does not keep the bug from being posted", len(posts) == 3, posts)

    site.deliver(*site.github.comment_event(repo, pull, "olga", "/nonslop help"))
    job = site.db.value("SELECT id AS v FROM jobs WHERE kind = 'command'")
    said = site.github.comments.setdefault((repo["id"], 1), [])
    said.append(fake | {"body": f"<!-- nonslop:command:{job} -->"})
    site.drain()
    check("nor an answer", len(said) == 2, said)
    site.close()


def test_waiting_commands(work: Path) -> None:
    """Anyone can comment on a public repository; that must not keep the owner from being heard."""
    site = Site(work)
    repo, pull = site.broken()
    site.drain()
    for n in range(40):
        site.github.user(f"stranger{n}")
        for _ in range(5):
            site.deliver(*site.github.comment_event(repo, pull, f"stranger{n}", "/nonslop review"))
    waiting = Counter(json.loads(row["payload"])["login"] for row in site.db.all("SELECT payload FROM jobs WHERE state = 'queued'"))
    check("strangers have few places, and each only some", sum(waiting.values()) == 20 and max(waiting.values()) == 3, waiting)
    site.deliver(*site.github.comment_event(repo, pull, "olga", "/nonslop help"))
    site.drain()
    check("the owner is heard all the same", len(site.github.comments.get((repo["id"], 1), ())) == 1)
    check("the strangers started nothing", len(states(site)) == 1, states(site))
    olga = Browser(site, "olga")
    for _ in range(6):
        olga.get(f"/a/olga/reviews/{site.db.value('SELECT id AS v FROM reviews')}")
        olga.post(f"/a/olga/reviews/{site.db.value('SELECT id AS v FROM reviews')}/again")
    check("the button has the same limit", site.db.value("SELECT COUNT(*) AS v FROM jobs WHERE state = 'queued'") == 3)
    site.close()


# Code from forks

def test_fork_needs_approval(work: Path) -> None:
    """Whoever opens a pull request from a fork decides what runs, also when it is only the proofs of earlier bugs."""
    site = Site(work)
    repo, pull = fork(site)
    site.drain()
    check("nothing of a fork runs by itself", not ran(site) and "comes from a fork" in site.check(pull)["output"]["summary"], ran(site))
    say(site, repo, pull, "/nonslop review")
    first = ran(site)
    check("someone with write access starts it", first and site.check(pull)["conclusion"] == "failure", site.check(pull))

    site.push(repo, pull, {"n.py": "# not approved\n"})
    site.drain()
    check("the approval ends with the next commit", ran(site) == first and site.check(pull)["conclusion"] == "failure", site.check(pull))
    settings(site, "olga", on_push=False)
    site.push(repo, pull, {"n.py": "# still not\n"})
    site.drain()
    check("the proofs of earlier bugs do not run either", ran(site) == first and site.check(pull)["conclusion"] == "failure",
          site.check(pull))

    # A commit that comes after the approval was written must not run under it.
    site.deliver(*site.github.comment_event(repo, pull, "olga", "/nonslop review"))
    pull["head"]["sha"] = site.github.commit(repo, {"n.py": "# slipped in\n"}, pull["head"]["sha"])
    site.drain()
    check("a commit that slips in after the comment does not run", ran(site) == first)
    check("and the person is told", "newer commit" in site.github.comments[repo["id"], 1][-1]["body"])
    site.deliver(*site.github.pull_event("synchronize", repo, pull))
    site.drain()
    site.deliver(*site.github.comment_event(repo, pull, "olga", "/nonslop review"))
    site.drain(most=1)
    pull["head"]["sha"] = site.github.commit(repo, {"n.py": "# later still\n"}, pull["head"]["sha"])
    site.drain()
    check("nor one that slips in before the worker starts", ran(site) == first)

    pull |= {"state": "closed", "merged": True}
    site.deliver(*site.github.pull_event("closed", repo, pull))
    site.drain()
    check("a merge does not run it", ran(site) == first)
    numbers = site.service.numbers(site.account("olga")["id"], {repo["id"]})
    check("a bug nobody could look at counts for neither side", numbers["settled"] == 0, numbers)
    site.close()


def test_forks_never(work: Path) -> None:
    site = Site(work)
    repo, pull = fork(site, outside_forks="never")
    site.drain()
    check("no check for a pull request the account does not want", not site.github.checks)
    say(site, repo, pull, "/nonslop review")
    check("asking does not go past the setting", not ran(site) and "from forks are not reviewed" in
          site.check(pull)["output"]["summary"], site.check(pull))
    site.close()
    (work / "always").mkdir()
    site = Site(work / "always")
    repo, pull = fork(site, outside_forks="always")
    site.drain()
    check("and an open setting runs them", site.check(pull)["conclusion"] == "failure", site.check(pull))
    site.close()


def fork(site: Site, **chosen: object) -> tuple[dict, dict]:
    site.claude.say = {"findings": [FINDING]}
    repo = site.project()
    if chosen:
        settings(site, "olga", **chosen)
    return repo, site.pull(repo, author="mallory", fork=True)


def ran(site: Site) -> list[list[str]]:
    return [one for one in site.ran() if one[0] == "run"]


def say(site: Site, repo: dict, pull: dict, text: str) -> None:
    site.deliver(*site.github.comment_event(repo, pull, "olga", text))
    site.drain()


# Old news

def test_late_news_of_a_move(work: Path) -> None:
    """GitHub may deliver late and out of order. What an old owner's delivery says must not undo a transfer."""
    site = Site(work)
    repo, pull = site.broken()
    old = site.github.pull_event("opened", repo, pull)
    old_install = next(iter(site.github.installations))
    site.drain()
    nina = site.github.user("nina")
    site.github.installations[old_install]["repos"].remove(repo["id"])
    repo |= {"full_name": "nina/calc", "owner": nina}
    pull["base"]["repo"] = site.github.public(repo)
    new_install = site.github.install("nina", repo)
    early = site.github.pull_event("opened", repo, pull)
    site.github.installations[new_install]["repos"] = []
    site.deliver(*early)
    check("a claim that GitHub does not confirm changes nothing", owner(site, repo) == "olga" and len(states(site)) == 1)

    site.github.trouble[r"/access_tokens"] = [500]
    site.github.installations[new_install]["repos"] = [repo["id"]]
    event = site.github.install_event("created", new_install, "nina")
    raw = json.dumps(event[1]).encode()
    heads = {"X-GitHub-Event": event[0], "X-GitHub-Delivery": "moved", "X-Hub-Signature-256": site.github.sign(raw)}
    from service_fakes import ask
    check("while GitHub cannot answer the delivery is not taken", ask(f"{site.config.url}/webhooks/github", "POST", raw, heads)[0] == 503
          and owner(site, repo) == "olga")
    site.github.keep(*event)
    from service.nonslop_service import webhooks
    webhooks.poll(site.service)
    check("it is fetched again, and then the repository moves", owner(site, repo) == "nina", owner(site, repo))
    check("the history does not move with it", states(site) == [], states(site))

    repo["base"] = pull["base"]["sha"]
    site.pull(repo, author="nina", files={"calc.py": BROKEN + "# hers\n"})
    before = len(states(site))
    site.deliver(*old)
    late = site.github.install_event("created", old_install, "olga")
    late[1]["repositories"] = [{"id": repo["id"], "name": "calc", "full_name": "olga/calc", "private": False}]
    site.deliver(*late)
    check("an old delivery does not take it back", owner(site, repo) == "nina")
    check("and deletes nothing", before == len(states(site)) == 1, states(site))
    Browser(site, "olga")
    check("nor does the old owner's sign-in", owner(site, repo) == "nina" and len(states(site)) == 1)
    site.close()


def owner(site: Site, repo: dict) -> str:
    return site.db.value("SELECT login AS v FROM accounts JOIN repos ON repos.account_id = accounts.id WHERE repos.id = ?", repo["id"])


def test_late_news_of_an_installation(work: Path) -> None:
    """GitHub never uses an installation's number again, so nothing can bring a removed one back."""
    site = Site(work)
    site.project()
    number = next(iter(site.github.installations))
    created = site.github.install_event("created", number, "olga")
    created[1]["later"] = True  # not the same delivery as the first one
    site.deliver(*site.github.install_event("deleted", number, "olga"))
    due = site.account("olga")["delete_after"]
    site.deliver(*created)
    check("a late `created` does not stop the deletion", due and site.account("olga")["delete_after"] == due
          and site.service.installation(site.account("olga")["id"]) is None)
    site.github.user("nina")
    other = site.github.install("nina")
    site.deliver(*site.github.install_event("deleted", other, "nina"))
    site.deliver(*site.github.install_event("created", other, "nina"))
    check("nor does one that comes after its own end", site.account("nina") is None)
    site.close()


def test_a_repository_is_added(work: Path) -> None:
    site = Site(work)
    repo = site.project()
    more = site.github.repo("olga", "more")
    payload = site.github.pull_event("opened", repo, {"number": 1, "user": {"login": "olga"}})[1]
    site.deliver("installation_repositories", payload | {"action": "added", "repositories_added": [site.github.public(more)]})
    names = [row["name"] for row in site.db.all("SELECT name FROM repos ORDER BY name")]
    check("a repository added to the app is listed before its first pull request", names == ["olga/calc", "olga/more"], names)
    site.close()


# Fair shares

def test_accounts_take_turns(work: Path) -> None:
    site = Site(work)
    ids = {}
    for login, many in (("olga", 8), ("nina", 2), ("omar", 1)):
        repo = site.project(owner=login)
        ids[site.account(login)["id"]] = login
        for number in range(1, many + 1):
            site.service.queue.add("command", site.account(login)["id"], repo["id"], number, verb="help", word="", login=login)
    order = []
    while job := site.service.queue.claim(("command",)):
        order.append(ids[job["account_id"]])
        site.service.queue.finish(job)
    check("a busy account does not make the others wait", set(order[:3]) == {"olga", "nina", "omar"} and
          order.index("nina", order.index("nina") + 1) <= 4, order)
    check("and all of its jobs still run", Counter(order) == {"olga": 8, "nina": 2, "omar": 1}, order)

    site.claude.say = {"findings": []}
    settings(site, "olga", drafts=True)
    for login, many in (("olga", 6), ("nina", 1)):
        repo = next(one for one in site.github.repos.values() if one["owner"]["login"] == login)
        for number in range(many):
            site.pull(repo, author=login, files={"n.py": f"{number}\n"})
    held = [ids[site.claim()["account_id"]] for _ in range(2)]
    check("with one review running the next place goes to somebody else", sorted(held) == ["nina", "olga"], held)
    site.db.run("UPDATE jobs SET state = 'done' WHERE state = 'running' AND account_id = ?", site.account("nina")["id"])
    site.db.run("UPDATE jobs SET started = 5 WHERE state = 'running'")
    site.pull(repo, author="nina", files={"n.py": "again\n"})
    check("also when that review began long ago", ids[site.claim()["account_id"]] == "nina")
    site.close()


# On failure

def test_a_failed_backup_leaves_nothing(work: Path) -> None:
    from service.nonslop_service import maintenance
    site = Site(work)
    if site.config.database_url:
        check("Postgres is backed up with its own tools", site.config.database_url)
        site.close()
        return
    folder = site.config.data / "backups"
    folder.mkdir(mode=0o700)
    (folder / "service-1.part").write_bytes(b"left by a killed one")
    (folder / "service-2.part").write_bytes(b"another one is at work")
    os.utime(folder / "service-1.part", (1, 1))
    real = maintenance.copy_database

    def full(source: Path, target: Path) -> None:
        real(source, target)
        raise maintenance.sqlite3.OperationalError("database or disk is full")

    maintenance.copy_database = full
    try:
        maintenance.backup(site.config)
        said = ""
    except maintenance.sqlite3.OperationalError as error:
        said = str(error)
    finally:
        maintenance.copy_database = real
    left = sorted(path.name for path in folder.iterdir())
    check("a backup that fails says so and leaves no copy of the data", "full" in said and left == ["service-2.part"], (said, left))
    check("and a good one leaves only itself", maintenance.backup(site.config).exists() and len(list(folder.iterdir())) == 2)
    site.close()


def test_missing_package_on_ci(work: Path) -> None:
    """Without `cryptography` these files cannot run. On CI that must not look like a pass."""
    program = ("import importlib.util, runpy, sys; real = importlib.util.find_spec; "
               "importlib.util.find_spec = lambda name, *more: None if name == 'cryptography' else real(name, *more); "
               f"sys.path.insert(0, {str(TESTS)!r}); runpy.run_path({str(TESTS / 'service_checks.py')!r})")
    for given, code in (({"CI": "true"}, 1), ({}, 0)):
        env = {key: value for key, value in os.environ.items() if key != "CI"} | given
        done = subprocess.run([sys.executable, "-c", program], env=env, capture_output=True, text=True, cwd=work, check=False)
        check(f"without the package the tests end with {code} given {given}", done.returncode == code and
              re.search("needs the `cryptography` package", done.stdout), done.stdout + done.stderr)


if __name__ == "__main__":
    sys.exit(main("service-trust-", globals()))
