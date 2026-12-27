"""Compares two versions of a command line program in any language: same arguments, input and files, and then the same
output, errors, exit code and files left behind. Nothing inside the program is seen, so inputs are kept when they lead
to an outcome of a new shape."""
import concurrent.futures
import dataclasses
import os
import random
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

from . import mutants

FINISH = 10.0  # seconds one run may take
GROWN = 3000  # lines, for the speed check
ENOUGH = 0.05  # seconds; below this a slowdown is start-up noise
MOST_UNSTABLE = 0.2
MOST_DIFFERENCES = 10
LEAST_PLANTED = 15
REPLAYED = 150  # cases a planted fault gets to show itself
SWAPS = {"==": "!=", "!=": "==", "<=": "<", ">=": ">", "&&": "||", "||": "&&", "true": "false", "false": "true",
         "-eq": "-ne", "-ne": "-eq", "-lt": "-le", "-le": "-lt", "-gt": "-ge", "-ge": "-gt", "-z": "-n", "-n": "-z",
         " < ": " <= ", " > ": " >= ", " + ": " - ", " - ": " + "}
SIGNS = re.compile("|".join(rf"(?<![\w-]){re.escape(sign)}(?![\w-])" if sign[-1].isalpha() else re.escape(sign)
                            for sign in SWAPS))
QUOTED = re.compile(r"""(?:"[^"\n]+"|'[^'\n]+')""")
FILE_NAMES = ("a.txt", "b.txt", "data.json", "data.csv")
PLAIN = ("", "a", "b", "abc", "A b", "0", "1", "2", "3", "7", "10", "-1", "1.5", "100", "x=1", "a,b", "a:b", "é", "-", "--",
         "missing.txt", ".", "true", "null", "2024-02-29")
SNIPPETS = ("", "\n", "a\n", "a", "b a\nc\n", "1\n2\n3\n", "3 1 2\n", "a,b\n1,2\n", 'a,"b,c"\n1,2\n', "x=1\ny = 2\n",
            '{"a": 1, "b": [1, 2]}', "[1, 2, 3]\n", "{", "# note\n\nx\n", "  a  \n\tb\n", "a\r\nb\r\n", "é\nß\n", "a\na\nb\n",
            "10\n9\n-1\n0.5\n")


@dataclasses.dataclass(frozen=True)
class Case:
    args: tuple[str, ...] = ()
    stdin: str = ""
    files: tuple[tuple[str, str], ...] = ()

    def pieces(self) -> int:
        return len(self.args) * 20 + sum(map(len, self.args)) + len(self.stdin) + sum(len(text) + 20 for _, text in self.files)


@dataclasses.dataclass
class Seen:
    parts: dict[str, str]
    seconds: float

    @property
    def late(self) -> bool:
        return self.parts["exit code"] == "not finished"

    def shape(self) -> tuple:
        """The outcome without its details, to tell whether an input led somewhere new."""
        def outline(text: str) -> str:
            lines = [re.sub(r"\w+", lambda m: "9" if m[0].isdigit() else m[0] if len(m[0]) > 3 else "w", line)
                     for line in text.splitlines()[:6]]
            return "\n".join(lines) + ("+" if text.count("\n") > 6 else "")
        return tuple(outline(text) for text in self.parts.values())


def without_trace(text: str) -> str:
    """Leaves out where in the code an error came from: the lines differ between any two versions."""
    text = re.sub(r"Traceback \(most recent call last\):\n(?:[ \t].*\n)+", "Traceback\n", text)
    text = re.sub(r"(?m)^\S*\.[mc]?[jt]s:\d+\n(?:.*\n){1,4}?\n", "", text)
    return re.sub(r"(?m)^\s+at .*\n", "", text)


