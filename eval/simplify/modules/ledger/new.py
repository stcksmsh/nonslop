"""Adds up order lines and splits bills."""


class LedgerError(ValueError):
    pass


def merge_totals(rows, totals=None):
    totals = {} if totals is None else totals
    for name, amount in ((row[0], row[1]) for row in rows):
        totals[name] = totals[name] + amount if name in totals else amount
    return totals


def apply_discount(prices, percent):
    if percent < 0 or percent > 100:
        raise LedgerError("discount of %s percent makes no sense" % percent)
    return [round(price * (100 - percent) / 100, 2) for price in prices]


def split_bill(cents, people):
    if people <= 0:
        raise ValueError("nobody to split the bill with")
    if cents < 0:
        raise LedgerError("a bill cannot be negative")
    base, rest = cents // people, cents - cents // people * people
    return [base + 1 if number < rest else base for number in range(people)]


def average(values):
    total, count = 0.0, 0
    for value in values:
        total += value
        count += 1
    return total / count if count else None


def median(values):
    ordered = sorted(values)
    if not ordered:
        raise LedgerError("no values")
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def largest(values, count=1):
    return sorted(values, reverse=True)[:max(count, 0)]


def running_balance(entries, start=0):
    balance, history = start, []
    for entry in entries:
        kind, amount = entry["kind"], entry["amount"]
        if kind == "in":
            balance = balance + amount
        elif kind == "out":
            if amount > balance:
                raise LedgerError("balance %s does not cover %s" % (balance, amount))
            balance = balance - amount
        elif kind == "set":
            balance = amount
        else:
            raise KeyError(kind)
        history.append(balance)
    return history
