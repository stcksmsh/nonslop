"""Scope paths a brief could be misread by: a backticked word that is no path, and brackets or braces that
splitting would cut. Run: python3 tests/test_slice_paths.py
"""
import importlib
import sys
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
slices = importlib.import_module("slices")

passed = failed = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global passed, failed
    passed, failed = passed + ok, failed + (not ok)
    if not ok:
        print(f"FAIL {name}: {detail}")


def parsed(root: Path, scope: str) -> tuple[list[str], str]:
    fields, problems = slices.parse_brief(f"# x\n\n## Task\nt\n\n## Branch\nclaude/x\n\n## Scope\nIn: {scope}\n\n"
                                          "## Done means\n1. src/a.py prints x when run with python3\n", "claude/", root)
    return fields["scope_in"], "; ".join(problems)


def body(root: Path) -> None:
    (root / "Makefile").write_text("x", encoding="utf-8")
    for path in ("src/a.py", "tests/t.py"):
        (root / path).parent.mkdir(exist_ok=True)
        (root / path).write_text("x", encoding="utf-8")
    for scope, paths in {
        "`Makefile`, `README.md`, `./LICENSE`, `src`": ["Makefile", "README.md", "LICENSE", "src"],
        "app/[id]/page.tsx, app/(auth)/login/page.tsx": ["app/[id]/page.tsx", "app/(auth)/login/page.tsx"],
        "src/a.py (tests/t.py, lib/l.py)": ["src/a.py", "tests/t.py", "lib/l.py"],
        "(src/a.py, lib/l.py), app/{id}/x": ["src/a.py", "lib/l.py", "app/{id}/x"],
    }.items():
        got, problems = parsed(root, scope)
        check(f"scope `{scope}` is read", got == paths and not problems, (got, problems))
    got, problems = parsed(root, "(parser, lexer)")
    check("round brackets on their own holding words are refused, not cut",
          "words that are not paths: parser, lexer;" in problems, (got, problems))
    got, problems = parsed(root, "src/a.py, `Dockerfile`")
    check("an untracked root file is refused with how to write it", "`./Dockerfile`" in problems, (got, problems))
    for word in ("parse_brief", "LICENCE", "the"):
        got, problems = parsed(root, f"src/a.py, `{word}`")
        check(f"a backticked `{word}` is refused", f"words that are not paths: {word};" in problems, (got, problems))
    for cut in ("src/(lib, docs)", "src/(lib docs)/x.ts", "(lib, docs)/x.ts", "src/(lib,", "src/{a,b}.ts",
                "src/{a, b}.ts", "{src/a.py, lib/l.py}", "app/(auth)/{a,b}", "[src/a.py, lib/l.py]", "[a.ts, b.ts]",
                "[a.ts b.ts]", "[a.ts,", "[`a.ts`, b.ts]"):
        got, problems = parsed(root, cut)
        check(f"scope `{cut}` is refused, naming backticks, not cut",
              f"nor a list of paths that do: {cut.rstrip(',')}" in problems and "between backticks" in problems,
              (got, problems))


def main() -> int:
    return run("slice-paths-", body, lambda: (passed, failed))


if __name__ == "__main__":
    sys.exit(main())
