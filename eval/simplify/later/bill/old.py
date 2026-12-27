"""Amounts of money: whole cents inside, text outside."""
import math

RATES = {"food": 0.05, "books": 0.0, "other": 0.2}


def cents(text: str) -> int:
    """Reads 12, 12.3, 12.34 and -1,234.50."""
    clean = text.strip().replace(",", "")
    negative = False
    if clean.startswith("-"):
        negative = True
        clean = clean[1:]
    if "." in clean:
        whole, rest = clean.split(".", 1)
    else:
        whole = clean
        rest = ""
    if whole == "" and rest == "":
        raise ValueError(f"not an amount: {text!r}")
    if len(rest) > 2:
        raise ValueError(f"more than two decimals: {text!r}")
    while len(rest) < 2:
        rest = rest + "0"
    if whole == "":
        whole = "0"
    if not (whole + rest).isascii() or not (whole + rest).isdigit():
        raise ValueError(f"not an amount: {text!r}")
    amount = int(whole) * 100 + int(rest)
    if negative:
        return -amount
    return amount


def shown(amount: int) -> str:
    sign = ""
    if amount < 0:
        sign = "-"
        amount = -amount
    whole = amount // 100
    rest = amount % 100
    digits = str(whole)
    groups = []
    while len(digits) > 3:
        groups.insert(0, digits[-3:])
        digits = digits[:-3]
    groups.insert(0, digits)
    if rest < 10:
        return sign + ",".join(groups) + ".0" + str(rest)
    return sign + ",".join(groups) + "." + str(rest)


def split(amount: int, people: int) -> list[int]:
    """Equal shares; the first ones pay the cents that are left over."""
    if people <= 0:
        raise ValueError("nobody to pay")
    share = amount // people
    left = amount - share * people
    result = []
    for number in range(people):
        if number < left:
            result.append(share + 1)
        else:
            result.append(share)
    return result


def with_tax(items: list[tuple[str, float]]) -> float:
    """The full price; kinds that are not known are taxed like `other`."""
    total = 0.0
    for kind, price in items:
        if kind in RATES:
            rate = RATES[kind]
        else:
            rate = RATES["other"]
        total = total + price * (1 + rate)
    return round(total, 2)


def spread(values: list[float]) -> float:
    """How far values lie from their mean, 0 for fewer than two."""
    if len(values) < 2:
        return 0.0
    total = 0.0
    for value in values:
        total = total + value
    mean = total / len(values)
    squares = 0.0
    for value in values:
        squares = squares + (value - mean) ** 2
    return math.sqrt(squares / (len(values) - 1))


def settle(debts: dict[str, int], name: str, paid: int) -> int:
    """Takes a payment off what someone owes; returns what is too much."""
    if name not in debts:
        return paid
    if paid >= debts[name]:
        rest = paid - debts[name]
        del debts[name]
        return rest
    debts[name] = debts[name] - paid
    return 0
