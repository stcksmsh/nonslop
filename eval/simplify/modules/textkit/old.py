"""Small jobs on text."""
import re


def slugify(title, limit=40):
    text = title.strip().lower()
    out = ""
    previous_dash = False
    for char in text:
        if char.isalnum():
            out = out + char
            previous_dash = False
        else:
            if not previous_dash and out != "":
                out = out + "-"
                previous_dash = True
    if len(out) > limit:
        out = out[:limit]
        if "-" in out:
            out = out[:out.rindex("-")]
    while out.endswith("-"):
        out = out[:-1]
    if out == "":
        return "untitled"
    return out


def natural_key(text):
    parts = []
    digits = ""
    letters = ""
    for char in text:
        if char in "0123456789":
            if letters != "":
                parts.append((1, 0, letters.lower()))
                letters = ""
            digits = digits + char
        else:
            if digits != "":
                parts.append((0, int(digits), ""))
                digits = ""
            letters = letters + char
    if letters != "":
        parts.append((1, 0, letters.lower()))
    if digits != "":
        parts.append((0, int(digits), ""))
    return parts


def human_size(count):
    if count < 0:
        return "-" + human_size(-count)
    if count < 1024:
        return "%d B" % count
    if count < 1024 * 1024:
        return "%.1f KB" % (count / 1024)
    if count < 1024 * 1024 * 1024:
        return "%.1f MB" % (count / (1024 * 1024))
    return "%.1f GB" % (count / (1024 * 1024 * 1024))


def parse_duration(text):
    match = re.fullmatch(r"\s*(?:(\d+)h)?\s*(?:(\d+)m)?\s*(?:(\d+)s)?\s*", text)
    if match is None:
        raise ValueError("not a duration: %r" % text)
    if match.group(1) is None and match.group(2) is None and match.group(3) is None:
        raise ValueError("empty duration")
    seconds = 0
    if match.group(1) is not None:
        seconds = seconds + int(match.group(1)) * 3600
    if match.group(2) is not None:
        seconds = seconds + int(match.group(2)) * 60
    if match.group(3) is not None:
        seconds = seconds + int(match.group(3))
    return seconds


def mask(secret, visible=4):
    if secret is None:
        return ""
    if len(secret) <= visible:
        return "*" * len(secret)
    hidden = len(secret) - visible
    return "*" * hidden + secret[hidden:]


def is_palindrome(text):
    cleaned = []
    for char in text:
        if char.isalnum():
            cleaned.append(char.casefold())
    left = 0
    right = len(cleaned) - 1
    while left < right:
        if cleaned[left] != cleaned[right]:
            return False
        left = left + 1
        right = right - 1
    return True


def quote(arg):
    if arg == "":
        return '""'
    needs = False
    for char in arg:
        if char in ' "\\':
            needs = True
    if not needs:
        return arg
    out = '"'
    for char in arg:
        if char == '"' or char == "\\":
            out = out + "\\"
        out = out + char
    return out + '"'
