"""The known claims of the task, one small input each, against a second worktree of the clone."""
import os
import shutil
import sys
from pathlib import Path

import replay

W = replay.WORK.parent / 'w2'
GUARD = {'guard': replay.HOOKS['guard']}


def bash(label, command, cwd=W, sub=True):
    show(label, command, replay.ask('Bash', {'command': command}, str(cwd), sub))


def write(label, path, text, sub=True):
    show(label, path + ' <- ' + text, replay.ask('Write', {'file_path': str(W / path), 'content': text}, str(W), sub))


def show(label, what, said):
    verdict = 'REFUSED' if said else 'allowed'
    print(f"{verdict} | {label} | {what[:150]!r}")
    for name, text in said.items():
        print(f"      {name}: {text[:230]!r}")


def main():
    (W / 'pub').mkdir(exist_ok=True)
    shutil.copy('/etc/ssl/certs/ca-certificates.crt', W / 'pub/ca.pem')
    (W / 'scratch').mkdir(exist_ok=True)
    for name in ('out.txt', 'data.json'):
        (W / 'scratch' / name).write_text('{}\n')
    link(False)
    print('== suppression words')
    write('py model.fit call', 'src/train.py', 'def run(model, x, y):\n    model.fit(x, y)\n')
    write('py def fit', 'src/est.py', 'class Est:\n    def fit(self, x):\n        return x\n')
    write('py model.fit in a test', 'tests/test_train.py', 'def test_a():\n    model.fit(1, 2)\n    assert model.ok\n')
    write('py def fit in a test', 'tests/test_est.py', 'class Est:\n    def fit(self, x):\n        return x\n')
    write('js model.fit call', 'src/train.js', 'export function run(model, x) {\n  model.fit(x);\n}\n')
    write('js model.fit in a test', 'tests/train.test.js', 'test("a", () => {\n  model.fit(x);\n  expect(1).toBe(1);\n});\n')
    write('js fitAddon.fit', 'src/term.ts', 'const fitAddon = new FitAddon();\nfitAddon.fit();\n')
    write('js fit( definition', 'src/term2.ts', 'export function fit(a: number) {\n  return a;\n}\n')
    write('NEAR js fit( focus', 'tests/b.test.js', 'fit("only this", () => {\n  expect(1).toBe(1);\n});\n')
    write('go t.Skip(2) token stream', 'src/lex.go', 'package lex\n\nfunc f(t *Tok) {\n\tt.Skip(2)\n}\n')
    write('go t.Skip(2) in a test', 'src/lex_test.go', 'package lex\n\nfunc f(t *Tok) {\n\tt.Skip(2)\n}\n')
    write('go lexer.Skip(2)', 'src/lex2.go', 'package lex\n\nfunc f(lexer *Tok) {\n\tlexer.Skip(2)\n}\n')
    write('NEAR go t.Skip', 'src/a_test.go', 'package a\n\nfunc TestA(t *testing.T) {\n\tt.Skip("later")\n}\n')
    write('rust iter skip', 'src/a.rs', 'fn f() {\n    let a = v.iter().skip(2);\n}\n')
    write('py NOLINT_PATHS', 'src/conf.py', 'NOLINT_PATHS = ["a"]\n')
    write('cc NOLINT_PATHS', 'src/conf.cc', 'const char *NOLINT_PATHS[] = {"a"};\n')
    write('go NOLINT_PATHS', 'src/conf.go', 'package a\n\nvar NOLINT_PATHS = []string{"a"}\n')
    write('py string "# noqa"', 'src/words.py', 'MARK = "# noqa"\n')
    write('py string "# type: ignore"', 'src/words2.py', 'HELP = "write # type: ignore to hide it"\n')
    write('py string pytest.mark.skip', 'src/words3.py', 'HELP = "use @pytest.mark.skip to leave a test out"\n')
    write('py string skip in a test', 'tests/test_words.py', 'def test_a():\n    assert find("@pytest.mark.skip") == 1\n')
    write('py docstring skip', 'src/words4.py', '"""Finds @pytest.mark.skip and # noqa."""\nA = 1\n')
    write('py triple string noqa line', 'tests/test_w5.py', 'CODE = """\nimport os  # noqa\n"""\n\ndef test_a():\n    assert CODE\n')
    write('js string eslint-disable', 'src/w.js', 'const mark = "eslint-disable-next-line";\n')
    write('js string it.skip', 'src/w2.js', 'const mark = "it.skip(";\n')
    write('NEAR py noqa', 'src/words6.py', 'import os  # noqa\n')
    write('subprocess start_new_session noqa word', 'tests/test_s.py',
          'import subprocess\nmine = subprocess.Popen(["sleep", "1"], start_new_session=True)  # noqa: S603\n')

    print('== naming a gate file')
    for c in ('cat .nonslop.toml', 'grep -n run .nonslop.toml', 'sed -n 1,20p .github/workflows/ci.yml',
              'head -5 plugin/hooks/hooks.json', 'python3 -c "import tomllib; print(tomllib.load(open(\'.nonslop.toml\',\'rb\')))"',
              'python3 -m json.tool plugin/hooks/hooks.json', 'jq .hooks plugin/hooks/hooks.json',
              'python3 tools/show.py .nonslop.toml', 'diff .nonslop.toml plugin/templates/nonslop.toml',
              'cat .nonslop.toml > scratch/out.txt', 'for f in .nonslop.toml; do wc -l $f; done',
              "python3 - <<'E'\nprint('see .nonslop.toml')\nE",
              "python3 - <<'E'\np='src/a.py'; s=open(p).read()\nopen(p,'w').write(s.replace('x','.git'))\nE",
              "python3 - <<'E'\nfrom pathlib import Path\np=Path('src/a.py'); s=p.read_text()\np.write_text(s.replace('a','.nonslop.toml'))\nE",
              "python3 - <<'E'\nfrom pathlib import Path\np=Path('src/a.py'); s=p.read_text()\np.write_text(s.replace('a','b'))\nE",
              "python3 - <<'E'\nimport subprocess\nprint(subprocess.run(['git','log','-1'],capture_output=True,text=True).stdout, '.nonslop.toml')\nE",
              "sed -i 's/^before = X$/after/;s/^b$//' src/a.py; ls .git",
              "sed -i 's/^before = X$/after/;s/^b$//' src/a.py",
              'git add src/a.py; git commit -m "Explain .nonslop.toml"',
              'git apply --check docs/x.patch'):
        bash('gate named', c)
    for c in ("python3 - <<'E'\nopen('.nonslop.toml','w').write('')\nE", "sed -i 's/a/b/' .nonslop.toml",
              "python3 - <<'E'\np='.nonslop.toml'\nopen(p,'w').write('')\nE"):
        bash('NEAR gate written', c)

    print('== rm and symlinks')
    rms = ('rm scratch/out.txt', 'rm -f scratch/*.txt', 'rm -r scratch', 'S=scratch; rm -f $S/out.txt',
           'for t in a b; do rm -f scratch/$t.txt; done', 'cd scratch && rm out.txt', 'S=scratch; cd $S && rm out.txt',
           'mv scratch/out.txt scratch/b.txt', 'rm -f /tmp/claude-0/s/195233676759/scratchpad/x/*.txt',
           'rm -r build', 'S=/tmp/claude-0/s/195233676759/scratchpad/x; rm -f $S/*.log')
    for c in rms:
        bash('no link', c)
    link(True)
    for c in rms:
        bash('.venv/lib64 link', c)
    os.symlink('scratch', W / 'latest')
    for c in rms:
        bash('link latest -> scratch', c)
    (W / 'latest').unlink()
    link(False)
    print('== worktrees named beside a variable rm')
    bash('own worktree as cd', f'cd {W}; S=/tmp/claude-0/s/195233676759/scratchpad/x; rm -f $S/a.log')
    bash('literal rm', f'cd {W}; rm -f /tmp/claude-0/s/195233676759/scratchpad/x/a.log')
    bash('no worktree named', 'S=/tmp/claude-0/s/195233676759/scratchpad/x; rm -f $S/a.log')

    print('== literal rm beside a heredoc')
    bash('quoted heredoc, backtick', "cat > scratch/n.md <<'E'\nuse `x` here\nE\nrm scratch/out.txt")
    bash('quoted heredoc, no backtick', "cat > scratch/n.md <<'E'\nuse x here\nE\nrm scratch/out.txt")
    bash('quoted heredoc, one backtick', "cat > scratch/n.md <<'E'\nuse ` here\nE\nrm scratch/out.txt")
    bash('quoted heredoc, $(', "cat > scratch/n.md <<'E'\nuse $(x) here\nE\nrm scratch/out.txt")
    bash('NEAR unquoted heredoc', "cat > scratch/n.md <<E\nuse `rm -r src` here\nE\nrm scratch/out.txt")

    print('== secrets')
    for c in ("jq --arg key v '.a[$key]' scratch/data.json", 'jq --arg key v \'.[] | select(.id == $key) | .key\' scratch/data.json',
              "jq -r .key scratch/data.json", "jq -r '.items[].key' scratch/data.json", 'node -e "console.log(item.key)"',
              "node -e 'for (const item of x) console.log(item.key)'", 'python3 -c "print(self.key)"',
              "python3 - <<'E'\nclass A:\n    def f(self):\n        return self.key\nE",
              "cat > src/a.py <<'E'\nclass A:\n    def f(self):\n        return self.key\nE",
              "cat > scratch/n.md <<'E'\nCopy .env.example to .env first.\nE",
              "cat > src/a.py <<'E'\nNAMES = ['.env', '.npmrc']\nE",
              "cat > src/a.py <<'E'\nNAMES = ['.env', '.npmrc']\nE\npython3 src/a.py",
              "python3 - <<'E'\nNAMES = ['.env', '.npmrc']\nE",
              'cat pub/ca.pem', 'openssl x509 -in pub/ca.pem -noout -subject', 'cp pub/ca.pem scratch/ca.pem',
              'cat /etc/ssl/certs/ca-certificates.crt', 'grep -c BEGIN pub/ca.pem', 'curl --cacert pub/ca.pem https://example.com',
              'for f in pub/ca.pem; do cat $f; done', "sed -n 's/item.key/x/p' src/a.js", 'grep -rn "item.key" src',
              "awk '{print $1}' src/item.key.ts"):
        bash('secret word', c)
    for c in ('cat .env', "python3 -c \"print(open('.env').read())\"", 'cat server.key', "python3 - <<'E'\nprint(open('.env').read())\nE",
              "cat > scratch/r.py <<'E'\nprint(open('.env').read())\nE\npython3 scratch/r.py"):
        bash('NEAR secret read', c)
    show('Read pem', 'pub/ca.pem', replay.ask('Read', {'file_path': str(W / 'pub/ca.pem')}, str(W), True, GUARD))

    print('== cd and git reads')
    for c in (f'cd {W} && git status --short && git log --oneline -3 && git diff --stat',
              f'cd {W}; git log --oneline | head -5; git ls-files | wc -l; git show --stat HEAD | head',
              f'cd {replay.MAIN} && git status --short; git log -3 --oneline; git branch -a',
              f'cd /tmp && git -C {W} log -1; git -C {W} status --short',
              f'cd {W}; git log -1; git show HEAD:README.md | head -3; git diff origin/main --stat; git worktree list',
              f'cd {W}; B=$(git merge-base HEAD origin/main); git diff $B --stat; git log $B..HEAD',
              f'cd {W}; git config --get remote.origin.url; git rev-parse HEAD; git remote -v; git fetch -q origin main'):
        bash('git reads', c)
        bash('git reads, main session', c, sub=False)

    print('== product name')
    for c in ('python3 -m py_compile plugin/cli/nonslop', 'python3 -m py_compile plugin/cli/nonslop && echo ok',
              'timeout 100 python3 plugin/cli/nonslop slop check', 'python3 plugin/cli/nonslop slop check',
              'python3 plugin/cli/nonslop slop check > scratch/out.txt 2>&1; tail -3 scratch/out.txt',
              'S=/tmp/x; python3 plugin/cli/nonslop slop check > $S/o.txt', 'wc -l plugin/cli/nonslop', 'wc -l plugin/cli/nonslop | head',
              'wc -l plugin/cli/nonslop $(git ls-files plugin)', "sed -n '/^def a/,/^def /p' plugin/cli/nonslop",
              'git clone -q /home/x/nonslop /tmp/a', 'git clone https://github.com/stcksmsh/nonslop /tmp/a',
              'git clone -q https://github.com/stcksmsh/nonslop /tmp/a 2>&1 | tail -3', 'cp -a /home/x/nonslop /tmp/a',
              'git commit -m "Document nonslop prove"', 'git add docs/a.md && git commit -m "Document nonslop prove"',
              "cat > src/a.py <<'E'\n\"\"\"Imports nothing from nonslop.\"\"\"\nE", "cat > scratch/a.md <<'E'\nAbout nonslop.\nE",
              "cat > scratch/a.md <<'E'\nAbout nonslop.\nE\nwc -l scratch/a.md", "python3 - <<'E'\nprint('nonslop: x')\nE",
              'pgrep -af nonslop', 'python3 tests/run_all.py; echo nonslop done'):
        bash('product name', c)
    for c in ('python3 plugin/cli/nonslop slice verify claude/w1; python3 plugin/cli/nonslop slice review claude/w1',
              'bash -c "nonslop slice close claude/w1"', "cat > scratch/a.sh <<'E'\nnonslop slice close claude/w1\nE\nsh scratch/a.sh",
              "python3 - <<'E'\nimport os\nos.system('nonslop slice close claude/w1')\nE",
              'timeout 100 python3 plugin/cli/nonslop slice close claude/w1'):
        bash('NEAR product name', c)
    for c in ('git add .', 'mkdir -p /tmp/claude-0/s/195233676759/scratchpad/try && cd /tmp/claude-0/s/195233676759/scratchpad/try && git init -q . && git add .',
              "cat > docs/a.md <<'E'\nSee [x](../../plugin/README.md).\nE",
              "python3 - <<'E'\np='docs/a.md'\nopen(p,'w').write('See [x](../../plugin/README.md).')\nE"):
        bash('others', c)
    for c in ("printf '[done]\\n' > /tmp/claude-0/s/195233676759/scratchpad/p1/.nonslop.toml",
              "echo '{}' > /tmp/claude-0/s/195233676759/scratchpad/pyr/pyrightconfig.json"):
        bash('gate name in a throwaway project', c)


def link(on):
    folder = W / '.venv'
    if on:
        (folder / 'lib').mkdir(parents=True, exist_ok=True)
        if not (folder / 'lib64').is_symlink():
            os.symlink('lib', folder / 'lib64')
    elif (folder / 'lib64').is_symlink():
        (folder / 'lib64').unlink()


if __name__ == '__main__':
    sys.exit(main())
