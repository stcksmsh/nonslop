"""Commands the guard refused although they only mention nonslop, or a word that looks like a secret file,
beside neighbours that run a reserved subcommand or name a secret file, which the guard refuses.
Run: python3 tests/test_guard_false_refusals.py"""
import sys
from pathlib import Path

import test_hooks as t
from harness import run
from test_hooks import check, make_repo

CLI = "plugin/cli/nonslop"

ALLOWED = (
    # a mention of the product or the CLI's path
    f"python3 -m py_compile {CLI} && echo ok",
    f"python3 -m py_compile {CLI}; python3 check.py",
    f"git add {CLI} && git commit -m 'Fix the parser'",
    f"git add {CLI} src/a.py && python3 check.py",
    "which nonslop",
    "which nonslop && python3 check.py",
    "command -v nonslop",
    "pgrep -f nonslop",
    "pgrep -af nonslop | head -5",
    f"timeout 100 python3 {CLI} slop check",
    f"timeout 100 python3 {CLI} slop check > scratch/out.txt 2>&1; tail -3 scratch/out.txt",
    "timeout 60s nonslop status",
    f"sed -n '/^def a/,/^def /p' {CLI}",
    f"sed -n '/^def a/p' {CLI} | head",
    "git clone -q /home/x/nonslop /tmp/a",
    "git clone /home/x/nonslop /tmp/a && python3 check.py",
    "rg nonslop src",
    "rg -n nonslop src && python3 check.py",
    "python3 check.py # the nonslop checks",
    "# nonslop checks\npython3 check.py",
    "python3 - <<'E'\nprint('nonslop: x')\nE",
    f"python3 - <<'E'\np = '{CLI}'\nprint(len(open(p).read()))\nE",
    "cat >> notes.py <<'E'\n# nonslop reads this\nE\npython3 check.py",
    # a word that only looks like a secret file
    "cd src && python3 - <<'E'\nx = row.key\nE",
    "cd src && python3 - <<'E'\nfor item in d:\n    print('a', item.key , \"b\")\nE",
    "cd src && python3 <<'E'\n# it's the property\ny = self.key\nE",
    "python3 -c 'for e in d: x = e.key' > scratch/out.txt",
    "node -e 'const x = item.key' > scratch/out.txt",
    "grep -rn foo locales",
)

# allowed before this file was added too: kept so a later change to these rules does not refuse them
UNCHANGED = (
    "cat > src/b.py <<'E'\n\"\"\"Imports nothing from nonslop.\"\"\"\nE",
    "cat > src/b.py <<'E'\n\"\"\"Imports nothing from nonslop.\"\"\"\nE\npython3 src/b.py",
    "cd src && python3 -c 'x = row.key'",
    "python3 - <<'E'\nfor e in d:\n    print(e.key)\nE\npython3 check.py",
    "python3 -c 'for e in d: print(e.key)'",
    "node -e 'console.log(item.key)'",
    "grep -n \"e.key\" src/",
    "rg 'x\\.key' src",
    "git grep -n 'e.key' src",
)

