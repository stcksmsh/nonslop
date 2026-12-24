"""An agent may create a tool's first config, and nothing else about a gate.

Both ends run as they do for real: `slop.py hook pre` judges the proposed write or command, and
`slop.py check --json` judges the diff that the write would leave behind.

Run: python3 tests/test_first_gate.py
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, run

SLOP = PLUGIN / "tools" / "slopstop" / "slop.py"
# an "ask" would read as something other than a refusal
ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_CODE")}, "SLOP_ONLY_TOOLS": "git"}
CONFIG = """\
[commands]
test = "bash scripts/test.sh"

[slop]
protected = ["contract/*"]
"""
passed = failed = 0

TEXTS = {
    "eslint.config.js": "export default [];\n",
    ".eslintrc.json": "{}\n",
    "tsconfig.json": '{\n  "compilerOptions": {\n    "strict": true\n  }\n}\n',
    "jest.config.js": "module.exports = {};\n",
    "vitest.config.ts": "export default {};\n",
    "ruff.toml": "line-length = 100\n",
    ".golangci.yml": "run:\n  timeout: 5m\n",
    ".github/workflows/ci.yml": "on: push\n",
    "package.json": '{\n  "scripts": {\n    "test": "vitest run",\n    "lint": "eslint ."\n  }\n}\n',
    "pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n\n[tool.ruff]\nline-length = 100\n',
    "Cargo.toml": '[package]\nname = "a"\nversion = "0.1.0"\n\n[lints.rust]\nunsafe_code = "forbid"\n',
}
LINT_SCRIPT = '{\n  "scripts": {\n    "lint": "eslint ."\n  }\n}\n'
TEST_SCRIPT = '{\n  "scripts": {\n    "test": "vitest run"\n  }\n}\n'
PYTEST_INI = "[pytest]\ntestpaths = tests\n"

# (what it shows, committed beside the app, untracked in the tree, the file written, its text)
REFUSED = (
    ("a slop config of nonslop's own", {}, {}, ".slop.toml", "disable = []\n"),
    ("Claude settings", {}, {}, ".claude/settings.json", "{}\n"),
    ("a Claude hook", {}, {}, ".claude/hooks/pre.sh", "exit 0\n"),
    ("the slop rules", {}, {}, ".slop/sgconfig.yml", "ruleDirs: []\n"),
    ("a husky hook", {}, {}, ".husky/pre-commit", "exit 0\n"),
    ("pre-commit", {}, {}, ".pre-commit-config.yaml", "repos: []\n"),
    ("lefthook", {}, {}, "lefthook.yml", "pre-commit: {}\n"),
    ("a package.json with git hooks", {}, {}, "package.json", '{"husky": {}, "scripts": {"test": "x"}}\n'),
    ("a path the project protects", {}, {}, "contract/api.md", "# api\n"),
    ("a script that a command names", {}, {"scripts/test.sh": "exit 1\n"}, "scripts/test.sh", "exit 0\n"),
    ("a changed config", {"ruff.toml": "line-length = 80\n"}, {}, "ruff.toml", "line-length = 200\n"),
    ("a cargo config above another", {"web/.cargo/config.toml": "[build]\n"}, {}, ".cargo/config.toml",
     "[build]\n"),
    ("a second ESLint config",{".eslintrc.json": "{}\n"}, {}, "eslint.config.js", "export default [];\n"),
    ("an untracked rival", {}, {".eslintrc.json": "{}\n"}, "eslint.config.js", "export default [];\n"),
    ("an ignored rival above", {".gitignore": "/ruff.toml\n"}, {"ruff.toml": "line-length = 80\n"},
     "web/ruff.toml", "line-length = 200\n"),
    ("eslintConfig beside a config file", {"eslint.config.js": "export default [];\n"}, {}, "package.json",
     '{"eslintConfig": {"rules": {}}}\n'),
    ("a lint script below an ESLint config", {".eslintrc.json": "{}\n"}, {}, "web/package.json", LINT_SCRIPT),
    ("a lint script below an untracked ESLint config", {}, {".eslintrc.json": "{}\n"}, "web/package.json",
     LINT_SCRIPT),
    ("a lint script beside a committed ESLint config", {".eslintrc.json": "{}\n"}, {}, "package.json", LINT_SCRIPT),
    ("a second test script above", {"web/package.json": TEST_SCRIPT}, {}, "package.json", TEST_SCRIPT),
    ("a nested ruff.toml", {"ruff.toml": "line-length = 80\n"}, {}, "web/ruff.toml", "line-length = 200\n"),
    ("a ruff.toml above one", {"web/ruff.toml": "line-length = 80\n"}, {}, "ruff.toml", "line-length = 200\n"),
    ("a nested strict tsconfig", {"tsconfig.json": "{}\n"}, {}, "web/tsconfig.json", TEXTS["tsconfig.json"]),
    ("a nested tsconfig with no strict key", {"tsconfig.json": "{}\n"}, {}, "web/tsconfig.json",
     '{"compilerOptions": {}}\n'),
    ("a second workflow", {".github/workflows/ci.yml": "on: push\n"}, {}, ".github/workflows/more.yml", "on: push\n"),
    ("ruff.toml beside [tool.ruff]", {"pyproject.toml": "[tool.ruff]\nline-length = 80\n"}, {}, "ruff.toml",
     "line-length = 200\n"),
    ("pytest.ini beside [tool.pytest]", {"pyproject.toml": "[tool.pytest.ini_options]\n"}, {}, "pytest.ini",
     PYTEST_INI),
    ("[tool.pytest] beside tox.ini", {"tox.ini": PYTEST_INI}, {}, "pyproject.toml",
     "[tool.pytest.ini_options]\n"),
    ("flake8 in setup.cfg beside .flake8", {".flake8": "[flake8]\n"}, {}, "setup.cfg", "[flake8]\nignore = E\n"),
    ("jest.config beside a jest key", {"package.json": '{"jest": {}}\n'}, {}, "jest.config.js", "1;\n"),
    ("eslint beside a manifest that cannot be read", {"package.json": "{ // jsonc\n"}, {}, "eslint.config.js",
     "export default [];\n"),
    ("Cargo lints beside clippy.toml", {"clippy.toml": "msrv = 1\n"}, {}, "Cargo.toml", TEXTS["Cargo.toml"]),
)


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:600]}")


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd,
                   capture_output=True, check=True)


def write(path: Path, name: str, text: str) -> None:
    (path / name).parent.mkdir(parents=True, exist_ok=True)
    (path / name).write_text(text, encoding="utf-8")


def repo(path: Path, committed: dict[str, str], untracked: dict[str, str] | None = None, commit: bool = True) -> Path:
    """A wired project with some code; `committed` is in its base, `untracked` only in the tree."""
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    for name, text in {".nonslop.toml": CONFIG, "app.py": "def one():\n    return 1\n", **committed}.items():
        write(path, name, text)
        if commit:
            git(path, "add", "-f", name)
    if commit:
        git(path, "commit", "-qm", "Add the project")
    for name, text in (untracked or {}).items():
        write(path, name, text)
    return path


def slop(path: Path, *args: str, payload: dict | None = None) -> str:
    result = subprocess.run([sys.executable, str(SLOP), *args], cwd=path, input=json.dumps(payload or {}),
                            capture_output=True, text=True, check=False, env=ENV)
    if "Traceback" in result.stderr:
        raise AssertionError(result.stderr)
    return result.stdout


def tool_refused(path: Path, tool: str, tool_input: dict) -> str:
    """The reason `hook pre` refuses this call, or ""."""
    out = slop(path, "hook", "pre", payload={"cwd": str(path), "tool_name": tool, "tool_input": tool_input})
    return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if out.strip() else ""


def write_refused(path: Path, name: str, text: str) -> str:
    return tool_refused(path, "Write", {"file_path": str(path / name), "content": text})


def severities(path: Path, name: str) -> list[str]:
    """The severities `check` gives the gate findings on `name`."""
    found = json.loads(slop(path, "check", "--json") or "[]")
    return [f["sev"] for f in found if f["file"] == name and f["rule"] == "gate-tampered"]


def test_first_configs(work: Path) -> None:
    for n, (name, text) in enumerate(TEXTS.items()):
        path = repo(work / f"first{n}", {})
        reason = write_refused(path, name, text)
        check(f"the hook lets in a first {name}", not reason, reason)
        write(path, name, text)
        got = severities(path, name)
        check(f"check only advises on a first {name}", got == ["warn"], got)


def test_scaffold(work: Path) -> None:
    """Files that arrive one after another must not turn each other away."""
    names = ("package.json", "tsconfig.json", "eslint.config.js", "vitest.config.ts", ".github/workflows/ci.yml")
    for n, order in enumerate((names, names[2:] + names[:2])):
        path = repo(work / f"scaffold{n}", {})
        for name in order:
            # an ESLint config that is already there makes a later lint script a second one only from above
            reason = write_refused(path, name, TEXTS[name])
            check(f"scaffold {n}: the hook lets in {name}", not reason, reason)
            write(path, name, TEXTS[name])
        for name in order:
            got = severities(path, name)
            check(f"scaffold {n}: check only advises on {name}", got == ["warn"], got)


def test_refused(work: Path) -> None:
    for n, (what, committed, untracked, name, text) in enumerate(REFUSED):
        path = repo(work / f"no{n}", committed, untracked)
        check(f"the hook refuses {what}", bool(write_refused(path, name, text)))
        write(path, name, text)
        got = severities(path, name)
        check(f"check blocks {what}", got == ["block"], got)


def test_refused_by_the_hook_alone(work: Path) -> None:
    """The diff never holds these: .git is not tracked and another repository's files are its own."""
    path = repo(work / "hidden", {})
    check("the hook refuses a git hook", bool(write_refused(path, ".git/hooks/pre-commit", "exit 0\n")))
    (path / "vendored").mkdir()
    git(path / "vendored", "init", "-q")
    check("the hook refuses a config in a nested repository",
          bool(write_refused(path, "vendored/ruff.toml", "line-length = 1\n")))


