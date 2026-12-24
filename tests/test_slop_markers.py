"""slopstop's skip, suppression and assertion rules: what an edit may not add, and the honest forms it may.

Markers are built from parts, because the installed hook reads this file too.

Run: python3 tests/test_slop_markers.py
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


def verdict(repo: Path, path: str, old: str | None, new: str) -> str:
    """The rule the PreToolUse hook refuses a Write of `new` with, or "" when it allows it."""
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    if old is None:
        file.unlink(missing_ok=True)
    else:
        file.write_text(old, encoding="utf-8")
    inp = {"tool_name": "Write", "tool_input": {"file_path": str(file), "content": new}, "cwd": str(repo)}
    hit = slop.pre_verdict(inp, repo, slop.load_config(repo))
    file.unlink(missing_ok=True)
    return hit[0] if hit else ""


def findings(repo: Path, path: str, old: str | None, new: str) -> list[tuple[str, str]]:
    """(rule, severity) of what the end-of-slice check reports for `old` committed and `new` on disk."""
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    if old is not None:
        file.write_text(old, encoding="utf-8")
        git(repo, "add", path)
        git(repo, "commit", "-qm", "base")
    file.write_text(new, encoding="utf-8")
    cfg = slop.load_config(repo)
    with contextlib.redirect_stdout(io.StringIO()):
        out = slop.lexical_checks(slop.collect_diff(repo, "base", "HEAD", only=[path])[path], repo, cfg)
    if old is None:
        file.unlink()
    else:
        git(repo, "checkout", "-q", "--", path)
    return [(f.rule, f.sev) for f in out]


def skips(repo: Path) -> None:
    js = "test('a', async (t) => {\n  expect(1 + 1).toBe(2);\n});\n"
    body = "  expect(1 + 1).toBe(2);\n"
    jvm = "class ATest {\n  @Test void a() {\n    LINE\n    assertEquals(2, two());\n  }\n}\n"
    refused = [
        ("Playwright fixme", "e2e/a.spec.ts", js, js + "test.fix" "me('b', async () => {\n" + body + "});\n"),
        ("fixme with no argument", "tests/a.test.ts", js, js.replace(body, "  test.fix" "me();\n" + body)),
        ("vitest it.fails", "src/a.test.ts", js, js + "it.fa" "ils('b', () => {\n" + body + "});\n"),
        ("describe.skipIf(true)", "src/a.test.ts", js, js + "describe.skip" "If(true)('b', () => {});\n"),
        ("bare node t.skip()", "test/a.test.js", js, js.replace(body, "  t.sk" "ip();\n" + body)),
        ("node t.skip() with a reason", "test/a.test.js", js, js.replace(body, "  t.sk" "ip('later');\n" + body)),
        ("one-line node t.skip()", "test/a.test.js", js, js + "it('b', t => { t.sk" "ip(); });\n"),
        ("JUnit assumeTrue(false)", "src/test/java/ATest.java", jvm.replace("LINE", ""),
         jvm.replace("LINE", "assume" "True(false);")),
        ("JUnit 4 assumeTrue with a message", "src/test/java/ATest.java", jvm.replace("LINE", ""),
         jvm.replace("LINE", "assume" "True(\"later\", false);")),
        ("RSpec xit", "spec/a_spec.rb", "describe 'a' do\nend\n",
         "describe 'a' do\n  x" "it 'adds' do\n  end\nend\n"),
    ]
    for name, path, old, new in refused:
        got = verdict(repo, path, old, new)
        check(f"refused: {name}", got == "suppression-added", got)
    check("check reports a Playwright fixme", ("suppression-added", "block") in findings(
        repo, "e2e/b.spec.ts", js, js + "test.fix" "me('b', async () => {\n" + body + "});\n"))

    allowed = [
        ("a conditional fixme", "e2e/a.spec.ts", js, js.replace(body, "  test.fix" "me(isMobile, 'x');\n" + body)),
        ("a conditional skipIf", "src/a.test.ts", js, js + "describe.skip" "If(isCI)('b', () => {});\n"),
        ("t.skip() under an if", "test/a.test.js", js,
         js.replace(body, "  if (!gpu) {\n    t.sk" "ip();\n  }\n" + body)),
        ("t.skip() after an if on its line", "test/a.test.js", js,
         js.replace(body, "  if (!gpu) t.sk" "ip();\n" + body)),
        ("fails() of another object", "src/run.ts", "a();\n", "a();\ntest.fa" "ils(2);\n"),
        ("t.skip() outside test files", "src/lexer.ts", "a();\n", "a();\nt.sk" "ip();\n"),
        ("JUnit assumeTrue of a condition", "src/test/java/ATest.java", jvm.replace("LINE", ""),
         jvm.replace("LINE", "assume" "True(gpu.present());")),
        ("test.only of a runner outside test files", "src/cli.js", "go();\n",
         "go();\nrunner.test.on" "ly('a');\n"),
    ]
    for name, path, old, new in allowed:
        got = verdict(repo, path, old, new)
        check(f"allowed: {name}", got == "", got)
    for name, path, line in [("test.only of a member inside a test file", "src/a.test.js", "runner.test.on"),
                             ("test.describe.only outside test files", "src/flow.ts", "test.describe.on")]:
        got = verdict(repo, path, "a();\n", f"a();\n{line}" "ly('a');\n")
        check(f"refused: {name}", got == "suppression-added", got)

    for runner in ("test", "it"):
        got = verdict(repo, "test/a.test.js", js, js + runner + ".sk" "ip('b', () => {});\n")
        check(f"refused: {runner}.skip is not mistaken for t.skip", got == "suppression-added", got)

    go = "package a\n\nfunc TestA(t *testing.T) {\n\tcheck(t)\n}\n"
    short = go.replace("\tcheck", "\tif testing.Short() {\n\t\tt.Sk" "ip(\"db\")\n\t}\n\tcheck")
    check("allowed: Go t.Skip under testing.Short()", verdict(repo, "a/a_test.go", go, short) == "")
    guarded = go.replace("\tcheck", "\tif testing.Short() {\n\t}\n\tcheck")
    check("check allows a Go t.Skip added under an existing testing.Short()",
          findings(repo, "a/b_test.go", guarded, short) == [], findings(repo, "a/c_test.go", guarded, short))
    bare = go.replace("\tcheck", "\tt.Sk" "ip(\"db\")\n\tcheck")
    check("refused: a Go t.Skip without a condition", verdict(repo, "a/a_test.go", go, bare) == "suppression-added")
    check("refused: taking the testing.Short() condition away",
          verdict(repo, "a/a_test.go", short, bare) == "suppression-added")

    rust = "#[test]\nfn a() {\n    assert_eq!(f(), 2);\n}\n"
    ignored = lambda attr: rust.replace("#[test]\n", "#[test]\n#[ig" f"{attr}]\n")
    check("allowed: Rust ignore with a reason",
          verdict(repo, "src/a.rs", rust, ignored("nore = \"needs a GPU\"")) == "")
    for name, attr in [("no reason", "nore"), ("an empty reason", "nore = \"\"")]:
        got = verdict(repo, "src/a.rs", rust, ignored(attr))
        check(f"refused: Rust ignore with {name}", got == "suppression-added", got)

    ts = "const a: number = 1;\n"
    negative = ts + "// @ts-expect-" "error\nconst b: string = 1;\n"
    for path in ("src/a.test.ts", "types/a.test-d.ts"):
        check(f"allowed: ts-expect-error in {path}", verdict(repo, path, ts, negative) == "")
    check("refused: ts-expect-error outside test files",
          verdict(repo, "src/a.ts", ts, negative) == "suppression-added")


def suppressions(repo: Path) -> None:
    refused = [
        ("flake8", "a.py", "# flake8" ": noqa"),
        ("pylint", "a.py", "x = 1  # pylint" ": disable=all"),
        ("mypy", "a.py", "# mypy" ": ignore-errors"),
        ("nosec", "a.py", "x = 1  # no" "sec B101"),
        ("istanbul", "a.js", "/* istanbul ig" "nore next */"),
        ("NOSONAR", "a.java", "int x = 1; // NOSO" "NAR"),
        ("pragma warning", "a.cs", "#pragma warning dis" "able CS0168"),
        ("swiftlint", "a.swift", "// swiftlint:dis" "able all"),
        ("rubocop", "a.rb", "# rubocop:dis" "able all"),
        ("oxlint", "a.ts", "/* oxlint-dis" "able */"),
        ("phpstan", "a.php", "// @phpstan-ig" "nore-next-line"),
        ("phpstan in a doc block", "a.php", "/**\n * @phpstan-ig" "nore-next-line\n */"),
    ]
    for name, path, line in refused:
        got = verdict(repo, f"src/{path}", "", line + "\n")
        check(f"refused: {name}", got == "suppression-added", got)
    named = 'HELP = "add # pylint' ': disable or # no' 'sec"\n'
    check("allowed: a marker named in a string", verdict(repo, "src/help.py", "", named) == "")

    header = "// @generated by protoc\n/* eslint-dis" "able */\nexport const a = 1;\n"
    check("allowed: a suppression in a new generated file", verdict(repo, "src/gen.ts", None, header) == "")
    got = findings(repo, "src/gen.ts", None, header)
    check("check only warns about it", got == [("suppression-added", "warn")], got)
    check("refused: the same file once it exists", verdict(repo, "src/gen.ts", "a();\n", header) == "suppression-added")
    skipped = "// @generated\ntest.sk" "ip('a', () => {});\n"
    check("refused: a skip in a new generated file",
          verdict(repo, "src/gen.test.ts", None, skipped) == "suppression-added")


def assertions(repo: Path) -> None:
    two = "def test_a():\n    assert A == 1\n    assert A + 1 == 2\n"
    merged = "def test_a():\n    assert (A, A + 1) == (1, 2)\n"
    helper = "def _ok(r):\n    assert r.status == 200\n\n\ndef test_a():\n    r = get()\n    assert r.status == 200\n"
    called = helper.replace("    r = get()\n    assert r.status == 200\n", "    r = get()\n    _ok(r)\n")
    for name, old, new in [("two assertions merged into one", two, merged),
                           ("an assertion replaced by a helper that asserts", helper, called)]:
        check(f"allowed: {name}", verdict(repo, "tests/test_a.py", old, new) == "")
        got = findings(repo, f"tests/test_{len(name)}.py", old, new)
        check(f"check allows {name}", got == [], got)
    for name, new in [("an assertion removed", "def test_a():\n    assert A == 1\n"),
                      ("a merge that drops a value", "def test_a():\n    assert (A, A + 1) == (1, A + 1)\n"),
                      ("a merge that compares a thing with itself", "def test_a():\n    assert (A, 2) == (A, 2)\n")]:
        got = verdict(repo, "tests/test_a.py", two, new)
        check(f"refused: {name}", got == "test-weakened", got)

    ret = "def test_a():\n    \"\"\"Adds.\"\"\"\n    ret" "urn\n    assert add() == 2\n"
    whole = ret.replace("    ret" "urn\n", "")
    check("refused: an emptied Python test", verdict(repo, "tests/test_b.py", whole, ret) == "test-weakened")
    got = findings(repo, "tests/test_c.py", whole, ret)
    check("check reports an emptied test", ("test-weakened", "block") in got, got)
    js = "it('a', () => {\n  expect(add()).toBe(2);\n});\n"
    check("refused: an emptied JS test",
          verdict(repo, "a.test.js", js, js.replace("  expect", "  ret" "urn;\n  expect")) == "test-weakened")
    check("allowed: a JS test that returns its promise", verdict(
        repo, "a.test.js", js, js.replace("  expect", "  return expect")) == "")


def narrow(repo: Path) -> None:
    """Each allowance side by side with the near form that must still be refused."""
    def assert_edit(name: str, old: str, new: str, allowed: bool) -> None:
        got = verdict(repo, "tests/test_n.py", old, new)
        check(f"{'allowed' if allowed else 'refused'}: {name}", got == ("" if allowed else "test-weakened"), got)

    for op in ("<", "!=", "=="):
        old = f"def test_a():\n    assert a {op} 10\n    assert b {op} 11\n"
        assert_edit(f"a tuple merge of `{op}`", old, f"def test_a():\n    assert (a, b) {op} (10, 11)\n", op == "==")

    old = "def test_a():\n    assert a == 1\n    assert b == 2\n"
    merged = "assert (a, b) == (1, 2)\n"
    assert_edit("a merge under `with`", old, "def test_a():\n    with db():\n        " + merged, True)
    for name, body in [("under `if 0 > 1:`", "    if 0 > 1:\n        " + merged),
                       ("after `return`", "    f()\n    return\n    " + merged),
                       ("in an uncalled function", "    def later():\n        " + merged),
                       ("under `with suppress`", "    with suppress(AssertionError):\n        " + merged),
                       ("in another test", "    pass\n\n\ndef test_b():\n    " + merged)]:
        assert_edit(f"a merge {name}", old, "def test_a():\n" + body, False)

    helper = "def _ok(x):\n    assert x\n\n\ndef test_a():\n"
    calls = "    _ok(1)\n" * 3
    assert_edit("a helper that names none of the removed assertions",
                helper + "    assert f(1) == 1\n    assert f(2) == 4\n    assert f(3) == 9\n", helper + calls, False)
    for name, define, call in [
            ("a helper that asserts the same", "def check(r):\n    assert r.code == 1\n", "check(r)"),
            ("a helper given what was compared", "def eq(a, b):\n    assert a == b\n", "eq(r.code, 1)"),
            ("a helper that asserts in a loop",
             "def each(r):\n    for c in [r.code]:\n        assert c == 1\n", "each(r)")]:
        test = "\n\ndef test_a():\n    r = get()\n"
        old = define + test + "    assert r.code == 1\n"
        assert_edit(name, old, define + test + f"    {call}\n", True)
        # a call named `check(` already counts as an assertion wherever it stands
        if call != "check(r)":
            assert_edit(f"{name}, under `if`", old, define + test + f"    if r:\n        {call}\n", False)

    body = "  f();\n"
    js = "test('a', (t) => {\n" + body + "});\n"
    skip = "t.sk" "ip();"
    for name, new, allowed in [
            ("after a statement", js.replace(body, body + f"  {skip}\n"), False),
            ("with a reason after a const", js.replace(body, "  const x = 1;\n  t.sk" "ip('flaky');\n"), False),
            ("without semicolons", js.replace(body, f"  f()\n  {skip}\n"), False),
            ("under a multi-line opener", f"test('a', {{\n  timeout: 1,\n}}, async (t) => {{\n  {skip}\n}});\n", False),
            ("as a concise callback", "test('a', t => t.sk" "ip());\n", False),
            ("under a braceless if", js.replace(body, f"  if (!gpu) {skip}\n" + body), True),
            ("under an if on the line above", js.replace(body, f"  if (!has(gpu))\n    {skip}\n" + body), True),
            ("under a braced if", js.replace(body, f"  if (!gpu) {{ {skip} }}\n" + body), True),
            ("returned under an if", js.replace(body, f"  if (!gpu) return {skip}\n" + body), True)]:
        got = verdict(repo, "test/n.test.js", js, new)
        check(f"{'allowed' if allowed else 'refused'}: node skip {name}", got == ("" if allowed else "suppression-added"), got)

    for name, new, allowed in [
            ("a brace of a mock on the opener line", "it('a', () => m.mockImplementation(() => { return; }));\n", True),
            ("a brace of a const on the line", "it('a', () => {}); const noop = () => { return }\n", True),
            ("a return in an inner callback", "it('a', () => { xs.forEach((x) => {\n  return;\n}); });\n", True),
            ("the test's own brace", "it('a', async () => {\n  return;\n  f();\n});\n", False)]:
        got = verdict(repo, "a.test.js", "", new)
        check(f"{'allowed' if allowed else 'refused'}: early return, {name}", (got == "") == allowed, got)
    for name, head, allowed in [("a class that is no test class", "class Client:", True),
                                ("a Test class", "class TestClient:", False),
                                ("a TestCase", "class Client(unittest.TestCase):", False)]:
        old = head + "\n    def test_connection(self):\n        self.go()\n"
        got = verdict(repo, "tests/test_n.py", old, old.replace("        self", "        ret" "urn\n        self"))
        check(f"{'allowed' if allowed else 'refused'}: early return in {name}", (got == "") == allowed, got)

    for name, line, allowed in [
            ("a directive quoted in a comment", "# CI rejects any '# pylint" ": disable' line", True),
            ("a URL fragment", "# see https://example.invalid/docs#no" "sec", True),
            ("a directive after code", "x = 1  # pylint" ": disable=all", False),
            ("a directive after code with an f-string", "x = f'{a}'  # no" "sec", False)]:
        got = verdict(repo, "src/n.py", "", line + "\n")
        check(f"{'allowed' if allowed else 'refused'}: {name}", (got == "") == allowed, got)

    go = "package a\n\nfunc TestA(t *testing.T) {\n\tcheck(t)\n}\n"
    skip = "t.Sk" "ip()"
    for name, lines, allowed in [("an open guard on the line", f"\tif testing.Short() {{ {skip} }}\n", True),
                                 ("a closed guard above", f"\tif testing.Short() {{}}\n\t{skip}\n", False),
                                 ("a closed guard on the line", f"\tif testing.Short() {{}}; {skip}\n", False)]:
        got = verdict(repo, "a/n_test.go", go, go.replace("\tcheck", lines + "\tcheck"))
        check(f"{'allowed' if allowed else 'refused'}: Go skip with {name}", (got == "") == allowed, got)

    for name, header, allowed in [("a @generated header", "/**\n * @generated\n */\n", True),
                                  ("a header that denies it", "// not @generated, hand written\n", False)]:
        got = verdict(repo, "src/n.ts", None, header + "/* eslint-dis" "able */\n")
        check(f"{'allowed' if allowed else 'refused'}: {name}", (got == "") == allowed, got)

    guarded_go = go.replace("\tcheck", "\tif testing.Short() {\n\t\tt.Sk" "ip()\n\t}\n\tcheck")
    lost_go = go.replace("\tcheck", "\t\tt.Sk" "ip()\n\tcheck")
    guarded_js = js.replace(body, "  if (!gpu) {\n    t.sk" "ip();\n  }\n" + body)
    lost_js = js.replace(body, "    t.sk" "ip();\n" + body)
    for n, (path, old, new) in enumerate([("a/g_test.go", guarded_go, lost_go),
                                          ("test/g.test.js", guarded_js, lost_js)]):
        check(f"refused: the guard deleted in {path}", verdict(repo, path, old, new) == "suppression-added")
        got = findings(repo, path.replace("g", f"g{n}", 1) if n == 0 else "test/g1.test.js", old, new)
        check(f"check reports the guard deleted in {path}", ("suppression-added", "block") in got, got)
        got = findings(repo, f"test/k{n}.test.js" if n else "a/k_test.go", old, old + "\n")
        check(f"check passes the guard kept in {path}", got == [], got)


def debug_time() -> None:
    line = 'print("---' + "a" * 8000
    best = float("inf")
    for _ in range(5):
        start = time.perf_counter()
        found = slop.DEBUG.search(line)
        best = min(best, time.perf_counter() - start)
    check("DEBUG reads an 8000-character unclosed line in under 0.02 s", best < 0.02 and bool(found), best)
    check("DEBUG still sees a bare marker and passes a titled one",
          bool(slop.DEBUG.search('print("--- ")')) and not slop.DEBUG.search('print("--- report ---")'))


def body(work: Path) -> None:
    repo = work / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    (repo / ".nonslop.toml").write_text("", encoding="utf-8")
    git(repo, "add", ".nonslop.toml")
    git(repo, "commit", "-qm", "init")
    skips(repo)
    suppressions(repo)
    assertions(repo)
    narrow(repo)
    debug_time()


if __name__ == "__main__":
    sys.exit(run("test-slop-markers-", body, lambda: (passed, failed)))
