"""The texts a new user meets: the missing ast-grep notice, the suppression refusal, what `doctor` points to,
what `init` says it writes, and the README sentences. Run: python3 tests/test_first_use_texts.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from harness import PLUGIN

ROOT = PLUGIN.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")


def environment(home: Path, **extra: str) -> dict:
    # a fake HOME: the person's settings and global git ignore must not change what is printed
    return {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home), **extra}


def run(args: list[str], cwd: Path, env: dict, stdin: str = "") -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *args], cwd=cwd, env=env, input=stdin, capture_output=True, text=True,
                          check=False)


def repository(path: Path, files: dict[str, str]) -> Path:
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    commit = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty"]
    subprocess.run([*commit, "-m", "Start"], check=True)
    for name, text in files.items():
        (path / name).write_text(text, encoding="utf-8")
    return path


def astgrep_notice(work: Path, home: Path) -> None:
    slop = str(PLUGIN / "tools" / "slopstop" / "slop.py")
    env = environment(home, SLOP_ONLY_TOOLS="git")  # makes ast-grep absent wherever this runs

    repo = repository(work / "three", {"a.ts": "export const a = 1;\n", "b.go": "package b\n", "c.rs": "const C: u8 = 1;\n"})
    result = run([slop, "check"], repo, env)
    notices = [line for line in result.stdout.splitlines() if "ast-grep" in line]
    assert result.returncode == 0 and len(notices) == 1, result.stdout + result.stderr
    for word in ("not installed", "did not run", "go, rust, typescript", "go-empty-err-check", "rs-swallowed-err",
                 "js-empty-catch-typescript"):
        assert word in notices[0], (word, notices[0])

    as_json = run([slop, "check", "--json"], repo, env)
    assert json.loads(as_json.stdout) == [] and "ast-grep is not installed" in as_json.stderr, as_json

    blocked = repository(work / "blocked", {"a.ts": "// TODO: later\nexport const a = 1;\n"})
    result = run([slop, "check"], blocked, env)
    assert result.returncode == 1 and "ast-grep is not installed" in result.stdout, result.stdout

    other = repository(work / "other", {"notes.md": "text\n", "a.c": "int a;\n"})
    result = run([slop, "check"], other, env)
    assert result.returncode == 0 and "ast-grep" not in result.stdout + result.stderr, result.stdout


def suppression_refusal(work: Path, home: Path) -> None:
    repo = repository(work / "refusal", {".nonslop.toml": "", "a.py": "x = 1\n"})
    payload = {"cwd": str(repo), "session_id": "s", "tool_name": "Write",
               "tool_input": {"file_path": str(repo / "a.py"), "content": "import os  # noqa\n"}}
    result = run([str(PLUGIN / "tools" / "slopstop" / "slop.py"), "hook", "pre"], repo, environment(home),
                 json.dumps(payload))
    decision = json.loads(result.stdout)["hookSpecificOutput"]
    reason = decision["permissionDecisionReason"]
    assert decision["permissionDecision"] == "deny", decision
    assert "owner" in reason and "`[slop] allow_suppress` in `.nonslop.toml`" in reason, reason


def doctor_pointers(work: Path, home: Path) -> None:
    installed = work / "cache" / "nonslop"  # what an installed user has: the plugin folder and nothing around it
    shutil.copytree(PLUGIN, installed, ignore=shutil.ignore_patterns("__pycache__"))
    repo = repository(work / "doctor", {".nonslop.toml": "", "a.ts": "export const a = 1;\n"})
    subprocess.run(["git", "-C", str(repo), "add", "a.ts"], check=True)
    bin_dir = work / "bin"  # git, and a `claude` that lists no plugin
    bin_dir.mkdir()
    git = shutil.which("git")
    assert git, "git is not on PATH"
    (bin_dir / "git").symlink_to(git)
    (bin_dir / "claude").write_text("#!/bin/sh\necho '[]'\n", encoding="utf-8")
    (bin_dir / "claude").chmod(0o755)
    env = environment(home, PATH=str(bin_dir), SLOP_ONLY_TOOLS="git")
    result = run([str(installed / "cli" / "nonslop"), "doctor"], repo, env)
    out = result.stdout
    assert result.returncode == 0 and "NOT installed" in out and "[--] ast-grep" in out, out + result.stderr
    assert "`check` names a missing ast-grep" in out and "\nmissing tools are skipped silently" not in out, out
    assert "README 'Install'" not in out and "https://github.com/stcksmsh/nonslop#install" in out, out
    named = re.findall(r"[\w./-]+\.(?:md|sh)\b", re.sub(r"https://\S+", "", out))
    assert named, out
    for name in named:
        path = Path(name)
        assert path.is_absolute() and path.is_file() and path.is_relative_to(installed), (name, out)


def init_output(work: Path, home: Path) -> None:
    cli = str(PLUGIN / "cli" / "nonslop")
    env = environment(home)
    repo = repository(work / "init", {}).resolve()
    first = run([cli, "init"], repo, env)
    assert first.returncode == 0, first.stderr
    lines = first.stdout.splitlines()
    assert lines[0] == f"wiring  {repo}" and sum(line.startswith("wiring ") for line in lines) == 1, first.stdout
    assert "enclosing" not in first.stdout, first.stdout
    for name in (".nonslop.toml", ".claude/settings.json", ".claude/settings.local.json"):
        assert f"  create  {repo / name}" in lines, (name, first.stdout)
    assert f"  ignore  .claude/tmp/ in {repo / '.gitignore'}" in lines, first.stdout

    written = {path: path.read_bytes() for path in repo.rglob("*") if path.is_file() and ".git" not in path.parts}
    second, third = run([cli, "init"], repo, env), run([cli, "init"], repo, env)
    assert second.stdout == third.stdout and second.stdout.startswith(f"wiring  {repo}\n"), second.stdout
    assert all(path.read_bytes() == data for path, data in written.items()), "a second run changes a file"

    folder = repo / "new-project"  # no .git of its own
    folder.mkdir()
    result = run([cli, "init"], folder, env)
    assert result.returncode == 0 and f"wiring  {repo}\n" in result.stdout, result.stdout + result.stderr
    assert f"{folder} is not that root: init writes at {repo}" in result.stdout, result.stdout
    assert f"{repo / '.claude' / 'settings.local.json'}" in result.stdout and not list(folder.iterdir()), result.stdout

    package = repository(work / "mono", {}).resolve() / "pkg"  # the root is the package, not the repository
    (package / "src").mkdir(parents=True)
    (package / ".nonslop.toml").write_text("", encoding="utf-8")
    result = run([cli, "init"], package / "src", env)
    assert result.returncode == 0 and result.stdout.startswith(f"wiring  {package}\n"), result.stdout + result.stderr
    assert f"{package / 'src'} is not that root: init writes at {package}" in result.stdout, result.stdout
    assert "enclosing" not in result.stdout, result.stdout


def readme_texts() -> None:
    quickstart = README.split("## Quickstart", 1)[1].split("\n## ", 1)[0]
    assert ("The wiring must be merged into the default branch before `nonslop check` (`slop check`) stops reporting "
            "`gate-tampered` on it") in quickstart, quickstart
    before_install = README.split("\n## Install", 1)[0]
    section = before_install.split("## What it changes about Claude", 1)[1].split("\n## ", 1)[0]
    for word in ("Replies are terse", "attribution lines are forbidden", "`nonslop rules`"):
        assert word in section, (word, section)
    # the key stops the enforcement only; rules/core.md is printed whatever it says
    assert "turns off the second of these" not in README and "still forbid attribution" in section, section
    assert "skipped silently otherwise" not in README and "`nonslop check` names a missing `ast-grep`" in README


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        home = work / "home"
        home.mkdir()
        readme_texts()
        for case in (astgrep_notice, suppression_refusal, doctor_pointers, init_output):
            case(work, home)
            print(f"ok   {case.__name__}")


main()
