"""Compare recorded output with new output, and mask what differs from run to run.

Recorded text may hold marks such as `<<time>>` or `<<any>>`: each stands for text that is not compared.
Output is brought into the same form first (see `marked`), so a literal `<<` in it is written `<<lt>>`.
Standard library only and no import from the rest of nonslop: this file is also copied into the sandbox.
"""
import difflib
import fnmatch
import json
import re
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

DAYS = "Mon|Tue|Wed|Thu|Fri|Sat|Sun"
MONTHS = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
CLOCK = r"\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?"
TIME = (rf"(?:(?:{DAYS}),? \d{{1,2}} (?:{MONTHS}) \d{{4}} {CLOCK}(?: (?:GMT|UTC|[+-]\d{{4}}))?"
        rf"|(?:{DAYS}) (?:{MONTHS}) +\d{{1,2}} {CLOCK}(?: [A-Z]{{3,4}})? \d{{4}}"
        rf"|\b(?:(?:{MONTHS})[a-z]* \d{{1,2}},? \d{{4}}|\d{{1,2}} (?:{MONTHS})[a-z]* \d{{4}}|\d{{2}}/\d{{2}}/\d{{4}})\b"
        rf"|(?<!\d)\d{{4}}[-/]\d{{2}}[-/]\d{{2}}(?:[T ]{CLOCK}(?: ?(?:Z|UTC|[+-]\d{{2}}:?\d{{2}}))?)?(?![\d-])"
        rf"|(?<![\d:.]){CLOCK}(?![\d:]))")
EPOCH = r"(?<![\w.])1[5-9]\d{8}(?:\d{3})?(?:\.\d+)?(?![\w.])"
UUID = r"(?:[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12})"
NUMBER = r"\d+(?:\.\d+)?(?:e[+-]?\d+)?"
HEX = r"(?:0x[0-9a-fA-F]+|[0-9a-f]{6,}|[0-9A-F]{6,})"
# What each mark matches. A mark not listed here stands only for itself.
WILD = {"any": r"[^\n]*?", "lines": r"[\s\S]*?", "time": f"(?:{TIME}|{EPOCH})", "uuid": UUID, "num": f"-?{NUMBER}",
        "hex": HEX, "any file": r"[\s\S]*"}
MARK = re.compile(r"<<(?:any file|any|lines|time|uuid|num|hex|dir|home|tmp|port|secret|lt|sha256 [0-9a-f]{64})>>")
TOKEN = re.compile(rf"{MARK.pattern}|{TIME}|{UUID}|0x[0-9a-fA-F]+|\d+\.\d+|\w+|\s+|.", re.DOTALL)
NOW = re.compile(rf"{TIME}|{EPOCH}")
TOOK = re.compile(r"(?i)(\b(?:in|took|elapsed|duration|time)\b[:=]?\s*)\d+\.\d+(?=\s*(?:ms|s|sec|secs|seconds)\b)")
# What tokens of well-known services and private keys look like.
SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    r"|\b(?:sk|pk|rk)[-_][\w-]{16,}|\bgh[pousr]_\w{20,}|\bgithub_pat_\w{20,}|\bglpat-[\w-]{16,}|\bxox[abeprs]-[\w-]{10,}"
    r"|\bA(?:KIA|SIA)[0-9A-Z]{16}\b|\bAIza[\w-]{30,}|\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*")
KINDS = (("time", re.compile(WILD["time"])), ("uuid", re.compile(UUID)), ("num", re.compile(NUMBER)),
         ("hex", re.compile(HEX)))
FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%a %b %d %H:%M:%S %Y", "%a %b %d %H:%M:%S %Z %Y", "%Y-%m-%d %H:%M:%S",
           "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M", "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y",
           "%d %b %Y", "%d %B %Y", "%m/%d/%Y", "%d/%m/%Y")


def read_time(text: str) -> datetime | None:
    """The moment `text` names, in UTC when it says no zone."""
    if re.fullmatch(EPOCH, text):
        number = float(text)
        return datetime.fromtimestamp(number / 1000 if number > 1e11 else number, UTC)
    found = None
    try:
        found = datetime.fromisoformat(text.replace(",", ".").replace(" UTC", "+00:00"))
    except ValueError:
        for form in FORMATS:
            try:
                found = datetime.strptime(" ".join(text.split()), form)
                break
            except ValueError:
                continue
    if found is None:
        try:
            found = parsedate_to_datetime(text)
        except (ValueError, TypeError, IndexError):
            return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def visible(line: str) -> str:
    """A line for a terminal: what one would act on is written out, so nothing in it can hide or change the rest."""
    return "".join(char if char.isprintable() or char == "\t" else char.encode("unicode_escape").decode("ascii")
                   for char in line)


