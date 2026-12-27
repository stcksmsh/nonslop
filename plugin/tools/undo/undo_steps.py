"""Records steps: what each tool call changed, and which changes came from somebody else.

The hook before a tool call closes the interval in which nothing of the agent's ran, the hook after it closes the
interval in which the call ran. So a change belongs to the calls that were running, or to a person when none was.
"""
from __future__ import annotations

import os
import re
import time
import tomllib
from dataclasses import dataclass, field

import undo_git
from undo_client import checkout_of, under
from undo_databases import Databases
from undo_store import Entry, Step, Store
from undo_tree import Tree

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
READ_SECONDS = 4.0      # how long a hook may wait for contents to be copied; the rest is copied afterwards
FOREGROUND_ENDS = 3600
OWNERSHIP_ENDS = 6 * 3600
SUMMARY = 2000
DEFAULTS = {"enabled": True, "store_gb": 5.0, "max_file_mb": 256, "max_files": 300_000, "keep_days": 30,
            "exclude": [], "extra": [], "databases": True, "database_mb": 512, "hold": True}


def read_config(root: str) -> tuple[dict, str]:
    """The [undo] table over the defaults, and what is wrong with it: a bad value must not stop checkpoints."""
    config, wrong = dict(DEFAULTS), []
    try:
        with open(os.path.join(root, ".nonslop.toml"), "rb") as handle:
            table = tomllib.load(handle).get("undo", {})
    except FileNotFoundError:
        return config, ""
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        return config, f".nonslop.toml cannot be read ({error}); undo uses its defaults"
    for key, value in (table.items() if isinstance(table, dict) else ()):
        default = DEFAULTS.get(key)
        if key == "databases" and isinstance(value, (bool, list)):
            config[key] = value
        elif isinstance(default, bool) and isinstance(value, bool):
            config[key] = value
        elif isinstance(default, (int, float)) and not isinstance(default, bool) and not isinstance(value, bool) \
                and isinstance(value, (int, float)) and value > 0:
            config[key] = value
        elif isinstance(default, list) and isinstance(value, list) and all(isinstance(v, str) for v in value):
            config[key] = value
        else:
            wrong.append(key)
    return config, f"[undo] in .nonslop.toml: ignored {', '.join(wrong)}" if wrong else ""


def machine_started() -> float:
    """When the computer was started; the clocks named here also count the time it slept."""
    if hasattr(time, "clock_gettime"):
        return time.time() - time.clock_gettime(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))
    return time.time() - time.monotonic()


@dataclass
class Running:
    """A tool call between its two hooks."""
    id: int
    use_id: str
    session: str
    agent: str
    lane: str
    tool: str
    targets: tuple[str, ...]    # for edit tools: the only paths that are theirs
    started: float
    background: bool = False
    text: str = ""              # the command as written
    trees: frozenset[str] | None = None     # the checkouts there were when it began; None when not known any more


