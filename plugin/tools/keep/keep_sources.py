"""Finds behaviours to record where no request states them: public Python functions, commits that fixed a bug, and, when
asked for, a model that writes checks for the requirements that have none.

Nothing runs because it was found: each `*_plan` only collects, so that the user can be asked once about all of it.
"""
import ast
import re
import sys
from pathlib import Path

from keep_change import add_item, checked_item, item_check
from keep_learn import make_check
from keep_marks import MARK
from keep_run import listed_files, record
from keep_store import KeepError, Store, git, slug, today
from keep_trust import trust_like

VALUES = {"str": ["", "a b", "Hello, World"], "int": [0, 1, -1, 12], "float": [0.0, 1.5, -2.25], "bool": [False, True],
          "bytes": [b"", b"ab"], "list[str]": [[], ["b", "a", "b"]], "list[int]": [[], [3, 1, 2, 1]],
          "list[float]": [[], [2.5, 1.0]], "list": [[], [3, 1, 2]], "dict": [{}, {"a": 1}], "dict[str,int]": [{}, {"b": 2, "a": 1}],
          "dict[str,str]": [{}, {"k": "v"}], "tuple": [(), (1, 2)], "set[str]": [set(), {"a"}], "set[int]": [set(), {1}]}
CALLS = 8  # per function
WRONG_CALL = re.compile(r"(?:TypeError|AttributeError|ImportError|ModuleNotFoundError|NameError)\b")
FIX = re.compile(r"\b(?:fix(?:e[sd])?|bug(?:s|fix)?|regression|hotfix|crash(?:e[sd])?)\b", re.IGNORECASE)
NO_FIX = re.compile(r"\b(?:typos?|lint\w*|ci|tests?|docs?|readme|format\w*|typing|types?|flaky|build|changelog|merge)\b",
                    re.IGNORECASE)


# -- Python functions


def module_of(path: str) -> str:
    parts = list(Path(path).with_suffix("").parts)
    if parts[0] == "src":
        parts = parts[1:]
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def literal_calls(store: Store, names: set[str]) -> dict[str, list[str]]:
    """Calls with nothing but literal values, by function, as they stand in the project's code and tests."""
    found: dict[str, list[str]] = {name: [] for name in names}
    for path in sorted(name for name in listed_files(store.root, "--cached", "--others") if name.endswith(".py")):
        try:
            tree = ast.parse((store.root / path).read_text(encoding="utf-8"))
        except (SyntaxError, ValueError, OSError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            if name not in names:
                continue
            try:
                for part in [*node.args, *(keyword.value for keyword in node.keywords)]:
                    ast.literal_eval(part)
            except ValueError:
                continue
            words = [ast.unparse(part) for part in [*node.args, *node.keywords]]
            found[name].append(f"{name}({', '.join(words)})")
    return found


def made_up_calls(function: ast.FunctionDef) -> list[str]:
    """Calls with typical and extreme values of the annotated types, one parameter changed at a time."""
    given = function.args
    if given.vararg or given.kwarg or given.posonlyargs:
        return []
    options: list[tuple[str, list]] = []
    defaults = [None] * (len(given.args) - len(given.defaults)) + list(given.defaults) + list(given.kw_defaults)
    for parameter, default in zip([*given.args, *given.kwonlyargs], defaults, strict=True):
        kind = ast.unparse(parameter.annotation).replace(" ", "").removesuffix("|None") if parameter.annotation else ""
        if not kind and isinstance(default, ast.Constant):
            kind = type(default.value).__name__
        if kind in VALUES:
            options.append((parameter.arg, VALUES[kind]))
        elif default is None:
            return []
    if not options:
        return [f"{function.name}()"] if not given.args else []
    usual = {name: values[-1] for name, values in options}
    calls = [usual, *({**usual, name: one} for name, values in options for one in values[:-1])]
    return [f"{function.name}({', '.join(f'{name}={one!r}' for name, one in call.items())})" for call in calls]


def functions_plan(store: Store, path: str) -> tuple[dict[str, dict], dict[str, str]]:
    """A check for each public function of the file, with the calls of it that stand in the project and calls with
    made-up values; and why there is none for the others."""
    try:
        tree = ast.parse((store.root / path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError) as error:
        raise KeepError(f"{path} cannot be read: {error}") from error
    functions = {node.name: node for node in tree.body
                 if isinstance(node, ast.FunctionDef) and not node.name.startswith(("_", "test")) and node.name != "main"}
    known = literal_calls(store, set(functions))
    plans, without = {}, {}
    for name, function in functions.items():
        calls = list(dict.fromkeys(known[name] + made_up_calls(function)))[:CALLS]
        if calls:
            plans[name] = make_check([{"python": f"from {module_of(path)} import {name}", "quiet": True},
                                      *({"python": call} for call in calls)], origin="observed", proves=[])
        else:
            without[name] = "no call with plain values was found"
    return plans, without


def learn_functions(store: Store, path: str, plans: dict[str, dict]) -> tuple[list[str], dict[str, str]]:
    """Records what the functions return, for the calls that give the same each time. Returns the names of the recorded
    functions, and why the others were not."""
    found = record(store, list(plans.values())) if plans else {}
    final, without = {}, {}
    for name, check in plans.items():
        one = found[check["id"]]
        steady = [step for step, result in zip(check["step"][1:], one["step"][1:], strict=False)
                  if not WRONG_CALL.match(result.get("raises", "")) and "ended with" not in result.get("raises", "")
                  and not any(MARK.search(result.get(field, "")) for field in ("out", "raises"))]
        if not steady:
            without[name] = one["why"] or "no call gave a result that stays the same"
            continue
        fewer = make_check([check["step"][0], *steady], origin="observed", proves=[])
        trust_like(store, fewer, [check])
        if fewer["id"] not in store.checks:
            final[name] = {**fewer, "title": f"{module_of(path)}.{name}"}
    kept = []
    done = record(store, list(final.values())) if final else {}
    for name, check in final.items():
        one = done[check["id"]]
        if one["why"]:
            without[name] = one["why"]
        else:
            store.save_check({**check, "step": one["step"], "wrote": one["wrote"]})
            kept.append(name)
    return kept, without


# -- bugs already fixed


def learn_bugs(store: Store, count: int) -> list[str]:
    """Enters the last `count` commits that fixed a bug as requirements. Returns the new ones' ids."""
    log = git(["log", "--no-merges", "-n", "1000", "--format=%H%x09%s"], store.root)
    if log is None:
        raise KeepError("git has no history here to look for fixed bugs")
    new, found = [], 0
    for line in log.split("\n"):
        commit, _, subject = line.partition("\t")
        if not FIX.search(subject) or NO_FIX.search(subject):
            continue
        found += 1
        name = f"bug-{slug(subject)}"
        if name not in store.requests:
            store.save_request({"name": name, "source": f"commit {commit[:12]}", "learned": today(),
                                "requirement": [{"id": 1, "kind": "bug", "text": subject}]})
            new.append(f"{name}#1")
        if found == count:
            break
    return new


# -- a model


ANSWER = {
    "type": "object", "required": ["checks"], "additionalProperties": False,
    "properties": {"checks": {"type": "array", "items": {
        "type": "object", "required": ["proves", "step"], "additionalProperties": False,
        "properties": {
            "proves": {"type": "array", "items": {"type": "string"}},
            "files": {"type": "object", "additionalProperties": {"type": "string"}},
            "step": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "properties": {**{name: {"type": "string"} for name in ("run", "request", "python", "stdin", "body",
                                                                        "contains", "out", "reply", "raises")},
                               "exit": {"type": "integer"}, "status": {"type": "integer"}, "quiet": {"type": "boolean"}}}},
        }}}}}
