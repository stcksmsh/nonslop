"""Which recorded commands may run on this machine outside the sandbox: only those that this machine's user let in.

A line of the trust file is the hash of one check's calls, or of the settings that decide what runs. The file is in
the user's own state folder and never in the repository or its .git, so nothing that is cloned, merged or edited can
add to it. A check runs here when both its own hash and that of the settings are in it.

Hashes get in when keep records a command given to it here, or when the user says so in `keep check --trust`. The
examples of a learned text get in as `asked`, which counts only while they are plain calls of the project's own
program: a text can hold any command.
"""
import ast
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path

from keep_marks import visible
from keep_replay import entry_points
from keep_requests import RUNNERS, SOURCE
from keep_store import KeepError, Local, Store, call_of, digest, git

# What decides what runs, where, and with which of the user's own values.
DECIDING = ("build", "serve", "python", "port", "link", "env", "pass_env", "where", "image", "programs",
            "learn_prompts")
TESTERS = {"pytest", "unittest", "tox", "nox", "mypy", "ruff", "black", "flake8", "coverage", "pip", "venv", "build",
           "compileall", "py_compile", "http.server", "doctest"}
# Modules that only compute: a function whose module needs nothing else can be called with made-up values.
PURE = set(("__future__ abc array base64 binascii bisect calendar cmath collections colorsys contextlib copy csv "
            "dataclasses datetime decimal difflib enum fractions functools graphlib hashlib heapq html io ipaddress "
            "itertools json keyword locale math numbers operator pprint re statistics string struct textwrap time "
            "tokenize types typing unicodedata zlib zoneinfo").split())
# Ordinary tools that start no other program and write only where they are told to.
READERS = set("echo printf cat head tail sort uniq wc cut tr grep ls cmp diff seq true false test [ sleep".split())
WRITERS = set("mkdir touch cp mv rm".split())
BUILDERS = {"go": ("build", "vet"), "cargo": ("build",), "npm": ("run", "start"), "dotnet": ("run",)}
# The options of build tools that may come before the program's own: others can name a program that they start.
OPTIONS = {"--", "-o", "-v", "-r", "--release", "-q", "--quiet", "--bin", "--example", "--locked", "--offline", "-s",
           "--silent"}
# What an example may write without a question. Another kind may be code, or the settings of a tool that runs code.
DATA = set(".txt .md .csv .tsv .json .jsonl .yaml .yml .xml .html .log .dat .in .out .diff .patch .sql .png .jpg".split())
STEERS = set("package.json composer.json deno.json tsconfig.json global.json project.json pom.xml pubspec.yaml "
             "pnpm-workspace.yaml CMakeLists.txt requirements.txt Makefile makefile GNUmakefile Rakefile Gemfile".split())
BUILTIN = set("eval exec command source . trap alias set export unset builtin".split())  # of the shell itself
# Variables that make an ordinary tool start or load something else.
STEERING = re.compile(r"(?!PYTHONPATH=|NODE_ENV=)(?:GO|CARGO|RUST|NODE|NPM|PYTHON|PERL|RUBY|LD_|DYLD_|JAVA|JDK|GIT|DOTNET|"
                      r"BASH|MAKE|(?:PATH|SHELL|HOME|PAGER|EDITOR|VISUAL)=)")
ELSEWHERE = re.compile(r"(?:-{1,2}[\w-]*=?|[\w.+-]*[=:])?[/~]|(?:.*[/=:])?\.\.(?:/|$)", re.DOTALL)
OPERATORS = ("&&", "||", ";", "|")


# -- the file


def trust_file(local: Local) -> Path:
    """One per project folder; the worktrees of a repository share theirs."""
    state = os.environ.get("XDG_STATE_HOME", "")
    folder = Path(state) if os.path.isabs(state) else Path.home() / ".local" / "state"
    if folder.resolve().is_relative_to(local.root):  # there the repository could hold it
        raise KeepError(f"the state folder {folder} is inside the project, so what it says cannot be trusted; set "
                        "XDG_STATE_HOME to a folder of your own")
    common = git(["rev-parse", "--path-format=absolute", "--git-common-dir"], local.root)
    place = [common, git(["rev-parse", "--show-prefix"], local.root)] if common else [str(local.root)]
    return folder / "nonslop" / "keep" / digest(place)[:16] / "trusted"


