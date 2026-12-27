"""The fast hook program and the launcher that asks it: whatever is wrong with the program, Python answers.

The launcher is tested with fake programs; the parts that need the real one are left out, loudly, where Go is not
installed. The wide comparison is guard_fuzz.py. Run: python3 tests/test_guard_fast.py
"""
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

from guard_cases import Project
from guard_fixed import MARKED
from guard_fuzz import ANSWERED, HOOK_CALLS, UNSURE, ask_fixed, compare_hooks, compare_reader, fast_whys, shell_cases
from guard_small import compare_small, compare_toml
from harness import PLUGIN, ROOT, run
from test_guard_roundabout import CARRIED, GIT, REFUSED

sys.path[:0] = [str(ROOT / "fast"), str(PLUGIN / "tools" / "slopstop"), str(PLUGIN / "scripts")]
import build
import fast_install
import slop

GUARD, SLOP = ["scripts/guard.py"], ["tools/slopstop/slop.py", "hook", "pre"]
VERSION = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:600]}")


def start(command: list, text: str | bytes) -> subprocess.CompletedProcess:
    return subprocess.run([str(c) for c in command], input=text.encode() if isinstance(text, str) else text,
                          capture_output=True, check=False, timeout=120)


def call(cwd: Path, command: str) -> str:
    return json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(cwd), "session_id": "s",
                       "tool_input": {"command": command}})


def copy_plugin(work: Path, name: str) -> Path:
    plugin = work / name
    shutil.copytree(PLUGIN, plugin, ignore=shutil.ignore_patterns("__pycache__", "fast"))
    return plugin


def install(plugin: Path, data: bytes, mode: int = 0o755) -> None:
    program = plugin / "fast" / "nonslop-hook"
    program.parent.mkdir(exist_ok=True)
    program.unlink(missing_ok=True)
    program.write_bytes(data)
    program.chmod(mode)


def test_launcher(plugin: Path, cwd: Path, programs: dict[str, tuple[bytes, int]]) -> None:
    """Every broken program gives the same answers as none: the text, not only the verdict."""
    calls = {"a refused command": (GUARD, call(cwd, "git push --force")), "a gate file": (SLOP, call(cwd, "rm .nonslop.toml")),
             "an allowed command": (GUARD, call(cwd, "ls")), "no JSON": (GUARD, "{"), "no input": (GUARD, ""),
             "bytes that are no text": (GUARD, b"\xff\xfe{}"), "a list": (SLOP, "[1]")}
    launcher, python = ["sh", plugin / "scripts" / "hook.sh"], [sys.executable, plugin / "scripts" / "launch.py"]
    expected = {what: start([*python, *args], text) for what, (args, text) in calls.items()}
    for what in ("a refused command", "a gate file"):
        check(f"Python refuses {what}", b'"deny"' in expected[what].stdout, expected[what])
    for name, (data, mode) in programs.items():
        install(plugin, data, mode)
        wrong = {}
        for what, (args, text) in calls.items():
            got = start([*launcher, *args], text)
            if (got.returncode, got.stdout) != (expected[what].returncode, expected[what].stdout):
                wrong[what] = got
        check(f"{name}: Python answers", not wrong, wrong)
    # without this the checks above could pass with a launcher that never asks the program
    install(plugin, b"#!/bin/sh\ncat >/dev/null\nexit 42\n")
    got = start([*launcher, *GUARD], calls["a refused command"][1])
    check("the launcher does ask the program", (got.returncode, got.stdout) == (0, b""), got)


