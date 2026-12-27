"""Tests for what keeps the service healthy: encryption, deletion, retention, export, backups, the relay, the worker's
start and the commands of `python3 -m nonslop_service`.

Run: python3 tests/test_service_upkeep.py
"""
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from harness import PLUGIN, ROOT
from service_checks import check, main
from service_fakes import Browser, Site, ask, free_port

sys.path.insert(0, str(PLUGIN / "scripts"))
from guard import SECRET_NAME

DAY = 86400
TABLES = ("installations", "repos", "memberships", "repo_access", "seats", "pulls", "reviews", "bugs", "jobs", "usage")


def count(site: Site, table: str) -> int:
    return site.db.value(f"SELECT COUNT(*) AS v FROM {table}")


def refused(action, *args) -> str:
    from service.nonslop_service.config import ConfigProblem
    try:
        action(*args)
    except ConfigProblem as problem:
        return str(problem)
    return ""


def test_secrets_at_rest(work: Path) -> None:
    from service.nonslop_service import crypto
    old, new = os.urandom(32), os.urandom(32)
    vault = crypto.Vault([old])
    sealed = vault.seal("the secret", "model_key:acc_1")
    check("a secret opens in its place", vault.open(sealed, "model_key:acc_1") == "the secret")
    check("the same text never looks the same", vault.seal("the secret", "model_key:acc_1") != sealed)
    check("it does not open for another account", "belongs elsewhere" in refused(vault.open, sealed, "model_key:acc_2"))
    check("nor after a change", "was changed" in refused(vault.open, sealed[:-3] + ("AAA" if sealed[-3:] != "AAA" else "BBB"),
                                                         "model_key:acc_1"))
    check("nor with another key", "not configured" in refused(crypto.Vault([new]).open, sealed, "model_key:acc_1"))
    both = crypto.Vault([new, old])
    check("a new key can be put in front of the old one", both.open(sealed, "model_key:acc_1") == "the secret"
          and crypto.Vault([new]).open(both.seal("x", "p"), "p") == "x")
    check("a short key is refused", "32 bytes" in refused(crypto.parse_key, crypto.b64(b"short")))

    site = Site(work)
    site.broken()
    site.give_key("olga")
    site.drain()
    held = b"".join(path.read_bytes() for path in (work / "data").glob("service.db*"))
    for name, secret in (("the customer's key", b"sk-ant-api-customer"), ("the app's private key", b"PRIVATE KEY"),
                         ("the webhook secret", site.github.WEBHOOK_SECRET.encode()), ("the client secret", b"client-secret"),
                         ("a GitHub token", b"ghs_"), ("a review's token", b"nsr_")):
        check(f"the database file does not hold {name}", secret not in held)
    kept = list((work / "data" / "secrets").iterdir())
    check("the only secret in a file is the master key, which only the service can read",
          [path.name for path in kept] == ["master.key"] and kept[0].stat().st_mode & 0o77 == 0, kept)
    examples = [path.name.removesuffix(".example") for path in (ROOT / "service").iterdir() if path.suffix == ".example"]
    names = [*examples, *(path.name for path in kept)]
    check("agents are kept from reading it and the settings", len(names) == 2 and
          all(SECRET_NAME.match(name) for name in names), names)
    site.close()


