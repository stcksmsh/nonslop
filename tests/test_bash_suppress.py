#!/usr/bin/env python3
"""Bash commands that write a lint suppression or a test skip into a file, judged as the Write tool is.

Expected on origin/main before this rule: both groups are allowed there, since it read no text a command writes.
"""
import importlib
import sys
import time
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "tools" / "slopstop"))
slop = importlib.import_module("slop")

# In parts, since the hooks and the slop checks read this file too.
NOQA = "# no" "qa"
IGNORE = "# type: ig" "nore"
SKIP = "@pytest.mark.sk" "ip"
XFAIL = "@pytest.mark.xf" "ail"
TS = "// @ts-ig" "nore"
ESLINT = "// eslint-dis" "able-next-line"
ONLY = "it.on" "ly("
JS_SKIP = "it.sk" "ip("
GO_LINT = "//nol" "int"
GO_SKIP = "t.Sk" "ip()"

FILES = {
    "a.py": "import os\nx = 1\n",
    "src/a.py": "y = 2\n",
    "kept.py": f"import os  {NOQA}\nx = 1\n",
    "tests/test_a.py": "def test_a():\n    assert f() == 1\n",
    "src/a.ts": "const x = 1;\n",
    "src/a.test.js": "it('a', () => {\n  expect(f()).toBe(1);\n});\n",
    "a.go": "package a\n\nvar x = 1\n",
    "a_test.go": "package a\n\nfunc TestA(t *testing.T) {\n\tf()\n}\n",
    "notes.md": "# Notes\n",
}
PLAIN = ["python3 - <<'EOF'\n{}\nEOF", "python3 <<'EOF'\n{}\nEOF", "python - <<'EOF'\n{}\nEOF", "python <<'EOF'\n{}\nEOF"]

passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {name}  ({detail})")


def python(body: str, shape: int = 0) -> str:
    return PLAIN[shape].format(body)


