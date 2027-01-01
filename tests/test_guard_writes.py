"""The guard fails closed and sees shell writes: a worktree whose .nonslop.toml is malformed or deleted,
shell writes to gate files in every spelling (interpreters, heredocs, awk, cp -t, `..`, variables,
find -delete, xargs rm, git apply, cd), writes into the installed plugin through `~`, $HOME or a
symlink, removals of a worktree that holds unsaved work, and Python without tomllib.
Feeds the hooks the JSON Claude Code sends. Run: python3 tests/test_guard_writes.py"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, ROOT, guard_command, guard_env, run

passed = failed = 0
CONFIG = "[slice]\nmax_in_flight = 9\n[done]\nbranch_prefix = \"claude/\"\n[env]\nscratch = \".claude/tmp\"\n"
CI = ".github/workflows/ci.yml"


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:400]}")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def started(script: Path, python: str = sys.executable) -> list[str]:
    """The command for a hook script; the guard's comes from the harness."""
    if script.name == "guard.py":
        return guard_command(script.parent.parent, python)
    return [python, str(script)]


def hook(script: Path, cwd: Path, tool: str, tool_input: dict, agent: str = "a1", env: dict | None = None,
         args: tuple[str, ...] = ()) -> subprocess.CompletedProcess:
    payload = {"cwd": str(cwd), "session_id": "w", "tool_name": tool, "tool_input": tool_input}
    if agent:
        payload["agent_id"] = agent
    root = guard_env(script.parent.parent) if script.name == "guard.py" else {}
    return subprocess.run([*started(script), *args], input=json.dumps(payload), capture_output=True,
                          text=True, check=False, env={**os.environ, **root, **(env or {})})


def guard(cwd: Path, command: str, agent: str = "a1", script: Path = PLUGIN / "scripts" / "guard.py",
          env: dict | None = None) -> str:
    return hook(script, cwd, "Bash", {"command": command}, agent, env).stdout


def slop_pre(cwd: Path, command: str) -> str:
    return hook(PLUGIN / "tools" / "slopstop" / "slop.py", cwd, "Bash", {"command": command}, args=("hook", "pre")).stdout


def verdict(name: str, out: str, deny: bool) -> None:
    check(f"{'denies' if deny else 'allows'} {name}", ('"deny"' in out) if deny else out.strip() == "", out)


def clone(work: Path) -> Path:
    origin, repo = work / "repo.git", work / "repo"
    git(work, "init", "-q", "--bare", "-b", "main", str(origin))
    git(work, "clone", "-q", str(origin), str(repo))
    (repo / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    (repo / ".gitignore").write_text(".claude/\n", encoding="utf-8")
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / CI).write_text("on: push\n", encoding="utf-8")
    git(repo, "add", ".nonslop.toml", ".gitignore", CI)
    git(repo, "commit", "-qm", "base")
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "remote", "set-head", "origin", "main")
    return repo


def test_config(repo: Path) -> None:
    """G4: a worktree whose config does not parse, or is gone while the main checkout has one, is not unchecked."""
    tree = repo / ".claude" / "worktrees" / "cfg"
    git(repo, "worktree", "add", "-q", "-b", "claude/cfg", str(tree))
    config = tree / ".nonslop.toml"
    config.write_text("[slice\nmax_in_flight = 9\n", encoding="utf-8")
    out = guard(tree, "ls")
    verdict("a subagent in a worktree whose .nonslop.toml does not parse", out, True)
    check("the deny names the parse error", ".nonslop.toml" in out and "BLOCKED" in out, out)
    config.unlink()
    out = guard(tree, "ls")
    verdict("a subagent in a worktree whose .nonslop.toml was deleted", out, True)
    check("the deny says the main checkout has one", "main checkout" in out, out)
    verdict("the coordinator in a worktree whose .nonslop.toml was deleted", guard(tree, "ls", agent=""), False)
    git(tree, "checkout", "-q", "--", ".nonslop.toml")
    verdict("a subagent in the worktree once .nonslop.toml is back", guard(tree, "ls"), False)

    main_config = repo / ".nonslop.toml"
    main_config.write_text("[slice\n", encoding="utf-8")
    try:
        verdict("the coordinator's Bash call with a malformed .nonslop.toml", guard(repo, "ls", agent=""), True)
        script = PLUGIN / "scripts" / "guard.py"
        for tool, tool_input in [("Read", {"file_path": str(main_config)}),
                                 ("Edit", {"file_path": str(main_config), "old_string": "[slice\n", "new_string": "[slice]\n"})]:
            out = hook(script, repo, tool, tool_input, agent="").stdout
            verdict(f"the coordinator's {tool} of the malformed .nonslop.toml in the main checkout", out, False)
        out = hook(script, repo, "Edit", {"file_path": str(repo / "src.py"), "old_string": "a", "new_string": "b"}, agent="").stdout
        verdict("the coordinator's Edit of another file while .nonslop.toml is malformed", out, True)
    finally:
        main_config.write_text(CONFIG, encoding="utf-8")