def test_deletion(work: Path) -> None:
    """All of one account goes, nothing of another, and late deliveries do not bring it back."""
    from service.nonslop_service import maintenance
    from service.nonslop_service.billing import load_billing
    site = Site(work, billing=True)
    billing = load_billing(site.service)
    late = site.github.pull_event("opened", *site.broken())
    site.project(owner="nina", name="kept")
    site.drain()
    person = Browser(site, "olga")
    person.get("/a/olga/billing")
    person.post("/a/olga/billing/checkout", plan="team", seats=1)
    site.stripe.pay(person.headers["location"])
    person.get("/a/olga/billing?paid=1")
    mine, spent = site.account("olga")["id"], 5_000_000
    site.db.run("DELETE FROM usage")
    for source in ("service", "account"):
        site.db.insert("usage", id=f"use_{source}", account_id=mine, review_id="rev_x", key_source=source, model="m",
                       settled=1, created=time.time(), cost=spent)
    before = {table: count(site, table) for table in TABLES}
    check("there is something to delete", all(before[table] for table in ("reviews", "bugs", "usage", "pulls", "jobs")), before)

    person.get("/a/olga/settings")
    person.post("/a/olga/delete", name="wrong")
    check("a wrong name deletes nothing", person.status == 400 and site.account("olga")["delete_after"] is None, person.status)
    person.get("/a/olga/settings")
    person.post("/a/olga/delete", name="olga")
    check("the right one is accepted", person.status == 200 and site.account("olga")["delete_after"] is not None, person.status)
    subscription = next(iter(site.stripe.subscriptions.values()))
    site.stripe.trouble["DELETE .*"] = [500] * 4
    maintenance.delete_due(site.service, billing)
    check("while Stripe has not ended the subscription the account stays", site.account("olga") is not None)
    site.stripe.trouble.clear()
    check("then it goes", maintenance.delete_due(site.service, billing) == 1 and site.account("olga") is None)
    check("the subscription has ended", subscription["status"] == "canceled")
    check("the app is uninstalled", len(site.github.uninstalled) == 1, site.github.uninstalled)
    left = {table: count(site, table) for table in TABLES}
    check("nothing of the account is left", not any(left[table] for table in (
        "reviews", "bugs", "pulls", "jobs", "seats", "repo_access")) and left["installations"] == left["repos"] == 1, left)
    books = [dict(row) for row in site.db.all("SELECT account_id, review_id, key_source FROM usage")]
    check("only what it cost the service still counts towards the daily limit, and says no name",
          books == [{"account_id": "", "review_id": "", "key_source": "service"}]
          and site.service.spent(None, 0) == spent > 0, (books, spent))
    check("the other account is untouched", site.account("nina") is not None)
    site.deliver(*late)
    check("a late delivery does not bring it back", site.account("olga") is None and site.drain() == [])
    check("its pages are gone", person.get("/a/olga") == 404, person.status)
    site.close()


def test_retention(work: Path) -> None:
    from service.nonslop_service import maintenance
    site = Site(work)
    repo, pull = site.broken()
    site.drain()
    site.claude.say = {"findings": []}
    newer = site.pull(repo, files={"b.py": "1\n"})
    site.drain()
    old = time.time() - 40 * DAY
    site.db.run("UPDATE reviews SET created = ? WHERE pr = ?", old, pull["number"])
    site.db.run("UPDATE pulls SET updated = ? WHERE number = ?", old, pull["number"])
    site.db.run("UPDATE usage SET created = ? WHERE review_id = (SELECT id FROM reviews WHERE pr = ?)", old, pull["number"])
    maintenance.purge(site.service)
    check("a year of records is kept by default", count(site, "reviews") == 2)
    person = Browser(site, "olga")
    person.get("/a/olga/settings")
    site.db.run("UPDATE accounts SET settings = ?", json.dumps({"retention_days": 30}))
    maintenance.purge(site.service)
    left = site.db.all("SELECT pr FROM reviews")
    check("an account can ask for less", [row["pr"] for row in left] == [newer["number"]], left)
    check("the bugs and the pull request go with the review", count(site, "bugs") == 0 and count(site, "pulls") == 1)
    check("what it cost stays on the books", count(site, "usage") == 2)
    site.db.run("UPDATE usage SET created = ?", time.time() - 401 * DAY)
    site.db.run("UPDATE jobs SET finished = ?", time.time() - 31 * DAY)
    site.db.run("UPDATE deliveries SET received = ?", time.time() - 401 * DAY)
    site.db.run("UPDATE sessions SET expires = ?", time.time() - 1)
    maintenance.purge(site.service)
    check("old jobs, bills, deliveries and sessions go", [count(site, table) for table in (
        "jobs", "usage", "deliveries", "sessions")] == [0, 0, 0, 0])
    site.close()