def text_faults(source: str, most: int, seed: int) -> list[tuple[dict, str]]:
    """Small changes to a program in a language this tool cannot read. Some break it altogether; those do not count."""
    lines, found = source.splitlines(keepends=True), []
    for number, line in enumerate(lines):
        words = line.strip()
        if not re.search(r"\w", words) or words.startswith(("#", "//", "--", "/*", "*")):
            continue
        changed = [("line left out", words, "nothing", "\n")]
        changed += [("condition or operator", match[0], SWAPS[match[0]],
                     line[:match.start()] + SWAPS[match[0]] + line[match.end():]) for match in SIGNS.finditer(line)]
        changed += [("number", match[0], str(int(match[0]) + 1), line[:match.start()] + str(int(match[0]) + 1) +
                     line[match.end():]) for match in re.finditer(r"(?<![\w.$])[0-9]{1,9}(?![\w.])", line)]
        changed += [("text", match[0], match[0][0] + "x" + match[0][1:], line[:match.start() + 1] + "x" +
                     line[match.start() + 1:]) for match in QUOTED.finditer(line)]
        found += [({"line": number + 1, "in": "program", "kind": kind, "before": f"{before}   in   {words[:80]}",
                    "after": after}, "".join([*lines[:number], text, *lines[number + 1:]]))
                  for kind, before, after, text in changed]
    random.Random(seed).shuffle(found)
    return found[:most]


class Program:
    """One version: `tree` holds the files, `path` is the program in it."""

    def __init__(self, tree: Path, path: str, command: list[str], area: Path) -> None:
        self.tree, self.program, self.area = tree, tree / path, area
        self.command = [part.replace("{program}", str(self.program)) for part in command]

    def run(self, case: Case, hashes: str = "0") -> Seen:
        folder = Path(tempfile.mkdtemp(prefix="run-", dir=self.area))
        try:
            for name, text in case.files:
                (folder / name).write_text(text, encoding="utf-8", newline="")
            environment = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(folder), "TMPDIR": str(folder),
                           "LC_ALL": "C.UTF-8", "TZ": "UTC", "COLUMNS": "80", "PYTHONHASHSEED": hashes,
                           "PYTHONDONTWRITEBYTECODE": "1"}
            if os.environ.get("PYTHONPATH"):
                environment["PYTHONPATH"] = os.path.abspath(os.environ["PYTHONPATH"])
            started = time.monotonic()
            try:
                done = subprocess.run([*self.command, *case.args], cwd=folder, env=environment, check=False,
                                      input=case.stdin.encode("utf-8"), capture_output=True, timeout=FINISH)
            except subprocess.TimeoutExpired:
                return Seen({"exit code": "not finished", "output": "", "errors": "", "files": ""}, FINISH)
            seconds = time.monotonic() - started
            left = {str(path.relative_to(folder)): self.clean(path.read_bytes(), folder)
                    for path in sorted(folder.rglob("*")) if path.is_file() and not path.is_symlink()}
            before = dict(case.files)
            changed = {name: text for name, text in left.items() if before.get(name) != text}
            gone = [name for name in before if name not in left]
            return Seen({"exit code": str(done.returncode), "output": self.clean(done.stdout, folder),
                         "errors": without_trace(self.clean(done.stderr, folder)),
                         "files": f"{changed or ''}{' removed: ' + ', '.join(gone) if gone else ''}"}, seconds)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def clean(self, raw: bytes, folder: Path) -> str:
        return raw.decode("utf-8", "backslashreplace").replace(str(folder), "<folder>").replace(str(self.tree), "<program>")


