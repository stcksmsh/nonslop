"""Compares the fast program's small hooks and its reader of settings with Python:
`python3 tests/guard_small.py <binary> [seed] [count]`.

worktree-owner, the late start context and the context budget refuse nothing, but they keep counts and markers in
scratch. So each call is made twice from the same files: what the program answers itself must leave the files Python
leaves and Python must have nothing to say, and after what it hands over Python must end as if it was asked alone.
"""
from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from pathlib import Path
from unittest import mock

ANSWERED, UNSURE = 42, 43  # exit codes in fast/main.go
PLUGIN = Path(__file__).resolve().parent.parent / "plugin"
SMALL = (("log_event", "worktree-owner"), ("session_start", "--late"), ("context_budget", ""))
SETTINGS = ("CLAUDE_CODE_REMOTE", "NONSLOP_BUDGET_TOKENS", "CLAUDE_CODE_AUTO_COMPACT_WINDOW", "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE")
CONFIGS = (*[""] * 24, "[context]\nbudget_tokens = 900\n", "[context]\nbudget_tokens = 0\n", "[context]\nbudget_tokens = -5\n",
           "[context]\nbudget_tokens = 'many'\n", "[context]\nbudget_tokens = true\n", "[context]\nbudget_tokens = 40_000\n",
           "[context]\ncloud_base_tokens = 10\nbudget_tokens = 500\n", "[context]\ncloud_base_tokens = 0\n", "context = 3\n",
           "[env]\nscratch = 'other/tmp'\n", "[env]\nscratch = 3\n", "[done]\nplain = true\nrequire = ['x']\n", "[done]\nrequire = 'x'\n",
           "[done]\nstop_retries = '2'\n", "[rules]\nnotes = ['a', \"b\"]\n", "[rules]\nnotes = 1\n", "[commands]\ntest = 'x'\n",
           "commands = 'x'\n", "[merge]\npolicy = 'odd'\n", "this is no toml\n", "[state]\nfile = 'S.md'\n", "[state]\nfile = []\n")
STORED = ("0", "17", "1200", "3590", "800000", "-4", "", " 12\n", "x", "1_0", "1e3", "9" * 30)
NUMBERS = ("", "0", "100", "80", "1000", " 500 ", "-3", "x", "1_000", "25000", "500000", "40000.5", "+7")
VALUES: tuple = ("", "ls", "caf\u00e9 \U0001f600", 'a"b\\c\n\t\x01\x7f', None, True, False, 0, -12, 1.5, 0.1, 1e30, 1e-7, 100000000.25, [], {}, [1, [2, "x"]],
                 {"command": "git worktree add x"}, {"a": {"b": [None]}, "c": "d" * 4000}, "x" * 3500, "\u2028", *["plain text " * n for n in range(1, 60)], "\ud800")