def test_export(work: Path) -> None:
    from service.nonslop_service import maintenance
    site = Site(work)
    site.broken()
    site.give_key("olga")
    site.project(owner="nina", name="other")
    site.drain()
    held = maintenance.export(site.service, site.account("olga"))
    text = json.dumps(held)
    check("the export has everything", [len(held[name]) for name in ("repos", "reviews", "bugs")] == [1, 1, 1]
          and held["usage"] and held["account"]["login"] == "olga", {name: len(value) for name, value in held.items()})
    check("but no secret and nobody else", "model_key\"" not in text and "customer-key" not in text and "nina" not in text)
    site.close()


def test_backup_and_restore(work: Path) -> None:
    from service.nonslop_service import maintenance
    site = Site(work)
    if site.config.database_url:
        check("on Postgres the backup command says what to use", "pg_dump" in refused(maintenance.backup, site.config))
        site.close()
        return
    site.broken()
    site.drain()
    site.project(owner="nina", name="kept")
    Browser(site, "olga")
    file = maintenance.backup(site.config)
    check("a backup is private", file.stat().st_mode & 0o77 == 0 and file.parent.stat().st_mode & 0o77 == 0)
    nina = site.account("nina")
    site.service.schedule_deletion(nina["id"], "nina", 0)
    from service.nonslop_service.billing import load_billing
    maintenance.delete_due(site.service, load_billing(site.service))
    site.db.run("DELETE FROM reviews")
    site.db.close()

    vault = site.service.vault
    notes = maintenance.restore(site.config, vault, file)
    check("the reviews are back", count(site, "reviews") == 1)
    check("everybody signs in again", count(site, "sessions") == 0)
    check("the state before the restore was kept", any("the database before this" in note for note in notes), notes)
    check("who deleted their account since stays deleted", any("1 accounts deleted since" in note for note in notes)
          and maintenance.delete_due(site.service, load_billing(site.service)) == 1 and site.account("nina") is None, notes)
    check("the app still works after it", site.service.github.app() is not None)
    from service.nonslop_service.crypto import Vault
    notes = maintenance.restore(site.config, Vault([os.urandom(32)]), file)
    check("a restore without the master key says so", any("master key" in note for note in notes), notes)

    junk = work / "junk.db"
    junk.write_bytes(b"not a database, " * 100)
    check("a file that is no backup is refused", "not a backup" in refused(maintenance.restore, site.config, vault, junk))
    cut = work / "cut.db"
    cut.write_bytes(file.read_bytes()[:20000])
    check("a cut-off one too", refused(maintenance.restore, site.config, vault, cut) and count(site, "reviews") == 1)
    check("a missing one too", refused(maintenance.restore, site.config, vault, work / "missing.db"))
    check("and the attempt leaves no such file", not (work / "missing.db").exists())

    for n in range(site.config.backup_keep + 3):
        (file.parent / f"service-20200101-0000{n:02}-000000.db").write_bytes(b"")
    maintenance.daily_backup(site.service)
    kept = sorted(path.name for path in file.parent.glob("service-*.db"))
    check("old backups are dropped, the newest are kept", len(kept) == site.config.backup_keep and file.name in kept, kept)
    site.close()


def test_chores(work: Path) -> None:
    """A failed daily run comes again within the hour; and only one of two workers gets a chore."""
    from service.nonslop_service.worker import Worker
    site = Site(work, backup_keep=2)
    other = Worker(site.service)
    check("one of two workers gets the chore", [one.due("x", 60) for one in (site.worker, other)] == [True, False])
    if not site.config.database_url:
        blocked = site.config.data / "backups"
        blocked.write_text("in the way")
        try:
            site.worker.do_chores()
            check("a backup that fails is an error", False)
        except OSError:
            wait = float(site.db.get("chore:daily") or 0) + DAY - time.time()
            check("and is tried again in an hour", 3500 < wait <= 3600, wait)
        blocked.unlink()
        site.db.put("chore:daily", "0")
        site.worker.do_chores()
        check("the daily run writes a backup", len(list(blocked.glob("service-*.db"))) == 1)
    site.close()


