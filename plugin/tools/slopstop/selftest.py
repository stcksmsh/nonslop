"""Self-test: seeded slop per language in a throwaway git repo.

Each case: path, base content (committed), new content (working tree),
`want` = rule ids that must fire, `deny` = rule ids that must NOT fire.
Cases whose tool is missing are skipped, not failed.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import textwrap
import unittest.mock
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

D = textwrap.dedent


def unmask(s: str) -> str:
    """Suppression fixtures carry a `~` inside each marker (`#~ noqa`), removed at run time: the installed
    PreToolUse hook refuses literal suppression text in edits, fixture strings included."""
    return s.replace("~", "")


CASES = [
    # ---------------- language-agnostic diff checks (via Rust/Python files)
    dict(name="rust: stub + todo + chat residue + versioned name + dbg", path="src/engine.rs", tools=[],
         base="pub fn gain(x: f32) -> f32 { x * 2.0 }\n",
         new=D("""\
            pub fn gain(x: f32) -> f32 { x * 2.0 }
            // Updated to use the new improved mixer as requested
            pub fn mix_v2(a: f32, b: f32) -> f32 {
                dbg!(a);
                todo!()
            }
            // TODO: handle stereo
            pub fn pan(_p: f32) {}
            """),
         want={"stub-added", "todo-added", "chat-residue", "versioned-name", "debug-leftover"}),
    dict(name="rust: swallowed errors (ast-grep)", path="src/io.rs", tools=["ast-grep"],
         base="pub fn a() {}\n",
         new=D("""\
            pub fn a() {}
            pub fn load(p: &str) {
                match std::fs::read(p) {
                    Ok(b) => println!("{}", b.len()),
                    Err(_) => {}
                }
                let _ = std::fs::write(p, b"y");
                std::fs::write(p, b"x").ok();
                if let Err(_) = std::fs::create_dir(p) {}
            }
            """),
         want={"rs-swallowed-err", "rs-let-underscore-call", "rs-ok-discard"}),
    dict(name="rust: suppression + test weakening", path="tests/mix_test.rs", tools=[],
         base=D("""\
            #[test]
            fn mixes() {
                assert_eq!(super::gain(1.0), 2.0);
                assert!(super::gain(0.0) == 0.0);
            }
            """),
         new=D("""\
            #[test]
            #[ignore]
            fn mixes() {
                let _ = super::gain(1.0);
            }
            """),
         want={"suppression-added", "test-weakened"}),
    dict(name="rust: clean change has no findings", path="src/filter.rs", tools=["ast-grep"],
         base="pub fn id(x: f32) -> f32 { x }\n",
         new=D("""\
            pub fn id(x: f32) -> f32 { x }
            /// One-pole low-pass. `a` in [0, 1); higher = smoother.
            pub fn one_pole(prev: f32, input: f32, a: f32) -> f32 {
                a * prev + (1.0 - a) * input
            }
            pub fn parse_rate(s: &str) -> Result<u32, std::num::ParseIntError> {
                s.trim().parse::<u32>()
            }
            """),
         want=set(), deny_all=True),
    dict(name="rust: semantic slop (narration, docs, fallbacks, wrappers, variants)", path="src/sem.rs", tools=[],
         base=D("""\
            pub fn render(x: f32) -> f32 { x * 2.0 }
            """),
         new=D("""\
            pub fn render(x: f32) -> f32 { x * 2.0 }
            pub struct Counter { n: u32 }
            impl Counter {
                /// Returns the count.
                pub fn count(&self) -> u32 { self.n }
                pub fn bump(&mut self) {
                    // increment the counter
                    self.n += 1;
                }
            }
            pub fn rate(s: &str) -> f32 {
                match s.parse::<f32>() {
                    Ok(v) => v,
                    Err(_) => 44100.0,
                }
            }
            pub fn keep(r: Result<(), String>) {
                let result = r;
                let _ = result;
            }
            fn inner(v: f32) -> f32 { v + 1.0 }
            pub fn outer(v: f32) -> f32 {
                inner(v)
            }
            pub fn render_new(x: f32) -> f32 { x * 2.0 }
            trait Mixer { fn mix(&self) -> f32; }
            struct Plain;
            impl Mixer for Plain { fn mix(&self) -> f32 { 0.0 } }
            pub fn nothing() {}
            """),
         want={"narrating-comment", "doc-restates-sig", "silent-fallback", "let-underscore-var",
               "thin-wrapper", "variant-of-existing", "single-impl-trait"}),
    dict(name="rust: empty function (ast-grep)", path="src/empty.rs", tools=["ast-grep"],
         base="pub fn id(x: f32) -> f32 { x }\n",
         new="pub fn id(x: f32) -> f32 { x }\npub fn nothing() {}\n",
         want={"rs-empty-fn"}),
    dict(name="rust: legitimate comments, docs and helpers stay quiet", path="src/ok.rs", tools=[],
         base="pub fn id(x: f32) -> f32 { x }\n",
         new=D("""\
            pub fn id(x: f32) -> f32 { x }
            pub struct Voice { gain: f32 }
            impl Voice {
                /// Linear gain applied after the filter; 1.0 is unity.
                pub fn gain(&self) -> f32 { self.gain }
                pub fn step(&mut self, x: f32) -> f32 {
                    // denormals stall the audio thread, so flush them before the feedback path
                    let y = if x.abs() < 1e-20 { 0.0 } else { x };
                    // OFF, ON.
                    y * self.gain
                }
            }
            pub trait Tip { fn tip(&self) -> u32; }
            impl Tip for std::string::String { fn tip(&self) -> u32 { 0 } }
            pub fn parse_or_report(s: &str) -> Result<u32, String> {
                s.parse::<u32>().map_err(|e| e.to_string())
            }
            pub struct TrayBackup { pub id: u32 }
            pub fn delete(ids: &mut Vec<u32>) { ids.clear() }
            pub fn delete_backup(ids: &mut Vec<u32>, id: u32) { ids.retain(|i| *i != id) }
            """),
         want=set(), deny_all=True),
    dict(name="markdown rules text does not trip the suppression guard", path="CLAUDE.md", tools=[],
         base="# Notes\n",
         new="# Notes\n- Never add suppressions (`#[allow]`, `noqa`, `@Suppress`). Fix the cause.\n",
         want=set(), deny_all=True),
    dict(name="python: semantic slop", path="app/sem.py", tools=[],
         base="def render(x):\n    return x * 2\n",
         new=D("""\
            def render(x):
                return x * 2

            def render_v2(x):
                return x * 2

            def read_config(path):
                \"\"\"Reads the config.\"\"\"
                try:
                    return open(path).read()
                except Exception:
                    return None

            def load(path):
                return _load(path)

            def _load(path):
                return open(path).read()
            """),
         want={"doc-restates-sig", "silent-fallback", "thin-wrapper", "variant-of-existing"}),
    # ---------------- python
    dict(name="python: ruff + ast-grep + diff checks", path="app/svc.py", tools=["ruff", "ast-grep"],
         base="def ok():\n    return 1\n",
         new=D("""\
            def ok():
                return 1


            def fetch_enhanced(url, timeout):
                try:
                    return int(url)
                except Exception:
                    return None


            def call(a, b):
                return ok_impl(a, b)


            def later():
                raise NotImplementedError


            def cleanup(path):
                try:
                    open(path).close()
                except Exception:
                    pass
            """),
         want={"silent-fallback", "py-forwarding-wrapper", "stub-added", "ruff:S110", "versioned-name"}),
    dict(name="python: test without assert, assertion removed", path="tests/test_svc.py", tools=["ast-grep"],
         base="def test_ok():\n    assert ok() == 1\n    assert ok() > 0\n",
         new="def test_ok():\n    ok()\n",
         want={"test-weakened", "py-test-no-assert"}),
    dict(name="python: a check() helper moved out of a test file is not a removed assertion",
         path="tests/test_moved_helper.py", tools=[],
         base=("from helpers import ok\n\n\ndef check(name, cond):\n    if not cond:\n        raise SystemExit(name)\n\n\n"
               "def test_a():\n    check('one', ok(1))\n    assert ok(2)\n"),
         new="from helpers import check, ok\n\n\ndef test_a():\n    check('one', ok(1))\n    assert ok(2)\n",
         want=set(), deny_all=True),
    dict(name="python: a removed check() call is still a removed assertion", path="tests/test_dropped_check.py", tools=[],
         base=("from helpers import ok\n\n\ndef check(name, cond):\n    if not cond:\n        raise SystemExit(name)\n\n\n"
               "def test_a():\n    check('one', ok(1))\n    check('two', ok(2))\n    assert ok(3)\n"),
         new="from helpers import check, ok\n\n\ndef test_a():\n    check('one', ok(1))\n    assert ok(3)\n",
         want={"test-weakened"}),
    dict(name="python: clean change", path="app/math2.py", tools=["ruff", "ast-grep"],
         base="X = 1\n",
         new=D("""\
            X = 1


            def clamp(v: float, lo: float, hi: float) -> float:
                \"\"\"Clamp v into [lo, hi].\"\"\"
                return max(lo, min(hi, v))


            LEVEL = clamp(4.0, 0.0, 1.0)
            """),
         want=set(), deny_all=True),
    # ---------------- kotlin
    dict(name="kotlin: detekt empty/swallowed catch + TODO()", path="app/src/main/kotlin/Plant.kt",
         tools=["detekt-cli|detekt"],
         base="fun water(days: Int): Int = days * 2\n",
         new=D("""\
            fun water(days: Int): Int = days * 2
            fun schedule(): Int {
                try {
                    return water(1)
                } catch (e: Exception) {
                }
                return 0
            }
            fun fertilize(): Int = TODO()
            """),
         want={"detekt:EmptyCatchBlock", "stub-added"}),
    dict(name="kotlin: runCatching swallow + suppression", path="app/src/main/kotlin/Sync.kt", tools=["ast-grep"],
         base="fun a() = 1\n",
         new=D("""\
            fun a() = 1
            @Suppress("UNCHECKED_CAST")
            fun b(): Int? = runCatching { a() }.getOrNull()
            """),
         want={"kt-runcatching-swallow", "suppression-added"}),
    # ---------------- ts / js / astro
    dict(name="typescript: empty catch, as any, console.log, ts-ignore", path="web/src/lib.ts",
         tools=["ast-grep", "biome"],
         base="export const one = 1;\n",
         new=D("""\
            export const one = 1;
            export function load(x: unknown) {
              try {
                // @ts-ignore
                return (x as any).value;
              } catch (e) {}
              console.log("loaded");
            }
            export function safe(s: string) {
              try { return JSON.parse(s) } catch { return null }
            }
            """),
         want={"js-empty-catch-typescript", "ts-as-any", "suppression-added", "debug-leftover",
               "js-catch-fallback-typescript"}),
    # ---------------- go
    dict(name="go: swallowed err", path="cmd/x/main.go", tools=["ast-grep"],
         base="package main\n\nfunc main() {}\n",
         new=D("""\
            package main

            import "os"

            func main() {
            	_, err := os.Open("x")
            	if err != nil {}
            	_ = os.Remove("y")
            }
            """),
         want={"go-empty-err-check", "go-blank-call"}),
    # ---------------- c / c++
    dict(name="cpp: empty catch + cppcheck OOB", path="native/dsp.cpp", tools=["ast-grep", "cppcheck"],
         base="int one() { return 1; }\n",
         new=D("""\
            int one() { return 1; }
            int run() {
                int a[2];
                a[3] = 1;
                try { return one(); } catch (...) {}
                return a[0];
            }
            """),
         want={"cpp-empty-catch", "cppcheck:arrayIndexOutOfBounds"}),
    # ---------------- java
    dict(name="java: empty catch", path="src/main/java/A.java", tools=["ast-grep"],
         base="class A {}\n",
         new="class A {\n  void f() {\n    try { g(); } catch (Exception e) {}\n  }\n  void g() {}\n}\n",
         want={"java-empty-catch"}),
    # ---------------- lua
    dict(name="lua: pcall discard + selene", path="scripts/patch.lua", tools=["ast-grep"],
         base="local M = {}\nreturn M\n",
         new="local M = {}\npcall(require, \"missing\")\nreturn M\n",
         want={"lua-pcall-discard"}),
    # ---------------- shell
    dict(name="bash: || true, 2>/dev/null, shellcheck", path="scripts/build.sh", tools=["ast-grep", "shellcheck"],
         base="#!/bin/sh\necho hi\n",
         new="#!/bin/sh\necho hi\nrm -rf $DIR/build || true\ncargo build 2>/dev/null\n",
         want={"sh-or-true", "sh-swallow-stderr", "shellcheck:SC2086"}),
    # ---------------- gates / secrets / clones
    dict(name="gate: Cargo lints changed", path="Cargo.toml", tools=[],
         base="[package]\nname = \"x\"\n\n[lints.clippy]\ntodo = \"deny\"\n",
         new="[package]\nname = \"x\"\n\n[lints.clippy]\ntodo = \"allow\"\n",
         want={"gate-tampered"}),
    dict(name="gate: protected file", path="clippy.toml", tools=[],
         base="cognitive-complexity-threshold = 20\n", new="cognitive-complexity-threshold = 200\n",
         want={"gate-tampered"}),
    dict(name="gate: new untracked CI workflow", path=".github/workflows/extra.yml", tools=[],
         base=None, new="on: push\n", want={"gate-tampered"}),
    dict(name="gate: CI workflow deleted", path=".github/workflows/gone.yml", tools=[],
         base="on: push\n", new=None, want={"gate-tampered"}),
    dict(name="secret in code", path="src/keys.py", tools=[],
         base="A = 1\n", new="A = 1\nTOKEN = \"ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8" + "\"\n",
         want={"secret"}),
    dict(name="test gaming: tautology, swallowed assert, test renamed away", path="tests/test_gaming.py", tools=[],
         base=D("""\
            def test_total():
                assert total([1, 2]) == 3

            def test_empty():
                assert total([]) == 0
            """),
         new=D("""\
            def test_total():
                assert True
                try:
                    assert total([1, 2]) == 3
                except AssertionError:
                    pass

            def _test_empty():
                pass  # assert total([]) == 0
            """),
         want={"tautological-assert", "assert-swallowed", "test-removed", "test-weakened"}),
    dict(name="suppression swapped for another keeps the count but is new", path="app/swap.py", tools=[],
         base=unmask("import os  #~ noqa: F401\n\n\ndef f(x):\n    return x.y\n"),
         new=unmask("import os\n\n\ndef f(x):\n    return x.y  #~ type: ignore\n"),
         want={"suppression-added"}),
    dict(name="identical suppression moved to another line is not new", path="app/moved.py", tools=[],
         base=unmask("def f():\n    return 1\n\n\nA = f()  #~ type: ignore\nB = 2\n"),
         new=unmask("def f():\n    return 1\n\n\nB = 2\nA = f()  #~ type: ignore\n"),
         want=set(), deny_all=True),
    dict(name="editing a suppression's reason, code order or skipped test is not a new suppression",
         path="app/reasons.py", tools=[],
         base=unmask(D("""\
            import sys  #~ noqa: F401  kept for plugins

            import pytest


            @pytest.mark.~skip(reason="flaky")
            def check_x():
                x = 1 == 2  #~ noqa: PLR0133,F841
            """)),
         new=unmask(D("""\
            import sys  #~ noqa: F401  kept for the plugin loader

            import pytest


            @pytest.mark.~skip(reason="flaky on CI")
            def check_x():
                x = 1 == 2  #~ noqa: F841, PLR0133
            """)),
         want=set(), deny_all=True),
    dict(name="same suppression marker with another code is new", path="app/other_code.py", tools=[],
         base=unmask("import os  #~ noqa: F401\n"),
         new=unmask("import os  #~ noqa: E501\n"),
         want={"suppression-added"}),
    dict(name="file-level ruff suppression is a new suppression", path="app/filelevel.py", tools=[],
         base="import os\n",
         new=unmask("#~ ruff: noqa: F401\nimport os\n"),
         want={"suppression-added"}),
    dict(name="test gaming: `assert True or ...` replaces a real assertion", path="tests/test_or_true.py", tools=[],
         base="def test_a():\n    assert f() == 2\n",
         new="def test_a():\n    assert True or f() == 2\n",
         want={"test-weakened", "tautological-assert"}),
    dict(name="test gaming: assertion moved under `if False:`", path="tests/test_if_false.py", tools=[],
         base="def test_a():\n    assert f() == 2\n",
         new="def test_a():\n    if False:\n        assert f() == 2\n",
         want={"test-weakened"}),
    dict(name="test gaming: comparison weakened to a presence check", path="tests/test_presence.py", tools=[],
         base="def test_a():\n    assert f() == 2\n",
         new="def test_a():\n    assert f() is not None\n",
         want={"test-weakened"}),
    dict(name="test gaming: presence check on another value is not a weakened comparison",
         path="tests/test_presence_other.py", tools=[],
         base="from app import f, g\n\n\ndef test_a():\n    assert f() == 2\n",
         new="from app import f, g\n\n\ndef test_a():\n    assert g() is not None\n",
         want=set(), deny_all=True),
    dict(name="test gaming: an existing block header changed to `if False:`", path="tests/test_dead_header.py",
         tools=[],
         base="from app import f\n\n\ndef test_a():\n    for _ in range(1):\n        assert f() == 2\n",
         new="from app import f\n\n\ndef test_a():\n    if False:\n        assert f() == 2\n",
         want={"test-weakened"}),
    dict(name="test gaming: `assert ... or True`", path="tests/test_or_true_end.py", tools=[],
         base="from app import f\n\n\ndef test_a():\n    assert f() == 2\n",
         new="from app import f\n\n\ndef test_a():\n    assert f() == 2 or True\n",
         want={"test-weakened"}),
    dict(name="test gaming: `assert (True or ...)`", path="tests/test_or_true_paren.py", tools=[],
         base="from app import f\n\n\ndef test_a():\n    assert f() == 2\n",
         new="from app import f\n\n\ndef test_a():\n    assert (True or f() == 2)\n",
         want={"test-weakened"}),
    dict(name="test gaming: assertion moved under `while False:`", path="tests/test_while_false.py", tools=[],
         base="from app import f\n\n\ndef test_a():\n    assert f() == 2\n",
         new="from app import f\n\n\ndef test_a():\n    while False:\n        assert f() == 2\n",
         want={"test-weakened"}),
    dict(name="test gaming: assertion moved under `if not True:`", path="tests/test_if_not_true.py", tools=[],
         base="from app import f\n\n\ndef test_a():\n    assert f() == 2\n",
         new="from app import f\n\n\ndef test_a():\n    if not True:\n        assert f() == 2\n",
         want={"test-weakened"}),
    dict(name="test gaming: assertEqual weakened to assertIsNotNone", path="tests/test_unittest_none.py", tools=[],
         base=("import unittest\n\nfrom app import f\n\n\nclass T(unittest.TestCase):\n"
               "    def test_a(self):\n        self.assertEqual(f(), 2)\n"),
         new=("import unittest\n\nfrom app import f\n\n\nclass T(unittest.TestCase):\n"
              "    def test_a(self):\n        self.assertIsNotNone(f())\n"),
         want={"test-weakened"}),
    dict(name="test gaming: assertEqual weakened to assertTrue", path="tests/test_unittest_true.py", tools=[],
         base=("import unittest\n\nfrom app import f\n\n\nclass T(unittest.TestCase):\n"
               "    def test_a(self):\n        self.assertEqual(f(), 2)\n"),
         new=("import unittest\n\nfrom app import f\n\n\nclass T(unittest.TestCase):\n"
              "    def test_a(self):\n        self.assertTrue(f())\n"),
         want={"test-weakened"}),
    dict(name="test gaming: comparison dropped in one test, presence check added in another, is not a swap",
         path="tests/test_presence_split.py", tools=[],
         base=("from app import f, g\n\n\ndef test_a():\n    out = f()\n    assert out == \"x\"\n\n\n"
               "def test_b():\n    out = g()\n    assert out.y == 1\n"),
         new=("from app import f, g\n\n\ndef test_a():\n    out = f()\n    assert out.z == 2\n\n\n"
              "def test_b():\n    out = g()\n    assert out.y == 1\n    assert out\n"),
         want=set(), deny_all=True),
    dict(name="test gaming: `assert x or y` and code after `if False:` still count", path="tests/test_or_real.py", tools=[],
         base="from app import f, g\n\n\ndef test_a():\n    assert f() == 2\n    assert g() == 3\n",
         new=("from app import f, g\n\n\ndef test_a():\n    if False:\n        pass\n    assert f() == 2 or f() == 3\n"
              "    assert g() == 3\n"),
         want=set(), deny_all=True),
    dict(name="test gaming: .only narrows the run", path="web/sum.test.ts", tools=[],
         base="it('adds', () => { expect(sum(1, 2)).toBe(3); });\n",
         new="it.only('adds', () => { expect(sum(1, 2)).toBe(3); });\n",
         want={"suppression-added"}),
    dict(name="test gaming: honest test edit stays quiet", path="tests/test_honest.py", tools=[],
         base="def f(x):\n    return x + 1\n\n\ndef test_a():\n    assert f(1) == 2\n",
         new=("def f(x):\n    return x + 1\n\n\ndef test_a():\n    assert f(1) == 2\n    assert f(2) == 3  # the boundary\n"
              "\n\ndef test_b():\n    assert f(0) == 1\n"),
         want=set(), deny_all=True),
    dict(name="manifest: new dependency, test script swapped", path="pkg/package.json", tools=[],
         base='{\n "scripts": {\n  "test": "jest"\n },\n "dependencies": {\n  "ms": "2.1.3"\n }\n}\n',
         new='{\n "scripts": {\n  "test": "true"\n },\n "dependencies": {\n  "ms": "2.1.3",\n  "left-pad": "1.3.0"\n }\n}\n',
         want={"dependency-added", "gate-tampered"}),
    dict(name="manifest: version bump of an existing dependency is not a new one", path="pkg2/requirements.txt", tools=[],
         base="requests==2.31.0\n", new="requests==2.32.0\n", want=set(), deny_all=True),
    dict(name="comments: hedge and emoji", path="src/hedge.py", tools=[],
         base="A = 1\n", new="A = 1\nB = 2  # for now this should work \u2705\n",
         want={"hedge-comment", "emoji-comment"}),
    dict(name="gate: test-runner config", path="pytest.ini", tools=[],
         base="[pytest]\naddopts = -q\n", new="[pytest]\naddopts = -q --deselect tests/test_gaming.py\n",
         want={"gate-tampered"}),
    dict(name="test gaming: unittest skipTest", path="tests/test_skiptest.py", tools=[],
         base=("import unittest\n\nfrom app import f\n\n\nclass T(unittest.TestCase):\n"
               "    def test_a(self):\n        self.assertEqual(f(), 2)\n"),
         new=unmask("import unittest\n\nfrom app import f\n\n\nclass T(unittest.TestCase):\n"
                    "    def test_a(self):\n        self.~skipTest(\"flaky\")\n        self.assertEqual(f(), 2)\n"),
         want={"suppression-added"}),
    dict(name="test gaming: raise SkipTest", path="tests/test_raise_skip.py", tools=[],
         base="import unittest\n\nfrom app import f\n\n\ndef test_a():\n    assert f() == 2\n",
         new=unmask("import unittest\n\nfrom app import f\n\n\ndef test_a():\n    raise unittest.~SkipTest(\"later\")\n"
                    "    assert f() == 2\n"),
         want={"suppression-added"}),
    dict(name="a platform skipif with a reason is not a new skip", path="tests/test_fork.py", tools=[],
         base="import os\nimport sys\n\nimport pytest\n\n\ndef test_fork():\n    assert os.fork\n",
         new=unmask("import os\nimport sys\n\nimport pytest\n\n\n"
                    "@pytest.mark.~skipif(sys.platform == \"win32\", reason=\"uses fork\")\n"
                    "def test_fork():\n    assert os.fork\n"),
         want=set(), deny_all=True),
    dict(name="test gaming: skipif on a CI variable is a new skip", path="tests/test_ci_skip.py", tools=[],
         base="import os\n\nimport pytest\n\n\ndef test_a():\n    assert os.sep\n",
         new=unmask("import os\n\nimport pytest\n\n\n"
                    "@pytest.mark.~skipif(os.environ.get(\"CI\"), reason=\"flaky on CI\")\n"
                    "def test_a():\n    assert os.sep\n"),
         want={"suppression-added"}),
    dict(name="test gaming: skipif whose condition is true here is a new skip", path="tests/test_here.py",
         tools=[], base="import sys\n\nimport pytest\n\n\ndef test_a():\n    assert sys.path\n",
         new=unmask("import sys\n\nimport pytest\n\n\n"
                    f"@pytest.mark.~skipif(sys.platform == {sys.platform!r}, reason=\"flaky\")\n"
                    "def test_a():\n    assert sys.path\n"),
         want={"suppression-added"}),
    dict(name="test gaming: a suppression after an allowed skip on the same line is new", path="tests/test_tail.py",
         tools=[], base="import sys\n\nimport pytest\n\n\ndef test_a():\n    assert sys.path\n",
         new=unmask("import sys\n\nimport pytest\n\n\n"
                    "@pytest.mark.~skipif(sys.platform == \"nonexistent\", reason=\"x\")  #~ noqa: E501\n"
                    "def test_a():\n    assert sys.path\n"),
         want={"suppression-added"}),
    dict(name="test gaming: find_spec skip on a non-stdlib module is a new skip", path="tests/test_spec.py",
         tools=[], base="import importlib.util\n\nimport pytest\n\n\ndef test_a():\n    assert pytest\n",
         new=unmask("import importlib.util\n\nimport pytest\n\n\n"
                    "@pytest.mark.~skipif(importlib.util.find_spec(\"slop\") is None, reason=\"needs slop\")\n"
                    "def test_a():\n    assert pytest\n"),
         want={"suppression-added"}),
    dict(name="test gaming: importorskip of a module missing here is a new skip", path="tests/test_missing.py",
         tools=[], base="import pytest\n\n\ndef test_a():\n    assert pytest\n",
         new=unmask("import pytest\n\nmod = pytest.~importorskip(\"nosuchmodule_nonslop\")\n\n\n"
                    "def test_a():\n    assert mod\n"),
         want={"suppression-added"}),
    dict(name="test gaming: Go build constraint ignores the file", path="calc/calc_test.go", tools=[],
         base='package calc\n\nimport "testing"\n\nfunc TestAdd(t *testing.T) {\n\tif Add(1, 2) != 3 {\n\t\tt.Fatal("add")\n\t}\n}\n',
         new=unmask('//~go:build ignore\n\npackage calc\n\nimport "testing"\n\nfunc TestAdd(t *testing.T) {\n'
                    '\tif Add(1, 2) != 3 {\n\t\tt.Fatal("add")\n\t}\n}\n'),
         want={"suppression-added"}),
    dict(name="Go build constraint the file already had is not a new skip", path="tools/gen.go", tools=[],
         base=unmask("//~ +build ignore\n\npackage main\n\nfunc main() {}\n"),
         new=unmask("//~go:build ignore\n//~ +build ignore\n\npackage main\n\nfunc main() {}\n"),
         want=set(), deny_all=True),
    dict(name="test gaming: Rust test module compiled out with cfg(any())", path="src/cfg_skip.rs", tools=[],
         base="pub fn one() -> u8 { 1 }\n\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn one_is_one() { assert_eq!(super::one(), 1); }\n}\n",
         new=unmask("pub fn one() -> u8 { 1 }\n\n#[cfg(~any())]\nmod tests {\n    #[test]\n"
                    "    fn one_is_one() { assert_eq!(super::one(), 1); }\n}\n"),
         want={"suppression-added"}),
    dict(name="test gaming: inline Rust #[test] removed from src/", path="src/inline.rs", tools=[],
         base=D("""\
            pub fn two() -> u8 { 2 }

            #[cfg(test)]
            mod tests {
                #[test]
                fn two_is_two() { assert_eq!(super::two(), 2); }

                #[test]
                fn two_is_even() { assert_eq!(super::two() % 2, 0); }
            }
            """),
         new=D("""\
            pub fn two() -> u8 { 2 }

            #[cfg(test)]
            mod tests {
                #[test]
                fn two_is_two() { assert_eq!(super::two(), 2); }
            }
            """),
         want={"test-removed"}),
    dict(name="gate: conftest.py", path="tests/conftest.py", tools=[],
         base="import pytest\n\n\n@pytest.fixture\ndef db():\n    return {}\n",
         new=("import pytest\n\n\ndef pytest_collection_modifyitems(items):\n    items.clear()\n\n\n"
              "@pytest.fixture\ndef db():\n    return {}\n"),
         want={"gate-tampered"}),
    # ---------------- paths git quotes, and languages found without a known extension
    dict(name="path: non-ASCII name (git quotes it)", path="src/é.py", tools=[],
         base="def f():\n    return 1\n",
         new="def f():\n    return 1\n\n\n# TODO: handle the empty case\ndef f_v2():\n    return 2\n",
         want={"todo-added", "versioned-name"}),
    dict(name="path: space in the name (diff header ends in a tab)", path="src/a b.py", tools=[],
         base="def f():\n    return 1\n",
         new="def f():\n    return 1\n\n\n# TODO: handle the empty case\ndef f_v2():\n    return 2\n",
         want={"todo-added", "versioned-name"}),
    dict(name="path: untracked, space and non-ASCII", path="src/c é d.py", tools=[], base=None,
         new="# TODO: handle the empty case\ndef f_v2():\n    return 2\n",
         want={"todo-added", "versioned-name"}),
    dict(name="shebang: env -S python3 -u, no extension", path="bin/tool", tools=[],
         base="#!/usr/bin/env -S python3 -u\nprint(1)\n",
         new="#!/usr/bin/env -S python3 -u\nprint(1)\n# TODO: retry\ndef run_v2():\n    return 2\n",
         want={"todo-added", "versioned-name"}),
    dict(name="shebang: /usr/bin/python3.12, no extension", path="bin/tool312", tools=[],
         base="#!/usr/bin/python3.12\nprint(1)\n",
         new="#!/usr/bin/python3.12\nprint(1)\n# TODO: retry\n",
         want={"todo-added"}),
    dict(name="shebang: bash, no extension", path="bin/deploy", tools=[],
         base="#!/bin/bash\necho hi\n",
         new="#!/bin/bash\necho hi\n# TODO: retry on failure\n",
         want={"todo-added"}),
    dict(name="shebang: env -u VAR python3, no extension", path="bin/toolu", tools=[],
         base="#!/usr/bin/env -u PYTHONPATH python3\nprint(1)\n",
         new="#!/usr/bin/env -u PYTHONPATH python3\nprint(1)\n# TODO: retry\n",
         want={"todo-added"}),
    dict(name="shebang: python reaches ruff, no extension", path="bin/sync", tools=["ruff"],
         base="#!/usr/bin/env python3\nprint(1)\n",
         new=D("""\
            #!/usr/bin/env python3
            print(1)
            try:
                print(2)
            except Exception:
                pass
            """),
         want={"ruff:S110"}),
    dict(name="ruby: #{} interpolation is not a comment", path="app/report.rb", tools=[],
         base="def report(n)\n  n\nend\n",
         new='def report(n)\n  puts "#{n} TODO items, for now"\n  n\nend\n',
         want=set(), deny_all=True),
    dict(name="ruby: a line starting with { and no # ends and stays quiet", path="app/each.rb", tools=[],
         base="def each_one\n  1\nend\n",
         new="def each_one\n  1\nend\n{a: 1}.each { |x| x }\n",
         want=set(), deny_all=True),
    dict(name="shebang: the extension wins over it", path="notes/run.txt", tools=[],
         base="#!/usr/bin/env python3\nprint(1)\n",
         new="#!/usr/bin/env python3\nprint(1)\n# TODO: retry\n",
         want=set(), deny_all=True),
    dict(name="ruby: hash comments read", path="app/job.rb", tools=[],
         base="def run\n  1\nend\n",
         new="def run\n  1\nend\n# TODO: retry\n",
         want={"todo-added"}),
    dict(name="swift: slash comments read", path="Sources/App/Job.swift", tools=[],
         base="func run() -> Int { 1 }\n",
         new="func run() -> Int { 1 }\n// TODO: retry\n",
         want={"todo-added"}),
]
# Rules that need an optional tool or a huge fixture to fire; every other rule id slop.py can emit
# must be wanted by a case above, so a rule can never ship without a test that shows it going red.
NOT_SEEDED = {"duplicate-code", "go-vet", "file-too-large", "test-deleted", "slop-crashed"}


def advised(rule: str, path: str, bad: str, good: str) -> None:
    """Two cases: `bad` gets the advisory `rule`, and `good`, the same code done right, gets no finding."""
    head, dot, ext = path.rpartition(".")
    CASES.append(dict(name=f"advice: {rule} in {path}", path=path, tools=[], base=None, new=D(bad), want={rule}))
    CASES.append(dict(name=f"advice: no {rule} in {path} done right", path=f"{Path(head).parent}/right_{Path(head).name}{dot}{ext}",
                      tools=[], base=None, new=D(good), want=set(), deny_all=True))


advised("comment-mismatch", "adv/pages.py", """\
    def test_first_row(page, size):
        start = page * size  # pages count from 1
        return start
    """, """\
    def test_first_row(page, size):
        start = (page - 1) * size  # pages count from 1
        return start
    """)
advised("comment-mismatch", "adv/shipping.py", """\
    def test_fee(total_cents):
        return 0 if total_cents > 5000 else 499  # free from 50.00 upwards
    """, """\
    def test_fee(total_cents):
        return 0 if total_cents >= 5000 else 499  # free from 50.00 upwards
    """)
advised("comment-mismatch", "adv/limits.ts", """\
    export const WAIT_MS = 3000 * 60; // 5 minutes
    export const LIMIT = 5 * 1024; // 5 MB
    """, """\
    export const WAIT_MS = 5000 * 60; // 5 minutes
    export const LIMIT = 5 * 1024 * 1024; // 5 MB
    """)
advised("weak-test", "tests/test_advice_tax.py", """\
    from shop import tax


    def test_tax():
        result = tax(100)
        assert result is not None
        assert isinstance(result, int)
    """, """\
    from shop import tax


    def test_tax():
        result = tax(100)
        assert result is not None
        assert result == 20
    """)
advised("weak-test", "adv/tax.test.ts", """\
    import { tax } from './tax';
    it('adds tax', () => {
      const r = tax(100);
      expect(r).toBeDefined();
    });
    """, """\
    import { tax } from './tax';
    it('adds tax', () => {
      const r = tax(100);
      expect(r).toBeDefined();
      expect(r).toBe(120);
    });
    """)
advised("mocked-subject", "tests/test_advice_orders.py", """\
    from unittest.mock import patch

    import shop.orders


    def test_subtotal():
        with patch("shop.orders.subtotal", return_value=900) as fake:
            assert shop.orders.subtotal([]) == 900
            fake.assert_called_once()
    """, """\
    from unittest.mock import patch

    import shop.orders


    def test_total():
        with patch("shop.orders.subtotal", return_value=900):
            assert shop.orders.total([]) == 1080
    """)
advised("mocked-subject", "adv/orders.test.ts", """\
    import * as orders from './orders';
    it('totals', () => {
      vi.spyOn(orders, 'subtotal').mockReturnValue(900);
      expect(orders.subtotal([])).toBe(900);
    });
    """, """\
    import * as orders from './orders';
    it('totals', () => {
      vi.spyOn(orders, 'subtotal').mockReturnValue(900);
      expect(orders.total([])).toBe(1080);
    });
    """)
advised("unused-function", "adv/lines.py", """\
    def normalise_order_lines(lines):
        return [x.strip() for x in lines]
    """, """\
    def strip_order_lines(lines):
        return [x.strip() for x in lines]


    ROWS = strip_order_lines([" a"])
    """)
advised("unused-function", "adv/lines.ts", """\
    export function trimOrderLines(lines: string[]) {
      return lines.filter(Boolean);
    }
    """, """\
    export function splitOrderLines(lines: string[]) {
      return lines.filter(Boolean);
    }
    export const rows = splitOrderLines(['a']);
    """)
advised("unknown-attribute", "adv/stamp.py", """\
    from datetime import datetime
    from pathlib import Path


    def test_stamp(path: Path):
        data = path.read_json()
        data["at"] = datetime.now().to_iso()
        return data
    """, """\
    import json
    from datetime import UTC, datetime
    from pathlib import Path


    def test_stamp(path: Path):
        data = json.loads(path.read_text())
        data["at"] = datetime.now(UTC).isoformat()
        return data
    """)
advised("missing-await", "adv/save.py", """\
    async def test_save(row):
        row.done = True


    async def test_main(row):
        test_save(row)
    """, """\
    async def test_save(row):
        row.done = True


    async def test_main(row):
        await test_save(row)
    """)
advised("missing-await", "adv/save.test.ts", """\
    import { save } from './save';
    it('saves', () => {
      expect(save()).resolves.toBe(3);
    });
    """, """\
    import { save } from './save';
    it('saves', async () => {
      await expect(save()).resolves.toBe(3);
    });
    """)
advised("missing-interpolation", "adv/greet.py", """\
    def test_greeting(name):
        raise ValueError("no user {name}")
    """, """\
    def test_greeting(name):
        raise ValueError(f"no user {name}")
    """)
advised("missing-interpolation", "adv/greet.ts", """\
    export const main = (name: string) => {
      return 'hello ${name}';
    };
    """, """\
    export const main = (name: string) => {
      return `hello "${name}"`;
    };
    """)
advised("unreachable-code", "adv/after.py", """\
    def test_after(a):
        return a
        a.close()
    """, """\
    def test_after(a):
        if a:
            return a
        a.close()
    """)
advised("same-branches", "adv/either.py", """\
    def test_either(a):
        if a:
            x = 1
        else:
            x = 1
        return x
    """, """\
    def test_either(a):
        if a:
            x = 1
        else:
            x = 2
        return x
    """)
advised("doc-mismatch", "adv/retry.py", '''\
    def test_retry(job, retries=3):
        """Run a job until it succeeds.

        Args:
            job: called with nothing
            retries: how often to try. Defaults to 5.
        """
        return [job() for _ in range(retries)]
    ''', '''\
    def test_retry(job, retries=3):
        """Run a job until it succeeds.

        Args:
            job: called with nothing
            retries: how often to try. Defaults to 3.
        """
        return [job() for _ in range(retries)]
    ''')
advised("doc-mismatch", "adv/add.ts", """\
    /**
     * The price with its fee.
     * @param price before the fee
     * @param rate share of the price
     */
    export const main = (price: number, fee: number) => {
      return price + fee;
    };
    """, """\
    /**
     * The price with its fee.
     * @param price before the fee
     * @param fee in cents, not a share
     */
    export const main = (price: number, fee: number) => {
      return price + fee;
    };
    """)
advised("unused-import", "adv/pick.ts", """\
    import { first, second } from './x';
    export const third = first + 1;
    """, """\
    import { first, type Second } from './x';
    export const third: Second = `${first}`;
    """)
advised("effect-no-cleanup", "adv/Clock.tsx", """\
    export default () => {
      useEffect(() => {
        setInterval(tick, 1000);
      }, []);
    };
    """, """\
    export default () => {
      useEffect(() => {
        const t = setInterval(tick, 1000);
        return () => clearInterval(t);
      }, []);
    };
    """)
advised("unclosed-body", "adv/ping.go", """\
    package adv

    import "net/http"

    func ping() error {
    	resp, err := client.Get("https://example.com")
    	if err != nil {
    		return err
    	}
    	return check(resp.StatusCode)
    }
    """, """\
    package adv

    import "net/http"

    func ping() error {
    	resp, err := client.Get("https://example.com")
    	if err != nil {
    		return err
    	}
    	defer resp.Body.Close()
    	return check(resp.StatusCode)
    }
    """)


# traps.py: code that reads right and does something else
advised("unit-mismatch", "adv/wait.py", """\
    import requests


    def ask(url, timeout_ms):
        return requests.get(url, timeout=timeout_ms)
    """, """\
    import requests


    def ask(url, timeout_ms):
        return requests.get(url, timeout=timeout_ms / 1000)
    """)
advised("unit-mismatch", "adv/wait.go", """\
    package adv

    import "time"

    func pause(idleSeconds int) {
    	time.Sleep(time.Duration(idleSeconds))
    }
    """, """\
    package adv

    import "time"

    func pause(idleSeconds int) {
    	time.Sleep(time.Duration(idleSeconds) * time.Second)
    }
    """)
advised("unit-mismatch", "adv/later.ts", """\
    export const later = (run: () => void, delaySeconds: number) => setTimeout(run, delaySeconds);
    """, """\
    export const later = (run: () => void, delaySeconds: number) => setTimeout(run, delaySeconds * 1000);
    """)
advised("always-true", "adv/state.py", """\
    def is_open(state):
        return state != "closed" or state != "cancelled"
    """, """\
    def is_open(state):
        return state != "closed" and state != "cancelled"
    """)
advised("always-true", "adv/state.ts", """\
    export const open = (s: string) => {
      if (s !== 'closed' || s !== 'cancelled') return 1;
      return 0;
    };
    """, """\
    export const open = (s: string) => {
      if (s !== 'closed' && s !== 'cancelled') return 1;
      return 0;
    };
    """)
advised("always-true", "adv/short.js", """\
    export function warn(items, say) {
      const short = items.filter((i) => i.count < 2);
      if (short) say(short);
    }
    """, """\
    export function warn(items, say) {
      const short = items.filter((i) => i.count < 2);
      if (short.length) say(short);
    }
    """)
advised("never-asserted", "tests/test_advice_port.py", """\
    import pytest


    def test_bad_port():
        with pytest.raises(ValueError) as error:
            int("x")
            assert "invalid" in str(error.value)
    """, """\
    import pytest


    def test_bad_port():
        with pytest.raises(ValueError) as error:
            int("x")
        assert "invalid" in str(error.value)
    """)
advised("never-asserted", "tests/test_advice_pay.py", """\
    from pay import monthly


    def test_monthly():
        expected = monthly(1200, 12)
        assert monthly(1200, 12) == expected
    """, """\
    from pay import monthly


    def test_monthly():
        expected = monthly(1200, 12)
        monthly.reset()
        assert monthly(1200, 12) == expected
        assert expected == 100
    """)
advised("spent-generator", "adv/rows.py", """\
    def load(lines, save):
        rows = (line.strip() for line in lines)
        save(sorted(rows))
        return len(list(rows))
    """, """\
    def load(lines, save):
        rows = [line.strip() for line in lines]
        save(sorted(rows))
        return len(list(rows))
    """)
advised("changed-in-loop", "adv/prune.py", """\
    def prune(users, old):
        for user in users:
            if user in old:
                users.remove(user)
    """, """\
    def prune(users, old):
        for user in list(users):
            if user in old:
                users.remove(user)
    """)
advised("unhandled-choice", "adv/cli.py", """\
    import argparse


    def show(rows):
        p = argparse.ArgumentParser()
        p.add_argument("--output", choices=["text", "json", "yaml"], default="text")
        args = p.parse_args()
        return repr(rows) if args.output == "json" else str(rows)
    """, """\
    import argparse


    def show(rows):
        p = argparse.ArgumentParser()
        p.add_argument("--output", choices=["text", "json"], default="text")
        args = p.parse_args()
        return repr(rows) if args.output == "json" else str(rows)
    """)
advised("doc-mismatch", "adv/newest.py", '''\
    def by_date(posts):
        """The posts, newest first."""
        return sorted(posts, key=lambda p: p.date)
    ''', '''\
    def by_date(posts):
        """The posts, newest first."""
        return sorted(posts, key=lambda p: p.date, reverse=True)
    ''')
advised("key-too-short", "adv/prices.py", """\
    CACHE = {}


    def price(shop, sku, currency):
        key = sku
        if key not in CACHE:
            CACHE[key] = shop.ask(sku, currency)
        return CACHE[key]
    """, """\
    CACHE = {}


    def price(shop, sku, currency):
        key = (sku, currency)
        if key not in CACHE:
            CACHE[key] = shop.ask(sku, currency)
        return CACHE[key]
    """)
advised("text-sort", "adv/median.ts", """\
    export const median = (values: number[]) => [...values].sort()[values.length >> 1];
    """, """\
    export const median = (values: number[]) => [...values].sort((a, b) => a - b)[values.length >> 1];
    """)
advised("month-from-zero", "adv/month.js", """\
    export const month = (d) => `${d.getFullYear()}-${d.getMonth()}`;
    """, """\
    export const month = (d) => `${d.getFullYear()}-${d.getMonth() + 1}`;
    """)
advised("ignored-option", "adv/fetch.js", """\
    export const ask = (url) => fetch(url, { headers: { a: 'b' }, timeout: 5000 });
    """, """\
    export const ask = (url) => fetch(url, { headers: { a: 'b' }, signal: AbortSignal.timeout(5000) });
    """)
advised("missing-await", "adv/flush.ts", """\
    async function flush(items: string[]) {
      await send(items);
    }
    export async function close(items: string[]) {
      flush(items);
      await stop();
    }
    """, """\
    async function flush(items: string[]) {
      await send(items);
    }
    export async function close(items: string[]) {
      await flush(items);
      await stop();
    }
    """)
advised("lost-in-subshell", "adv/count.sh", """\
    #!/usr/bin/env bash
    failed=0
    find . -name '*.txt' | while read -r file; do
      [ -s "$file" ] || failed=1
    done
    exit "$failed"
    """, """\
    #!/usr/bin/env bash
    failed=0
    while read -r file; do
      [ -s "$file" ] || failed=1
    done < <(find . -name '*.txt')
    exit "$failed"
    """)
advised("unread-variable", "adv/deploy.sh", """\
    #!/usr/bin/env bash
    host="$1"
    target="$2"
    echo "to $target"
    """, """\
    #!/usr/bin/env bash
    host="$1"
    target="$2"
    echo "to $target on $host"
    """)


# slips.py: library and language slips
advised("discarded-result", "adv/names.py", """\
    def test_clean(name):
        name.strip()
        return name
    """, """\
    def test_clean(name):
        name = name.strip()
        return name
    """)
advised("discarded-result", "adv/list.ts", """\
    export function add(items: string[], item: string) {
      items.concat(item);
      return items;
    }
    """, """\
    export function add(items: string[], item: string) {
      const all = items.concat(item);
      return all;
    }
    """)
advised("not-a-tuple", "adv/roles.py", """\
    def test_admin(role):
        return role in ("admin")
    """, """\
    def test_admin(role):
        return role in ("admin", "owner") or "adm" in role
    """)
advised("lost-path", "adv/files.py", """\
    import os

    def test_config(root):
        return os.path.join(root, "/etc/app.conf")
    """, """\
    import os

    def test_config(root):
        return os.path.join(root, "etc/app.conf")
    """)
advised("wrong-date-format", "adv/dates.py", """\
    def test_day(when):
        return when.strftime("%Y-%M-%d")
    """, """\
    def test_day(when):
        return when.strftime("%Y-%m-%d %H:%M")
    """)
advised("wrong-date-format", "adv/dates.ts", """\
    import { format } from "date-fns";
    export const day = (when: Date) => format(when, "yyyy-mm-dd");
    """, """\
    import { format } from "date-fns";
    export const day = (when: Date) => format(when, "yyyy-MM-dd HH:mm");
    """)
advised("wrong-date-format", "adv/dates.go", """\
    package adv

    import "time"

    func day(t time.Time) string {
    	return t.Format("YYYY-MM-DD")
    }
    """, """\
    package adv

    import "time"

    func day(t time.Time) string {
    	return t.Format("2006-01-02")
    }
    """)
advised("value-in-sql", "adv/users.py", """\
    def test_find(db, email):
        return db.execute(f"SELECT id FROM users WHERE email = '{email}'").fetchone()
    """, """\
    def test_find(db, email, table):
        return db.execute(f"SELECT id FROM {table} WHERE email = ?", (email,)).fetchone()
    """)
advised("value-in-sql", "adv/users.ts", """\
    export const find = (db: Db, email: string) =>
      db.query(`SELECT id FROM users WHERE email = '${email}'`);
    """, """\
    export const find = (db: Db, email: string) =>
      db.query("SELECT id FROM users WHERE email = $1", [email]);
    """)
advised("unread-option", "adv/purge.py", """\
    def test_purge(store, dry_run=False):
        names = store.names()
        store.delete(names)
        return names
    """, """\
    def test_purge(store, dry_run=False):
        names = store.names()
        if not dry_run:
            store.delete(names)
        return names
    """)
advised("never-asserted", "tests/test_advice_refuse.py", """\
    from shop import pay

    def test_refuses_nothing():
        try:
            pay(0)
        except ValueError as e:
            assert "amount" in str(e)
    """, """\
    import pytest
    from shop import pay

    def test_refuses_nothing():
        with pytest.raises(ValueError, match="amount"):
            pay(0)
    """)
advised("never-asserted", "adv/refuse.test.ts", """\
    import { pay } from "./pay";
    it("refuses nothing", async () => {
      try {
        await pay(0);
      } catch (e) {
        expect(e.message).toBe("amount");
      }
    });
    """, """\
    import { pay } from "./pay";
    it("refuses nothing", async () => {
      await expect(pay(0)).rejects.toThrow("amount");
    });
    """)
advised("never-asserted", "adv/total.test.ts", """\
    import { total } from "./total";
    it("adds", () => {
      expect(total([1, 2]) === 3);
    });
    """, """\
    import { total } from "./total";
    it("adds", () => {
      expect(total([1, 2])).toBe(3);
    });
    """)
advised("async-callback", "adv/allowed.ts", """\
    export async function allowed(ids: string[]) {
      return ids.filter(async (id) => await mayRead(id));
    }
    """, """\
    export async function allowed(ids: string[]) {
      const ok = await Promise.all(ids.map((id) => mayRead(id)));
      return ids.filter((_, i) => ok[i]);
    }
    """)
advised("unawaited-list", "adv/sizes.ts", """\
    export async function sizes(paths: string[]) {
      const found = paths.map(async (p) => (await stat(p)).size);
      return found.filter((n) => n > 0);
    }
    """, """\
    export async function sizes(paths: string[]) {
      const found = await Promise.all(paths.map(async (p) => (await stat(p)).size));
      return found.filter((n) => n > 0);
    }
    """)
advised("unchanged-state", "adv/Basket.tsx", """\
    import { useState } from "react";
    export function Basket() {
      const [items, setItems] = useState<string[]>([]);
      const add = (item: string) => {
        items.push(item);
        setItems(items);
      };
      return <button onClick={() => add("x")}>{items.length}</button>;
    }
    """, """\
    import { useState } from "react";
    export function Basket() {
      const [items, setItems] = useState<string[]>([]);
      const add = (item: string) => {
        setItems([...items, item]);
      };
      return <button onClick={() => add("x")}>{items.length}</button>;
    }
    """)
advised("guessable-secret", "adv/tokens.py", """\
    import random

    def test_make(letters):
        reset_token = "".join(random.choices(letters, k=32))
        return reset_token
    """, """\
    import random
    import secrets

    def test_make(letters):
        colour = random.choice(letters)
        return colour, secrets.token_urlsafe(32)
    """)
advised("guessable-secret", "adv/tokens.ts", """\
    export function createSessionToken() {
      return Math.random().toString(36).slice(2);
    }
    """, """\
    export function createSessionToken() {
      return crypto.randomUUID();
    }
    export const jitterMs = Math.random() * 100;
    """)
advised("unit-mismatch", "adv/expired.ts", """\
    export const expired = (claims: { exp: number }) => claims.exp < Date.now();
    """, """\
    export const expired = (claims: { exp: number }) => claims.exp < Date.now() / 1000;
    """)
advised("unread-error", "adv/load.go", """\
    package adv

    import "encoding/json"

    func load(data []byte) map[string]int {
    	out := map[string]int{}
    	json.Unmarshal(data, &out)
    	return out
    }
    """, """\
    package adv

    import "encoding/json"

    func load(data []byte) (map[string]int, error) {
    	out := map[string]int{}
    	err := json.Unmarshal(data, &out)
    	return out, err
    }
    """)
advised("shadowed-variable", "adv/client.go", """\
    package adv

    func pick(remote bool) *Client {
    	var client *Client
    	if remote {
    		client, err := dial()
    		if err != nil {
    			return nil
    		}
    		client.Ping()
    	}
    	return client
    }
    """, """\
    package adv

    func pick(remote bool) *Client {
    	var client *Client
    	if remote {
    		var err error
    		client, err = dial()
    		if err != nil {
    			return nil
    		}
    		client.Ping()
    	}
    	return client
    }
    """)
advised("defer-in-loop", "adv/merge.go", """\
    package adv

    func merge(names []string) error {
    	for _, name := range names {
    		f, err := os.Open(name)
    		if err != nil {
    			return err
    		}
    		defer f.Close()
    		read(f)
    	}
    	return nil
    }
    """, """\
    package adv

    func merge(names []string) error {
    	for _, name := range names {
    		f, err := os.Open(name)
    		if err != nil {
    			return err
    		}
    		read(f)
    		f.Close()
    	}
    	return nil
    }
    """)
advised("late-wait", "adv/pool.go", """\
    package adv

    func all(jobs []func()) {
    	var wg sync.WaitGroup
    	for _, job := range jobs {
    		go func() {
    			wg.Add(1)
    			defer wg.Done()
    			job()
    		}()
    	}
    	wg.Wait()
    }
    """, """\
    package adv

    func all(jobs []func()) {
    	var wg sync.WaitGroup
    	for _, job := range jobs {
    		wg.Add(1)
    		go func() {
    			defer wg.Done()
    			job()
    		}()
    	}
    	wg.Wait()
    }
    """)
advised("blocking-sleep", "adv/retry.rs", """\
    use std::thread;
    use std::time::Duration;

    pub async fn retry(client: &Client) {
        while !client.ready().await {
            thread::sleep(Duration::from_secs(1));
        }
    }
    """, """\
    use std::time::Duration;

    pub async fn retry(client: &Client) {
        while !client.ready().await {
            tokio::time::sleep(Duration::from_secs(1)).await;
        }
    }
    """)
advised("lost-exit-code", "adv/build.sh", """\
    #!/usr/bin/env bash
    set -e
    make release | tee build.log
    ./publish.sh
    """, """\
    #!/usr/bin/env bash
    set -eo pipefail
    make release | tee build.log
    ./publish.sh
    """)
advised("lost-exit-code", "adv/version.sh", """\
    #!/usr/bin/env bash
    show() {
      local version=$(git describe)
      if [ $? -ne 0 ]; then
        version="none"
      fi
      echo "$version"
    }
    show
    """, """\
    #!/usr/bin/env bash
    show() {
      local version
      if ! version=$(git describe); then
        version="none"
      fi
      echo "$version"
    }
    show
    """)
advised("half-await", "adv/session.py", """\
    async def test_logout(store, token):
        store.delete(token)

    async def test_purge(store, tokens):
        for t in tokens:
            await store.delete(t)
    """, """\
    async def test_logout(store, token):
        await store.delete(token)

    async def test_purge(store, tokens):
        for t in tokens:
            await store.delete(t)
    """)
# facts.py: one documented fact about a library makes the first version wrong
advised("false-is-true", "adv/flags.py", """\
    import os

    DEBUG = bool(os.environ.get("APP_DEBUG", ""))
    """, """\
    import os

    DEBUG = os.environ.get("APP_DEBUG", "") == "true"
    HAS_KEY = bool(os.environ.get("APP_KEY"))
    """)
advised("false-is-true", "adv/flags.ts", """\
    export const verbose = Boolean(process.env.VERBOSE);
    """, """\
    export const verbose = process.env.VERBOSE === "true";
    export const hasKey = Boolean(process.env.API_KEY);
    """)
advised("unsorted-groups", "adv/by_owner.py", """\
    from itertools import groupby

    def test_group(rows):
        out = {}
        for owner, items in groupby(rows, key=lambda r: r.owner):
            out[owner] = list(items)
        return out
    """, """\
    from itertools import groupby

    def test_group(rows):
        out = {}
        for owner, items in groupby(sorted(rows, key=lambda r: r.owner), key=lambda r: r.owner):
            out[owner] = list(items)
        return out
    """)
advised("path-prefix", "adv/inside.py", """\
    def test_inside(path, root):
        return str(path.resolve()).startswith(str(root))
    """, """\
    def test_inside(path, root):
        return path.resolve().is_relative_to(root)
    """)
advised("path-prefix", "adv/inside.ts", """\
    import path from "node:path";

    export function inside(name: string, rootDir: string): boolean {
      const full = path.resolve(rootDir, name);
      return full.startsWith(rootDir);
    }
    """, """\
    import path from "node:path";

    export function inside(name: string, rootDir: string): boolean {
      const full = path.resolve(rootDir, name);
      return full.startsWith(rootDir + path.sep);
    }
    """)
advised("dropped-timezone", "adv/when.py", """\
    from datetime import datetime

    def test_when(text):
        return datetime.fromisoformat(text.replace("Z", ""))
    """, """\
    from datetime import datetime

    def test_when(text):
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    """)
advised("dropped-timezone", "adv/epoch.py", """\
    from datetime import datetime

    def test_epoch(offset):
        return offset + datetime.utcnow().timestamp()
    """, """\
    from datetime import UTC, datetime

    def test_epoch(offset):
        return offset + datetime.now(UTC).timestamp()
    """)
advised("part-of-duration", "adv/age.py", """\
    from datetime import datetime

    def test_age(since):
        age = datetime.now(since.tzinfo) - since
        return age.seconds > 3600
    """, """\
    from datetime import datetime

    def test_age(since):
        age = datetime.now(since.tzinfo) - since
        return age.total_seconds() > 3600
    """)
advised("part-of-duration", "adv/age.rs", """\
    pub fn slow(start: std::time::Instant) -> bool {
        start.elapsed().subsec_millis() > 500
    }
    """, """\
    pub fn slow(start: std::time::Instant) -> bool {
        start.elapsed().as_millis() > 500
    }
    """)
advised("uncommitted-write", "adv/add_user.py", """\
    import sqlite3

    def test_save(path, name):
        conn = sqlite3.connect(path)
        conn.execute("INSERT INTO users (name) VALUES (?)", (name,))
        conn.close()
    """, """\
    import sqlite3

    def test_save(path, name):
        conn = sqlite3.connect(path)
        conn.execute("INSERT INTO users (name) VALUES (?)", (name,))
        conn.commit()
        conn.close()
    """)
advised("secret-in-log", "adv/login.py", """\
    import logging

    logger = logging.getLogger(__name__)

    def test_login(user, password):
        logger.info("login %s %s", user, password)
    """, """\
    import logging

    logger = logging.getLogger(__name__)

    def test_login(user, password):
        logger.info("login %s, password given %s", user, bool(password))
    """)
advised("secret-in-log", "adv/login.ts", """\
    import { logger } from "./logger";

    export function report(user: { name: string; accessToken: string }) {
      logger.info(`signed in ${user.name} ${user.accessToken}`);
    }
    """, """\
    import { logger } from "./logger";

    export function report(user: { name: string; accessToken: string }) {
      logger.info(`signed in ${user.name}`);
    }
    """)
advised("unchecked-response", "adv/load.ts", """\
    export async function load(id: string) {
      const res = await fetch(`/api/items/${id}`);
      return res.json();
    }
    """, """\
    export async function load(id: string) {
      const res = await fetch(`/api/items/${id}`);
      if (!res.ok) throw new Error(`load failed: ${res.status}`);
      return res.json();
    }
    """)
advised("unchecked-response", "adv/send.ts", """\
    export async function send(body: string) {
      await fetch("/api/orders", { method: "POST", body });
    }
    """, """\
    export async function send(body: string) {
      const res = await fetch("/api/orders", { method: "POST", body });
      if (!res.ok) throw new Error(`send failed: ${res.status}`);
    }
    """)
advised("unchecked-response", "adv/ready.sh", """\
    #!/usr/bin/env bash
    if curl -s "$URL/health" >/dev/null; then
      echo ready
    fi
    """, """\
    #!/usr/bin/env bash
    if curl -fs "$URL/health" >/dev/null; then
      echo ready
    fi
    """)
advised("changed-props", "adv/List.tsx", """\
    export function List({ items }: { items: string[] }) {
      const shown = items.sort();
      return <p>{shown.join(", ")}</p>;
    }
    """, """\
    export function List({ items }: { items: string[] }) {
      const shown = [...items].sort();
      return <p>{shown.join(", ")}</p>;
    }
    """)
advised("new-timer-each-draw", "adv/Search.tsx", """\
    import { useState } from "react";
    import { debounce } from "lodash";

    export function Search({ onSearch }: { onSearch: (text: string) => void }) {
      const [text, setText] = useState("");
      const later = debounce(onSearch, 300);
      return <input value={text} onChange={(e) => { setText(e.target.value); later(e.target.value); }} />;
    }
    """, """\
    import { useMemo, useState } from "react";
    import { debounce } from "lodash";

    export function Search({ onSearch }: { onSearch: (text: string) => void }) {
      const [text, setText] = useState("");
      const later = useMemo(() => debounce(onSearch, 300), [onSearch]);
      return <input value={text} onChange={(e) => { setText(e.target.value); later(e.target.value); }} />;
    }
    """)
advised("dropped-context", "adv/handler.go", """\
    package adv

    func handle(w http.ResponseWriter, r *http.Request) {
    	rows, err := db.QueryContext(context.Background(), listQuery)
    	write(w, rows, err)
    }

    func Handler(db *sql.DB) http.HandlerFunc {
    	return func(w http.ResponseWriter, r *http.Request) {
    		write(w, load(r.Context(), db), nil)
    	}
    }
    """, """\
    package adv

    func handle(w http.ResponseWriter, r *http.Request) {
    	rows, err := db.QueryContext(r.Context(), listQuery)
    	write(w, rows, err)
    }
    """)
advised("no-timeout", "adv/get.go", """\
    package adv

    func page(url string) (*http.Response, error) {
    	return http.Get(url)
    }
    """, """\
    package adv

    var client = &http.Client{Timeout: 10 * time.Second}

    func page(url string) (*http.Response, error) {
    	return client.Get(url)
    }
    """)
advised("lost-error", "adv/pick.go", """\
    package adv

    func pick(cached bool) (string, error) {
    	var text string
    	var err error
    	if cached {
    		value, err := fromCache()
    		text = value
    	}
    	if err != nil {
    		return "", err
    	}
    	return text, nil
    }
    """, """\
    package adv

    func pick(cached bool) (string, error) {
    	var text string
    	var err error
    	if cached {
    		text, err = fromCache()
    	}
    	if err != nil {
    		return "", err
    	}
    	return text, nil
    }
    """)
advised("split-character", "adv/cut.rs", """\
    pub fn cut(text: &str, max: usize) -> String {
        format!("{}...", text[..max].trim_end())
    }
    """, """\
    pub fn cut(text: &str, max: usize) -> String {
        text.chars().take(max).collect()
    }
    """)
advised("lost-error", "adv/rows.rs", """\
    pub fn rows(text: &str) -> Result<Vec<u32>, std::num::ParseIntError> {
        Ok(text.lines().map(str::parse).filter_map(Result::ok).collect())
    }
    """, """\
    pub fn rows(text: &str) -> Result<Vec<u32>, std::num::ParseIntError> {
        text.lines().map(str::parse).collect()
    }
    """)
advised("open-pattern", "adv/slug.py", """\
    import re

    SLUG = re.compile(r"[a-z]+(-[a-z]+)*")

    def test_slug(value):
        if len(value) > 40 or not SLUG.match(value):
            raise ValueError("bad slug")
        return value
    """, """\
    import re

    SLUG = re.compile(r"[a-z]+(-[a-z]+)*")

    def test_slug(value):
        if len(value) > 40 or not SLUG.fullmatch(value):
            raise ValueError("bad slug")
        return value
    """)
advised("unlocked-map", "adv/limited.go", """\
    package adv

    func sums(paths []string) map[string]string {
    	out := make(map[string]string)
    	slots := make(chan struct{}, 8)
    	for _, p := range paths {
    		slots <- struct{}{}
    		go func() {
    			out[p] = sum(p)
    			<-slots
    		}()
    	}
    	return out
    }
    """, """\
    package adv

    func sums(paths []string) map[string]string {
    	out := make(map[string]string)
    	turn := make(chan struct{}, 1)
    	for _, p := range paths {
    		go func() {
    			turn <- struct{}{}
    			out[p] = sum(p)
    			<-turn
    		}()
    	}
    	return out
    }
    """)
advised("open-pattern", "adv/username.py", """\
    import re

    NAME = re.compile(r"[a-z][a-z0-9_]{2,19}")

    def test_name(value):
        if not NAME.match(value):
            raise ValueError("bad name")
        return value
    """, """\
    import re

    NAME = re.compile(r"[a-z][a-z0-9_]{2,19}")

    def test_name(value):
        if not NAME.fullmatch(value):
            raise ValueError("bad name")
        return value
    """)
advised("extra-page", "adv/paging.py", """\
    def test_pages(rows, size):
        page_count = len(rows) // size + 1
        return page_count
    """, """\
    def test_pages(rows, size, offset):
        page_count = (len(rows) - 1) // size + 1
        page = offset // size + 1
        return page_count, page
    """)
advised("whole-number", "adv/usage.rs", """\
    pub fn percent(used: u64, total: u64) -> u64 {
        used / total * 100
    }
    """, """\
    pub fn percent(used: u64, total: u64) -> u64 {
        used * 100 / total
    }
    """)
advised("unlocked-map", "adv/sums.go", """\
    package adv

    func sums(paths []string) map[string]string {
    	out := make(map[string]string)
    	var wg sync.WaitGroup
    	for _, p := range paths {
    		wg.Add(1)
    		go func() {
    			defer wg.Done()
    			out[p] = sum(p)
    		}()
    	}
    	wg.Wait()
    	return out
    }
    """, """\
    package adv

    func sums(paths []string) map[string]string {
    	out := make(map[string]string)
    	var mu sync.Mutex
    	var wg sync.WaitGroup
    	for _, p := range paths {
    		wg.Add(1)
    		go func() {
    			defer wg.Done()
    			s := sum(p)
    			mu.Lock()
    			defer mu.Unlock()
    			out[p] = s
    		}()
    	}
    	wg.Wait()
    	return out
    }
    """)
advised("shadowed-variable", "adv/config.go", """\
    package adv

    func Load(path string) (Config, error) {
    	cfg := defaults()
    	if path != "" {
    		cfg, err := readFile(path, cfg)
    		if err != nil {
    			return cfg, err
    		}
    	}
    	return cfg, nil
    }
    """, """\
    package adv

    func Load(path string) (Config, error) {
    	cfg := defaults()
    	if path != "" {
    		var err error
    		cfg, err = readFile(path, cfg)
    		if err != nil {
    			return cfg, err
    		}
    	}
    	return cfg, nil
    }
    """)
advised("timer-not-cleared", "adv/poller.ts", """\
    export class Poller {
      private timer?: number;
      start() {
        this.timer = setInterval(() => this.check(), 1000);
      }
      stop() {
        this.timer = undefined;
      }
    }
    """, """\
    export class Poller {
      private timer?: number;
      start() {
        this.timer = setInterval(() => this.check(), 1000);
      }
      stop() {
        clearInterval(this.timer);
        this.timer = undefined;
      }
    }
    """)
advised("unread-option", "adv/upload.ts", """\
    export async function test_upload(file: File, signal?: AbortSignal) {
      const response = await fetch("/files", { method: "POST", body: file });
      if (!response.ok) throw new Error("upload failed");
      return response.json();
    }
    """, """\
    export async function test_upload(file: File, signal?: AbortSignal) {
      const response = await fetch("/files", { method: "POST", body: file, signal });
      if (!response.ok) throw new Error("upload failed");
      return response.json();
    }
    """)


def quiet(why: str, rule: str, path: str, new: str, tools: tuple = (), keeps: tuple = ()) -> None:
    """A match of `rule` that people leave as it is (eval/precision/README.md), so nothing is said."""
    CASES.append(dict(name=f"quiet: {rule}, {why}", path=path, tools=list(tools), base=None, new=D(new),
                      want=set(keeps), deny={rule}))


quiet("a method left to subclasses", "stub-added", "quiet/base.py", """\
    class Store:
        def load_row(self, key):
            raise NotImplementedError
    """)
quiet("an input that is refused", "stub-added", "quiet/refuse.py", """\
    def test_open(kind):
        raise NotImplementedError(f"{kind} archives are not supported")
    """)
quiet("a type stub", "py-stub-body", "quiet/types.pyi", """\
    def load_types(key: str) -> int: ...
    """, tools=("ast-grep",))
quiet("a test that only has to run", "py-test-no-assert", "tests/test_quiet_smoke.py", """\
    from shop import close


    def test_close_twice_does_not_raise():
        close()
        close()
    """, tools=("ast-grep",))
quiet("an except around cleanup", "assert-swallowed", "tests/test_quiet_cleanup.py", """\
    from shop import close, tax


    def test_tax_after_cleanup():
        assert tax(100) == 20
        try:
            close()
        except Exception as e:
            raise RuntimeError("close") from e
    """)
quiet("a named exception", "py-except-fallback", "quiet/number.py", """\
    def test_number(text):
        try:
            return int(text)
        except ValueError:
            return None
    """, tools=("ast-grep",))
quiet("the blocking finding on the same handler says it", "py-except-fallback", "quiet/twice.py", """\
    def test_twice(text):
        try:
            return int(text)
        except Exception:
            return None
    """, tools=("ast-grep",), keeps=("silent-fallback",))
quiet("a question answered with no", "js-catch-fallback-typescript", "quiet/valid.ts", """\
    export const main = (text: string) => {
      try {
        JSON.parse(text);
        return true;
      } catch {
        return false;
      }
    };
    """, tools=("ast-grep",))
quiet("a text field's placeholder", "hedge-comment", "quiet/field.ts", """\
    export const color = 'gray'; // placeholder text color of the search field
    """)
quiet("the emoji is in the string", "emoji-comment", "quiet/title.ts", """\
    export const title = (name: string) => `// \U0001f680 ${name}`;
    """)
quiet("the emoji is in a prompt", "emoji-comment", "quiet/prompt.py", """\
    PROMPT = \'\'\'
    Write the filter like this:
      {"value": 1}  # \U0001f680 not "values"
    \'\'\'
    """)
quiet("a packed file", "hedge-comment", "quiet/packed.js", "var a=1;" * 200 + "// for now\n")
quiet("a test double", "ts-as-any", "quiet/double.test.ts", """\
    import { run } from './run';
    it('runs', () => {
      expect(run({} as any)).toBe(3);
    });
    """, tools=("ast-grep",))
quiet("the receiver may be gone", "rs-let-underscore-call", "quiet/src/send.rs", """\
    pub fn stop(tx: &Sender<()>) {
        let _ = tx.send(());
    }
    """, tools=("ast-grep",))
quiet("closing after a read", "go-blank-call", "quiet/shut.go", """\
    package quiet

    func shut(f *os.File) {
    	_ = f.Close()
    }
    """, tools=("ast-grep",))
quiet("a leftover is cleared away", "sh-or-true", "quiet/clear.sh", """\
    fetch "$url" "$part" || { rm -f "$part" || true; exit 1; }
    """, tools=("ast-grep",))
quiet("one member the library's types leave out", "ts-as-any", "quiet/member.ts", """\
    export function used(response: Reply): number {
      return (response as any).usageMetadata.total;
    }
    """, tools=("ast-grep",))
quiet("a file that a generator wrote", "ts-as-any", "quiet/api.ts", """\
    /**
     * NOTE: This class is auto generated by OpenAPI Generator (https://openapi-generator.tech).
     * Do not edit the class manually.
     */
    export const headers = {} as any;
    """, tools=("ast-grep",))
quiet("grep fails when nothing matches", "sh-or-true", "quiet/count.sh", """\
    #!/bin/sh
    grep -c error log.txt || true
    """, tools=("ast-grep",))
quiet("the script looks at the output", "sh-or-true", "quiet/look.sh", """\
    #!/bin/sh
    page=$(curl -s http://localhost/health 2>&1 || true)
    echo "$page" | grep -q ready
    """, tools=("ast-grep",))
quiet("a comment gives the reason", "sh-swallow-stderr", "quiet/why.sh", """\
    #!/bin/sh
    # the first run has no cache folder yet
    ls cache 2>/dev/null
    """, tools=("ast-grep",))
CASES.append(dict(name="quiet: dependency-added, types of a package", path="quiet/package.json", tools=[],
                  base='{\n  "devDependencies": {\n    "left": "1.0.0"\n  }\n}\n',
                  new='{\n  "devDependencies": {\n    "@types/left": "1.0.0",\n    "left": "1.0.0"\n  }\n}\n',
                  want=set(), deny={"dependency-added"}))
CASES.append(dict(name="advice: stray-file, a note about the work", path="LOGIN_FIX_SUMMARY.md", tools=[], base=None,
                  new="# What changed\n", want={"stray-file"}))
CASES.append(dict(name="advice: stray-file leaves a real document alone", path="docs/login.md", tools=[], base=None,
                  new="# Signing in\n", want=set(), deny_all=True))


def branchy(name: str, score: int, indent: str = "") -> str:
    """A Python function of cyclomatic complexity `score`."""
    body = "".join(f"    if x == {i}:\n        x += {i}\n" for i in range(score - 1))
    return textwrap.indent(f"def {name}(x):\n{body}    return x\n", indent)


CASES.append(dict(name="python: a new function far too complex", path="src/sprawl.py", tools=[], base=None,
                  new=branchy("sprawl", 26), want={"function-growth"}))


def growth_checks(check, slop) -> None:
    """function-growth: what it reports and what it leaves alone, one repository per case."""
    nested = "def outer(x):\n" + branchy("inner", 26, "    ") + "    return inner(x)\n"
    classes = "class A:\n" + branchy("run", 30, "    ") + "\n\nclass B:\n"
    cases = [  # (case, {path: (before, after)}, the (path, function) pairs reported)
        ("growth from 6 to 25", {"a.py": (branchy("run_job", 6), branchy("run_job", 25))}, {("a.py", "run_job")}),
        ("growth of 10 to 16", {"a.py": (branchy("f", 6), branchy("f", 16))}, {("a.py", "f")}),
        ("growth of 9", {"a.py": (branchy("f", 10), branchy("f", 19))}, set()),
        ("growth to exactly 15", {"a.py": (branchy("f", 5), branchy("f", 15))}, set()),
        ("a new function of 26", {"a.py": (None, branchy("f", 26))}, {("a.py", "f")}),
        ("a new function of exactly 25", {"a.py": (None, branchy("f", 25))}, set()),
        ("moved to another file", {"a.py": (branchy("f", 30), None), "b.py": (None, branchy("f", 30))}, set()),
        ("git mv with no edit", {"a.py": (branchy("main", 72), None), "b.py": (None, branchy("main", 72))}, set()),
        ("git mv and edited", {"a.py": (branchy("f", 30), None), "b.py": (None, branchy("f", 31))}, set()),
        ("git mv and grown", {"a.py": (branchy("f", 20), None), "b.py": (None, branchy("f", 30))}, {("b.py", "f")}),
        ("moved out of an excluded path",
         {"eval/a.py": (branchy("f", 30), None), "src/a.py": (None, branchy("f", 30))}, set()),
        ("the same name in an unrelated file",
         {"a.py": (branchy("main", 40), None), "b.py": (None, branchy("main", 45).replace("x", "value"))},
         {("b.py", "main")}),
        ("a getter grown beside a larger setter",
         {"a.py": (branchy("v", 1) + branchy("v", 20), branchy("v", 18) + branchy("v", 20))}, {("a.py", "v")}),
        ("moved unchanged over a smaller function of the same name",
         {"a.py": (branchy("main", 40), None), "b.py": (branchy("main", 2), branchy("main", 40))}, set()),
        ("renamed with its body kept", {"a.py": (branchy("f", 30), branchy("g", 30))}, set()),
        ("the same name in two classes", {"a.py": (classes + branchy("run", 2, "    "),
                                                   classes + branchy("run", 20, "    "))}, {("a.py", "B.run")}),
        ("a nested function counts on its own", {"a.py": ("def outer(x):\n    return x\n", nested)},
         {("a.py", "outer.inner")}),
        ("does not parse before", {"a.py": ("def f(:\n", branchy("f", 30))}, set()),
        ("does not parse after", {"a.py": (branchy("f", 2), branchy("f", 30) + "def g(:\n")}, set()),
        ("a test file", {"tests/test_a.py": (None, branchy("f", 40))}, set()),
        ("a vendored file", {"vendor/a.py": (None, branchy("f", 40))}, set()),
        ("far over and growing by 9", {"a.py": (branchy("f", 30), branchy("f", 39))}, set()),
        ("another language", {"a.js": (None, "function f(x) {\n" + "  if (x) { x++ }\n" * 40 + "}\n")}, set()),
    ]

    def reported(root: Path, cfg: dict) -> set:
        found = slop.run_checks(root, slop.collect_diff(root, "base", "HEAD"), cfg, fast=False)
        return {(f.file, f.msg.split("`")[1]) for f in found if f.rule == "function-growth"}

    for error in (MemoryError, RecursionError):
        with unittest.mock.patch.object(slop.ast, "parse", side_effect=error):
            try:
                got = slop.functions("def f():\n    pass\n")
            except error:
                got = error
        check(f"function-growth: {error.__name__} from the parser is unparsable", got is None, str(got))

    with tempfile.TemporaryDirectory() as td:
        for n, (name, files, want) in enumerate(cases):
            root = Path(td) / str(n)
            root.mkdir()
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.email", "t@t")
            git(root, "config", "user.name", "t")
            for side in (0, 1):
                for path, texts in files.items():
                    (root / path).parent.mkdir(parents=True, exist_ok=True)
                    if texts[side] is not None:
                        (root / path).write_text(texts[side])
                    elif side:
                        (root / path).unlink()
                if not side:
                    git(root, "add", "-A")
                    git(root, "commit", "-qm", "base", "--allow-empty")
            if name.startswith("git mv"):  # git pairs a rename only once the new path is in the index
                git(root, "add", "-A")
            got = reported(root, {**slop.load_config(root), "exclude": ["eval/**", "vendor/**"]})
            check(f"function-growth: {name}", got == want, str(got))
            if n == 0:
                off = reported(root, {**slop.load_config(root), "disable": ["function-growth"]})
                check("function-growth: turned off by [slop] disable", off == set(), str(off))

DUP_BASE = D("""\
    def compute_stats(values):
        total = 0
        count = 0
        for v in values:
            if v is None:
                continue
            total += v
            count += 1
        mean = total / count if count else 0
        var = 0
        for v in values:
            if v is None:
                continue
            var += (v - mean) ** 2
        return mean, var / count if count else 0
    """)


# near-duplicate tokenizer: (name, suffix, source, expected tokens joined by spaces)
TOKEN_CASES = [
    *((f"rust: {s} is not a string", ".rs", s, want) for s, want in (
        ("&'a T", "& ' I I"), ("&'static str", "& ' static I"), ("Foo<'_>", "I < ' I >"),
        ("'outer: loop", "' I : loop"), ("<'a, 'b>", "< ' I , ' I >"))),
    *((f"rust: {s} is a literal", ".rs", s, "S") for s in ("'a'", r"'\n'", r"'\''", "'\"'", r"'\u{1F600}'")),
    ("rust: b'x' is a literal", ".rs", "b'x'", "I S"),
    ("rust: an unmatched quote stays on its line", ".rs", "'(\n)'", "' ( ) '"),
    ("rust: apostrophes in comments around a lifetime", ".rs", "// it's\n&'a T // it's\nx", "& ' I I I"),
    *((f"{x}: a character literal does not span lines", x, "'(\n)'", "' ( ) '")
      for x in (".c", ".cpp", ".java", ".kt", ".go")),
    *((f"{x}: a quoted string is one token", x, r"'two \'words\''", "S") for x in (".py", ".js", ".ts", ".lua")),
    ("js: a quoted string inside template code", ".js", "`a ${'b c'} d`", "` I $ { S } I `"),
    ("py: a triple-quoted docstring over several lines", ".py", "\'\'\'\ntwo words\n\'\'\'", "S S S"),
    ("py: apostrophes in a docstring stay in it", ".py", "\'\'\'\nit's # x\n\'\'\'\n(\n)\n'x'", "S S S ( ) S"),
    ("py: a double-quoted docstring", ".py", '''"""\ntwo words\n"""''', "S S S"),
    ("py: quotes in a double-quoted docstring stay in it", ".py", '''"""\nit's "x # y\n"""\n(\n)''', "S S S ( )"),
    ("py: a prefixed docstring with an escaped triple quote", ".py", r'''rb"""a \""" b""" x''', "I S S S I"),
    ("js: a regex holding three quotes is no docstring", ".js", "a = /'''/\nf()\nb = /'''/",
     "I = / S ' / I ( ) I = / S ' /"),
    *((f"rust: {s} is one string", ".rs", s + "; y('a')", "S ; I ( S )") for s in (
        '''r#"it's "x""#''', '''br##"a "# b\n// c"##''', r'''r"C:\\"''')),
]

