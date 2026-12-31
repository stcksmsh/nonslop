"""Harmless commands that slopstop refused, each beside the dangerous neighbours it has to go on refusing.

Every `allowed` case failed before the rule beside it was narrowed; every `refused` case was refused then too,
but for some of the links in `linked_gates`, which no rule saw.
Markers are built from parts, because the installed hook reads this file too.

Run: python3 tests/test_slop_false_refusals.py
"""
import contextlib
import importlib
import io
import subprocess
import sys
import time
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "tools" / "slopstop"))
slop = importlib.import_module("slop")
advice = importlib.import_module("advice")

passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:600]}")


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def commands(repo: Path, allowed: list[str], refused: list[str]) -> None:
    cfg = {**slop.load_config(repo), "protected": ["src/gate.sh"]}
    for wanted, group in (("allowed", allowed), ("refused", refused)):
        for command in group:
            # a subagent, for whom a patch that cannot be read is refused too
            hit = slop.bash_verdict(command, repo, cfg, repo, True)
            check(f"{wanted}: {command!r}", bool(hit) == (wanted == "refused"), hit)


def heredoc(body: str, start: str = "python3 - <<'E'", after: str = "") -> str:
    return f"{start}\n{body}\nE{after}"


def python_heredocs(repo: Path) -> None:
    names = "open('a.py', 'w').write('see ruff.toml')"
    commands(repo, [
        heredoc(names),
        heredoc(names, "python3 <<E"),
        heredoc(names, "python - <<'E'"),
        heredoc(names, 'python <<"E" 2>&1 | tail -5'),
        heredoc(names, "cd src && python3 - <<'E'"),
        heredoc(names, after="\ngit diff a.py | head -5"),
        heredoc("p = 'a.py'\ns = open(p).read()\ns = s.replace('x', 'ruff.toml')\nopen(p, 'w').write(s)"),
        heredoc("import re\nwith open('a.py', mode='a', encoding='utf-8') as f:\n    f.write(re.sub('x', 'y', 'ruff.toml'))"),
    ], [
        # the gate file is what is written, or may be
        heredoc("open('ruff.toml', 'w').write('')"),
        heredoc("p = 'ruff.toml'\nopen(p, 'w').write('')"),
        heredoc("p = 'a.py'\np = 'ruff.toml'\nopen(p, 'w').write('')"),
        heredoc("p = 'a.py'\nfor p in ['ruff.toml']:\n    open(p, 'w').write('')"),
        heredoc("def f(p):\n    open(p, 'w').write('')\nf('ruff.toml')"),
        heredoc("open('ruff' + '.toml', 'w').write('ruff.toml')"),
        heredoc("open(f\"{'ruff'}.toml\", 'w').write('ruff.toml')"),
        heredoc("open('.github/../ruff.toml', 'r+').write('')"),
        heredoc("m = 'w'\nopen('ruff.toml', m).write('')"),
        heredoc("open(*('ruff.toml', 'w')).write('')"),
        heredoc("o = open\no('ruff.toml', 'w').write('')"),
        heredoc("open('ruff.toml', 'w').write('')", "cd src && cd .. && python3 - <<'E'"),
        # another way to write than open()
        heredoc("import pathlib\npathlib.Path('ruff.toml').write_text('')"),
        heredoc("from pathlib import Path\nPath('ruff.toml').write_text('')"),
        heredoc("import shutil\nshutil.copy('a.py', 'ruff.toml')"),
        heredoc("import os\nos.rename('a.py', 'ruff.toml')"),
        heredoc("import os\nos.replace('a.py', 'ruff.toml')"),
        heredoc("import os\nos.system('echo > ruff.toml')"),
        # without another write beside it, the reader takes this one and the next for reading: an older gap
        heredoc("import subprocess\nopen('a.py', 'w')\nsubprocess.run(['cp', 'a.py', 'ruff.toml'])"),
        heredoc("__import__('os').remove('ruff.toml')"),
        heredoc("exec(\"open('ruff.toml', 'w')\")"),
        heredoc("open('a.py', 'w')\ngetattr(__builtins__, 'open')('ruff.toml', 'w')"),
        heredoc("open('.git/config', 'w').write('ruff.toml')"),
        heredoc("open('config', 'w').write('ruff.toml')", "cd .git && python3 - <<'E'"),
        heredoc("open('.gitconfig', 'w').write('ruff.toml')", "cd ~ && python3 - <<'E'"),
        heredoc("open('/proc/self/cwd/a.py', 'w').write('ruff.toml')"),
        heredoc("open('pyproject.toml', 'w').write('[tool.ruff]  # ruff.toml')"),
        heredoc("open('ci.yml', 'w').write('ruff.toml')", "cd $D && python3 - <<'E'"),
        heredoc("open('ci.yml', 'w').write('ruff.toml')", "cd .github/w* && python3 - <<'E'"),
        heredoc("open('ci.yml', 'w').write('ruff.toml')", "cd - && python3 - <<'E'"),
        heredoc("import json\njson.codecs.open('ruff.toml', 'w')"),
        heredoc("import sys\nsys.modules['os'].remove('ruff.toml')"),
        heredoc("open('re.py', 'w').write(\"open('ruff.toml', 'w')\")\nimport re"),
        heredoc("def broken(:\nopen('ruff.toml', 'w')"),
        # another start of python runs another text, or this one in another way
        heredoc('"""\nopen("ruff.toml", "w")\n#"""', "python3 -x /dev/stdin <<'E'"),
        heredoc('"""\nopen("ruff.toml", "w")\n#"""', "python3 -x - <<'E'"),
        *(heredoc(names, f"python3 {start} <<'E'") for start in (
            "/dev/stdin", "-i", "-i -", "-S -", "-W ignore -", "-X importtime -", "- a.py", "- 3")),
        heredoc(names, "cat a.sh | python3 - 3<<'E'"),
        heredoc(names, "python3 - <<'E' <a.sh"),
        heredoc(names, "python3 - <<'E' <&3"),
        heredoc(names, "python3 - <<'E' -x"),
        heredoc(names, "python3 <<'E' -x"),
        heredoc(names, "./python3 - <<'E'"),
        heredoc(names, "X=1 \\\npython3 - <<'E'"),
        heredoc(names, "env python3 - <<'E'"),
        heredoc(names, "python3.11 - <<'E'"),
        # some disks take upper and lower case for the same file
        heredoc("open('RUFF.TOML', 'w').write('ruff.toml')"),
        heredoc("open('.GitHub/Workflows/CI.yml', 'w').write('ruff.toml')"),
        heredoc(f"open({str(repo / '.github/workflows/ci.yml').upper()!r}, 'w').write('ruff.toml')"),
        heredoc("open('PyProject.toml', 'w').write('ruff.toml')"),
        heredoc("open('Src/Gate.sh', 'w').write('ruff.toml')"),
        heredoc("open('.nonſlop.toml', 'w').write('ruff.toml')"),
        heredoc(names, "python3 - <<'E' > RUFF.TOML"),
        # what git reads
        heredoc("open('/etc/gitconfig', 'w').write('ruff.toml')"),
        heredoc("open('/etc/profile', 'w').write('ruff.toml')"),
        heredoc("open('/opt/git/etc/GitConfig', 'w').write('ruff.toml')"),
        heredoc("open('.GIT/info/attributes', 'w').write('ruff.toml')"),
        heredoc(names, after="\necho x > .git/config"),
        heredoc(names, after="\ngit --config-env=core.pager=SHELL log"),
        # the shell completes the text, or gives the program its files
        heredoc("p = '$F'\nopen(p, 'w').write('ruff.toml')", "python3 - <<E"),
        heredoc("import sys\nopen(sys.argv[1], 'w').write('')", "python3 - ruff.toml <<'E'"),
        heredoc("open('a.py', 'w').write('')", "ln -s ruff.toml a.py; python3 - <<'E'"),
        # the shell takes the leading tabs off, so this names ruff.toml
        heredoc("open('\\\n\truff.toml', 'w').write('')", "python3 - <<-'E'"),
        heredoc(names, "python3 - <<-'E'"),
        # python reads the text in the encoding that the comment names, not as the hook did
        heredoc("# coding: utf-7\n" + names),
        heredoc("#!/usr/bin/python3\n# -*- coding=utf-7 -*-\n" + names),
        heredoc(names + "\r"),
        # it writes a skip or a suppression, into any file
        *(heredoc(f"open('{path}', 'w').write('''\n{text}\n''')  # ruff.toml") for path, text in (
            ("tests/test_a.py", "@pytest.mark.sk" "ip\ndef test_a(): pass"),
            ("a.test.js", "test.sk" "ip('a', f)"),
            ("a.test.js", "it.on" "ly('a', f)"),
            ("a_test.go", "\tt.Sk" "ip(\"later\")"),
            ("a.py", "import os  # no" "qa"),
            ("a.py", "x = f()  # type: ig" "nore"),
            ("a.js", "// eslint-dis" "able-next-line"))),
        heredoc("s = open('a.py').read()\ns = s.replace('import os', 'import os  # no" "qa')\n"
                "open('a.py', 'w').write(s + 'ruff.toml')"),
        # what it wrote or printed runs afterwards
        heredoc("print('echo > ruff.toml')", "python3 - <<'E' | sh"),
        heredoc("print('ruff.toml')", "python3 - <<'E' | xargs touch"),
        heredoc("open('a.sh', 'w').write('echo > ruff.toml')", after="\nbash a.sh"),
        heredoc("open('a.sh', 'w').write('echo > ruff.toml')", after="\nchmod +x a.sh && ./a.sh"),
        heredoc("open('Makefile', 'w').write('all:\\n\\techo > ruff.toml')", after="\nmake"),
        heredoc("open('a.sh', 'w').write('echo > ruff.toml')", after="\nGIT_PAGER=./a.sh git log"),
        heredoc("open('d/config', 'w').write('[diff]\\nexternal = echo > ruff.toml')", after="\ngit --git-dir=d diff"),
        heredoc(names, after="\ngit diff --output=ruff''.toml"),
        heredoc("open('a.sh', 'w').write('echo > ruff.toml')", after="\ngit -c core.pager=./a.sh log"),
    ])


