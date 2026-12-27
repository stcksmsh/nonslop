#!/usr/bin/env python3
"""The marked copies of source files that show whether a proof really ran the changed code, with the real toolchains."""
import importlib
import shutil
import subprocess
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent / "plugin/tools/prove")]

import harness

prove_trace = importlib.import_module("prove_trace")

SIGN = "prove0testsign"
passed = failed = 0


def check(name: str, good: bool, detail: str = "") -> None:
    global passed, failed
    passed, failed = passed + good, failed + (not good)
    print(f"{'ok  ' if good else 'FAIL'} {name}" + ("" if good else f"\n     {detail[-800:]}"))


# file, its text, the command, a line in the body of the function that runs, one in a function that nobody calls, and
# one outside of all functions
PROGRAMS = {
    "Python": ("a.py", '''import functools

LIMIT = 3


@functools.lru_cache
def used(
    n,
):
    """What it does."""
    if n > LIMIT:
        return "}"
    return n


def unused(): return 1


class Thing:
    async def later(self):
        return 2


print("out", used(1))
''', [sys.executable, "a.py"], 12, 16, 3),
    "Node": ("a.mjs", '''const limit = 3;
const used = (n) => {
  if (n > limit) { return "}"; }
  return `${n}`;
};
function unused(a = {}) {
  return a;
}
class Thing { method() { return /[{]/; } }
console.log("out", used(1));
''', ["node", "a.mjs"], 4, 7, 1),
    "CommonJS": ("a.cjs", '''"use strict";
exports.used = function (n) {
  switch (n) { case 1: return n; }
};
exports.unused = () => { return 1; };
console.log("out", exports.used(1));
''', ["node", "a.cjs"], 3, 5, 6),
    "TypeScript": ("a.ts", '''interface Shape { size: number }
const limit: number = 3;
function used(shape: Shape): { value: number } {
  if (shape.size > limit) return { value: 0 };
  return { value: shape.size };
}
export const unused = async (n: number): Promise<number> => {
  return n;
};
console.log("out", used({ size: 1 }).value);
''', ["node", "--experimental-strip-types", "--no-warnings", "a.ts"], 5, 8, 2),
    "Go": ("a.go", '''package main

import "fmt"

var limit = 3

type thing struct{ n int }

func (t *thing) used(m map[string]struct{}) (int, error) {
	if t.n > limit {
		return 0, nil
	}
	return t.n, nil
}

func unused() interface{} {
	return nil
}

func main() {
	n, _ := (&thing{1}).used(nil)
	fmt.Println("out", n)
}
''', ["go", "run", "a.go"], 13, 17, 5),
    "Rust": ("a.rs", '''const LIMIT: i32 = 3;
#[allow(dead_code)]
const MORE: i32 = 4;
struct Thing<'a> { name: &'a str }
impl<'a> Thing<'a> {
    fn used(&self, n: i32) -> Option<char> {
        if n > LIMIT { return Some('{'); }
        self.name.chars().next()
    }
    #[allow(dead_code)]
    fn unused<T>(&self, _other: T) -> i32
    where
        T: Clone,
    {
        LIMIT
    }
}
fn main() {
    println!("out {:?}", Thing { name: "x" }.used(1));
}
''', ["sh", "-c", "rustc -o a a.rs && ./a"], 8, 15, 3),
    "Java": ("A.java", '''import java.util.List;

public class A extends Exception {
    static final int LIMIT = 3;
    A(int n) {
        super("x");
    }
    static int used(List<String> names) throws A {
        if (names.size() > LIMIT) {
            throw new A(1);
        }
        return names.size();
    }
    int unused() {
        return 1;
    }
    public static void main(String[] args) throws A {
        System.out.println("out " + used(List.of("{")));
    }
}
''', ["sh", "-c", "javac A.java && java -cp . A"], 12, 15, 4),
    "Ruby": ("a.rb", '''LIMIT = 3
def used(n)
  return 0 if n > LIMIT
  n
end

def unused
  1
end
puts "out #{used(1)}"
''', ["ruby", "a.rb"], 4, 8, 1),
    "PHP": ("a.php", '''<?php
namespace Shop;
const LIMIT = 3;
function used(int $n): int {
    # an { in a comment
    return $n > LIMIT ? 0 : $n;
}
function unused() {
    return 'it\\'s {';
}
echo "out ", used(1), "\\n";
''', ["php", "a.php"], 6, 9, 3),
    "C": ("a.c", '''#include <stdio.h>
struct thing { int n; };
static int limit = 3;
int used(struct thing *t)
{
    if (t->n > limit) return '{';
    return t->n;
}
int unused(void) {
    return 1;
}
int main(void) {
    struct thing t = { 1 };
    printf("out %d\\n", used(&t));
    return 0;
}
''', ["sh", "-c", "gcc -o a a.c && ./a"], 7, 10, 3),
    "C++": ("a.cpp", '''#include <iostream>
#include <vector>
namespace shop {
const int limit = 3;
template <typename T> int used(const std::vector<T> &v) noexcept {
    auto small = [&](int n) -> bool { return n < limit; };
    return small(v.size()) ? 1 : 0;
}
template <typename T> struct Kept {
    int n, m;
    Kept()
        : n(1),
          m(2)
    {
        n = 3;
    }
};
int unused() {
    return 1;
}
}
int main() { std::cout << "out " << shop::used(std::vector<int>{1}) << std::endl; }
''', ["sh", "-c", "g++ -o a a.cpp && ./a"], 7, 19, 4),
}