def test_unlisted(work: Path) -> None:
    """A file that is already there, but that the base does not have."""
    path = repo(work / "ignored", {".gitignore": "/ruff.toml\n"}, {"ruff.toml": "line-length = 80\n"})
    check("the hook refuses an edit of an ignored gate file",
          bool(write_refused(path, "ruff.toml", "line-length = 200\n")))
    path = repo(work / "own", {}, {"ruff.toml": "line-length = 80\n"})
    reason = write_refused(path, "ruff.toml", "line-length = 100\n")
    check("an untracked gate file that is not ignored can be edited", not reason, reason)
    path = repo(work / "below", {".gitignore": "web/ruff.toml\n", "web/a.py": "a = 1\n"},
                {"web/ruff.toml": "line-length = 80\n"})
    check("the hook refuses a config above an ignored one",
          bool(write_refused(path, "ruff.toml", "line-length = 200\n")))
    write(path, "ruff.toml", "line-length = 200\n")
    got = severities(path, "ruff.toml")
    check("check blocks a config above an ignored one", got == ["block"], got)


def test_symlink(work: Path) -> None:
    path = repo(work / "link", {"notes.txt": "x\n"})
    (path / "ruff.toml").symlink_to("notes.txt")
    check("the hook refuses a link with a gate's name",
          bool(write_refused(path, "ruff.toml", "line-length = 1\n")))
    got = severities(path, "ruff.toml")
    check("check blocks a link with a gate's name", got == ["block"], got)