def is_now(text: str, now: datetime) -> bool:
    if re.fullmatch(CLOCK, text):
        hour, minute = int(text[:2]), int(text[3:5])
        gap = abs(hour * 60 + minute - now.hour * 60 - now.minute)
        return min(gap, 1440 - gap) <= 5
    found = read_time(text)
    return found is not None and abs(found - now) <= timedelta(days=2)


def without_tokens(text: str, given: str = "") -> str:
    """`text` with a mark for each token in it, but for one that the check itself hands to the program."""
    return SECRET.sub(lambda match: match[0] if match[0] in given else "<<secret>>", text)


def marked(text: str, places: dict[str, str], given: str, now: datetime) -> str:
    """`text` as it is recorded: paths and the port of this run, the current time and durations become marks.
    A time that stands in `given`, what the check hands the program, is the program's answer and stays."""
    text = text.replace("<<", "<<lt>>")
    for place, name in places.items():
        text = text.replace(place, f"<<{name}>>")
    text = without_tokens(text, given)

    def hide(match: re.Match) -> str:
        return "<<time>>" if match[0] not in given and is_now(match[0], now) else match[0]

    return TOOK.sub(lambda m: m[0] if m[0] in given else f"{m[1]}<<num>>", NOW.sub(hide, text))


def pattern(expected: str) -> re.Pattern:
    parts, at = [], 0
    for mark in MARK.finditer(expected):
        parts.append(re.escape(expected[at:mark.start()]))
        wild = WILD.get(mark[0][2:-2])
        parts.append(f"(?:{wild}|{re.escape(mark[0])})" if wild else re.escape(mark[0]))
        at = mark.end()
    return re.compile("".join([*parts, re.escape(expected[at:])]))


def line_matches(expected: str, actual: str) -> bool:
    return expected == actual or "<<" in expected and pattern(expected).fullmatch(actual) is not None


def matches(expected: str, actual: str, any_order: bool = False) -> bool:
    if expected == actual:
        return True
    if "<<lines>>" in expected or "<<any file>>" in expected:
        return pattern(expected).fullmatch(actual) is not None
    want, got = expected.split("\n"), actual.split("\n")
    if len(want) != len(got):
        return False
    if not any_order:
        return all(map(line_matches, want, got))
    for line in sorted(want, key=lambda text: "<<" in text):  # exact lines first, so a mask cannot take their match
        found = next((other for other in got if line_matches(line, other)), None)
        if found is None:
            return False
        got.remove(found)
    return True


def tokens(line: str) -> list[str]:
    return TOKEN.findall(line)


def shape(line: str) -> str:
    """The line with every value that commonly changes from run to run replaced by its kind."""
    return "".join(next((f"<{name}>" for name, kind in KINDS if kind.fullmatch(token)), token) for token in tokens(line))


def mark_for(values: tuple[str, ...]) -> str:
    return next((f"<<{name}>>" for name, kind in KINDS if all(kind.fullmatch(value) for value in values)), "<<any>>")


def common(lists: list[list[str]]) -> tuple[int, int]:
    """How many items all lists share at the start, and then at the end."""
    shortest = min(map(len, lists))
    start = next((i for i in range(shortest) if len({items[i] for items in lists}) > 1), shortest)
    left = shortest - start
    end = next((i for i in range(left) if len({items[-1 - i] for items in lists}) > 1), left)
    return start, end


def merge_line(versions: tuple[str, ...]) -> str:
    if len(set(versions)) == 1:
        return versions[0]
    split = [tokens(version) for version in versions]
    if len({len(items) for items in split}) == 1:
        line = "".join(same[0] if len(set(same)) == 1 else mark_for(same) for same in zip(*split, strict=True))
    else:
        start, end = common(split)
        line = "".join([*split[0][:start], "<<any>>", *split[0][len(split[0]) - end:]])
    return re.sub(r"(?:<<any>>){2,}", "<<any>>", line)


