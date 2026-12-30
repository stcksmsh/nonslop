"""What the command line asks of the undo process: list, show, preview, undo, status, clean."""
from __future__ import annotations

import difflib
import functools
import glob
import hashlib
import os
import re
import shutil
import sqlite3
import time
from collections.abc import Iterator
from fnmatch import fnmatch

import undo_git
import undo_sqlite
from undo_databases import Change as DatabaseChange
from undo_databases import is_server_path, plan_text, server_name
from undo_plan import UNITS, Copy, Plan, Planner, Rules
from undo_restore import Restore, RestoreError, explain
from undo_steps import Recorder, history, ids_in
from undo_store import Change, Entry, Step, StoreError

SECRET_NAMES = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "id_ecdsa*", ".netrc",
                ".npmrc", ".pypirc", "credentials*", "*secret*")
DIFF_LIMIT = 1 << 20
COPY_FILES, COPY_BYTES = 2000, 200 << 20    # of versions that most likely are the agent's own
REBUILT = {"node_modules", "__pycache__", ".venv", "venv", "dist", "build", "target", ".cache", ".next", ".tox"}
PUSH = re.compile(r"\bgit(\s+-\S+(\s+[^-\s]\S*)?)*\s+push\b")
FAILURES = (RestoreError, StoreError, OSError, sqlite3.Error, undo_sqlite.Locked)


Move = tuple[str, Entry | None, Entry | None]


class Refused(Exception):
    """The request cannot be done; the text says why and what to do."""


def step_facts(step: Step, count: int) -> dict:
    return {"id": step.id, "session": step.session, "lane": step.lane, "tool": step.tool, "summary": step.summary,
            "started": step.started, "ended": step.ended, "state": step.state, "note": step.note, "changed": count,
            "target": step.target.partition("|")[0] if step.tool in ("undo", "redo") else ""}


def word(old: Entry | None, new: Entry | None) -> str:
    if old is None:
        return "created"
    if new is None:
        return "deleted"
    if old.kind == new.kind and old.content == new.content and old.size == new.size:
        return "permissions"
    return "changed"


