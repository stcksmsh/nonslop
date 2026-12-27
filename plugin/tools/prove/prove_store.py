"""What a review keeps on disk so that it can be continued, and its limits: money, time, the user's Ctrl-C."""
import fcntl
import hashlib
import importlib
import json
import os
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import asdict
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1] / "sandbox")]

import model
sandbox = importlib.import_module("sandbox")  # its directory has the same name, which hides it from type checkers

KEEP_DAYS = 14
WRAP_UP = ("You are out of time for this task. Do not use any more tools. Give your final answer now, in the requested "
           "form, from what you already know, and leave out what you did not get to.")
GO_ON = ("You have more time for this task now. Your last answer to it does not count yet: {why}. Go on where you stopped, then "
         "give your whole answer, with what you found before, in the requested form.")
AGAIN = "Give your whole answer again, in the requested form."


class Stopped(RuntimeError):
    """The review has to end early and can be continued later. Its text says why."""


class Fatal(RuntimeError):
    """Nothing useful can be done. Its text tells the user what to do."""


class Usage(Fatal):
    """The command asks for something that cannot be meant."""


# ---- files ----

def cache_root() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "nonslop" / "prove"


def digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:20]


def model_choice(name: str | None) -> list[str | None]:
    """The model to ask for, and what else decides who answers: another one's answers are not this one's."""
    return [name or os.environ.get("NONSLOP_MODEL"), os.environ.get("NONSLOP_MODEL_CMD"), os.environ.get("ANTHROPIC_MODEL")]


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.{threading.get_ident()}")
    partial.write_text(json.dumps(value), encoding="utf-8")
    partial.replace(path)


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


@contextmanager
def opened(key: str, fresh: bool) -> Iterator[Path]:
    """The review's own directory, locked against a second run of the same review."""
    root = cache_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
        lock = (root / f"{key}.lock").open("w", encoding="utf-8")
    except OSError as e:
        raise Fatal(f"cannot write to {root} ({e.strerror}). Set XDG_CACHE_HOME to a directory you can write to.") from None
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Fatal("This same review is already running. Wait for it to end, or stop it.") from None
        folder = root / key
        if fresh:
            sandbox.remove_tree(folder)
        folder.mkdir(exist_ok=True)
        os.utime(folder)
        _prune(root)
        yield folder


def _prune(root: Path) -> None:
    old = time.time() - KEEP_DAYS * 86400
    for lock_path in root.glob("*.lock"):
        folder = lock_path.with_suffix("")
        if folder.is_dir() and folder.stat().st_mtime > old:
            continue
        with lock_path.open("w", encoding="utf-8") as lock, suppress(OSError):  # OSError: it is running
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            sandbox.remove_tree(folder)
            lock_path.unlink()
    for repo in (root / "repos").glob("*"):
        if repo.stat().st_mtime < old:
            sandbox.remove_tree(repo)


# ---- limits ----

