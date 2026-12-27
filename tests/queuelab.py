"""What the tests/test_queue*.py files share: a throwaway repository, a signing key and counted checks."""
import os
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN

sys.path[:0] = [str(PLUGIN / "scripts"), str(PLUGIN / "tools" / "queue")]
KEY_NAME = "NONSLOP_PASS_KEY"
KEY = f"test-key-for-throwaway-repositories-only-{os.getpid()}"  # another run of these tests must not have the same
for name in [name for name in os.environ if name.startswith(("NONSLOP_", "GIT_", "GITHUB_")) or name == "CI"]:
    del os.environ[name]
CLEAN = dict(os.environ)
counts = [0, 0]


def check(what: str, ok: object, detail: object = "") -> None:
    counts[not ok] += 1
    print(f"ok   {what}" if ok else f"FAIL {what}\n     {detail}")


def totals() -> tuple[int, int]:
    return counts[0], counts[1]


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                          cwd=repo, capture_output=True, text=True, check=True, env=CLEAN).stdout.strip()


def write(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")


def commit(repo: Path, files: dict[str, str], message: str = "x") -> str:
    write(repo, files)
    git(repo, "add", *files)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def make_repo(folder: Path, files: dict[str, str]) -> Path:
    folder.mkdir(parents=True)
    git(folder, "init", "-q", "-b", "main")
    commit(folder, {".gitignore": ".claude/\n__pycache__/\n", **files})
    return folder