def refused_commands() -> list[str]:
    return [
        # echo and printf
        f"echo 'import os  {NOQA}' > a.py",
        f"echo 'import os  {NOQA}' >> a.py",
        f"echo \"import os  {NOQA}\" >> new.py",
        f"echo '{NOQA}' >>a.py",
        f"echo \"$text {NOQA}\" >> a.py",
        f"echo '{SKIP}' >> tests/test_a.py",
        f"echo -e 'x = 1\\n{SKIP}\\ndef test_b(): pass' > tests/test_b.py",
        f"echo -e \"x = 1\\n{XFAIL}\\ndef test_b(): pass\" > tests/test_b.py",
        f"echo '{TS}' >> src/a.ts",
        f"echo \"{ONLY}'b', () => {{}});\" >> src/a.test.js",
        f"echo '{GO_LINT}:errcheck' >> a.go",
        f"echo 'func TestB(t *testing.T) {{ {GO_SKIP} }}' >> a_test.go",
        f"printf '%s\\n' '{NOQA}' >> a.py",
        f"printf '%s  %s\\n' 'import re' '{NOQA}' >> a.py",
        f"printf 'import re  {NOQA}\\n' > b.py",
        f"printf '%s\\n' 'import pytest' '{SKIP}' 'def test_b(): pass' > tests/test_b.py",
        f"printf '{ESLINT}\\nfoo();\\n' >> src/a.ts",
        f"printf \"{JS_SKIP}'b', () => {{}});\\n\" >> src/a.test.js",
        # tee
        f"echo 'import re  {NOQA}' | tee b.py",
        f"echo '{SKIP}' | tee -a tests/test_a.py",
        f"printf '%s\\n' '{TS}' | tee --append src/a.ts > /dev/null",
        f"tee a.go <<'EOF'\npackage a\n\nvar x = 1 {GO_LINT}\nEOF",
        f"tee -a src/a.test.js <<'EOF'\n{ONLY}'b', () => {{}});\nEOF",
        # cat with a heredoc
        f"cat <<'EOF' > b.py\nimport re  {NOQA}\nEOF",
        f"cat > b.py <<EOF\nimport re  {IGNORE}\nEOF",
        f"cat >> tests/test_a.py <<'EOF'\n\n{SKIP}\ndef test_b():\n    assert 0\nEOF",
        f"cat <<'EOF' >> src/a.ts\n{ESLINT}\nfoo();\nEOF",
        f"cat > src/b.test.js <<'EOF'\n{JS_SKIP}'b', () => {{}});\nEOF",
        f"cat > b_test.go <<'EOF'\npackage a\n\nfunc TestB(t *testing.T) {{\n\t{GO_SKIP}\n}}\nEOF",
        # sed and perl
        f"sed -i 's/import os/import os  {NOQA}/' a.py",
        f"sed -i.bak 's/$/  {IGNORE}/' a.py",
        f"sed --in-place '1s/$/  {NOQA}/' a.py",
        f"sed -i -e 's/x/y/' -e '1s|$|  {NOQA}|' a.py",
        f"sed -i -E 's/^(import os)$/\\1  {NOQA}/' a.py",
        f"sed -i '1i {SKIP}' tests/test_a.py",
        f"sed -i '/def test_a/i {SKIP}' tests/test_a.py",
        f"sed -i '/^def test_a/i\\{SKIP}' tests/test_a.py",
        f"sed -i 's/^def test_a/{SKIP}\\ndef test_a/' tests/test_a.py",
        f"sed -i '1i {TS}' src/a.ts",
        f"sed -i \"s/it(/{ONLY}/\" src/a.test.js",
        f"sed -i 's/it(/{JS_SKIP}/' src/a.test.js",
        f"sed -i 's|var x = 1|var x = 1 {GO_LINT}|' a.go",
        f"sed -i 's/f()/{GO_SKIP}/' a_test.go",
        f"perl -pi -e 's/import os/import os  {NOQA}/' a.py",
        f"perl -pi -e 's|$|  {GO_LINT}|' a.go",
        f"perl -i -pe 's/it\\(/{ONLY}/' src/a.test.js",
        # python heredocs
        python(f"s = open('a.py').read()\nopen('a.py', 'w').write(s.replace('import os', 'import os  {NOQA}'))"),
        python(f"p = 'tests/test_a.py'\ns = open(p).read()\ns = s.replace('def test_a', '{SKIP}\\ndef test_a')\nopen(p, 'w').write(s)", 1),
        python(f"p = 'src/a.test.js'\ns = open(p).read()\ns = s.replace(\"it(\", \"{ONLY}\")\nopen(p, 'w').write(s)", 2),
        python(f"with open('a.go', 'a') as f:\n    f.write('var y = 1 {GO_LINT}\\n')", 3),
        python(f"with open('src/b.ts', 'w') as f:\n    f.write('{TS}\\nfoo();\\n')"),
        python(f"import re\ns = open('a_test.go').read()\ns = re.sub(r'f\\(\\)', '{GO_SKIP}', s)\nopen('a_test.go', 'w').write(s)"),
        python(f"old = 'import os'\nnew = 'import os  {NOQA}'\ns = open('a.py').read()\nopen('a.py', 'w').write(s.replace(old, new))"),
        # in a chain, after `cd`
        f"cd src && echo '{NOQA}' >> a.py",
        f"ls; echo '{NOQA}' >> a.py; ls",
        f"git status && sed -i '1s/$/  {NOQA}/' a.py && git diff",
    ]