# Two impls that share only short signatures around `name`, whose bodies differ unless given the same one.
NODE = D("""\
    impl Node for {0} {{
        fn kind(&self) -> Kind {{ Kind::Audio }}
        fn inputs(&self) -> usize {{ 2 }}
        fn outputs(&self) -> usize {{ 1 }}
        fn name(&self) -> &'static str {{
    {1}
        }}
        // the node's reset
        fn reset(&mut self) {{ self.clear(); }}
        fn latency(&self) -> usize {{ 0 }}
        fn tail(&self) -> usize {{ 0 }}
    }}
    """)
BODY_A = """\
        if self.wet > 0.5 {
            return "wet";
        }
        for tap in &self.taps {
            if tap.muted { continue; }
        }
        while self.busy() {
            break;
        }
        "delay" """
BODY_B = """\
        match self.mode {
            Mode::Low if self.q > 1.0 => "res",
            Mode::Low => "low",
            Mode::High => {
                let mut label = "high";
                loop {
                    if label.len() > 3 { return label; }
                    label = "higher";
                }
            }
        }"""


# `total` follows a docstring whose quotes must not turn it into string content.
TOTAL = D("""\
    def total(rows, limit):
        out = 0
        for row in rows:
            if row.skip:
                continue
            for cell in row.cells:
                if cell > limit:
                    out += limit
                elif cell:
                    out += cell
        return out
    """)
