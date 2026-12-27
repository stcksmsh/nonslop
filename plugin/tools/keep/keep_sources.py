"""Finds behaviours to record where no request states them: commands run in a session, public Python functions, commits
that fixed a bug, and, when asked for, a model that writes checks for the requirements that have none.

Whatever is found here was not typed by the user as a check, so only plain calls of the project's own program are run.
"""
import ast
import json
import re
import sys
from pathlib import Path

from keep_change import add_item
from keep_learn import freeze, make_check
from keep_marks import MARK
from keep_replay import entry_points
from keep_requests import RUNNERS, segments
from keep_run import listed_files, record
from keep_store import KeepError, Store, call_of, digest, git, slug, today

SESSION_LIMIT = 40
TESTERS = {"pytest", "unittest", "tox", "nox", "mypy", "ruff", "black", "flake8", "coverage", "pip", "venv", "build",
           "compileall", "py_compile", "http.server", "doctest"}
# Modules that only compute: a function whose module needs nothing else can be called with made-up values.
PURE = set(("__future__ abc array base64 binascii bisect calendar cmath collections colorsys contextlib copy csv "
            "dataclasses datetime decimal difflib enum fractions functools graphlib hashlib heapq html io ipaddress "
            "itertools json keyword locale math numbers operator pprint re statistics string struct textwrap time "
            "tokenize types typing unicodedata zlib zoneinfo").split())
VALUES = {"str": ["", "a b", "Hello, World"], "int": [0, 1, -1, 12], "float": [0.0, 1.5, -2.25], "bool": [False, True],
          "bytes": [b"", b"ab"], "list[str]": [[], ["b", "a", "b"]], "list[int]": [[], [3, 1, 2, 1]],
          "list[float]": [[], [2.5, 1.0]], "list": [[], [3, 1, 2]], "dict": [{}, {"a": 1}], "dict[str,int]": [{}, {"b": 2, "a": 1}],
          "dict[str,str]": [{}, {"k": "v"}], "tuple": [(), (1, 2)], "set[str]": [set(), {"a"}], "set[int]": [set(), {1}]}
HANDS = {"open", "input", "exec", "eval", "exit", "quit", "breakpoint", "__import__"}  # built in, but not only computing
CALLS = 8  # per function
WRONG_CALL = re.compile(r"(?:TypeError|AttributeError|ImportError|ModuleNotFoundError|NameError)\b")
FIX = re.compile(r"\b(?:fix(?:e[sd])?|bug(?:s|fix)?|regression|hotfix|crash(?:e[sd])?)\b", re.IGNORECASE)
NO_FIX = re.compile(r"\b(?:typos?|lint\w*|ci|tests?|docs?|readme|format\w*|typing|types?|flaky|build|changelog|merge)\b",
                    re.IGNORECASE)


def own_call(store: Store, command: str) -> bool:
    """Whether the line does nothing but call the project's own program with words: no pipe, redirection, second
    command or inline code."""
    if re.search(r"[|&;<>()`\n]|\$[({]", re.sub(r"'[^']*'", "", re.sub(r'"[^"$`]*"', "", command))):
        return False
    parts = segments(command)
    if not parts or len(parts) != 1:
        return False
    words = parts[0]
    while words and re.match(r"[A-Z_]+=", words[0]):
        words = words[1:]
    if not words or any(re.match(r"(?:--?[\w-]+=)?(?:/|~|\.\./)", word) for word in words[1:]):
        return False  # a path of this machine is no part of the project
    head, rest = words[0], words[1:]
    if head in ("go", "cargo"):
        return rest[:1] == ["run"]
    if head in store.settings.get("programs", ()) or head in entry_points(store.root):
        return True
    if head.rsplit("/", 1)[-1] in RUNNERS and "/" not in head:
        if rest[:1] == ["-m"] and len(rest) > 1:
            place = store.root / rest[1].split(".")[0]
            return rest[1] not in TESTERS and any(
                path.exists() for path in (place, place.with_suffix(".py"), store.root / "src" / place.name))
        return bool(rest) and not rest[0].startswith("-") and (store.root / rest[0]).is_file() and not re.match(
            r"(?:.*/)?(?:test_|conftest)|tests?/", rest[0])
    return "/" in head and not head.startswith(("/", "~", "..")) and (store.root / head).is_file()


