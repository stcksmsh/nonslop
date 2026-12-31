"""Second round of the claims, on the edges that the first one showed."""
import claims
from claims import W, bash, link, write

(W / 'scratch').mkdir(exist_ok=True)
(W / 'scratch/out.txt').write_text('x\n')
link(True)
BODIES = {'a pair': 'use `x` here', 'one': 'use ` here', '$(': 'use $(x) here', '$V': 'use $V here', 'none': 'use x here'}
for name, body in BODIES.items():
    bash('link, quoted heredoc ' + name, f"cat > scratch/n.md <<'E'\n{body}\nE\nrm scratch/out.txt")
bash('link, python heredoc', "python3 - <<'E'\nprint('a `b` c')\nE\nrm scratch/out.txt")
bash('link, substitution elsewhere', 'echo "$(date)"; rm scratch/out.txt')
bash('link, variable elsewhere', 'S=scratch; ls $S; rm scratch/out.txt')
bash('link, find -delete', 'find scratch -name "*.txt" -delete')
bash('link, git rm glob', 'git rm -q docs/*.md')
bash('NEAR literal through link', 'rm .venv/lib64/x.py')
link(False)
D = 'const a = 1;\n'
for name, path, text in (
        ('js class method fit', 'src/m.js', 'class M {\n  fit(x) {\n    return x;\n  }\n}\n'),
        ('js class method fit in a test', 'tests/m.test.js', 'class M {\n  fit(x) {\n    return x;\n  }\n}\n'),
        ('js bare fit() call in a test', 'tests/m2.test.js', 'import { fit } from "../src/m";\nconst r = fit(points);\ntest("a", () => { expect(r).toBe(1); });\n'),
        ('js bare fit() call', 'src/m2.js', 'import { fit } from "./m";\nconst r = fit(points);\n'),
        ('js line fit(points);', 'src/m3.js', 'import { fit } from "./m";\nfit(points);\n'),
        ('js line fit(points); in a test', 'tests/m3.test.js', 'import { fit } from "../src/m";\nfit(points);\n'),
        ('js chart.fit().x', 'src/m4.js', 'chart.timeScale().fit();\n'),
        ('js template literal it.skip', 'tests/w.test.js', 'const t = `\nit.skip("a", () => {});\n`;\n'),
        ('js string disable comment', 'src/w3.js', 'const mark = "// eslint-disable-line";\n'),
        ('py string line in list', 'tests/test_l.py', 'CASES = [\n    "x = 1  # noqa: E501",\n    "y  # type: ignore",\n]\n'),
        ('py triple string type ignore', 'src/l2.py', "TEXT = '''\nx = 1  # type: ignore\n'''\n"),
        ('py triple string skip', 'tests/test_l3.py', "TEXT = '''\n@pytest.mark.skip\ndef test_x(): pass\n'''\n"),
        ('py self.skipTest in string', 'tests/test_l4.py', "TEXT = 'self.skipTest(1)'\n"),
        ('py write_text skip', 'tests/test_l5.py', "def test_a(p):\n    p.write_text('@pytest.mark.skip\\ndef test_x(): pass\\n')\n    assert p\n"),
        ('sh shellcheck in heredoc text', 'src/a.sh', "cat <<'E'\n# shellcheck disable=SC2086\nE\n"),
        ('go string nolint', 'src/s.go', 'package a\n\nvar a = "//nolint"\n'),
        ('go raw string nolint', 'src/s2.go', 'package a\n\nvar a = `\nx() //nolint\n`\n'),
        ('go s.Skip on a scanner in a test', 'src/s_test.go', 'package a\n\nfunc TestA(t *testing.T) {\n\ts.Skip(2)\n}\n'),
        ('go r.t.Skip(n)', 'src/s3_test.go', 'package a\n\nfunc read(t *lexer) {\n\tt.Skip(n)\n}\n'),
        ('rust allow in string', 'src/a.rs', 'const A: &str = "#[allow(dead_code)]";\n'),
        ('rust ignore in a doc string', 'src/b.rs', 'const A: &str = "#[ignore]";\n'),
        ('md with noqa', 'docs/x.md', 'Write `# noqa` never.\n')):
    write(name, path, text)