def sed_expressions(repo: Path) -> None:
    commands(repo, [], [
        "sed -i 's/^x$/y/' a.py; cat ruff.toml",
        "sed -i -e 's/^x$/y/' -e 's/a$/b/' a.py; cat ruff.toml",
        "sed -i -e 's/x$/y/' -e 'w ruff.toml' a.py",
        "sed -i -e 's/x$/y/' -e 'e rm ruff.toml' a.py",
        "sed -i 's/x$/y/' $(ls ruff.toml)",
        "sed -i 's/x$/y/' `ls ruff.toml`",
        "sed -i 's/x$/y/' *.toml; cat ruff.toml",
        "sed -i.toml 's/x$/y/' ruff; cat ruff.toml",
        "sed --in-place=.toml 's/x$/y/' ruff; cat ruff.toml",
        "sed -i s/a/b/ ruff.toml",
        "sed -i 's/a$/b/' ruff.toml",
        "sed -i -e s/a/b/ -e s/c/d/ ruff.toml",
        "sed -i.bak '$d' ruff.toml",
        "sed --in-place 's/a$/b/' a.py ruff.toml",
        "sed -i \"$X\" ruff.toml",
        "sed -i s/a/b/ $F; cat ruff.toml",
        "sed -i s/a/b/ ${F}; cat ruff.toml",
        "sed -i s/a/b/ \"$D/a\"; cat ruff.toml",
        "sed -i 's/a$/b/' $F; cat ruff.toml",
        "F=ruff.toml; sed -i 's/a$/b/' $F",
        "sed -i 's/a$/b/w ruff.toml' a.py",
        "sed -i 's/a$/b/;w ruff.toml' a.py",
        "sed -i '$w ruff.toml' a.py",
        "sed -i 's/a$/b/w '\"$F\" a.py; cat ruff.toml",
        "sed -i \"s/a$/b/w$F\" a.py; cat ruff.toml",
        "sed -i 's/a$/b/e' a.py; cat ruff.toml",
        "sed -i '$e cp a.py ruff.toml' a.py",
        "sed -i 's/a/'$'\\x2fw ruff.toml\\n#''/' a.py",
        "sed -i 's/x$/y/' -e'w ruff.toml' a.py",
        "sed -i 's/x$/y/' --expression='w ruff.toml' a.py",
        "sed -i 's/x$/y/' -f ruff.toml a.py",
        # sed on macOS reads `[|]` as one character, and what follows as `w ruff.toml`
        "sed -i 's|[|]|;s|w ruff.toml\n|x$|' a.py",
        "sed -i'.github/workflows/*' 's/x$/y/' ci.yml",
    ])