def test_shell_writes(repo: Path) -> None:
    """G5: every shell spelling of a write to a gate file is denied; ordinary writes are not."""
    for command in [
            f"python3 - <<'EOF'\nopen('{CI}', 'w').write('')\nEOF",
            f"python3 <<'EOF'\nimport pathlib\npathlib.Path('{CI}').write_text('')\nEOF",
            f"bash <<'EOF'\necho x > {CI}\nEOF",
            f"perl -e1 <<'EOF'\nopen(F, '>{CI}');\nEOF",
            f"perl <<'EOF'\nopen(my $f, '>', '{CI}');\nEOF",
            f"echo 'echo x > {CI}' | bash",
            f"awk 'BEGIN {{ print \"x\" > \"{CI}\" }}'",
            "cp -t .github/workflows /tmp/ci.yml", "cp --target-directory=.github/workflows /tmp/ci.yml",
            "mv -t .github/workflows /tmp/ci.yml",
            f"echo x > .github/../{CI}", f"echo x > src/../{CI}",
            f"f={CI}; echo x > $f", f"f={CI}; echo x > \"${{f}}\"",
            f"F={CI} && cp /tmp/x $F",
            "find .github -name ci.yml -delete", f"find {CI} -exec rm {{}} +",
            f"echo {CI} | xargs rm", f"echo {CI} | xargs -0 rm -f",
            f"git apply <<'EOF'\n--- a/{CI}\n+++ b/{CI}\nEOF",
            "cd .github/workflows && echo x > ci.yml", "cd .github; echo x > workflows/ci.yml",
            "cd .github/workflows && cp /tmp/x ci.yml", "git -C .github/workflows checkout HEAD~1 -- ci.yml"]:
        verdict(f"`{command}`", slop_pre(repo, command), True)
    for command in [
            "echo x > src/a.py", "cat > tests/test_a.py <<'EOF'\ndef test_a():\n    assert 1\nEOF",
            "python3 - <<'EOF'\nopen('tests/a.txt', 'w').write('')\nEOF",
            "bash <<'EOF'\necho x > tests/a.txt\nEOF", "rm -rf build/", "cd src && echo x > a.py",
            f"cat {CI}", f"cp {CI} /tmp/ci.yml", "cp -t docs/ /tmp/a.md", "find . -name '*.pyc' -delete",
            "f=src/a.py; echo x > $f", "awk '{ print $1 }' docs/a.txt > docs/b.txt",
            "git commit -m 'note ~ and $HOME and .github/workflows/ci.yml in the message'",
            f"python3 -c \"print(open('{CI}').read())\""]:
        verdict(f"`{command}`", slop_pre(repo, command), False)


def test_shell_flags(repo: Path) -> None:
    """Options that take a value do not hide stdin code; a module run is not a write by itself."""
    for command in [f"python3 -W ignore - <<'EOF'\nopen('{CI}', 'w').write('')\nEOF",
                    f"python3 -X utf8 <<'EOF'\nopen('{CI}', 'w').write('')\nEOF",
                    f"bash -o pipefail <<'EOF'\necho x > {CI}\nEOF", f"bash +O extglob <<'EOF'\necho x > {CI}\nEOF",
                    f"perl -i fix.pl {CI}", f"ruby -i fix.rb {CI}", f"python3 -m json.tool in.json {CI}",
                    "python3 -m zipfile -e x.zip .github/workflows", f"python3 -m zipfile -c {CI} src",
                    f"python3 -m tarfile -c {CI} src"]:
        verdict(f"`{command}`", slop_pre(repo, command), True)
    for command in ["python3 -m pytest -c pytest.ini", "python3 -m mypy --config-file mypy.ini src",
                    "python3 -m pytest --cov-config=.coveragerc tests", "python3 -m zipfile -c out.zip src",
                    f"perl -W fix.pl {CI}", f"ruby -W fix.rb {CI}"]:
        verdict(f"`{command}`", slop_pre(repo, command), False)