# -- a session's own commands


def newest_transcript(root: Path) -> Path:
    folder = Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(root))
    found = sorted(folder.glob("*.jsonl"), key=lambda path: path.stat().st_mtime)
    if not found:
        raise KeepError(f"no Claude Code session of this project was found in {folder}; name a transcript file")
    return found[-1]


def session_commands(store: Store, transcript: Path) -> list[str]:
    """The calls of the project's program that the session made, the latest ones when there are many."""
    found: dict[str, None] = {}
    for line in transcript.read_text(encoding="utf-8", errors="replace").split("\n"):
        try:
            content = json.loads(line)["message"]["content"]
        except (ValueError, KeyError, TypeError):
            continue
        for part in content if isinstance(content, list) else []:
            if not isinstance(part, dict) or part.get("name") != "Bash":
                continue
            for command in re.split(r"\s*(?:&&|;|\n)\s*", str(part.get("input", {}).get("command", ""))):
                command = re.sub(r"\s*(?:2>&1|2>/dev/null|\|\s*(?:head|tail|cat)\b[^|]*)\s*", "", command).strip()
                if command and own_call(store, command):
                    found.pop(command, None)
                    found[command] = None
    return list(found)[-SESSION_LIMIT:]


def learn_commands(store: Store, commands: list[str]) -> dict[str, tuple[str, list[str]]]:
    """Records each command as it behaves now. A failing one counts too, unless it crashes."""
    checks = [make_check([{"run": command}], origin="observed", proves=[]) for command in commands]
    checks = [check for check in checks if check["id"] not in store.checks]
    store.trust([digest(call_of(check)) for check in checks])
    outcomes: dict[str, tuple[str, list[str]]] = {}
    expected = []
    for name, one in (record(store, checks) if checks else {}).items():
        check = next(check for check in checks if check["id"] == name)
        code = one["runs"][0]["steps"][0]["exit"] if one["runs"] else 0
        if one["why"] or code in ("timeout", 126, 127):
            outcomes[name] = one["why"] or "it cannot run here", []
            continue
        check["step"][0]["shown"] = {"exit": code}
        expected.append(check)
    return outcomes | freeze(store, expected)


# -- Python functions


def module_of(path: str) -> str:
    parts = list(Path(path).with_suffix("").parts)
    if parts[0] == "src":
        parts = parts[1:]
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def imports(tree: ast.Module) -> set[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {name.name for name in node.names}
        elif isinstance(node, ast.ImportFrom):
            found.add("." * node.level + (node.module or ""))
    return found


def needs(store: Store, path: str, seen: set[str], part: ast.Module | None = None) -> set[str]:
    """The modules outside PURE that the file, or `part` of it, imports, also through the project's own modules."""
    seen.add(path)
    missing = set()
    for name in imports(part or ast.parse((store.root / path).read_text(encoding="utf-8"))):
        if name.split(".")[0] in PURE:
            continue
        top = store.root / ("src" if path.startswith("src/") else "")
        bare = name.lstrip(".")
        level = len(name) - len(bare)
        start = (store.root / path).parents[level - 1] if level else top
        place = start.joinpath(*bare.split(".")) if bare else start
        options = [place.with_suffix(".py"), place / "__init__.py"]
        own = next((option.relative_to(store.root).as_posix() for option in options if option.is_file()), None)
        if own is None:
            missing.add(name)
        elif own not in seen:
            missing |= needs(store, own, seen)
    return missing


def reach(store: Store, path: str, names: set[str]) -> set[str]:
    """The modules outside PURE that these names of the file use, directly or through what they call."""
    tree = ast.parse((store.root / path).read_text(encoding="utf-8"))
    own = {part: node for node in tree.body for part in defined(node)}
    outside, waiting, seen = set(), list(names), set()
    while waiting:
        name = waiting.pop()
        if name in seen or name not in own:
            continue
        seen.add(name)
        node = own[name]
        outside |= needs(store, path, set(), ast.Module([node], []))  # also imports inside a function
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            used = {part.id for part in ast.walk(node) if isinstance(part, ast.Name)}
            waiting += used
            outside |= used & HANDS
    return outside


def defined(node: ast.stmt) -> set[str]:
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return {(name.asname or name.name).split(".")[0] for name in node.names}
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    return {part.id for part in ast.walk(node) if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store)}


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