def merge(runs: list[str]) -> tuple[str, bool]:
    """One text that every run matches, with marks where they differ, and whether only the order of lines differs."""
    if len(set(runs)) == 1:
        return runs[0], False
    lines = [run.split("\n") for run in runs]
    if len({len(items) for items in lines}) > 1:
        start, end = common(lines)
        first = lines[0]
        return "\n".join([*first[:start], "<<lines>>", *first[len(first) - end:]]), False
    shapes = [[shape(line) for line in items] for items in lines]
    if any(other != shapes[0] for other in shapes) and all(sorted(other) == sorted(shapes[0]) for other in shapes):
        columns = [sorted(items, key=lambda line: (shape(line), line)) for items in lines]
        merged = [merge_line(same) for same in zip(*columns, strict=True)]
        # keep the order of the first run, which is the easier one to read
        places = sorted(range(len(merged)), key=lambda i: (shapes[0][i], lines[0][i]))
        ordered = [""] * len(merged)
        for place, line in zip(places, merged, strict=True):
            ordered[place] = line
        return "\n".join(ordered), True
    return "\n".join(merge_line(same) for same in zip(*lines, strict=True)), False


def only_clock_moved(expected: str, actual: str, days: int) -> bool:
    """Whether every difference is a date moved by exactly the days since the recording: "due in a week"."""
    want, got = tokens(expected), tokens(actual)
    if days <= 0 or len(want) != len(got):
        return False
    pairs = [(old, new) for old, new in zip(want, got, strict=True) if not line_matches(old, new)]
    for old, new in pairs:
        before, after = read_time(old), read_time(new)
        if before is None or after is None or abs(after - before - timedelta(days=days)) > timedelta(days=1):
            return False
    return bool(pairs)


def difference(expected: str, actual: str, room: int = 12) -> list[str]:
    """The lines that differ, `- ` recorded and `+ ` now, at most `room` of them."""
    if expected.endswith("\n") and actual.endswith("\n") or not (expected and actual):
        expected, actual = expected.removesuffix("\n"), actual.removesuffix("\n")
    want = expected.split("\n") if expected else []
    masked = [line for line in want if "<<" in line]
    got = [next((mask for mask in masked if line_matches(mask, line)), line) for line in actual.split("\n") if actual]
    out = [line for line in difflib.ndiff(want, got) if line[:2] in ("- ", "+ ")]
    if not out:
        return ["  the same lines in another order"]
    return out if len(out) <= room else [*out[:room], f"  ... {len(out) - room} more lines differ"]


def changed_words(lines: list[str]) -> frozenset[tuple[str, str]]:
    """What was replaced by what, digits aside, so that one change seen in many checks is recognised as one."""
    found = set()
    old = [line[2:] for line in lines if line.startswith("- ")]
    new = [line[2:] for line in lines if line.startswith("+ ")]
    for i in range(max(len(old), len(new))):
        a, b = (tokens(side[i]) if i < len(side) else [] for side in (old, new))
        for kind, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if kind != "equal":
                found.add((re.sub(r"\d+", "0", "".join(a[i1:i2])), re.sub(r"\d+", "0", "".join(b[j1:j2]))))
    return frozenset(found)


def plain_errors(text: str) -> str:
    """Error output without what changes with every added option or moved line: usage text and stack traces."""
    kept, skipping = [], False
    for line in text.split("\n"):
        if re.match(r"(?i)usage:", line) or line.startswith("Traceback (most recent call last)"):
            skipping = True
            continue
        if skipping and (line.startswith((" ", "\t")) or not line):
            continue
        skipping = False
        if not re.match(r"\s+at \S.*[:(]\d+", line):
            kept.append(re.sub(r"\(choose from .*\)", "(choose from <<any>>)", line))
    return "\n".join(kept)


CRASH = re.compile(r"^Traceback \(most recent call last\)|^panic: |^thread '.*' (?:\(\d+\) )?panicked at |^Exception in thread "
                   r"|^Segmentation fault|^Node\.js v\d", re.MULTILINE)


def pretty_json(text: str) -> str | None:
    """JSON in one fixed layout with sorted keys, None when `text` is not a JSON object or list."""
    try:
        value = json.loads(text)
        return json.dumps(value, indent=1, sort_keys=True, ensure_ascii=False) if isinstance(
            value, (dict, list)) else None
    except (ValueError, RecursionError):  # the second for a text that nests very deep
        return None


def only_added(recorded: str, now: str) -> bool:
    """Whether a JSON file holds all it held and more fields: a program that stores one more thing about each entry
    breaks nothing by it."""
    def read(text: str) -> object:
        return json.loads(re.sub(r"([:\[,]\s*)(<<[a-z ]+>>)(?=\s*[,\]}])", r'\1"\2"', text))  # a mark for a number

    def holds(new: object, old: object) -> bool:
        if isinstance(old, dict) and isinstance(new, dict):
            return all(name in new and holds(new[name], part) for name, part in old.items())
        if isinstance(old, list) and isinstance(new, list):
            return len(old) == len(new) and all(map(holds, new, old))
        if isinstance(old, str) and "<<" in old:
            return matches(old, str(new))
        return type(old) is type(new) and old == new

    try:
        return holds(read(now), read(recorded))
    except ValueError:
        return False


