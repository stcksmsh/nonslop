"""Which recorded commands may run on this machine outside the sandbox: only those that this machine's user let in.

A line of the trust file is the hash of one check's calls, or of the settings that decide what runs. The file is in
the user's own state folder and never in the repository or its .git, so nothing that is cloned, merged or edited can
add to it. A check runs here when both its own hash and that of the settings are in it.

A hash gets in when the user types the command as an argument of `keep add` at a terminal, or answers yes to the list
that shows it. Nothing here tries to tell a harmless command from a harmful one: a text can hold any command, and every
rule that would let some of them through unseen can be got around.
"""
import os
import sys
import unicodedata
from collections.abc import Iterable
from pathlib import Path

from keep_marks import visible
from keep_store import KeepError, Local, Store, call_of, digest, git
from keep_user import inside_agent

# What decides what runs, where, and with which of the user's own values.
DECIDING = ("build", "serve", "python", "port", "link", "env", "pass_env", "secret_files", "where", "image",
            "learn_prompts")
WIDE = 200  # characters of a line of the list; a longer one goes on below, so that a terminal cannot cut it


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


def by_hand() -> bool:
    """Whether the user is typing this themselves: only their own arguments run without a question."""
    return not inside_agent() and sys.stdin.isatty()


def can_ask() -> bool:
    return by_hand() and sys.stderr.isatty()


def trust(store: Store, checks: list[dict]) -> None:
    """For commands that the user typed."""
    note(store, [f"runs {digest(call_of(check))}" for check in checks])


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
    """Sets what was given on the command line. What was untrusted before stays so, and so does what an agent gave."""
    trusted, before = settings_trusted(store), settings_line(store)
    store.save_settings(**changes)
    if trusted and by_hand():
        note(store, [before, settings_line(store)])


# -- the question


def untrusted(store: Store, checks: Iterable[dict]) -> set[str]:
    """The ids of the checks that may not run on this machine outside the sandbox."""
    if not settings_trusted(store):
        return {check["id"] for check in checks}
    known = lines_of(store)
    return {check["id"] for check in checks if f"runs {digest(call_of(check))}" not in known}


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
    return [part for line in lines for part in safe_line(line)]


def safe_line(line: str) -> list[str]:
    """The line as a terminal can show it whole, and by name what is not ASCII: some letters look like others."""
    text = visible(line)
    parts = [text[start:start + WIDE] for start in range(0, len(text), WIDE)] or [""]
    odd = [f"{char} {unicodedata.name(char, 'without a name')}" for char in dict.fromkeys(text) if not char.isascii()]
    more = f" and {len(odd) - 6} more" if len(odd) > 6 else ""
    return [parts[0], *(f"    ... {part}" for part in parts[1:]),
            *([f"    ^ letters that can look like others: {', '.join(odd[:6])}{more}"] * bool(odd))]


def ask_user(store: Store, checks: list[dict]) -> bool:
    """Shows what would run and trusts exactly that when the user at the terminal says yes."""
    if inside_agent():
        raise KeepError("only the user decides what may run on this machine outside the sandbox. An agent cannot answer "
                        "this; the user can type the command in a terminal of their own")
    if not can_ask():
        raise KeepError("--trust asks a question, so it needs a terminal")
    checks = list({check["id"]: check for check in checks}.values())
    names = untrusted(store, checks)
    asked = [check for check in checks if check["id"] in names]
    if not asked and settings_trusted(store):
        print("everything here is trusted already", file=sys.stderr)
        return True
    lines = [settings_line(store), *(f"runs {digest(call_of(check))}" for check in asked)]
    number = f"{len(asked)} {'check' if len(asked) == 1 else 'checks'}"
    print("\n".join(shown(store, asked)), file=sys.stderr)
    print(f"\nThis runs on this machine without the sandbox, now and at the end of each turn of an agent ({number}), "
          "also after the program they start has changed. Examples of one text may also run one after another, in "
          "the order of that text.\nLet it run? [y/N] ", file=sys.stderr, end="", flush=True)
    if sys.stdin.readline().strip().lower() not in ("y", "yes"):
        return False
    note(store, lines)
    return True


def waiting(checks: list[dict]) -> str:
    """What the checks would run, for a line that tells the user of them. What does not fit is counted, so that nothing
    can hide behind a long harmless start."""
    found = list(dict.fromkeys(str(step.get("run") or step.get("request") or step["python"])
                               for check in checks for step in check["step"]))
    short = [f"`{one[:300]}`" + (f" and {len(one) - 300} more characters" if len(one) > 300 else "") for one in found[:5]]
    return "; ".join(short) + (f" and {len(found) - 5} more commands" if len(found) > 5 else "")
