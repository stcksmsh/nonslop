"""Ranges of whole numbers, such as the pages of a print job: 1-3,7,10-12."""


def parse(text):
    pages = set()
    for part in filter(None, map(str.strip, text.split(","))):
        cut = part.find("-", 1)
        low = int(part if cut < 0 else part[:cut])
        high = low if cut < 0 else int(part[cut + 1:])
        if low > high:
            raise ValueError("range runs backwards: %s" % part)
        if high - low > 10000:
            raise ValueError("range too long")
        pages.update(range(low, high + 1))
    return sorted(pages)


def show(pages):
    runs = []
    for page in sorted(set(pages)):
        if runs and page == runs[-1][1] + 1:
            runs[-1][1] = page
        else:
            runs.append([page, page])
    return ",".join(str(low) if low == high else f"{low}-{high}" for low, high in runs)


def merge(spans):
    """Joins spans that touch or overlap."""
    result = []
    for span in sorted(spans):
        low, high = (span[1], span[0]) if span[0] > span[1] else (span[0], span[1])
        if result and low <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], high))
        else:
            result.append((low, high))
    return result


def covers(spans, number):
    return any(span[0] <= number and number < span[1] for span in spans)


def clamp(value, low, high):
    if low > high:
        raise ValueError("low is above high")
    if value < low:
        return low
    return high if value > high else value
