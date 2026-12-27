"""Plain text tables."""


def cells(line: str, mark: str = "|") -> list[str]:
    """Splits a table line; a mark after a backslash belongs to the cell."""
    result = []
    current = ""
    index = 0
    while index < len(line):
        char = line[index]
        if char == "\\" and index + 1 < len(line) and line[index + 1] == mark:
            current = current + mark
            index = index + 2
            continue
        if char == mark:
            result.append(current.strip())
            current = ""
        else:
            current = current + char
        index = index + 1
    result.append(current.strip())
    return result


def widths(rows: list[list[str]]) -> list[int]:
    """The width of each column; short rows are fine."""
    result = []
    for row in rows:
        for number in range(len(row)):
            if number >= len(result):
                result.append(0)
            if len(row[number]) > result[number]:
                result[number] = len(row[number])
    return result


def looks_numeric(text: str) -> bool:
    if text == "":
        return False
    if text[0] == "-" or text[0] == "+":
        text = text[1:]
    if text == "":
        return False
    dots = 0
    for char in text:
        if char == ".":
            dots = dots + 1
        elif char not in "0123456789":
            return False
    if dots > 1:
        return False
    if text == ".":
        return False
    return True


def render(rows: list[list[str]], gap: int = 2) -> str:
    """Numbers go to the right, everything else to the left; no spaces at the end of a line."""
    if gap < 0:
        raise ValueError("gap must not be negative, got " + str(gap))
    sizes = widths(rows)
    lines = []
    for row in rows:
        parts = []
        for number in range(len(row)):
            cell = row[number]
            if looks_numeric(cell):
                parts.append(" " * (sizes[number] - len(cell)) + cell)
            else:
                parts.append(cell + " " * (sizes[number] - len(cell)))
        line = ""
        for number in range(len(parts)):
            if number > 0:
                line = line + " " * gap
            line = line + parts[number]
        while line.endswith(" "):
            line = line[:-1]
        lines.append(line)
    return "\n".join(lines)


def transpose(rows: list[list[str]], fill: str = "") -> list[list[str]]:
    longest = 0
    for row in rows:
        if len(row) > longest:
            longest = len(row)
    result = []
    for number in range(longest):
        column = []
        for row in rows:
            if number < len(row):
                column.append(row[number])
            else:
                column.append(fill)
        result.append(column)
    return result