@dataclass
class Recorder:
    store: Store
    tree: Tree
    root: str
    databases: Databases
    running: dict[str, Running] = field(default_factory=dict)
    interrupted: bool = False   # while closing calls that never reported back
    trees: dict[str, str] = field(default_factory=dict)     # the repository's other checkouts, as undo_git finds them

    restarted: bool = False     # the calls in `running` ended with the computer they ran on

    def __post_init__(self) -> None:
        started = machine_started()
        for step in self.store.steps("state IN ('open','background')"):
            if step.tool in ("undo", "redo"):
                continue
            if time.time() - step.started > OWNERSHIP_ENDS:
                self.store.begin()
                self.store.close_step(step.id, self.store.last_point(),
                                      "done" if step.state == "background" else "stopped")
                self.store.commit()
                continue
            self.restarted = self.restarted or step.started < started - 5   # clocks may have been set meanwhile
            targets = tuple(filter(None, step.target.split("\0"))) if step.tool in EDIT_TOOLS else ()
            self.running[step.use_id or f"step{step.id}"] = Running(
                step.id, step.use_id, step.session, "", step.lane, step.tool, targets, step.started,
                step.state == "background", step.summary)

    # whose change it is

    def who(self, path: str, _old: Entry | None, new: Entry | None) -> str:
        # A call without an end after this long belongs to a session that died: a person's edits must not become its own.
        for run in self.running.values():
            run.background = run.background or time.time() - run.started > FOREGROUND_ENDS
        owners = [run for run in self.running.values() if not run.background]
        editors = [run for run in owners if run.targets and any(
            path == target or (new is not None and new.kind == "d" and target.startswith(path + os.sep))
            for target in run.targets)]
        shells = editors or [run for run in owners if not run.targets]
        if not shells:
            waiting = [str(run.id) for run in self.running.values() if run.background]
            return "?" + ",".join(waiting) if waiting else ""
        if not editors and len(shells) > 1:
            shells = self.nearest(path, shells)
        if not editors and self.trees:
            home = self.home(path)
            near = [run for run in shells if home in (None, run.lane) or self.reaches(run, home, path)]
            if not near:
                # Somebody else at work in another checkout of the repository. Taking it for the command's would undo
                # their work; `?` only brings back what is gone.
                return "?" + ",".join(str(run.id) for run in shells)
            shells = near
        return ("!" if self.interrupted else "") + ",".join(str(run.id) for run in sorted(shells, key=lambda r: r.id))

    def home(self, path: str) -> str | None:
        """The checkout a path belongs to; None for what all of them share."""
        everywhere = {self.root, *self.trees}
        if path.startswith(os.path.join(self.root, ".git") + os.sep):
            return undo_git.lane_of(path, self.root, self.trees, everywhere)
        return max((top for top in everywhere if under(path, top)), key=len, default=None)

    def reaches(self, run: Running, home: str, path: str) -> bool:
        """Whether a command that runs in one checkout may have changed another one: it made it, or it names it."""
        if home != self.root and run.trees is not None and home not in run.trees:
            return True
        text = run.text
        for tree in sorted({*self.trees, run.lane} - {home, self.root}, key=len, reverse=True):
            text = re.sub(rf"\S*(?<![\w-]){re.escape(os.path.basename(tree))}(?![\w-])", " ", text)
        if home in text or home == self.root and ".." in text:
            return True
        if home != self.root and re.search(rf"(?<![\w-]){re.escape(os.path.basename(home))}(?![\w-])|worktree", text):
            return True
        branch = path.partition(os.sep + os.path.join("refs", "heads") + os.sep)[2]
        return bool(branch) and re.search(rf"(?<![\w/-]){re.escape(branch)}(?![\w/-])", text) is not None

    def nearest(self, path: str, shells: list[Running]) -> list[Running]:
        """Of several calls running at once, those whose checkout the path is in."""
        lanes = {run.lane for run in shells}
        if len(lanes) == 1:
            return shells
        if path.startswith(os.path.join(self.root, ".git") + os.sep):
            lane = undo_git.lane_of(path, self.root, self.trees, lanes)
        else:
            around = [lane for lane in lanes if path.startswith(lane + os.sep) and os.path.isdir(lane)]
            lane = max(around, key=len, default=None)
        return [run for run in shells if run.lane == lane] or shells

    # hooks

    def cut(self) -> int:
        """Records everything that changed up to this moment, databases included."""
        if self.restarted:
            self.restarted = False
            self.end([*self.running.values()])
        self.tree.sync(READ_SECONDS)
        self.follow_worktrees()
        for path, entry in self.databases.look():
            self.tree.note(path, entry)
        return self.tree.cut(self.who)

    def follow_worktrees(self) -> None:
        """Watches every worktree of the repository, also one that was just added outside the project folder."""
        if self.root not in self.tree.roots:
            return
        marker = os.path.join(self.root, ".git", "worktrees")
        if marker not in self.tree.files:
            self.trees = {}
            return
        self.trees = undo_git.linked_worktrees(self.root)
        added = [folder for folder in self.trees
                 if os.path.isdir(folder) and self.tree.add_root(folder)]
        if added:
            self.tree.sync(READ_SECONDS)

    def before(self, payload: dict) -> int:
        """The hook before a tool call; returns the number of the new step."""
        tool = str(payload.get("tool_name") or "")
        given = payload.get("tool_input")
        given = given if isinstance(given, dict) else {}
        cwd = os.path.realpath(str(payload.get("cwd") or self.root))
        lane = (checkout_of(cwd) or (self.root,))[0]
        if not self.tree.covers(lane) and self.lane_belongs(lane):
            self.tree.add_root(lane)
        targets: tuple[str, ...] = ()
        if tool in EDIT_TOOLS:
            name = str(given.get("file_path") or given.get("notebook_path") or "")
            if name:
                path = os.path.normpath(os.path.join(cwd, name))
                targets = tuple(dict.fromkeys((path, os.path.realpath(path))))
                for target in targets:
                    if not self.tree.covers(target) and not target.startswith(tuple(self.tree.hidden)):
                        self.tree.loose.add(target)
        point = self.cut()
        agent, session = str(payload.get("agent_id") or ""), str(payload.get("session_id") or "")
        summary = str(given.get("command") or (targets[0] if targets else "") or given.get("description") or "")
        self.store.begin()
        step = self.store.add_step(session, lane, tool, str(payload.get("tool_use_id") or ""), summary[:SUMMARY],
                                   "\0".join(targets), point)
        self.store.commit()
        use_id = str(payload.get("tool_use_id") or f"step{step}")
        self.running[use_id] = Running(step, use_id, session, agent, lane, tool, targets, time.time(), text=summary,
                                       trees=frozenset(self.trees))
        return step

    def lane_belongs(self, lane: str) -> bool:
        found = checkout_of(lane)
        return found is not None and found[1] == self.root

    def after(self, payload: dict) -> None:
        run = self.running.get(str(payload.get("tool_use_id") or ""))
        if run is None:
            return
        point = self.cut()
        given = payload.get("tool_input")
        if isinstance(given, dict) and given.get("run_in_background"):
            run.background = True
            self.close(run, point, "background")
            return
        del self.running[run.use_id]
        self.close(run, point, "done")

    def close(self, run: Running, point: int, state: str) -> None:
        self.store.begin()
        self.store.close_step(run.id, point, state)
        self.store.commit()

    def stopped(self, payload: dict) -> None:
        """The turn is over: calls of this agent that never reported back were denied or cancelled."""
        session, agent = str(payload.get("session_id") or ""), str(payload.get("agent_id") or "")
        ends = payload.get("hook_event_name") == "SessionEnd"
        over = [run for run in self.running.values()
                if run.session == session and (ends or (run.agent == agent and not run.background))]
        if over:
            self.end(over)

    def end(self, over: list[Running]) -> None:
        """Closes calls that will never report back; what changed since is theirs, but not for certain."""
        self.interrupted = any(not run.background for run in over)
        try:
            point = self.cut()
        finally:
            self.interrupted = False
        for run in over:
            self.running = {key: value for key, value in self.running.items() if value is not run}
            self.close(run, point, "done" if run.background else "stopped")

    # what the steps add up to

    def counts(self) -> dict[int, int]:
        """How many paths each step changed."""
        found: dict[int, int] = {}
        with self.store.lock:
            rows = self.store.db.execute("SELECT who,COUNT(*) FROM changes WHERE who<>'' GROUP BY who").fetchall()
        for who, count in rows:
            for step in ids_in(who):
                found[step] = found.get(step, 0) + count
        return found


def ids_in(who: str) -> set[int]:
    return {int(part) for part in who.lstrip("!?").split(",") if part}


@dataclass
class History:
    """The steps that are in effect now, and the undos that a redo can take back."""
    live: list[Step] = field(default_factory=list)
    undone: list[tuple[Step, list[Step]]] = field(default_factory=list)


def history(steps: list[Step], changed: dict[int, int]) -> History:
    found = History()
    for step in steps:
        if step.tool in ("undo", "redo") and step.state != "done":
            continue  # it is under way, or was cut off and taken back
        if step.tool == "undo":
            # Its target is `step|steps it took back`: an undo of a few files leaves the steps in effect.
            gone = ids_in(step.target.partition("|")[2])
            removed = [other for other in found.live if other.id in gone]
            found.live = [other for other in found.live if other not in removed]
            found.undone.append((step, removed))
        elif step.tool == "redo":
            taken = int(step.target.partition("|")[0])
            for index, (undo, removed) in enumerate(found.undone):
                if undo.id == taken:
                    found.live = sorted(found.live + removed)
                    del found.undone[index:]
                    break
        elif changed.get(step.id):
            found.live.append(step)
            found.undone.clear()
    return found
