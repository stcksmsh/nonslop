"""What the command line asks of the undo process: list, show, preview, undo, status, clean."""
from __future__ import annotations

import difflib
import hashlib
import os
import re
import shutil
import time
from fnmatch import fnmatch

import undo_git
from undo_databases import is_server_path, server_name
from undo_plan import Plan, Planner
from undo_restore import Restore, RestoreError, dress
from undo_steps import Recorder, history, ids_in
from undo_store import ABSENT, Change, Entry, Step, StoreError

SECRET_NAMES = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "id_ecdsa*", ".netrc",
                ".npmrc", ".pypirc", "credentials*", "*secret*")
DIFF_LIMIT = 1 << 20
ACTIVE = 600.0


class Refused(Exception):
    """The request cannot be done; the text says why and what to do."""


def step_facts(step: Step, count: int) -> dict:
    return {"id": step.id, "session": step.session, "lane": step.lane, "tool": step.tool, "summary": step.summary,
            "started": step.started, "ended": step.ended, "state": step.state, "note": step.note, "changed": count,
            "target": step.target if step.tool in ("undo", "redo") else ""}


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
                for step in steps if request.get("all") or counts.get(step.id) or step.state == "open"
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
            if entry.flaw:
                flaws.setdefault(entry.flaw, []).append(path)
        return {"root": self.recorder.root, "store": self.store.directory, "bytes": self.store.size(),
                "limit": self.tree.limit, "files": len(self.tree.files), "roots": self.tree.roots,
                "watcher": self.tree.watcher.name, "unwatched": len(getattr(self.tree.watcher, "unwatched", ())),
                "steps": len(steps), "oldest": steps[0].started if steps else None,
                "flaws": {flaw: {"count": len(paths), "first": sorted(paths)[:5]} for flaw, paths in flaws.items()},
                "left_out": sorted(self.tree.left_out)[:20], "databases": self.recorder.databases.status(),
                "running": [run.id for run in self.recorder.running.values()], "pid": os.getpid()}

    # choosing

    def target(self, request: dict) -> tuple[Step, str]:
        """The step to go back before, and whether that is an undo or a redo."""
        wanted = str(request.get("to"))
        steps, counts = self.store.steps(), self.recorder.counts()
        past = history(steps, counts)
        if wanted == "last":
            if not past.live:
                raise Refused("there is nothing to undo: no recorded step changed anything.")
            return past.live[-1], "undo"
        if wanted == "redo":
            if not past.undone:
                undos = [step for step in steps if step.tool == "undo"]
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

    def plan(self, step: Step, request: dict, point: int | None = None) -> Plan:
        scope = self.scope(step, request)

        def role(change: Change) -> str:
            if not change.who:
                return "outside"
            if not ids_in(change.who) & scope:
                return "other"
            return {"!": "unsure", "?": "background"}.get(change.who[0], "ours")

        only = [os.path.normpath(os.path.join(str(request.get("cwd") or self.recorder.root), path))
                for path in request.get("only") or []]
        planner = Planner(self.store, self.tree, step.before if point is None else point, role,
                          bool(request.get("everything")))
        for path in only:
            if not any(known == path or known.startswith(path + os.sep) for known in planner.rows):
                raise Refused(f"{path} has not changed since step {step.id} began.")
        return planner.make(only)

    def refresh(self) -> None:
        """Before an undo nothing may be missed: every file is looked at, not only those with a change notice."""
        self.tree.sync(full=True)
        for path, entry in self.recorder.databases.look(wait=True):
            self.tree.note(path, entry)
        self.tree.cut(self.recorder.who)

    def preview(self, request: dict) -> dict:
        self.refresh()
        step, verb = self.target(request)
        plan = self.plan(step, request)
        self.store.begin()
        self.store.commit()
        return self.describe(step, verb, plan)

    def describe(self, step: Step, verb: str, plan: Plan) -> dict:
        seal = hashlib.sha256()
        actions = []
        for action in plan.actions:
            seal.update(repr((action.path, action.now and action.now[1:], action.then and (
                action.then.kind, action.then.mode, action.then.content))).encode("utf-8", "surrogateescape"))
            actions.append({"path": action.path, "what": {"created": "bring back", "deleted": "remove",
                                                          "permissions": "permissions", "changed": "change back"}
                            [word(action.now, action.then)], "kind": (action.then or action.now).kind,
                            "size": action.then.size if action.then else 0})
        running = [run.id for run in self.recorder.running.values() if run.id != step.id]
        return {"verb": verb, "step": step_facts(step, self.recorder.counts().get(step.id, 0)), "actions": actions,
                "kept": plan.kept, "copies": [copy.path for copy in plan.copies], "trouble": plan.trouble,
                "seal": seal.hexdigest(), "running": running, "root": self.recorder.root,
                "after": len(self.store.steps("id>? AND tool NOT IN ('undo','redo')", (step.id,)))}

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
        partial = "*" if request.get("only") else ""
        point = self.store.last_point()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.store.begin()
        number = self.store.add_step("", self.recorder.root, verb, "", f"{verb} of step {step.id}",
                                     f"{step.id}{partial if verb == 'undo' else ''}", point)
        self.store.commit()
        folder = os.path.join(self.store.directory, "saved", f"{stamp}-step{number}")
        try:
            facts["saved"] = self.save_copies(plan, folder)
            notes = self.carry_out(plan, f"{stamp}-{number}", bool(request.get("force")))
        except (RestoreError, StoreError, OSError) as error:
            self.store.begin()
            self.store.db.execute("DELETE FROM steps WHERE id=?", (number,))
            self.store.commit()
            self.tree.noticed = None
            raise Refused(f"nothing was undone: {error}. Everything is as it was before.") from error
        moved = {action.path for action in plan.actions}
        who = self.recorder.who
        after = self.tree.cut(lambda path, old, new: str(number) if path in moved else who(path, old, new))
        self.store.begin()
        self.store.close_step(number, after, "done")
        self.store.commit()
        return {**facts, "done": True, "number": number, "notes": notes + self.check_refs(plan),
                "seconds": time.monotonic() - started}

    def no_git_running(self, plan: Plan) -> None:
        folders = {git[0] for action in plan.actions if (git := undo_git.split(action.path))}
        for folder in folders:
            for name in ("index.lock", "HEAD.lock"):
                lock = os.path.join(folder, name)
                if os.path.exists(lock):
                    raise Refused(f"git is at work here: {lock} exists. Try again when it is done; if no git command"
                                  " is running, the file is a leftover and can be deleted.")

    def save_copies(self, plan: Plan, folder: str) -> list[dict]:
        """Every version that will not be in place afterwards, where a person can find it."""
        saved = []
        for copy in plan.copies:
            root = max((top for top in self.tree.roots if copy.path.startswith(top + os.sep)), key=len, default="")
            name = server_name(copy.path) if is_server_path(copy.path) else os.path.relpath(copy.path, root or os.sep)
            target = os.path.join(folder, copy.label, name)
            if is_server_path(copy.path):
                self.recorder.databases.save_copy(copy.entry, target)
            else:
                os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
                if copy.entry.kind == "l":
                    os.symlink(os.fsdecode(copy.entry.content), target)
                else:
                    with open(target, "wb") as handle:
                        handle.writelines(self.store.pieces(copy.entry.content))
            saved.append({"path": copy.path, "copy": target, "label": copy.label})
        return saved

    def carry_out(self, plan: Plan, stamp: str, force: bool) -> list[str]:
        moves = [(a.path, a.now, a.then) for a in plan.actions if not is_server_path(a.path)]
        servers = [(a.path, a.now, a.then) for a in plan.actions if is_server_path(a.path)]
        remade = {path for path, now, then in moves if now is None or then is None}
        restore = Restore(self.store, lambda path: self.stage_for(path, remade), stamp)
        with self.recorder.databases.prepare(servers, force) as change:
            restore.run(moves, self.linked(moves), change.commit, change.revert)
        for path, _, then in moves:
            self.adopt(path, then)
        for path, _, then in servers:
            self.tree.note(path, then)
        self.tree.collect()
        self.recorder.follow_worktrees()
        self.leftovers = restore
        return restore.notes + change.notes

    leftovers: Restore | None = None

    def sweep_leftovers(self) -> None:
        """Deletes what the undo set aside. Done after the answer went out."""
        if self.leftovers:
            self.leftovers.sweep()
            self.leftovers = None

    def stage_for(self, path: str, remade: set[str]) -> str:
        top = max((top for top in self.tree.roots if path == top or path.startswith(top + os.sep)), key=len,
                  default=os.path.dirname(path))
        if path == top or top in remade:
            top = os.path.dirname(top)
        while not os.path.isdir(top):
            top = os.path.dirname(top)
        return top

    def linked(self, moves: list[tuple[str, Entry | None, Entry | None]]) -> dict[tuple[str, bytes], str]:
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
        self.pack_all()
        return {"dropped": dropped, "freed": max(0, before - self.store.size()), "bytes": self.store.size(),
                "left": len(self.store.steps())}

    def forget(self, point: int) -> int:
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

    def keep_within_limits(self) -> None:
        """Drops the oldest steps until age and size are within the limits."""
        steps = self.store.steps()
        old = time.time() - self.limits["keep_days"] * 86400
        if steps and steps[0].started < old:
            fresh = next((step for step in steps if step.started >= old), None)
            self.forget(fresh.before if fresh else self.store.last_point())
        if self.store.size() <= self.tree.limit:
            return
        self.sweep()
        while self.store.compact_one(0.2):
            pass
        while self.store.size() > 0.9 * self.tree.limit:
            steps = self.store.steps("state<>'open'")
            if len(steps) < 2:
                break
            self.forget(steps[max(1, len(steps) // 4)].before)
            while self.store.compact_one(0.2):
                pass
        self.store.shrink()


__all__ = ["ABSENT", "ACTIVE", "Operations", "Refused", "dress"]
