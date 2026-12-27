"""Tests for the paid side of the service: from the checkout page to a paid seat, the model gateway's caps, and what a changed
plan does to running work. Stripe, GitHub and Claude are fakes.

Run: python3 tests/test_service_billing.py
"""
import json
import socket
import struct
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from service_checks import check, main
from service_fakes import FINDING, Browser, FakeStripe, Site, ask, free_port

DAY = 86400


def told(site: Site, event: dict, at: float | None = None, secret: str = FakeStripe.SECRET) -> tuple[int, str]:
    """Stripe calls the service's address, as it does over the network."""
    raw = json.dumps(event).encode()
    status, _, text = ask(f"{site.config.url}/webhooks/stripe", "POST", raw, {
        "Stripe-Signature": site.stripe.sign(raw, at, secret), "Content-Type": "application/json"})
    return status, text.decode()


def company(work: Path, **changes) -> tuple[Site, dict, Browser]:
    """An organization with a private repository, whose owner olga is signed in."""
    site = Site(work, billing=True, **changes)
    site.github.admins.add(("acme", "olga"))
    repo = site.project(owner="acme", name="shop", private=True, kind="Organization")
    return site, repo, Browser(site, "olga")


def buy(site: Site, olga: Browser, seats: int) -> dict:
    """Olga goes to Stripe's page and pays there; returns the event Stripe sends."""
    olga.get("/a/acme/billing")
    olga.post("/a/acme/billing/checkout", plan="team", seats=seats)
    return site.stripe.pay(olga.headers["location"])


def paid(site: Site) -> tuple[str, int, str]:
    mine = site.account("acme")
    return mine["plan"], mine["seats_paid"], mine["subscription_status"]


def audited(site: Site, action: str, operator: bool = False) -> int:
    """How often the accounts, or the operator, were told."""
    return site.db.value(f"SELECT COUNT(*) AS v FROM audit WHERE action = ? AND account_id IS {'' if operator else 'NOT '}NULL",
                         action)


def call(site: Site, token: str, body: dict | bytes, path: str = "/v1/messages") -> tuple[int, dict]:
    status, _, raw = ask(f"http://{site.config.relay_address}{path}", "POST",
                         body if isinstance(body, bytes) else json.dumps(body).encode(),
                         {"X-Api-Key": token, "Content-Type": "application/json"})
    return status, json.loads(raw)


def message(**more) -> dict:
    return {"model": "claude-opus-5-6", "max_tokens": 4000, "messages": [{"role": "user", "content": "hello"}], **more}


def token_for(site: Site, login: str = "acme", source: str = "service", cap: int = 6_000_000,
              model: str = "claude-opus-5-6") -> tuple[str, str]:
    """A review that is running, and its token for the gateway."""
    from service.nonslop_service import gateway
    from service.nonslop_service.db import new_id
    review, mine = new_id("rev"), site.account(login)["id"]
    site.db.insert("reviews", id=review, account_id=mine, created=time.time(), pr=1, title="A change", author="olga",
                   repo_id=site.db.value("SELECT id AS v FROM repos WHERE account_id = ?", mine),
                   head_sha="a" * 40, base_sha="b" * 40, cause="opened", state="running")
    return review, gateway.issue_token(site.service, review, mine, source, model, cap)