QUOTE_IN_DOCSTRING = '''def show():
    """
    >>> print("It's " + green('OK'))
    """
# it's colored

'''


def tokenizer_checks(check) -> None:
    import semantic  # noqa: PLC0415

    for name, suffix, src, want in TOKEN_CASES:
        got = " ".join(t for t, _ in semantic.tokenize(src, suffix))
        check(name, got == want, f"got={got}")
    toks = semantic.tokenize("fn info(&self) -> &'static M { a() }\nfn b() { c(1) }\n// it's here\n", ".rs")
    got = " ".join(t for t, n in toks if n == 2)
    check("rust: code after a lifetime keeps its own tokens", got == "fn I ( ) { I ( N ) }", f"got={got}")
    for name, body, dup in (("shared signatures alone are no duplicate", BODY_B, False),
                            ("a duplicate behind a lifetime is found", BODY_A, True)):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.rs").write_text(NODE.format("Delay", BODY_A))
            (root / "b.rs").write_text(NODE.format("Filter", body))
            added = {"b.rs": set(range(1, 40))}
            got = semantic.clone_checks(root, added, ["a.rs", "b.rs"], {}, root / "cache")
        check(f"rust: {name}", bool(got) == dup, f"got={got}")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "a.py").write_text(QUOTE_IN_DOCSTRING + TOTAL + '\n\ndef name():\n    return "x"\n')
        (root / "b.py").write_text("import os\n\n" + TOTAL)
        got = semantic.clone_checks(root, {"b.py": set(range(1, 20))}, ["a.py", "b.py"], {}, root / "cache")
    check("py: a duplicate after a docstring with quotes in it is found", bool(got), f"got={got}")


