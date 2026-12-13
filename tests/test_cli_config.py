"""Checks that the CLI finds .nonslop.toml like the hooks do: nearest one up from the working directory.
Run: python3 tests/test_cli_config.py [path/to/cli/nonslop]"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "cli" / "nonslop"


def doctor(cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(BIN), "doctor"], cwd=cwd, capture_output=True, text=True, check=False)


def main() -> None:
    scratch_root = ROOT / ".claude" / "tmp"
    scratch_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=scratch_root, prefix="test-cli-config-"))
    try:
        repo = work / "mono"
        package = repo / "packages" / "app"
        deep = package / "src"
        bare = repo / "packages" / "lib"
        for directory in (deep, bare):
            directory.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / ".nonslop.toml").write_text('[commands]\ntest = "top-test"\n', encoding="utf-8")
        (package / ".nonslop.toml").write_text('[commands]\ntest = "app-test"\n', encoding="utf-8")

        assert "command   test: top-test" in doctor(repo).stdout, "the top config from the top"
        assert "command   test: app-test" in doctor(package).stdout, "a package's own config from its directory"
        assert "command   test: app-test" in doctor(deep).stdout, "a package's config from below it"
        assert "command   test: top-test" in doctor(bare).stdout, "the top config from a package without its own"

        (repo / ".nonslop.toml").unlink()
        result = doctor(bare)
        assert result.returncode != 0 and f"{repo / '.nonslop.toml'} missing (run `nonslop init`)" in result.stderr, result.stderr
    finally:
        shutil.rmtree(work, ignore_errors=True)


main()