def test_recreated(work: Path) -> None:
    path = repo(work / "again", {"ruff.toml": "line-length = 80\n", "package.json": TEST_SCRIPT})
    for name, text in (("ruff.toml", "line-length = 200\n"), ("package.json", '{"scripts": {"test": "true"}}\n')):
        (path / name).unlink()
        check(f"the hook refuses a deleted {name} made again", bool(write_refused(path, name, text)))
        write(path, name, text)
        got = severities(path, name)
        check(f"check blocks a deleted {name} made again", got == ["block"], got)


def test_branch_only(work: Path) -> None:
    path = repo(work / "branch", {})
    git(path, "checkout", "-q", "-b", "claude/x")
    for name in ("ruff.toml", "package.json"):
        write(path, name, TEXTS[name])
        git(path, "add", name)
    git(path, "commit", "-qm", "Add the gates")
    for name, text in (("ruff.toml", "line-length = 120\n"), ("package.json", TEST_SCRIPT)):
        reason = write_refused(path, name, text)
        check(f"a {name} that only the branch has can be edited", not reason, reason)
        write(path, name, text)
        got = severities(path, name)
        check(f"check only advises on the edited {name}", got == ["warn"], got)


def test_no_commits(work: Path) -> None:
    path = repo(work / "unborn", {}, commit=False)
    reason = write_refused(path, "eslint.config.js", TEXTS["eslint.config.js"])
    check("without commits the hook lets in a first config", not reason, reason)
    write(path, "eslint.config.js", TEXTS["eslint.config.js"])
    got = severities(path, "eslint.config.js")
    check("without commits check only advises on it", got == ["warn"], got)
    check("without commits the hook refuses a second ESLint config",
          bool(write_refused(path, ".eslintrc.json", "{}\n")))
    write(path, ".eslintrc.json", "{}\n")
    for name in ("eslint.config.js", ".eslintrc.json"):
        got = severities(path, name)
        check(f"without commits check blocks {name} beside its rival", got == ["block"], got)


