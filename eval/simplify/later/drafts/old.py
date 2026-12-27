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
        while self._past and len(self._past) > self.keep:
            self._past.pop(0)
        self._future = []
        self.text = text
        self.changed_at = time.time()
        return True

    def undo(self) -> str | None:
        if len(self._past) == 0:
            return None
        self._future.append(self.text)
        self.text = self._past.pop()
        return self.text

    def redo(self) -> str | None:
        if len(self._future) == 0:
            return None
        self._past.append(self.text)
        self.text = self._future.pop()
        return self.text

    def save(self, path: str) -> int:
        """Writes the draft and says how many characters it has."""
        data = {"text": self.text, "past": self._past}
        temporary = path + ".part"
        handle = open(temporary, "w", encoding="utf-8")
        try:
            handle.write(json.dumps(data))
        finally:
            handle.close()
        os.replace(temporary, path)
        print("saved", len(self.text), "characters", file=sys.stderr)
        return len(self.text)


def load(path: str) -> Draft:
    """An empty draft when there is no file."""
    if not os.path.exists(path):
        return Draft()
    handle = open(path, encoding="utf-8")
    try:
        content = handle.read()
    finally:
        handle.close()
    data = json.loads(content)
    if not isinstance(data, dict):
        raise ValueError("not a draft: " + path)
    draft = Draft(data["text"])
    for entry in data.get("past", []):
        draft._past.append(entry)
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
    allowed = {}
    for item in second:
        allowed[item] = True
    result = []
    seen = {}
    for item in first:
        if item in allowed and item not in seen:
            seen[item] = True
            result.append(item)
    return result
