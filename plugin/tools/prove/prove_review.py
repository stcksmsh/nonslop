"""The review itself: several readers look for bugs, a prover tries to show each one, a judge with fresh eyes checks it."""
import re
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent)]

import model
import prove_prompts as ask
import prove_stack
from prove_run import Bench, Outcome, Proof, clean, excerpt, read_proof
from prove_store import Fatal, Meter, Stopped, in_parallel
from prove_target import FileChange, Target

READ = ("Read", "Grep", "Glob")
MOST_DIFF_CHARS = 60_000
MOST_NAMED = 30  # claims without a proof that the last check looks at
RANK = {name: number for number, name in enumerate(ask.SEVERITIES)}


@dataclass(frozen=True)
class Depth:
    angles: tuple[str, ...]
    proofs: int  # how many claims get a prover
    rounds: int  # how often a prover may try again
    again: bool = False  # a last reader who knows what the others found


DEPTHS = {"quick": Depth(("lines", "flow"), 6, 2),
          "normal": Depth(("lines", "flow", "guards", "contracts"), 15, 3),
          "deep": Depth(("lines", "flow", "guards", "contracts"), 40, 4, again=True)}


@dataclass
class Claim:
    title: str
    severity: str
    file: str
    line: int
    end_line: int
    why: str
    how: str = ""
    angles: list[str] = field(default_factory=list)
    # proven, new-code, unseen, both, flaky, not-shown, not-comparable, unusable, refuted, cannot, not-tried
    result: str = "not-tried"
    reason: str = ""
    listed: bool = False  # strong enough to name although nothing shows it
    proof: Proof | None = None
    outcome: Outcome | None = None

    @property
    def where(self) -> str:
        return f"{self.file}:{self.line}"

    def text(self) -> str:
        how = f"\nHow it could be shown: {self.how}" if self.how else ""
        return f"{self.title}\nAt {self.where}, severity {self.severity}.\n{self.why}{how}"

    def order(self) -> tuple[int, int]:
        return RANK[self.severity], -len(set(self.angles))


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z_]{4,}", text.lower()))


def _alike(one: Claim, other: Claim) -> bool:
    if one.file != other.file or abs(one.line - other.line) > 3:
        return False
    first, second = _words(one.title), _words(other.title)
    return bool(first & second) and len(first & second) >= 0.5 * min(len(first), len(second))