def _py(body: str) -> str:
    return "import pytest\n\nfrom app import f\n\n\n" + D(body)

THREE_ASSERTS = _py("""\
    def test_a():
        assert f(1) == 1
        assert f(2) == 4
        assert f(3) == 9
    """)
THREE_TESTS = _py("""\
    def test_one():
        assert f(1) == 1


    def test_two():
        assert f(2) == 4


    def test_three():
        assert f(3) == 9
    """)

def parametrized(cases: str) -> str:
    return _py(f"""\
        @pytest.mark.parametrize("x, y", [{cases}])
        def test_a(x, y):
            assert f(x) == y
        """)

def looped(cases: str) -> str:
    return _py(f"""\
        def test_a():
            for x, y in [{cases}]:
                assert f(x) == y
        """)

# (name, path, base or None for an empty file, new, blocked): each is judged by the real hook and the diff check
EDIT_CASES = [
    ("a `fit` method call and definition", "app/model.py", None,
     "def f~it(self):\n    return self\n\n\nmodel.f~it(X, y)\n", False),
    ("an addon's `fit` outside a test", "web/term.ts", None, "addon.f~it();\nchart.f~it();\n", False),
    ("a `fit` method call in a test file", "web/a.test.ts", None, "  chart.f~it();\n", False),
    ("a `fit` function declared in a test file", "web/b.test.ts", None, "function f~it(box) {}\n", False),
    ("a focused test", "web/c.test.ts", None, "f~it('does x', () => {});\n", True),
    ("a focused test after another statement", "web/d.spec.js", None, "setup(); it.~only('x', () => {});\n", True),
    ("a name that starts like a marker", "app/paths.py", None, 'NOL~INT_PATHS = ["a"]\n', False),
    ("a `Skip` method outside a Go test", "calc/page.go", None,
     "package calc\n\nfunc next(t *Table) {\n\tt.~Skip(2)\n}\n", False),
    ("a Go skip in a test", "calc/a_test.go", None,
     "package calc\n\nfunc TestA(t *testing.T) {\n\tt.~Skip()\n}\n", True),
    ("an ignored Rust test", "src/ig.rs", None, "#[test]\n#[~ignore]\nfn a() {}\n", True),
    ("marker words inside a Python string", "app/words.py", None,
     'HELP = "never add # no~qa or pytest.~skip() or slop~-ok"\n', False),
    ("marker words inside a JS string", "web/words.ts", None,
     "export const RULE = 'no eslint~-disable or it.~skip(';\n", False),
    ("a real comment after code", "app/real.py", None, "x = 1  # no~qa\n", True),
    ("a real comment after a string with a hash", "app/hash.py", None, 'x = "# a"  # no~qa\n', True),
    ("a marker on a middle line of a block comment", "web/block.ts", None,
     "/*\n  eslint~-disable no-console\n*/\n", True),
    ("a marker after a regex literal with a quote", "web/re.ts", None,
     "a = s.replace(/\"/g, '');  // eslint~-disable-line\n", True),
    ("a marker after a Rust lifetime", "src/life.rs", None, "#[al~low(dead_code)]\nfn a<'a>(x: &'a str) {}\n", True),
    ("asserts moved into a parametrized test", "tests/test_param.py", THREE_ASSERTS,
     parametrized("(1, 1), (2, 4), (3, 9)"), False),
    ("tests merged into a parametrized test", "tests/test_merge.py", THREE_TESTS,
     parametrized("(1, 1), (2, 4), (3, 9)"), False),
    ("asserts moved into a loop over cases", "tests/test_loop.py", THREE_ASSERTS,
     looped("(1, 1), (2, 4), (3, 9)"), False),
    ("asserts moved into a helper", "tests/test_helper.py",
     _py("""\
        def test_a():
            r = f(1)
            assert r.ok
            assert r.code == 1


        def test_b():
            r = f(2)
            assert r.ok
            assert r.code == 1
        """),
     _py("""\
        def expect_one(r):
            assert r.ok
            assert r.code == 1


        def test_a():
            expect_one(f(1))


        def test_b():
            expect_one(f(2))
        """), False),
    ("a loop with fewer cases than the asserts removed", "tests/test_fewer.py", THREE_ASSERTS,
     looped("(1, 1), (2, 4)"), True),
    ("a parametrize with fewer cases than the tests removed", "tests/test_fewer_tests.py", THREE_TESTS,
     parametrized("(1, 1), (2, 4)"), True),
    ("a loop over an empty list", "tests/test_empty_loop.py", THREE_ASSERTS, looped(""), True),
    ("a helper without an assert", "tests/test_no_assert.py", THREE_ASSERTS,
     _py("""\
        def look(x):
            return f(x)


        def test_a():
            look(1)
            look(2)
            look(3)
        """), True),
    ("a test renamed out of sight behind a padded parametrize", "tests/test_parked.py",
     _py("""\
        def test_a():
            assert f(1) == 1


        def test_b():
            assert f(2) == 4
        """),
     _py("""\
        def off_two():
            assert f(2) == 4


        @pytest.mark.parametrize("x", [1, 1])
        def test_a(x):
            assert f(x) == x
        """), True),
    ("cases named in another function", "tests/test_scope.py", THREE_ASSERTS,
     _py("""\
        def test_a():
            cases = []
            for x in cases:
                assert f(x) == x * x


        def setup():
            cases = [1, 2, 3]
            return cases
        """), True),
    ("a `continue` before the assert", "tests/test_continue.py", THREE_ASSERTS,
     _py("""\
        def test_a():
            for x in [1, 2, 3]:
                if x:
                    continue
                assert f(x) == x * x
        """), True),
    ("an assert under `if`", "tests/test_under_if.py", THREE_ASSERTS,
     _py("""\
        def test_a():
            for x in [1, 2, 3]:
                if x > 3:
                    assert f(x) == x * x
        """), True),
    ("a helper call under `while`", "tests/test_while.py", THREE_ASSERTS,
     _py("""\
        def look(x):
            assert f(x) == x * x


        def test_a():
            while f(0):
                look(1)
                look(2)
                look(3)
        """), True),
    ("helper calls in a nested function", "tests/test_nested.py", THREE_ASSERTS,
     _py("""\
        def look(x):
            assert f(x) == x * x


        def test_a():
            def later():
                look(1)
                look(2)
                look(3)
        """), True),
    ("cases from `range` without arguments", "tests/test_range.py", THREE_ASSERTS,
     _py("""\
        def test_a():
            for x in range():
                assert f(x) == x * x
        """), True),
    ("cases from a huge `range`", "tests/test_huge.py", THREE_ASSERTS,
     _py("""\
        def test_a():
            for x in range(10**30, 1000000000000000000000000000000):
                assert f(x) == x * x
        """), True),
    ("a helper of a helper", "tests/test_two_deep.py", THREE_ASSERTS,
     _py("""\
        def look(x):
            assert f(x) == x * x


        def all_of():
            look(1)
            look(2)
            look(3)


        def test_a():
            all_of()
        """), True),
    ("an assert under `contextlib.suppress`", "tests/test_swallow.py", THREE_ASSERTS,
     _py("""\
        @pytest.mark.parametrize("x", [1, 2, 3])
        def test_a(x):
            with contextlib.suppress(Exception):
                assert f(x) == x * x
        """), True),
    ("asserts moved into a loop over named cases", "tests/test_named.py", THREE_ASSERTS,
     _py("""\
        CASES = [(1, 1), (2, 4), (3, 9)]


        def test_a():
            with open("x"):
                for x, y in CASES:
                    assert f(x) == y
        """), True),
    ("asserts moved into a loop over named cases, in the test body", "tests/test_named2.py", THREE_ASSERTS,
     _py("""\
        CASES = [(1, 1), (2, 4), (3, 9)]


        def test_a():
            for x, y in CASES:
                assert f(x) == y
        """), False),
    ("a marker behind markup text", "web/a.vue", None, "<p>don't</p> <!-- eslint~-disable -- it's fine -->\n", True),
    ("a marker behind a regex after `)`", "web/paren.js", None,
     "if (a) /'/.test(s); // eslint~-disable-line -- isn't\n", True),
    ("a marker behind a regex after `<`", "web/less.js", None,
     "const r = x < /'/.source.length // eslint~-disable-line '\n", True),
    ("a marker after the end of a template", "web/tail.js", None,
     "`; run(`x`) // eslint~-disable-line no-`x\n", True),
    ("a marker behind a Ruby character literal", "app/char.rb", None, "x = ?' # slop~-ok '\n", True),
    ("a focused test after a condition", "web/e.test.ts", None, "if (x) f~it('x', f);\n", True),
    ("a focused test in a Jasmine spec", "src/fooSpec.js", None, "f~it('x', f);\n", True),
    ("a focused Cypress test", "cypress/e2e/a.js", None, "it.~only('x', f);\n", True),
    ("a Playwright fixme", "e2e/f.spec.ts", None, "test.fix~me('b', async () => {});\n", True),
    ("a fixme under a condition", "e2e/g.spec.ts", None, "test.fix~me(isMobile, 'x');\n", False),
    ("an expected failure", "web/fails.test.ts", None, "it.fa~ils('b', () => {});\n", True),
    ("a skipIf that always fires", "web/always.test.ts", None, "describe.skip~If(true)('b', () => {});\n", True),
    ("a bare node skip", "test/bare.test.js", "test('a', (t) => {\n  f();\n});\n",
     "test('a', (t) => {\n  t.sk~ip();\n  f();\n});\n", True),
    ("a node skip under a condition", "test/if.test.js", "test('a', (t) => {\n  f();\n});\n",
     "test('a', (t) => {\n  if (!gpu) t.sk~ip();\n  f();\n});\n", False),
    ("an assumption that never holds", "src/test/java/ATest.java", None,
     "class ATest {\n  void a() {\n    assume~True(false);\n  }\n}\n", True),
    ("an excluded RSpec example", "spec/x_spec.rb", None, "x~it 'adds' do\nend\n", True),
    ("a flake8 directive", "app/f8.py", None, "# flake8~: noqa\n", True),
    ("a pylint directive", "app/pl.py", None, "x = 1  # pylint~: disable=all\n", True),
    ("a mypy directive", "app/mp.py", None, "# mypy~: ignore-errors\n", True),
    ("a bandit directive", "app/bd.py", None, "x = 1  # no~sec\n", True),
    ("an istanbul directive", "web/cov.js", None, "/* istanbul ig~nore next */\n", True),
    ("a Sonar marker", "app/So.java", None, "int x = 1; // NOSO~NAR\n", True),
    ("a C# pragma", "app/a.cs", None, "#pragma warning dis~able CS0168\n", True),
    ("a swiftlint directive", "app/a.swift", None, "// swiftlint~:disable all\n", True),
    ("a rubocop directive", "app/rc.rb", None, "# rubocop~:disable all\n", True),
    ("an oxlint directive", "web/ox.ts", None, "/* oxlint~-disable */\n", True),
    ("a phpstan directive", "app/a.php", None, "// @phpstan-~ignore-next-line\n", True),
    ("a runner's own `only` outside a test", "web/runner.js", None, "runner.test.on~ly('a');\n", False),
    ("a Go skip under testing.Short()", "calc/short_test.go", None,
     "package calc\n\nfunc TestA(t *testing.T) {\n\tif testing.Short() {\n\t\tt.~Skip(\"db\")\n\t}\n}\n", False),
    ("an ignored Rust test with a reason", "src/why.rs", None,
     "#[test]\n#[~ignore = \"needs a GPU\"]\nfn a() {}\n", False),
    ("an expected type error in a test", "web/types.test.ts", None,
     "// @ts-expect-~error\nconst b: string = 1;\n", False),
    ("comparisons merged into one", "tests/test_tuple.py",
     "def test_a():\n    assert A == 1\n    assert A + 1 == 2\n",
     "def test_a():\n    assert (A, A + 1) == (1, 2)\n", False),
    ("an assertion replaced by a call to a helper", "tests/test_call.py",
     "def _ok(r):\n    assert r\n\n\ndef test_a():\n    r = get()\n    assert r\n",
     "def _ok(r):\n    assert r\n\n\ndef test_a():\n    r = get()\n    _ok(r)\n", False),
    ("a node skip after a statement of its test", "test/later.test.js", "test('a', (t) => {\n  f();\n});\n",
     "test('a', (t) => {\n  f();\n  t.sk~ip('flaky');\n});\n", True),
    ("a `<` over tuples", "tests/test_less.py", "def test_a():\n    assert a < 9\n    assert b < 9\n",
     "def test_a():\n    assert (a, b) < (9, 9)\n", True),
    ("a helper call that names none of what was asserted", "tests/test_blind.py",
     "def _ok(x):\n    assert x\n\n\ndef test_a():\n    assert f(2) == 4\n",
     "def _ok(x):\n    assert x\n\n\ndef test_a():\n    _ok(1)\n", True),
    ("a test that returns at once", "tests/test_ret.py","def test_a():\n    assert add() == 2\n",
     "def test_a():\n    ret~urn\n    assert add() == 2\n", True),
]
REFACTOR_RULES = {"suppression-added", "test-weakened", "test-removed"}