def loosely(shown: str, *streams: str) -> bool:
    """Whether a program's output is what a request shows: spaces at line ends and blank lines around it aside,
    from either stream or both. A line `...`, or `...` at the end of one, stands for anything."""
    def tidy(text: str) -> str:
        return "\n".join(line.rstrip() for line in text.split("\n")).strip("\n")

    def wild(line: str) -> str:
        if line.strip() == "...":
            return r"(?:[^\n]*(?:\n|\Z))*?"
        body = re.escape(line[:-3]) + r"[^\n]*" if line.endswith("...") else re.escape(line)
        return body + r"(?:\n|\Z)"

    want = "".join(map(wild, tidy(shown).split("\n")))
    return any(re.fullmatch(want, tidy(text)) for text in streams)


def _shown_differs(step: dict, seen: dict) -> list[str]:
    """What a step's `shown`, the output a request states, finds wrong with `seen`."""
    shown = step["shown"]
    found: list[str] = []
    if (part := shown.get("contains")) is not None and not any(part in seen.get(name, "") for name in ("out", "err", "reply")):
        said = "\n".join(seen[name] for name in ("out", "err", "reply") if seen.get(name))
        found += [f"- contains {part!r}", *(f"+ {line}" for line in said.split("\n")[:12])]
    if "reply" in seen:
        if "status" in shown and shown["status"] != seen["status"]:
            found += [f"- status {shown['status']}", f"+ status {seen['status']}"]
        want = shown.get("reply")
        if want is not None and not loosely(pretty_json(want) or want, seen["reply"]):
            found += difference(pretty_json(want) or want, seen["reply"])
        return found
    if "raises" in shown:
        want, got = shown["raises"], seen.get("raises", "")
        return found + ([] if loosely(want, got) else [f"- raises {want}", f"+ {'raises ' + got if got else 'raises nothing'}"])
    if "exit" in shown and shown["exit"] != seen["exit"]:
        found += [f"- exit code {shown['exit']}", f"+ exit code {seen['exit']}"]
    if "out" not in shown:
        return found
    out, err = seen["out"], seen.get("err", "")
    streams = (out, err, out + err, err + out)
    if seen.get("raises"):
        streams = seen["raises"], out + seen["raises"]
    if not loosely(shown["out"], *streams):
        got = next((text for text in streams if text), "")
        found += difference(shown["out"].rstrip("\n"), got.rstrip("\n"))
    return found


def _field(expected: str, actual: str, any_order: bool, days: int) -> list[str]:
    if matches(expected, actual, any_order) or only_clock_moved(expected, actual, days):
        return []
    inner = re.fullmatch(r"<<any file>>([\s\S]*)<<any file>>", expected)
    if inner:  # recorded with --contains
        return [f"- (contains) {line}" for line in inner[1].split("\n")] + [f"+ {line}" for line in actual.split("\n")[:12]]
    return difference(expected, actual)


FIELDS = (("out", "output"), ("err", "error output"), ("type", "content type"), ("location", "location"),
          ("reply", "reply"), ("raises", "raises"))