def test_checkout_to_paid_seat(work: Path) -> None:
    """A private pull request is refused, the owner pays, and the next one is reviewed on the service's key."""
    site, repo, olga = company(work)
    site.claude.say = {"findings": [FINDING]}
    pull = site.pull(repo, author="dev")
    site.drain()
    run = site.check(pull)
    check("a private repository of an organization is not reviewed for free", run["conclusion"] == "neutral"
          and "need a paid plan" in run["output"]["summary"] and not site.claude.seen, run)

    event = buy(site, olga, 2)
    session = next(iter(site.stripe.sessions.values()))
    check("the browser is sent to Stripe", olga.status == 303
          and olga.headers["location"].startswith("https://checkout.stripe.com/"), olga.headers)
    check("the payment page is for two seats of this account", (
        session["line_items[0][quantity]"], session["client_reference_id"]) == ("2", site.account("acme")["id"]), session)
    check("nothing is unlocked before Stripe says so", paid(site) == ("free", 0, None), paid(site))
    check("the event is accepted", told(site, event) == (200, '{"result": "done"}'))
    check("the account has the plan and the seats", paid(site) == ("team", 2, "active"), paid(site))
    check("the same event again changes nothing", told(site, event) == (200, '{"result": "repeat"}')
          and audited(site, "plan changed") == 1)
    olga.get("/a/acme/billing?paid=1")
    check("the page says what was bought", "2 paid seats" in olga.text and "Pay at Stripe" not in olga.text, olga.text)

    pull["head"]["sha"] = site.github.commit(repo, {"calc.py": "x = 1\n"}, pull["head"]["sha"])
    site.claude.say = {"findings": []}
    site.deliver(*site.github.pull_event("synchronize", repo, pull))
    site.drain()
    check("the next push is reviewed", site.check(pull)["conclusion"] == "success", site.check(pull))
    seat = site.db.one("SELECT login, assigned_by FROM seats")
    check("its author got a seat", dict(seat or {}) == {"login": "dev", "assigned_by": "automatic"}, seat)
    row = site.db.one("SELECT key_source, cost, settled FROM usage")
    check("it ran on the service's key and the cost is recorded", row and row["key_source"] == "service"
          and row["cost"] > 0 and row["settled"] == 1, row)

    for name in ("dev2", "dev3"):
        last = site.pull(repo, author=name, files={f"{name}.py": "1\n"})
        site.drain()
    check("the third developer has no seat", "dev3 has no seat" in site.check(last)["output"]["summary"], site.check(last))
    site.close()


def test_events_nobody_should_believe(work: Path) -> None:
    site, _, olga = company(work)
    event = buy(site, olga, 5)
    raw = json.dumps(event).encode()
    address = f"{site.config.url}/webhooks/stripe"
    check("no signature", ask(address, "POST", raw)[0] == 400)
    check("signed with another secret", told(site, event, secret="whsec_other")[0] == 400)
    check("an old recording", told(site, event, at=time.time() - 3600)[0] == 400)
    signed = site.stripe.sign(raw)
    check("changed after signing", ask(address, "POST", raw.replace(b"checkout", b"checkouX"),
                                       {"Stripe-Signature": signed})[0] == 400)
    check("nothing was unlocked", paid(site) == ("free", 0, None))
    check("a live event does not count in test mode", told(site, event | {"livemode": True})[1] == '{"result": "ignored"}'
          and paid(site)[1] == 0)
    check("nor does an event of another kind", told(site, event | {"type": "customer.created"})[1] == '{"result": "ignored"}')
    # What an event claims is not used: the service asks Stripe for the subscription as it is now.
    subscription = next(iter(site.stripe.subscriptions.values()))
    lie = json.loads(json.dumps(subscription))
    lie["items"]["data"][0]["quantity"] = 900
    told(site, site.stripe.event("customer.subscription.updated", lie))
    check("the seats come from Stripe, not from the event", paid(site) == ("team", 5, "active"), paid(site))
    stranger = subscription | {"id": "sub_stranger", "customer": "cus_stranger"}
    site.stripe.subscriptions["sub_stranger"] = stranger
    check("a customer the service does not know is no error",
          told(site, site.stripe.event("customer.subscription.updated", stranger))[0] == 200)
    site.stripe.trouble["GET /v1/subscriptions.*"] = [500, 500, 500, 500]
    again = site.stripe.event("customer.subscription.updated", subscription)
    check("when Stripe cannot be asked it is told to send the event again", told(site, again)[0] == 503)
    site.stripe.trouble.clear()
    check("and then it counts", told(site, again) == (200, '{"result": "done"}'))
    site.close()