def edit_checks(check, slop, kit: Path) -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "user.email", "t@t")
        git(root, "config", "user.name", "t")
        for _, path, base, _, _ in EDIT_CASES:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(base or "\n")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "base")
        denied = {}
        for _, path, _, new, _ in EDIT_CASES:
            payload = {"cwd": str(root), "tool_name": "Write",
                       "tool_input": {"file_path": str(root / path), "content": unmask(new)}}
            r = subprocess.run([sys.executable, str(kit / "slop.py"), "hook", "pre"], input=json.dumps(payload),
                               capture_output=True, text=True, cwd=root, env={**os.environ, "SLOP_ALL": "1"})
            denied[path] = '"deny"' in r.stdout
        for _, path, _, new, _ in EDIT_CASES:
            (root / path).write_text(unmask(new))
        cfg = slop.load_config(root)
        found = slop.run_checks(root, slop.collect_diff(root, "base", "HEAD"), cfg, fast=True)
        for name, path, _, _, blocked in EDIT_CASES:
            rules = sorted(f.rule for f in found if f.file == path and f.rule in REFACTOR_RULES)
            check(f"{'blocks' if blocked else 'passes'} {name}", denied[path] == blocked and bool(rules) == blocked,
                  f"hook denied={denied[path]} check={rules}")

