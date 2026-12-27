#!/usr/bin/env python3
"""Installs the fast hook program into this copy of the plugin: `python3 fast_install.py [--build | --missing]`.

The release's file is downloaded and must match fast.sums, which came with the plugin; a program already there is
kept only when it matches too. `--build` builds it from fast/ in a checkout of nonslop instead, for people who work
on it. When nothing can be installed the reason is printed and the hooks go on in Python, so the exit code is
always 0. `--missing` installs nothing: it says once for each copy of the plugin, as a session start hook's message,
that there is a program to install. hook.sh is what uses the program.
"""
import hashlib
import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
TARGET = PLUGIN / "fast" / "nonslop-hook"
RELEASES = "https://github.com/stcksmsh/nonslop/releases/download"
CHIPS = {"x86_64": "amd64", "amd64": "amd64", "arm64": "arm64", "aarch64": "arm64"}
NO_SHELL = ("there is no `sh` on the PATH. The hooks are started with it, so every guarded tool call will be refused: "
            "install Git for Windows, which brings it")


def listed(version: str) -> tuple[str, str]:
    """The name of the release's program for this machine and its checksum, "" when the release has none."""
    name = f"nonslop-hook-{version}-{platform.system().lower()}-{CHIPS.get(platform.machine().lower(), platform.machine())}"
    sums = PLUGIN / "scripts" / "fast.sums"
    known = dict(reversed(line.split()) for line in sums.read_text(encoding="utf-8").splitlines()) if sums.is_file() else {}
    return name, known.get(name, "")


def fetched(version: str) -> bytes:
    """The release's program for this machine, checked."""
    name, checksum = listed(version)
    if not checksum:
        raise ValueError(f"this release lists no {name}")
    with urllib.request.urlopen(f"{RELEASES}/v{version}/{name}", timeout=30) as answer:
        data = answer.read(64 << 20)
    if hashlib.sha256(data).hexdigest() != checksum:
        raise ValueError(f"the download of {name} does not match its checksum")
    return data


def built(version: str) -> bytes:
    sys.path.insert(0, str(PLUGIN.parent / "fast"))
    from build import build

    with tempfile.TemporaryDirectory() as folder:
        build(Path(folder, "hook"), version)
        return Path(folder, "hook").read_bytes()


def answers(program: Path) -> bool:
    """Whether the program runs here and stands for this copy's Python rules: it then allows an `ls` by itself."""
    with tempfile.TemporaryDirectory() as folder:
        asked = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": folder, "session_id": "install",
                 "tool_input": {"command": "ls"}}
        return subprocess.run([str(program), "hook", str(PLUGIN), "scripts/guard.py"], input=json.dumps(asked).encode(),
                              capture_output=True, timeout=10, check=False).returncode == 42


def install(build: bool) -> str:
    if os.name == "nt":
        return "not used on Windows: the Python hooks answer there" if shutil.which("sh") else NO_SHELL
    version = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    checksum = listed(version)[1]
    if not build and checksum and TARGET.is_file() and hashlib.sha256(TARGET.read_bytes()).hexdigest() == checksum:
        return f"{version} is installed"
    TARGET.unlink(missing_ok=True)  # nobody vouches for it: Python answers until there is another
    data = built(version) if build else fetched(version)
    TARGET.parent.mkdir(exist_ok=True)
    fd, name = tempfile.mkstemp(dir=TARGET.parent)
    new = Path(name)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        new.chmod(0o755)
        if not answers(new):
            raise ValueError("the program does not run on this machine, or was made for other Python rules")
        new.replace(TARGET)  # in one step: a hook may start at any moment
    finally:
        new.unlink(missing_ok=True)
    return f"{version} installed in {TARGET}"


def missing() -> str:
    """What to tell the user at a session's start, once for each copy of the plugin; mostly nothing."""
    if os.name == "nt":
        return "" if shutil.which("sh") else NO_SHELL
    version = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    told = TARGET.parent / "told"
    if TARGET.exists() or told.exists() or not listed(version)[1]:
        return ""
    told.parent.mkdir(exist_ok=True)
    told.touch()
    return f"the Python hooks answer. For faster ones run: python3 {shlex.quote(str(Path(__file__).resolve()))}"


def main() -> int:
    ask = "--missing" in sys.argv[1:]
    try:
        said = missing() if ask else install("--build" in sys.argv[1:])
    except (OSError, ValueError, KeyError, ImportError, subprocess.SubprocessError) as error:
        said = "" if ask else f"not installed, the Python hooks go on: {error}"
    if said:
        print(json.dumps({"systemMessage": f"nonslop: {said}"}) if ask else f"fast hooks: {said}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
