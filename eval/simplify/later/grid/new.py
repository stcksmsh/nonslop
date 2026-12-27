"""Plain text tables."""
from itertools import zip_longest


def cells(line: str, mark: str = "|") -> list[str]:
    """Splits a table line; a mark after a backslash belongs to the cell."""
    result, current, index = [], [], 0
    while index < len(line):
        if line[index] == "\\" and index + 1 < len(line) and line[index + 1] == mark:
            index += 1
            current.append(mark)
        elif line[index] == mark:
            result.append("".join(current).strip())
            current = []
        else:
            current.append(line[index])
        index += 1
    return [*result, "".join(current).strip()]


def widths(rows: list[list[str]]) -> list[int]:
    """The width of each column; short rows are fine."""
    return [max(map(len, column)) for column in zip_longest(*rows, fillvalue="")]


def looks_numeric(text: str) -> bool:
    digits = text[1:] if text[:1] in ("-", "+") else text
    return digits not in ("", ".") and digits.count(".") <= 1 and all(char in "0123456789." for char in digits)


def render(rows: list[list[str]], gap: int = 2) -> str:
    """Numbers go to the right, everything else to the left; no spaces at the end of a line."""
    if gap < 0:
        raise ValueError(f"gap must not be negative, got {gap}")
    sizes = widths(rows)
    return "\n".join(
        (" " * gap).join(cell.rjust(size) if looks_numeric(cell) else cell.ljust(size)
                         for cell, size in zip(row, sizes)).rstrip(" ")
        for row in rows)


def transpose(rows: list[list[str]], fill: str = "") -> list[list[str]]:
    return [list(column) for column in zip_longest(*rows, fillvalue=fill)]
