"""A session that starts outside any repository, and the CLI on PATH. Run: python3 tests/test_session_root.py

`start_dir` picks the one wired repository directly below a session folder that is not a repository;
slopstop's `hook_root` follows the same rule; SessionStart writes `cli/` onto PATH through $CLAUDE_ENV_FILE.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tools" / "slopstop"))
from nonslop_config import start_dir  # noqa: E402
from slop import hook_root  # noqa: E402


def repo(path: Path, wired: bool) -> Path:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    if wired:
        (path / ".nonslop.toml").write_text("[commands]\n", encoding="utf-8")
    return path


def main() -> None:
    # The system temp folder, not .claude/tmp: the case under test is a session outside every repository,
    # and anything under this checkout is inside one.
    work = Path(tempfile.mkdtemp(prefix="nonslop-test-root-"))
    try:
        home = work / "home"
        home.mkdir()
        repo(home / "plain", wired=False)
        (home / "notes").mkdir()
        kabl = repo(home / "kabl", wired=True)

        assert start_dir({"cwd": str(home)}) == kabl, "the one wired repository below is picked"
        assert hook_root({"cwd": str(home)}) == kabl, "slopstop picks the same repository"
        assert start_dir({"cwd": str(kabl / "src")}) == kabl / "src", "inside a repository nothing changes"
        assert start_dir({"cwd": str(kabl.parent / "plain")}) == kabl.parent / "plain", \
            "a repository never looks below itself"

        repo(home / "aegis", wired=True)
        assert start_dir({"cwd": str(home)}) == home, "two wired repositories: none is picked"
        assert hook_root({"cwd": str(home)}) == home, "slopstop: none is picked either"

        env_file = work / "env.sh"
        env = {**os.environ, "CLAUDE_ENV_FILE": str(env_file)}
        payload = json.dumps({"hook_event_name": "SessionStart", "source": "startup", "cwd": str(home / "notes")})
        for _ in range(2):
            result = subprocess.run([sys.executable, str(ROOT / "scripts" / "session_start.py")], input=payload,
                                    env=env, capture_output=True, text=True, check=False)
            assert result.returncode == 0, result.stderr
        lines = env_file.read_text(encoding="utf-8").splitlines()
        assert lines == [f'export PATH="{ROOT / "cli"}:$PATH"'], lines
        assert (ROOT / "cli" / "nonslop").is_file() and not any((ROOT / "bin").glob("*")), "claude.ai refuses files in bin/"
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("session root: all passed")


main()
