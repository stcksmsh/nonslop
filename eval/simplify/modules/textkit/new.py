"""Small jobs on text."""
import re

UNITS = ((1024 ** 3, "GB"), (1024 ** 2, "MB"), (1024, "KB"))


def slugify(title, limit=40):
    out = ""
    for char in title.strip().lower():
        if char.isalnum():
            out += char
        elif out and not out.endswith("-"):
            out += "-"
    if len(out) > limit:
        out = out[:limit]
        if "-" in out:
            out = out[:out.rindex("-")]
    return out.rstrip("-") or "untitled"


def natural_key(text):
    return [(0, int(part), "") if part[0] in "0123456789" else (1, 0, part.lower())
            for part in re.findall(r"[0-9]+|[^0-9]+", text)]


def human_size(count):
    if count < 0:
        return "-" + human_size(-count)
    for size, unit in UNITS:
        if count >= size:
            return "%.1f %s" % (count / size, unit)
    return "%d B" % count


def parse_duration(text):
    match = re.fullmatch(r"\s*(?:(\d+)h)?\s*(?:(\d+)m)?\s*(?:(\d+)s)?\s*", text)
    if match is None:
        raise ValueError("not a duration: %r" % text)
    if match.groups() == (None, None, None):
        raise ValueError("empty duration")
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def mask(secret, visible=4):
    if secret is None:
        return ""
    if len(secret) <= visible:
        return "*" * len(secret)
    hidden = len(secret) - visible
    return "*" * hidden + secret[hidden:]


def is_palindrome(text):
    cleaned = [char.casefold() for char in text if char.isalnum()]
    return cleaned == cleaned[::-1]


def quote(arg):
    if arg and not set(arg) & set(' "\\'):
        return arg
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'
