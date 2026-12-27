"""The hook side of undo: hands the event to the undo process and prints its answer. `python3 -S undo_hook.py EVENT`,
EVENT one of pre, post, stop, start.

It runs on every tool call, so it imports next to nothing. When a checkpoint cannot be taken the tool call goes ahead
and the person is told each time: a broken undo must not stop the work, and nobody must count on a step that is not
there. An outside action that cannot be undone is the exception: when the undo process cannot judge it, this hook does
it here.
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


def fail(body: bytes, reason: str, store: str = "") -> None:
    """Says that there is no checkpoint, and still judges what cannot be undone. With `store`, where the reason is one
    that stays, once per session."""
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
    text = f"undo: no checkpoint of this step ({reason}). What it changes counts as yours: an undo leaves it alone."
    if store:
        session = "".join(c for c in str(payload.get("session_id")) if c.isalnum() or c == "-")[:64]
        mark = os.path.join(store, f"told-{session}")
        text = "" if os.path.exists(mark) else f"undo: no checkpoints here: {reason}."
        try:
            with open(mark, "w"):
                pass
        except OSError:
            pass  # then it is said again next time
    if text:
        answer["systemMessage"] = text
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
            fail(body, f"{root} is a whole home, disk or temp folder, which is too much to record; put a .nonslop.toml"
                       " into the folder of the project itself", store)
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
        answer = undo_client.ask(root, event, body, wait, wait=event in ("pre", "stop"))
    except (undo_client.NoKeeper, OSError) as error:
        if "time is up" in str(error) or "timed out" in str(error):
            try:
                with open(tired, "w"):
                    pass
            except OSError:
                pass  # then the next hook waits again
        if event == "pre":
            fail(body, str(error))
        elif event == "post":
            import json
            text = f"undo: the end of this step was not recorded ({error}). What it changed may count as yours."
            sys.stdout.write(json.dumps({"systemMessage": text}))
        return 0
    if answer:
        sys.stdout.write(answer.decode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ""))
