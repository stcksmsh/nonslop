"""The user's side of the record: what they wrote, which an agent has to show for a change, and what they are told."""
import os
import re
from pathlib import Path

from keep_store import Store

QUOTE = 3  # words an agent has to quote at least: fewer are found in any text


def inside_agent() -> bool:
    return bool(os.environ.get("CLAUDECODE"))


def plain(text: str) -> str:
    return re.sub(r"[^\w<>=/.-]+", " ", text).strip().lower()


def messages(store: Store) -> list[dict]:
    """The user's last messages, each with its `text` and `when` it came; none when the prompt hook is not wired."""
    return store.state("prompts").get("said", [])


def tell(store: Store, line: str) -> None:
    """Leaves a line for the user, which the stop hook shows once."""
    lines = store.state("tell").get("lines", [])
    store.save_state("tell", {"lines": [*lines, line][-20:]})


def tell_user(store: Store, line: str) -> None:
    """For what an agent changed in the record; a user who typed the command has seen what it did."""
    if inside_agent():
        tell(store, line)


# -- whose words a text holds


def vouched_file(store: Store, path: Path) -> bool:
    """Whether the user stands behind the file's text: they ran the command, or named the file in a message and nobody
    wrote to it since. Without the prompt hook nobody can tell, and the user is only told of what changed."""
    said = messages(store)
    if not inside_agent() or not said:
        return True
    names = "|".join(re.escape(name) for name in (path.name, path.stem) if len(name) > 2)
    return path.is_file() and any(
        path.stat().st_ctime < one.get("when", 0) and re.search(rf"(?<![\w-])(?:{names})(?![\w-])", one["text"], re.IGNORECASE)
        for one in said)


def quoted(store: Store, *parts: str) -> bool:
    """Whether one message of the user holds all the parts."""
    return any(all(plain(part) in plain(one["text"]) for part in parts) for one in messages(store))


def unvouched(store: Store) -> set[str]:
    """The requirements that an agent entered from a text of its own: no change can be asked for with their words."""
    return set(store.state("unvouched").get("names", []))


def note_unvouched(store: Store, add: set[str], drop: set[str]) -> None:
    before = unvouched(store)
    if (now := before - drop | add) != before:
        store.save_state("unvouched", {"names": sorted(now)})