def lines_of(store: Store) -> set[str]:
    path = trust_file(store)
    return set(path.read_text(encoding="utf-8").split("\n")) if path.is_file() else set()


def note(store: Store, lines: list[str]) -> None:
    known = lines_of(store)
    new = [line for line in dict.fromkeys(lines) if line not in known]
    if new:
        path = trust_file(store)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with path.open("a", encoding="utf-8") as handle:  # appended, so two sessions cannot lose each other's
            handle.write("".join(line + "\n" for line in new))


def trust(store: Store, checks: list[dict]) -> None:
    """For commands that were given to keep here."""
    note(store, [f"runs {digest(call_of(check))}" for check in checks])


def trust_example(store: Store, check: dict) -> None:
    """For an example of a text that was given to keep here."""
    note(store, [f"asked {digest(call_of(check))}"])


def trust_like(store: Store, check: dict, parts: list[dict]) -> None:
    """For a check that is put together from others: it is trusted when every one of them is."""
    if not untrusted(store, parts):
        trust(store, [check])


# -- the settings


def deciding(store: Store) -> dict:
    return {name: store.settings[name] for name in DECIDING if name in store.settings}


def settings_line(store: Store) -> str:
    return f"settings {digest(deciding(store))}"


def settings_trusted(store: Store) -> bool:
    """No settings are fine as long as there never were any: taking `where` away must not let a check out."""
    known = lines_of(store)
    return settings_line(store) in known or not deciding(store) and not any(
        line.startswith("settings ") for line in known)


def change_settings(store: Store, **changes: str) -> None:
    """Sets what the user or their agent gave on the command line. What was untrusted before stays so."""
    trusted, before = settings_trusted(store), settings_line(store)
    store.save_settings(**changes)
    if trusted:
        note(store, [before, settings_line(store)])


# -- the question


def untrusted(store: Store, checks: Iterable[dict]) -> set[str]:
    """The ids of the checks that may not run on this machine outside the sandbox."""
    if not settings_trusted(store):
        return {check["id"] for check in checks}
    known = lines_of(store)
    found = set()
    for check in checks:
        mark = digest(call_of(check))
        if f"runs {mark}" not in known and not (f"asked {mark}" in known and plain(store, check)):
            found.add(check["id"])
    return found


def shown(store: Store, checks: list[dict]) -> list[str]:
    """Everything that would run, with nothing left out and nothing that a terminal would act on."""
    lines = []
    if not settings_trusted(store):
        lines.append("settings (.nonslop/keep/keep.toml):")
        lines += [f"  {name} = {item!r}" for name, item in deciding(store).items()] or ["  none any more"]
    for check in checks:
        lines.append(check["id"])
        for name, text in check.get("files", {}).items():
            lines += [f"  file {name}:", *(f"    | {line}" for line in text.split("\n"))]
        for step in check["step"]:
            for kind in ("run", "request", "python", "stdin", "headers", "body"):
                if kind in step:
                    first, *rest = str(step[kind]).split("\n")
                    lines += [f"  {kind}: {first}", *(f"    | {line}" for line in rest)]
    return [visible(line) for line in lines]