class Review:
    def __init__(self, target: Target, files: list[FileChange], view: Path, bench: Bench, meter: Meter,
                 say: Callable[[str], None], depth: str, jobs: int) -> None:
        self.target, self.files, self.view, self.bench, self.meter = target, files, view, bench, meter
        self.say, self.depth, self.jobs = say, DEPTHS[depth], jobs
        self.claims: list[Claim] = []
        self.notes: list[str] = []
        if skipped := [file.path for file in files if file.generated]:
            more = f" and {len(skipped) - 20} more" if len(skipped) > 20 else ""
            self.notes.append("Not read line by line, because their names say they are generated or they are binary: "
                              f"{', '.join(skipped[:20])}{more}")
        self.readers = 1
        self.about = self._about()

    # ---- what every prompt starts with ----

    def _about(self) -> str:
        """The same text at the start of every prompt, so that the model's cache pays for it once."""
        kinds = {"A": "new", "D": "removed", "R": "moved", "C": "copied"}
        listed = []
        (self.view / "diff").mkdir(exist_ok=True)
        for number, file in enumerate(self.files, 1):
            (self.view / "diff" / f"{number:03}.txt").write_text(file.text, encoding="utf-8")
            marks = [kinds.get(file.status, ""), f"from {file.old_path}" if file.status in "RC" else "",
                     "generated or binary" if file.generated else ""]
            shown = ", ".join(mark for mark in marks if mark)
            listed.append(f"  diff/{number:03}.txt  {clean(file.path)}  +{file.added} -{file.removed}"
                          f"{f'  ({clean(shown)})' if shown else ''}")
        described = clean(f"{self.target.title}\n{self.target.body}").strip()[:6000] or "(none)"
        more = f"\n  ... and {len(listed) - 400} more, see diff/" if len(listed) > 400 else ""
        return (f"{ask.STRANGERS}\n\n{ask.LAYOUT}\n\nThe change is {clean(self.target.label)}. What its author wrote about it:\n"
                f"<description>\n{described}\n</description>\n\nChanged files:\n" + "\n".join(listed[:400]) + more)

    def _chunks(self) -> list[str]:
        """The diff of every file a person wrote, in pieces small enough to read closely."""
        pieces: list[str] = []
        for file in self.files:
            if file.generated or not file.text:
                continue
            for start in range(0, len(file.text), MOST_DIFF_CHARS):
                part = f"--- {clean(file.path)}\n{file.text[start:start + MOST_DIFF_CHARS]}\n"
                if pieces and len(pieces[-1]) + len(part) <= MOST_DIFF_CHARS:
                    pieces[-1] += part
                else:
                    pieces.append(part)
        return pieces

    # ---- finding ----

    def _read(self, job: tuple[str, str, str]) -> list[Claim] | model.ModelError:
        name, angle, material = job
        prompt = f"{self.about}\n\nYour task: {ask.ANGLES[angle]}\n\n{ask.REPORT}\n\n{material}"
        cap = self.meter.cap
        try:
            answer = self.meter.ask(name, f"reading ({angle})", prompt, cwd=self.view, schema=ask.CANDIDATES, tools=READ,
                                    most=min(max(cap * 0.6 / self.readers, min(0.5, cap / 4)), 3.0), wrong=self._unplaced)
        except model.ModelError as e:
            self.say(f"{name} failed: {e}")
            return e
        found = [claim for item in self._items(answer.data, "findings") if (claim := self._claim(item, angle))]
        self.say(f"{name}: {len(found)} possible bug{'s' if len(found) != 1 else ''}")
        return found

    def _unplaced(self, answer: model.Answer) -> str:
        """What a reader found but nobody can look at, so that it is asked again and never dropped without a word."""
        lost = []
        for item in self._items(answer.data, "findings"):
            item = item if isinstance(item, dict) else {}
            name, title = clean(str(item.get("file", ""))).strip()[:200], clean(str(item.get("title", ""))).strip()[:200]
            if not title:
                lost.append(f"a finding in {name or 'no file'} has no title")
            elif self._path(name) is None:
                lost.append(f"\"{title}\" is in {name or 'no file'}, which is not a file of the project")
        more = f"; and {len(lost) - 5} more" if len(lost) > 5 else ""
        return f"some findings cannot be used: {'; '.join(lost[:5])}{more}." if lost else ""

    @staticmethod
    def _items(data: dict | list | None, name: str) -> list:
        items = data.get(name) if isinstance(data, dict) else None
        return items if isinstance(items, list) else []

    def _path(self, name: str) -> str | None:
        """A model's file name as a path of the project, new version first."""
        name = name.strip().removeprefix("./")
        for tree in self.bench.trees:  # readers see the review's own copy, and some name files with the whole path
            if Path(name).is_absolute() and Path(name).resolve().is_relative_to(tree.resolve()):
                name = str(Path(name).resolve().relative_to(tree.resolve()))
        for path in (name, re.sub(r"^(head|base|a|b)/", "", name)):
            parts = Path(path).parts
            if parts and not Path(path).is_absolute() and ".." not in parts \
                    and any((tree / path).is_file() for tree in self.bench.trees):
                return path
        return None

    def _claim(self, item: dict, angle: str) -> Claim | None:
        path = self._path(str(item.get("file", ""))) if isinstance(item, dict) else None
        if path is None or not str(item.get("title", "")).strip():
            return None
        line = item["line"] if isinstance(item.get("line"), int) else 1
        source = self.view / "head" / path
        most = len(source.read_bytes().splitlines()) or 1 if source.is_file() else line
        line = min(max(line, 1), most)
        end = item["end_line"] if isinstance(item.get("end_line"), int) else line
        severity = item.get("severity")
        return Claim(clean(str(item["title"])).strip()[:200], severity if severity in RANK else "medium", path, line,
                     min(max(end, line), most), clean(str(item.get("why", ""))).strip(),
                     clean(str(item.get("how", ""))).strip(), [angle])

    def find(self) -> list[Claim]:
        chunks = self._chunks()
        whole = chunks[0] if len(chunks) == 1 else "Not shown here: read it in diff/, starting with the files that matter most.\n"
        jobs = []
        for angle in self.depth.angles:
            if angle == "lines":
                jobs += [(f"the reader for {angle}" + (f", part {number} of {len(chunks)}" if len(chunks) > 1 else ""), angle,
                          f"<diff>\n{chunk}</diff>") for number, chunk in enumerate(chunks, 1)]
            else:
                jobs.append((f"the reader for {angle}", angle, f"<diff>\n{whole}</diff>"))
        self.readers = len(jobs) + self.depth.again
        answers = in_parallel(self._read, jobs, self.jobs)
        errors = [answer for answer in answers if isinstance(answer, model.ModelError)]
        if not self.meter.stopping and not any(isinstance(answer, list) for answer in answers):
            why = errors[-1] if errors else self.meter.used_up
            spent = " Calls without a bill are counted in full, so also give a higher --max-cost, or --fresh." \
                if self.meter.used_up else ""
            self.meter.stop("no reader got an answer")  # ends the installation too
            raise Fatal(f"Nothing was reviewed, because the model answered no reader: {why}\nCheck that `claude -p hello` "
                        f"works here, then give the same command again.{spent}")
        found = [claim for answer in answers if isinstance(answer, list) for claim in answer]
        if self.depth.again:
            listed = "\n\n".join(f"- {claim.text()}" for claim in found) or "Nothing was found."
            again = in_parallel(self._read, [("the reader for gaps", "gaps",
                                              f"<diff>\n{whole}</diff>\n\n<found>\n{listed}\n</found>")], 1)[0]
            found += again if isinstance(again, list) else []
        return found

    def merge(self, claims: list[Claim]) -> list[Claim]:
        """One claim per bug. The model groups them; where it cannot be asked, place and wording decide."""
        groups: list[list[Claim]] = []
        if len(claims) > 1:
            listed = "\n\n".join(f"[{number}] {claim.text()}" for number, claim in enumerate(claims, 1))
            try:
                answer = self.meter.ask("sorting what the readers found", "sorting",
                                        f"{ask.MERGE}\n\n<notes>\n{listed}\n</notes>", cwd=self.view, schema=ask.GROUPS,
                                        most=0.3, max_turns=4)
                left = dict(enumerate(claims, 1))
                for group in self._items(answer.data, "groups"):
                    members = [left.pop(number) for number in group if number in left] if isinstance(group, list) else []
                    groups += [members] if members else []
                claims = list(left.values())  # a number the model forgot is a bug of its own
            except (model.ModelError, Stopped):
                groups = []
        for claim in claims:
            same = next((group for group in groups if any(_alike(claim, other) for other in group)), None)
            if same:
                same.append(claim)
            else:
                groups.append([claim])
        merged = []
        for group in groups:
            first = group[0]
            first.severity = min((claim.severity for claim in group), key=RANK.__getitem__)
            first.angles = list(dict.fromkeys(angle for claim in group for angle in claim.angles))
            merged.append(first)
        return sorted(merged, key=Claim.order)

    def _broken_builds(self) -> list[Claim]:
        """Installing or building worked before the change and fails now: worth a claim without any reader."""
        old = {(step["label"], step["title"]) for step in self.bench.failed if step["side"] == "base"}
        installed = {stack.label for stack in self.bench.stacks["base"]}
        claims = []
        for step in self.bench.failed:
            if step["side"] == "base" or (step["label"], step["title"]) in old or step["label"] not in installed:
                continue
            stack = next(stack for stack in self.bench.stacks["head"] if stack.label == step["label"])
            manifest = next((file.path for file in self.files if Path(file.path).name in prove_stack.MANIFESTS),
                            next((file.path for file in self.files if file.path.endswith(stack.suffixes)), None))
            if manifest and (self.view / "head" / manifest).is_file():
                claims.append(Claim(f"The project no longer installs or builds: {step['title']} fails", "high", manifest, 1, 1,
                                    f"This step works on the old version and fails on the new one:\n{step['script']}\n\nIt "
                                    f"printed:\n{step['output']}", "run the failing part of that step without a network",
                                    ["build"]))
        return claims

    # ---- proving ----

    def _surroundings(self, stack: prove_stack.Stack | None) -> str:
        programs = f"Programs that a proof can use here: {self.bench.programs(stack)}."
        if stack is None:
            return f"{programs}\nNo package manager's file was found, so nothing was installed for the project."
        where = "the project's top directory" if stack.root == "." else f"{stack.root}/"
        text = f"{programs}\nFor the {stack.language} code in {where}: {stack.how}"
        if stack.root != ".":
            text += (f" These commands belong in {stack.root}/; a proof starts in the top directory, so use "
                     f'["sh", "-c", "cd {stack.root} && ..."].')
        failed = [step for step in self.bench.failed if step["label"] == stack.label]
        for step in failed:
            text += (f"\nBut {step['title']} failed on the {'old' if step['side'] == 'base' else 'new'} version, so some "
                     f"packages may be missing. It ended with:\n{step['output'][-1200:]}")
        return text

    def _prove(self, claim: Claim) -> None:
        # With its number, as two parts of one name would close each other.
        part = f"the proof of possible bug {self.claims.index(claim) + 1}, \"{claim.title}\" ({claim.where})"
        stack = prove_stack.for_file(self.bench.stacks["head"], claim.file)
        if why := self.bench.one_sided(stack):
            claim.result, claim.reason = "not-comparable", why
            self.meter.leave_open(f"the {stack.label if stack else ''} code", f"{why} The same command installs again")
            return
        self.say(f"trying to show: {claim.title}")
        task = (f"{self.about}\n\nYour task: {ask.PROVE}\n\n{self._surroundings(stack)}\n\n<claim>\n{claim.text()}\n</claim>")
        history: list[str] = []
        session = None
        for turn in range(1, self.depth.rounds + 1):
            news = history[-1] if history else ""
            try:
                answer = self._next_try(part, task, history, news, session)
            except model.ModelError as e:
                claim.reason = claim.reason or f"The model gave no usable answer: {e}"
                return
            session = answer.session_id or None
            reply = answer.data if isinstance(answer.data, dict) else {}
            if reply.get("decision") != "proof":
                claim.result = "refuted" if reply.get("decision") == "refuted" else "cannot"
                claim.reason = clean(str(reply.get("reason") or ""))
                break
            self._correct(claim, reply.get("corrected"))
            proof, wrong = read_proof(reply, [*self.bench.trees, *self.bench.installed])
            if proof is None:
                claim.result, claim.reason = "unusable", f"The proof could not be run: {wrong}."
                history.append(f"Your proof was not run: {wrong}.")
                continue
            outcome = self.bench.check(proof, stack, reply.get("fix") or [])
            claim.result, claim.reason, claim.proof, claim.outcome = outcome.result, outcome.why, proof, outcome
            if outcome.result in ("proven", "new-code"):
                weaker, why = self.bench.evidence(proof, stack, claim.file, claim.line, self._changed_lines(claim.file))
                if weaker:
                    claim.result = outcome.result = weaker
                    claim.reason = outcome.why = why
            if outcome.result == "not-comparable":
                self.meter.leave_open(part, outcome.why)
                break
            if outcome.result in ("proven", "new-code"):
                wrong = self._judge(claim, part)
                if not wrong:
                    if claim.result in ("proven", "new-code"):
                        self.meter.finish(part)  # also when the answer with this proof was cut short: it did its work
                    break
                history.append(f"Your proof ran as you wanted, but a second reader does not accept it: {wrong}\nWrite a proof "
                               "that answers this, or say refuted if the reader is right about the code.")
            else:
                history.append(self._feedback(proof, outcome))
            self.say(f"  attempt {turn} of {self.depth.rounds} did not show it: {claim.title}")
        self.say(f"{claim.result}: {claim.title}")

    def _changed_lines(self, name: str) -> set[int]:
        """The lines of the new version that the change added, and those next to where it took some away."""
        lines, last = set(), 0
        for row in next((file.text for file in self.files if file.path == name), "").split("\n"):
            if start := re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", row):
                last = int(start[1]) - 1
            elif row[7:8] == "-":
                lines |= {last, last + 1}
            elif row[7:8] in ("+", " ") and row[:6].strip().isdigit():
                last = int(row[:6])
                lines |= {last} if row[7:8] == "+" else set()
        return lines

    def _next_try(self, part: str, task: str, history: list[str], news: str, session: str | None) -> model.Answer:
        options = {"cwd": self.view, "schema": ask.PROOF, "tools": READ}
        if session:
            try:
                return self.meter.ask(part, "proving", news, most=0.5, resume=session, **options)
            except model.ModelError:
                pass  # the kept conversation may be gone; the whole story in a new one does as well
        earlier = "".join(f"\n\n<earlier-attempt>\n{text}\n</earlier-attempt>" for text in history)
        return self.meter.ask(part, "proving", task + earlier, most=0.8, **options)

    @staticmethod
    def _feedback(proof: Proof, outcome: Outcome) -> str:
        files = ", ".join(proof.files) or "no files"
        parts = [f"Your proof was run ({files}; {' '.join(proof.command)[:300]}). It does not count yet. {outcome.why}"]
        for name, output in (("new", outcome.head), ("old", outcome.base)):
            if output:
                parts.append(f"<output version=\"{name}\">\n{excerpt(output, 3000)}\n</output>")
        if outcome.fix_note:
            parts.append(f"About your fix: {outcome.fix_note}")
        parts.append("Change the proof and answer again in full, or change your decision.")
        return "\n".join(parts)

    def _correct(self, claim: Claim, better: object) -> None:
        if not isinstance(better, dict):
            return
        named = self._claim({"file": claim.file, "line": claim.line, "end_line": claim.end_line, "severity": claim.severity}
                            | better, claim.angles[0])
        if named and named.why:
            claim.title, claim.why, claim.file = named.title, named.why, named.file
            claim.line, claim.end_line, claim.severity = named.line, named.end_line, named.severity

    def _judge(self, claim: Claim, part: str) -> str:
        """Empty when the second reader accepts the proof or settles the matter; else what is wrong with the proof."""
        proof, outcome = claim.proof, claim.outcome
        if proof is None or outcome is None:
            return "there is no proof"
        other = "the version before the change" if outcome.result == "proven" else \
            "the same version with a small fix (the old version does not have this code)"
        parts = [self.about, "Your task: " + ask.JUDGE.replace("{other}", other), f"<claim>\n{claim.text()}\n</claim>"]
        parts += [f"<proof-file path=\"{name}\">\n{text}\n</proof-file>" for name, text in proof.files.items()]
        parts.append(f"<command>\n{' '.join(proof.command)}\n</command>")
        parts.append(f"<output version=\"new\">\n{excerpt(outcome.head, 4000)}\n</output>")
        parts.append(f"<output version=\"old\">\n{excerpt(outcome.base, 4000)}\n</output>")
        shown, claim.result = claim.result, "not-shown"  # until the reader agrees
        claim.reason = "A proof ran as claimed, but the second reader who has to accept it gave no answer."
        try:
            answer = self.meter.ask(f"the check of {part}", "checking proofs", "\n\n".join(parts), cwd=self.view,
                                    schema=ask.JUDGEMENT, most=0.5, tools=READ, max_turns=30)
        except model.ModelError:
            return ""
        reply = answer.data if isinstance(answer.data, dict) else {}
        reason = clean(str(reply.get("reason") or "")).strip()
        if reply.get("verdict") == "real":
            claim.result, claim.reason = shown, reason
            claim.severity = reply["severity"] if reply.get("severity") in RANK else claim.severity
            return ""
        if reply.get("verdict") == "not-a-bug":
            claim.result, claim.reason = "refuted", reason
            return ""
        claim.reason = f"A second reader did not accept the proof: {reason}"
        return reason or "it does not show the claim"

    def _drop_repeats(self) -> None:
        """Two shown bugs that one fix resolves are one bug. Readers may describe it in ways that do not look alike."""
        def resolves(fix: dict[str, str], other: Claim, proof: Proof) -> bool:
            stack = prove_stack.for_file(self.bench.stacks["head"], other.file)
            return self.bench.passes_with(proof, stack, fix)

        shown = [(claim, claim.proof, claim.outcome.fix) for claim in self.claims
                 if claim.result in ("proven", "new-code") and claim.proof and claim.outcome]
        for claim, proof, fix in shown:
            for other, other_proof, other_fix in shown:
                near = other.file == claim.file or other.file in fix
                if claim is other or not fix or not near or "duplicate" in (claim.result, other.result):
                    continue
                # Both ways where possible: one fix may simply take out all the code that holds two different bugs.
                if resolves(fix, other, other_proof) and (not other_fix or resolves(other_fix, claim, proof)):
                    other.result, other.reason = "duplicate", f"The fix for \"{claim.title}\" resolves this one too."

    def shortlist(self, most: int = 5) -> None:
        """Marks the few claims worth naming although no proof shows them."""
        open_ones = [claim for claim in self.claims if claim.severity != "low"
                     and claim.result in ("cannot", "not-shown", "unseen", "flaky", "not-comparable", "unusable", "not-tried")]
        if len(open_ones) > MOST_NAMED:
            self.notes.append(f"The last check of what could not be shown looked at the {MOST_NAMED} most serious of "
                              f"{len(open_ones)} possible bugs.")
            open_ones = open_ones[:MOST_NAMED]
        if not open_ones:
            return
        listed = "\n\n".join(f"[{number}] {claim.text()}\nWhy it was not shown: {claim.reason or 'nobody tried'}"
                             for number, claim in enumerate(open_ones, 1))
        try:
            answer = self.meter.ask("the last check of the bugs that could not be shown", "checking the rest",
                                    f"{self.about}\n\nYour task: {ask.SHORT.format(most=most)}\n\n<claims>\n{listed}\n</claims>",
                                    cwd=self.view, schema=ask.SHORTLIST, most=1.0, tools=READ)
        except model.ModelError:
            self.notes.append("The bugs that could not be shown were not checked a second time, so they are not listed.")
            return
        for item in self._items(answer.data, "keep")[:most]:
            number = item.get("number") if isinstance(item, dict) else None
            if isinstance(number, int) and 0 < number <= len(open_ones):
                claim = open_ones[number - 1]
                claim.listed = True
                claim.reason = " ".join(part for part in (claim.reason, clean(str(item.get("reason") or ""))) if part)

    # ---- all of it ----

    def run(self) -> str:
        """Fills `claims`. Returns why the review ended early, or ""."""
        try:
            with ThreadPoolExecutor(1) as pool:  # reading does not need the installed project
                ready = pool.submit(self.bench.prepare)
                try:
                    found = self.find()
                    self.claims = self.merge(found)
                finally:
                    ready.exception()
            ready.result()
            self.claims = sorted(self._broken_builds() + self.claims, key=Claim.order)
            self.say(f"{len(self.claims)} different possible bug{'s' if len(self.claims) != 1 else ''}")
            if len(self.claims) > self.depth.proofs:
                self.notes.append(f"A proof was tried for the {self.depth.proofs} most serious of {len(self.claims)} possible bugs. "
                                  "A greater --depth tries more.")
            in_parallel(self._prove, self.claims[:self.depth.proofs], self.jobs)
            self._drop_repeats()
            self.shortlist()
        except Stopped as e:
            return self.meter.missing() or str(e)
        finally:
            self.notes += self.bench.notes
        return self.meter.missing()