def transcript(r: random.Random) -> bytes:
    lines = []
    for _ in range(r.randrange(6)):
        usage: object = {key: r.choice([5, 400, 100_000, 0, None, "7", True, 2.5]) if r.random() < .05 else r.choice([5, 400, 60_000])
                         for key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens") if r.random() < .9}
        entry: dict = {"type": r.choice(["assistant", "assistant", "assistant", "user"]),
                       "message": {"model": r.choice(["m", "m", "m", "<synthetic>"]), "usage": r.choice([usage, usage, usage, None, []])}}
        if r.random() < .3:
            entry["isSidechain"] = r.choice([True, True, False, False, False, None, 0, 1, "", "x"])
        if r.random() < .1:
            entry = {"type": "system", "subtype": r.choice(["compact_boundary", "other"]), "usage": 1}
        text = json.dumps(entry).encode()
        lines.append(r.choice([text] * 60 + [text[:-3], text + b" x", b'["usage"]', b'"usage" \xff']))
    return r.choice([b"\n", b"\n", b"\n", b"\r\n", b"\x0b\n"]).join(lines) + r.choice([b"\n", b""])


def small_call(r: random.Random, root: Path) -> dict:
    call: dict = {"cwd": str(r.choice([root, root, root / "sub", root.parent / "nowhere", root.parent / "linked"])),
                  "session_id": r.choice(["s1"] * 12 + ["a/b c", "a/b c", "", None]),
                  "hook_event_name": r.choice(["PostToolBatch", "PostToolBatch", "PostToolUse", "PostToolUse", "PostToolUse", "PostToolBatch", "UserPromptSubmit"]),
                  "tool_name": r.choice(["Bash"] * 6 + ["Skill", "Read"]),
                  "tool_input": r.choice([{"command": "git worktree add x"}, {"command": "ls"}, {"command": "ls", "x": r.choice(VALUES)}]
                                        if r.random() < .95 else VALUES), "tool_response": r.choice(VALUES)}
    if r.random() < .1:
        call["agent_id"] = r.choice(["a1", "", None])
    if r.random() < .5:
        call["transcript_path"] = r.choice([str(root.parent / "t.jsonl")] * 5 + ["", "/nowhere", None])
    if r.random() < .4:
        call["context_window"] = r.choice([{"context_window_size": r.choice([200_000, 1_000_000, 400, 0, -1, True, "9", 1.5, None])}, None, 3, {}])
    if call["hook_event_name"] == "PostToolBatch":
        call["tool_calls"] = r.choice([[{"tool_input": r.choice(VALUES), "tool_response": r.choice(VALUES)} for _ in range(r.randrange(4))], None, "x", [3]])
    for key in [k for k in call if r.random() < .01]:
        del call[key]
    return call


def files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def put(root: Path, held: dict[str, bytes]) -> None:
    for name in files(root).keys() - held.keys():
        (root / name).unlink()
    for name, data in held.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)


def python_run(name: str, word: str, call: dict) -> str:
    """What the Python hook prints or fails with, "" for neither."""
    module, out = importlib.import_module(name), io.StringIO()
    for holder in (module, importlib.import_module("nonslop_config")):
        for thing in vars(holder).values():
            if callable(getattr(thing, "cache_clear", None)):
                thing.cache_clear()
    with (mock.patch.object(sys, "argv", [name, *([word] if word else [])]), mock.patch.object(sys, "stdin", io.StringIO(json.dumps(call))),
          contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO())):
        try:
            code = module.main()
        except (OSError, ValueError, TypeError, AttributeError, LookupError, SystemExit) as error:
            return f"{type(error).__name__}: {error}"
    return out.getvalue().strip() or (f"exit {code}" if code else "")


def compare_small(binary: str, seed: int, count: int) -> tuple[Counter, list[tuple]]:
    if str(PLUGIN / "scripts") not in sys.path:
        sys.path.insert(0, str(PLUGIN / "scripts"))
    r, counts, bad = random.Random(seed), Counter(), []
    with tempfile.TemporaryDirectory() as folder:
        top = Path(folder).resolve()
        root = top / "p"
        for made in (root / ".git", root / "sub", top / "nowhere", top / "linked"):
            made.mkdir(parents=True)
        (top / "linked" / ".git").write_text("gitdir: /nowhere\n", encoding="utf-8")
        (top / "linked" / ".nonslop.toml").write_text("", encoding="utf-8")
        for _ in range(count):
            settings = {name: "true" if name == SETTINGS[0] else r.choice(NUMBERS) for name in SETTINGS if r.random() < .2}
            before = {"p/.nonslop.toml": r.choice(CONFIGS).encode(), "linked/.nonslop.toml": b"", "linked/.git": b"gitdir: /nowhere\n",
                      "t.jsonl": transcript(r)}
            for session in ("s1", "a_b_c"):
                for suffix in (".txt", ".late", ".sent", ".window", ".context"):
                    if r.random() < .6:
                        before[f"p/{r.choice(['.claude/tmp', '.claude/tmp', 'other/tmp'])}/nonslop/sessions/{session}{suffix}"] = r.choice(STORED[:4] if r.random() < .8 else STORED).encode()
            call, (name, word) = small_call(r, root), r.choice(SMALL)
            put(top, before)
            env = {key: value for key, value in os.environ.items() if key not in SETTINGS} | settings
            with mock.patch.dict(os.environ, env, clear=True):
                code = subprocess.run([binary, "hook", str(PLUGIN), f"scripts/{name}.py", *([word] if word else [])],
                                      input=json.dumps(call).encode(), capture_output=True, check=False).returncode
                after = files(top)
                put(top, before)
                case = (name, settings, before, call)
                counts[name, code] += 1
                said, end = python_run(name, word, call), files(top)
                if code == ANSWERED and (said or end != after):
                    bad.append((case, said, {k: (v, after.get(k)) for k, v in end.items() if after.get(k) != v}))
                elif code not in (ANSWERED, UNSURE):
                    bad.append((case, "ended with", code))
                elif code == UNSURE and after != before:  # then Python goes on from what the program left
                    put(top, after)
                    if (python_run(name, word, call), files(top)) != (said, end):
                        bad.append((case, "handed over with other files", {k: v for k, v in after.items() if before.get(k) != v}))
    return counts, bad


