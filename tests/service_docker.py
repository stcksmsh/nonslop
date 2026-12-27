"""A docker program for the service's tests: `run` starts service/runner/entry.py as a plain process.

First argument: a folder for its state. `log` there gets every command line, `env` the environment docker itself was given.
"""
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE_TOOLS = {"sandbox/sandbox.py": '''"""The engine's sandbox contract, without a sandbox."""
import subprocess
from collections import namedtuple

Result = namedtuple("Result", "code out err seconds timed_out backend")


class SandboxUnavailable(Exception):
    pass


def run(cmd, workdir, *, image=None, timeout=300, network=False, env=None):
    try:
        done = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return Result(127, "", "not found", 0, False, "fake")
    except subprocess.TimeoutExpired:
        return Result(124, "", "", timeout, True, "fake")
    return Result(done.returncode, done.stdout, done.stderr, 0, False, "fake")
'''}


def remember(state: Path, kind: str, name: str, value: str) -> None:
    (state / kind).mkdir(exist_ok=True)
    (state / kind / name).write_text(value, encoding="utf-8")


def listed(state: Path, kind: str) -> str:
    folder = state / kind
    return "".join(f"{file.name} {file.read_text(encoding='utf-8').split()[0]}\n" for file in sorted(folder.glob("*")))


def option(words: list[str], name: str) -> str:
    return words[words.index(name) + 1]


def run(state: Path, words: list[str]) -> int:
    name, label, mode = option(words, "--name"), option(words, "--label").partition("=")[2], words[-1]
    if (state / "refuse").exists():
        print("docker: Error response from daemon: no space left on device.", file=sys.stderr)
        return 125
    tools = state / "tools"
    for path, body in FAKE_TOOLS.items():
        (tools / path).parent.mkdir(parents=True, exist_ok=True)
        (tools / path).write_text(body, encoding="utf-8")
    with tempfile.TemporaryDirectory(dir=state) as work:
        env = {"PATH": os.environ["PATH"], "NONSLOP_WORK": work, "NONSLOP_TOOLS": str(tools)}
        running = subprocess.Popen([sys.executable, "-I", str(ROOT / "service" / "runner" / "entry.py"), mode], env=env,
                                   start_new_session=True)
        remember(state, "containers", name, f"{label} {running.pid}")
        code = running.wait()
        (state / "containers" / name).unlink(missing_ok=True)
    return 137 if code < 0 else code


def main(state: Path, words: list[str]) -> int:
    with (state / "log").open("a", encoding="utf-8") as log:
        log.write(json.dumps(words) + "\n")
    (state / "env").write_text(json.dumps(dict(os.environ)), encoding="utf-8")
    if words[0] == "run":
        return run(state, words)
    if words[0] in ("kill", "rm"):
        found = state / "containers" / words[-1]
        if not found.exists():
            return 1
        try:
            os.killpg(int(found.read_text(encoding="utf-8").split()[1]), signal.SIGKILL)
        except ProcessLookupError:
            pass
        found.unlink(missing_ok=True)
    elif words[:2] == ["network", "create"]:
        remember(state, "networks", words[-1], option(words, "--label").partition("=")[2])
    elif words[:2] == ["network", "rm"]:
        (state / "networks" / words[-1]).unlink(missing_ok=True)
    elif words[0] == "ps":
        print(listed(state, "containers"), end="")
    elif words[:2] == ["network", "ls"]:
        print(listed(state, "networks"), end="")
    elif not re.match(r"network (dis)?connect|version|(image|container) inspect", " ".join(words)):
        print(f"unknown command: {words}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), sys.argv[2:]))