def test_many_processes(work: Path) -> None:
    """Several processes start and take jobs at the same moment: the tables are made once and each job runs once."""
    from service.nonslop_service.db import Database
    from service.nonslop_service.jobs import Queue
    site = Site(work)
    fresh = work / "fresh.db"
    url = site.config.database_url
    if url:
        site.db.run("CREATE SCHEMA fresh")
        url += "?options=-csearch_path%3Dfresh"
    ready: list[int] = []
    taken: list[str] = []
    gate = threading.Barrier(6)

    def begin() -> None:
        gate.wait(30)
        one = Database(fresh, url)
        one.migrate()
        one.close()
        ready.append(1)
        queue = Queue(site.config, Database(site.config.data / "service.db", site.config.database_url))
        gate.wait(30)
        while job := queue.claim(("command",)):
            taken.append(job["id"])
        queue.db.close()

    site.project()
    account = site.account("olga")["id"]
    made = [site.service.queue.add("command", account, 1, n) for n in range(60)]
    threads = [threading.Thread(target=begin) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    check("no process fails at the start", len(ready) == 6, len(ready))
    check("every job is taken once", sorted(taken) == sorted(made), (len(taken), len(made)))
    site.close()


def test_worker_waits_for_docker(work: Path) -> None:
    """A host that cannot run reviews must not use up their attempts, and says what is wrong."""
    from dataclasses import replace

    from service.nonslop_service.runner import Runner
    from service.nonslop_service.worker import Worker
    site = Site(work)
    site.broken()
    broken = Worker(site.service, Runner(replace(site.config, docker="/nonexistent/docker")))
    broken.look()
    problems = json.loads(site.db.get("problems") or "[]")
    check("the problem is kept for the operator's page", problems and not broken.ready.is_set(), problems)
    olga = Browser(site, "olga")
    olga.get("/operator")
    check("which shows it", olga.status == 200 and "nonexistent" in olga.text or "Docker" in olga.text, olga.status)
    thread = threading.Thread(target=broken.loop, args=(("review",),))
    thread.start()
    time.sleep(1.5)
    broken.stopping.set()
    thread.join(10)
    job = site.db.one("SELECT state, attempts FROM jobs")
    check("the review still waits, with all its attempts", job and (job["state"], job["attempts"]) == ("queued", 0), job)
    site.worker.look()
    check("a good host is ready", site.worker.ready.is_set() and json.loads(site.db.get("problems") or "0") == [],
          site.db.get("problems"))
    check("and the review runs there", site.drain() == ["review", "publish"])
    spools = site.worker.runner.spools
    check("repositories wait on the data volume, not in memory", spools == site.config.data / "work" and
          not list(spools.iterdir()), spools)
    repo = site.db.one("SELECT id, account_id FROM repos")
    site.db.insert("jobs", id="job_live", kind="review", account_id=repo["account_id"], repo_id=repo["id"], pr=1, state="running",
                   attempts=2, created=0, run_after=0, payload="{}")
    for name in ("job_live.2-abc", "job_live.1-abc", "job_dead.1-abc"):
        (spools / name).mkdir()
        (spools / name / "spool").write_text("a customer's code")
    site.worker.sweep()
    check("what a killed worker left there is removed, a running review's stays",
          [path.name for path in spools.iterdir()] == ["job_live.2-abc"], list(spools.iterdir()))
    site.close()


def start(env: dict, *words: str, **more) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-m", "nonslop_service", *words], env=env, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, **more)


def command(env: dict, *words: str) -> tuple[int, str, str]:
    process = start(env, *words)
    out, err = process.communicate(timeout=60)
    return process.returncode, out.strip(), err.strip()


def wait_for(address: str, most: float = 20) -> int:
    stop = time.time() + most
    while time.time() < stop:
        try:
            return ask(address)[0]
        except OSError:
            time.sleep(0.1)
    return 0


def test_commands(work: Path) -> None:
    """The programs as the containers start them, each in a process of its own."""
    from service.nonslop_service.crypto import keep
    port, inner, door = free_port(), free_port(), free_port()
    data = work / "data"
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT / "service"), "NONSLOP_DATA": str(data), "HOME": str(work),
           "NONSLOP_URL": f"http://localhost:{port}", "NONSLOP_DOCKER": "/nonexistent/docker"}
    code, link, _ = command(env, "setup-link")
    check("the set-up link", code == 0 and link.startswith(f"http://localhost:{port}/setup?token="), link)
    before, link = link, command(env, "setup-link")[1]
    check("each one is new", link != before)
    code, out, _ = command(env, "doctor")
    check("the doctor lists what is missing", code == 1 and all(word in out for word in ("Docker:", "no app yet", "no model key")), out)
    check("and shows no link itself", "token=" not in out, out)
    code, out, _ = command(env | {"NONSLOP_OWN_KEY": "api"}, "doctor")
    check("a program without the model key knows that the gateway has one", "no model key" not in out, out)
    web = start(env, "serve", "--listen", f"127.0.0.1:{port}")
    gateway = start(env, "gateway", "--listen", f"127.0.0.1:{inner}")
    relay = start({"PATH": env["PATH"], "PYTHONPATH": env["PYTHONPATH"]}, "relay", "--listen", f"127.0.0.1:{door}",
                  "--target", f"127.0.0.1:{inner}")
    said = ""
    try:
        check("the pages answer", wait_for(f"http://localhost:{port}/healthz") == 200)
        check("the set-up page opens with the link", ask(link)[0] in (200, 303))
        check("once", ask(link)[0] == 403)
        check("and not without", ask(f"http://localhost:{port}/setup")[0] == 403)
        check("the gateway answers through the relay", wait_for(f"http://127.0.0.1:{inner}/healthz") == 200
              and wait_for(f"http://127.0.0.1:{door}/healthz") == 200)
        check("a review without a token gets nothing", ask(f"http://127.0.0.1:{door}/v1/messages", "POST", b"{}")[0] == 401)
        code, file, _ = command(env, "backup")
        check("a backup while it runs", code == 0 and Path(file).exists(), file)
        code, _, err = command(env, "delete", "nobody")
        check("deleting an unknown account is a clear error", code == 2 and "there is no account nobody" in err
              and "Traceback" not in err, err)
    finally:
        for process in (web, gateway, relay):
            process.send_signal(signal.SIGTERM)
            said += process.communicate(timeout=20)[1]
    check("they stop when asked", web.returncode == gateway.returncode == 0, (web.returncode, gateway.returncode))
    check("the log never holds a set-up link", "token=" not in said and "setup-link" in said, said[-600:])
    selling = env | {"NONSLOP_BILLING": "stripe", "STRIPE_SECRET_KEY": "sk_test_x"}
    code, _, err = command(selling, "serve", "--listen", f"127.0.0.1:{port}")
    check("pages that sell need the webhook secret", code == 2 and "STRIPE_WEBHOOK_SECRET" in err, err)
    code, _, err = command(selling | {"STRIPE_SECRET_KEY": ""}, "worker")
    check("a worker without the Stripe key stops at once", code == 2 and "STRIPE_SECRET_KEY" in err, err)
    code, out, _ = command(env, "forget-app")
    check("an app that GitHub no longer has can be forgotten", code == 0 and "setup-link" in out, out)
    code, out, err = command(env, "restore", file)
    check("a restore", code == 0 and out.endswith("restored"), out + err)
    keep(work / "other" / "secrets" / "master.key", "abc")
    for name, more, word in (("an unknown setting value", {"NONSLOP_BILLING": "paypal"}, "NONSLOP_BILLING"),
                             ("http on the internet", {"NONSLOP_URL": "http://reviews.example"}, "https"),
                             ("selling without a Stripe key", {"NONSLOP_BILLING": "stripe"}, "STRIPE_SECRET_KEY"),
                             ("a master key that is none", {"NONSLOP_DATA": str(work / "other")}, "master key")):
        code, _, err = command(env | more, "doctor")
        check(f"{name} is refused in one line", code == 2 and word in err and "Traceback" not in err, err)