class Operations:
    def __init__(self, recorder: Recorder, limits: dict) -> None:
        self.recorder, self.limits = recorder, limits
        self.store, self.tree = recorder.store, recorder.tree

    # reading

    def catch_up(self) -> int:
        return self.recorder.cut()

    def list(self, request: dict) -> dict:
        self.catch_up()
        counts = self.recorder.counts()
        steps = self.store.steps()
        live = {step.id for step in history(steps, counts).live}
        rows = [{**step_facts(step, counts.get(step.id, 0)), "undone": step.tool not in ("undo", "redo")
                 and bool(counts.get(step.id)) and step.id not in live}
                for step in steps if request.get("all") or counts.get(step.id) or step.note or step.state == "open"
                and step.tool not in ("undo", "redo")]
        limit = int(request.get("limit") or 0)
        return {"steps": rows[-limit:] if limit else rows, "total": len(steps), "hidden": len(steps) - len(rows),
                "root": self.recorder.root}

    def need_step(self, number: object) -> Step:
        step = self.store.step(int(str(number))) if str(number).isdigit() else None
        if step is None:
            first = self.store.steps("id=(SELECT MIN(id) FROM steps)")
            oldest = f" The oldest step kept is {first[0].id}." if first else " No step is recorded yet."
            raise Refused(f"there is no step {number}.{oldest} `nonslop undo list` shows them.")
        return step

    def show(self, request: dict) -> dict:
        self.catch_up()
        step = self.need_step(request.get("step"))
        rows: dict[str, list[Change]] = {}
        for change in self.store.changes_after(step.before, step.after):
            if step.id in ids_in(change.who):
                rows.setdefault(change.path, []).append(change)
        files, objects = [], 0
        for path, changes in sorted(rows.items()):
            old, new = self.store.entry(changes[0].old), self.store.entry(changes[-1].new)
            git = undo_git.split(path)
            if git and undo_git.is_object(git[1]):
                objects += 1
                continue
            item = {"path": path, "what": word(old, new), "size": new.size if new else old.size if old else 0,
                    "kind": (new or old).kind if new or old else "f",
                    "with": sorted(set().union(*(ids_in(change.who) for change in changes)) - {step.id})}
            if request.get("diff") and not git:
                item["diff"] = self.diff(path, old, new)
            files.append(item)
        return {"step": step_facts(step, len(rows)), "files": files, "git_objects": objects,
                "root": self.recorder.root}

    def diff(self, path: str, old: Entry | None, new: Entry | None) -> str:
        if any(fnmatch(os.path.basename(path).lower(), pattern) for pattern in SECRET_NAMES):
            return "(may hold secrets: content not shown)"
        texts = []
        for entry in (old, new):
            if entry is None or entry.kind == "d":
                texts.append("")
                continue
            if entry.kind == "l":
                texts.append(f"-> {os.fsdecode(entry.content)}\n")
                continue
            if entry.kind != "f" or entry.flaw or entry.size > DIFF_LIMIT:
                return "(content not shown)"
            data = self.store.read(entry)
            if b"\0" in data:
                return "(binary)"
            texts.append(data.decode("utf-8", errors="replace"))
        lines = difflib.unified_diff(texts[0].splitlines(), texts[1].splitlines(), "before", "after", lineterm="")
        return "\n".join(lines)

    def status(self, _request: dict) -> dict:
        self.catch_up()
        steps = self.store.steps()
        flaws: dict[str, list[str]] = {}
        for path, (entry, _, _) in self.tree.files.items():
            if entry.flaw and entry.kind != "d":
                flaws.setdefault(entry.flaw, []).append(path)
        return {"root": self.recorder.root, "store": self.store.directory, "bytes": self.store.size(),
                "limit": self.tree.limit, "files": len(self.tree.files), "roots": self.tree.roots,
                "watcher": self.tree.watcher.name, "unwatched": len(getattr(self.tree.watcher, "unwatched", ())),
                "steps": len(steps), "oldest": steps[0].started if steps else None,
                "flaws": {flaw: {"count": len(paths), "first": sorted(paths)[:5]} for flaw, paths in flaws.items()},
                "left_out": sorted(self.tree.left_out)[:20],
                "git_outside": undo_git.outside(self.recorder.root, self.tree.roots),
                "databases": self.recorder.databases.status(),
                "running": [run.id for run in self.recorder.running.values()], "pid": os.getpid()}

    # choosing

    def target(self, request: dict) -> tuple[Step, str]:
        """The step to go back before, and whether that is an undo or a redo."""
        wanted = str(request.get("to"))
        steps, counts = self.store.steps(), self.recorder.counts()
        past = history(steps, counts)
        if wanted == "last":
            if not past.live:
                noted = "".join(f"\n  step {step.id}: {step.note}" for step in steps if step.note)
                raise Refused("there is nothing to undo: no recorded step changed anything."
                              + (f" But not all is known:{noted}" if noted else ""))
            return past.live[-1], "undo"
        if wanted == "redo":
            if not past.undone:
                undos = [step for step in steps if step.tool == "undo"]
                changing = [step for step in steps if step.state == "done" and counts.get(step.id)]
                if changing and changing[-1].tool == "redo":
                    raise Refused("the last undo was taken back already. `nonslop undo last` undoes it again.")
                if undos:
                    raise Refused(f"new steps came after the last undo, and a redo would drop them. If you want that:"
                                  f" `nonslop undo to {undos[-1].id}`.")
                raise Refused("there is no undo to take back.")
            return past.undone[-1][0], "redo"
        return self.need_step(wanted), "undo"

    def scope(self, step: Step, request: dict) -> set[int]:
        """The steps that go. Another session's steps need the person's word."""
        later = [other for other in self.store.steps("id>=?", (step.id,))]
        counts = self.recorder.counts()
        ours = {other.id for other in later if other.session == step.session or other.tool in ("undo", "redo")}
        others = [other for other in later if other.id not in ours and counts.get(other.id)]
        if not others or request.get("sessions") == "one" or step.tool in ("undo", "redo"):
            return ours if request.get("sessions") == "one" else {other.id for other in later}
        if request.get("sessions") != "all":
            numbers = ", ".join(str(other.id) for other in others[-5:])
            raise Refused(f"another session changed things after step {step.id} (steps {numbers})."
                          " Add --only-session to keep its changes, or --all-sessions to undo them too.")
        return {other.id for other in later}

    @staticmethod
    def role(who: str, target: Step, scope: set[int], steps: dict[int, Step]) -> tuple[str, int]:
        """Whose a change is, seen from an undo of the steps in `scope`, and the step a message names for it. Only what
        a finished step of theirs did counts as the agent's."""
        numbers = ids_in(who)
        if not numbers:
            return "outside", 0
        if who[0] == "?":
            return "background", max(numbers)
        others = [n for n in numbers - scope if n not in steps or steps[n].session != target.session]
        ours = numbers & scope
        if others or not ours:
            return "other", max(others or numbers)
        if any(steps[n].tool in ("undo", "redo") for n in ours):
            return "back", max(ours)
        if who[0] == "=":
            return "sure", max(ours)
        return "ours" if any(steps[n].state == "done" for n in ours) else "unsure", max(ours)

    def plan(self, step: Step, request: dict) -> Plan:
        scope = self.scope(step, request)
        steps = {other.id: other for other in self.store.steps()}
        role_of = functools.cache(lambda who: self.role(who, step, scope, steps))

        @functools.cache
        def unused(path: str) -> bool:
            here, _ = undo_sqlite.users([path])
            return here is not None and here[path] == []

        only = [os.path.normpath(os.path.join(str(request.get("cwd") or self.recorder.root), path))
                for path in request.get("only") or []]
        planner = Planner(self.store, self.tree, step.before,
                          Rules(lambda change: role_of(change.who), unused, bool(request.get("everything")),
                                bool(request.get("databases"))))
        for path in only:
            if not any(known == path or known.startswith(path + os.sep) for known in planner.rows):
                raise Refused(f"{path} has not changed since step {step.id} began.")
        return planner.make(only)

    def refresh(self) -> None:
        """Before an undo nothing may be missed: every file is looked at, not only those with a change notice."""
        self.tree.sync(full=True)
        self.recorder.follow_worktrees()
        for path, entry in self.recorder.databases.look(wait=True):
            self.tree.note(path, entry)
        self.tree.cut(self.recorder.who)

    def preview(self, request: dict) -> dict:
        self.refresh()
        step, verb = self.target(request)
        plan = self.plan(step, request)
        self.store.commit()     # what the plan merged is kept, so that the undo finds the same
        return self.describe(step, verb, plan)

    def describe(self, step: Step, verb: str, plan: Plan) -> dict:
        seal = hashlib.sha256()
        actions = []
        for action in plan.actions:
            then = action.then and (action.then.kind, action.then.mode, action.then.content)
            # A database that an application is writing to is never twice the same; its state now is kept for a redo.
            unit = (action.then or action.now).kind in UNITS
            now = None if unit or action.now is None else action.now[1:]
            seal.update(repr((action.path, now, then)).encode("utf-8", "surrogateescape"))
            actions.append({"path": action.path, "what": {"created": "bring back", "deleted": "remove",
                                                          "permissions": "permissions", "changed": "change back"}
                            [word(action.now, action.then)], "kind": (action.then or action.now).kind,
                            "size": action.then.size if action.then else 0,
                            "whole": unit and action.now is not None})
        running = [run.id for run in self.recorder.running.values() if run.id != step.id]
        return {"verb": verb, "step": step_facts(step, self.recorder.counts().get(step.id, 0)), "actions": actions,
                "kept": plan.kept, "copies": [copy.path for copy in plan.copies if not copy.maybe],
                "trouble": plan.trouble, "seal": seal.hexdigest(), "running": running, "root": self.recorder.root,
                "warnings": self.warnings(step, verb, plan), "further": "" if actions else self.further(step, verb),
                "after": len(self.store.steps("id>? AND tool NOT IN ('undo','redo')", (step.id,)))}

    def warnings(self, step: Step, verb: str, plan: Plan) -> list[str]:
        """What a person would otherwise believe to be covered by this undo."""
        found = list(plan.notes)
        if verb == "undo":
            later = [other for other in self.store.steps("id>=?", (step.id,)) if other.tool not in ("undo", "redo")]
            found += [f"step {other.id}: {other.note}" for other in later if other.note]
            if not plan.notes:
                found += [f"step {other.id} ran `git push`: what it pushed stays on the server" for other in later
                          if PUSH.search(other.summary)]
        if where := undo_git.outside(self.recorder.root, self.tree.roots):
            found.append(f"git history is not covered: the repository {where} is outside the project")
        top = self.recorder.root + os.sep
        if out := sorted(path.removeprefix(top) for path in self.tree.left_out):
            more = f" and {len(out) - 5} more" if len(out) > 5 else ""
            found.append(f"not recorded, so not covered: {', '.join(out[:5])}{more} (too many files, not readable, or on"
                         " another disk)")
        return found

    def further(self, step: Step, verb: str) -> str:
        """The step before this one that changed something, where this one leaves nothing to do."""
        past = history(self.store.steps(), self.recorder.counts()).live
        before = [other.id for other in past if other.id < step.id]
        return str(before[-1]) if before and verb == "undo" else ""

    # doing

    def undo(self, request: dict) -> dict:
        self.refresh()
        step, verb = self.target(request)
        plan = self.plan(step, request)
        facts = self.describe(step, verb, plan)
        if request.get("seal") and request["seal"] != facts["seal"]:
            return {**facts, "changed_meanwhile": True}
        if plan.trouble and not request.get("force"):
            return {**facts, "refused": "some paths cannot be put back; --force does the rest"}
        if not plan.actions:
            return {**facts, "done": False}
        self.no_git_running(plan)
        started = time.monotonic()
        paths = [action.path for action in plan.actions if is_server_path(action.path)]
        files: dict[str, undo_sqlite.Grip] = {}
        try:
            notes = self.hold_files(plan, files)
            with self.recorder.databases.hold(paths, bool(request.get("force"))) as change:
                news = change.news() + self.file_news(files)
                if news:    # written since the plan: it goes into the ledger first, so that a redo brings it back
                    for path, image in news:
                        self.tree.note(path, image)
                    self.tree.cut(self.recorder.who)
                    plan = self.plan(step, request)
                    facts = self.describe(step, verb, plan)
                    if not plan.actions:
                        return {**facts, "done": False}
                facts.update(self.carry_out(plan, step, verb, request, change, files))
                facts["notes"] = notes + facts["notes"]
        except (RestoreError, undo_sqlite.Locked, sqlite3.Error) as error:     # it cannot be reached or does not let go
            self.tree.noticed = None
            raise Refused(f"nothing was undone: {explain(error)}. Everything is as it was before.") from error
        finally:
            for grip in files.values():
                grip.close()
        return {**facts, "done": True, "seconds": time.monotonic() - started}

    def hold_files(self, plan: Plan, grips: dict[str, undo_sqlite.Grip]) -> list[str]:
        """Keeps writers out of the SQLite files that programs have open; returns what to say about the others."""
        some = [a for a in plan.actions if "q" in (a.now and a.now.kind, a.then and a.then.kind)
                and word(a.now, a.then) != "permissions"]
        here, orphans = undo_sqlite.users([action.path for action in some]) if some else ({}, {})
        notes = []
        for action in some:
            who = None if here is None else here[action.path]
            if action.now and action.then and action.now.kind == action.then.kind and who != []:
                try:
                    grips[action.path] = undo_sqlite.Grip(action.path, self.store.read(action.then))
                except undo_sqlite.Locked as error:
                    raise RestoreError(f"{action.path} is in use ({explain(error)})") from error
            elif who:
                notes.append(f"{', '.join(who)} has {action.path} open and may need a restart")
            if orphans.get(action.path):
                notes.append(f"{', '.join(orphans[action.path])} still has the deleted {action.path} open: restart it"
                             " so that it sees the restored one")
        return notes

    def file_news(self, grips: dict[str, undo_sqlite.Grip]) -> list[tuple[str, Entry]]:
        """What programs wrote to SQLite files between the plan and the moment they were kept out."""
        news = []
        for path, grip in grips.items():
            known = self.tree.current(path)
            if known.flaw or not undo_sqlite.alike(self.store.read(known), grip.now):
                news.append((path, self.tree.make(path, os.stat(path), "q", self.store.put(grip.now),
                                                  size=len(grip.now))))
        return news

    def carry_out(self, plan: Plan, step: Step, verb: str, request: dict, change: DatabaseChange,
                  files: dict[str, undo_sqlite.Grip]) -> dict:
        """All of it, or none: files, then databases, then one ledger commit that makes the undo count."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        moves = [(a.path, a.now, a.then) for a in plan.actions if not is_server_path(a.path)]
        servers = [(a.path, a.now, a.then) for a in plan.actions if is_server_path(a.path)]
        gone = [] if request.get("only") else sorted(self.scope(step, request)) if verb == "undo" else [step.id]
        number, restore, folder = 0, None, ""
        try:
            self.store.begin()
            number = self.store.add_step("", self.recorder.root, verb, "", f"{verb} of step {step.id}",
                                         f"{step.id}|{','.join(map(str, gone))}", self.store.last_point())
            self.store.set("undo_databases", plan_text(servers) if servers else "")
            folder = os.path.join(self.store.directory, "saved", f"{stamp}-step{number}")
            saved = self.save_copies([copy for copy in plan.copies if not copy.maybe], folder)
            replaced = self.save_replaced([copy for copy in plan.copies if copy.maybe], folder)
            self.store.commit_to_disk()
            change.prepare(servers)
            remade = {path for path, now, then in moves if now is None or then is None}
            changing = {path for path, _, _ in moves}
            restore = Restore(self.store, lambda path: self.stage_for(path, remade), f"{stamp}-{number}", number, folder,
                              lambda path: self.tree.files[path][2] if path in self.tree.files else 0,
                              {path: grip for path, grip in files.items() if path in changing})
            restore.run(moves, self.linked(moves), change.commit)
            self.settle(number, moves, change.results())
        except FAILURES as error:
            raise Refused(self.fall_back(error, number, restore, change, folder)) from error
        self.store.commit_to_disk()     # until the ledger surely has the undo, a power cut needs what was set aside
        notes = restore.sweep()
        return {"saved": saved, "replaced": replaced, "number": number, "notes": notes + change.notes + self.check_refs(plan)}

    def settle(self, number: int, moves: list[Move], servers: dict[str, Entry | None]) -> None:
        for path, _, then in moves:
            self.adopt(path, then)
        for path, entry in servers.items():
            self.tree.note(path, entry)
        self.tree.collect()
        self.recorder.follow_worktrees()
        moved = {path for path, _, _ in moves} | set(servers)
        who = self.recorder.who

        def closing(point: int) -> None:
            self.store.close_step(number, point, "done")
            self.store.set("undo_databases", "")

        self.tree.cut(lambda path, old, new: f"={number}" if path in moved else who(path, old, new), closing)

    def fall_back(self, error: BaseException, number: int, restore: Restore | None, change: DatabaseChange,
                  folder: str) -> str:
        """Takes everything back; returns what to tell the person."""
        change.revert(folder)
        left = [f"the database {name}" for name in change.failed]
        try:
            if restore is not None:
                left += restore.take_back()
        except FAILURES as trouble:
            left.append(explain(trouble))
        self.tree.abandon()
        self.store.begin()
        self.store.db.execute("DELETE FROM steps WHERE id=?", (number,))
        self.store.set("undo_databases", "")
        self.store.commit()
        if left:
            return (f"the undo failed ({explain(error)}). Everything is back to before it, except:\n  "
                    + "\n  ".join(left))
        return f"nothing was undone: {explain(error)}. Everything is as it was before."

    def no_git_running(self, plan: Plan) -> None:
        folders = {git[0] for action in plan.actions if (git := undo_git.split(action.path))}
        for folder in folders:
            for name in ("index.lock", "HEAD.lock"):
                lock = os.path.join(folder, name)
                if os.path.exists(lock):
                    raise Refused(f"git is at work here: {lock} exists. Try again when it is done; if no git command"
                                  " is running, the file is a leftover and can be deleted.")

    def save_replaced(self, copies: list[Copy], folder: str) -> dict:
        """What commands of the agent wrote may hold an edit of a person at the same moment. As much as is reasonable is
        put next to the other copies; all of it is in the store."""
        copies.sort(key=lambda copy: (not REBUILT.isdisjoint(copy.path.split(os.sep)), copy.entry.size))
        chosen, size = [], 0
        for copy in copies[:COPY_FILES]:
            size += copy.entry.size
            if size > COPY_BYTES:
                break
            chosen.append(copy)
        self.save_copies(chosen, folder)
        return {"count": len(chosen), "left": len(copies) - len(chosen), "folder": folder}

    def save_copies(self, copies: list[Copy], folder: str) -> list[dict]:
        """Every version that will not be in place afterwards, where a person can find it."""
        saved = []
        for copy in copies:
            root = max((top for top in self.tree.roots if copy.path.startswith(top + os.sep)), key=len, default="")
            name = server_name(copy.path) if is_server_path(copy.path) else os.path.relpath(copy.path, root or os.sep)
            target = first = os.path.join(folder, copy.label, name)
            number = 1
            while glob.glob(glob.escape(target) + "*" if is_server_path(copy.path) else glob.escape(target)):
                number += 1
                target = f"{first}.{number}"
            if is_server_path(copy.path):
                target = self.recorder.databases.export(copy.entry, target)
            else:
                try:
                    os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
                except (FileExistsError, NotADirectoryError):   # it was a file once and a folder at another time
                    target = os.path.join(folder, f"{copy.label}-{len(saved)}", name)
                    os.makedirs(os.path.dirname(target), mode=0o700)
                if copy.entry.kind == "l":
                    os.symlink(os.fsdecode(copy.entry.content), target)
                else:
                    with open(target, "wb") as handle:
                        handle.writelines(self.store.pieces(copy.entry.content))
            saved.append({"path": copy.path, "copy": target, "label": copy.label})
        return saved

    def stage_for(self, path: str, remade: set[str]) -> str:
        top = max((top for top in self.tree.roots if path == top or path.startswith(top + os.sep)), key=len,
                  default=os.path.dirname(path))
        if path == top or top in remade:
            top = os.path.dirname(top)
        while not os.path.isdir(top):
            top = os.path.dirname(top)
        return top

    def linked(self, moves: list[Move]) -> dict[tuple[str, bytes], str]:
        wanted = {(then.link, then.content) for _, _, then in moves if then is not None and then.link}
        if not wanted:
            return {}
        moving = {path for path, _, _ in moves}
        return {(entry.link, entry.content): path for path, (entry, _, _) in self.tree.files.items()
                if entry.link and (entry.link, entry.content) in wanted and path not in moving}

    def adopt(self, path: str, entry: Entry | None) -> None:
        """Takes a restored path into the index without reading it again."""
        try:
            info = os.lstat(path)
        except OSError:
            self.tree.gone(path)
            return
        if entry is None or entry.kind == "q":
            self.tree.look(path)
            return
        self.tree.note(path, entry, info.st_ino, info.st_ctime_ns if entry.kind != "d" else 0)

    def check_refs(self, plan: Plan) -> list[str]:
        """Says so when a branch now points at a commit that is not there."""
        notes = []
        for action in plan.actions:
            git = undo_git.split(action.path)
            if git is None or action.then is None or action.then.kind != "f" or not re.match(
                    r"(modules/.+/)?refs/(heads|tags)/", git[1]):
                continue
            sha = self.store.read(action.then).strip().decode("ascii", "replace")
            loose = os.path.join(git[0], "objects", sha[:2], sha[2:])
            packs = os.path.join(git[0], "objects", "pack")
            if not os.path.exists(loose) and not (os.path.isdir(packs) and os.listdir(packs)):
                notes.append(f"{git[1]} points at {sha[:12]}, which this repository does not have")
        return notes

    # cleanup

    def clean(self, request: dict) -> dict:
        """Forgets old steps. With `everything` the whole history goes; the present state is recorded anew."""
        self.catch_up()
        before = self.store.size()
        steps = self.store.steps()
        if request.get("everything"):
            point = self.store.last_point()
        else:
            days = float(request.get("days") or self.limits["keep_days"])
            old = [step for step in steps if step.started >= time.time() - days * 86400]
            point = old[0].before if old else self.store.last_point()
        dropped = self.forget(point)
        if request.get("everything"):
            shutil.rmtree(os.path.join(self.store.directory, "saved"), ignore_errors=True)
        else:
            self.drop_copies(time.time() - days * 86400)
        self.pack_all()
        return {"dropped": dropped, "freed": max(0, before - self.store.size()), "bytes": self.store.size(),
                "left": len(self.store.steps())}

    def forget(self, point: int) -> int:
        """Steps that still run keep their beginning."""
        running = [run.id for run in self.recorder.running.values()]
        point = min([point, *(step.before for step in self.store.steps() if step.id in running)])
        self.store.begin()
        dropped = self.store.forget_until(point)
        self.store.commit()
        self.sweep()
        return dropped

    def sweep(self) -> int:
        """Entries that only the memory of this process knows must be written before the unused ones are dropped."""
        self.catch_up()
        self.store.begin()
        free = self.store.sweep()
        self.store.commit()
        self.tree.stored = sum(self.store.segments().values())
        return free

    def pack_all(self) -> None:
        while self.store.compact_one(0.02):
            pass
        self.store.shrink()

    def drop_old(self) -> Iterator[None]:
        """Once a day: what is older than keep_days goes, and its bytes with it, for there can be secrets among them."""
        now = time.time()
        if now - float(self.store.get("aged", "0")) < 86400:
            return
        old = now - self.limits["keep_days"] * 86400
        steps = self.store.steps()
        if steps and steps[0].started < old:
            fresh = next((step for step in steps if step.started >= old), None)
            self.forget(fresh.before if fresh else self.store.last_point())
            yield
        while self.store.compact_one(1e-9):
            yield
        self.drop_copies(old)
        self.store.begin()
        self.store.db.execute("DELETE FROM holds WHERE at<?", (old,))
        self.store.set("aged", str(now))
        self.store.commit()

    def drop_copies(self, old: float) -> None:
        for folder in glob.glob(os.path.join(glob.escape(self.store.directory), "saved", "*")):
            if os.lstat(folder).st_mtime < old:
                shutil.rmtree(folder, ignore_errors=True)

    def keep_within_limits(self) -> Iterator[None]:
        """Drops the oldest steps until age and size are within the limits. It pauses after every piece of work, so
        that a hook does not wait for the whole of it."""
        yield from self.drop_old()
        if self.store.size() > self.tree.limit:
            self.sweep()
            yield
            while self.store.compact_one(0.2):
                yield
        while self.store.size() > 0.9 * self.tree.limit:
            steps = self.store.steps("state<>'open'")
            if len(steps) < 2:
                break
            self.forget(steps[max(1, len(steps) // 4)].before)
            yield
            while self.store.compact_one(0.2):
                yield
        self.tree.stored = sum(self.store.segments().values())
        self.store.shrink()