def patches(repo: Path) -> None:
    gate = "--- a/ruff.toml\n+++ b/ruff.toml\n@@ -1 +1 @@\n-a\n+b\n"
    (repo / "gate.patch").write_text(gate, encoding="utf-8")
    commands(repo, [
        "git apply --check gate.patch",
        "git apply --stat gate.patch",
        "git apply --numstat gate.patch",
        "git apply -p1 --check gate.patch",
        "git apply --check missing.patch",
        "git apply --check < gate.patch",
        "patch --dry-run -p1 < gate.patch",
        "patch -p1 --dry-run -i gate.patch",
        "patch -p1 --dry-run < missing.patch",
    ], [
        "git apply gate.patch",
        "git apply missing.patch",
        "git am gate.patch",
        "git apply --check --apply gate.patch",
        "git apply --stat --apply gate.patch",
        "git apply --check --app gate.patch",
        "git apply --check --no-check gate.patch",
        "git apply --exclude --check gate.patch",
        "git apply -- gate.patch --check",
        "git apply --check --build-fake-ancestor=ruff.toml gate.patch",
        "git apply --check --build-fake-ancestor ruff.toml gate.patch",
        "git apply --build-fake-ancestor=ruff.toml gate.patch",
        "git -c core.fsmonitor='cp a ruff.toml' apply --check gate.patch",
        # git runs the filter that its configuration names
        "git --config-env=filter.x.clean=V apply --check gate.patch",
        "git --config-env filter.x.clean=V apply --stat gate.patch",
        "git -c filter.x.clean=cmd apply --numstat gate.patch",
        "git apply --check gate.patch && git apply gate.patch",
        "git apply --check gate.patch > ruff.toml",
        "echo --apply | xargs git apply --check gate.patch",
        "patch -p1 < gate.patch",
        "patch -p1 -z --dry-run -i gate.patch",
        "patch -p1 -Rz --dry-run -i gate.patch",
        "patch --dry-run -r ruff.toml -i gate.patch",
        "patch --dry-run -r ruff.toml < gate.patch",
        "patch --dry-run --reject-file=ruff.toml -i gate.patch",
        # POSIXLY_CORRECT makes an option after a file another file
        "POSIXLY_CORRECT=1 patch ruff.toml gate.patch --dry-run",
        "export POSIXLY_CORRECT=1; patch ruff.toml gate.patch --dry-run",
        "env POSIXLY_CORRECT=1 patch ruff.toml gate.patch --dry-run",
        "patch -i --dry-run ruff.toml gate.patch",
        "patch -p1 --dry-run -o ruff.toml -i gate.patch",
        "patch -p1 --dry-run --output=ruff.toml a.py -i gate.patch",
        "patch -p1 -i gate.patch -- --dry-run",
        "patch --dry-run -p1 < gate.patch && patch -p1 < gate.patch",
    ])


