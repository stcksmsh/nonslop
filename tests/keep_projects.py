"""Small projects whose requirements change step by step, for tests/test_keep_practice.py: one file each in
tests/keep_projects/. A step holds the user's message (`asks`), the correct `edits` for it, the commands an agent would
try while it works (`tried`), and `breaks`: edits a hurried agent could make at that step, each with a `script` whose
output shows that the edit breaks what step `since` asked for.

An edit puts `new` in the place of `old` in the project's program; an empty `old` stands for the whole file.
"""
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Break:
    what: str
    edits: list[dict[str, str]]
    script: str  # run in a fresh folder with the program
    since: int


@dataclass
class Step:
    asks: str
    edits: list[dict[str, str]]
    tried: list[str] = field(default_factory=list)
    breaks: list[Break] = field(default_factory=list)


@dataclass
class Project:
    name: str
    file: str
    steps: list[Step]
    serve: str = ""
    needs: str = ""


def load(path: Path) -> Project:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    steps = [Step(**{**step, "breaks": [Break(**one) for one in step.get("breaks", [])]}) for step in data.pop("steps")]
    return Project(**data, steps=steps)


PROJECTS = [load(Path(__file__).with_suffix("") / f"{name}.toml") for name in ("todo", "shop", "report", "span", "split", "links")]