K = "s=open('a.py').read()\n"
for c in (f"python3 - <<'E'\n{K}s=s.replace('a','self.key = 1')\nE",
          f"python3 - <<'E'\n{K}s=s.replace('a',\"field.key === 'location'\")\nE",
          "cat > /tmp/x/gen.py <<'E'\nT='uses field.key here'\nE\npython3 /tmp/x/gen.py",
          "cat > /tmp/x/gen.py <<'E'\nT='uses field.key here'\nE",
          "cat > /tmp/x/gen.py <<'E'\nself.key = 1\nE\npython3 /tmp/x/gen.py",
          "cat > /tmp/x/gen.py <<'E'\nT='''self.key = 1'''\nE\npython3 /tmp/x/gen.py",
          "cat > /tmp/x/n.md <<'E'\nabout .env files\nE\nls",
          "cat > /tmp/x/n.md <<'E'\nabout .env files\nE\npython3 a.py",
          "cat > /tmp/x/n.md <<'E'\nabout .env files\nE\ndate",
          "python3 - <<'E'\n\"\"\"Copies .env.example.\"\"\"\nE",
          "python3 - <<'E'\ns='the .env file is read'\nE",
          "node -e \"const x=require('./a.json'); console.log(x.map(item => item.key))\"",
          "node -e \"console.log(x['item.key'])\"", "node <<'E'\nconsole.log(item.key)\nE",
          'jq --arg key "$K" \'.[$key].key\' a.json', "curl -s https://example.com/a | jq --arg key v '.key'",
          "jq '.[] | \"\\(.key)\"' a.json", 'jq -r "to_entries[] | .key" a.json', "jq -r 'to_entries[]|\"\\(.key) \\(.value)\"' a.json",
          'openssl x509 -in cert.pem -noout -dates', 'cat cert.pem', 'cat /etc/ssl/certs/x.pem', 'cat fullchain.pem',
          'openssl req -x509 -newkey rsa:2048 -keyout k.key -out c.pem', 'git diff -- cert.pem', 'cp cert.pem b.pem'):
    bash('secret words', c)
for c in ('nonslop slice show', "sed -n 1,20p plugin/cli/nonslop", "sed -n '/a/p' plugin/cli/nonslop", 'cat plugin/cli/nonslop | head',
          "awk 'NR<9' plugin/cli/nonslop", 'cd plugin && python3 cli/nonslop status', 'timeout 100 nonslop slop check',
          'python3 plugin/cli/nonslop slop check | tail -3', 'python3 plugin/cli/nonslop slop check; echo $?',
          'X=1; echo $X; wc -l plugin/cli/nonslop', "cat > a.py <<'E'\n# nonslop\nE\npython3 a.py", "cat > a.py <<'E'\n# nonslop\nE\ngit status",
          "cat > a.py <<'E'\n# `x` nonslop\nE", "cat > a.py <<'E'\n# nonslop\nE\necho $?", "cd plugin && cat > a.py <<'E'\n# nonslop\nE",
          "cat > a.md <<'E'\nnonslop\nE\ngit add a.md", "S=/tmp/x\ncat > $S/a.md <<'E'\nnonslop\nE", "mkdir -p x; cat > x/a.py <<'E'\n# nonslop\nE",
          'git add a.md; git commit -m "nonslop run"', 'git log --grep nonslop --oneline | head', 'git ls-files | grep nonslop',
          'ls /opt/nonslop; date', 'grep -n nonslop $(git ls-files)', "L=$(grep -c nonslop README.md); echo $L"):
    bash('name', c)
for c in ('S=/tmp/x; mkdir -p $S; git apply --check $S/a.patch', 'patch -p1 --dry-run < /tmp/x/a.patch',
          "git -c core.hooksPath=/dev/null status", "cat > /tmp/x/l.sh <<'E'\ng() { git -c core.hooksPath=/dev/null \"$@\"; }\nE",
          "python3 - <<'E'\nimport re\nfrom pathlib import Path\np=Path('a.py'); p.write_text(re.sub('a','b',p.read_text()))\nE",
          "python3 - <<'E'\nfrom pathlib import Path\np=Path('a.py'); s=p.read_text()\np.write_text(s.replace('a','.github/workflows'))\nE",
          "python3 - <<'E'\nfrom pathlib import Path\nPath('a.py').write_text('read .slop.toml')\nE",
          "python3 - <<'E'\nopen('a.py','w').write('read .slop.toml')\nE",
          "python3 - <<'E'\np='a.py'\nopen(p,'w').write('read .slop.toml')\nE",
          "python3 - <<'E'\np='a.py'\ns=open(p).read()\nopen(p,'w').write(s+'os.path.join(root, \".git\")')\nE",
          "cat > /tmp/x/e.py <<'E'\np='a.py'\ns=open(p).read()\nopen(p,'w').write(s+'\".git\"')\nE\npython3 /tmp/x/e.py"):
    bash('gate word', c)
claims.link(False)