class Maker:
    """Makes cases out of the options and words that the program's own text and help mention."""

    def __init__(self, texts: list[str], seed: int) -> None:
        self.random = random.Random(seed)
        whole = "\n".join(texts)
        self.options = sorted(set(re.findall(r"(?<![\w-])--?[A-Za-z][\w-]*", whole)))[:80]
        quoted = re.findall(r"""(["'])([^"'\\\n]{1,20})\1""", whole)
        words = {text for _, text in quoted if not text.startswith("-")} | set(re.findall(r"\{([\w,-]+)\}", whole))
        self.words = sorted({part for word in words for part in word.split(",") if part})[:200]

    def word(self) -> str:
        pick = self.random.random()
        return self.random.choice(self.words) if self.words and pick < 0.35 else \
            self.random.choice(FILE_NAMES) if pick < 0.55 else self.random.choice(PLAIN)

    def argument(self) -> str:
        if self.options and self.random.random() < 0.5:
            option = self.random.choice(self.options)
            return f"{option}={self.word()}" if self.random.random() < 0.1 else option
        return self.word()

    def text(self) -> str:
        if self.random.random() < 0.6:
            return self.random.choice(SNIPPETS)
        joins = self.random.choice((" ", ",", "=", ": ", "\t"))
        return "".join(joins.join(self.word() for _ in range(self.random.randint(1, 4))) + "\n"
                       for _ in range(self.random.randint(1, 6)))

    def files(self) -> tuple[tuple[str, str], ...]:
        return tuple((name, self.text()) for name in FILE_NAMES)

    def fresh(self) -> Case:
        return Case(tuple(self.argument() for _ in range(self.random.choice((0, 1, 1, 2, 2, 3, 4)))), self.text(), self.files())

    def near(self, case: Case) -> Case:
        args, what = list(case.args), self.random.random()
        if what < 0.55:
            at = self.random.randint(0, len(args))
            action = self.random.choice(("add", "add", "change", "drop", "swap"))
            if action == "add" or not args:
                args.insert(at, self.argument())
            elif action == "swap":
                self.random.shuffle(args)
            else:
                args[min(at, len(args) - 1)] = self.argument()
                if action == "drop":
                    del args[min(at, len(args) - 1)]
            return dataclasses.replace(case, args=tuple(args))
        if what < 0.8:
            return dataclasses.replace(case, stdin=self.altered(case.stdin))
        return dataclasses.replace(case, files=tuple((name, self.altered(text)) for name, text in case.files))

    def altered(self, text: str) -> str:
        lines = text.splitlines(keepends=True)
        action = self.random.choice(("new", "drop", "double", "add", "join", "case", "case"))
        if action == "new" or not lines:
            return self.text()
        at = self.random.randrange(len(lines))
        if action == "drop":
            del lines[at]
        elif action == "double":
            lines.insert(at, lines[at])
        elif action == "add":
            lines.insert(at, self.word() + "\n")
        elif action == "case":  # the same line again, as some options see it
            lines.insert(at, lines[at].swapcase())
        else:
            lines[at] = lines[at].rstrip("\n")
        return "".join(lines)


def smaller(case: Case) -> Iterator[Case]:
    if case.files:
        yield dataclasses.replace(case, files=())
    if case.stdin:
        yield dataclasses.replace(case, stdin="")
    for index in range(len(case.args)):
        yield dataclasses.replace(case, args=case.args[:index] + case.args[index + 1:])
    for index in range(len(case.files)):
        yield dataclasses.replace(case, files=case.files[:index] + case.files[index + 1:])
    for shorter in shorter_texts(case.stdin):
        yield dataclasses.replace(case, stdin=shorter)
    for index, (name, text) in enumerate(case.files):
        for shorter in shorter_texts(text):
            yield dataclasses.replace(case, files=(*case.files[:index], (name, shorter), *case.files[index + 1:]))
    for index, arg in enumerate(case.args):
        for shorter in {arg[:-1], arg[1:]} - {arg, ""}:
            yield dataclasses.replace(case, args=(*case.args[:index], shorter, *case.args[index + 1:]))


