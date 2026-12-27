"""Put on PYTHONPATH by `guard_fuzz.py suite`: every hook program a test starts is also asked of the fast
one, just before it runs. What both did goes to $FAST_COMPARE_LOG, a JSON line for each call."""
import atexit
import io
import json
import os
import subprocess
import sys
from pathlib import Path

HOOKS = {"guard.py": "scripts/guard.py", "slop.py": "tools/slopstop/slop.py", "log_event.py": "scripts/log_event.py",
         "session_start.py": "scripts/session_start.py", "context_budget.py": "scripts/context_budget.py"}


def compare(script: Path, args: list[str]) -> None:
    plugin = next((p for p in script.resolve().parents if (p / ".claude-plugin").is_dir()), None)
    if plugin is None or sys.stdin.isatty():
        return
    raw = sys.stdin.buffer.read()
    env = {**os.environ, "NONSLOP_FAST_WHY": "1"}
    env.pop("PYTHONPATH")
    fast = subprocess.run([os.environ["FAST_COMPARE"], "hook", str(plugin), HOOKS[script.name], *args], input=raw,
                          capture_output=True, check=False, env=env)
    sys.stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8")
    said = [0]
    write = sys.stdout.write

    def counted(text: str) -> int:
        said[0] += len(text.strip())
        return write(text)
    sys.stdout.write = counted

    def report() -> None:
        with open(os.environ["FAST_COMPARE_LOG"], "a", encoding="utf-8") as log:
            log.write(json.dumps({"hook": " ".join([script.name, *args]), "code": fast.returncode, "said": said[0],
                                  "why": fast.stderr.decode(errors="replace").strip(), "cwd": os.getcwd(),
                                  "agent": "CLAUDE_CODE_REMOTE" in env, "input": raw.decode(errors="replace")[:20000]}) + "\n")
    atexit.register(report)


words = sys.orig_argv[1:]
while words and words[0].startswith("-") and words[0] not in ("-c", "-m", "-"):
    words = words[1:]
if words and Path(words[0]).name in HOOKS and "-c" not in words[:1]:
    compare(Path(words[0]), words[1:])
