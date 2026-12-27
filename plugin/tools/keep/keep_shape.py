"""What a file of the record may hold. The files come with the repository and are merged and edited by hand, so each is
looked at before anything uses it, and one that is wrong is reported without stopping the others."""
import re
from datetime import date
from typing import NamedTuple

KINDS = {str: "a text", int: "a whole number", bool: "true or false"}


class Table(NamedTuple):
    fields: dict
    need: tuple[str, ...] = ()
    others: type | None = None  # what every field not named here has to be, None when it may be anything


TEXTS = Table({}, others=str)
ENTRY = Table({"when": str, "because": str, "request": str}, ("because",))
RESULT = {name: str for name in ("out", "err", "type", "location", "reply", "raises")} | {"exit": int, "status": int}
STEP = Table({**{name: str for name in ("run", "request", "python", "stdin", "body", "order")}, "headers": TEXTS,
              "exit_only": bool, "quiet": bool, **RESULT, "shown": Table(RESULT)})
CHECK = Table({"title": str, "from": str, "recorded": str, "proves": [str], "timeout": int, "files": TEXTS,
               "step": [STEP], "wrote": TEXTS, "exact": [str], "shown_files": TEXTS, "changed": [ENTRY],
               "retired": ENTRY}, ("title", "from", "step"))
REQUEST = Table({"source": str, "learned": str, "requirement": [Table(
    {"id": int, "kind": str, "text": str, "shows": str, "stated": str, "replaced": str, "retired": ENTRY},
    ("id", "kind", "text"))]})


def fault(item: object, kind: type | list | Table, at: str) -> str:
    """What is wrong with `item`, which stands at `at`; "" when it is of the kind."""
    if isinstance(kind, type):
        return "" if type(item) is kind else f"`{at}` must be {KINDS[kind]}"
    if isinstance(kind, list):
        if not isinstance(item, list):
            return f"`{at}` must be a list"
        parts = [(one, kind[0], at) for one in item]
    else:
        if not isinstance(item, dict):
            return f"`{at}` must be a table"
        missing = [name for name in kind.need if name not in item]
        if missing:
            return f"it has no `{missing[0]}`"
        parts = [(one, kind.fields.get(name, kind.others), name) for name, one in item.items()]
    return next((why for one, wanted, name in parts if wanted is not None and (why := fault(one, wanted, name))), "")


def check_fault(check: dict) -> str:
    why = fault(check, CHECK, "check")
    if why:
        return why
    if not check["step"]:
        return "it has no `step`"
    for step in check["step"]:
        if len({"run", "request", "python"} & step.keys()) != 1:
            return "each step needs one of run, request and python"
        if not re.fullmatch(r"[A-Z]+ /\S*", step.get("request", "GET /")):
            return "`request` is a method and a path, such as `GET /tasks`"
    if check.get("timeout", 1) < 1:
        return "`timeout` must be at least 1"
    try:
        date.fromisoformat(check.get("recorded", "2000-01-01"))
    except ValueError:
        return "`recorded` must be a date, such as 2026-01-31"
    return ""


def request_fault(request: dict) -> str:
    return fault(request, REQUEST, "request")