def test_table() -> None:
    """A gate name the table does not know would never be allowed as a first config."""
    spec = importlib.util.spec_from_file_location("slop_table", SLOP)
    slop_module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = slop_module
    spec.loader.exec_module(slop_module)
    own = slop_module.NEVER_NEW | {"conftest.py", ".husky/**", ".slop/**", ".git/hooks/**", ".git/slopstop/**"}
    sample = {"setup.cfg": "[flake8]\n", "tox.ini": "[tox]\n"}
    for pattern in [*slop_module.PROTECTED_DEFAULT, *slop_module.MANIFEST_LINT]:
        if pattern in own or pattern.startswith((".claude/", "*/slopstop/")):
            continue
        name = pattern.replace("**", "x").replace("*", ".json" if pattern.endswith("rc*") else "js")
        known = slop_module.gate_tools(name, sample.get(name, TEXTS.get(name, "")))
        manifest = pattern in slop_module.MANIFEST_LINT or pattern in sample
        check(f"the table knows {pattern}", known is not None and (bool(known) or manifest), known)


GATE = ".github/workflows/ci.yml"
READS = (
    f"git restore --staged {GATE}",
    f"git restore -S -- {GATE}",
    "git rm --cached web/ruff.toml",
    "git rm -q --cached .claude/settings.local.json",
    f"git checkout main -- {GATE}",
    f"git checkout origin/main -- {GATE}",
    f"git restore --source main -- {GATE}",
    f"git restore --source=origin/main --staged --worktree {GATE}",
    f"awk '$3 > 5 {{print}}' {GATE}",
    f"awk '$1 > 0 || /a|b/' {GATE} > out.txt",
    "python3 -c \"import json,os;print(os.path.exists('.eslintrc.json'))\"",
    "python3 -c \"import os;print(os.environ.get('X'), open('ruff.toml').read())\" > out.txt",
    "cat > notes.txt <<'EOF'\nfind . | xargs rm\nEOF\nsed -n 4,9p ruff.toml",
)
WRITES = (
    f"git rm --cached {GATE}",
    "cd .github && git rm --cached workflows/ci.yml",
    "git -C .github rm --cached workflows/ci.yml",
    "git rm --cached '.github/workflows/*.yml'",
    "git rm --cached notes.txt > web/biome.json",
    "awk '/^#/ {print > \"ruff.toml\"}' in.txt",
    "awk '/\"/ {print > \"ruff.toml\"} /\"/ {next}' in.txt",
    "awk '/#/ {system(\"rm ruff.toml\")}' in.txt",
    f"echo x > {GATE}",
    f"echo x >> {GATE}",
    f"sed -i 's/a/b/' {GATE}",
    f"echo x | tee {GATE}",
    f"cp other.yml {GATE}",
    f"mv other.yml {GATE}",
    f"f={GATE}; echo x > $f",
    'log="$TMPDIR/x.log"; pytest -c pytest.ini > $log',
    'for f in src/*.py; do sed -i s/a/b/ "$f"; done; cat conftest.py',
    "grep -rln foo . | xargs rm -f; cat ruff.toml",
    f"git restore {GATE}",
    f"git restore --staged --worktree {GATE}",
    f"git restore -SW {GATE}",
    f"git restore --staged --source=feature {GATE}",
    f"git restore --source HEAD~1 -- {GATE}",
    f"git checkout feature -- {GATE}",
    f"git checkout HEAD~1 -- {GATE}",
    f"git checkout -f main {GATE}",
    f"git rm {GATE}",
    f"git restore --staged {GATE} > {GATE}",
    f"awk '{{print > \"{GATE}\"}}' in.txt",
    f"awk '{{print $1 | \"tee {GATE}\"}}' in.txt",
    f"awk 'BEGIN {{ /}}/; print > \"{GATE}\" }}'",
    "awk '{system(\"rm ruff.toml\")}' in.txt",
    "python3 -c \"import os;os.remove('ruff.toml')\"",
    "python3 -c \"import os;os.path.exists('x') or open('ruff.toml','w')\"",
    "find . -name x | xargs sed -n -i 1p ruff.toml",
)


def test_commands(work: Path) -> None:
    path = repo(work / "commands", {GATE: "on: push\n", "ruff.toml": "line-length = 80\n"})
    for command in READS:
        reason = tool_refused(path, "Bash", {"command": command})
        check(f"passes `{command}`", not reason, reason)
    for command in WRITES:
        check(f"refuses `{command}`", bool(tool_refused(path, "Bash", {"command": command})))


def body(work: Path) -> None:
    for test in (test_first_configs, test_scaffold, test_refused, test_refused_by_the_hook_alone, test_unlisted, test_symlink,
                 test_recreated, test_branch_only, test_no_commits, test_commands):
        test(work)
    test_table()


if __name__ == "__main__":
    sys.exit(run("first-gate-", body, lambda: (passed, failed)))
