"""The hook side of undo: hands the event to the undo process and prints its answer. `python3 -S undo_hook.py EVENT`,
EVENT one of pre, post, stop, start.

It runs on every tool call, so it imports next to nothing. When a checkpoint cannot be taken the tool call goes ahead
and the person is told once per session: a broken undo must not stop the work. An outside action that cannot be undone
is the exception: when the undo process cannot judge it, this hook does it here.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import undo_client

PRE_WAIT = 10.0
START_WAIT = 20.0
TIRED = 60          # after a hook ran out of time, the next ones wait only shortly for this many seconds
TIRED_WAIT = 0.5


def payload_of(body: bytes) -> dict:
    import json  # only on the slow paths: it costs as much as the whole message

    try:
        found = json.loads(body)
        return found if isinstance(found, dict) else {}
    except ValueError:
        return {}


def text_field(body: bytes, name: bytes) -> str:
    """A string field of the event without loading json. Falls back to json for anything with an escape in it."""
    at = body.find(b'"' + name + b'"')
    start = body.find(b'"', body.find(b":", at) + 1) + 1
    end = body.find(b'"', start)
    value = body[start:end]
    if at < 0 or start <= 0 or end < 0 or b"\\" in value or body.count(b'"' + name + b'"') != 1:
        return str(payload_of(body).get(name.decode("ascii")) or "")
    return value.decode("utf-8", "surrogateescape")


def fail(body: bytes, store: str, reason: str) -> None:
    """Says once per session that there is no checkpoint, and still judges what cannot be undone."""
    import json

    payload = payload_of(body)
    answer = {}
    try:
        import undo_hold
        import undo_steps
        root = undo_client.find_root(str(payload.get("cwd") or os.getcwd()))
        answer = undo_hold.judge_alone(payload) or {} if undo_steps.read_config(root)[0]["hold"] else {}
    except (ImportError, OSError, ValueError, RecursionError) as error:  # a fault here must not stop every tool call
        reason += f"; and outside actions are not checked: {error}"
    session = "".join(c for c in str(payload.get("session_id")) if c.isalnum() or c == "-")[:64]
    mark = os.path.join(store, f"told-{session}")
    if not os.path.exists(mark):
        answer["systemMessage"] = f"undo: no checkpoints right now ({reason}). Steps from here on may not be undoable."
        try:
            with open(mark, "w"):
                pass
        except OSError:
            pass  # then it is said again next time
    if answer:
        sys.stdout.write(json.dumps(answer))


def main(event: str) -> int:
    body = sys.stdin.buffer.read()
    cwd = text_field(body, b"cwd") or os.getcwd()
    if not undo_client.is_wired(cwd) and not undo_client.is_wired(os.environ.get("CLAUDE_PROJECT_DIR") or cwd):
        return 0
    root = undo_client.find_root(cwd)
    store = undo_client.store_dir(root)
    if undo_client.too_broad(root):
        if event == "pre":
            undo_client.private_dir(undo_client.state_home())
            undo_client.private_dir(store)
            fail(body, store, f"{root} is a whole home, disk or temp folder, which is too much to record; put a"
                              " .nonslop.toml into the folder of the project itself")
        return 0
    tired = os.path.join(store, "tired")
    wait = START_WAIT if event == "start" else PRE_WAIT
    try:
        if time.time() - os.stat(tired).st_mtime < TIRED:
            wait = TIRED_WAIT
        else:
            os.unlink(tired)
    except OSError:
        pass  # the usual case: it is not there
    try:
        answer = undo_client.ask(root, event, body, wait, start=event in ("pre", "start"),
                                 wait=event in ("pre", "stop"))
    except (undo_client.NoKeeper, OSError) as error:
        if event == "pre":
            if "time is up" in str(error) or "timed out" in str(error):
                try:
                    with open(tired, "w"):
                        pass
                except OSError:
                    pass  # then the next hook waits again
            fail(body, store, str(error))
        return 0
    if answer:
        sys.stdout.write(answer.decode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ""))
