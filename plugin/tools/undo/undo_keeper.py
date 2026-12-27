"""The undo process of one project: `undo_keeper.py ROOT STORE`, started by the first hook or command that needs it.

It holds the index of the project in memory and the kernel's change notices, which is why a checkpoint costs a hook
only one message. One thread answers messages one after the other, so two sessions cannot disturb each other. It ends
by itself after two hours without a message; the next hook starts it again.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import secrets
import selectors
import shutil
import socket
import sqlite3
import sys
import time
from collections.abc import Iterator
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import undo_client
import undo_git
import undo_hold
import undo_restore
from undo_databases import Databases
from undo_ops import Operations, Refused
from undo_steps import DEFAULTS, LATE, Recorder, read_config
from undo_store import Store
from undo_tree import Tree
from undo_watch import open_watcher

IDLE_EXIT = 2 * 3600
QUIET = 0.15            # changes are read this long after the last notice, before anybody asks
EAGER_READ = 0.25       # and at most this long at a time, so that a hook never waits for it
CLEAN_EVERY = 600
SQUEEZE_EVERY = 5       # when the store is over its limit
AUDIT_EVERY = 900       # a look at every file, for writes that give no notice (memory maps)
MESSAGE_MAX = 256 << 20
FIRST_CLEAN = 30        # after the start: a keeper may never live as long as CLEAN_EVERY
LOCK_WAIT = 3           # for a keeper that is on its way out
OFF = {"enabled": "undo: nothing is recorded here, because .nonslop.toml says `enabled = false` under [undo].",
       "hold": "undo: outside actions are not held here, because .nonslop.toml says `hold = false` under [undo]."}
SETTLED = 60           # two sessions with different copies of the plugin must not restart it at every message

LOG = logging.getLogger("undo")


def take_lock(store: str, wait: float = LOCK_WAIT):
    """The lock file, held open for as long as this process lives; None when another one serves the project."""
    handle = open(os.path.join(store, "keeper.lock"), "a+b")
    end = time.monotonic() + wait
    while True:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            if time.monotonic() > end:
                handle.close()
                return None
            time.sleep(0.05)


def drop_idle_stores(home: str, own: str) -> Iterator[None]:
    """Empties the stores of projects nobody has worked in for longer than their keep_days. Their own process, which
    would do it, does not run any more."""
    for store in [item.path for item in os.scandir(home) if item.is_dir(follow_symlinks=False) and item.path != own]:
        ledger = os.path.join(store, "ledger.db")
        if not os.path.exists(ledger) or os.path.exists(os.path.join(store, "restore.json")):
            continue    # the second is an undo that was cut short: its data is still needed
        idle = time.time() - max(os.stat(name).st_mtime for name in (ledger, ledger + "-wal") if os.path.exists(name))
        if idle < 86400 or (lock := take_lock(store, 0)) is None:
            continue
        with lock:
            try:
                with contextlib.closing(sqlite3.connect(Path(ledger).as_uri() + "?mode=ro", uri=True)) as db:
                    known = dict(db.execute("SELECT key,value FROM meta WHERE key IN ('keep_days','undo_databases')"))
            except sqlite3.Error:
                continue
            if known.get("undo_databases") or idle < float(known.get("keep_days", DEFAULTS["keep_days"])) * 86400:
                continue
            for item in list(os.scandir(store)):    # the lock file stays: another process may be waiting for it
                if item.is_dir(follow_symlinks=False):
                    shutil.rmtree(item.path, ignore_errors=True)
                elif item.name != "keeper.lock":
                    os.unlink(item.path)
        yield


class Door:
    """Where messages come in: a socket file only the owner can reach, or a local port with a secret word."""

    def __init__(self, store: str) -> None:
        self.token = b""
        self.path = os.path.join(store, "sock")
        self.port_file = os.path.join(store, "port")
        for name in (self.path, self.port_file):
            if os.path.lexists(name):
                os.unlink(name)
        if hasattr(socket, "AF_UNIX") and len(os.fsencode(self.path)) < undo_client.SOCKET_PATH_MAX:
            self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.listener.bind(self.path)
        else:
            self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.listener.bind(("127.0.0.1", 0))
            self.token = secrets.token_hex(16).encode("ascii")
        self.listener.listen(64)
        if self.token:
            fd = os.open(self.port_file + ".part", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(b"%d %s" % (self.listener.getsockname()[1], self.token))
            os.replace(self.port_file + ".part", self.port_file)

    def message(self, conn: socket.socket) -> tuple[str, bytes, str, float] | None:
        """(verb, body, the plugin copy it comes from, when its sender stops waiting)"""
        conn.settimeout(10)
        reader = conn.makefile("rb")
        if self.token and not secrets.compare_digest(reader.readline(200).strip(), b"token " + self.token):
            return None
        verb, size, protocol, build, deadline = (reader.readline(200).decode("ascii", "replace").split() + [""] * 5)[:5]
        if not size.isdigit() or int(size) > MESSAGE_MAX:
            return None
        body = reader.read(int(size))
        if len(body) != int(size):
            return None
        if protocol != undo_client.PROTOCOL:
            return verb, b"", "", 0.0
        return verb, body, build, float(deadline)

    def close(self) -> None:
        self.listener.close()
        for name in (self.path, self.port_file):
            if os.path.lexists(name):
                os.unlink(name)


class Keeper:
    def __init__(self, root: str, directory: str) -> None:
        self.root, self.directory = root, directory
        self.config, self.config_trouble = read_config(root)
        self.config_seen = self.config_stat()
        self.store = Store(directory)
        self.told: set[tuple[str, str]] = set()     # (session, warning) already shown
        limit = int(self.config["store_gb"] * 1e9)
        extra = [os.path.realpath(os.path.expanduser(os.path.join(root, path))) for path in self.config["extra"]]
        worktrees = [folder for folder in undo_git.linked_worktrees(root) if os.path.isdir(folder)]
        fresh = not self.store.get("root")
        self.tree = Tree(self.store, open_watcher(directory), [root, *worktrees, *extra],
                         int(self.config["max_file_mb"] * 1e6), int(self.config["max_files"]), limit,
                         self.config["exclude"], [os.path.realpath(undo_client.state_home())])
        self.databases = Databases(self.store, self.tree, root, self.config)
        self.recovered = self.recover()
        self.recorder = Recorder(self.store, self.tree, root, self.databases)
        self.holds = undo_hold.Holds(self.store)
        self.operations = Operations(self.recorder, self.config)
        if fresh:
            self.begin_history()
        self.store.begin()
        self.store.set("keep_days", str(self.config["keep_days"]))      # for `drop_idle_stores`
        self.store.commit()
        self.unsaid: list[str] = []     # failures of hooks nobody waits for; the next one says them
        self.began = self.last_message = self.last_audit = time.monotonic()
        self.last_clean = self.began - CLEAN_EVERY + FIRST_CLEAN
        self.last_look = float("-inf")
        self.quiet_from: float | None = None
        self.cleaning: Iterator[None] | None = None
        self.stuck = False      # cleaning did not get the store under its limit
        self.leave = False

    def recover(self) -> str:
        """Takes back an undo that a crash or power cut stopped half way."""
        saved = os.path.join(self.directory, "saved", time.strftime("%Y%m%d-%H%M%S-after-crash"))
        found = undo_restore.recover(self.store, saved)
        if found is not None and found[0] == "done":
            return "\n  ".join(found[1])
        plan = self.store.get("undo_databases")
        trouble = found[1] if found else []
        if plan:
            trouble += self.databases.put_back(json.loads(plan), saved, found is not None and found[0] == "databases")
        self.store.begin()
        self.store.db.execute("DELETE FROM steps WHERE tool IN ('undo','redo') AND state='open'")
        self.store.set("undo_databases", "")
        self.store.commit()
        if found is None and not trouble:
            return ""
        text = "an undo was cut off half way (crash or power cut); everything is back to before that undo"
        return "\n  ".join([f"{text}, except:", *trouble]) if trouble else text

    def begin_history(self) -> None:
        """The state now is the starting point, not a change somebody made."""
        self.tree.sync(4.0)
        for path, entry in self.databases.look():
            self.tree.note(path, entry)
        self.tree.accept()
        self.store.set("root", self.root)
        self.tree.cut(self.recorder.who)

    def config_stat(self) -> int:
        try:
            return os.stat(os.path.join(self.root, ".nonslop.toml")).st_mtime_ns
        except OSError:
            return 0

    # messages

    def answer(self, verb: str, body: bytes, deadline: float) -> bytes:
        self.last_message = time.monotonic()
        if verb == "ping":
            return b"ok"
        payload = json.loads(body) if body else {}
        if verb == "call":
            return self.call(payload)
        if verb == "quit":
            self.leave = True
            return b"ok"
        try:
            return self.hook(verb, payload, deadline)
        except Exception as error:  # a checkpoint that fails must not stop the session: say so and go on
            LOG.exception("no checkpoint")
            self.start_over()
            reason = undo_restore.explain(error)
            if verb == "pre":   # each time: nobody must count on a step that is not there
                text = f"undo: no checkpoint of this step ({reason}). What it changes counts as yours: an undo leaves it alone."
                return json.dumps({"systemMessage": text}).encode()
            self.unsaid.append(f"undo: the end of a step was not recorded ({reason}). What it changed may count as yours.")
            return b""

    def hook(self, verb: str, payload: dict, deadline: float) -> bytes:
        if verb == "pre":
            verdict = self.judge(payload) if self.config["hold"] else None
            if verdict is not None and verdict["hookSpecificOutput"]["permissionDecision"] == "deny":
                return json.dumps(verdict).encode()
            try:
                if self.config["enabled"]:
                    step = self.recorder.before(payload)
                    if time.monotonic() > deadline:     # the hook has given up, and the command runs already
                        self.store.note_step(step, LATE)
            except Exception as error:
                if verdict is None:
                    raise
                LOG.exception("no checkpoint")
                self.start_over()
                verdict["systemMessage"] = f"undo: no checkpoint of this step ({undo_restore.explain(error)})."
            if verdict is not None:
                return json.dumps(verdict).encode()
            return self.warnings(payload)
        if verb == "start" and self.config_stat() != self.config_seen:
            self.leave = True  # the next message starts a process that has read the new settings
        if verb == "post" and self.holds.asked:
            self.holds.ran(payload)
        elif verb == "stop":
            self.holds.stopped()
        if not self.config["enabled"]:
            return b""
        if verb == "post":
            self.recorder.after(payload)
        elif verb == "stop":
            self.recorder.stopped(payload)
        return b""

    def judge(self, payload: dict) -> dict | None:
        """Unlike a checkpoint, a hold that fails must not let the call through unseen."""
        try:
            return self.holds.judge(payload)
        except Exception:
            LOG.exception("cannot note a held request")
            self.start_over()
            return undo_hold.judge_alone(payload)

    def start_over(self) -> None:
        try:
            self.tree.abandon()
        except Exception:
            LOG.exception("cannot read the ledger again")
            self.leave = True

    def warnings(self, payload: dict) -> bytes:
        if self.unsaid:
            text, self.unsaid = "\n".join(dict.fromkeys(self.unsaid)), []
            return json.dumps({"systemMessage": text}).encode()
        texts = [self.recovered, self.config_trouble]
        # Said, because an agent can write this file too. A change counts from the next session on.
        texts += [text for key, text in OFF.items() if not self.config[key]]
        texts += self.databases.warnings()
        if self.tree.stored > self.tree.limit:
            full = sum(1 for entry, _, _ in self.tree.files.values() if entry.flaw == "limit")
            texts.append(f"undo: the store is at its limit of {self.config['store_gb']} GB; {full} files are not"
                         " covered. Raise store_gb in [undo], exclude folders, or run `nonslop undo clean`.")
        for text in filter(None, texts):
            out = self.warn(payload, text)
            if out:
                return out
        return b""

    def warn(self, payload: dict, text: str) -> bytes:
        """A message for the person, once per session."""
        key = (str(payload.get("session_id")), text)
        if key in self.told:
            return b""
        self.told.add(key)
        return json.dumps({"systemMessage": text}).encode()

    def call(self, request: dict) -> bytes:
        name = str(request.get("do"))
        try:
            if name in ("list", "show", "status", "preview", "undo", "clean"):
                if name == "clean" and self.databases.busy():
                    raise Refused("a database is being copied right now; try again in a moment.")
                result = getattr(self.operations, name)(request)
            elif name in ("holds", "approve", "refuse", "hold", "hold_state"):
                result = getattr(self.holds, name)(request)
            else:
                raise Refused(f"unknown request {name!r}")
        except Refused as refusal:
            result = {"error": str(refusal)}
        except Exception as error:
            LOG.exception("%s failed", name)
            self.start_over()
            result = {"error": f"{undo_restore.explain(error)} (details: {os.path.join(self.directory, 'keeper.log')})"}
        if self.recovered:
            result["notice"], self.recovered = self.recovered, ""
        return json.dumps(result).encode()

    # between messages

    def idle(self) -> None:
        """Work nobody waits for. Each round is short, so a hook that arrives is answered at once."""
        now = time.monotonic()
        try:
            if self.quiet_from is not None and now >= self.quiet_from:
                self.quiet_from = None
                self.tree.sync(EAGER_READ)
                self.tree.save()
            elif self.tree.waiting:
                self.tree.sync(EAGER_READ)
                self.tree.save()
            elif self.cleaning is not None:
                self.clean()
            elif now - self.last_clean > self.clean_wait() and not self.databases.busy():
                self.cleaning = self.housekeeping()
            elif now - self.last_audit > AUDIT_EVERY:
                self.last_audit = now
                self.tree.sync(EAGER_READ, full=True)
                self.tree.save()
        except Exception:
            LOG.exception("work between messages failed")
            self.start_over()
            self.cleaning = None
            self.last_audit = self.last_clean = now

    def housekeeping(self) -> Iterator[None]:
        yield from self.operations.keep_within_limits()
        if time.monotonic() - self.last_look > 86400:
            self.last_look = time.monotonic()
            yield from drop_idle_stores(undo_client.state_home(), self.directory)

    def clean_wait(self) -> float:
        return SQUEEZE_EVERY if self.tree.stored > self.tree.limit and not self.stuck else CLEAN_EVERY

    def clean(self) -> None:
        """One piece of the cleanup."""
        if next(self.cleaning, self) is self:
            self.cleaning = None
            self.last_clean = time.monotonic()
            self.stuck = self.tree.stored > self.tree.limit     # what is there now is larger than the limit by itself

    def next_wait(self) -> float:
        if self.tree.waiting or self.cleaning is not None:
            return 0.0
        now = time.monotonic()
        times = [self.last_clean + self.clean_wait(), self.last_audit + AUDIT_EVERY, self.last_message + IDLE_EXIT]
        if self.quiet_from is not None:
            times.append(self.quiet_from)
        return max(0.0, min(times) - now)

    def serve(self, door: Door) -> None:
        selector = selectors.DefaultSelector()
        selector.register(door.listener, selectors.EVENT_READ)
        notices = self.tree.watcher.fileno()
        if notices >= 0:
            selector.register(notices, selectors.EVENT_READ)
        while not self.leave:
            ready = {key.fd for key, _ in selector.select(self.next_wait())}
            if notices in ready and self.tree.collect():
                self.quiet_from = time.monotonic() + QUIET
            if door.listener.fileno() in ready:
                self.welcome(door)
            else:
                self.idle()
            if time.monotonic() - self.last_message > IDLE_EXIT and not self.databases.busy():
                return

    def welcome(self, door: Door) -> None:
        conn, _ = door.listener.accept()
        with conn:
            try:
                message = door.message(conn)
                if message is None:
                    return
                verb, body, build, deadline = message
                if not build:
                    self.leave = True
                    conn.sendall(b"other\n")
                    return
                if verb in ("post", "start"):
                    conn.sendall(b"ok\n")
                    self.answer(verb, body, deadline)
                else:
                    conn.sendall(b"ok\n" + self.answer(verb, body, deadline))
                if build != undo_client.BUILD and time.monotonic() - self.began > SETTLED:
                    self.leave = True   # the plugin was updated: the next message starts the new one
            except (OSError, ValueError) as error:  # the other side went away or sent nonsense
                LOG.info("message dropped: %s", error)

    def close(self) -> None:
        self.databases.close()
        self.store.close()


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.stderr.write(__doc__ or "")
        return 2
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stderr)
    root, directory = argv
    lock = take_lock(directory)
    if lock is None:
        return 0
    door = Door(directory)  # before the first scan: a hook can already connect and wait
    try:
        keeper = Keeper(root, directory)
    except BaseException:
        door.close()
        raise
    LOG.info("serving %s, %d paths, notices: %s", root, len(keeper.tree.files), keeper.tree.watcher.name)
    try:
        keeper.serve(door)
    finally:
        door.close()
        keeper.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