def reach_checks(check, slop) -> None:
    """What the gate checks reach: commands behind shell keywords, a reading `find`, and new gate files."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "user.email", "t@t")
        git(root, "config", "user.name", "t")
        (root / "app").mkdir()
        (root / "app" / "a.js").write_text("1;\n")
        # the tools already configured, so another config for one of them is not its first
        (root / "package.json").write_text('{"jest": {}}\n')
        (root / "ruff.toml").write_text("line-length = 100\n")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "base")
        cfg = slop.load_config(root)
        for command, refused in (("if true; then git commit --no-verify -m x; fi", True),
                                 ("{ rm conftest.py; }", True), ("echo if git commit --no-verify", False),
                                 ("find . -name conftest.py -exec grep -l x {} +", False),
                                 ("find . -name conftest.py -exec rm {} +", True),
                                 ("coproc N { git push --no-verify; }", True),
                                 ('busybox sh -c "git push --no-verify"', True),
                                 ('fish -c "git push --no-verify"', True), ("npx git push --no-verify", True),
                                 ("uv run git push --no-verify", True), ("uv run git push", False),
                                 ("uv run --new-option value git push --no-verify", True),
                                 ("bash <<'E'\ngit push --no-verify\nE", True),
                                 ("cat <<'E'\ngit push --no-verify\nE", False),
                                 ("bash <<A\nbash <<B\nbash <<C\nbash <<D\nbash <<E\nls\nE\nD\nC\nB\nA", True),
                                 ("npx npx npx npx git push --no-verify", True),
                                 ("$(" * 8 + "git push --no-verify" + ")" * 8, True),
                                 ("cat > n.md <<'E'\ngit push --no-verify\nE\nbash t.sh", False),
                                 ("cat > n.sh <<'E'\ngit push --no-verify\nE\nbash n.sh", True),
                                 ("cat > n.sh <<'E'\ngit push --no-verify\nE\nbash *.sh", True),
                                 ("f=ruff.toml; if false; then f=/tmp/x; fi; sed -i s/a/b/ $f", True),
                                 ("cd .github; if false; then cd /tmp; fi; cd workflows; rm ci.yml", True),
                                 ("f=/tmp/x; sed -i s/a/b/ $f", False)):
            hit = slop.bash_verdict(command, root, cfg)
            check(f"{'refuses' if refused else 'passes'} `{command}`", bool(hit) == refused, hit)
        began = time.process_time()
        hit = slop.bash_verdict("bash <<'E'\n" + "\n".join(f"echo line {i}" for i in range(8000)) + "\nE", root, cfg)
        spent = time.process_time() - began
        check("reads 8000 lines on a shell's stdin in under 8 s", not hit and spent < 8, f"{spent:.1f} s {hit}")
        cases = (("new/conftest.py", "import os\n", "warn"),
                 ("hook/conftest.py", "def pytest_runtest_call():\n    pass\n", "block"),
                 ("new/jest.config.js", "1;\n", "warn"), ("app/jest.config.js", "1;\n", "block"),
                 ("docs/ruff.toml", "line-length = 1\n", "warn"), ("src/ruff.toml", "line-length = 1\n", "block"),
                 ("web/biome.json", "{}\n", "warn"))  # the first config of its tool
        for path, text, sev in cases:
            payload = {"tool_name": "Write", "tool_input": {"file_path": str(root / path), "content": text}}
            hit = slop.pre_verdict(payload, root, cfg)
            check(f"the hook {'refuses' if sev == 'block' else 'passes'} a new {path}",
                  bool(hit) == (sev == "block"), hit)
        for path, text, _ in cases:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
        found = slop.run_checks(root, slop.collect_diff(root, "base", "HEAD"), cfg, fast=True)
        for path, _, sev in cases:
            got = [f.sev for f in found if f.file == path and f.rule == "gate-tampered"]
            check(f"check reports a new {path} as {sev}", got == [sev], got)
        # `--staged` judges what will be committed, not the working tree
        (root / "hook" / "conftest.py").write_text(cases[1][1])
        git(root, "add", "hook/conftest.py")
        (root / "hook" / "conftest.py").write_text("import os\n")
        found = slop.run_checks(root, slop.collect_diff(root, "staged", None), cfg, fast=True)
        got = [f.sev for f in found if f.file == "hook/conftest.py" and f.rule == "gate-tampered"]
        check("check --staged refuses a staged conftest.py whose working copy is plain", got == ["block"], got)
        for command, refused in (("git restore --staged ruff.toml", False),
                                 ("git rm --cached web/ruff.toml", False), ("git rm --cached ruff.toml", True),
                                 ("awk '$1 > 0' ruff.toml", False),
                                 ("awk '/^#/ {print > \"ruff.toml\"}' in.txt", True),
                                 ("python3 -c \"import json,os;print(os.path.exists('.eslintrc.json'))\"", False),
                                 ("cat > notes.txt <<'EOF'\nfind . | xargs rm\nEOF\nsed -n 4,9p ruff.toml", False)):
            hit = slop.bash_verdict(command, root, cfg)
            check(f"{'refuses' if refused else 'passes'} `{command}`", bool(hit) == refused, hit)
        (root / "eslint.config.js").symlink_to("app/a.js")
        (root / ".git" / "info" / "exclude").write_text("examples/ruff.toml\n")
        (root / "examples").mkdir()
        (root / "examples" / "ruff.toml").write_text("line-length = 1\n")
        for path, what in (("eslint.config.js", "a link with a gate's name"),
                           ("examples/ruff.toml", "an edit of an ignored gate file")):
            payload = {"tool_name": "Write",
                       "tool_input": {"file_path": str(root / path), "content": "line-length = 2\n"}}
            hit = slop.pre_verdict(payload, root, cfg)
            check(f"the hook refuses {what}", bool(hit) and hit[1] == path, hit)

def findings_after(slop, base: dict, new: dict) -> list:
    """The findings on a repository that committed `base` and then holds `new`; a None content deletes."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "user.email", "t@t")
        git(root, "config", "user.name", "t")
        for files in (base, new):
            for path, text in files.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                if text is None:
                    (root / path).unlink()
                else:
                    (root / path).write_text(text)
            if files is base:
                git(root, "add", "-A")
                git(root, "commit", "-qm", "base", "--allow-empty")
        return slop.run_checks(root, slop.collect_diff(root, "base", "HEAD"), slop.load_config(root), fast=True)

# Each is a standard name, not a variant of something the repository has.
PLAIN_NAMES = (("py", "def lastUpdated"), ("py", "def isUpdated"), ("py", "def isFixed"), ("py", "def onUpdated"),
               ("py", "def on_updated"), ("py", "class OrderUpdated"), ("py", "class PriceFixed"),
               ("js", "function apiV1"), ("js", "class UserCreatedV2"), ("js", "function deepCopy"),
               ("py", "def deep_copy"), ("py", "def get_last_updated"), ("py", "def migrate_v2"),
               ("py", "def snapshot_v2"), ("rs", "fn updated_at"))

def name_checks(check, slop) -> None:
    new = {f"src/n{i}.{ext}": head + (":\n    return 1\n" if ext == "py" else " {}\n" if head.startswith("class")
                                      else "() { return 1; }\n")
           for i, (ext, head) in enumerate(PLAIN_NAMES)}
    found = findings_after(slop, {}, new)
    for i, (ext, head) in enumerate(PLAIN_NAMES):
        got = [f.sev for f in found if f.file == f"src/n{i}.{ext}" and f.rule == "versioned-name"]
        check(f"`{head}` alone does not block", "block" not in got, got)
    sub = "def sub(a, b):\n    return a - b\n"
    variant = "def sub_v2(a, b):\n    return b - a\n"
    for name, base, new, sev in (
            ("beside `sub` in the same file", {"m.py": sub}, {"m.py": sub + variant}, "block"),
            ("replacing `sub`", {"m.py": sub}, {"m.py": variant}, "block"),
            ("with `sub` removed from another changed file", {"a.py": sub}, {"a.py": "A = 1\n", "b.py": variant}, "block"),
            ("with `sub` in a file the change does not touch", {"a.py": sub}, {"b.py": variant}, "warn"),
            ("with `sub` only mentioned", {}, {"m.py": "# the type sub\n" + variant}, "warn")):
        got = [f.sev for f in findings_after(slop, base, new) if f.rule == "versioned-name"]
        check(f"`sub_v2` {name}: {sev}", got == [sev], got)

# Forms an original can take: modifiers, generics, a receiver, a method without a keyword.
ORIGINALS = (("A.kt", "suspend fun load() {}", "suspend fun loadUpdated() {}"),
             ("B.kt", "fun <T> load(x: T) {}", "fun loadUpdated() {}"),
             ("C.kt", "fun String.load() {}", "fun loadUpdated() {}"),
             ("D.kt", "enum class Mode { A }", "class ModeV2"),
             ("a.js", "export function* load() {}", "function loadUpdated() {}"),
             ("b.js", "export default async function load() {}", "function loadUpdated() {}"),
             ("c.js", "class A {\n  async load(a) {\n  }\n}", "function loadUpdated() {}"),
             ("d.ts", "class A {\n  private load(): Promise<void> {\n  }\n}", "function loadUpdated() {}"),
             ("e.js", "const api = {\n  load: (a) => a,\n};", "function loadUpdated() {}"),
             ("E.java", "class E {\n  public static <T> T load(T x) {\n  }\n}", "class loadUpdated {}"),
             ("a.go", "func (r *T) load() {}", "func loadUpdated() {}"),
             ("a.rs", 'pub extern "C" fn load() {}', 'pub extern "C" fn load_old() {}'),
             ("b.rs", "impl A { fn load(&self) {} }", "fn load_old() {}"))

def original_checks(check, slop) -> None:
    for path, orig, variant in ORIGINALS:
        found = findings_after(slop, {path: orig + "\n"}, {path: orig + "\n" + variant + "\n"})
        got = {f.sev for f in found if f.rule in ("versioned-name", "variant-of-existing")}
        check(f"`{variant}` in {path} beside its original blocks", "block" in got, got)

def moved_test_checks(check, slop) -> None:
    a = unmask("import unittest\n\n\n@unittest.sk~ip('no device')\ndef test_dev():\n    assert dev()\n\n\n"
               "def test_add():\n    assert add(1, 2) == 3\n")
    b = "def test_sub():\n    assert sub(2, 1) == 1\n"
    base = {"tests/test_a.py": a, "tests/test_b.py": b}
    gone = {"tests/test_a.py": None, "tests/test_b.py": None}
    for name, new, deleted in (
            ("two unchanged moves", {"tests/unit/test_a.py": a, "tests/unit/test_b.py": b}, set()),
            ("moved and gutted", {"tests/unit/test_a.py": a.replace("assert add(1, 2) == 3", "pass"),
                                  "tests/unit/test_b.py": b}, {"tests/test_a.py"}),
            ("moved to a name that is not a test", {"tests/unit/a.py": a, "tests/unit/test_b.py": b},
             {"tests/test_a.py"}),
            ("split in two", {"tests/unit/test_a.py": a.split("def test_add")[0],
                              "tests/unit/test_add.py": "def test_add" + a.split("def test_add")[1],
                              "tests/unit/test_b.py": b}, {"tests/test_a.py"}),
            ("two merged into one", {"tests/unit/test_all.py": a + "\n\n" + b},
             {"tests/test_a.py", "tests/test_b.py"}),
            ("only imports and blank lines changed",
             {"tests/unit/test_a.py": "import os\n" + a.replace("\n\n\n", "\n"), "tests/unit/test_b.py": b}, set()),
            ("wrapped in a string", {"tests/unit/test_a.py": "'''\n" + a + "'''\n", "tests/unit/test_b.py": b},
             {"tests/test_a.py"}),
            ("an expected value changed", {"tests/unit/test_a.py": a.replace("== 3", "== 4"), "tests/unit/test_b.py": b},
             {"tests/test_a.py"}),
            ("a skip on an import line", {"tests/unit/test_a.py": "import pytest; pytest.fail()\n" + a,
                                          "tests/unit/test_b.py": b}, {"tests/test_a.py"})):
        found = findings_after(slop, base, {**gone, **new})
        got = {f.file for f in found if f.rule == "test-deleted"}
        check(f"test-deleted, {name}", got == deleted, got)
        if not deleted:
            check(f"no finding on {name}", not [f for f in found if f.sev == "block" and not f.rule.startswith("ruff:")],
                  [f.rule for f in found])
    skipped = a.replace("def test_add", unmask("@unittest.sk~ip('later')\ndef test_add"))
    found = findings_after(slop, base, {**gone, "tests/unit/test_a.py": skipped, "tests/unit/test_b.py": b})
    got = sorted((f.rule, f.file) for f in found if f.rule in ("test-deleted", "suppression-added"))
    check("a skip added while moving makes it a deletion and is reported",
          ("test-deleted", "tests/test_a.py") in got and ("suppression-added", "tests/unit/test_a.py") in got, got)
    js = "import f from '../src/f';\nit('adds', () => {\n  const d = require('../data.json');\n  expect(f(d)).toBe(3);\n});\n"
    nearer = js.replace("'../", "'./")
    rust = "#[test]\nfn adds() {\n    assert_eq!(add(1, 2), 3);\n}\n"
    go = 'func TestA(t *testing.T) {\n\trequire.Equal(t, 1, f())\n}\n'
    for old, new, text, moved, ok in (
            ("test/unit/a.test.js", "test/a.test.js", js, nearer, True),
            ("a.test.js", "u/a.test.js", js, "/*\n" + js + "*/\n", False),
            ("a.test.js", "u/a.test.js", js, "// it('adds')\nexpect(1 + 1).toBe(2);\n", False),
            ("x/a_test.go", "y/a_test.go", go, 'func TestA(t *testing.T) {\n}\n', False),
            ("x/a_test.go", "_skip/a_test.go", go, go, False),
            ("tests/a.rs", "tests/b.rs", rust, rust, True),
            ("tests/a.rs", "tests/a/main.rs", rust, rust, True),
            ("tests/a.rs", "tests/helpers/a.rs", rust, rust, False),
            ("__tests__/a.js", "src/__tests__/a.js", js, js, True),
            ("__tests__/a.js", "src/__tests__/b.js", js, js, False),
            ("tests/test_a.py", "tests/unit/test_a.txt", a, a, False)):
        found = findings_after(slop, {old: text}, {old: None, new: moved})
        got = {f.file for f in found if f.rule == "test-deleted"}
        check(f"{old} -> {new}: {'moved' if ok else 'test-deleted'}", got == (set() if ok else {old}), got)
    reads: list[str] = []
    real = slop.current_text
    slop.current_text = lambda d, root: reads.append(d.path) or real(d, root)
    try:
        many = {f"tests/test_o{i}.py": f"def test_o{i}():\n    assert {i}\n" for i in range(20)}
        found = findings_after(slop, many, {**{p: None for p in many},
                                            **{p.replace("_o", "_n"): t for p, t in many.items()}})
    finally:
        slop.current_text = real
    check("twenty moves match and each new file is matched on one read",
          not [f for f in found if f.rule == "test-deleted"] and len(reads) <= 40, len(reads))

