"""Money. Stripe holds the truth: every signed event only makes the service read the customer again and copy what it finds.

`NoBilling` is what a self-hosted service runs with; the rest of the package never asks which one it has.
"""
import json
import secrets
import threading
import time

from .api import Api, ApiError
from .config import Config, ConfigProblem
from .core import Service

VERSION = "2024-06-20"
PAYING = ("active", "trialing", "past_due")  # past_due: Stripe is still retrying the card
ENDED = ("canceled", "incomplete_expired")
EVENTS = ("checkout.session.completed", "customer.subscription.created", "customer.subscription.updated",
          "customer.subscription.deleted", "customer.subscription.paused", "customer.subscription.resumed",
          "invoice.paid", "charge.refunded", "charge.dispute.created", "charge.dispute.closed")
WON = ("won", "warning_closed")  # a dispute that ended with the money here
MAX_SEATS = 1000
WATCHED = 7 * 86400
INVOICES_KEPT = 100 * 86400  # how far back paid invoices are read again, for refunds and disputes that come late


class BillingProblem(Exception):
    """What the person at the billing page should read."""


class NoBilling:
    on = False

    def checkout(self, account, plan: str, seats: int) -> str:
        raise BillingProblem("This service takes no payments.")

    def portal(self, account) -> str:
        raise BillingProblem("This service takes no payments.")

    def set_seats(self, account, seats: int) -> None:
        raise BillingProblem("This service takes no payments.")

    def cancel(self, account) -> None:
        """Nothing was ever charged."""

    def refresh(self, account) -> None:
        """Nothing to copy."""

    def look_after(self) -> None:
        """Nobody to look after."""

    def receive(self, body: bytes) -> str:
        return "ignored"

    def problems(self) -> list[str]:
        return []