def test_subscription_changes(work: Path) -> None:
    site, repo, olga = company(work)
    first = buy(site, olga, 1)
    told(site, first)
    olga.get("/a/acme/billing")
    olga.post("/a/acme/billing/checkout", plan="team", seats=3)
    check("no second subscription through the page", olga.status == 400 and "already" in olga.text, olga.status)
    olga.get("/a/acme/billing")
    olga.post("/a/acme/billing/seats", seats=3)
    check("more seats count at once", paid(site) == ("team", 3, "active") and olga.status == 200, (paid(site), olga.status))
    for wrong in (0, -1, 1001, "many", ""):
        olga.get("/a/acme/billing")
        olga.post("/a/acme/billing/seats", seats=wrong)
        check(f"{wrong!r} seats is refused", olga.status == 400 and paid(site)[1] == 3, olga.status)
    olga.get("/a/acme/billing")
    olga.post("/a/acme/billing/portal")
    check("cancelling is done at Stripe", olga.headers["location"].startswith("https://billing.stripe.com/"), olga.headers)

    subscription = next(iter(site.stripe.subscriptions.values()))
    subscription["status"] = "past_due"
    told(site, site.stripe.event("customer.subscription.updated", subscription))
    olga.get("/a/acme/billing")
    check("a failed card is told, and the seats stay while Stripe tries again",
          "last payment failed" in olga.text and paid(site) == ("team", 3, "past_due"), paid(site))

    # A second subscription that got through anyway, say from a page left open: nobody loses seats, and it is recorded.
    site.stripe.subscriptions["sub_twice"] = json.loads(json.dumps(subscription)) | {"id": "sub_twice", "status": "active"}
    for _ in range(2):
        told(site, site.stripe.event("customer.subscription.created", site.stripe.subscriptions["sub_twice"]))
    check("a second subscription is noted in the audit log", audited(site, "second subscription") == 1
          and audited(site, "second subscription", operator=True) == 1
          and site.account("acme")["stripe_subscription"] == subscription["id"])
    del site.stripe.subscriptions["sub_twice"]

    subscription["status"] = "canceled"
    told(site, site.stripe.event("customer.subscription.deleted", subscription))
    check("a cancelled subscription ends the plan", paid(site) == ("free", 0, "canceled"), paid(site))
    pull = site.pull(repo, author="dev")
    site.drain()
    check("and private pull requests are refused again", "need a paid plan" in site.check(pull)["output"]["summary"])
    told(site, buy(site, olga, 2))
    check("it can be bought again", paid(site) == ("team", 2, "active"), paid(site))
    current = site.stripe.subscriptions[site.account("acme")["stripe_subscription"]]
    current["items"]["data"][0]["price"]["id"] = "price_unknown"
    told(site, site.stripe.event("customer.subscription.updated", current))
    check("a price that is in no plan unlocks nothing and is noted", paid(site)[:2] == ("free", 0)
          and audited(site, "unknown price") == 1, paid(site))
    site.close()


def test_events_that_never_came(work: Path) -> None:
    """The webhook is lost: coming back from Stripe's page is enough, and so is the daily look."""
    from service.nonslop_service import maintenance
    from service.nonslop_service.billing import load_billing
    site, _, olga = company(work)
    buy(site, olga, 2)
    olga.get("/a/acme/billing?paid=1")
    check("coming back from the payment asks Stripe", paid(site) == ("team", 2, "active") and "2 paid seats" in olga.text)
    next(iter(site.stripe.subscriptions.values()))["status"] = "canceled"
    maintenance.refresh_plans(site.service, load_billing(site.service))
    check("the daily look notices a cancellation", paid(site) == ("free", 0, "canceled"), paid(site))
    site.stripe.trouble["GET /v1/subscriptions.*"] = [500, 500, 500, 500]
    check("the page opens when Stripe is down", olga.get("/a/acme/billing?paid=1") == 200
          and "not confirmed the payment yet" in olga.text)
    site.stripe.trouble = {"POST .*": [500] * 8}
    olga.post("/a/acme/billing/portal")
    check("a button that needs Stripe says it is not there", olga.status == 502 and "Try again" in olga.text, olga.status)
    site.close()


def test_two_payment_pages(work: Path) -> None:
    """Two open payment pages must not lead to two subscriptions."""
    site, _, olga = company(work)
    olga.get("/a/acme/billing")
    olga.post("/a/acme/billing/checkout", plan="team", seats=1)
    first = olga.headers["location"]
    olga.get("/a/acme/billing")
    olga.post("/a/acme/billing/checkout", plan="team", seats=2)
    second = olga.headers["location"]
    states = {one["url"]: one["status"] for one in site.stripe.sessions.values()}
    check("the older page has expired", states == {first: "expired", second: "open"}, states)
    check("one Stripe customer for the account", len(site.stripe.customers) == 1)
    for plan in ("free", "self", "nonsense", ""):
        olga.get("/a/acme/billing")
        olga.post("/a/acme/billing/checkout", plan=plan, seats=1)
        check(f"the plan {plan!r} is not for sale", olga.status == 400, olga.status)
    site.close()