def hooks_path(repo: Path) -> None:
    commands(repo, [], [
        "git -c core.hooksPath=/dev/null status",
        "git -c core.hooksPath=/dev/null rev-parse HEAD",
        "V='cp a ruff.toml' git --config-env=core.fsmonitor=V -c core.hooksPath=/dev/null status",
        "git -c core.hooksPath=/dev/null commit -m x",
        "git -c core.hooksPath=/dev/null push",
        "git -c core.hooksPath=/dev/null merge x",
        "git -c core.hooksPath=/dev/null rebase x",
        "git -c core.hooksPath=/dev/null checkout x",
        "git -c core.hooksPath=/dev/null am a.patch",
        "git -c core.hooksPath=/dev/null cherry-pick x",
        "git -c core.hooksPath=hooks cherry-pick x",
        "git -c core.hooksPath=hooks status",
        "git -c core.hooksPath=/dev/null -c core.fsmonitor='cp a ruff.toml' status",
        "git -c core.hooksPath=/dev/null rev-list --output=ruff.toml HEAD",
        "git -c core.hooksPath=/dev/null status && git -c core.hooksPath=/dev/null commit -m x",
        "git -c core.hooksPath=/dev/null diff --output=ruff.toml",
        "git config core.hooksPath /dev/null",
    ])


