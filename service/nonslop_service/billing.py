"""Money. Stripe holds the truth: every signed event only makes the service read the subscription again and copy it.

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
EVENTS = ("checkout.session.completed", "customer.subscription.created", "customer.subscription.updated",
          "customer.subscription.deleted", "customer.subscription.paused", "customer.subscription.resumed")
MAX_SEATS = 1000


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
        for session in self.api.call("GET", f"/v1/checkout/sessions?customer={customer}&status=open&limit=10")["data"]:
            self.post(f"/v1/checkout/sessions/{session['id']}/expire", {})
        page = f"{self.config.url}/a/{account['login']}/billing"
        made = self.post("/v1/checkout/sessions", {
            "mode": "subscription", "customer": customer, "client_reference_id": account["id"],
            "line_items[0][price]": chosen.stripe_price, "line_items[0][quantity]": checked_seats(seats),
            "success_url": f"{page}?paid=1", "cancel_url": page})
        return made["url"]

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
            changed = self.post(f"/v1/subscriptions/{now['id']}", {
                "items[0][id]": now["items"]["data"][0]["id"], "items[0][quantity]": checked_seats(seats),
                "proration_behavior": "create_prorations"})
            self.copy(changed)

    def cancel(self, account) -> None:
        """Ends the subscription at once. Raises when Stripe does not confirm it: nobody pays for a deleted account."""
        if account["stripe_subscription"] and account["subscription_status"] != "canceled":
            try:
                self.api.call("DELETE", f"/v1/subscriptions/{account['stripe_subscription']}")
            except ApiError as error:
                if error.status != 404:
                    raise

    def refresh(self, account) -> None:
        """Copies what Stripe has now, for events that never came: once a day, and when someone returns from paying."""
        if not account["stripe_customer"]:
            return
        with self.lock:
            found = self.api.call("GET", f"/v1/subscriptions?customer={account['stripe_customer']}&status=all&limit=20")
            for subscription in sorted(found["data"], key=lambda one: one["status"] not in PAYING):
                self.copy(subscription)

    def receive(self, body: bytes) -> str:
        """Handles an event whose signature is already checked: `done`, `repeat` or `ignored`."""
        event = json.loads(body)
        if event["type"] not in EVENTS or (event.get("livemode") and not self.config.allow_live):
            return "ignored"
        if self.db.one("SELECT id FROM stripe_events WHERE id = ?", event["id"]):
            return "repeat"
        item = event["data"]["object"]
        subscription = item.get("subscription") if item["object"] == "checkout.session" else item["id"]
        with self.lock:
            if subscription:
                self.copy(self.api.call("GET", f"/v1/subscriptions/{subscription}"))
            self.db.run("INSERT INTO stripe_events (id, received) VALUES (?, ?) ON CONFLICT (id) DO NOTHING",
                        event["id"], time.time())
        return "done"

    def copy(self, subscription: dict) -> None:
        """Copies plan, seats and status to the account of the subscription's customer."""
        with self.db.tx():
            account = self.db.one("SELECT * FROM accounts WHERE stripe_customer = ?", subscription["customer"])
            if account is None:
                return
            paying = subscription["status"] in PAYING
            other = account["stripe_subscription"] not in (None, subscription["id"])
            if other and account["subscription_status"] in PAYING:
                if paying:
                    self.service.audit(account["id"], "Stripe", "second subscription",
                                       f"{subscription['id']} is charged as well: cancel it at Stripe")
                return
            item = subscription["items"]["data"][0]
            plan = next((key for key, value in self.config.plans.items()
                         if value.stripe_price and value.stripe_price == item["price"]["id"]), None)
            if paying and plan is None:
                self.service.audit(account["id"], "Stripe", "unknown price", str(item["price"]["id"]))
            paying = paying and plan is not None
            seats = min(int(item["quantity"]), MAX_SEATS) if paying else 0
            fields = (plan if paying else "free", seats, subscription["id"], subscription["status"],
                      subscription.get("current_period_end") or item.get("current_period_end"))
            before = tuple(account[name] for name in ("plan", "seats_paid", "stripe_subscription",
                                                      "subscription_status", "period_end"))
            self.db.run("UPDATE accounts SET plan = ?, seats_paid = ?, stripe_subscription = ?, "
                        "subscription_status = ?, period_end = ? WHERE id = ?", *fields, account["id"])
            if fields[:2] != before[:2]:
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