LINES = ("[done]", "[a.b]", "[a]", '["a"]', "[ a . b ]", "[[a]]", "a = 1", "b = true", "b = false # x", "a.b = 1", '"a b" = 2', "'a' = 3",
         "c = 'x'", r'c = "x\ty\u00e9\\"', "d = [\"x\", 'y']", "d = [\n  'x', # why\n  'y',\n]", "d = []", "d = [1, 'x']", "e = 1_000", "e = 0x1f",
         "e = -5", "e = +5", "e = 05", "e = -0", "e = 1__0", "e = 1.5", "e = 2026-01-01", "e = inf", 'f = """a\nb"""', "f = '''a'''", "f = {a = 1}",
         "g = 'it''s'", "\u00e9 = 1", "h = 'x' y", "h = [ 'x' 'y' ]", "h = [,]", "h = ['x',,]", 'h = "\u00e9 \U0001f600"', r'h = "\x41"',
         r'h = "\U0001F600"', r'h = "\ud800"', r'h = "\e"', "h = '\\'", "1 = 1", "-_ = 1", "h =", "= 1", "h = '\t'", "[]", "[a", "[a] b", "[a]b = 1")
ODD = ("[", "]", "=", ".", ",", "\n", "\r\n", "\r", " ", "\t", "#", '"', "'", '"""', "\\", "{", "\0", "\x7f", "\u2028", "a", "1", "_", "-", "9" * 25)


def compare_toml(binary: str, seed: int, count: int) -> tuple[int, int, list[tuple]]:
    """How many settings files were asked about, how many the program read, and those tomllib reads differently."""
    r = random.Random(seed)
    texts = ["".join(r.choice(LINES) + r.choice(["\n", "\n", "\n", "\r\n", " \n", ""]) if r.random() < .9 else r.choice(ODD)
                     for _ in range(r.randrange(1, 7))) for _ in range(count)]
    done = subprocess.run([binary, "toml"], input="\x1e".join(texts).encode(), capture_output=True, check=True).stdout.decode()
    both, bad = 0, []
    for text, line in zip(texts, done.split("\n")[:-1], strict=True):
        got = json.loads(line)
        if isinstance(got, str) and "crash" not in got:
            continue
        both += 1
        try:
            read: object = tomllib.loads(text)
        except ValueError as error:
            read = str(error)
        if json.dumps(read, sort_keys=True, default=str) != json.dumps(got, sort_keys=True):  # as text, for True == 1
            bad.append((text, read, got))
    return count, both, bad


if __name__ == "__main__":
    start, number = (int(n) for n in (sys.argv[2:] + ["1", "2000"][len(sys.argv) - 2:]))
    asked, wrong = compare_small(sys.argv[1], start, number)
    print(dict(asked), len(wrong), "different", *(str(w)[:900] for w in wrong[:8]), sep="\n")
    texts_asked, texts_read, unlike = compare_toml(sys.argv[1], start, 10 * number)
    print(f"{texts_asked} settings files, {texts_read} read by the program, {len(unlike)} differently", *unlike[:8], sep="\n")
    raise SystemExit(1 if wrong or unlike else 0)