def test_secrets_per_program(work: Path) -> None:
    """Each container is given only the secrets that its program uses."""
    text = (ROOT / "service" / "compose.yaml").read_text(encoding="utf-8")
    names = {"ANTHROPIC_API_KEY": {"gateway"}, "CLAUDE_OAUTH_TOKEN": {"gateway"}, "STRIPE_SECRET_KEY": {"web", "worker"},
             "STRIPE_WEBHOOK_SECRET": {"web"}}
    holders: dict[str, set[str]] = {}
    block = ""
    for line in text.splitlines():
        if found := re.match(r"(?:  )?([a-z-]+):", line):
            block = found[1]
        elif found := re.match(r" +(?:NONSLOP_)?(\w+(?:KEY|TOKEN|SECRET)): ", line):
            holders.setdefault(found[1], set()).add(block)
    check("only the gateway has the model keys, only the pages the webhook secret", holders == names | {
        "OWN_KEY": {"x-environment"}}, holders)
    check("no program is given the whole settings file", "env_file" not in text)


def test_upgrade(work: Path) -> None:
    """A database of the first version gets the new tables, keeps its rows, and is refused by an older program."""
    from service.nonslop_service.config import ConfigProblem
    from service.nonslop_service.db import FIRST, MIGRATIONS, SCHEMA_ROW, Database
    site = Site(work)
    path, url = work / "old.db", ""
    if server := os.environ.get("NONSLOP_TEST_POSTGRES"):
        name = f"old_{os.urandom(6).hex()}"
        site.db.run(f"CREATE DATABASE {name}")
        path, url = None, f"{server}/{name}"
    old = Database(path, url)
    for statement in filter(str.strip, FIRST.split(";")):
        old.run(statement)
    old.insert("accounts", id="acc_1", github_id=1, login="olga", kind="user", created=1.0)
    old.insert("repos", id=5, account_id="acc_1", name="olga/calc", private=0, active=1)
    old.insert("pulls", repo_id=5, number=1, title="t", author_id=1, author="olga", head_sha="a", state="open",
               updated=1.0)
    old.close()
    starts = [threading.Thread(target=lambda: (one := Database(path, url), one.migrate(), one.close())) for _ in range(6)]
    for one in starts:  # the programs of a new version all start together
        one.start()
    for one in starts:
        one.join()
    now = Database(path, url)
    check("the version is recorded", now.get(SCHEMA_ROW) == str(len(MIGRATIONS)), now.get(SCHEMA_ROW))
    check("the rows are still there", now.value("SELECT login AS v FROM accounts") == "olga"
          and now.value("SELECT title AS v FROM pulls") == "t")
    check("the new columns and tables are usable", now.one("SELECT approved_sha FROM pulls")["approved_sha"] is None
          and now.all("SELECT open_bugs FROM reviews") == [] and now.all("SELECT * FROM payments") == [])
    now.put(SCHEMA_ROW, str(len(MIGRATIONS) + 1))
    try:
        now.migrate()
        told = ""
    except ConfigProblem as problem:
        told = str(problem)
    check("an older program does not touch a newer database", "newer version" in told, told)
    now.close()
    site.close()