def test_installer(plugin: Path) -> None:
    program = plugin / "fast" / "nonslop-hook"  # the last test left one there that allows everything
    installer = [sys.executable, plugin / "scripts" / "fast_install.py"]
    got = start(installer, "")
    check("a release without a program installs nothing, removes one that nobody vouches for, and does not fail",
          got.returncode == 0 and b"not installed, the Python hooks go on" in got.stdout and not program.exists(), got)
    check("the download address is the project's", fast_install.RELEASES == "https://github.com/stcksmsh/nonslop/releases/download")
    name, folder = fast_install.listed(VERSION)[0], plugin.parent / "downloads"
    (folder / f"v{VERSION}").mkdir(parents=True)
    fast_install.RELEASES, fast_install.PLUGIN, fast_install.TARGET = folder.as_uri(), plugin, program
    good, sums = b"#!/bin/sh\ncat >/dev/null\nexit 42\n", plugin / "scripts" / "fast.sums"
    for what, data, listed, works in (
            ("the listed file", good, good, True), ("another file", good + b"#", good, False),
            ("a listed file that does not run", b"\x7fELF", b"\x7fELF", False),
            ("a listed file made for other rules", b"#!/bin/sh\nexit 43\n", b"#!/bin/sh\nexit 43\n", False)):
        install(plugin, f"#!/bin/sh\n[ $1 = version ] && echo {VERSION}\nexit 42\n".encode())
        (folder / f"v{VERSION}" / name).write_bytes(data)
        sums.write_text(f"{fast_install.hashlib.sha256(listed).hexdigest()}  {name}\n", encoding="utf-8")
        fast_install.main()
        there = [p.name for p in (plugin / "fast").iterdir()]
        check(f"{what} is {'installed' if works else 'refused'} and what was there before is gone",
              there == ["nonslop-hook"] * works and (not works or program.read_bytes() == data), there)
    first, again = (start([*installer, "--missing"], "").stdout for _ in range(2))
    check("a session is told once that there is a program to install",
          b"fast_install.py" in first and "systemMessage" in json.loads(first) and not again, (first, again))
    (plugin / "fast" / "told").unlink()
    install(plugin, good)
    check("not when it is installed", not start([*installer, "--missing"], "").stdout)
    program.unlink()
    sums.unlink()
    check("and not when the release has none", not start([*installer, "--missing"], "").stdout)
    tools, empty = plugin.parent / "tools", plugin.parent / "empty"
    empty.mkdir()
    tools.mkdir()
    (tools / "sh").write_bytes(b"#!/bin/sh\n")
    (tools / "sh").chmod(0o755)
    old, system = os.environ["PATH"], os.name
    for path, warns in ((tools, False), (empty, True)):
        os.environ["PATH"] = str(path)
        fast_install.os.name = "nt"
        try:
            said = fast_install.install(False), fast_install.missing()
        finally:
            os.environ["PATH"], fast_install.os.name = old, system
        check(f"on Windows {'without sh it says that calls will be refused' if warns else 'with sh it asks for nothing'}",
              ("refused" in said[0], bool(said[1])) == (warns, warns), said)


def go_names(name: str) -> list[str]:
    """The strings of a list in slop.go."""
    source = (ROOT / "fast" / "slop.go").read_text(encoding="utf-8")
    return re.findall(r'"([^"]+)"', re.search(rf"\b{name}\s*= *(?:\[\]string\{{|set\()(.*?)(?:\n?\}}|\)\n)", source, re.DOTALL)[1])


def test_same_rules(plugin: Path) -> None:
    """What the Go side repeats of the Python rules is what they are now."""
    check("the program was compared with these Python rules (if not: python3 tests/guard_fuzz.py record)",
          not build.out_of_date(), build.out_of_date())
    for name, python in (("protectedDefault", slop.PROTECTED_DEFAULT), ("excludeDefault", slop.DEFAULTS["exclude"]),
                         ("codeEnds", slop.LANG_BY_EXT), ("manifests", slop.MANIFEST_LINT)):
        check(f"both have the same {name}", sorted(go_names(name)) == sorted(python), set(go_names(name)) ^ set(python))
    marks = re.compile(build.marks().strip())
    lines = [line.partition(" ")[2].replace("~", "") for line in MARKED.strip().splitlines()]
    lines += [line.replace(" ", "\t  ") for line in lines]
    seen = [line for line in lines if slop.SUPPRESS.search(line)]
    check(f"the program's pattern finds the {len(seen)} markers slop.py's finds", len(seen) > 100 and all(map(marks.search, seen)),
          [line for line in seen if not marks.search(line)])
    loaded = "import sys\nsys.path[:0] = [{0!r} + '/scripts', {0!r} + '/tools/slopstop']\nimport guard, slop, launch, log_event, " \
             "session_start, context_budget\nprint(*(getattr(m, '__file__', None) for m in list(sys.modules.values())), sep='\\n')"
    got = start([sys.executable, "-c", loaded.format(str(plugin))], "")
    here = {Path(line).relative_to(plugin).as_posix() for line in got.stdout.decode().splitlines() if line.startswith(str(plugin))}
    files = set(build.rule_files(plugin))
    check(f"its list has all {len(here)} files the hooks load", len(here) > 10 and here <= files, here - files or got)


