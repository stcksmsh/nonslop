"""Runs proofs. This program decides whether one shows its bug, from what it prints and how it ends; no model does.

A proof prints a line that starts with NONSLOP-BUG and fails when it meets the bug, or NONSLOP-OK and succeeds when the
code does the right thing. Anything else, such as a missing module or a mistake in the proof itself, shows nothing. Nor
does a proof that changes the project's files, or one that never ran the code at fault.
"""
import importlib
import os
import re
import secrets
import shlex
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "sandbox")]

import prove_stack
import prove_trace
from prove_stack import Stack, Step
from prove_store import Meter, digest, read_json, write_json
from prove_target import LOCKS

sandbox = importlib.import_module("sandbox")

# A test runner may put its own label in front, as Go and Maven do.
MARKER = re.compile(r"^[^\S\n]*(?:\[[^\]\n]{1,20}\][^\S\n]*)?NONSLOP-(BUG|OK)\b", re.MULTILINE)
ESCAPES = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b.?")
# Control characters, and those that hide or reorder text on a screen.
HIDDEN = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u061c\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]")
# The line of a failed installation that most likely says why.
COMPLAINT = re.compile(r"\b(error|fail(ed|ure)?|not found|no such|cannot|can't|could not|unable|denied)\b", re.IGNORECASE)
MOST_FILE_CHARS, MOST_WORDS, MOST_SECONDS = 200_000, 200, 600
PROGRAMS = ("python3", "node", "npm", "pnpm", "yarn", "bun", "go", "cargo", "java", "mvn", "gradle", "ruby", "php", "gcc",
            "g++", "make", "cmake", "git", "sqlite3")
# What installing leaves behind only to install again; every proof starts from a copy, so less is faster.
LEFTOVERS = "$HOME/.cache/pip $HOME/.cache/uv $HOME/.npm/_cacache $HOME/.cache/yarn $HOME/.composer/cache"


def clean(text: str) -> str:
    """Output as plain text: safe to print in a terminal and to show to a reader."""
    return HIDDEN.sub("", ESCAPES.sub("", text.replace("\r\n", "\n").replace("\r", "\n")))


def verdict(code: int, output: str, timed_out: bool) -> str:
    """bug, ok, timeout, or invalid when the proof itself did not work."""
    if timed_out:
        return "timeout"
    said = set(MARKER.findall(output))
    if said == {"BUG"} and code != 0:
        return "bug"
    return "ok" if said == {"OK"} and code == 0 else "invalid"