PROMPT = """You write small runnable checks for a program, one or more for each requirement below.

The program is in the current directory. Read what you need of it to learn how it is called. Do not change anything.

A check is a list of steps that run one after another from a fresh copy of the project:
- `run`: a plain call of the project's own program, such as `python3 app.py add x`. No pipes, no redirections, no other programs.
- `request`: an HTTP call to the project's server, such as `GET /tasks`, with `body` when it sends one.
- `python`: one line at a Python prompt that imports from the project's modules or calls what was imported.
Input files go in `files`, by relative path. A step that only prepares has `quiet` true.
The last step states what the requirement asks for: `exit` or `status`, and `contains` with the shortest text that shows it.
Take expected results from the requirement's words, not from the code: a program that gives something else has a bug, and the check has to show it.
Leave out a requirement that no run of the program can show, such as one about code style.

Commands recorded so far:
{known}

Requirements, each with its id for `proves`:
{open}
"""


def model_plan(store: Store) -> tuple[list[dict], list[str], float]:
    """Lets a model write checks for the requirements without one. Returns them as entries of a batch, what cannot be
    used of the answer, and the cost in dollars."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "prove"))
    try:
        import model
    except ImportError as error:
        raise KeepError("this installation has no model access (plugin/tools/prove/model.py)") from error
    waiting = store.unproven()
    if not waiting:
        return [], [], 0.0
    known = list(dict.fromkeys(step["run"] for check in store.active().values() for step in check["step"] if "run" in step))
    text = PROMPT.format(known="\n".join(f"- {command}" for command in known[:30]) or "- none yet",
                         open="\n".join(f"- {name}: {one['text']}" for name, one in waiting.items()))
    try:
        answer = model.ask(text, cwd=store.root, tools=["Read", "Grep", "Glob"], schema=ANSWER)
    except (OSError, RuntimeError, ValueError) as error:
        raise KeepError(f"the model gave no answer: {error}") from error
    items, refused = [], []
    for item in (answer.data or {}).get("checks", []):
        fixes = [store.requests[name.partition("#")[0]] for name in item.get("proves", []) if name.startswith("bug-")
                 and name.partition("#")[0] in store.requests]
        commit = next((one["source"].split()[1] for one in fixes if one.get("source", "").startswith("commit ")), "")
        item = {**item, **({"before": f"{commit}~1"} if commit else {})}
        try:
            item_check(store, checked_item(item))
        except KeepError as error:
            refused.append(str(error))
        else:
            items.append(item)
    return items, refused, answer.cost_usd or 0.0


def learn_items(store: Store, items: list[dict]) -> tuple[list[dict], list[str]]:
    """Records those that the program passes. Returns the outcomes, and what could not be used."""
    outcomes, refused = [], []
    for item in items:
        try:
            outcomes.append(add_item(store, item))
        except KeepError as error:
            refused.append(str(error))
    return outcomes, refused
