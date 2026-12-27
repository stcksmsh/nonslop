"""Amounts of money: whole cents inside, text outside."""
import math

RATES = {"food": 0.05, "books": 0.0, "other": 0.2}


def cents(text: str) -> int:
    """Reads 12, 12.3, 12.34 and -1,234.50."""
    clean = text.strip().replace(",", "")
    whole, _, rest = clean.removeprefix("-").partition(".")
    if not whole and not rest:
        raise ValueError(f"not an amount: {text!r}")
    if len(rest) > 2:
        raise ValueError(f"more than two decimals: {text!r}")
    digits = (whole or "0") + rest.ljust(2, "0")
    if not (digits.isascii() and digits.isdigit()):
        raise ValueError(f"not an amount: {text!r}")
    return -int(digits) if clean.startswith("-") else int(digits)


def shown(amount: int) -> str:
    whole, rest = divmod(abs(amount), 100)
    return f"{'-' if amount < 0 else ''}{whole:,}.{rest:02}"


def split(amount: int, people: int) -> list[int]:
    """Equal shares; the first ones pay the cents that are left over."""
    if people <= 0:
        raise ValueError("nobody to pay")
    share, left = divmod(amount, people)
    return [share + 1] * left + [share] * (people - left)


def with_tax(items: list[tuple[str, float]]) -> float:
    """The full price; kinds that are not known are taxed like `other`."""
    total = 0.0
    for kind, price in items:
        total += price * (1 + RATES.get(kind, RATES["other"]))
    return round(total, 2)


def spread(values: list[float]) -> float:
    """How far values lie from their mean, 0 for fewer than two."""
    if len(values) < 2:
        return 0.0
    total = squares = 0.0
    for value in values:
        total += value
    mean = total / len(values)
    for value in values:
        squares += (value - mean) ** 2
    return math.sqrt(squares / (len(values) - 1))


def settle(debts: dict[str, int], name: str, paid: int) -> int:
    """Takes a payment off what someone owes; returns what is too much."""
    if name not in debts:
        return paid
    debts[name] -= paid
    return -debts.pop(name) if debts[name] <= 0 else 0