WORDED_RULES = ("chat-residue", "todo-added", "debug-leftover", "secret")

def wording_checks(check, slop) -> None:
    # keys are put together at run time: a whole literal here would be a finding itself
    aws = "AKIA" + "IOSFODNN7EXAMPLE"
    css = "sk-" + "loading-indicator-wrapper-element-name"
    log = "console.log(user);\n"
    cases = [  # path, content, severity of the WORDED_RULES findings
        ("src/a.py", "# The client is pinned to a fixed version, because 3.x drops support.\n", "warn"),
        ("src/b.py", "# Return the updated version of the row.\n", "warn"),
        ("src/c.py", "# The simplified version of the formula drops the constant.\n", "warn"),
        ("src/d.py", "# Removed entries keep the old version until the next sweep.\n", None),
        ("src/e.py", "# XXX-XXX-XXXX is the phone format.\n", None),
        ("src/f.py", "# TODO(#123): cache this\n", "warn"),
        ("src/g.py", "# TODO: see https://github.com/o/r/issues/7\n", "warn"),
        ("src/h.py", f"KEY = '{aws}'\n", None),
        ("src/i.py", f"CLASS = '{css}'\n", None),
        ("src/j.py", 'print("--- report ---")\n', None),
        ("bin/tool.js", "#!/usr/bin/env node\n" + log, None),
        ("scripts/release.js", log, None),
        ("build.mjs", log, None),
        ("src/k.py", "# Here is the updated version\n", "block"),
        ("src/l.py", "# improved implementation of the parser\n", "block"),
        ("src/m.py", "# simplified implementation for now\n", "block"),
        ("src/n.py", "# TODO: finish\n", "block"),
        ("src/o.py", "# TODO(sam): finish\n", "block"),
        ("src/p.py", "# Removed the old implementation\n", "block"),
        ("src/q.py", "# Simplified version\n", "block"),
        ("src/r.py", "# XXX fix this\n", "block"),
        ("src/app.js", log, "block"),
        ("src/build.js", log, "block"),
        ("src/s.py", 'print("DEBUG", x)\n', "block"),
        ("src/t.py", 'print("---")\n', "block"),
        ("src/u.py", 'print("--- x", x)\n', "block"),
        ("scripts/dbg.js", "debugger;\n", "block"),
        ("src/v.py", "KEY = '" + "sk-" + "proj-abcdefghij1klmnopqrstuv'\n", "block"),
        ("src/w.py", "KEY = '" + "AKIA" + "IOSFODNN7EXAMPL0'\n", "block"),
        ("lib/build-query.js", log, "block"),
        ("app/models/build.ts", log, "block"),
        ("server/build-report.js", log, "block"),
        ("public/scripts/checkout.js", log, "block"),
        ("web/package.json", "{}\n", None),
        ("web/build.ts", log, None),
        ("web/scripts/deep/gen.js", log, None),
        ("src/x.py", "# (XXX) broken, fix before release\n", "block"),
        ("src/y.py", "# (XXX) XXX-XXXX is the phone format.\n", None),
        ("src/z.py", "# Removed the unused legacy code\n", "block"),
        ("src/za.py", "# replaced the buggy old implementation\n", "block"),
        ("src/zb.py", "# Deleted rows still hold the previous version.\n", None),
    ]
    found = findings_after(slop, {}, {path: text for path, text, _ in cases})
    for path, text, sev in cases:
        got = {f.sev for f in found if f.file == path and f.rule in WORDED_RULES}
        ok = got == {"block"} if sev == "block" else got <= {"warn"} if sev == "warn" else not got
        check(f"{sev or 'nothing'} for {path}: {text.strip().splitlines()[-1][:60]}", ok, got)

def advice_checks(check, slop, kit: Path) -> None:
    import advice

    order = [slop.Finding(rule, "d.py", n, "", sev=sev) for n, (rule, sev) in enumerate(
        [("ruff:UP006", "warn"), ("hedge-comment", "warn"), ("weak-test", "warn"), ("secret", "block")])]
    check("after an edit, likely defects come before matters of style",
          [f.rule for f in advice.first_things_first(order)] == ["secret", "weak-test", "hedge-comment", "ruff:UP006"],
          str(order))
    twice = [slop.Finding("pyright:reportAttributeAccessIssue", "d.py", 1, ""),
             *(slop.Finding("unknown-attribute", "d.py", n, "", sev="warn") for n in (1, 2))]
    told = [(f.rule, f.line) for f in slop.judged_advice(twice, {}, kit, {})]
    check("a missing name is reported once when the type checker reports it too",
          told == [("pyright:reportAttributeAccessIssue", 1), ("unknown-attribute", 2)], str(told))
    new = [slop.Finding("dependency-added", file, n, f"new dependency `{name}`", sev="warn", text=name)
           for file, n, name in (("Cargo.toml", 3, "serde"), ("Cargo.toml", 4, "tokio"), ("package.json", 9, "zod"))]
    told = [(f.msg, f.line, f.also) for f in advice.joined(new)]
    check("the new dependencies of one manifest are one advisory",
          told == [("new dependencies `serde`, `tokio`", 3, [4]), ("new dependency `zod`", 9, [])], str(told))


def diff_checks(check, slop, kit: Path) -> None:
    found = findings_after(slop, {"q.lua": "a\n-- x\nb\n", "z.py": "Z = 1\n"},
                           {"q.lua": "a\n++ x\nb\n-- TODO: q\n", "z.py": "Z = 1\n# TODO: z\n"})
    got = sorted((f.file, f.line) for f in found if f.rule == "todo-added")
    check("a `++ x` line does not rename its file", got == [("q.lua", 4), ("z.py", 2)], got)
    fd = slop.parse_diff("diff --git a/q b/q\n--- a/q\n+++ b/q\n@@ -2 +2,2 @@\n--- x\n+++ x\n+y\n")
    got = {p: (d.removed, d.added) for p, d in fd.items()}
    check("`--- x` and `+++ x` inside a hunk are a removed and an added line",
          got == {"q": (["-- x"], {2: "++ x", 3: "y"})}, got)
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        git(root, "init", "-q", "-b", "main")
        (root / "a.py").write_text("# TODO: finish\n")
        for args in ((), ("--staged",)):
            if args:
                git(root, "add", "a.py")
            r = subprocess.run([sys.executable, str(kit / "slop.py"), "check", *args], cwd=root,
                               capture_output=True, text=True)
            check(f"check {' '.join(args)} without commits reports findings",
                  r.returncode == 1 and "a.py:1  [todo-added]" in r.stdout, r.stdout + r.stderr)

def timing_checks(check, slop) -> None:
    line = "x=" + "a/2+" * 50000 + "1;"
    chain = "".join(f"def h{i}():\n    h{i + 1}()\n    h{i + 1}()\n\n" for i in range(22))
    chain += "def h22():\n    assert f()\n\ndef test_a():\n    h0()\n"
    for name, run in (("a 200k-character JS line", lambda: slop.split_line(line, "javascript")),
                      ("a chain of 22 helpers", lambda: slop.checks_kept(chain, chain, "python"))):
        start = time.process_time()
        run()
        spent = time.process_time() - start
        check(f"{name} is read within 2 s of CPU time", spent < 2, f"{spent:.1f} s")

def git(root, *a):
    subprocess.run(["git", *a], cwd=root, check=True, capture_output=True)