def learn_functions(store: Store, path: str) -> dict:
    """Records what the file's public functions return: for calls that stand in the project, and for made-up values
    when the module does nothing but compute."""
    try:
        tree = ast.parse((store.root / path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError) as error:
        raise KeepError(f"{path} cannot be read: {error}") from error
    functions = {node.name: node for node in tree.body
                 if isinstance(node, ast.FunctionDef) and not node.name.startswith(("_", "test")) and node.name != "main"}
    known = literal_calls(store, set(functions))
    kept, without = [], {}
    plans = {}
    for name, function in functions.items():
        outside = reach(store, path, {name})
        calls = known[name] + ([] if outside else made_up_calls(function))
        calls = list(dict.fromkeys(calls))[:CALLS]
        if calls:
            plans[name] = [{"python": f"from {module_of(path)} import {name}", "quiet": True},
                           *({"python": call} for call in calls)]
        else:
            without[name] = (f"it uses {', '.join(sorted(outside))}, so it is not called with made-up values"
                             if outside else "no call with plain values was found")
    checks = {name: make_check(steps, origin="observed", proves=[]) for name, steps in plans.items()}
    store.trust([digest(call_of(check)) for check in checks.values()])
    found = record(store, list(checks.values())) if checks else {}
    final = {}
    for name, check in checks.items():
        one = found[check["id"]]
        steady = [step for step, result in zip(check["step"][1:], one["step"][1:], strict=False)
                  if not WRONG_CALL.match(result.get("raises", "")) and "ended with" not in result.get("raises", "")
                  and not any(MARK.search(result.get(field, "")) for field in ("out", "raises"))]
        if not steady:
            without[name] = one["why"] or "no call gave a result that stays the same"
            continue
        final[name] = make_check([check["step"][0], *steady], origin="observed", proves=[])
        final[name]["title"] = f"{module_of(path)}.{name}"
    fresh = [check for check in final.values() if check["id"] not in store.checks]
    store.trust([digest(call_of(check)) for check in fresh])
    for name, one in (record(store, fresh) if fresh else {}).items():
        check = next(check for check in fresh if check["id"] == name)
        if not one["why"]:
            store.save_check({**check, "step": one["step"], "wrote": one["wrote"]})
            kept.append(name)
    return {"kept": kept, "without": without}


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

Commands known to work:
{known}

Requirements, each with its id for `proves`:
{open}
"""


def model_checks(store: Store) -> tuple[list[dict], list[str], float]:
    """Lets a model write checks for the requirements without one, and records those the program passes. Returns the
    outcomes, what was refused, and the cost in dollars."""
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
    outcomes, refused = [], []
    for item in (answer.data or {}).get("checks", []):
        trouble = next((why for step in item.get("step", []) if (why := not_plain(store, step))), "")
        if trouble:
            refused.append(trouble)
            continue
        fixes = [store.requests[name.partition("#")[0]] for name in item.get("proves", []) if name.startswith("bug-")
                 and name.partition("#")[0] in store.requests]
        commit = next((one["source"].split()[1] for one in fixes if one.get("source", "").startswith("commit ")), "")
        try:
            outcomes.append(add_item(store, {**item, **({"before": f"{commit}~1"} if commit else {})}))
        except KeepError as error:
            refused.append(str(error))
    return outcomes, refused, answer.cost_usd or 0.0


def not_plain(store: Store, step: dict) -> str:
    """Why a step written by a model is not run: it is more than a call of the project's own program."""
    if "run" in step and not own_call(store, step["run"]):
        return f"`{step['run']}` is no plain call of the project's program"
    if "python" in step:
        try:
            tree = ast.parse(step["python"])
        except SyntaxError as error:
            return f"`{step['python']}`: {error}"
        for name in imports(tree):
            place = name.split(".")[0]
            if name.startswith(".") or place not in PURE and not any(
                    (top / part).exists() for top in (store.root, store.root / "src") for part in (place, place + ".py")):
                return f"`{step['python']}` imports {name}, which is no module of the project"
        for node in ast.walk(tree):
            word = getattr(node, "id", None) or getattr(node, "attr", None) or ""
            if word in ("open", "eval", "exec", "compile", "getattr", "setattr", "vars", "globals") or "__" in word:
                return f"`{step['python']}` uses {word}"
    return ""