def excerpt(text: str, most: int) -> str:
    """The start and end of a long output, and the marker lines between them."""
    text = text.strip("\n")
    if len(text) <= most:
        return text
    first, middle, last = text[:most // 4], text[most // 4:-most // 2], text[-most // 2:]
    marked = [line[:300] for line in middle.split("\n") if MARKER.match(line)][:5]
    return "\n".join([first, f"[... {len(middle)} characters left out ...]", *marked, last])


@dataclass
class Proof:
    files: dict[str, str]
    command: list[str]
    timeout: int = 120


class Run(NamedTuple):
    verdict: str  # as `verdict` gives it, or changed when the proof changed the project
    output: str
    changed: list[str]  # files of the project that the proof changed
    seen: bool  # the marked code ran


@dataclass
class Outcome:
    result: str  # proven, new-code, both, flaky, not-shown, not-comparable, unusable
    why: str  # one or more sentences for the next attempt
    head: str = ""
    base: str = ""
    fix: dict[str, str] = field(default_factory=dict)  # the changed files, when the proof passes with them
    fix_note: str = ""


def read_proof(reply: dict, trees: list[Path]) -> tuple[Proof | None, str]:
    """The proof in a model's reply, or what is wrong with it."""
    files = {str(item["path"]).removeprefix("./"): str(item["content"]) for item in reply.get("files") or []}
    command = [str(word) for word in reply.get("command") or []]
    if len(command) == 1 and " " in command[0]:  # a whole command line in one string has only one meaning
        try:
            command = shlex.split(command[0])
        except ValueError as e:
            return None, f"the command cannot be read as a shell line ({e})"
    if not command:
        return None, "there is no command"
    everything = [*command, *files, *files.values()]
    if len(command) > MOST_WORDS or sum(map(len, everything)) > MOST_FILE_CHARS:
        return None, f"it is too large: at most {MOST_WORDS} words of command and {MOST_FILE_CHARS} characters in all"
    if any("\0" in text for text in everything):
        return None, "it contains NUL characters; make such bytes in the proof's own code"
    for name in files:
        parts = Path(name).parts
        if not parts or Path(name).is_absolute() or ".." in parts or ".git" in parts:
            return None, f"the file path {name!r} is not inside the project"
        if any(os.path.lexists(tree / name) for tree in trees):
            return None, f"{name} is there already; a proof may only add new files"
    seconds = reply.get("timeout_seconds")
    return Proof(files, command, min(max(int(seconds), 10), MOST_SECONDS) if isinstance(seconds, int | float) else 120), ""


def apply_fix(edits: list[dict], tree: Path) -> tuple[dict[str, str], str]:
    """The files of `tree` after the edits, or what is wrong with the edits."""
    changed: dict[str, str] = {}
    for edit in edits:
        name, old = str(edit["file"]).removeprefix("./"), str(edit["old"])
        path = tree / name
        if name not in changed:
            inside = not Path(name).is_absolute() and path.resolve().is_relative_to(tree.resolve())
            if not inside or not path.is_file() or path.is_symlink():
                return {}, f"{name} is not a file of the project"
            changed[name] = path.read_bytes().decode("utf-8", "replace")
        if not old or changed[name].count(old) != 1:
            return {}, f"the text to replace is {'in' if old and old in changed[name] else 'not in'} {name}" \
                       f"{' more than once' if old and old in changed[name] else ''}"
        changed[name] = changed[name].replace(old, str(edit["new"]))
    return changed, ""


class Bench:
    """Both versions of the project with their dependencies installed, and every run of a proof on them."""

    def __init__(self, folder: Path, view: Path, stacks: dict[str, list[Stack]], meter: Meter, say: Callable[[str], None],
                 allow_hosts: tuple[str, ...]) -> None:
        self.folder, self.runs, self.view, self.meter, self.say = folder / "bench", folder / "runs", view, meter, say
        self.stacks, self.allow_hosts = stacks, allow_hosts
        self.notes: list[str] = []
        self.failed: list[dict] = []  # installation steps that failed, each with its side, stack, title and output
        self.runs_made = 0
        self._turns = threading.Semaphore(max(1, (os.cpu_count() or 2) // 2))
        self._images: dict[str, str | None] = {}
        self._have: dict[str | None, str] = {}
        self._have_lock = threading.Lock()

    @property
    def trees(self) -> list[Path]:
        return [self.view / "head", self.view / "base"]

    @property
    def installed(self) -> list[Path]:
        return [self.folder / "head", self.folder / "base"]

    def _image(self, stack: Stack | None) -> str | None:
        """The container image, for Docker: the user's choice, or the stack's, or a general one when that is missing."""
        if stack is None or os.environ.get("NONSLOP_SANDBOX_IMAGE") or sandbox.backend() != "docker":
            return None
        if stack.image not in self._images:
            self._images[stack.image] = stack.image
            try:
                sandbox.run(["true"], self.folder / "head", image=stack.image)
            except sandbox.SandboxUnavailable as e:
                self._images[stack.image] = None
                self.notes.append(f"{e}. A general image was used instead.")
        return self._images[stack.image]

    def _box(self, side: str, cmd: list[str], stack: Stack | None, timeout: float, **options):
        """One command in the sandbox, within the review's time limit."""
        with self._turns:
            left = self.meter.seconds_left()
            done = sandbox.run(cmd, self.folder / side, image=self._image(stack), timeout=min(timeout, left),
                               home=self.folder / f"home-{side}", env=prove_stack.ENV, **options)
        self.notes.extend(f"Sandbox: {note}." for note in done.notes if f"Sandbox: {note}." not in self.notes)
        self.meter.seconds_left()  # a run cut off by the user or the time limit says nothing about the code
        return done

    # ---- installing ----

    def _install(self, side: str) -> None:
        for stack in self.stacks[side]:
            for step in stack.steps:
                if not self._step(side, stack, step):
                    break  # what follows needs it

    def _step(self, side: str, stack: Stack, step: Step) -> bool:
        what = f"{step.title} ({'old' if side == 'base' else 'new'} version" + ("" if stack.root == "." else f", {stack.root}") + ")"
        self.say(what)
        done = self._box(side, prove_stack.shell(step.script), stack, step.minutes * 60, network=step.network,
                         allow_hosts=self.allow_hosts if step.network else ())
        if done.code == 0:
            return True
        output = excerpt(clean(done.out + "\n" + done.err), 3000)
        self.failed.append({"side": side, "label": stack.label, "title": step.title, "script": step.script,
                            "network": step.network, "compiles": step.compiles, "output": output})
        end = "ran out of time" if done.timed_out else f"failed with code {done.code}"
        lines = [line.strip()[:200] for line in reversed(output.splitlines()) if line.strip()] or ["it printed nothing"]
        note = f"{what[0].upper()}{what[1:]} {end}: {next(filter(COMPLAINT.search, lines), lines[0])}"
        if done.refused_hosts:
            hosts = done.refused_hosts[:5]
            note += (f" It asked for {', '.join(hosts)}, which the sandbox does not allow. If you trust "
                     f"{'it' if len(hosts) == 1 else 'them'}, add {' '.join(f'--allow-host {host}' for host in hosts)}.")
        self.notes.append(note)
        self.say(f"  {end}; the review goes on without it")
        return False

    def prepare(self) -> None:
        """Copies both versions and installs their dependencies, or takes what an interrupted review left."""
        ready = self.folder / "ready.json"
        kept = read_json(ready)
        if kept and kept["hosts"] == list(self.allow_hosts):
            self.notes, self.failed = kept["notes"], kept["failed"]
            if not any(self.one_sided(stack) for stack in self.stacks["head"]):
                return
            self.notes, self.failed = [], []  # what failed for one version only may work this time
        self.clear()
        for side in ("base", "head"):
            sandbox.copy_tree(self.view / side, self.folder / side)
        (self.folder / "home-base").mkdir()
        self._install("base")
        # The new version starts from the old one's downloads, so little is downloaded twice.
        sandbox.copy_tree(self.folder / "home-base", self.folder / "home-head")
        # Build tools compare times: a file older than the copied build output would not be compiled again.
        for path in (self.folder / "head").rglob("*"):
            if not path.is_symlink():
                os.utime(path)
        self._install("head")
        for side in ("base", "head"):
            self._box(side, ["sh", "-c", f"rm -r -f {LEFTOVERS}"], None, 120)
        write_json(ready, {"notes": self.notes, "failed": self.failed, "hosts": self.allow_hosts})

    def clear(self) -> None:
        sandbox.remove_tree(self.folder)
        self.folder.mkdir(parents=True)

    def one_sided(self, stack: Stack | None) -> str:
        """Why the two versions cannot be compared: an installation that worked for one of them only. Empty when they can.

        A step that builds the project's own code is not meant: there the change itself can be the reason.
        """
        failed = {side: self._failed(side, stack, compiles=False) for side in ("base", "head")}
        for side, other in (("base", "head"), ("head", "base")):
            if only := sorted(failed[side] - failed[other]):
                old = side == "base"
                return (f"{', '.join(only)} failed for the {'old' if old else 'new'} version and not for the "
                        f"{'new' if old else 'old'} one, so what differs between them may come from that and not from the code.")
        return ""

    def _failed(self, side: str, stack: Stack | None, *, compiles: bool) -> set[str]:
        return {step["title"] for step in self.failed
                if stack and (step["side"], step["label"], step["compiles"]) == (side, stack.label, compiles)}

    def programs(self, stack: Stack | None) -> str:
        """Which common programs a proof can use, with their versions where that is cheap to ask."""
        image = self._image(stack)
        with self._have_lock:
            if image not in self._have:
                script = f"for name in {' '.join(PROGRAMS)}; do command -v $name >/dev/null && echo $name; done; true"
                done = self._box("head", prove_stack.shell(script), stack, 60, discard=True)
                self._have[image] = ", ".join(done.out.split())
            return self._have[image]

    # ---- proofs ----

    def _run(self, side: str, proof: Proof, stack: Stack | None, attempt: int, other: dict[str, str],
             sign: str = "prove-no-sign") -> Run:
        """One run, with `other` in place of the project's files of those names. Runs already made are not repeated."""
        installed = [(step["side"], step["label"], step["title"]) for step in self.failed]
        kept = self.runs / (digest(side, proof.files, proof.command, proof.timeout, attempt, other, self.allow_hosts, sign,
                                   installed) + ".json")
        if found := read_json(kept):
            return Run(**found)
        word = secrets.token_hex(8)  # the proof cannot print this by chance
        done = self._box(side, prove_stack.wrapped(proof.command, sign, word), stack, proof.timeout, discard=True,
                         files=proof.files | other)
        self.runs_made += 1
        ours = [line.removeprefix(word)[1:] for line in done.out.splitlines() if line.startswith(word)]
        said = "\n".join(line for line in done.out.split("\n") if not line.startswith(word)).rstrip("\n")
        output = clean(said + ("\n" + done.err if done.err.strip() else ""))
        # Only what the project keeps: running it may well build things or renew a lock file.
        names = {line.split(" ./", 1)[1] for line in ours if " ./" in line}
        changed = sorted(name for name in names if (self.view / side / name).is_file() and not LOCKS.search(name))
        result = verdict(done.code, output, done.timed_out)
        if result in ("bug", "ok") and (changed or "end" not in ours):
            result = "changed" if changed else "invalid"
        end = f"stopped after {proof.timeout} seconds" if done.timed_out else f"exit code {done.code}"
        run = Run(result, f"{excerpt(output, 6000)}\n[{end}]".lstrip("\n"), changed,
                  sign in ours or re.search(rf"^\s*{sign}\s*$", output, re.MULTILINE) is not None)
        write_json(kept, run._asdict())
        return run

    def check(self, proof: Proof, stack: Stack | None, edits: list[dict]) -> Outcome:
        """Runs a proof on the new and the old version, twice each, and with its fix when there is one."""
        fix, fix_note = apply_fix(edits, self.view / "head") if edits else ({}, "")
        if set(fix) & set(proof.files):
            fix, fix_note = {}, "it changes a file of the proof"
        try:
            outcome = self._compare(proof, stack, fix)
        except ValueError as e:  # a path that leads through a link of the project
            return Outcome("unusable", str(e))
        outcome.fix_note = outcome.fix_note or fix_note
        return outcome

    def _compare(self, proof: Proof, stack: Stack | None, fix: dict[str, str]) -> Outcome:
        def edits(run: Run) -> str:
            return (f"The proof changed {', '.join(run.changed[:5])}, which the project already has. It has to show what the "
                    "project's own code does, as it is in each version: change nothing, and put what you need in new files.")

        head, head_output, *_ = first = self._run("head", proof, stack, 1, {})
        if head != "bug":
            why = {"ok": "On the new version the proof printed NONSLOP-OK: the code did the right thing.",
                   "changed": edits(first),
                   "timeout": f"On the new version the proof did not end within {proof.timeout} seconds. If the bug is a hang, "
                              "the proof itself has to limit the time of that step and report it.",
                   "invalid": "On the new version the proof did not work: it must print exactly one kind of marker line, and "
                              "exit with a code other than 0 after NONSLOP-BUG and with 0 after NONSLOP-OK."}[head]
            return Outcome("not-shown", why, head_output)
        base, base_output, *_ = second = self._run("base", proof, stack, 1, {})
        if base == "changed":
            return Outcome("not-shown", edits(second), head_output, base_output)
        if base == "bug":
            return Outcome("both", "The old version has the same fault, so this change did not bring it in.", head_output,
                           base_output)
        runs = [self._run("head", proof, stack, 2, {}).verdict == "bug"]
        if base == "ok":
            runs.append(self._run("base", proof, stack, 2, {}).verdict == "ok")
        if not all(runs):
            return Outcome("flaky", "Run a second time, the proof gave another result. It must not depend on timing, order, "
                                    "ports or chance.", head_output, base_output)
        fixed = bool(fix) and all(self._run("head", proof, stack, attempt, fix).verdict == "ok" for attempt in (1, 2))
        note = "" if fixed or not fix else "the proof does not pass with it: " + self._run("head", proof, stack, 1, fix).output[-1500:]
        kept = fix if fixed else {}
        if base == "ok":
            return Outcome("proven", "It fails on the new version and passes on the old one, twice each.", head_output,
                           base_output, kept, note)
        if fixed and self._failed("base", stack, compiles=True) - self._failed("head", stack, compiles=True):
            return Outcome("not-comparable", "It fails on the new version and passes with the fix, but the old version does not "
                           "build, so nothing tells whether this change brought the bug in.", head_output, base_output)
        if fixed:
            return Outcome("new-code", "It fails on the new version and passes with the fix, twice each. The old version "
                                       "cannot run it.", head_output, base_output, kept)
        return Outcome("not-shown", "It fails on the new version, but on the old version the proof did not work, so there is "
                       "nothing to compare with. If the old version has this code, make the proof run on both. If the code is "
                       "new in this change, add a small `fix`: the proof is then run with it instead.", head_output,
                       base_output, {}, note)

    def passes_with(self, proof: Proof, stack: Stack | None, fix: dict[str, str]) -> bool:
        """Whether another bug's fix makes this proof pass too, which makes the two one bug."""
        return not set(fix) & set(proof.files) and self._run("head", proof, stack, 1, fix).verdict == "ok"

    def evidence(self, proof: Proof, stack: Stack | None, name: str, line: int, lines: set[int]) -> tuple[str, str]:
        """Whether a proof that shows its bug ran the code at `line`, or in a function that holds one of `lines`.

        Two empty strings when it did. Else the weaker result it gets, and why.
        """
        source = self.view / "head" / name
        here = source.is_file()
        source = source.resolve() if here else (self.view / "base" / name).resolve()  # files cannot be put in place of a link
        side = "head" if here else "base"
        name = str(source.relative_to((self.view / side).resolve()))
        text = source.read_bytes().decode("utf-8", "replace")
        ends = "bug" if here else "ok"  # what the proof says as long as it does not notice the file

        def notices(content: str) -> bool:
            return self._run(side, proof, stack, 1, {name: content}).verdict != ends

        broken = self._failed("head", stack, compiles=True) - self._failed("base", stack, compiles=True)
        if here and (broken or not prove_trace.parses(text, name)):
            return "", ""  # code that cannot be loaded is the bug, so none of it can run
        inside = prove_trace.traced(text, name, {line}, "") is not None
        if here:
            sign = "prove" + digest(text, proof.files, proof.command, line, sorted(lines))[:12]
            marked = prove_trace.traced(text, name, lines | {line}, sign) if inside else prove_trace.loaded(text, name, sign)
            if marked and self._run("head", proof, stack, 1, {name: marked}, sign).seen:
                return "", ""
        if notices(prove_trace.spoiled(text)):
            if not here or not inside and Path(name).suffix.lower() not in prove_trace.UNMARKED:
                return "", ""
            return "unseen", (f"The proof fails as wanted, but nothing shows that it ran the code at {name}:{line}. It has to call "
                              "that code and look at what it does.")
        if notices(""):
            return "unseen", f"The proof says the same when {name} cannot be loaded at all, so it may only have looked at its text."
        return "not-shown", (f"The proof says the same whatever is in {name}, so it does not depend on that code. It has to run "
                             f"the code at {name}:{line} and look at what it does.")
