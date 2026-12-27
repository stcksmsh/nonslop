#!/usr/bin/env python3
"""Installs the fast hook program into this copy of the plugin: `python3 fast_install.py [--quiet]`.

In a checkout of nonslop with Go installed it is built from fast/; otherwise the release's file is downloaded and
must match fast.sums, which came with the plugin. When neither works nothing is installed, the reason is printed
and the hooks go on in Python, so the exit code is always 0. hook.sh is what uses the program.
"""
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
RELEASES = "https://github.com/stcksmsh/nonslop/releases/download"
CHIPS = {"x86_64": "amd64", "amd64": "amd64", "arm64": "arm64", "aarch64": "arm64"}


def fetched(version: str) -> bytes:
    """The release's program for this machine, checked."""
    name = f"nonslop-hook-{version}-{platform.system().lower()}-{CHIPS.get(platform.machine().lower(), platform.machine())}"
    sums = PLUGIN / "scripts" / "fast.sums"
    known = dict(reversed(line.split()) for line in sums.read_text(encoding="utf-8").splitlines()) if sums.is_file() else {}
    if name not in known:
        raise ValueError(f"this release lists no {name}")
    with urllib.request.urlopen(f"{RELEASES}/v{version}/{name}", timeout=30) as answer:
        data = answer.read(64 << 20)
    if hashlib.sha256(data).hexdigest() != known[name]:
        raise ValueError(f"the download of {name} does not match its checksum")
    return data


def built(version: str) -> bytes:
    sys.path.insert(0, str(PLUGIN.parent / "fast"))
    from build import build

    with tempfile.TemporaryDirectory() as folder:
        build(Path(folder, "hook"), version)
        return Path(folder, "hook").read_bytes()


def version_of(program: Path) -> str:
    """What the program says its version is; "" when there is none that runs."""
    try:
        return subprocess.run([str(program), "version"], capture_output=True, text=True, timeout=10, check=False).stdout.strip()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return ""


def install() -> str:
    if os.name == "nt":
        return "not used on Windows: the Python hooks answer there"
    version = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    target = PLUGIN / "fast" / "nonslop-hook"
    from_source = shutil.which("go") and (PLUGIN.parent / "fast" / "build.py").is_file()
    if version_of(target) == version and not from_source:
        return f"{version} is installed"
    data = built(version) if from_source else fetched(version)
    target.parent.mkdir(exist_ok=True)
    fd, name = tempfile.mkstemp(dir=target.parent)
    new = Path(name)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        new.chmod(0o755)
        if version_of(new) != version:
            raise ValueError("the program does not run on this machine")
        new.replace(target)  # in one step: a hook may start at any moment
    finally:
        new.unlink(missing_ok=True)
    return f"{version} installed in {target}"


def main() -> int:
    try:
        said = install()
    except (OSError, ValueError, KeyError, ImportError, subprocess.SubprocessError) as error:
        said = f"not installed, the Python hooks go on: {error}"
    if "--quiet" not in sys.argv[1:]:
        print(f"fast hooks: {said}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