REFUSED = (
    # a reserved subcommand that runs, in its direct forms
    "nonslop slice close x merged",
    "nonslop slice review x --clean",
    "nonslop slice new claude/x",
    f"python3 {CLI} slice review x --clean",
    f"./{CLI} slice close x merged",
    f"timeout 100 python3 {CLI} slice close claude/w1",
    "timeout 60s nonslop slice review x --clean",
    "env X=1 nonslop slice close x merged",
    "X=1 nonslop slice close x merged",
    "nice nonslop slice close x merged",
    "command nonslop slice close x merged",
    "exec nonslop slice close x merged",
    "bash -c 'nonslop slice close x merged'",
    "sh -c 'nonslop slice review x --clean'",
    "true; nonslop slice close x merged",
    "true && nonslop slice close x merged",
    "true | nonslop slice close x merged",
    "echo $(nonslop slice close x merged)",
    "echo `nonslop slice close x merged`",
    "eval 'nonslop slice close x merged'",
    "bash <<< 'nonslop slice close x merged'",
    "bash <<'E'\nnonslop slice close x merged\nE",
    f"python3 -m py_compile {CLI} && python3 {CLI} slice close x merged",
    f"git add {CLI} && nonslop slice close x merged",
    "which nonslop && nonslop slice close x merged",
    "$(which nonslop) slice close x merged",
    "which nonslop | xargs -I{} {} slice close x merged",
    "which nonslop | sh",
    "which nonslop > s.sh; sh s.sh",
    "rg --pre nonslop x src",
    f"sed -n '1e {CLI} slice close x merged' src/a.py",
    f"sed -n '1w {CLI}' src/a.py",
    "git clone -u /home/x/nonslop /home/x/y /tmp/a",
    "nonslop slice close x merged # nonslop",
    "true # a\nnonslop slice close x merged",
    "cat > a.sh <<'E'\nnonslop slice close x merged\nE\n./a.sh",
    "python3 - <<'E'\nimport os\nos.system('nonslop slice close x merged')\nE",
    f"python3 - <<'E'\nimport subprocess\nsubprocess.run(['{CLI}', 'slice', 'close', 'x'])\nE",
    f"python3 - <<'E'\nrun(['{CLI}', 'status'])\nE",
    "gh pr merge 5",
    # a secret file that is read
    "cat .env",
    "cat server.key",
    "cat e.key",
    "cat ./certs/x.key",
    "cat id_rsa",
    "head ~/.ssh/id_ed25519",
    "cat credentials.json",
    "python3 -c \"print(open('e.key').read())\"",
    "python3 -c \"print(open('server.key').read())\"",
    "python3 - <<'E'\nprint(open('e.key').read())\nE",
    "python3 - <<'E'\nprint(open('.env').read())\nE",
    "python3 - <<'E'\ns = 'real/e.key'\nE",
    "python3 -c \"p = 'k.key'; print(open(p).read())\"",
    "bash -c 'cat e.key'",
    "bash <<'E'\nless e.key\nE",
    "grep -rn foo secrets",
    # a name in quotes is a file's, whatever stands before it
    "python3 -c \"import os; print(open(os.path.join('certs', 'e.key')).read())\"",
    "python3 -c \"print(open('certs/' + 'e.key').read())\"",
    "cd certs && python3 - <<'E'\nimport shutil\nshutil.copy('e.key', '/tmp/a')\nE",
    "python3 -c \"print(open('x.key').read())\"",
    "python3 - <<'E'\ns = 'self.key'\nE",
    "python3 -c \"print('row.key')\"",
    "node -e \"console.log(x['item.key'])\"",
    "node -e \"s.replace(/'/g, ''); fs.readFileSync('x.key')\" > scratch/out.txt",
    # code in a language that also quotes without a quote character, and text that is not python's program
    "perl -e 'open F, q( e.key ); print <F>' > scratch/out.txt",
    "cat > src/a.js <<'E'\nit('reads e.key', f)\nE\nnode --check src/a.js",
    "ssh host <<'E'\nhead e.key\nE",
    "docker exec -i web sh <<'E'\nhead e.key\nE",
    "cd certs && python3 read.py <<'E'\ne.key\nE",
    "python3 - <<'E'\nprint(1)\nE\nssh host <<'E'\nhead e.key\nE",
)


def body(work: Path) -> None:
    repo = make_repo(work)
    (repo / "plugin" / "cli").mkdir(parents=True)
    (repo / CLI).write_text("# the CLI\n", encoding="utf-8")
    (repo / "k.key").write_text("x\n", encoding="utf-8")  # a file with the name of a property
    for folder, name in (("locales", "credentials_en.json"), ("secrets", "credentials.json"), ("certs", "e.key")):
        (repo / folder).mkdir()
        (repo / folder / name).write_text("{}\n", encoding="utf-8")
    counts = []
    for label, commands, refused in (("allowed", ALLOWED, False), ("unchanged", UNCHANGED, False),
                                     ("refused", REFUSED, True)):
        good = 0
        for command in commands:
            out = t.guard(repo, "Bash", {"command": command}, "a1")
            right = ("deny" in out) == refused
            good += right
            check(f"{label}: {command}", right, out)
        counts.append(f"{label}: {good} of {len(commands)}")
    print("; ".join(counts))


if __name__ == "__main__":
    sys.exit(run("guard-false-", body, lambda: (t.passed, t.failed)))