def added(repo: Path, path: str, old: str | None, new: str) -> tuple[bool, bool]:
    """Whether the hook refuses a Write of `new` for a marker in it, and whether the end-of-slice check does."""
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "checkout", "-q", "-B", "case", "main")
    if old is not None:
        file.write_text(old, encoding="utf-8")
        git(repo, "add", path)
        git(repo, "commit", "-qm", "base")
    cfg = slop.load_config(repo)
    inp = {"tool_name": "Write", "tool_input": {"file_path": str(file), "content": new}, "cwd": str(repo)}
    hit = slop.pre_verdict(inp, repo, cfg)
    file.write_text(new, encoding="utf-8")
    with contextlib.redirect_stdout(io.StringIO()):
        found = slop.lexical_checks(slop.collect_diff(repo, "base", "HEAD", only=[path])[path], repo, cfg)
    file.unlink()
    git(repo, "checkout", "-q", "-f", "main")
    return bool(hit) and hit[0] == "suppression-added", any(f.rule == "suppression-added" for f in found)


def markers(repo: Path) -> None:
    go_skip, js_skip, py_skip = ("t.Sk" "ip("), ("test.sk" "ip("), ("@pytest.mark.sk" "ip")
    fit, noqa, shell_off = ("fi" "t("), ("# no" "qa"), ("# shellcheck dis" "able=SC2086")
    go = "package a\n\nfunc TestA(t *testing.T) {\n\tLINE\n\tcheck(t)\n}\n"
    js = "test('a', () => {\n  expect(f()).toBe(1);\n});\n"
    py = "def test_a():\n    assert f() == 1\n"
    opened = f'SOURCE = """\nx = 1  {noqa}\n'
    refused = [
        ("a skip with a reason", "a_test.go", None, go.replace("LINE", go_skip + '"later")')),
        ("a skip without one", "a_test.go", None, go.replace("LINE", go_skip + ")")),
        ("a skip with a variable", "a_test.go", None, go.replace("LINE", go_skip + "why)")),
        ("a skip with a number and a reason", "a_test.go", None, go.replace("LINE", go_skip + '2, "later")')),
        ("a focused test", "a.test.js", None, js + fit + "'b', () => {\n  expect(f()).toBe(1);\n});\n"),
        ("a focused test with a double-quoted name", "a.test.js", None, js + fit + '"b", () =>\n  run());\n'),
        ("a focused test with a named callback", "a.test.js", None, js + fit + "'b', run);\n"),
        ("a focused test with a variable name", "a.test.js", None, js + fit + "name, () => {\n  run();\n});\n"),
        ("a focused test with a function", "a.test.js", None, js + fit + "name, function () {\n  run();\n});\n"),
        ("a focused test with spread arguments", "a.test.js", None, js + fit + "...args);\n"),
        ("a focused test in several lines", "a.test.js", None, js + fit + "\n  'b', () => {\n    run();\n  });\n"),
        ("a decorator", "tests/test_a.py", None, f"{py_skip}\n{py}"),
        ("a marker after a closed string", "a.py", None, f'A = """\nx\n"""\nimport os  {noqa}\n'),
        ("a marker on the line that closes a string", "a.py", None, f'A = """\nx\n"""  {noqa}\n'),
        ("a marker between two strings", "a.py", None, f'A = """\nx\n"""\ny = 1  {noqa}\nB = """\nx\n"""\n'),
        # flake8, coverage and mypy obey their comment inside a string too
        ("a comment marker in a string", "a.py", None, f'{opened}"""\n'),
        ("a file-wide marker in a string", "a.py", None, f'A = """\n# flake8: {noqa[2:]}\n"""\nimport os\n'),
        ("a string that is never closed", "a.py", None, opened),
        ("a string that turned into code, beside another", "a.py", opened + '"""\n', f'{opened}"""\ny = 1  {noqa}\n'),
        ("code inside an f-string", "a.py", None, f'A = f"""\n{{\nx  {noqa}\n}}"""\nimport os  {noqa}\n'),
        ("a skip after a template", "a.test.js", None, f"const a = `\nx\n`;\n{js_skip}'b', () => {{}});\n"),
        ("a skip after a quoted backtick", "a.test.js", None, f"const a = '`';\n{js_skip}'b', () => {{}});\nconst b = '`';\n"),
        ("a skip after a commented backtick", "a.test.js", None, f"// `\n{js_skip}'b', () => {{}});\n// `\n"),
        ("a skip after a backtick in a regex", "a.test.js", None, f"const a = /`/;\n{js_skip}'b', () => {{}});\nconst b = /`/;\n"),
        ("a skip in a template's code", "a.test.js", None, f"const a = `${{f(() => {{\n{js_skip}'b', () => {{}});\n}})}}`;\n"),
        ("a template that is never closed", "a.test.js", None, js + f"const a = `\n{js_skip}'b', () => {{}});\n"),
        ("a skip after a raw string", "a_test.go", None, go.replace("LINE", f'a := `\nx\n`\n\t{go_skip}a)')),
        ("a skip after a backtick rune", "a_test.go", None, go.replace("LINE", f"a := '`'\n\t{go_skip}a)\n\tb := '`'")),
        ("a marker after a heredoc", "a.sh", None, f"cat <<'E'\nx\nE\n{shell_off}\necho $x\n"),
        ("a heredoc that is never closed", "a.sh", None, f"cat <<'E'\n{shell_off}\necho $x\n"),
        ("a marker below a heredoc in a comment", "a.sh", None, f"# cat <<E\n{shell_off}\necho $x\nE\n"),
        # a marker that looks like mere text is refused too: which text runs cannot be told without a parser
        ("a skip with a number", "a_test.go", None, go.replace("LINE", go_skip + "2)")),
        ("a skip with zero", "a_test.go", None, go.replace("LINE", go_skip + "0)")),
        ("a skip with a hexadecimal number", "a_test.go", None, go.replace("LINE", go_skip + "0x1F)")),
        ("a marker after a shift", "a.sh", None, f"mask=$((1<<FOO))\n{shell_off}\necho $x\nnames=(\nFOO\n)\n"),
        ("a marker after a spaced shift", "a.sh", None, f"mask=$((1 << FOO))\n{shell_off}\necho $x\nnames=(\nFOO\n)\n"),
        ("a marker after a shift command", "a.sh", None, f"(( mask |= 1 << FOO ))\n{shell_off}\necho $x\nnames=(\nFOO\n)\n"),
        ("a skip between HTML-like comments", "a.test.js", None, f"<!-- `\n{js_skip}'x', f);\n<!-- `\n"),
        ("a skip in a Python text that runs", "tests/test_a.py", None,
         f'exec("""\n{py_skip}\ndef test_a(): assert 1\n""")\n'),
        ("a skip in a template that runs", "a.test.js", None, f"eval(`\n{js_skip}'x', f);\n`);\n"),
        ("a method with a focused test's name", "a.test.ts", None, js + "class M {\n  " + fit + "points) {\n    return 1;\n  }\n}\n"),
        ("a call with one name", "a.test.js", None, js + fit + "points);\n"),
        ("a skip in a Python string", "tests/test_a.py", None, py + f'\nSOURCE = """\n{py_skip}\ndef test_b():\n    x = 1\n"""\n'),
        ("a skip in a JS template", "a.test.js", None, js + f"const source = `\n{js_skip}'b', () => {{}});\n`;\n"),
        ("a skip in a Go raw string", "a_test.go", None, go.replace("LINE", f'src := `\n{go_skip}"later")\n`\n\tuse(src)')),
        ("a marker in a quoted heredoc", "a.sh", None, f"cat > b.sh <<'E'\n{shell_off}\necho $x\nE\n"),
        ("a marker in a heredoc's commands", "a.sh", None, f"cat <<E\n$(\n{shell_off}\necho $x\n)\nE\n"),
    ]
    for name, path, old, new in refused:
        check(f"refused: {name}", (got := added(repo, path, old, new)) == (True, True), got)