def test_relay_limit(work: Path) -> None:
    """One review container cannot take all connections, and the relay goes nowhere but to its target."""
    from service.nonslop_service.relay import PER_CONTAINER
    target, door = socket.create_server(("127.0.0.1", 0), backlog=64), free_port()
    relay = start({"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT / "service")}, "relay", "--listen", f"127.0.0.1:{door}",
                  "--target", f"127.0.0.1:{target.getsockname()[1]}")
    held = []
    try:
        stop = time.time() + 20
        while len(held) < PER_CONTAINER and time.time() < stop:
            try:
                held.append(socket.create_connection(("127.0.0.1", door), 5))
            except OSError:
                time.sleep(0.1)
        for one in held:
            one.sendall(b"x")
        inner = [target.accept()[0] for _ in held]
        check("the allowed connections pass", [one.recv(1) for one in inner] == [b"x"] * PER_CONTAINER)
        extra = socket.create_connection(("127.0.0.1", door), 5)
        check("one more is closed", extra.recv(1) == b"")
        extra.close()
        held.pop().close()
        check("an end is passed on", inner[-1].recv(1) == b"")
        inner.pop().close()
        time.sleep(0.3)
        again = socket.create_connection(("127.0.0.1", door), 5)
        again.sendall(b"y")
        inner.append(target.accept()[0])
        check("then there is room again", inner[-1].recv(1) == b"y")
        held.append(again)
        for one in inner:
            one.close()
    finally:
        relay.terminate()
        relay.communicate(timeout=20)
        for one in [*held, target]:
            one.close()


if __name__ == "__main__":
    sys.exit(main("service-upkeep-", globals()))
