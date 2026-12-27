#!/usr/bin/env python3
"""Builds the fast hook program for a release: `python3 fast/build.py [folder]`.

Six files, one for each system, and Go's licence go to the folder (default .claude/tmp/fast); upload them as assets
of the release. Their checksums go to plugin/scripts/fast.sums, which is committed with the version bump, because
fast_install.py accepts no download that is not listed there. The same sources and Go version make the same bytes on
every machine.

The program holds two files made from the Python rules, which `python3 tests/guard_fuzz.py record` writes after it
has compared the two: rules.txt, the checksum of every Python file the program answers for, and marks.txt, the
markers that silence a check.
"""
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent / "plugin"
SYSTEMS = [(system, chip) for system in ("linux", "darwin", "windows") for chip in ("amd64", "arm64")]
GO = "go1.27.5"  # with another version the bytes, and so the checksums, would differ
HOOKS = ("scripts/launch.py", "scripts/guard.py", "scripts/log_event.py", "scripts/session_start.py",
         "scripts/context_budget.py", "tools/slopstop/slop.py")
TOKEN = re.compile(r"\[(?:\\.|[^\]\\])*\]|\\.|.", re.DOTALL)  # of a regular expression


def rule_files(plugin: Path = PLUGIN) -> list[str]:
    """The Python files the fast program answers for: the hooks and all they import from the plugin."""
    found, todo = set(), [plugin / name for name in HOOKS]
    while todo:
        path = todo.pop()
        if path in found:
            continue
        found.add(path)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module]
            elif isinstance(node, ast.Call) and ast.unparse(node.func).endswith("import_module"):
                names = [node.args[0].value] if isinstance(node.args[0], ast.Constant) else []
            for name in names:
                for folder in (plugin / "scripts", plugin / "tools" / "slopstop"):
                    # the selftest is only a command of slop.py, no part of a hook
                    if name != "selftest" and (file := folder / f"{name}.py").is_file():
                        todo.append(file)
    return sorted(path.relative_to(plugin).as_posix() for path in found)


def rules(plugin: Path = PLUGIN) -> str:
    return "".join(f"{hashlib.sha256((plugin / name).read_bytes()).hexdigest()}  {name}\n" for name in rule_files(plugin))


def group_end(pattern: str, at: int) -> int:
    """Where the group that opens at `at` ends."""
    depth = 0
    for token in TOKEN.finditer(pattern, at):
        depth += {"(": 1, ")": -1}.get(token[0], 0)
        if not depth:
            return token.end()
    raise ValueError(f"a group without an end in {pattern}")


def marks() -> str:
    """slop.py's SUPPRESS for Go, which has no lookahead. It may only match more: slop.py blanks out strings and
    comments first, so a gap may hold anything here, and what must follow a marker is not asked."""
    sys.path.insert(0, str(PLUGIN / "tools" / "slopstop"))
    import slop

    pattern, out, at = slop.SUPPRESS.pattern, "", 0
    while at < len(pattern):
        if pattern.startswith(("(?=", "(?!"), at):
            at = group_end(pattern, at)
        elif start := re.compile(r"\^\\s\*(?=\w)").match(pattern, at):
            out, at = out + r"\b", start.end()
        elif pattern[at] == "^":
            at += 1
        elif gap := re.compile(r"\\s[*+]").match(pattern, at):
            out, at = out + r"[^\n]*", gap.end()
        else:
            token = TOKEN.match(pattern, at)
            out, at = out + token[0], token.end()
    return out + "\n"


def out_of_date() -> list[str]:
    """Which of the files made from the Python rules no longer fit them."""
    return [name for name, text in (("rules.txt", rules()), ("marks.txt", marks()))
            if not (HERE / name).is_file() or (HERE / name).read_text(encoding="utf-8") != text]


def build(target: Path, version: str, system: str = "", chip: str = "", source: Path = HERE) -> None:
    """One program; without a system, for the machine this runs on."""
    env = {**os.environ, "CGO_ENABLED": "0", "GOFLAGS": "", "GOEXPERIMENT": "", "GOWORK": "off", "GOAMD64": "v1",
           "GOARM64": "v8.0", "GOFIPS140": "off", **({"GOOS": system, "GOARCH": chip} if system else {})}
    subprocess.run(["go", "build", "-trimpath", "-buildvcs=false", "-ldflags", f"-s -w -X main.version={version}",
                    "-o", str(target), "."], cwd=source, env=env, check=True)


def main() -> int:
    go, root = subprocess.run(["go", "env", "GOVERSION", "GOROOT"], cwd=HERE, capture_output=True, text=True,
                              check=True).stdout.splitlines()
    if go != GO:
        raise SystemExit(f"a release is built with {GO}, this is {go}: set GOTOOLCHAIN={GO}")
    if old := out_of_date():
        raise SystemExit(f"{' and '.join(old)} no longer fit the Python rules: compare with python3 tests/guard_fuzz.py record")
    out = Path(sys.argv[1] if len(sys.argv) > 1 else HERE.parent / ".claude" / "tmp" / "fast").resolve()
    out.mkdir(parents=True, exist_ok=True)
    version = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    sums = ""
    for system, chip in SYSTEMS:
        name = f"nonslop-hook-{version}-{system}-{chip}{'.exe' if system == 'windows' else ''}"
        build(out / name, version, system, chip)
        sums += f"{hashlib.sha256((out / name).read_bytes()).hexdigest()}  {name}\n"
    # the programs hold Go's runtime and library, whose licence asks for its text to go with them
    shutil.copyfile(Path(root, "LICENSE"), out / "nonslop-hook-LICENSE-go.txt")
    (PLUGIN / "scripts" / "fast.sums").write_text(sums, encoding="utf-8")
    print(f"{sums}\nin {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