def judge(check: dict, seen: dict, days: int = 0, ignore: tuple[str, ...] = ()) -> list[dict]:
    """The differences between a check and one replay, each `{"where": ..., "lines": [...]}`. A check whose steps
    hold `shown` has not passed yet, so only what the request states is compared."""
    found = []

    def differs(where: str, lines: list[str]) -> None:
        if lines:
            found.append({"where": where, "lines": lines})

    steps = check["step"]
    for number, (step, now) in enumerate(zip(steps, seen["steps"], strict=True), 1):
        at = f"step {number} " if len(steps) > 1 else ""
        unforeseen = now.get("raises") and not step.get("raises") and not step.get("shown", {}).get("raises")
        if now.get("crash"):  # what is missing after it says nothing more
            said = now.get("err") or now.get("raises") or now.get("reply") or now.get("out", "")
            differs(f"{at}crashes", ["+ " + said.strip().split("\n")[-1]])
            return found
        if unforeseen and re.match("from |import ", step["python"]):
            differs(f"{at}raises", ["+ " + now["raises"]])
            return found
        if step.get("quiet"):
            continue
        for code in ("exit", "status"):
            if code in step and step[code] != now[code]:
                differs(f"{at}{'exit code' if code == 'exit' else code}", [f"- {step[code]}", f"+ {now[code]}"])
        if "shown" in step:
            differs(f"{at}output", _shown_differs(step, now))
            if found and unforeseen:
                return found
        elif not step.get("exit_only"):
            for key, name in FIELDS:
                if key in step or now.get(key) and not is_open(step):
                    differs(at + name, _field(step.get(key, ""), now.get(key, ""), step.get("order") == "any", days))
    if any("shown" in step or is_open(step) for step in steps):
        for name, text in check.get("shown_files", {}).items():
            got = seen["files"].get(name, seen["wrote"].get(name, "(no such file)"))
            if not loosely(text, got):
                differs(f"file {name}", difference(text.rstrip("\n"), got.rstrip("\n")))
        return prepared(steps, seen["steps"], found)
    wrote, written = dict(check.get("wrote", {})), dict(seen["wrote"])
    for mask in [name for name in wrote if "<<" in name and name not in written]:
        name = next((name for name in written if name not in wrote and line_matches(mask, name)), None)
        if name is not None:
            written[mask] = written.pop(name)
    for name in sorted({*wrote, *written}):
        if any(fnmatch.fnmatch(name, glob) for glob in ignore):
            continue
        if name not in written:
            differs(f"file {name}", ["- written", "+ not written"])
        elif name not in wrote:
            differs(f"file {name}", ["- not written", "+ written"])
        elif name in check.get("exact", ()) or not only_added(wrote[name], written[name]):
            differs(f"file {name}", _field(wrote[name], written[name], False, days))
    return prepared(steps, seen["steps"], found)


def prepared(steps: list[dict], seen: list[dict], found: list[dict]) -> list[dict]:
    """The differences, after what went wrong in a step that only prepares: it is no difference by itself, but it
    explains the ones that follow."""
    before = []
    for number, (step, now) in enumerate(zip(steps, seen, strict=True), 1):
        if found and step.get("quiet") and now.get("exit", 0) != step.get("exit", 0):
            said = (now.get("err") or now.get("out", "")).strip().split("\n")[-1]
            before.append({"where": f"step {number} (only prepares)",
                           "lines": [f"- exit code {step.get('exit', 0)}", f"+ exit code {now['exit']}: {said}"]})
    return before + found


def is_open(step: dict) -> bool:
    """Whether nothing was recorded for the step yet: a request names the command and states no output."""
    return not step.get("quiet") and not {"exit", "status", "out", "raises", "shown"} & step.keys()


def settle(steps: list[dict], runs: list[dict]) -> tuple[list[dict], dict[str, str], str]:
    """The steps with what every run gave, the files written, and why this cannot be recorded ("" when it can)."""
    settled = []
    for i, step in enumerate(steps):
        now = {key: value for key, value in step.items() if key in ("run", "request", "headers", "body", "python",
                                                                    "stdin", "exit_only", "quiet")}
        seen = [run["steps"][i] for run in runs]
        for code in ("exit", "status"):
            values = {one[code] for one in seen if code in one}
            if len(values) > 1 and not step.get("quiet"):
                return [], {}, f"its {code} changes from run to run: {', '.join(map(str, sorted(values, key=str)))}"
            if values and (not step.get("quiet") or code == "exit" and values != {0} and len(values) == 1):
                now[code] = values.pop()
        if not (step.get("quiet") or step.get("exit_only")):
            for key, _ in FIELDS:
                texts = [one.get(key, "") for one in seen]
                text, any_order = merge(texts)
                if text or key == "out" and "exit" not in now and "status" not in now:
                    now[key] = text
                if any_order:
                    now["order"] = "any"
        settled.append(now)
    return settled, _settle_files([run["wrote"] for run in runs]), ""


def _settle_files(runs: list[dict[str, str]]) -> dict[str, str]:
    def content(texts: list[str]) -> str:
        text, any_order = merge(texts)
        unclear = any_order or len(set(texts)) > 1 and any(one.startswith("<<sha256 ") for one in texts)
        return "<<any file>>" if unclear else text

    always = set(runs[0]).intersection(*runs)
    wrote = {name: content([run[name] for run in runs]) for name in sorted(always)}
    # a file whose name changes with every run, as in tasks/<id>.json
    others = [sorted((name for name in run if name not in always), key=shape) for run in runs]
    if others[0] and len({tuple(map(shape, names)) for names in others}) == 1:
        for names in zip(*others, strict=True):
            wrote[merge_line(names)] = content([run[name] for run, name in zip(runs, names, strict=True)])
    return wrote