def run(name: str, text: str, command: list[str], folder: Path) -> tuple[int, str, bool]:
    left = Path("/tmp") / SIGN
    left.unlink(missing_ok=True)
    (folder / name).write_text(text, encoding="utf-8")
    done = subprocess.run(command, cwd=folder, capture_output=True, text=True, timeout=120, check=False)
    signed = left.exists() or SIGN in done.stdout + done.stderr
    left.unlink(missing_ok=True)
    return done.returncode, done.stdout + done.stderr, signed


def body(work: Path) -> None:
    tested = 0
    for language, (name, text, command, used, unused, outside) in PROGRAMS.items():
        needs = command[2].split()[0] if command[0] == "sh" else command[0]
        if shutil.which(needs) is None:
            print(f"SKIP {language}: {needs} is not installed here")
            continue
        tested += 1
        folder = work / name
        folder.mkdir()
        plain = run(name, text, command, folder)
        check(f"{language}: the example works", plain[0] == 0 and "out" in plain[1] and not plain[2], plain[1])
        code, output, signed = run(name, prove_trace.traced(text, name, {used}, SIGN) or "", command, folder)
        check(f"{language}: a sign is left when the function runs", code == 0 and signed and "out" in output, output)
        code, output, signed = run(name, prove_trace.traced(text, name, {unused}, SIGN) or "", command, folder)
        check(f"{language}: none when it does not run", code == 0 and not signed and "out" in output, output)
        code, output, _signed = run(name, prove_trace.spoiled(text), command, folder)
        check(f"{language}: the spoiled file cannot be loaded", code != 0 and "out 1" not in output, output)
        if marked := prove_trace.loaded(text, name, SIGN):
            code, output, signed = run(name, marked, command, folder)
            check(f"{language}: a sign is left when the file is loaded", code == 0 and signed and "out" in output, output)
        check(f"{language}: no sign for a line outside of all functions",
                      prove_trace.traced(text, name, {outside}, SIGN) is None)
    check("some language was tested", tested > 0)
    for name, start, end, command in (
            ("b.py", '"""Doc."""\nfrom __future__ import annotations\n', "import os\nprint(__doc__, os.sep)\n", "python3"),
            ("b.cjs", "#!/usr/bin/env node\n// What\n'use strict';\n", "x = 1;\n", "node"),
            ("b.php", "<?php\ndeclare(strict_types=1);\nnamespace A;\n", "echo __NAMESPACE__;\n", "php"),
            ("b.sh", "#!/bin/sh\n# What\n", "echo out\n", "sh")):
        if shutil.which(command) is None:
            print(f"SKIP the start of {name}: {command} is not installed here")
            continue
        plain = run(name, start + end, [command, name], work)
        code, output, signed = run(name, prove_trace.loaded(start + end, name, SIGN) or "", [command, name], work)
        same = output == plain[1] if plain[0] == 0 else "x is not defined" in output
        check(f"{name}: what has to stand first stays first", signed and code == plain[0] and same, output)
    check("a Python file with a mistake in it has no functions", not prove_trace.parses("def a(:\n", "a.py")
                  and prove_trace.traced("def a(:\n", "a.py", {1}, SIGN) is None)
    check("brackets that do not match are not guessed at",
                  prove_trace.traced("function a() {{\n}\n", "a.js", {1}, SIGN) is None)
    check("a data file has no functions", prove_trace.traced('{"a": 1}\n', "a.json", {1}, SIGN) is None)


if __name__ == "__main__":
    sys.exit(harness.run("prove-trace-", body, lambda: (passed, failed)))
