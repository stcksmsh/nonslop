"""Adds up order lines and splits bills."""


class LedgerError(ValueError):
    pass


def merge_totals(rows, totals=None):
    if totals is None:
        totals = {}
    for row in rows:
        name = row[0]
        amount = row[1]
        if name in totals:
            totals[name] = totals[name] + amount
        else:
            totals[name] = amount
    return totals


def apply_discount(prices, percent):
    if percent < 0 or percent > 100:
        raise LedgerError("discount of %s percent makes no sense" % percent)
    result = []
    for price in prices:
        reduced = price * (100 - percent) / 100
        reduced = round(reduced, 2)
        result.append(reduced)
    return result


def split_bill(cents, people):
    if people <= 0:
        raise ValueError("nobody to split the bill with")
    if cents < 0:
        raise LedgerError("a bill cannot be negative")
    base = cents // people
    rest = cents - base * people
    shares = []
    for number in range(people):
        if number < rest:
            shares.append(base + 1)
        else:
            shares.append(base)
    return shares


def average(values):
    total = 0.0
    count = 0
    for value in values:
        total = total + value
        count = count + 1
    if count == 0:
        return None
    return total / count


def median(values):
    ordered = sorted(values)
    size = len(ordered)
    if size == 0:
        raise LedgerError("no values")
    middle = size // 2
    if size % 2 == 1:
        return ordered[middle]
    else:
        return (ordered[middle - 1] + ordered[middle]) / 2


def largest(values, count=1):
    picked = []
    for value in values:
        position = 0
        while position < len(picked) and picked[position] >= value:
            position = position + 1
        picked.insert(position, value)
        if len(picked) > count:
            picked.pop()
    return picked


def running_balance(entries, start=0):
    balance = start
    history = []
    for entry in entries:
        kind = entry["kind"]
        amount = entry["amount"]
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
