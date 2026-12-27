"""What a review keeps on disk so that it can be continued, and its limits: money, time, the user's Ctrl-C."""
import fcntl
import hashlib
import importlib
import json
import os
import sys
import threading
import time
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
    """Every model call of a review goes through `ask`, which keeps answers, counts their cost and ends at the limits."""

    def __init__(self, folder: Path, cap_usd: float, minutes: float | None, model_name: str | None) -> None:
        self.folder, self.cap, self.minutes = folder, cap_usd, minutes
        self.model = model_name or os.environ.get("NONSLOP_MODEL")
        self.began = time.monotonic()
        self.stopping = ""
        self.used_up = ""  # set when a call was refused because the money is spent
        self._change = threading.Condition()
        self._held = 0.0
        self.entries: list[dict] = []
        with suppress(OSError):
            lines = (folder / "spent.jsonl").read_text(encoding="utf-8").splitlines()
            self.entries = [json.loads(line) for line in lines]
        self._earlier = len(self.entries)

    @property
    def spent(self) -> float:
        return sum(entry["usd"] for entry in self.entries)

    def report(self) -> dict:
        stages: dict[str, float] = {}
        for entry in self.entries:
            stages[entry["stage"]] = stages.get(entry["stage"], 0.0) + entry["usd"]
        return {"usd": round(self.spent, 4), "this_run_usd": round(sum(e["usd"] for e in self.entries[self._earlier:]), 4),
                "input_tokens": sum(e["input"] for e in self.entries),
                "output_tokens": sum(e["output"] for e in self.entries), "model_calls": len(self.entries),
                "by_stage": {name: round(usd, 4) for name, usd in stages.items()}}

    def seconds_left(self) -> float:
        """Time a step may still take. Raises Stopped when there is none."""
        if self.stopping:
            raise Stopped(self.stopping)
        left = float("inf") if self.minutes is None else self.began + self.minutes * 60 - time.monotonic()
        if left <= 0:
            raise Stopped(f"the time limit of {self.minutes:g} minutes was reached")
        return left

    def stop(self, why: str) -> None:
        with self._change:
            self.stopping = self.stopping or why
            self._change.notify_all()

    @contextmanager
    def _reserved(self, most: float) -> Iterator[float]:
        """Sets money aside for one call, so that calls running side by side cannot pass the cap together."""
        with self._change:
            while True:
                self.seconds_left()
                left = self.cap - self.spent - self._held
                if left >= most / 4:  # less than that would be spent for nothing
                    break
                if self._held <= 0:
                    self.used_up = f"the spending limit of ${self.cap:g} was reached"
                    raise Stopped(self.used_up)
                self._change.wait(5)
            grant = min(most, left)
            self._held += grant
        try:
            yield grant
        finally:
            with self._change:
                self._held -= grant
                self._change.notify_all()

    def _record(self, stage: str, answer: model.Answer) -> None:
        entry = {"stage": stage, "usd": answer.cost_usd, "input": answer.input_tokens, "output": answer.output_tokens}
        with self._change:
            self.entries.append(entry)
            with (self.folder / "spent.jsonl").open("a", encoding="utf-8") as ledger:
                ledger.write(json.dumps(entry) + "\n")

    def _once(self, stage: str, prompt: str, most: float, **options) -> model.Answer:
        with self._reserved(most) as grant:
            try:
                answer = model.ask(prompt, max_usd=grant, timeout=min(1800, self.seconds_left()), keep_session=True,
                                   model=self.model, **options)
            except model.ModelError as e:
                if e.answer:
                    self._record(stage, e.answer)
                self.seconds_left()  # a call cut off by a limit is no failure of the model
                raise
            self._record(stage, answer)
            return answer

    def ask(self, stage: str, prompt: str, *, cwd: Path, schema: dict, most: float, tools: tuple[str, ...] = (),
            max_turns: int = 60, resume: str | None = None) -> model.Answer:
        """One model call that may cost `most` dollars. Raises Stopped, Fatal, or ModelError when only this call failed."""
        kept = self.folder / "calls" / f"{digest(stage, prompt, schema, tools, self.model, resume)}.json"
        if found := read_json(kept):
            return model.Answer(**found)
        options = {"cwd": cwd, "tools": list(tools), "schema": schema}
        tries = 0
        while True:
            try:
                answer = self._once(stage, prompt, most, max_turns=max_turns, resume=resume, **options)
                break
            except model.ModelUnusable as e:
                self.stop(str(e))
                raise Fatal(str(e)) from None
            except model.UsageLimit as e:
                self.stop(f"Claude's usage limit was reached: {e}")
                raise Stopped(self.stopping) from None
            except model.ModelError as e:
                if e.answer and e.answer.session_id:  # it worked and did not finish: ask for what it has
                    answer = self._once(stage, WRAP_UP, max(most / 4, 0.2), max_turns=4, resume=e.answer.session_id,
                                        **options)
                    break
                tries += 1
                if tries == 3:
                    raise
                time.sleep(5 * tries)
        write_json(kept, asdict(answer))
        return answer


def in_parallel(work: Callable, items: list, jobs: int) -> list:
    """`work` on every item, results in the items' order. One that was Stopped gives None; any other error is raised
    when all have ended."""
    with ThreadPoolExecutor(max(1, min(jobs, len(items)))) as pool:
        futures = [pool.submit(work, item) for item in items]
    return [None if isinstance(future.exception(), Stopped) else future.result() for future in futures]