class Meter:
    """Every model call of a review goes through `ask`, which keeps answers, counts their cost and ends at the limits.

    It is also the one place that knows whether a review is finished: `ask` opens a part of the review before the call and
    closes it only when the full answer is there. However a part fails, it stays in `unfinished`.
    """

    def __init__(self, folder: Path, cap_usd: float, minutes: float | None, model_name: str | None) -> None:
        self.folder, self.cap, self.minutes = folder, cap_usd, minutes
        self.model, *_ = self.asked = model_choice(model_name)
        self.began = time.monotonic()
        self.stopping = ""
        self.used_up = ""  # set when a call was refused because the money is spent
        self.unfinished: dict[str, str] = {}  # part of the review: why it is not finished
        self._change = threading.Condition()
        self._running = 0
        # Each call is written down at the most it may cost before it starts, and once more with its bill. What gave no
        # bill, for whatever reason, so stays counted at its most, also when this program was killed.
        self._ledger: dict[str, dict] = {}
        with suppress(OSError):
            for number, line in enumerate((folder / "spent.jsonl").read_text(encoding="utf-8").splitlines()):
                with suppress(ValueError):  # half a line, from a run that was killed or a full disk
                    entry = json.loads(line)
                    self._ledger[entry.get("id", str(number))] = entry
        self._earlier = set(self._ledger)

    @property
    def spent(self) -> float:
        """What the calls cost, with those that gave no bill at the most they may have cost."""
        return sum(entry["usd"] for entry in list(self._ledger.values()))

    def report(self) -> dict:
        entries = list(self._ledger.values())
        stages: dict[str, float] = {}
        for entry in entries:
            stages[entry["stage"]] = stages.get(entry["stage"], 0.0) + entry["usd"]
        this_run = sum(entry["usd"] for name, entry in list(self._ledger.items()) if name not in self._earlier)
        return {"usd": round(self.spent, 4), "this_run_usd": round(this_run, 4),
                "calls_without_bill": sum(entry.get("at_most", False) for entry in entries),
                "input_tokens": sum(e["input"] for e in entries), "output_tokens": sum(e["output"] for e in entries),
                "model_calls": len(entries), "by_stage": {name: round(usd, 4) for name, usd in stages.items()}}

    def missing(self) -> str:
        """Why the review is not finished; empty only when every part of it is."""
        if self.stopping:
            return self.stopping
        parts = [f"{part} ({why})" for part, why in self.unfinished.items()]
        more = f"; and {len(parts) - 6} more" if len(parts) > 6 else ""
        open_parts = f"these parts have no full result: {'; '.join(parts[:6])}{more}" if parts else ""
        return "; ".join(filter(None, (self.used_up, open_parts)))

    def leave_open(self, part: str, why: str) -> None:
        with self._change:
            self.unfinished[part] = why.strip().rstrip(".")

    def finish(self, part: str) -> None:
        """For a caller that got what the part was for in another way."""
        with self._change:
            self.unfinished.pop(part, None)

    def seconds_left(self) -> float:
        """Time a step may still take. Raises Stopped when there is none."""
        left = float("inf") if self.minutes is None else self.began + self.minutes * 60 - time.monotonic()
        if left <= 0:
            self.stop(f"the time limit of {self.minutes:g} minutes was reached")
        if self.stopping:
            raise Stopped(self.stopping)
        return left

    def stop(self, why: str) -> None:
        with self._change:
            self.stopping = self.stopping or why
            self._change.notify_all()

    def _write(self, entry: dict) -> None:
        self._ledger[entry["id"]] = entry
        with (self.folder / "spent.jsonl").open("a", encoding="utf-8") as ledger:
            ledger.write(json.dumps(entry) + "\n")

    @contextmanager
    def _paid(self, stage: str, most: float) -> Iterator[dict]:
        """Sets money aside for one call, so that calls running side by side cannot pass the cap together."""
        with self._change:
            while True:
                self.seconds_left()
                left = self.cap - self.spent
                if left >= most / 4:  # less than that would be spent for nothing
                    break
                if not self._running:
                    self.used_up = f"the spending limit of ${self.cap:g} was reached"
                    raise Stopped(self.used_up)
                self._change.wait(5)  # a running call may cost less than what is set aside for it
            entry = {"id": uuid.uuid4().hex, "stage": stage, "usd": min(most, left), "input": 0, "output": 0, "at_most": True}
            self._write(entry)
            self._running += 1
        try:
            yield entry
        finally:
            with self._change:
                self._running -= 1
                self._change.notify_all()

    def _bill(self, entry: dict, answer: model.Answer | None) -> None:
        if answer is None or answer.cost_usd is not None:
            bill = {"usd": answer.cost_usd, "input": answer.input_tokens, "output": answer.output_tokens} if answer else {"usd": 0}
            with self._change:
                self._write(entry | bill | {"at_most": False})

    def _once(self, stage: str, prompt: str, most: float, **options) -> model.Answer:
        with self._paid(stage, most) as entry:
            try:
                answer = model.ask(prompt, max_usd=entry["usd"], timeout=min(1800, self.seconds_left()), keep_session=True,
                                   model=self.model, **options)
            except model.ModelError as e:
                if e.answer or isinstance(e, model.ModelUnusable):  # the latter never reached the model
                    self._bill(entry, e.answer)
                self.seconds_left()  # a call cut off by a limit is no failure of the model
                raise
            self._bill(entry, answer)
            return answer

    def _tried(self, stage: str, prompt: str, most: float, options: dict) -> tuple[model.Answer, str]:
        """An answer, and what cut it short, if anything did."""
        tries, last_error = 0, None
        while True:
            try:
                return self._once(stage, prompt, most, **options), ""
            except Stopped:
                if last_error and not self.stopping:  # no money for another try: what went wrong before says more
                    raise last_error from None
                raise
            except model.ModelUnusable as e:
                self.stop(str(e))
                raise Fatal(str(e)) from None
            except model.UsageLimit as e:
                self.stop(f"Claude's usage limit was reached: {e}")
                raise Stopped(self.stopping) from None
            except (model.RanOut, model.BadForm) as e:
                if not e.answer or not e.answer.session_id:
                    raise
                ran_out = isinstance(e, model.RanOut)
                last = {"max_turns": 4, "resume": e.answer.session_id}
                answer = self._once(stage, WRAP_UP if ran_out else AGAIN, max(most / 4, 0.2), **options | last)
                return answer, str(e) if ran_out else ""
            except model.ModelError as e:
                tries, last_error = tries + 1, e
                if tries == 3 or options["resume"]:  # a kept conversation may be gone for good; callers start a new one
                    raise
                time.sleep(5 * tries)

    def ask(self, stage: str, prompt: str, *, cwd: Path, schema: dict, most: float, part: str = "",
            tools: tuple[str, ...] = (), max_turns: int = 60, resume: str | None = None, wrong: Callable[[model.Answer], str] = lambda _: "") -> model.Answer:
        """One question that may cost about `most` dollars. Raises Stopped, Fatal, or ModelError when only this one failed.

        part   what the user reads when it stays unfinished, such as "the reader for flow". A caller that names none gets
               only full answers, and a ModelError for any other
        wrong  says what nobody can use in an answer; the model is asked once more then
        """
        named, part = part, part or stage
        kept = self.folder / "calls" / f"{digest(stage, prompt, schema, tools, self.asked, resume)}.json"
        before = read_json(kept)
        if before and not before["unfinished"]:
            self.finish(part)
            return model.Answer(**before["answer"])
        options = {"cwd": cwd, "tools": list(tools), "schema": schema, "max_turns": max_turns, "resume": resume}
        self.leave_open(part, "it was cut off")
        try:
            found = None
            if before and before["answer"]["session_id"]:
                with suppress(model.ModelError):
                    found = self._tried(stage, GO_ON.format(why=before["unfinished"]), most,
                                        options | {"resume": before["answer"]["session_id"]})
            answer, why = found or self._tried(stage, prompt, most, options)
            if not why and wrong(answer) and answer.session_id:
                with suppress(model.ModelError):
                    answer, why = self._tried(stage, f"{wrong(answer)}\n{AGAIN}", most, options | {"resume": answer.session_id})
        except (model.ModelError, Stopped) as e:
            self.leave_open(part, str(e))
            raise
        why = why or wrong(answer)
        write_json(kept, {"answer": asdict(answer), "unfinished": why})
        if why:
            self.leave_open(part, why)
            if not named:
                raise model.ModelError(why)
        else:
            self.finish(part)
        return answer


def in_parallel(work: Callable, items: list, jobs: int) -> list:
    """`work` on every item, results in the items' order. One that was Stopped gives None; any other error is raised
    when all have ended."""
    with ThreadPoolExecutor(max(1, min(jobs, len(items)))) as pool:
        futures = [pool.submit(work, item) for item in items]
    return [None if isinstance(future.exception(), Stopped) else future.result() for future in futures]