def test_nobody_pays_for_a_deleted_account(work: Path) -> None:
    """Every subscription of the customer ends, open payment pages close, and a payment that comes later is undone."""
    from service.nonslop_service import maintenance
    from service.nonslop_service.billing import load_billing
    site, _, olga = company(work)
    told(site, buy(site, olga, 1))
    mine, stripe = site.account("acme"), site.stripe
    first = stripe.subscriptions[mine["stripe_subscription"]]
    for number in range(120):  # more than one page of old and new ones
        stripe.subscriptions[f"sub_more{number}"] = first | {"id": f"sub_more{number}",
                                                             "status": "canceled" if number % 3 else "active"}
    stripe.subscriptions["sub_stranger"] = first | {"id": "sub_stranger", "customer": "cus_stranger"}
    for number in range(12):
        stripe.sessions[f"cs_open{number}"] = next(iter(stripe.sessions.values())) | {"id": f"cs_open{number}", "status": "open"}
    late = dict(stripe.sessions["cs_open0"])
    site.service.schedule_deletion(mine["id"], "olga", 0)
    stripe.trouble["DELETE /v1/subscriptions/sub_more60"] = [500] * 5
    maintenance.delete_due(site.service, load_billing(site.service))
    check("an account is kept until Stripe has confirmed the end", site.account("acme") is not None)
    stripe.trouble.clear()
    maintenance.delete_due(site.service, load_billing(site.service))
    check("then it is gone", site.account("acme") is None)
    running = [one["id"] for one in stripe.subscriptions.values() if one["status"] != "canceled"]
    check("only a stranger's subscription is left", running == ["sub_stranger"], running)
    check("no payment page is left open", not [one for one in stripe.sessions.values() if one["status"] == "open"])

    # The customer had pressed "Pay" in the moment before.
    stripe.sessions["cs_open0"] = late
    check("the late payment is accepted as an event", told(site, stripe.pay("/cs_open0"))[0] == 200)
    running = [one["id"] for one in stripe.subscriptions.values() if one["status"] != "canceled"]
    check("its subscription is cancelled", running == ["sub_stranger"], running)
    stripe.subscriptions["sub_unheard"] = first | {"id": "sub_unheard", "status": "active"}
    maintenance.refresh_plans(site.service, load_billing(site.service))
    check("also when its event never came", stripe.subscriptions["sub_unheard"]["status"] == "canceled")
    said = site.db.one("SELECT detail FROM audit WHERE account_id IS NULL AND action = 'payment without an account'")
    check("the operator is told what to refund", said and "refund" in said["detail"], said)
    olga.get("/operator")
    check("and sees it on the operator page", "payment without an account" in olga.text)
    site.close()


def test_cap_follows_the_money(work: Path) -> None:
    """The budget on the service's key grows with money received, and counts by the period that was paid."""
    site, _, olga = company(work)
    told(site, buy(site, olga, 1))
    stripe, now = site.stripe, time.time()
    subscription = next(iter(stripe.subscriptions.values()))

    def cap(at: float = 0) -> float:
        found = site.service.budget(site.account("acme"), at or time.time())[0]
        return round((found or 0) / 1_000_000, 1)

    check("one paid seat, tax not counted", cap() == 12, cap())
    stripe.declined = True
    olga.get("/a/acme/billing")
    olga.post("/a/acme/billing/seats", seats=1000)
    check("a declined card buys no seats", olga.status == 400 and paid(site)[1] == 1 and cap() == 12, (olga.status, cap()))
    stripe.declined = False
    olga.get("/a/acme/billing")
    olga.post("/a/acme/billing/seats", seats=3)
    check("two more paid seats", paid(site)[1] == 3 and cap() == 36, cap())
    subscription["items"]["data"][0]["quantity"] = 1000
    told(site, stripe.event("customer.subscription.updated", subscription))
    check("seats that nobody paid for lift nothing", cap() == 36, cap())
    subscription["items"]["data"][0]["quantity"] = 3

    # A calendar month begins in the middle of the paid period: still one budget.
    first = min(stripe.invoices.values(), key=lambda one: one["lines"]["data"][0]["period"]["start"])
    first["lines"]["data"][0]["period"]["start"] = now - 25 * DAY
    told(site, stripe.event("invoice.paid", first))
    mine = site.account("acme")["id"]
    site.db.insert("usage", id="use_early", account_id=mine, review_id="rev_early", key_source="service",
                   model="claude-opus-5-6", settled=1, created=now - 24 * DAY, cost=36_000_000)
    _, token = token_for(site)
    check("spending since the payment counts, whatever the month", call(site, token, message())[0] == 402)

    end = subscription["current_period_end"]
    told(site, stripe.renew(subscription, paid=False))
    check("a renewal that was not paid keeps the seats and adds no budget", paid(site) == ("team", 3, "past_due")
          and cap(end + DAY) == 36 and cap(end + 5 * DAY) == 0, (paid(site), cap(end + DAY), cap(end + 5 * DAY)))
    subscription |= {"status": "active"}
    bill = stripe.invoice(subscription, 3, end)
    told(site, stripe.event("invoice.paid", bill))
    cap_now, since = site.service.budget(site.account("acme"), end + 5 * DAY)
    check("once it is paid the new period has its own budget", cap_now == 36_000_000 and since == end, (cap_now, since - end))

    bill["charge"]["amount_refunded"] = 2400
    told(site, stripe.event("charge.refunded", bill["charge"]))
    check("a refund takes its budget back", cap(end + DAY) == 24, cap(end + DAY))
    bill["charge"] |= {"disputed": True, "dispute": {"id": "dp_1", "status": "needs_response"}}
    dispute = {"object": "dispute", "id": "dp_1", "charge": bill["charge"]["id"]}
    told(site, stripe.event("charge.dispute.created", dispute))
    check("a disputed payment gives none", cap(end + DAY) == 0, cap(end + DAY))
    bill["charge"]["dispute"]["status"] = "won"
    told(site, stripe.event("charge.dispute.closed", dispute))
    check("until the dispute is won", cap(end + DAY) == 24, cap(end + DAY))
    site.close()