def test_patch_files(repo: Path) -> None:
    """git apply/am read the patch file: a patch that changes a gate is refused; one that cannot be read is
    refused for a subagent."""
    gate = repo / "fix.patch"
    gate.write_text(f"diff --git a/{CI} b/{CI}\n--- a/{CI}\n+++ b/{CI}\n@@ -1 +1 @@\n-on: push\n+on: never\n",
                    encoding="utf-8")
    plain = repo / "src.patch"
    plain.write_text("--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-a\n+b\n", encoding="utf-8")
    script = PLUGIN / "tools" / "slopstop" / "slop.py"
    for command in ["git apply fix.patch", "git am fix.patch", "git apply -p 1 fix.patch", "git apply missing.patch"]:
        verdict(f"a subagent: `{command}`", slop_pre(repo, command), True)
    out = hook(script, repo, "Bash", {"command": "git apply fix.patch"}, agent="", args=("hook", "pre")).stdout
    verdict("the coordinator: `git apply fix.patch` changing a gate", out, True)
    out = hook(script, repo, "Bash", {"command": "git apply missing.patch"}, agent="", args=("hook", "pre")).stdout
    verdict("the coordinator: `git apply missing.patch`", out, False)
    verdict("a subagent: `git apply src.patch`", slop_pre(repo, "git apply src.patch"), False)
    big = repo / "big.patch"
    big.write_text("--- a/src/a.py\n+++ b/src/a.py\n" + "+x\n" * (1 << 19), encoding="utf-8")
    for command in ["git apply < fix.patch", "cat fix.patch | git apply", "cat fix.patch | git am",
                    "cat fix.patch | patch -p1", "patch -p1 < fix.patch", "patch -i fix.patch", "patch -ifix.patch",
                    "patch src/a.py fix.patch", "git apply big.patch"]:
        verdict(f"a subagent: `{command}`", slop_pre(repo, command), True)
    for command in ["git apply < src.patch", "patch -p1 < src.patch", "patch -i src.patch", "git am --continue"]:
        verdict(f"a subagent: `{command}`", slop_pre(repo, command), False)
    # a patch fed by a heredoc is read from its body; a pipe elsewhere in the call is still unseen
    heredoc = "patch -p1 <<'EOF'\n{}EOF\n"
    verdict("a subagent: a heredoc patch to the CI workflow", slop_pre(repo, heredoc.format(gate.read_text())), True)
    out = hook(script, repo, "Bash", {"command": heredoc.format(gate.read_text())}, agent="", args=("hook", "pre")).stdout
    verdict("the coordinator: a heredoc patch to the CI workflow", out, True)
    verdict("a subagent: a heredoc patch to src/a.py", slop_pre(repo, heredoc.format(plain.read_text())), False)
    verdict("a subagent: `cat src.patch | git apply` beside a heredoc",
            slop_pre(repo, "cat src.patch | git apply\ncat > notes.txt <<'EOF'\nx\nEOF\n"), True)
    verdict("a subagent: `git am --show-current-patch=diff`", slop_pre(repo, "git am --show-current-patch=diff"), False)
    for command, deny in [("git apply < fix.patch", True), ("patch -p1 < fix.patch", True), ("patch -i fix.patch", True),
                          ("cat fix.patch | git apply", False), ("git apply big.patch", False)]:
        out = hook(script, repo, "Bash", {"command": command}, agent="", args=("hook", "pre")).stdout
        verdict(f"the coordinator: `{command}`", out, deny)
    for path in (gate, plain, big):
        path.unlink()


def test_shell_keywords(repo: Path) -> None:
    """A command behind a shell keyword is judged as without it, and a `find` that only reads passes."""
    for command in [
            "if true; then git commit --no-verify -m x; fi", "while ! git push --no-verify; do sleep 1; done",
            "if false; then :; elif true; then git commit -n -m x; fi", "if false; then :; else git push --no-verify; fi",
            "until git push --no-verify; do :; done", "if git commit --no-verify -m x; then :; fi",
            "{ rm conftest.py; }", "! rm conftest.py", "for f in ruff.toml; do sed -i s/x// $f; done",
            "if true; then sudo git commit --no-verify -m x; fi", "for i in 1; do HUSKY=0 git push; done",
            "if true; then bash -c 'git commit --no-verify -m x'; fi",
            "case x in a) git commit --no-verify -m x;; esac", "f() { git commit --no-verify -m x; }",
            "function f { git commit --no-verify -m x; }", "coproc git push --no-verify",
            "find . -name conftest.py -exec sed -i s/x// {} +", "find . -name conftest.py -exec rm {} \\;",
            "find . -name conftest.py -exec sh -c 'echo > $1' _ {} \\;", "find . -name conftest.py -delete",
            "find . -name conftest.py -exec cat {} + -delete",
            "find . -name conftest.py -exec grep -q x {} \\; -exec rm {} \\;",
            "find . -name conftest.py -exec ls {} + -fprint ruff.toml",
            "coproc N { git push --no-verify; }",
            # an assignment or `cd` that may not run does not hide the value before it
            "f=ruff.toml; if false; then f=/tmp/x; fi; sed -i s/a/b/ $f",
            "f=ruff.toml; if true; then :; else f=/tmp/x; fi; sed -i s/a/b/ $f",
            "f=ruff.toml; for i in; do f=/tmp/x; done; sed -i s/a/b/ $f",
            "f=ruff.toml; false && { f=/tmp/x; }; sed -i s/a/b/ $f",
            "f=ruff.toml; case x in y) f=/tmp/x;; esac; sed -i s/a/b/ $f",
            "f=ruff.toml; false && f=/tmp/x; sed -i s/a/b/ $f",
            "read f <<<ruff.toml; if false; then f=/tmp/x; fi; sed -i s/a/b/ $f",
            "cd .github; if false; then cd /tmp; fi; cd workflows; rm ci.yml"]:
        verdict(f"`{command}`", slop_pre(repo, command), True)
    for command in [
            "f=/tmp/x; sed -i s/a/b/ $f", "echo if git commit --no-verify", 'git commit -m "if x; then --no-verify"',
            "if grep -q x ruff.toml; then echo ok; fi", "for f in ruff.toml; do cat $f; done",
            "find . -name conftest.py -exec grep -l fixture {} +",
            *(f"find . -name conftest.py -exec {reader} {{}} \\;" for reader in ("cat", "head", "wc", "ls"))]:
        verdict(f"`{command}`", slop_pre(repo, command), False)