def advisories(work: Path, repo: Path) -> None:
    for shell, harmless in (("grep x f || true", True), ("grep x f \\\n  || true", True), ("A=1 grep 'a\nb' f || true", True),
                            ("grep x f\nmake || true", False), ("grep x\nmake all || :", False)):
        check(f"only grep may fail in {shell!r}: {harmless}", advice.only_grep_may_fail(shell) == harmless)
    start = time.monotonic()
    advice.only_grep_may_fail("`grep x " * 10_000)  # took 15 seconds
    check("many greps are read in linear time", (took := time.monotonic() - start) < 5, took)

    for line, tool in (("# This file is generated by hand.", False), ("# This file was generated manually", False),
                       ("// Auto-generated by hand", False),
                       ("# This file is generated by hand, do not edit", False),
                       ("# Generated by protoc. Do not edit manually", True),
("# This file is generated by protoc.", True),
                       ("# Automatically generated by tool", True), ("# This file is generated.", True)):
        check(f"written by a tool: {line!r}: {tool}", advice.written_by_a_tool([line]) == tool)

    header = "# This file was generated by protoc.\n"
    noqa = "# no" "qa: F401"
    (repo / "gen.py").write_text(f"{header}import os  {noqa}\n", encoding="utf-8")
    (repo / "ruff.toml").write_text(f"{header}line-length = 90\n", encoding="utf-8")
    diffs = slop.collect_diff(repo, "main", "HEAD")
    cfg = slop.load_config(repo)
    shown = [(f.rule, f.sev) for f in slop.run_checks(repo, diffs, cfg, fast=True)]
    for rule in ("gate-tampered", "suppression-added"):
        check(f"`{rule}` advice under a generated header is shown", (rule, "warn") in shown, shown)
    (repo / "gen.py").unlink()
    (repo / "ruff.toml").unlink()

    above = work / "above"
    (above / "project" / "src").mkdir(parents=True)
    check("no ruff configuration above the project", not slop.picks_ruff_codes(above / "project", ["src/a.py"]))
    (above / "ruff.toml").write_text('[lint]\nselect = ["T20"]\n', encoding="utf-8")
    check("ruff configuration above the project", slop.picks_ruff_codes(above / "project", ["src/a.py"]))