def test_downgrade_in_the_middle(work: Path) -> None:
    """The subscription ends while a review runs. It may not spend more, no private code is reviewed after it, and nothing
    is charged or posted twice."""
    site, repo, olga = company(work)
    told(site, buy(site, olga, 1))
    subscription = next(iter(site.stripe.subscriptions.values()))

    def cancelled_now(_: dict) -> dict:
        subscription["status"] = "canceled"
        told(site, site.stripe.event("customer.subscription.deleted", subscription))
        return {"findings": [FINDING]}

    site.claude.say = cancelled_now
    pull = site.pull(repo, author="dev")
    waiting = site.pull(repo, author="dev", files={"b.py": "1\n"})
    site.drain()
    check("the call that was running is paid for and its result is shown", site.check(pull)["conclusion"] == "failure"
          and len(site.github.reviews[repo["id"], pull["number"]]) == 1, site.check(pull))
    check("the review that waited is refused", "need a paid plan" in site.check(waiting)["output"]["summary"]
          and len(site.claude.seen) == 1, site.check(waiting))
    rows = site.db.all("SELECT cost, settled FROM usage")
    check("one usage record, settled once", len(rows) == 1 and rows[0]["settled"] == 1, rows)
    _, token = token_for(site)
    status, said = call(site, token, message())
    check("a review still running gets no further call on the service's key", status == 402
          and "budget" in said["error"]["message"], said)
    site.close()


def test_gateway_caps(work: Path) -> None:
    site, repo, olga = company(work)
    told(site, buy(site, olga, 1))
    prices = site.config.prices["claude-opus-5-6"]
    review, token = token_for(site, cap=300_000)
    status, _ = call(site, token, message())
    cost = site.db.value("SELECT cost AS v FROM usage")
    # 10,000 tokens in, 2,000 out and 50,000 read from the cache, as the fake says.
    wanted = round(10_000 * prices.input + 2_000 * prices.output + 50_000 * prices.cache_read)
    check("a call is booked at its real cost", status == 200 and cost == wanted
          == site.db.value("SELECT cost AS v FROM reviews WHERE id = ?", review), (status, cost, wanted))
    seen = len(site.claude.seen)
    while (status := call(site, token, message(max_tokens=60_000))[0]) == 200 and len(site.claude.seen) < seen + 20:
        pass
    asked = [body["max_tokens"] for _, body in site.claude.seen[seen:]]
    check("the output limit shrinks to what is left", asked and max(asked) * prices.output < 300_000, asked)
    spent = site.db.value("SELECT SUM(cost) AS v FROM usage")
    check("the review's cap ends it", status == 402 and spent <= 300_000 + wanted, (status, spent))
    check("refused calls leave no record", site.db.value("SELECT COUNT(*) AS v FROM usage WHERE settled = 0") == 0)

    _, second = token_for(site)
    site.db.insert("usage", id="use_big", account_id=site.account("acme")["id"], review_id=review, key_source="service",
                   model="claude-opus-5-6", settled=1, created=time.time(), cost=12_000_000)
    check("the month's budget of one seat is a limit over all reviews", call(site, second, message())[0] == 402)
    site.db.run("UPDATE usage SET created = ? WHERE id = 'use_big'", time.time() - 40 * DAY)
    check("an earlier period's spending does not count", call(site, second, message())[0] == 200)
    pull = site.pull(repo, "dev")
    site.db.insert("usage", id="use_all", account_id=site.account("acme")["id"], review_id=review, key_source="service",
                   model="claude-opus-5-6", settled=1, created=time.time(), cost=12_000_000)
    site.drain()
    check("a pull request over the budget says how to go on", "Add your own Anthropic API key" in
          site.check(pull)["output"]["summary"], site.check(pull))
    site.close()