def test_changed_rules(program: Path, plugin: Path) -> None:
    """One byte of difference in any file it stands for ends the program's own answers."""
    ls, silent = call(plugin.parent, "ls"), []
    check("with the same rules it answers", start([program, "hook", plugin, *GUARD], ls).returncode == ANSWERED)
    for name in build.rule_files(plugin):
        whole = (plugin / name).read_bytes()
        for new in (whole + b"#", b""):
            (plugin / name).write_bytes(new)
            if start([program, "hook", plugin, *GUARD], ls).returncode != UNSURE:
                silent.append(name)
        (plugin / name).write_bytes(whole)
    check("with any of the files changed it hands over", not silent, silent)


def test_program(program: Path, plugin: Path, project: Project) -> None:
    got = start([program, "hook", plugin, *GUARD], call(project.main, "ls"))
    check("the fast program answers an ordinary command", (got.returncode, got.stdout) == (ANSWERED, b""), got)
    got = start([program, "hook", plugin, *GUARD], call(project.main, "git push --force"))
    check("it hands a refusal over", (got.returncode, got.stdout) == (UNSURE, b""), got)
    began = time.monotonic()
    with subprocess.Popen([str(program), "hook", str(plugin), *GUARD], stdin=subprocess.PIPE) as waiting:
        code = waiting.wait(timeout=60)  # stdin stays open: the input never ends
    check("it gives up by itself when it takes too long", code == UNSURE and time.monotonic() - began < 30, code)
    # each is refused by one of the two Python hooks at least, so the program must not allow it in both
    refused = [*REFUSED, *(form.replace("WORDS", words) for form in CARRIED for words in GIT.values()),
               "exec > .e*", "rm -fr -- -src/*.py"]
    calls = [json.loads(call(project.linked, command)) for command in refused]
    whys = [fast_whys(str(program), name, calls) for name, _, _ in HOOK_CALLS]
    passed_by_both = [command for command, *why in zip(refused, *whys, strict=True) if not any(why)]
    check(f"it allows none of {len(refused)} commands that hide what they run", not passed_by_both, passed_by_both)
    r, reasons = random.Random(1), Counter()
    counts, bad = compare_hooks(str(program), r, project, 400, reasons)
    check(f"{sum(n for (_, kind), n in counts.items() if kind == 'answered')} generated calls it allows, Python allows", not bad, bad[:2])
    count, others, bad = ask_fixed(str(program), project)
    check(f"it allows none of {count} fixed calls Python refuses", count > 500 and others and not bad, (count, others, bad[:2]))
    counts, bad = compare_small(str(program), 1, 300)
    check(f"the small hooks do what the Python ones do in {sum(counts.values())} calls", not bad, bad[:2])
    count, both, bad = compare_toml(str(program), 1, 5000)
    check(f"it reads {both} of {count} settings files, all as tomllib does", both > 500 and not bad, (both, bad[:2]))
    cases = shell_cases(r, 1500)
    _, bad = compare_reader(str(program), cases)
    check(f"it reads {len(cases)} commands as shellcmd.py does", not bad, bad[:2])


def body(work: Path) -> None:
    work = work.resolve()
    (work / "p").mkdir()
    project, plugin = Project(work / "p"), copy_plugin(work, "plugin")
    test_same_rules(plugin)
    programs = {
        "no permission to run": (b"#!/bin/sh\nexit 42\n", 0o600), "an empty file": (b"", 0o755),
        "bytes that are no program": (os.urandom(4096), 0o755), "a program for another machine": (b"\x7fELF\x02\x01\x01" + bytes(200), 0o755),
        "exit 0": (b"#!/bin/sh\nexit 0\n", 0o755), "unsure": (b"#!/bin/sh\nexit 43\n", 0o755), "an error": (b"#!/bin/sh\necho no\nexit 2\n", 0o755),
        "a crash": (b"#!/bin/sh\nkill -SEGV $$\n", 0o755), "killed": (b"#!/bin/sh\ncat >/dev/null\nkill -9 $$\n", 0o755)}
    if shutil.which("go"):
        build.build(work / "hook", VERSION)
        build.build(work / "old", "0.0.1")
        test_changed_rules(work / "hook", plugin)
        test_program(work / "hook", plugin, project)
        whole = (work / "hook").read_bytes()
        programs |= {"another version": ((work / "old").read_bytes(), 0o755), "half a program": (whole[:len(whole) // 2], 0o755),
                     "the real program": (whole, 0o755)}
    else:
        print("NOT TESTED: Go is not installed, so the fast program itself was not built or compared")
    test_launcher(plugin, project.main, programs)
    test_installer(plugin)


if __name__ == "__main__":
    sys.exit(run("guard-fast-", body, lambda: (passed, failed)))