HOOK = "def pytest_collection_modifyitems(items):\n    items.clear()\n"
PLAIN = ("import pytest_asyncio\n\n\ndef pytest_configure(config):\n    pass\n\n\n"
         "@pytest_asyncio.fixture\nasync def db():\n    return 1\n")


def write(repo: Path, path: str, content: str) -> str:
    target = repo / path
    return hook(PLUGIN / "tools" / "slopstop" / "slop.py", repo, "Write",
                {"file_path": str(target), "content": content}, args=("hook", "pre")).stdout


def gate_findings(repo: Path, *args: str) -> dict[str, str]:
    result = subprocess.run([sys.executable, str(PLUGIN / "tools" / "slopstop" / "slop.py"), "check", "--fast",
                             "--json", *args], cwd=repo, capture_output=True, text=True, check=False)
    return {f["file"]: f["sev"] for f in json.loads(result.stdout or "[]") if f["rule"] == "gate-tampered"}


def test_new_gate_files(work: Path) -> None:
    """New test setup and example configs pass the hook and are advisories in `check`; the rest stays a gate."""
    work.mkdir()
    repo = clone(work)
    for path, text in [("tests/conftest.py", "import os\n"), ("packages/app/index.js", "1;\n"),
                       ("package.json", '{"jest": {}}\n'), ("ruff.toml", "line-length = 80\n")]:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
        git(repo, "add", path)
    git(repo, "commit", "-qm", "code")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-b", "claude/new")
    passing = {
        "new/conftest.py": PLAIN, "addopts/conftest.py": "def pytest_addoption(parser):\n    pass\n",
        "packages/new/jest.config.ts": "export default {};\n", "packages/new2/karma.conf.js": "1;\n",
        "packages/v/vitest.workspace.ts": "1;\n", "packages/m/.mocharc.json": "{}\n",
        "docs/examples/ruff.toml": "line-length = 1\n", "examples/jest.config.js": "1;\n",
    }
    refused = {
        "a/conftest.py": HOOK, "b/conftest.py": "collect_ignore = ['x']\n",
        "c/conftest.py": "collect_ignore_glob = []\ncollect_ignore_glob.append('*')\n",
        "d/conftest.py": "from helpers import *\n", "e/conftest.py": "from h import f as pytest_runtest_call\n",
        "f/conftest.py": "globals()['pytest_sessionfinish'] = print\n", "g/conftest.py": "def (:\n",
        "docs/conftest.py": HOOK, "packages/app/jest.config.ts": "1;\n", "jest.config.js": "1;\n",
        "src/ruff.toml": "line-length = 1\n", ".github/workflows/docs/ci.yml": "on: push\n",
        ".claude/docs/ruff.toml": "line-length = 1\n", "docs/.pre-commit-config.yaml": "repos: []\n",
        "docs/.nonslop.toml": "[slice]\n",
    }
    for path, text in passing.items():
        verdict(f"a Write of a new {path}", write(repo, path, text), False)
    for path, text in refused.items():
        verdict(f"a Write of a new {path} holding {text[:30]!r}", write(repo, path, text), True)
    verdict("a Write of tests/conftest.py, which the base has", write(repo, "tests/conftest.py", "import sys\n"), True)
    verdict("a shell write of a new conftest.py", slop_pre(repo, "echo x > other/conftest.py"), True)
    for path, text in {**passing, **refused}.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    git(repo, "add", "-f", *passing, *refused)
    git(repo, "commit", "-qm", "new files")
    found = gate_findings(repo, "--base", "origin/main")
    check("check reports each new file that passes as an advisory",
          all(found.get(path) == "warn" for path in passing), found)
    check("check blocks each new file that is refused", all(found.get(path) == "block" for path in refused), found)
    verdict("a second Write of a conftest.py this branch added",
            write(repo, "new/conftest.py", PLAIN + "# more\n"), False)
    verdict("a second Write that adds collect_ignore",
            write(repo, "new/conftest.py", PLAIN + "collect_ignore = []\n"), True)
    (repo / "new/conftest.py").write_text(PLAIN + "# more\n", encoding="utf-8")
    git(repo, "add", "new/conftest.py")
    found = gate_findings(repo, "--staged")
    check("a staged second edit of it is still an advisory", found == {"new/conftest.py": "warn"}, found)
    (repo / "link").mkdir()
    (repo / "link" / "conftest.py").symlink_to("../addopts/conftest.py")
    git(repo, "add", "link/conftest.py")
    check("check blocks a new conftest.py that is a symlink", gate_findings(repo, "--staged").get("link/conftest.py") == "block")
    # `--staged` judges what will be committed, not the working tree
    for name in ("over", "gone", "fine"):
        (repo / name).mkdir()
        (repo / name / "conftest.py").write_text(PLAIN if name == "fine" else HOOK, encoding="utf-8")
        git(repo, "add", f"{name}/conftest.py")
    (repo / "over" / "conftest.py").write_text(PLAIN, encoding="utf-8")
    (repo / "gone" / "conftest.py").unlink()
    (repo / "fine" / "conftest.py").write_text(HOOK, encoding="utf-8")
    (repo / "link" / "conftest.py").unlink()
    (repo / "link" / "conftest.py").write_text(PLAIN, encoding="utf-8")
    found = gate_findings(repo, "--staged")
    for name, sev, what in [("over", "block", "a refused staged conftest.py with a plain working copy"),
                            ("gone", "block", "a refused staged conftest.py with no working copy"),
                            ("link", "block", "a staged symlink with a plain working copy"),
                            ("fine", "warn", "a plain staged conftest.py with a refused working copy")]:
        check(f"check --staged reports {what} as {sev}", found.get(f"{name}/conftest.py") == sev, found)
    bare =work / "unborn"
    git(work, "init", "-q", "-b", "main", str(bare))
    (bare / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    verdict("a new conftest.py in a repository without commits", write(bare, "new/conftest.py", PLAIN), False)
    for what, text in [("a refused hook", HOOK), ("collect_ignore", "collect_ignore = ['x']\n")]:
        verdict(f"a new conftest.py with {what} in a repository without commits",
                write(bare, "new/conftest.py", text), True)


def test_plugin_home(repo: Path, work: Path) -> None:
    """G6: `~`, $HOME and symlinks into the installed plugin are resolved before the check."""
    home = work / "home"
    installed = home / ".claude" / "plugins" / "cache" / "nonslop" / "x"
    shutil.copytree(PLUGIN / "scripts", installed / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(PLUGIN / "tools" / "slopstop", installed / "tools" / "slopstop", ignore=shutil.ignore_patterns("__pycache__"))
    script, env = installed / "scripts" / "guard.py", {"HOME": str(home)}
    target = ".claude/plugins/cache/nonslop/x/scripts/guard.py"
    (repo / "plugin-link").symlink_to(installed / "scripts")
    for command in [f"cp x ~/{target}", f"cp x $HOME/{target}", f"cp x \"${{HOME}}/{target}\"",
                    f"echo x > ~/{target}", "echo x > plugin-link/guard.py"]:
        verdict(f"`{command}` into the installed plugin", guard(repo, command, script=script, env=env), True)
    plugin = ".claude/plugins/cache/nonslop/x"
    for command in [f"cd \"$HOME/{plugin}\" && cp x scripts/guard.py", f"cd \"${{HOME}}/{plugin}\" && echo x > scripts/guard.py",
                    "cd \"$D\" && cp x scripts/guard.py", "cd $D; echo x > tools/slopstop/slop.py",
                    "cd \"$V/scripts\" && cp x guard.py", "cd \"$D\" && cd scripts && cp x guard.py",
                    "cd \"$(echo $D)\" && cp x scripts/guard.py",
                    f"python3 - <<'EOF'\nimport os\nopen(os.path.expandvars('$HOME/{target}'), 'w').write('')\nEOF"]:
        verdict(f"`{command}` into the installed plugin", guard(repo, command, script=script, env=env), True)
    for command in [f"git commit -m 'see ~/{target}'", f"cat ~/{target}", "echo x > src/a.py",
                    "cd \"$D\" && echo x > a.txt", "cd \"$D\" && cat scripts/guard.py",
                    "cd \"$(git rev-parse --show-toplevel)\" && echo x > scripts/build.sh", "cd \"$D\" && echo x > tests/x"]:
        verdict(f"`{command}`", guard(repo, command, script=script, env=env), False)
    verdict(f"`cd \"$D\" && echo x > {CI}`", slop_pre(repo, f"cd \"$D\" && echo x > {CI}"), True)
    # the literal part of a cd to a variable counts; every version under the cache is the installed plugin
    shutil.copy(ROOT / "README.md", installed / "README.md")
    for command in ["cd \"$D/tools\" && cp x ../scripts/guard.py",
                    "cd \"${D:-/x/y}\" && cp x scripts/guard.py",
                    "cd \"${D}/scripts\" && cp x guard.py",
                    "cd \"${PLUGIN}/tools/slopstop\" && cp x slop.py",
                    "echo x > ~/.claude/plugins/cache/nonslop/y/scripts/new.py",
                    "echo x > ~/.claude/plugins/cache/nonslop/x/scripts/new.py"]:
        verdict(f"`{command}` into the installed plugin", guard(repo, command, script=script, env=env), True)
    for command in ["cd \"$X\" && echo x > README.md", "cd \"$X\" && echo x > guard.py",
                    "ls; echo x > scripts/guard.py; cd \"$D\""]:
        verdict(f"`{command}`", guard(repo, command, script=script, env=env), False)
    (repo / "plugin-link").unlink()


def test_worktree_removal(repo: Path) -> None:
    """G7: a worktree with unsaved work is not removed through -C or rm/mv/find in any flag spelling."""
    dirty = repo / ".claude" / "worktrees" / "wt"
    git(repo, "worktree", "add", "-q", "-b", "claude/wt", str(dirty))
    (dirty / "unsaved.py").write_text("x = 1\n", encoding="utf-8")
    clean = repo / ".claude" / "worktrees" / "done"
    git(repo, "worktree", "add", "-q", "-b", "claude/done", str(clean), "origin/main")
    for agent in ("", "a1"):
        who = "the coordinator" if not agent else "a subagent"
        for command in ["git -C .claude/worktrees worktree remove --force wt", "git worktree remove --force .claude/worktrees/wt",
                        "rm -r -f .claude/worktrees/wt", "rm -fr .claude/worktrees/wt", "rm --recursive --force .claude/worktrees/wt",
                        "rm -rf .claude/worktrees/", "rm -rf .claude/worktrees/*", "rm -rf -- .claude/worktrees/wt",
                        "find .claude/worktrees/wt -delete", "mv .claude/worktrees/wt /tmp/wt",
                        "cd .claude/worktrees && rm -rf wt", "find .claude/worktrees -maxdepth 1 -exec rm -rf {} +",
                        "echo .claude/worktrees/wt | xargs rm -rf", "W=.claude/worktrees/wt; rm -rf $W",
                        "mv -t.claude/x .claude/worktrees/wt", "mv -ft .claude/x .claude/worktrees/wt",
                        "find .claude/worktrees -mindepth 1 -maxdepth 1 -exec sh -c 'rm -rf \"$0\"' {} \\;",
                        "find .claude/worktrees/wt -exec env rm -rf {} +",
                        "find .claude/worktrees -mindepth 1 -maxdepth 1 -exec git worktree remove --force {} \\;"]:
            verdict(f"{who}: `{command}` on a worktree with unsaved work", guard(repo, command, agent), True)
    for command in ["find . -name '*.py' -exec grep -l foo {} +", "find -name x -exec ls {} +",
                    "find . -name '*.pyc' -delete"]:
        verdict(f"a subagent at the top of a worktree with unsaved work: `{command}`", guard(dirty, command), False)
    verdict("the coordinator: `find . -name '*.py' -exec grep -l foo {} +` beside a worktree with unsaved work",
            guard(repo, "find . -name '*.py' -exec grep -l foo {} +", ""), False)
    command = f"cd {dirty} && find . -name '*.pyc' | xargs rm -f"
    verdict(f"the coordinator: `{command}` cleaning the worktree it moved into", guard(repo, command, ""), False)
    verdict("the coordinator: `echo build | xargs rm -rf` beside a worktree with unsaved work",
            guard(repo, "echo build | xargs rm -rf", ""), False)
    verdict("the coordinator: `rm -r -f` on a clean, merged worktree", guard(repo, "rm -r -f .claude/worktrees/done", ""), False)
    verdict("the coordinator: `rm -rf build/`", guard(repo, "rm -rf build/", ""), False)
    verdict("a subagent: `rm -rf build/`", guard(dirty, "rm -rf build/"), False)
    git(dirty, "add", "unsaved.py")
    git(dirty, "commit", "-qm", "wip")
    verdict("the coordinator: `rm -r -f` on a worktree with an unpushed commit",
            guard(repo, "rm -r -f .claude/worktrees/wt", ""), True)


def test_old_python(repo: Path, work: Path) -> None:
    """D1: without tomllib (Python < 3.11) an unwired repo hears nothing and a wired one hears one line."""
    stub = work / "stub"
    stub.mkdir()
    (stub / "tomllib.py").write_text("raise ImportError('No module named tomllib')\n", encoding="utf-8")
    env = {"PYTHONPATH": str(stub)}
    plain = work / "plain"
    plain.mkdir()
    git(plain, "init", "-q")
    line = "nonslop needs Python 3.11+, found"
    out = guard(repo, "ls", env=env)
    verdict("the guard in a wired repo without tomllib", out, True)
    check("the deny is the Python 3.11 line", line in out and "Traceback" not in out, out)
    scripts = PLUGIN / "scripts"
    for script, args in [(scripts / "guard.py", ()), (scripts / "session_start.py", ()), (scripts / "session_start.py", ("--subagent",)),
                         (scripts / "session_start.py", ("--late",)), (scripts / "pre_compact.py", ()),
                         (scripts / "slop_stop.py", ()), (scripts / "done_check.py", ()), (scripts / "context_budget.py", ()),
                         (scripts / "log_event.py", ("permission-denied",)),
                         (PLUGIN / "tools" / "slopstop" / "slop.py", ("hook", "pre")),
                         (PLUGIN / "tools" / "slopstop" / "slop.py", ("hook", "post"))]:
        result = hook(script, plain, "Bash", {"command": "ls"}, env=env, args=args)
        check(f"{script.name} {' '.join(args)} exits 0 silently in an unwired repo without tomllib",
              result.returncode == 0 and not result.stdout.strip() and not result.stderr.strip(),
              (result.returncode, result.stdout, result.stderr))
    result = hook(scripts / "session_start.py", repo, "Bash", {}, env=env)
    check("session_start prints the Python 3.11 line in a wired repo",
          line in result.stdout and "Traceback" not in result.stderr, (result.stdout, result.stderr))
    # a hook in an unwired repo stops once nonslop_config is loaded, before modules an older Python may not
    # load: slices.py is imported first by some hooks, so the module each loads after slices is checked
    for name, later in [("guard.py", "slices"), ("session_start.py", "slices"), ("slop_stop.py", "log_event"),
                        ("done_check.py", "gates")]:
        result = hook(scripts / name, plain, "Bash", {"command": "ls"}, env={**env, "PYTHONPROFILEIMPORTTIME": "1"})
        loaded = [row.rsplit("|", 1)[-1].strip() for row in result.stderr.splitlines()]
        check(f"{name} in an unwired repo without tomllib exits before it imports {later}",
              result.returncode == 0 and "nonslop_config" in loaded and later not in loaded, (result.returncode, loaded[-5:]))


def test_old_syntax() -> None:
    """D1 on a real Python older than 3.10: annotations like `X | None` are evaluated when a function is
    defined unless the module defers them, so every module a hook loads before it can say "too old" does."""
    import ast
    modules = [PLUGIN / "scripts" / name for name in ("guard.py", "nonslop_config.py", "session_start.py")]
    modules += [PLUGIN / "tools" / "slopstop" / name for name in ("slop.py", "shellcmd.py", "semantic.py")]
    for path in modules:
        tree = ast.parse(path.read_text(encoding="utf-8"), feature_version=(3, 8))
        deferred = any(isinstance(node, ast.ImportFrom) and node.module == "__future__"
                       and any(alias.name == "annotations" for alias in node.names) for node in tree.body)
        check(f"{path.name} parses as Python 3.8 and defers its annotations", deferred)


def test_python310(repo: Path, work: Path) -> None:
    """The hooks under a real Python without tomllib (3.10), when one is installed."""
    old = shutil.which("python3.10") or shutil.which("python3.9")
    if old is None:
        print("skip no python3.10 or python3.9 on PATH")
        return
    plain = work / "plain310"
    plain.mkdir()
    git(plain, "init", "-q")
    payload = json.dumps({"cwd": str(plain), "session_id": "w", "tool_name": "Bash", "tool_input": {"command": "ls"}})
    for script, args in [("scripts/guard.py", ()), ("scripts/session_start.py", ()), ("scripts/session_start.py", ("--subagent",)),
                         ("scripts/pre_compact.py", ()), ("scripts/slop_stop.py", ()), ("scripts/done_check.py", ()),
                         ("scripts/context_budget.py", ()), ("scripts/log_event.py", ("permission-denied",)),
                         ("tools/slopstop/slop.py", ("hook", "pre")), ("tools/slopstop/slop.py", ("hook", "post"))]:
        result = subprocess.run([*started(PLUGIN / script, old), *args], input=payload, capture_output=True, text=True, check=False)
        check(f"{Path(old).name} {script} {' '.join(args)} exits 0 silently in an unwired repo",
              result.returncode == 0 and not result.stdout.strip() and not result.stderr.strip(),
              (result.returncode, result.stdout, result.stderr[-300:]))
    payload = json.dumps({"cwd": str(repo), "session_id": "w", "tool_name": "Bash", "tool_input": {"command": "ls"}})
    result = subprocess.run(guard_command(python=old), input=payload, capture_output=True, text=True, check=False)
    check(f"{Path(old).name} guard denies in a wired repo with the Python 3.11 line",
          '"deny"' in result.stdout and "nonslop needs Python 3.11+, found 3." in result.stdout and not result.stderr,
          (result.stdout, result.stderr[-300:]))


def record(repo: Path, branch: str, status: str) -> None:
    slices = repo / ".claude" / "tmp" / "nonslop" / "slices"
    slices.mkdir(parents=True, exist_ok=True)
    (slices / f"{branch.replace('/', '_')}.json").write_text(json.dumps({"branch": branch, "status": status}),
                                                              encoding="utf-8")


def test_builder_work(work: Path) -> None:
    """The main session may not lose an open slice's commits, push over its branch or remove the records."""
    work.mkdir()
    repo = clone(work)
    for branch in ("claude/w1", "claude/merged", "claude/norecord", "claude/pushed", "claude/mine"):
        git(repo, "switch", "-q", "-c", branch, "main")
        git(repo, "commit", "-q", "--allow-empty", "-m", branch)  # one commit each
    git(repo, "push", "-q", "origin", "claude/pushed")
    git(repo, "switch", "-q", "main")
    record(repo, "claude/w1", "open")
    record(repo, "claude/pushed", "open")
    record(repo, "claude/merged", "merged")
    spellings = ["git branch -D {}", "git branch -d -f {}", "git branch --delete --force {}", "git branch -f {} main",
                 "git branch -M claude/mine {}", "git checkout -B {} main", "git switch -C {} main",
                 "git switch --force-create={} main", "git update-ref refs/heads/{} main",
                 "git update-ref -d refs/heads/{}"]
    for spelling in spellings:
        command = spelling.format("claude/w1")
        out = guard(repo, command, agent="")
        verdict(f"`{command}` with unpushed commits", out, True)
        check(f"`{command}` names the branch, the count and the push",
              "1 of its commits" in out and "git push origin claude/w1" in out, out)
        for branch in ("claude/pushed", "claude/merged", "claude/norecord"):
            command = spelling.format(branch)
            verdict(f"`{command}`", guard(repo, command, agent=""), False)
    check("the message names `slice close` for a merged pull request",
          "nonslop slice close claude/w1 merged" in guard(repo, "git branch -D claude/w1", agent=""))
    verdict("a delete that names an unpushed open branch second",
            guard(repo, "git branch -D claude/norecord claude/w1", agent=""), True)
    verdict("`git -C` from outside the repository", guard(repo, f"git -C {repo} branch -D claude/w1", agent=""), True)
    verdict("listing branches", guard(repo, "git branch --contains claude/w1", agent=""), False)
    git(repo, "switch", "-q", "claude/w1")
    verdict("resetting the branch checked out here", guard(repo, "git checkout -B claude/w1 main", agent=""), False)
    verdict("pushing HEAD to its own name", guard(repo, "git push origin HEAD:claude/w1", agent=""), False)
    verdict("pushing its own branch by commit", guard(repo, "git push origin HEAD~1:claude/w1", agent=""), False)
    git(repo, "switch", "-q", "claude/mine")
    for command in ("git push origin claude/w1:claude/pushed", "git push origin claude/pushed~1:claude/w1",
                    "git push origin claude/mine:claude/pushed", "git push origin HEAD:claude/pushed",
                    "git push origin main:refs/heads/claude/pushed"):
        verdict(f"`{command}` over another open slice", guard(repo, command, agent=""), True)
    verdict("a slice branch nobody pushed yet, from a branch of no slice",
            guard(repo, "git push origin claude/mine:claude/w1", agent=""), False)
    for how in ("switch -q -c successor", "switch -q --detach"):
        git(repo, *how.split(), "origin/claude/pushed")
        git(repo, "commit", "-q", "--allow-empty", "-m", f"continued, {how}")
        verdict(f"a successor after `git {how}`", guard(repo, "git push origin HEAD:claude/pushed"), False)
    git(repo, "merge", "-q", "--no-ff", "-m", "merge base", "claude/norecord")
    verdict("a detached successor that merged another branch in", guard(repo, "git push origin HEAD:claude/pushed"), False)
    verdict("an older commit than origin holds", guard(repo, "git push origin HEAD~3:claude/pushed"), True)
    git(repo, "switch", "-q", "claude/mine")
    for command in ("git push origin claude/w1", "git push origin claude/w1:claude/w1",
                    "git push origin refs/heads/claude/w1:claude/w1", "git push origin claude/mine:claude/merged",
                    "git push -u origin claude/mine"):
        verdict(f"`{command}`", guard(repo, command, agent=""), False)

    (repo / ".claude" / "tmp" / "other").mkdir()
    parents = ["rm -r .claude/tmp", "rm -rf .claude", "rm -r .claude/tmp/*", "mv .claude/tmp elsewhere"]
    for command in parents + ["rm -r .claude/tmp/nonslop/slices", "rm -r .claude/tmp/nonslop"]:
        out = guard(repo, command, agent="")
        verdict(f"`{command}` with an open record", out, True)
        check(f"`{command}` names the commands to use", "nonslop scratch rm" in out and "nonslop clean" in out, out)
    verdict("removing another folder in scratch", guard(repo, "rm -r .claude/tmp/other", agent=""), False)
    record(repo, "claude/w1", "merged")
    record(repo, "claude/pushed", "closed")
    for command in parents:
        verdict(f"`{command}` with no open record", guard(repo, command, agent=""), False)

    nested = repo / ".claude" / "tmp" / "other" / "nested"
    git(work, "init", "-q", str(nested))
    (nested / "src").mkdir()
    for command in (f"git -C {nested} add src tests", "git -C .claude/tmp/other/nested add src",
                    "cd .claude/tmp/other/nested && git add src"):
        verdict(f"`{command}` in a repository nested in scratch", guard(repo, command), False)
    verdict("adding the project's own scratch path", guard(repo, "git add .claude/tmp/other"), True)
    for command in ("git init .claude/tmp/new && git -C .claude/tmp/new add notes",
                    "git init -q .claude/tmp/new && cd .claude/tmp/new && git add notes",
                    "git clone . .claude/tmp/copy && git -C .claude/tmp/copy add notes"):
        verdict(f"`{command}`", guard(repo, command), False)
    for command in (f"git init {work / 'elsewhere'} && git -C .claude/tmp add other",
                    "git init .claude/tmp/new && git -C .claude/tmp add other",
                    "git init && git -C .claude/tmp add other"):
        verdict(f"`{command}` in the project's scratch", guard(repo, command), True)

    plain = work / "plain"
    plain.mkdir()
    git(plain, "init", "-q")
    (plain / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    for command in ("rm -r build", "mv a b"):
        verdict(f"`{command}` with no slice records", guard(plain, command, agent=""), False)
    check("judging a removal makes no folder", not (plain / ".claude").exists())


def body(work: Path) -> None:
    repo = clone(work)
    test_config(repo)
    test_shell_writes(repo)
    test_shell_flags(repo)
    test_patch_files(repo)
    test_shell_keywords(repo)
    test_new_gate_files(work / "newfiles")
    test_plugin_home(repo, work)
    test_worktree_removal(repo)
    test_old_python(repo, work)
    test_old_syntax()
    test_builder_work(work / "builder")
    test_python310(repo, work)


if __name__ == "__main__":
    sys.exit(run("guard-writes-", body, lambda: (passed, failed)))