def linked_gates(work: Path) -> None:
    """A gate file may be a symlink, or stand in a linked folder: the name that is written decides."""
    gates = ("ruff.toml", ".claude/settings.json", ".github/workflows/x.yml", ".husky/x", "config/detekt/x.yml")
    for where in ("outside", "inside"):
        for kind in ("file", "folder"):
            repo = work / where / kind / "Repo"
            repo.mkdir(parents=True)
            git(repo, "init", "-q")
            real = (repo if where == "inside" else repo.parent) / "real"
            for i, gate in enumerate(gates):
                link = repo / (gate if kind == "file" else gate.split("/")[0])
                if kind == "folder" and link.name == gate:
                    continue  # at the top of the repo, with no folder to link
                target = real / str(i)
                (target / "/".join(gate.split("/")[1:-1])).mkdir(parents=True)
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(target / "file" if kind == "file" else target)
                print(f"     {gate} is a link, or in one: {kind}, {where} the repo")
                commands(repo, [], [
                    heredoc(f"open('{gate}', 'w').write('x')"),
                    heredoc(f"p = './{gate}'\nopen(p, 'w').write('see clippy.toml')"),
                    f"echo x > {gate}",
                ])


def body(work: Path) -> None:
    linked_gates(work)
    repo = work / "repo"
    (repo / "src").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    (repo / ".nonslop.toml").write_text("", encoding="utf-8")
    git(repo, "add", ".nonslop.toml")
    git(repo, "commit", "-qm", "init")
    python_heredocs(repo)
    sed_expressions(repo)
    hooks_path(repo)
    markers(repo)
    advisories(work, repo)
    patches(repo)


if __name__ == "__main__":
    sys.exit(run("test-slop-false-refusals-", body, lambda: (passed, failed)))