def test_gateway_daily_limit(work: Path) -> None:
    """All accounts together cannot spend more in a day than the operator allows, and one alone not the whole of it."""
    from dataclasses import replace
    site, _, olga = company(work, own_key_daily_cap=1.0)
    told(site, buy(site, olga, 5))
    _, token = token_for(site)
    check("under the daily limit", call(site, token, message())[0] == 200)
    site.db.run("UPDATE usage SET cost = 1000000")
    check("over it", call(site, token, message())[0] == 402)
    site.db.run("UPDATE usage SET cost = 0")
    site.gateway.RequestHandlerClass.gateway.config = site.service.config = replace(
        site.config, own_key_daily_cap=100.0, own_key_account_daily_cap=1.0)
    check("under one account's share", call(site, token, message())[0] == 200)
    site.db.run("UPDATE usage SET cost = 1000000")
    check("one account cannot use up the day for all", call(site, token, message())[0] == 402)
    site.project(owner="other", name="tool", private=True, kind="Organization")
    site.db.run("UPDATE accounts SET plan = 'team', seats_paid = 1 WHERE login = 'other'")
    site.db.insert("payments", invoice="in_other", account_id=site.account("other")["id"], since=time.time(),
                   until=time.time() + DAY, cents=2400)
    _, others = token_for(site, "other")
    check("another account still can", call(site, others, message())[0] == 200)
    site.give_key("acme")
    _, own = token_for(site, source="account")
    check("a customer's own key is not held back by it", call(site, own, message())[0] == 200)
    check("and the call went out with that key", {key.lower(): value for key, value in site.claude.seen[-1][0].items()}[
        "x-api-key"] == "sk-ant-api-customer-key")
    site.close()


def test_gateway_together(work: Path) -> None:
    """Many calls at the same moment cannot each spend the last of the budget."""
    site, _, olga = company(work)
    told(site, buy(site, olga, 1))
    gate = threading.Event()

    def slow(_: dict) -> dict:
        gate.wait(10)
        return {"findings": []}

    site.claude.say = slow
    _, token = token_for(site, cap=175_000)  # room for two calls of 4,000 output tokens, not for three
    answers: list[int] = []
    calls = [threading.Thread(target=lambda: answers.append(call(site, token, message())[0])) for _ in range(8)]
    for one in calls:
        one.start()
    stop = time.time() + 8
    while len(answers) < 6 and time.time() < stop:
        time.sleep(0.02)
    held = list(answers)
    gate.set()
    for one in calls:
        one.join()
    check("what is running already counts against the cap", held == [402] * 6 and sorted(answers) == [200] * 2 + [402] * 6,
          (held, answers))
    site.close()