class StripeBilling:
    on = True

    def __init__(self, service: Service) -> None:
        self.service, self.config, self.db = service, service.config, service.db
        self.api = Api(self.config.stripe_api, {"Authorization": f"Bearer {self.config.stripe_key}",
                                                "Stripe-Version": VERSION})
        # One event at a time, so an older copy of a subscription cannot land on top of a newer one.
        self.lock = threading.Lock()

    def post(self, path: str, form: dict, once: str = "") -> dict:
        return self.api.call("POST", path, form=form, headers={"Idempotency-Key": once or secrets.token_hex(16)})

    def customer(self, account) -> str:
        if account["stripe_customer"]:
            return account["stripe_customer"]
        made = self.post("/v1/customers", {"name": account["login"], "metadata[account]": account["id"]},
                         once=f"customer-{account['id']}")["id"]
        self.db.run("UPDATE accounts SET stripe_customer = ? WHERE id = ?", made, account["id"])
        return made

    def checkout(self, account, plan: str, seats: int) -> str:
        """The address of Stripe's payment page. An account can have one open payment page and one subscription."""
        chosen = self.config.plans.get(plan)
        if chosen is None or not chosen.stripe_price:
            raise BillingProblem("This plan cannot be bought yet: the operator has not set its Stripe price.")
        if account["subscription_status"] in PAYING:
            raise BillingProblem("There is a subscription already. Change its seats, or manage it at Stripe.")
        customer = self.customer(account)
        self.close_pages(customer)
        page = f"{self.config.url}/a/{account['login']}/billing"
        made = self.post("/v1/checkout/sessions", {
            "mode": "subscription", "customer": customer, "client_reference_id": account["id"],
            "line_items[0][price]": chosen.stripe_price, "line_items[0][quantity]": checked_seats(seats),
            "success_url": f"{page}?paid=1", "cancel_url": page})
        return made["url"]

    def listed(self, path: str) -> list[dict]:
        """Every page of one of Stripe's lists."""
        found, after = [], ""
        while True:
            answer = self.api.call("GET", f"{path}&limit=100{after}")
            found += answer["data"]
            if not answer["has_more"] or not answer["data"]:
                return found
            after = f"&starting_after={answer['data'][-1]['id']}"

    def close_pages(self, customer: str) -> None:
        for session in self.listed(f"/v1/checkout/sessions?customer={customer}&status=open"):
            self.post(f"/v1/checkout/sessions/{session['id']}/expire", {})

    def subscriptions(self, customer: str) -> list[dict]:
        return self.listed(f"/v1/subscriptions?customer={customer}&status=all")

    def portal(self, account) -> str:
        if not account["stripe_customer"]:
            raise BillingProblem("There is nothing to manage yet.")
        return self.post("/v1/billing_portal/sessions", {
            "customer": account["stripe_customer"],
            "return_url": f"{self.config.url}/a/{account['login']}/billing"})["url"]

    def set_seats(self, account, seats: int) -> None:
        if account["subscription_status"] not in PAYING:
            raise BillingProblem("There is no subscription to change.")
        with self.lock:
            now = self.api.call("GET", f"/v1/subscriptions/{account['stripe_subscription']}")
            item = now["items"]["data"][0]
            # More seats are charged now and count only once that is paid; fewer give a credit on the next bill.
            how = {"proration_behavior": "always_invoice", "payment_behavior": "pending_if_incomplete"} \
                if checked_seats(seats) > item["quantity"] else {"proration_behavior": "create_prorations"}
            changed = self.post(f"/v1/subscriptions/{now['id']}", {
                "items[0][id]": item["id"], "items[0][quantity]": seats, **how})
            self.read(account["stripe_customer"])
        if changed.get("pending_update"):
            raise BillingProblem("Stripe could not charge the card, so the seats stay as they are. Open the payment at Stripe, "
                                 "or change the card there and try again.")

    def cancel(self, account) -> None:
        """Ends all the customer could still pay for. Raises when Stripe does not confirm it: the deletion is tried again."""
        if account["stripe_customer"]:
            # Written first: a payment that is on its way when the account goes is then known as one to undo.
            self.db.put(left(account["stripe_customer"]), str(time.time()))
            self.close_pages(account["stripe_customer"])
            self.end_all(account["stripe_customer"])

    def look_after(self) -> None:
        """Looks at the customers of deleted accounts for a while: the event of a late payment can be lost."""
        for row in self.db.all("SELECT name, value FROM kv WHERE name LIKE ?", left("%")):
            if float(row["value"]) > time.time() - WATCHED:
                self.read(row["name"].removeprefix(left("")))

    def end_all(self, customer: str) -> list[str]:
        ended = [one["id"] for one in self.subscriptions(customer) if one["status"] not in ENDED]
        for subscription in ended:
            try:
                self.api.call("DELETE", f"/v1/subscriptions/{subscription}")
            except ApiError as error:
                if error.status != 404:
                    raise
        return ended

    def refresh(self, account) -> None:
        """Copies what Stripe has now, for events that never came: once a day, and when someone returns from paying."""
        if not account["stripe_customer"]:
            return
        with self.lock:
            self.read(account["stripe_customer"])

    def receive(self, body: bytes) -> str:
        """Handles an event whose signature is already checked: `done`, `repeat` or `ignored`."""
        event = json.loads(body)
        if event["type"] not in EVENTS or (event.get("livemode") and not self.config.allow_live):
            return "ignored"
        if self.db.one("SELECT id FROM stripe_events WHERE id = ?", event["id"]):
            return "repeat"
        item = event["data"]["object"]
        with self.lock:
            if item["object"] == "dispute":
                item = self.api.call("GET", f"/v1/charges/{item['charge']}")
            if item.get("customer"):
                self.read(item["customer"])
            self.db.run("INSERT INTO stripe_events (id, received) VALUES (?, ?) ON CONFLICT (id) DO NOTHING",
                        event["id"], time.time())
        return "done"

    def read(self, customer: str) -> None:
        """Copies what the customer has and has paid. Customers this service did not make are left alone."""
        account = self.db.one("SELECT * FROM accounts WHERE stripe_customer = ?", customer)
        if account is None:
            if self.db.get(left(customer)):
                for one in self.end_all(customer):
                    self.service.audit(None, "Stripe", "payment without an account", f"{one} of the deleted customer "
                                       f"{customer} was cancelled: refund at Stripe what was paid for it")
            return
        found = self.subscriptions(customer)
        since = int(time.time() - INVOICES_KEPT)
        invoices = self.listed(f"/v1/invoices?customer={customer}&status=paid&created[gte]={since}"
                               "&expand[]=data.charge.dispute")
        with self.db.tx():
            account = self.service.account(account["id"])
            if account is None:
                return
            for invoice in invoices:
                self.receipt(account, invoice)
            # The one that is known stays the one that counts, as long as it is paid.
            found.sort(key=lambda one: (one["status"] not in PAYING, one["id"] != account["stripe_subscription"]))
            if found:
                self.copy(account, found[0])
            for other in found[1:]:
                if other["status"] in PAYING:
                    self.report(account, "second subscription", f"{other['id']} is charged as well: cancel it at Stripe")

    def report(self, account, action: str, detail: str) -> None:
        """Tells the account and the operator, once."""
        if not self.db.one("SELECT id FROM audit WHERE account_id = ? AND action = ? AND detail = ?",
                           account["id"], action, detail):
            self.service.audit(account["id"], "Stripe", action, detail)
            self.service.audit(None, "Stripe", action, f"{account['login']}: {detail}")

    def receipt(self, account, invoice: dict) -> None:
        """What was received for which period: without tax, less refunds, and nothing while a dispute is open or lost."""
        periods = [line["period"] for line in invoice["lines"]["data"]]
        if not invoice.get("subscription") or not periods:
            return
        until, charge = max(one["end"] for one in periods), invoice.get("charge") or {}
        cents = min(invoice["amount_paid"], invoice.get("total_excluding_tax") or invoice["amount_paid"]) \
            - charge.get("amount_refunded", 0)
        if charge.get("disputed") and (charge.get("dispute") or {}).get("status") not in WON:
            cents = 0
        self.db.run("INSERT INTO payments (invoice, account_id, since, until, cents) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT (invoice) DO UPDATE SET since = excluded.since, until = excluded.until, cents = excluded.cents",
                    invoice["id"], account["id"], min(one["start"] for one in periods if one["end"] == until), until,
                    max(cents, 0))

    def copy(self, account, subscription: dict) -> None:
        """Copies plan, seats and status to the account."""
        paying = subscription["status"] in PAYING
        item = subscription["items"]["data"][0]
        plan = next((key for key, value in self.config.plans.items()
                     if value.stripe_price and value.stripe_price == item["price"]["id"]), None)
        if paying and plan is None:
            self.report(account, "unknown price", str(item["price"]["id"]))
        paying = paying and plan is not None
        seats = min(int(item["quantity"]), MAX_SEATS) if paying else 0
        fields = (plan if paying else "free", seats, subscription["id"], subscription["status"],
                  subscription.get("current_period_end") or item.get("current_period_end"))
        self.db.run("UPDATE accounts SET plan = ?, seats_paid = ?, stripe_subscription = ?, "
                    "subscription_status = ?, period_end = ? WHERE id = ?", *fields, account["id"])
        if fields[:2] != (account["plan"], account["seats_paid"]):
            self.service.audit(account["id"], "Stripe", "plan changed", f"{fields[0]}, {seats} paid seats")

    def problems(self) -> list[str]:
        """What is wrong between the plans file and Stripe; the price people see must be the price they pay."""
        found = []
        for plan in self.config.plans.values():
            if not plan.seat_price:
                continue
            if not plan.stripe_price:
                found.append(f"plan {plan.key}: stripe_price is empty, so it cannot be bought")
                continue
            try:
                price = self.api.call("GET", f"/v1/prices/{plan.stripe_price}")
            except ApiError as error:
                found.append(f"plan {plan.key}: {error}")
                continue
            real = (price["unit_amount"], price["currency"], (price.get("recurring") or {}).get("interval"))
            if real != (round(plan.seat_price * 100), self.config.currency, "month"):
                found.append(f"plan {plan.key}: Stripe charges {real}, the plans file says {plan.seat_price} "
                             f"{self.config.currency} a month")
        return found


def left(customer: str) -> str:
    """The row that says a Stripe customer belonged to an account that is gone."""
    return f"stripe_gone:{customer}"


def checked_seats(seats: int) -> int:
    if not 1 <= seats <= MAX_SEATS:
        raise BillingProblem(f"The number of seats must be between 1 and {MAX_SEATS}.")
    return seats


def load_billing(service: Service) -> NoBilling | StripeBilling:
    config: Config = service.config
    if config.self_hosted:
        return NoBilling()
    if not config.stripe_key.startswith(("sk_test_", "rk_test_", "sk_live_", "rk_live_")):
        raise ConfigProblem("NONSLOP_BILLING=stripe needs STRIPE_SECRET_KEY (sk_test_...)")
    return StripeBilling(service)