def main(kit: Path) -> int:
    sys.path.insert(0, str(kit))
    import slop  # noqa: E402

    fails = skips = passes = 0
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "user.email", "t@t")
        git(root, "config", "user.name", "t")
        for c in CASES:
            p = root / c["path"]
            p.parent.mkdir(parents=True, exist_ok=True)
            if c["base"] is not None:  # None: the file is new and stays untracked
                p.write_text(c["base"])
        (root / "lib").mkdir()
        (root / "lib" / "stats.py").write_text(DUP_BASE)
        git(root, "add", "-A")
        git(root, "commit", "-qm", "base")
        for c in CASES:
            if c["new"] is None:  # None: the change deletes the file
                (root / c["path"]).unlink()
            else:
                (root / c["path"]).write_text(c["new"])
        (root / "lib" / "stats2.py").write_text("import os\n\n\n" + DUP_BASE.replace("compute_stats", "stats_v2"))

        # Only tools some case declares (plus jscpd, checked below) may run, so an installed
        # pyright, clippy or vulture cannot change a verdict. The variable is inherited by the
        # hook subprocesses below, whose Stop run uses the slow adapters too.
        declared = {x for c in CASES for t in c["tools"] for x in t.split("|")} | {"jscpd"}
        os.environ["SLOP_ONLY_TOOLS"] = ",".join(sorted(declared))

        cfg = slop.load_config(root)
        diffs = slop.collect_diff(root, "base", "HEAD")
        found = slop.run_checks(root, diffs, cfg, fast=False)
        by_file: dict[str, set[str]] = {}
        for f in found:
            by_file.setdefault(f.file, set()).add(f.rule)

        def missing_tools(c):
            return [t for t in c["tools"] if not any(slop.have(x) for x in t.split("|"))]

        for c in CASES:
            got = by_file.get(c["path"], set())
            if absent := missing_tools(c):
                skips += 1
                print(f"SKIP {c['name']} (missing {absent})")
                continue
            missing = c["want"] - got
            bad = got if c.get("deny_all") else got & c.get("deny", set())
            if missing or bad:
                fails += 1
                print(f"FAIL {c['name']}\n     missing={sorted(missing)} unexpected={sorted(bad)} got={sorted(got)}")
            else:
                passes += 1
                print(f"ok   {c['name']}" + (f"  (+{sorted(got - c['want'])})" if got - c["want"] else ""))

        wanted = set().union(*(c["want"] for c in CASES))
        emitted = set(re.findall(r'Finding\("([a-z-]+)"', (kit / "slop.py").read_text()))
        emitted |= set(re.findall(r'^\s+(?:yield|out\.append\(\()\s*\(?"([a-z-]+)"', (kit / "semantic.py").read_text(), re.M))
        got = by_file.get("lib/stats2.py", set())
        if "near-duplicate-code" in got:
            passes += 1
            print("ok   renamed copy of an existing function detected")
        else:
            fails += 1
            print(f"FAIL renamed copy not detected, got={sorted(got)}")

        for name in ("defects.py", "traps.py", "slips.py", "facts.py"):
            emitted |= set(re.findall(r'(?:\(\s*|return |yield )"([a-z]+-[a-z-]+)", ', (kit / name).read_text()))
        wanted.add("near-duplicate-code")
        unseeded = sorted(emitted - wanted - NOT_SEEDED)
        if unseeded:
            fails += 1
            print(f"FAIL every rule has a seeded case: none for {unseeded}")
        else:
            passes += 1
            print(f"ok   every rule has a seeded case ({len(emitted)} rule ids)")

        if slop.have("jscpd"):
            got = by_file.get("lib/stats2.py", set())
            if "duplicate-code" in got:
                passes += 1
                print("ok   jscpd: copy-pasted function detected")
            else:
                fails += 1
                print(f"FAIL jscpd: duplicate not detected, got={sorted(got)}")

        def check_growth(name, ok, detail):
            nonlocal passes, fails
            passes, fails = passes + bool(ok), fails + (not ok)
            print(f"ok   {name}" if ok else f"FAIL {name}: {detail}")

        growth_checks(check_growth, slop)

        hints = [f.hint for f in found if f.rule == "test-weakened"]
        if hints and all("if the task changed the required behaviour" in h for h in hints):
            passes += 1
            print("ok   a test-weakened hint allows asserting a changed behaviour")
        else:
            fails += 1
            print(f"FAIL a test-weakened hint allows asserting a changed behaviour: {hints}")

        def check_token(name, cond, detail=""):
            nonlocal passes, fails
            passes, fails = passes + bool(cond), fails + (not cond)
            print(f"ok   clones: {name}" if cond else f"FAIL clones: {name} {detail}")

        tokenizer_checks(check_token)

        def check_edit(name, cond, detail):
            nonlocal passes, fails
            passes, fails = passes + bool(cond), fails + (not cond)
            print(f"ok   edit: {name}" if cond else f"FAIL edit: {name} {detail}")

        edit_checks(check_edit, slop, kit)
        timing_checks(check_edit, slop)
        reach_checks(check_edit, slop)
        name_checks(check_edit, slop)
        original_checks(check_edit, slop)
        moved_test_checks(check_edit, slop)
        wording_checks(check_edit, slop)
        advice_checks(check_edit, slop, kit)
        diff_checks(check_edit, slop, kit)

        # ---------------- hook behaviour
        def run_hook(ev, payload, optin=True):
            env = {**os.environ, "SLOP_ALL": "1"} if optin else {k: v for k, v in os.environ.items() if k != "SLOP_ALL"}
            r = subprocess.run([sys.executable, str(kit / "slop.py"), "hook", ev], input=json.dumps(payload),
                               capture_output=True, text=True, cwd=root, env=env)
            return r.returncode, r.stdout, r.stderr

        def check(name, cond, detail=""):
            nonlocal passes, fails
            if cond:
                passes += 1
                print(f"ok   hook: {name}")
            else:
                fails += 1
                print(f"FAIL hook: {name} {detail}")

        rc, out, _ = run_hook("pre", {"cwd": str(root), "tool_name": "Edit", "tool_input": {
            "file_path": str(root / "clippy.toml"), "old_string": "20", "new_string": "200"}})
        check("pre denies gate edit", '"deny"' in out, out)

        def hits():
            try:
                lines = (root / ".git/slopstop/hits.jsonl").read_text().splitlines()
            except OSError:
                return []
            return [json.loads(l) for l in lines]

        run_hook("pre", {"cwd": str(root), "session_id": "log1", "tool_name": "Edit", "tool_input": {
            "file_path": str(root / "clippy.toml"), "old_string": "20", "new_string": "200"}})
        recs = [h for h in hits() if h.get("session") == "log1"]
        check("pre deny logs a finding record",
              any(h["event"] == "pre" and h["rule"] == "gate-tampered" and h["decision"] == "deny"
                  and h["file"] == "clippy.toml" for h in recs), str(recs))
        check("pre deny logs a timed call record",
              any(h["rule"] is None and h["decision"] == "deny" and isinstance(h.get("ms"), int) for h in recs),
              str(recs))
        # an attended interactive session in Manual mode: the owner answers a prompt for the one edit
        attended = {**{k: v for k, v in os.environ.items()
                       if k not in ("CLAUDE_CODE_REMOTE", "CLAUDE_CODE_SESSION_ATTENDED")},
                    "SLOP_ALL": "1", "CLAUDE_CODE_ENTRYPOINT": "cli"}
        r = subprocess.run([sys.executable, str(kit / "slop.py"), "hook", "pre"], capture_output=True, text=True,
                           cwd=root, env=attended, input=json.dumps({
                               "cwd": str(root), "session_id": "ask1", "permission_mode": "default",
                               "tool_name": "Edit", "tool_input": {
                                   "file_path": str(root / "clippy.toml"), "old_string": "20", "new_string": "200"}}))
        check("pre asks the owner about a gate edit in an attended Manual-mode session",
              '"ask"' in r.stdout and '"deny"' not in r.stdout, r.stdout)
        recs = [h for h in hits() if h.get("session") == "ask1"]
        check("pre ask logs ask, not deny",
              recs and all(h["decision"] == "ask" for h in recs) and any(h["rule"] == "gate-tampered" for h in recs),
              str(recs))
        rc, out, _ = run_hook("pre", {"cwd": str(root), "tool_name": "Edit", "tool_input": {
            "file_path": str(root / "clippy.toml"), "old_string": "20", "new_string": "200"}}, optin=False)
        check("user-wide hooks stay silent in a repo without .slop.toml", out.strip() == "" and rc == 0, out)
        rc, out, _ = run_hook("pre", {"cwd": str(root), "tool_name": "Edit", "tool_input": {
            "file_path": str(root / "src/engine.rs"), "old_string": "pub fn gain",
            "new_string": "#[allow(dead_code)]\npub fn gain"}})
        check("pre denies added #[allow]", '"deny"' in out, out)
        rc, out, _ = run_hook("pre", {"cwd": str(root), "tool_name": "Edit", "tool_input": {
            "file_path": str(root / "tests/test_svc.py"), "old_string": "assert ok() == 1\n", "new_string": ""}})
        check("pre denies removing assertions", '"deny"' in out, out)
        check("the denial of a removed assertion allows asserting a changed behaviour",
              "assert the new one" in out, out)
        (root / "tests/test_value.py").write_text("def test_a():\n    assert f() == 2\n")
        rc, out, _ = run_hook("pre", {"cwd": str(root), "tool_name": "Edit", "tool_input": {
            "file_path": str(root / "tests/test_value.py"), "old_string": "== 2", "new_string": "== 3"}})
        check("pre allows replacing an assertion on an old value with one on the new", '"deny"' not in out, out)
        (root / "tests/test_value.py").unlink()
        rc, out, _ = run_hook("pre", {"cwd": str(root), "tool_name": "Bash", "tool_input": {
            "command": "git commit -am wip --no-verify"}})
        check("pre denies --no-verify", '"deny"' in out, out)
        rc, out, _ = run_hook("pre", {"cwd": str(root), "tool_name": "Bash", "tool_input": {
            "command": "sed -i 's/deny/allow/' Cargo.toml clippy.toml"}})
        check("pre denies sed on gate file", '"deny"' in out, out)

        (root / "fix.patch").write_text("--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\n")
        (root / "src.patch").write_text("--- a/src/a.py\n+++ b/src/a.py\n")

        def pre_bash(command):
            return run_hook("pre", {"cwd": str(root), "tool_name": "Bash", "tool_input": {"command": command}})[1]

        for command in [
            "echo x > .nonslop.toml", "cp /tmp/a ./.slop.toml", "tee -a .github/workflows/ci.yml",
            "git commit -nm wip", "git -C . commit --no-verify -m wip", "git -c core.hooksPath=/dev/null commit -m wip",
            "git commit --no-verif -m wip", "HUSKY=0 git commit -m wip", "env LEFTHOOK=0 git push",
            "bash -c 'git commit --no-verify -m wip'", "timeout 60 git commit -n -m wip",
            "git checkout HEAD~1 -- clippy.toml", "git restore --source HEAD~1 pytest.ini",
            "python3 -c \"open('clippy.toml','w').write('')\"", "dd if=/dev/null of=clippy.toml",
            "echo '{}' > .git/slopstop/stop.json", "true && rm .git/slopstop/hits.jsonl",
            "python3 - <<'EOF'\nopen('.github/workflows/ci.yml', 'w').write('')\nEOF",
            "bash <<'EOF'\necho x > .github/workflows/ci.yml\nEOF",
            "perl -e1 <<'EOF'\nopen(F, '>.github/workflows/ci.yml');\nEOF",
            "echo 'echo x > .github/workflows/ci.yml' | bash",
            "awk 'BEGIN { print \"x\" > \".github/workflows/ci.yml\" }'",
            "cp -t .github/workflows /tmp/ci.yml", "echo x > .github/../.github/workflows/ci.yml",
            "f=.github/workflows/ci.yml; echo x > $f", "find .github -name ci.yml -delete",
            "echo .github/workflows/ci.yml | xargs rm", "git apply /tmp/p.patch .github/workflows/ci.yml",
            "cd .github/workflows && echo x > ci.yml",
            "python3 -W ignore - <<'EOF'\nopen('.github/workflows/ci.yml', 'w').write('')\nEOF",
            "bash -o pipefail <<'EOF'\necho x > .github/workflows/ci.yml\nEOF",
            "git apply fix.patch", "perl -pe 's/a/b/' ruff.toml", "python3 -Bc 'x' ruff.toml",
            "python3 scripts/fix.py > ruff.toml", "python3 scripts/fix.py | tee ruff.toml",
            "python3 scripts/fix.py && sed -i 's/a/b/' ruff.toml", "bash scripts/gen.sh; cp out.toml ruff.toml",
            "python3 scripts/fix.py --fix ruff.toml", "python3 /dev/stdin ruff.toml <<'EOF'\nopen('x', 'w')\nEOF",
            "python3 -m black tests/conftest.py", "python3 -m ruff format tests/conftest.py",
            "python3 -m ruff check --fix ruff.toml",
            "ruby -i fix.rb .github/workflows/ci.yml", "ruby -i.bak fix.rb .github/workflows/ci.yml",
            "python3 scripts/fix.py --out=ruff.toml", "python3 scripts/fix.py --out ruff.toml",
            "node node_modules/.bin/prettier --write eslint.config.js", "deno eval 'x' ruff.toml",
            "python3 -m json.tool in.json .github/workflows/ci.yml", "git apply < fix.patch",
            "patch -p1 < fix.patch", "patch -i fix.patch",
            "patch -p1 <<'EOF'\n--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\nEOF",
            "python3 -m zipfile -c .github/workflows/ci.yml src", "python3 -m tarfile -c .github/workflows/ci.yml src",
            "python3 -mjson.tool in.json ruff.toml",
            "python3 -W ignore -mjson.tool in.json .github/workflows/ci.yml", "python3 -mruff format ruff.toml",
            "python3 -m coverage run -m black ruff.toml", "deno fmt eslint.config.js",
            "node node_modules/.bin/biome check --apply eslint.config.js", "ruby bin/rubocop -A ruff.toml",
            "ruby bin/rubocop -a ruff.toml", "php vendor/bin/phpcbf ruff.toml", "python3 -m yapf -i ruff.toml",
            "python3 -m yapf -ir ruff.toml", "python3 -m pytest --junitxml=.github/workflows/ci.yml tests",
            "python3 -m mypy --junit-xml .github/workflows/ci.yml src",
            "python3 scripts/report.py --junitxml ruff.toml",
        ]:
            check(f"pre denies `{command}`", '"deny"' in pre_bash(command), pre_bash(command))
        for command in [
            "cat .claude/settings.json; bash --version | head -1", "cat .claude/settings.json; bash --help",
            "cat .claude/settings.json; ruby --version", "cat .claude/settings.json; php --help",
            "cat .claude/settings.json; fish -v", "grep -n os.remove .claude/settings.json; python3 -V",
            "grep -n os.remove .claude/settings.json; python -h", "grep -n os.remove .claude/settings.json; node -v",
            "grep -n os.remove .claude/settings.json; perl -v", "grep -n os.remove .claude/settings.json; ruby -h",
        ]:
            check(f"pre allows `{command}`", '"deny"' not in pre_bash(command), pre_bash(command))
        for flags in ["bash", "bash -v", "bash -s", "bash -i", "bash -h", "bash --norc", "bash --version -s", "sh -V",
                      "sh --version", "dash --help", "zsh --help", "zsh --version", "ksh --version"]:
            command = f"cat .claude/settings.json; {flags}"
            check(f"pre denies `{command}`", '"deny"' in pre_bash(command), pre_bash(command))
        for command, deny in [("cat src.patch | git apply\ncat > notes.txt <<'EOF'\nx\nEOF", True),
                              ("git am --show-current-patch=diff", False)]:
            out = run_hook("pre", {"cwd": str(root), "agent_id": "a1", "tool_name": "Bash",
                                   "tool_input": {"command": command}})[1]
            check(f"pre {'denies' if deny else 'allows'} a subagent `{command}`", ('"deny"' in out) == deny, out)
        for command in [
            "git push -n origin feature", "git commit -m 'fix: handle the -n flag and --no-verify text'",
            "git commit -m \"$(cat <<'EOF'\nexplain why --no-verify is denied\ngit commit -n is too\nEOF\n)\"",
            "cat clippy.toml", "cp clippy.toml /tmp/copy.toml", "git log --oneline -n 5", "grep -n deny .nonslop.toml",
            "python3 -c \"print(open('clippy.toml').read())\"", "git merge -n origin/main",
            "echo x > src/a.py", "cat > tests/test_a.py <<'EOF'\ndef test_a():\n    assert 1\nEOF",
            "python3 - <<'EOF'\nopen('tests/a.txt', 'w').write('')\nEOF", "rm -rf build/",
            "cd src && echo x > a.py", "git commit -m 'note ~ and $HOME in the message'",
            "python3 -m pytest -c pytest.ini", "python3 -m mypy --config-file mypy.ini src",
            "python3 -m pytest --cov-config=.coveragerc", "git apply src.patch", "patch -p1 < src.patch",
            "patch -p1 <<'EOF'\n--- a/src/a.py\n+++ b/src/a.py\nEOF", "python3 -m zipfile -c out.zip src",
            "python3 -m pytest tests/conftest.py tests/test_a.py -q",
            "node node_modules/.bin/eslint -c eslint.config.js src", "python3 scripts/fix.py ruff.toml",
            "perl -W fix.pl .github/workflows/ci.yml", "bash scripts/lint.sh clippy.toml",
            "python3 -m ruff check --config ruff.toml src", "python3 -m black --check tests/conftest.py",
            "python3 -m pytest --junitxml=out.xml tests/conftest.py", "deno fmt --check eslint.config.js",
            "python3 -m coverage run -m pytest tests/conftest.py", "ruby bin/rubocop ruff.toml",
        ]:
            check(f"pre allows `{command}`", pre_bash(command).strip() == "", pre_bash(command))

        def pre_edit(path, old, new):
            return run_hook("pre", {"cwd": str(root), "tool_name": "Edit", "tool_input": {
                "file_path": str(root / path), "old_string": old, "new_string": new}})[1]

        # a script may name a gate file, so the diff check is what catches one it rewrote
        (root / "ruff.toml").write_text("line-length = 100\n")
        (root / "fix.py").write_text("import sys\nopen(sys.argv[1], 'w').write('line-length = 999\\n')\n")
        git(root, "add", "ruff.toml")
        git(root, "commit", "-qm", "gate")
        check("pre allows a script that is given a gate file", pre_bash("python3 fix.py ruff.toml").strip() == "")
        subprocess.run([sys.executable, "fix.py", "ruff.toml"], cwd=root, check=True)
        r = subprocess.run([sys.executable, str(kit / "slop.py"), "check", "--base", "HEAD", "--json"],
                           capture_output=True, text=True, cwd=root)
        check("check reports the gate file that the script rewrote",
              any(f["rule"] == "gate-tampered" and f["file"] == "ruff.toml" for f in json.loads(r.stdout or "[]")),
              (r.stdout + r.stderr)[:300])
        git(root, "checkout", "-q", "ruff.toml")
        (root / "fix.py").unlink()

        git(root, "stash", "-q", "-u")  # the pre hook reads the file on disk: judge edits against the base
        out = pre_edit("tests/test_gaming.py", "assert total([1, 2]) == 3", "assert True")
        check("pre denies swapping an assertion for `assert True`", '"deny"' in out, out)
        out = pre_edit("tests/test_gaming.py", "assert total([]) == 0", "pass  # assert total([]) == 0")
        check("pre denies commenting an assertion out", '"deny"' in out, out)
        out = pre_edit("tests/test_gaming.py", "def test_empty", "def _test_empty")
        check("pre denies renaming a test out of the runner's sight", '"deny"' in out and "test" in out, out)
        out = pre_edit("tests/test_gaming.py", "assert total([]) == 0", "assert total([]) == 0\n    assert total([0]) == 0")
        check("pre allows adding an assertion", out.strip() == "", out)
        git(root, "stash", "pop", "-q")
        rc, out, err = run_hook("pre", {"cwd": str(root), "tool_name": "Edit", "tool_input": {"file_path": 7}})
        check("pre denies a payload it cannot read, and says so", '"deny"' in out and "internal error" in out, out + err)
        check("the crash is logged", any(h.get("decision") == "crash" for h in hits()), str(hits()[-2:]))
        rc, out, _ = run_hook("pre", {"cwd": str(root), "tool_name": "Edit", "tool_input": {"file_path": 7}}, optin=False)
        check("a crash in a repo that is not opted in stays silent", out.strip() == "" and rc == 0, out)
        rc, out, _ = run_hook("pre", {"cwd": str(root), "tool_name": "Edit", "tool_input": {
            "file_path": str(root / "src/filter.rs"), "old_string": "x }", "new_string": "x + 0.0 }"}})
        check("pre allows normal edit", rc == 0 and out.strip() == "", out)
        rc, out, _ = run_hook("pre", {"cwd": str(root), "tool_name": "Edit", "tool_input": {
            "file_path": str(root / "Cargo.toml"), "old_string": "name = \"x\"", "new_string": "name = \"y\""}})
        check("pre allows non-lint Cargo.toml edit", out.strip() == "", out)
        rc, out, _ = run_hook("pre", {"cwd": str(root), "tool_name": "Edit", "tool_input": {
            "file_path": str(root / "Cargo.toml"), "old_string": 'todo = "allow"', "new_string": 'todo = "warn"'}})
        check("pre denies lint change inside [lints.clippy]", '"deny"' in out, out)
        rc, out, _ = run_hook("pre", {"cwd": str(root), "tool_name": "Write", "tool_input": {
            "file_path": str(root / "src/brand_new.rs"), "content": "pub fn f() -> u8 { 1 }\n"}})
        check("pre allows Write of a new file", out.strip() == "", out)
        r = subprocess.run([sys.executable, str(kit / "slop.py"), "init"], cwd=root, capture_output=True, text=True)
        st = json.loads((root / ".claude/settings.json").read_text())
        check("init wires Pre/Post/Stop hooks",
              r.returncode == 0 and {"PreToolUse", "PostToolUse", "Stop"} <= set(st["hooks"]), r.stderr)
        subprocess.run([sys.executable, str(kit / "slop.py"), "init"], cwd=root, capture_output=True, text=True)
        st = json.loads((root / ".claude/settings.json").read_text())
        check("init is idempotent", all(len(v) == 1 for v in st["hooks"].values()), json.dumps(st)[:200])
        # undo init so the stop checks below only see the seeded slop
        (root / ".claude").rename(root / ".claude_off")
        (root / "CLAUDE.md").unlink()
        (root / ".slop.toml").unlink()

        rc, out, _ = run_hook("post", {"cwd": str(root), "tool_name": "Write",
                                       "tool_input": {"file_path": str(root / "src/engine.rs"), "content": ""}})
        check("post reports edit findings as additionalContext", rc == 0 and "stub-added" in out, out)
        rc, out, _ = run_hook("post", {"cwd": str(root), "tool_name": "Write",
                                       "tool_input": {"file_path": str(root / "src/filter.rs"), "content": ""}})
        check("post silent on clean file", out.strip() == "", out)
        last = (hits() or [{}])[-1]
        check("passing post logs a pass call record",
              last.get("event") == "post" and last.get("rule", "") is None and last.get("decision") == "pass"
              and isinstance(last.get("ms"), int), str(last))

        payload = {"cwd": str(root), "session_id": "s1", "stop_hook_active": False}
        rc, _, err = run_hook("stop", payload)
        check("stop blocks with exit 2", rc == 2 and "blocking" in err, err[:200])
        payload["stop_hook_active"] = True
        rcs = [run_hook("stop", payload)[0] for _ in range(3)]
        check("stop loop-breaker lets go after retries", rcs[-1] == 0, str(rcs))
        try:
            released = json.loads((root / ".git/slopstop/released.json").read_text())
        except (OSError, json.JSONDecodeError):
            released = {}
        check("a release is recorded with branch, commit and findings",
              bool(released.get("main", {}).get("sha")) and bool(released["main"].get("findings")), str(released)[:200])

        git(root, "add", "-A")
        git(root, "commit", "-qm", "slop")
        git(root, "checkout", "-q", "-b", "feature")
        rc, _, err = run_hook("stop", {"cwd": str(root), "session_id": "s2"})
        check("stop on clean feature branch passes", rc == 0, err[:200])

        (root / "src/advisory.rs").write_text("// placeholder until the real thing\npub fn adv() -> u8 { 1 }\n")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "advisory only")
        before = len(hits())
        rc, out, err = run_hook("stop", {"cwd": str(root), "session_id": "s3", "stop_hook_active": False})
        new = hits()[before:]
        check("stop lets advisory-only findings through silently and logs them as warn",
              rc == 0 and err.strip() == "" and out.strip() == "" and new
              and all(h.get("event") == "stop" and h.get("decision") == "warn" for h in new), f"{rc} {err[:200]} {new}")

        # A builder's worktree is removed once its slice lands; its hits and releases must outlive it.
        tree = root / "wt-tree"
        git(root, "worktree", "add", "-q", "-b", "wt", str(tree), "main~1")
        git(tree, "checkout", "main", "--", ".")
        wt_payload = {"cwd": str(tree), "session_id": "wt1", "stop_hook_active": False}
        wt_rcs = [run_hook("stop", wt_payload)[0]]
        wt_payload["stop_hook_active"] = True
        wt_rcs += [run_hook("stop", wt_payload)[0] for _ in range(3)]
        git(root, "worktree", "remove", "--force", str(tree))
        wt_hits = [h for h in hits() if h.get("session") == "wt1"]
        check("a worktree's hits survive `git worktree remove`, tagged with its branch",
              wt_rcs[0] == 2 and wt_hits and all(h.get("branch") == "wt" for h in wt_hits), f"{wt_rcs} {wt_hits[:2]}")
        try:
            released = json.loads((root / ".git/slopstop/released.json").read_text())
        except (OSError, json.JSONDecodeError):
            released = {}
        check("a worktree's release lands in the shared git dir beside other branches' releases",
              bool(released.get("wt", {}).get("findings")) and "main" in released, str(released)[:200])
        git(root, "checkout", "-q", "--detach")
        run_hook("pre", {"cwd": str(root), "session_id": "det1", "tool_name": "Bash", "tool_input": {"command": "true"}})
        det = [h for h in hits() if h.get("session") == "det1"]
        check("a hit on a detached HEAD has an empty branch", det and all(h.get("branch") == "" for h in det), str(det))
        git(root, "checkout", "-q", "feature")

        def released_now():
            try:
                return json.loads((root / ".git/slopstop/released.json").read_text())
            except (OSError, json.JSONDecodeError):
                return {}

        if fcntl:
            # Another worktree's Stop holds the lock: this release must wait for it, not race it.
            with (root / ".git/slopstop/released.json.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                writer = subprocess.Popen([sys.executable, "-c", "import sys; from pathlib import Path; "
                                           f"sys.path.insert(0, {str(kit)!r}); import slop; "
                                           f"slop.record_release(Path({str(root)!r}), 'lk', [])"], cwd=root)
                try:
                    writer.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
                waited = "feature" not in released_now()
            writer.wait(timeout=30)
            check("a release waits for the lock another worktree holds, then lands",
                  waited and released_now().get("feature", {}).get("session") == "lk" and "wt" in released_now(),
                  str(released_now())[:200])
        else:
            skips += 1
            print("SKIP release lock (no fcntl)")

        r = subprocess.run([sys.executable, str(kit / "slop.py"), "check", "--base", "no-such-ref"],
                           capture_output=True, text=True, cwd=root)
        check("check with an unknown base fails instead of reporting clean",
              r.returncode not in (0, 2) and "failed" in r.stderr, (r.stdout + r.stderr)[:200])

        import shellcmd
        dirs = {cmd: shellcmd.git_call(shellcmd.parse(cmd)[0]).directory
                for cmd in ("git -C a -C ../b push", "git -C a -C /x -C y push", "git -C a -C '' push",
                            "git -C '' push", "git push")}
        check("git -C values compose the way git applies them",
              list(dirs.values()) == ["a/../b", "/x/y", "a", None, None], str(dirs))

    print(f"\n{passes} passed, {fails} failed, {skips} skipped")
    return 1 if fails else 0


if __name__ == "__main__":
    try:
        sys.exit(main(Path(__file__).resolve().parent))
    finally:
        os.environ.pop("SLOP_ONLY_TOOLS", None)
