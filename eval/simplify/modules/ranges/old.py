"""Ranges of whole numbers, such as the pages of a print job: 1-3,7,10-12."""


def parse(text):
    pages = []
    for part in text.split(","):
        part = part.strip()
        if part == "":
            continue
        if "-" in part[1:]:
            cut = part.index("-", 1)
            low = int(part[:cut])
            high = int(part[cut + 1:])
            if low > high:
                raise ValueError("range runs backwards: %s" % part)
            if high - low > 10000:
                raise ValueError("range too long")
            number = low
            while number <= high:
                if number not in pages:
                    pages.append(number)
                number = number + 1
        else:
            number = int(part)
            if number not in pages:
                pages.append(number)
    pages.sort()
    return pages


def show(pages):
    parts = []
    start = None
    before = None
    for page in sorted(set(pages)):
        if start is None:
            start = page
        elif page != before + 1:
            if start == before:
                parts.append(str(start))
            else:
                parts.append(str(start) + "-" + str(before))
            start = page
        before = page
    if start is not None:
        if start == before:
            parts.append(str(start))
        else:
            parts.append(str(start) + "-" + str(before))
    return ",".join(parts)


def merge(spans):
    """Joins spans that touch or overlap."""
    result = []
    for span in sorted(spans):
        low = span[0]
        high = span[1]
        if low > high:
            low, high = high, low
        if len(result) > 0 and low <= result[-1][1]:
            if high > result[-1][1]:
                result[-1] = (result[-1][0], high)
        else:
            result.append((low, high))
    return result


def covers(spans, number):
    for span in spans:
        if span[0] <= number and number < span[1]:
            return True
    return False


def clamp(value, low, high):
    if low > high:
        raise ValueError("low is above high")
    if value < low:
        return low
    if value > high:
        return high
    return value