def shorter_texts(text: str) -> Iterator[str]:
    lines = text.splitlines(keepends=True)
    if len(lines) > 1:
        yield "".join(lines[:len(lines) // 2])
        yield "".join(lines[len(lines) // 2:])
        for index in range(min(len(lines), 12)):
            yield "".join(lines[:index] + lines[index + 1:])
    elif len(text) > 1:
        yield text[:len(text) // 2]
        yield text[1:]


def shown(case: Case, command: list[str]) -> str:
    """The case as commands for a shell; `sh FILE PROGRAM` runs it."""
    lines = [f"printf %s {shlex.quote(text)} > {name}" for name, text in case.files]
    words = " ".join([*('"$1"' if part == "{program}" else shlex.quote(part) for part in command),
                      *map(shlex.quote, case.args)])
    return "\n".join([*lines, f"printf %s {shlex.quote(case.stdin)} | {words}" if case.stdin else f"{words} < /dev/null"])


class Comparison:
    def __init__(self, job: dict, area: Path) -> None:
        self.job, self.area, self.command = job, area, job["command"]
        self.started = time.monotonic()
        self.old = Program(Path(job["old"]["root"]).resolve(), job["old"]["path"], self.command, area)
        self.new = Program(Path(job["new"]["root"]).resolve(), job["new"]["path"], self.command, area)
        self.sources = [version.program.read_text(encoding="utf-8", errors="replace") if version.program.is_file() else ""
                        for version in (self.old, self.new)]
        self.pool = concurrent.futures.ThreadPoolExecutor(job["processes"])
        self.known: dict[Case, Seen] = {}  # stable outcomes of the old version, the ones of a new shape first
        self.corpus: list[Case] = []
        self.shapes: set[tuple] = set()
        self.unstable = self.late = self.runs = self.failed = 0
        self.found: dict[tuple, tuple[Case, str, Seen, Seen]] = {}

    def until(self, share: float) -> float:
        return self.started + self.job["seconds"] * share

    def difference(self, before: Seen, after: Seen) -> str:
        return next((part for part in before.parts if before.parts[part] != after.parts[part]), "")

    def look(self, case: Case) -> tuple[Case, Seen, Seen, bool]:
        """Runs both; an old version that answers a difference in two ways itself proves nothing."""
        before, after = self.old.run(case), self.new.run(case)
        same = True
        if self.difference(before, after) or self.runs % 5 == 0:
            again = self.old.run(case, hashes="7")
            same = not self.difference(before, again) and (
                not self.difference(before, after) or bool(self.difference(again, self.new.run(case))))
        return case, before, after, same

    def take(self, case: Case, before: Seen, after: Seen, same: bool) -> None:
        self.runs += 1
        if before.late:
            self.late += 1
            return
        if not same:
            self.unstable += 1
            return
        self.known[case] = before
        self.failed += before.parts["exit code"] != "0"
        if (shape := before.shape()) not in self.shapes or after.shape() not in self.shapes:
            self.shapes |= {shape, after.shape()}
            self.corpus.append(case)
        what = self.difference(before, after)
        if what:
            options = tuple(sorted(arg.partition("=")[0] for arg in case.args if arg.startswith("-")))
            key = (what, options, before.parts["exit code"], after.parts["exit code"])
            if key not in self.found or case.pieces() < self.found[key][0].pieces():
                self.found[key] = (case, what, before, after)

    def explore(self) -> None:
        helps = [Case(("--help",)), Case(("-h",)), Case(), Case(("--version",)), *(Case((), text) for text in SNIPPETS[1:6])]
        said = [self.old.run(case) for case in helps[:3]]
        self.maker = Maker([*self.sources, *(seen.parts["output"] + seen.parts["errors"] for seen in said)], self.job["seed"])
        waiting = [*helps, *(Case((option,), "", self.maker.files()) for option in self.maker.options)]
        while time.monotonic() < self.until(0.45):
            batch = [waiting.pop(0) if waiting else self.maker.near(self.maker.random.choice(self.corpus))
                     if self.corpus and self.maker.random.random() < 0.8 else self.maker.fresh()
                     for _ in range(self.job["processes"] * 4)]
            for answer in self.pool.map(self.look, dict.fromkeys(case for case in batch if case not in self.known)):
                self.take(*answer)
            if len(self.found) >= MOST_DIFFERENCES * 3:
                break

    def shrink(self, case: Case, what: str) -> Case:
        """Tries smaller cases as long as the same part of the outcome still differs."""
        end = time.monotonic() + max(2.0, self.job["seconds"] * 0.03)
        going = True
        while going:
            going = False
            for other in smaller(case):
                if time.monotonic() > end:
                    return case
                _, before, after, same = self.look(other)
                if same and not before.late and self.difference(before, after) == what:
                    case, going = other, True
                    break
        return case

    def differences(self) -> list[dict]:
        out: dict[str, dict] = {}
        for case, what, _, _ in sorted(self.found.values(), key=lambda each: each[0].pieces())[:MOST_DIFFERENCES]:
            case = self.shrink(case, what)
            before, after = self.old.run(case), self.new.run(case)
            text = shown(case, self.command)
            crashed = [side for side, seen in (("old", before), ("new", after)) if "Traceback\n" in seen.parts["errors"]]
            side = crashed[0] if len(crashed) == 1 else "new" if after.late and not before.late else "unclear"
            why = "it ends in an unhandled exception and the other does not" if len(crashed) == 1 else \
                f"it does not finish within {FINISH:.0f} s" if side == "new" else "nothing says which one is right"
            out[text] = {"input": text, "step": 1, "steps": 1, "what": what, "old": before.parts[what],
                         "new": after.parts[what], "side": side, "why": why, "times_seen": 1, "target": "",
                         "script": text + "\n", "run_with": ["sh", "repro.sh", self.job["old"]["path"]]}
        return list(out.values())

    def faults(self) -> list[tuple[dict, str]]:
        """The old program with one planted fault each, for the languages where faults can be planted."""
        if self.job.get("faults"):
            return [({key: each[key] for key in ("line", "in", "kind", "before", "after")}, each["text"])
                    for each in self.job["faults"]]
        if not self.job["old"]["path"].endswith(".py"):
            if not self.job["sandboxed"]:  # a script that loses its `cd` line can delete the wrong files
                return []
            return text_faults(self.sources[0], self.job["mutants"], self.job["seed"])
        found = mutants.planted_text(self.sources[0], self.job["mutants"], self.job["seed"])
        return [({"line": each.line, "in": each.owner or "top level", "kind": each.kind, "before": each.before,
                  "after": each.after}, text) for each, text in found]

    def strength(self, faults: list[tuple[dict, str]]) -> dict | None:
        cases = [*self.corpus, *(case for case in self.known if case not in set(self.corpus))][:REPLAYED]
        trees = [self.area / f"tree-{number}" for number in range(self.job["processes"])]
        for tree in trees:
            shutil.copytree(self.old.tree, tree, symlinks=True)
        end = max(self.until(0.95), time.monotonic() + self.job["seconds"] * 0.3)
        random.Random(self.job["seed"]).shuffle(faults)  # time may run out, and the rest should be a fair sample

        readable = self.job["old"]["path"].endswith(".py") or bool(self.job.get("faults"))

        def noticed(tree: Path, text: str) -> bool | None:
            program = Program(tree, self.job["old"]["path"], self.command, self.area)
            program.program.write_text(text, encoding="utf-8")
            same = different = False
            for case in cases:
                if time.monotonic() > end:
                    return None
                if self.difference(self.known[case], program.run(case)):
                    different = True
                else:
                    same = True
                if different and (same or readable):
                    return True
            return None if different else False  # nothing works any more: no test of the inputs

        def work(tree: Path, mine: list[tuple[dict, str]]) -> list[tuple[dict, bool | None]]:
            return [(each, noticed(tree, text)) for each, text in mine]

        jobs = [self.pool.submit(work, tree, faults[index::len(trees)]) for index, tree in enumerate(trees)]
        answers = [answer for job in jobs for answer in job.result() if answer[1] is not None]
        if not answers:
            return None
        found = {"planted": len(answers), "caught": sum(bool(caught) for _, caught in answers), "by_kind": {}, "by_definition": {},
                 "not_caught": [each for each, caught in answers if not caught]}
        for each, caught in answers:
            for group, name in ((found["by_kind"], each["kind"]), (found["by_definition"], each["in"])):
                before = group.get(name, [0, 0])
                group[name] = [before[0] + caught, before[1] + 1]
        return {**found, "share": found["caught"] / len(answers)}

    def speed(self) -> dict:
        """Times a few cases with thousands of lines of input, start-up time taken off."""
        chosen = [case for case in self.corpus if self.known[case].parts["exit code"] == "0" and (
            case.stdin or case.files)][:4]
        grown = [dataclasses.replace(case, stdin=long(case.stdin), files=tuple((n, long(t)) for n, t in case.files))
                 for case in chosen]
        result = {"cases": 0, "large_inputs": 0, "old_seconds": 0.0, "new_seconds": 0.0, "worst_ratio": 1.0,
                  "worst_times": [0, 0], "worst_input": "", "worst_size": 0}
        for case in grown:
            times = [min(version.run(case).seconds for _ in range(3)) for version in (self.old, self.new)]
            base = min(self.old.run(Case(("--help",))).seconds, *times)
            ratio = (times[1] - base) / max(times[0] - base, ENOUGH)
            result["cases"] += 1
            result["large_inputs"] += 1
            result["old_seconds"] += times[0]
            result["new_seconds"] += times[1]
            if ratio > result["worst_ratio"]:
                result |= {"worst_ratio": round(ratio, 2), "worst_times": [round(each, 3) for each in times],
                           "worst_size": GROWN}
        return result

    def result(self) -> dict:
        self.explore()
        found = self.differences()
        ran = len(self.known)
        out = {"path": self.job["old"]["path"], "inputs": ran, "calls": ran, "differences": found, "on_unusual_inputs": [],
               "outcomes": {"returned": ran - self.failed, "raised": self.failed, "wrong_type": 0},
               "skipped_too_slow_in_old": self.late, "skipped_changing_answers": self.unstable, "as_program": True}
        if found:
            return {**out, "verdict": "different"}
        if self.unstable > MOST_UNSTABLE * max(self.runs, 1):
            return {**out, "verdict": "refused", "reason": f"the old program gives another answer to {self.unstable} of "
                    f"{self.runs} inputs when it runs again"}
        faults = self.faults()
        strength = self.strength(faults) if faults else None
        out["speed"] = self.speed()
        if out["speed"]["worst_ratio"] > self.job["max_slowdown"]:
            return {**out, "verdict": "slower", "reason": f"the new version takes {out['speed']['worst_ratio']} times as long "
                    f"on some large input ({self.job['max_slowdown']} is allowed)"}
        if not faults:
            return {**out, "verdict": "refused", "reason": f"{ran} inputs gave the same outcome, but no fault was planted: "
                    + ("nothing in the program can be changed for that" if self.job["sandboxed"] else "in a language this "
                       "tool cannot read that is only safe in a sandbox") + ". So there is no telling how much it means"}
        if not strength or strength["planted"] < min(LEAST_PLANTED, len(faults) // 2):
            return {**out, "verdict": "refused", "reason": f"{ran} inputs gave the same outcome, but the time was too short "
                    "to measure how much that means; give more --seconds"}
        out["strength"] = strength
        if strength["share"] < self.job["min_caught"]:
            return {**out, "verdict": "refused", "reason": "no difference found, but that says too little: only "
                    f"{strength['caught']} of {strength['planted']} planted faults were noticed"}
        return {**out, "verdict": "no difference found"}


def long(text: str) -> str:
    lines = text.splitlines(keepends=True) or [""]
    return "".join(lines * (GROWN // len(lines))) if text else ""


def run_job(job: dict) -> dict:
    started = time.monotonic()
    shared = Path("/dev/shm")
    with tempfile.TemporaryDirectory(prefix="programs-", dir=shared if os.access(shared, os.W_OK) else None) as area:
        found = Comparison(job, Path(area)).result()
    return {**found, "seconds": round(time.monotonic() - started, 1)}