def ask_user(store: Store, checks: list[dict]) -> None:
    """Shows what would run and trusts exactly that when the user at the terminal says yes."""
    if os.environ.get("CLAUDECODE"):
        raise KeepError("only the user decides what may run on this machine outside the sandbox. An agent cannot answer "
                        "this; the user can type the command in a terminal of their own")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise KeepError("--trust asks a question, so it needs a terminal")
    names = untrusted(store, checks)
    asked = [check for check in checks if check["id"] in names]
    if not asked and settings_trusted(store):
        print("everything here is trusted already")
        return
    new = [f"runs {digest(call_of(check))}" for check in asked]
    print("\n".join(shown(store, asked)))
    print(f"\nThis runs on this machine without the sandbox, now and at the end of each turn of an agent "
          f"({len(asked)} {'check' if len(asked) == 1 else 'checks'}).")
    try:
        answer = input("Let it run? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        raise KeepError("nothing was trusted")
    note(store, [settings_line(store), *new])


# -- plain calls of the project's own program


def scan(command: str) -> list[tuple[str, str]] | None:
    """The words and operators of a shell line, None when it has anything a plain line has not: a variable, a
    substitution, a group, a second line. A here-document at its end is left out when nothing in it is replaced."""
    found: list[tuple[str, str]] = []
    word: str | None = None
    until: list[tuple[str, bool, bool]] = []  # the here-document: its last line, whether tabs go, whether it is literal
    at = 0

    def end() -> None:
        nonlocal word
        if word is not None:
            found.append(("word", word))
        word = None

    while at < len(command):
        rest = command[at:]
        char = rest[0]
        if char in " \t":
            end()
        elif char == "\n":
            if len(until) != 1 or not here_document(rest[1:], *until[0]):
                return None
            break
        elif char == "\\":
            if len(rest) == 1:
                return None
            if rest[1] != "\n":
                word = (word or "") + rest[1]
            at += 1
        elif char == "'":
            close = rest.find("'", 1)
            if close < 0:
                return None
            word = (word or "") + rest[1:close]
            at += close
        elif char == '"':
            quoted = re.match(r'"((?:[^"\\$`]|\\[\s\S])*)"', rest)
            if not quoted:
                return None
            word = (word or "") + re.sub(r'\\(["\\$`])', r"\1", quoted[1]).replace("\\\n", "")
            at += quoted.end() - 1
        elif here := re.match(r"<<(-?)[ \t]*(['\"]?)(\w+)\2(?=[\s|&;>]|$)", rest):
            end()
            until.append((here[3], bool(here[1]), bool(here[2])))
            at += here.end() - 1
        elif both := re.match(r"\d?>&\d(?=[\s|&;]|$)", rest) if word is None else None:
            at += both.end() - 1
        elif to := re.match(r"\d?(>>|>(?![>&|])|<(?![<>&]))", rest) if word is None or char in "<>" else None:
            end()
            found.append(("to", to[1]))
            at += to.end() - 1
        elif char in "|&;":
            operator = next((one for one in OPERATORS if rest.startswith(one)), "")
            if not operator or rest[len(operator):len(operator) + 1] in tuple("|&;"):
                return None
            end()
            found.append(("then", operator))
            at += len(operator) - 1
        elif char in "$`(){}<>" or char == "#" and word is None or not char.isprintable():
            return None
        else:
            word = (word or "") + char
        at += 1
    end()
    return found


def here_document(text: str, last: str, tabs: bool, literal: bool) -> bool:
    lines = [line.lstrip("\t") if tabs else line for line in text.rstrip("\n").split("\n")]
    return last in lines and lines.index(last) == len(lines) - 1 and (literal or not re.search(r"[$`\\]", text))


def commands_of(command: str) -> list[tuple[list[str], list[str]]] | None:
    """Each command of a plain line: its words, and the files it is redirected to or from. None for any other line."""
    parts: list[tuple[list[str], list[str]]] = [([], [])]
    into = False
    for kind, text in scan(command) or [("then", "")]:
        if into and kind != "word":
            return None
        if kind == "then":
            parts.append(([], []))
        elif kind == "word":
            parts[-1][1 if into else 0].append(text)
        into = kind == "to"
    if into or any(ELSEWHERE.match(word) for part in parts for words in part for word in words):
        return None  # a path of this machine is no part of the project
    return parts if all(words for words, _ in parts) else None


def own_words(store: Store, words: list[str]) -> bool:
    """Whether the words call the project's own program."""
    while words and re.match(r"[A-Z_]+=", words[0]):
        if STEERING.match(words[0]):
            return False
        words = words[1:]
    if not words or words[0] in BUILTIN:
        return False
    head, rest = words[0], words[1:]
    if head == "go":
        return rest[:1] == ["run"] and len(rest) > 1 and (rest[1].startswith(".") or rest[1].endswith(".go"))
    if head == "cargo":
        return rest[:1] == ["run"] and known_options(rest)
    if head in store.settings.get("programs", ()) or head in entry_points(store.root):
        return True
    if head in RUNNERS:
        if rest[:1] == ["-m"] and len(rest) > 1:
            place = store.root / rest[1].split(".")[0]
            return rest[1] not in TESTERS and any(
                path.exists() for path in (place, place.with_suffix(".py"), store.root / "src" / place.name))
        return bool(rest) and SOURCE.search(rest[0]) is not None and not rest[0].startswith("-") and not re.match(
            r"(?:.*/)?(?:test_|conftest)|tests?/", rest[0])
    return "/" in head


def known_options(words: list[str]) -> bool:
    before = words[:words.index("--")] if "--" in words else words
    return all(word in OPTIONS for word in before if word.startswith("-"))


def own_call(store: Store, command: str) -> bool:
    """Whether the line does nothing but call the project's own program with words, and that program is there."""
    parts = commands_of(command)
    if not parts or len(parts) != 1 or parts[0][1] or "<<" in command or not own_words(store, parts[0][0]):
        return False
    words = [word for word in parts[0][0] if not re.match(r"[A-Z_]+=", word)]
    path = words[1] if words[0] in RUNNERS else words[0]
    return "/" not in words[0] and not SOURCE.search(path) or (store.root / path).is_file()


def plain_line(store: Store, command: str) -> bool:
    """Whether the line only calls the project's program and ordinary tools, and touches no code."""
    parts = commands_of(command)
    if not parts:
        return False
    for words, files in parts:
        head = words[0]
        if any(is_code(store, name) or linked(store, name) for name in files):
            return False
        if own_words(store, words):
            continue
        if head in BUILDERS and words[1:2] and words[1] in BUILDERS[head] and known_options(words) and not any(
                "@" in word for word in words):
            continue
        if head in READERS and not (head == "sort" and any(word.startswith("--") for word in words)):
            continue
        if head in WRITERS and not any(is_code(store, word) or linked(store, word) for word in words[1:]):
            continue
        return False
    return True


def is_code(store: Store, name: str) -> bool:
    """Whether what is written there may be run, or tell a tool what to run: all but the usual kinds of data."""
    path = Path(name)
    if path.name in STEERS or any(part.startswith(".") for part in path.parts):
        return True
    return path.suffix not in DATA if path.suffix else (store.root / name).is_file()


def brought_code(store: Store, check: dict) -> str:
    """The first file given with the check that is more than data, or that would be written outside the copy."""
    return next((name for name in check.get("files", {}) if is_code(store, name) or linked(store, name)), "")


def linked(store: Store, name: str) -> bool:
    """Whether a tool could reach a folder that is the project's real one, or through a link of the project."""
    top = store.root / name.removeprefix("./").split("/")[0]
    return any(mark in name for mark in "*?[") or top.is_symlink() or top.name in {
        *store.settings.get("link", ()), ".venv", "venv", "node_modules", "vendor"}


def imports(tree: ast.Module) -> set[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {name.name for name in node.names}
        elif isinstance(node, ast.ImportFrom):
            found.add("." * node.level + (node.module or ""))
    return found


def plain_python(store: Store, source: str) -> str:
    """Why the line is more than a use of the project's modules, "" when it is not."""
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        return str(error)
    for name in imports(tree):
        place = name.split(".")[0]
        if name.startswith(".") or place not in PURE and not any(
                (top / part).exists() for top in (store.root, store.root / "src") for part in (place, place + ".py")):
            return f"it imports {name}, which is no module of the project"
    for node in ast.walk(tree):
        word = getattr(node, "id", None) or getattr(node, "attr", None) or ""
        if word in ("open", "eval", "exec", "compile", "getattr", "setattr", "vars", "globals") or "__" in word:
            return f"it uses {word}"
    return ""


def plain(store: Store, check: dict) -> bool:
    return not brought_code(store, check) and all(
        plain_line(store, step["run"]) if "run" in step else
        not plain_python(store, step["python"]) if "python" in step else True for step in check["step"])


def waiting(store: Store, names: list[str]) -> str:
    """What the checks would run, for a line that tells the user of them. What does not fit is counted, so that nothing
    can hide behind a long harmless start."""
    found = list(dict.fromkeys(str(step.get("run") or step.get("request") or step["python"])
                               for name in names for step in store.checks[name]["step"]))
    short = [f"`{one[:300]}`" + (f" and {len(one) - 300} more characters" if len(one) > 300 else "") for one in found[:5]]
    return "; ".join(short) + (f" and {len(found) - 5} more commands" if len(found) > 5 else "")
