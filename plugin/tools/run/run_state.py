"""What `nonslop run` remembers: one folder per run under the main checkout's scratch, `nonslop/run/<id>/`.

state.json holds the whole run and is replaced at every step, so a run that was killed goes on from its
last step. calls.jsonl gets one line when a model call starts and one when it ends, and is only ever appended
to: the money is spent whatever happens to the run afterwards.
"""

import contextlib
import json
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: two processes on one run are then not kept apart
    fcntl = None

from nonslop_config import read_json, state_dir, write_json


class Busy(Exception):
    """Another process is working on this run."""


class Run:
    def __init__(self, folder: Path, data: dict) -> None:
        self.folder, self.data = folder, data

    @property
    def id(self) -> str:
        return self.folder.name

    @property
    def mark(self) -> str:
        """Tells its programs from any other's: two repositories can each have a run of the same id."""
        return str(self.folder.resolve())

    def save(self) -> None:
        self.data["updated"] = int(time.time())
        write_json(self.folder / "state.json", self.data)

    def _append(self, line: dict) -> None:
        with open(self.folder / "calls.jsonl", "ab+") as handle:
            if handle.tell():  # a line cut short by a crash must not swallow this one
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    handle.write(b"\n")
            handle.write(json.dumps({"ts": int(time.time()), **line}).encode() + b"\n")
            handle.flush()
            os.fsync(handle.fileno())

    def start_call(self, **call: object) -> int:
        number = max((line.get("call", 0) for line in self._lines()), default=0) + 1
        self._append({"call": number, "event": "start", **call})
        return number

    def end_call(self, number: int, **result: object) -> None:
        self._append({"call": number, "event": "end", **result})

    def _lines(self) -> list[dict]:
        path, out = self.folder / "calls.jsonl", []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if path.is_file() else ():
            with contextlib.suppress(json.JSONDecodeError):
                out.append(json.loads(line))
        return [line for line in out if isinstance(line, dict)]

    def calls(self) -> list[dict]:
        """One entry per call. One that never ended, or named no price, has no `cost_usd`: it cost up to its `cap_usd`."""
        found: dict[int, dict] = {}
        for line in self._lines():
            found.setdefault(line.get("call", 0), {}).update({k: v for k, v in line.items() if k != "event"})
        return list(found.values())

    def spent(self) -> float:
        """What the calls cost at most, those still going on included."""
        return sum(map(price, self.calls()))

    @contextlib.contextmanager
    def held(self) -> Iterator[None]:
        """The system lets go of the lock when the process dies, so a crash leaves nothing to clean up."""
        with open(self.folder / "lock", "a", encoding="utf-8") as handle:
            if fcntl:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise Busy(f"run {self.id} is being worked on by another process") from None
            yield


def price(call: dict) -> float:
    return call.get("cost_usd") or call.get("cap_usd") or 0.0


def runs_dir(config: dict, main: Path) -> Path:
    return state_dir(config, main) / "run"


def slug(text: str, limit: int = 40) -> str:
    words = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return words if len(words) <= limit else words[:limit + 1].rsplit("-", 1)[0][:limit].strip("-")


def create(config: dict, main: Path, data: dict) -> Run:
    base = time.strftime("%Y%m%d-%H%M%S") + "-" + (slug(data["title"], 30) or "run")
    for number in range(1, 100):
        folder = runs_dir(config, main) / (base if number == 1 else f"{base}-{number}")
        try:
            folder.mkdir(parents=True)
        except FileExistsError:
            continue
        run = Run(folder, {**data, "created": time.time()})
        run.save()
        return run
    raise OSError(f"no free run folder at {base}")


def load_all(config: dict, main: Path) -> list[Run]:
    """Every run, oldest first."""
    found = [Run(path.parent, read_json(path)) for path in runs_dir(config, main).glob("*/state.json")]
    return sorted((run for run in found if run.data), key=lambda run: (run.data.get("created", 0), run.id))


def totals(calls: list[dict]) -> dict:
    """Cost, calls, turns and tokens, together and per role and per change."""
    def add(rows: list[dict]) -> dict:
        return {"calls": len(rows), "cost_usd": round(sum(r.get("cost_usd") or 0 for r in rows), 6),
                "turns": sum(r.get("turns") or 0 for r in rows),
                "input_tokens": sum(r.get("input_tokens") or 0 for r in rows),
                "output_tokens": sum(r.get("output_tokens") or 0 for r in rows),
                "at_most_usd": round(sum(map(price, rows)), 6),
                "calls_without_a_price": sum(not r.get("cost_usd") for r in rows)}

    def by(key: str) -> dict:
        names = dict.fromkeys(str(call.get(key) or "") for call in calls)
        return {name or "whole run": add([c for c in calls if str(c.get(key) or "") == name]) for name in names}

    return {**add(calls), "by_role": by("role"), "by_change": by("slice")}