def allowed_commands() -> list[str]:
    word = NOQA[2:]
    return [
        # searched, read, or printed to the terminal
        f"grep -rn \"{word}\" .",
        f"rg '{SKIP[1:]}'",
        f"git log -S {word}",
        f"git diff | grep {word}",
        f"grep -rn '{NOQA}' src > /tmp/found.txt",
        f"echo \"found {NOQA}\"",
        f"echo 'found {NOQA}' | tee /tmp/found.txt",
        f"printf '%s\\n' '{SKIP}'",
        f"cat <<'EOF'\nimport os  {NOQA}\nEOF",
        f"sed -n '/{word}/p' a.py",
        f"sed 's/$/  {NOQA}/' a.py",
        f"git commit -m 'Drop the {NOQA} from a.py'",
        f"git commit -F - <<'EOF'\nDrop the {NOQA} from a.py\nEOF",
        python(f"s = open('kept.py').read()\nprint('{NOQA}' in s)"),
        python(f"s = open('kept.py').read()\nif '{NOQA}' in s:\n    open('kept.py', 'w').write(s.replace('x = 1', 'x = 2'))"),
        python(f"open('a.py', 'w').write('x = 3\\n')\nprint('no {NOQA} left')"),
        # taken out, or moved along
        f"sed -i '/{NOQA}/d' kept.py",
        f"sed -i 's/  {NOQA}//' kept.py",
        f"sed -i 's/import os  {NOQA}/import re  {NOQA}/' kept.py",
        f"sed -i '/{NOQA}/s/os/re/' kept.py",
        f"perl -pi -e 's/  {NOQA}//' kept.py",
        python(f"s = open('kept.py').read()\nopen('kept.py', 'w').write(s.replace('  {NOQA}', ''))"),
        python(f"import re\ns = open('kept.py').read()\nopen('kept.py', 'w').write(re.sub(r'\\s*{NOQA}', '', s))"),
        f"cat > kept.py <<'EOF'\nimport os  {NOQA}\nx = 2\nEOF",
        # another kind of file
        f"echo 'Write `{NOQA}` never.' >> notes.md",
        f"echo '{NOQA}' > /tmp/x.txt",
        f"cat > docs.md <<'EOF'\n```python\nimport os  {NOQA}\n```\nEOF",
        f"sed -i '1a Do not use {SKIP}' notes.md",
        python(f"open('notes.md', 'a').write('{NOQA}\\n')"),
        # permitted by `[slop].allow_suppress`
        f"echo 'import re  {NOQA}: E402' >> a.py",
        f"sed -i '1s/$/  {NOQA}: E402/' a.py",
        f"printf 'import re  {NOQA}: E402\\n' > b.py",
        python(f"open('b.py', 'w').write('import re  {NOQA}: E402\\n')"),
        # not readable in the command, or not parsable
        f"echo '{NOQA}' >> \"$f\"",
        f"text='{NOQA}'; echo \"$text\" >> a.py",
        f"echo '{NOQA} >> a.py",
        f"echo '{NOQA}' >> {'a' * 5000}.py",
        "sed -i 's/x = 1/x = 2/' a.py",
        "echo 'x = 2' >> a.py",
        "printf",
        "printf '%d%%\\n' > b.py",
        "sed -i",
        "tee",
    ]


def body(repo: Path) -> None:
    for name, text in FILES.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    (repo / ".nonslop.toml").write_text(f'[slop]\nallow_suppress = ["{NOQA[2:]}: E402"]\n', encoding="utf-8")
    cfg = slop.load_config(repo)
    refused, allowed = refused_commands(), allowed_commands()
    for command in refused:
        hit = slop.bash_verdict(command, repo, cfg, repo, True)
        check(f"refused: {command}", bool(hit) and hit[0] == "suppression-added", hit)
    for command in allowed:
        hit = slop.bash_verdict(command, repo, cfg, repo, True)
        check(f"allowed: {command}", hit is None, hit)
    print(f"refused: {len(refused)} commands, allowed: {len(allowed)} commands")
    began = time.process_time()
    for program in ("1" * 20000, " " * 20000, "/" * 20000, "s/" + "\\" * 20001, "i" + "\\" * 20000):
        slop.bash_verdict(f"sed -i '{program}' a.py", repo, cfg, repo, True)
    check("a long sed program is read in time", time.process_time() - began < 5)
    for line in ("echo 'a\\n{}' >> a.py", "sed -i 's/a/{}/' a.py", "printf '%s' {} | tee -a a.py"):
        began = time.process_time()
        hit = slop.bash_verdict("\n".join(line.format(i) for i in range(3000)), repo, cfg, repo, True)
        spent = time.process_time() - began
        check(f"3000 lines of `{line}` are read in under 8 s", not hit and spent < 8, f"{spent:.1f} s {hit}")
        print(f"     3000 lines of `{line}`: {spent:.1f} s")
    check("at least 30 refused and 25 allowed commands", len(refused) >= 30 and len(allowed) >= 25)


if __name__ == "__main__":
    sys.exit(run("test-bash-suppress-", body, lambda: (passed, failed)))