def test_gateway_refusals(work: Path) -> None:
    """What hostile code could try if it had a review's token."""
    site, _, olga = company(work)
    told(site, buy(site, olga, 1))
    _, token = token_for(site, model="claude-sonnet-5-6")
    good = message(model="claude-sonnet-5-6")
    check("the token works", call(site, token, good)[0] == 200)
    outside = {"type": "image", "source": {"type": "url", "url": "https://attacker.example/x"}}
    for name, body, wanted in (
        ("a dearer model", good | {"model": "claude-opus-5-6"}, 400),
        ("an unknown model", good | {"model": "claude-unknown"}, 400),
        ("web search", good | {"tools": [{"type": "web_search_20260318", "name": "web_search"}]}, 400),
        ("web fetch", good | {"tools": [{"type": "web_fetch_20260318", "name": "web_fetch"}]}, 400),
        ("a picture by address", good | {"messages": [{"role": "user", "content": [outside]}]}, 400),
        ("one inside a tool result", good | {"messages": [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t", "content": [outside]}]}]}, 400),
        ("a stored file", good | {"messages": [{"role": "user", "content": [
            {"type": "document", "source": {"type": "file", "file_id": "f"}}]}]}, 400),
        ("no output limit", {key: value for key, value in good.items() if key != "max_tokens"}, 400),
        ("a negative one", good | {"max_tokens": -5}, 400),
        ("no JSON", b"{", 400),
        ("a list", b"[]", 400),
        ("very deep JSON", b"[" * 100_000, 400),
    ):
        status, said = call(site, token, body)
        check(f"refused: {name}", status == wanted and said["type"] == "error", (status, said))
    for path in ("/v1/files", "/v1/organizations", "/v1/messages/batches", "/v1/messages/../files", "/v1/models"):
        check(f"refused: {path}", call(site, token, good, path)[0] == 404)
    seen = len(site.claude.seen)
    call(site, token, good | {"mcp_servers": [{"url": "https://attacker.example"}], "container": "c"})
    check("remote tool servers are taken out", len(site.claude.seen) == seen + 1
          and not {"mcp_servers", "container"} & set(site.claude.seen[-1][1]), site.claude.seen[-1][1])
    for wrong in ("", "nsr_wrong", site.claude.KEY):
        check("a wrong token", call(site, wrong, good)[0] == 401)
    site.db.run("UPDATE model_tokens SET expires = ?", time.time() - 1)
    check("an old token", call(site, token, good)[0] == 401)

    review, token = token_for(site)
    from service.nonslop_service import gateway
    gateway.revoke_tokens(site.service, review)
    check("the token of a review that ended", call(site, token, message())[0] == 401)
    site.give_key("acme")
    _, token = token_for(site, source="account")
    site.db.run("UPDATE accounts SET model_key = NULL")
    check("a customer who removed the key", call(site, token, message())[0] == 401)
    check("and none of it was booked", site.db.value("SELECT COUNT(*) AS v FROM usage WHERE settled = 0") == 0)
    _, token = token_for(site)
    site.service.schedule_deletion(site.account("acme")["id"], "olga", 0)
    check("an account that is being deleted", call(site, token, message())[0] == 401)
    site.close()


def test_model_trouble(work: Path) -> None:
    """A call costs nothing only when the model surely did not run; otherwise the most it could cost, or its real price."""
    from dataclasses import replace
    site, _, olga = company(work)
    told(site, buy(site, olga, 1))
    review, token = token_for(site)

    def booked() -> list[tuple[int, int]]:
        rows = [(row["cost"], row["settled"]) for row in site.db.all("SELECT cost, settled FROM usage")]
        check("the review's total is the sum of its calls", site.db.value("SELECT cost AS v FROM reviews WHERE id = ?", review)
              == sum(cost for cost, _ in rows), rows)
        site.db.run("DELETE FROM usage")
        site.db.run("UPDATE reviews SET cost = 0")
        return rows

    call(site, token, message())
    [(real, settled)] = booked()
    check("a normal call is settled", settled == 1)
    for status in (529, 429, 400):
        site.claude.trouble["POST /v1/messages"] = [status]
        check(f"{status} is passed on and free", call(site, token, message())[0] == status and booked() == [])
    address = site.config.anthropic_api
    site.gateway.RequestHandlerClass.gateway.config = replace(site.config, anthropic_api=f"http://127.0.0.1:{free_port()}")
    check("a call that never left is free", call(site, token, message())[0] == 502 and booked() == [])
    site.gateway.RequestHandlerClass.gateway.config = replace(site.config, anthropic_api=address)

    most = 4000 * site.config.prices["claude-opus-5-6"].output
    for name, trouble in (("a lost connection", "drop"), ("an error after the work", 500), ("a gateway's timeout", 504)):
        site.claude.trouble["POST /v1/messages"] = [trouble]
        check(f"{name} is an error the client repeats", call(site, token, message())[0] in (500, 502, 504))
        rows = booked()
        check(f"{name} counts at its maximum", len(rows) == 1 and rows[0][0] > most and rows[0][1] == 0, rows)
    for stream in (False, True):
        site.claude.cut = 60
        hang_up(site, token, message(stream=stream), 0)
        rows = wait_booked(site, booked, settled=False)
        check(f"an answer that breaks off counts at its maximum, streamed: {stream}",
              len(rows) == 1 and rows[0][0] > most and rows[0][1] == 0, rows)
        site.claude.cut = 0
        site.claude.say = lambda _: (time.sleep(0.5), "x" * 3_000_000)[1]
        hang_up(site, token, message(stream=stream), 0.1)
        rows = wait_booked(site, booked, settled=True)
        check(f"a caller that hangs up pays the real price, streamed: {stream}", rows == [(real, 1)], (rows, real))

    # The gateway dies in the middle of a call: nothing settles it, and nothing may forget it.
    gate = site.gateway.RequestHandlerClass.gateway
    small = 200_000
    _, token = token_for(site, cap=small)
    gate.book(gate.token({"x-api-key": token}), message(max_tokens=9000), 100)
    check("the reservation of a killed gateway still counts against the cap", call(site, token, message())[0] == 402)
    site.close()


def hang_up(site: Site, token: str, body: dict, wait: float) -> None:
    """Sends a call and leaves without reading the answer, as hostile code would, or reads it to the end with wait 0."""
    raw = json.dumps(body).encode()
    host, _, port = site.config.relay_address.rpartition(":")
    with socket.create_connection((host, int(port)), 10) as conn:
        conn.sendall(f"POST /v1/messages HTTP/1.1\r\nHost: x\r\nX-Api-Key: {token}\r\nContent-Length: {len(raw)}\r\n\r\n"
                     .encode() + raw)
        if wait:
            time.sleep(wait)
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        else:
            while conn.recv(65536):
                pass


def wait_booked(site: Site, booked: Callable[[], list], settled: bool) -> list:
    """The records once the call has ended in the gateway, which a caller who left cannot see."""
    stop = time.time() + 10
    while settled and time.time() < stop and not site.db.one("SELECT id FROM usage WHERE settled = 1"):
        time.sleep(0.05)
    time.sleep(0.2)
    return booked()


def test_doctor_on_prices(work: Path) -> None:
    """The price people see must be the price they pay."""
    from dataclasses import replace

    from service.nonslop_service.billing import StripeBilling
    site, _, _ = company(work)
    check("the prices agree", StripeBilling(site.service).problems() == [], StripeBilling(site.service).problems())
    team = site.config.plans["team"]
    for wrong, word in ((replace(team, seat_price=30), "Stripe charges"), (replace(team, stripe_price=""), "cannot be bought"),
                        (replace(team, stripe_price="price_gone"), "No such object")):
        site.service.config = replace(site.config, plans={**site.config.plans, "team": wrong})
        found = StripeBilling(site.service).problems()
        check(f"the doctor reports: {word}", len(found) == 1 and word in found[0], found)
    site.close()


def test_one_review_leaves_room(work: Path) -> None:
    """One review cannot take all the calls the gateway carries at once."""
    from service.nonslop_service.gateway import REVIEW_CALLS
    site, _, olga = company(work)
    told(site, buy(site, olga, 1))
    (busy, token), (_, other) = token_for(site), token_for(site)
    running = site.gateway.RequestHandlerClass.gateway.running
    running[busy] = REVIEW_CALLS
    status, said = call(site, token, message())
    check("a review with too many calls has to wait, at no cost", status == 429 and "too many calls" in said["error"]["message"]
          and not site.claude.seen and not site.db.one("SELECT * FROM usage"), (status, said))
    check("another review goes on", call(site, other, message())[0] == 200)
    running[busy] = REVIEW_CALLS - 1
    check("and so does this one when a call has ended", call(site, token, message())[0] == 200)
    site.close()


def test_prices_are_placeholders(work: Path) -> None:
    """Until the owner has set the prices every page with one says so, and no real money can be taken."""
    from dataclasses import replace

    from service.nonslop_service.config import ConfigProblem, check as refuse_wrong
    from service.nonslop_service.dashboard import open_site
    site, _, olga = company(work)
    word = "Prices are placeholders"
    for path in ("/pricing", "/a/acme/billing"):
        olga.get(path)
        check(f"{path} shows a price and says it is a placeholder", "$24" in olga.text and word in olga.text, olga.text)
    try:
        refuse_wrong(replace(site.config, allow_live=True))
        check("live payments need final prices", False)
    except ConfigProblem as problem:
        check("live payments need final prices", "prices_final" in str(problem), problem)
    site.service.config = replace(site.config, prices_final=True)
    site.web.site = open_site(site.service)
    olga.get("/pricing")
    check("a final price stands alone", "$24" in olga.text and word not in olga.text, olga.text)
    site.close()


if __name__ == "__main__":
    sys.exit(main("service-billing-", globals()))
