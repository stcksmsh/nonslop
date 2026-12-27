"""A text with undo, kept in a file."""
import json
import os
import sys
import time


class Draft:
    def __init__(self, text: str = "", keep: int = 5) -> None:
        self.text = text
        self.keep = keep
        self._past: list[str] = []
        self._future: list[str] = []
        self.changed_at: float | None = None

    def edit(self, text: str) -> bool:
        """False when nothing changes."""
        if text == self.text:
            return False
        self._past.append(self.text)
        del self._past[:max(len(self._past) - max(self.keep, 0), 0)]
        self._future = []
        self.text = text
        self.changed_at = time.time()
        return True

    def undo(self) -> str | None:
        return self._step(self._past, self._future)

    def redo(self) -> str | None:
        return self._step(self._future, self._past)

    def _step(self, source: list[str], target: list[str]) -> str | None:
        if not source:
            return None
        target.append(self.text)
        self.text = source.pop()
        return self.text

    def save(self, path: str) -> int:
        """Writes the draft and says how many characters it has."""
        temporary = path + ".part"
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"text": self.text, "past": self._past}))
        os.replace(temporary, path)
        print("saved", len(self.text), "characters", file=sys.stderr)
        return len(self.text)


def load(path: str) -> Draft:
    """An empty draft when there is no file."""
    if not os.path.exists(path):
        return Draft()
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("not a draft: " + path)
    draft = Draft(data["text"])
    draft._past.extend(data.get("past", []))
    return draft


def words(lines, stop=None):
    """The words of some lines one by one, up to and without the word `stop`."""
    for line in lines:
        for word in line.split():
            if stop is not None and word == stop:
                return
            yield word


def common(first: list[str], second: list[str]) -> list[str]:
    """What is in both, in the order of the first, each once."""
    allowed = set(second)
    return [item for item in dict.fromkeys(first) if item in allowed]
