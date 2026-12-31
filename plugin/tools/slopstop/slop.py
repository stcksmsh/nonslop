#!/usr/bin/env python3
"""slopstop: wire existing OSS linters into a diff-aware, token-free slop gate.

Stdlib only. External tools are optional; each is used when installed.
  slop hook pre|post|stop     Claude Code hooks (JSON on stdin)
  slop check [--base REF | --staged | --all] [--fast] [--json] [--config-ref REF]
  slop doctor                 which tools are available for this repo
  slop init                   wire hooks + CLAUDE.md block + .slop.toml into a repo
  slop install-global         install user-wide (upgrade-proof path); see `slop help install-global`
  slop selftest               run bundled fixtures
"""
from __future__ import annotations

import ast
import contextlib
import builtins
import fnmatch
import functools
import hashlib
import importlib.util
import itertools
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import warnings
from collections import Counter
from dataclasses import dataclass, field, asdict, replace
from pathlib import Path

try:
    import tomllib
except ImportError:  # py<3.11
    tomllib = None
try:
    import fcntl
except ImportError:  # Windows: no advisory locks; releases are then last-writer-wins
    fcntl = None

KIT = Path(__file__).resolve().parent
RULES = KIT / "rules"

# --------------------------------------------------------------------------- languages

LANG_BY_EXT = {
    ".rs": "rust", ".py": "python", ".pyi": "python",
    ".kt": "kotlin", ".kts": "kotlin", ".java": "java",
    ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
    ".hpp": "cpp", ".hh": "cpp", ".hxx": "cpp",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "tsx",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
    ".astro": "astro", ".svelte": "svelte", ".vue": "vue",
    ".go": "go", ".lua": "lua",
    ".sh": "bash", ".bash": "bash", ".zsh": "bash",
    ".glsl": "glsl", ".vert": "glsl", ".frag": "glsl", ".comp": "glsl", ".wgsl": "wgsl",
    ".css": "css", ".scss": "css",
    # no adapter reads these; the diff checks (stubs, TODOs, chat residue, debug, assertions) still apply
    ".rb": "ruby", ".php": "php", ".swift": "swift", ".cs": "csharp", ".dart": "dart",
}
HASH_COMMENT = {"python", "bash", "ruby"}
DASH_COMMENT = {"lua"}
WEB = {"typescript", "tsx", "javascript", "astro", "svelte", "vue", "css"}

# interpreter in a `#!` line (version suffix stripped) -> language, for scripts with no extension
LANG_BY_INTERP = {"python": "python", "sh": "bash", "bash": "bash", "zsh": "bash", "dash": "bash", "ksh": "bash",
                  "node": "javascript", "nodejs": "javascript", "lua": "lua", "ruby": "ruby", "php": "php"}
SHEBANG = re.compile(rb"#!\s*(\S+)([^\r\n]*)")

def lang_of(path: str, root: Path | None = None) -> str | None:
    """Language by extension; a file with none (and a `root` to read it from) goes by its shebang."""
    suffix = Path(path).suffix.lower()
    if suffix or root is None:
        return LANG_BY_EXT.get(suffix)
    f = root / path
    try:  # is_file first: opening a FIFO would block
        if not f.is_file():
            return None
        with f.open("rb") as fh:
            head = fh.readline(256)
    except OSError:  # deleted or unreadable: no language, like any unknown file
        return None
    m = SHEBANG.match(head)
    if not m:
        return None
    prog = m.group(1).decode(errors="replace").rsplit("/", 1)[-1]
    if prog == "env":  # `env -S python3 -u`, `env FOO=1 bash`, `env -u VAR ruby`: the first word that is a program
        words, prog = iter(m.group(2).decode(errors="replace").split()), ""
        for a in words:
            if a == "-u":
                next(words, None)  # its argument is a variable name
            elif a[:1] != "-" and "=" not in a:
                prog = a
                break
    return LANG_BY_INTERP.get(re.sub(r"[\d.]+$", "", prog))

# The file names a test runner collects.
TEST_NAME = re.compile(r"test_.*\.py$|.*_test\.(py|go|rs)$|.*\.(test|spec)\.[jt]sx?$|.*Test\.(kt|java)$")

def is_test_path(p: str) -> bool:
    p = p.replace("\\", "/")
    name = Path(p).name
    return bool(
        re.search(r"(^|/)(tests?|__tests__|spec|androidTest|testFixtures)/", p)
        or TEST_NAME.match(name)
    )

# --------------------------------------------------------------------------- config

DEFAULTS = {
    "base": "auto",              # auto | HEAD | <ref>
    "max_findings": 8,
    "stop_retries": 2,           # times Stop may block on the same findings before letting go
    "exclude": ["target/**", "build/**", "dist/**", "node_modules/**", ".git/**",
                "**/generated/**", "**/*.min.js", "vendor/**", ".venv/**", "venv/**"],
    "protected": [],             # extra globs agents may not edit
    "disable": [],               # rule ids (or prefixes ending in *) to drop
    "warn": [],                  # rule ids forced to warn
    "block": [],                 # rule ids forced to block
    "jscpd_min_tokens": 50,
    "allow_suppressions": False, # True = guard lets agents add #[allow]/noqa/etc.
    "large_file_lines": 1500,
    "allow_suppress": [],        # substrings of suppressions agents may add, e.g. "clippy::too_many_arguments"
    "clone_min_lines": 8,        # near-duplicate-code: min lines of an added block matching existing code
}

PROTECTED_DEFAULT = [
    ".slop.toml", ".nonslop.toml", ".slop/**", ".claude/settings.json", ".claude/settings.local.json",
    ".claude/hooks/**",
    "clippy.toml", ".clippy.toml", "ruff.toml", ".ruff.toml", "pyrightconfig.json",
    "biome.json", "biome.jsonc", ".eslintrc*", "eslint.config.*",
    "detekt.yml", "detekt.yaml", "config/detekt/**", "selene.toml", ".jscpd.json",
    ".gitleaks.toml", "sgconfig.yml", ".golangci.yml", ".golangci.yaml", ".clang-tidy",
    ".pre-commit-config.yaml", "lefthook.yml", ".github/workflows/**", ".git/hooks/**",
    # test-runner and formatter configuration decides what a gate command checks
    "pytest.ini", "tox.ini", "conftest.py", "setup.cfg", "mypy.ini", ".mypy.ini", ".flake8", ".coveragerc",
    "jest.config.*", "vitest.config.*", "vitest.workspace.*", ".mocharc*", "karma.conf.*",
    "rustfmt.toml", ".rustfmt.toml", "deny.toml", ".cargo/config.toml", ".cargo/config",
    ".husky/**", "lefthook-local.yml", ".lefthook.yml",
    # the gate's own state: retry counters and the hit log
    ".git/slopstop/**", "*/slopstop/stop.json", "*/slopstop/released.json", "*/slopstop/hits.jsonl",
]
# Test runner setup that a new package brings with it; new_gate_passes lets these in where no code was.
RUNNER_CONFIGS = ("jest.config.*", "vitest.config.*", "vitest.workspace.*", ".mocharc*", "karma.conf.*")
# nonslop's own settings and git hook managers: new ones are as much a gate as changed ones
NEVER_NEW = {".slop.toml", ".nonslop.toml", ".pre-commit-config.yaml", "lefthook.yml", "lefthook-local.yml",
             ".lefthook.yml"}
# Scripts a project names as a gate command are gates too (see gate_scripts).
SCRIPT_SUFFIXES = (".sh", ".bash", ".zsh", ".ps1", ".cmd", ".bat")
TASK_FILES = {"make": ("Makefile", "makefile", "GNUmakefile"), "just": ("justfile", "Justfile", ".justfile"),
              "task": ("Taskfile.yml", "Taskfile.yaml")}
# manifest files: only the lint-related parts are protected
MANIFEST_LINT = {
    "Cargo.toml": r"clippy::|^\s*lints\s*[.=]",
    "pyproject.toml": r"^\s*(ignore|extend-ignore|per-file-ignores|select|exclude)\s*=",
    "package.json": r"\"(pre|post)?(lint|typecheck|check|test)(:[\w:.-]+)?\"\s*:|eslint|biome",
    "build.gradle.kts": r"detekt|ktlint|allWarningsAsErrors|lint\s*\{",
    "build.gradle": r"detekt|ktlint|allWarningsAsErrors|lint\s*\{",
    "tsconfig.json": r"\"(strict\w*|noImplicit\w+|noUnused\w+|skipLibCheck|exactOptional\w+|noUnchecked\w+|allowJs|checkJs)\"",
}
TOML_LINT_SECTION = re.compile(r"^\[+\s*((workspace\.)?lints|tool\.(ruff|pyright|basedpyright|mypy|vulture|pytest|coverage))\b")

def lint_lines(name: str, text: str) -> set[str]:
    """Lint-relevant lines of a manifest; a change to this set = gate tampering."""
    rx = re.compile(MANIFEST_LINT.get(name, r"$^"))
    out, section = set(), None
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if name.endswith(".toml") and s.startswith("["):
            section = s if TOML_LINT_SECTION.match(s) else None
            if section:
                out.add(s)
            continue
        if section:
            out.add(f"{section} {s}")
        elif rx.search(line) and (not name.endswith(".toml") or name == "Cargo.toml"):
            out.add(s)
    return out

# nonslop keeps slop settings in the [slop] table of the project's .nonslop.toml; a standalone
# .slop.toml still works, so the kit can be used (and split back out) on its own.
CONFIG_FILES = (".nonslop.toml", ".slop.toml")

def config_file(root: Path) -> Path | None:
    return next((root / n for n in CONFIG_FILES if (root / n).exists()), None)

def load_config(root: Path, ref: str | None = None) -> dict:
    """`ref`: read .nonslop.toml as committed at that ref, not the checkout's, so a branch under
    check cannot switch off the checks that judge it."""
    cfg = dict(DEFAULTS)
    if ref:
        r = sh(["git", "show", f"{ref}:.nonslop.toml"], root)
        if r.returncode != 0:  # falling back to the checkout's file would hand the branch its own judge
            sys.exit(f"slopstop: no .nonslop.toml at {ref}: {r.stderr.strip()}")
        name, text = ".nonslop.toml", r.stdout
    else:
        f = config_file(root)
        name, text = (f.name, f.read_text()) if f else (None, None)
    if text is not None and tomllib:
        try:
            data = tomllib.loads(text)
            # .nonslop.toml holds other tables too, so only its [slop] table is slop config
            user = data.get("slop", {}) if name == ".nonslop.toml" else data.get("slop", data)
            for k in ("exclude", "protected"):  # lists extend the defaults
                if k in user:
                    user[k] = list(DEFAULTS[k]) + list(user[k])
            cfg.update(user)
            if name == ".nonslop.toml":
                cfg["protected"] = list(cfg["protected"]) + gate_scripts(data.get("commands", {}), root)
        except Exception as e:  # bad config should not brick the agent
            print(f"slop: ignoring bad {name}: {e}", file=sys.stderr)
    return cfg

def gate_scripts(commands: dict, root: Path) -> list[str]:
    """Files a project's gate commands run: a script named in the command, or the task file of
    `make`/`just`/`task`. Editing one changes what the gate checks, so they are protected."""
    out: list[str] = []
    for command in commands.values():
        words = str(command).split()
        if not words:
            continue
        out += [w.removeprefix("./") for w in words if w.endswith(SCRIPT_SUFFIXES) and (root / w).is_file()]
        out += [n for n in TASK_FILES.get(Path(words[0]).name, ()) if (root / n).is_file()]
    return out

# --------------------------------------------------------------------------- findings

@dataclass
class Finding:
    rule: str
    file: str
    line: int
    msg: str
    sev: str = "block"    # block | warn
    tool: str = "slop"
    hint: str = ""
    text: str = field(default="", repr=False)
    parts = ()  # the findings a joined one stands for; no annotation, so no field and not in --json

    def fp(self) -> str:
        return hashlib.sha1(f"{self.rule}|{self.file}|{self.text.strip()}".encode()).hexdigest()[:12]

def apply_policy(fs: list[Finding], cfg: dict) -> list[Finding]:
    def match(rule, pats):
        return any(rule == p or (p.endswith("*") and rule.startswith(p[:-1])) for p in pats)
    out = []
    for f in fs:
        if match(f.rule, cfg["disable"]):
            continue
        if match(f.rule, cfg["warn"]):
            f.sev = "warn"
        if match(f.rule, cfg["block"]):
            f.sev = "block"
        out.append(f)
    # dedupe
    seen, uniq = set(), []
    for f in out:
        k = (f.rule, f.file, f.line)
        if k not in seen:
            seen.add(k)
            uniq.append(f)
    uniq.sort(key=lambda f: (f.sev != "block", f.file, f.line))
    return uniq

# --------------------------------------------------------------------------- git / diff

def sh(cmd: list[str], cwd: Path, timeout: int = 300, stdin: str | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors="replace", timeout=timeout,
                              input=stdin)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"timeout after {timeout}s")
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", "not found")

def git_root(start: Path) -> Path | None:
    r = sh(["git", "rev-parse", "--show-toplevel"], start)
    return Path(r.stdout.strip()) if r.returncode == 0 else None

def resolve_base(root: Path, cfg: dict) -> str:
    base = cfg["base"]
    if base != "auto":
        return base
    branch = sh(["git", "rev-parse", "--abbrev-ref", "HEAD"], root).stdout.strip()
    for cand in ["origin/HEAD", "origin/main", "origin/master", "main", "master"]:
        if sh(["git", "rev-parse", "--verify", "-q", cand], root).returncode != 0:
            continue
        name = sh(["git", "rev-parse", "--abbrev-ref", cand], root).stdout.strip()
        if name.split("/")[-1] == branch:
            return "HEAD"  # on the default branch: only uncommitted work is "new"
        mb = sh(["git", "merge-base", "HEAD", cand], root)
        if mb.returncode == 0:
            return mb.stdout.strip()
    return "HEAD"

@dataclass
class FileDiff:
    path: str                      # repo-relative
    added: dict[int, str] = field(default_factory=dict)   # new line no -> text
    removed: list[str] = field(default_factory=list)
    deleted: bool = False
    new_file: bool = False
    base: str | None = None        # ref the diff is against (None = no base text)
    staged: bool = False           # the diff is of the index, not the working tree

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")

def parse_diff(text: str) -> dict[str, FileDiff]:
    files: dict[str, FileDiff] = {}
    cur: FileDiff | None = None
    ln = 0
    old_path = None
    in_hunk = False  # there, `--- x` and `+++ x` are a removed `-- x` and an added `++ x`
    for raw in text.splitlines():
        if raw.startswith("diff --git"):
            cur, old_path, in_hunk = None, None, False
            continue
        # git ends a header path that has a space with a tab
        if not in_hunk and raw.startswith("--- "):
            old_path = raw[4:].removesuffix("\t")
            continue
        if not in_hunk and raw.startswith("+++ "):
            p = raw[4:].removesuffix("\t")
            if p == "/dev/null":
                p = old_path[2:] if old_path and old_path.startswith("a/") else old_path
                cur = files.setdefault(p, FileDiff(p))
                cur.deleted = True
            else:
                p = p[2:] if p.startswith("b/") else p
                cur = files.setdefault(p, FileDiff(p))
                cur.new_file = old_path == "/dev/null"
            continue
        m = HUNK.match(raw)
        if m:
            ln = int(m.group(1))
            in_hunk = True
            continue
        if cur is None:
            continue
        if raw.startswith("+"):
            cur.added[ln] = raw[1:]
            ln += 1
        elif raw.startswith("-"):
            cur.removed.append(raw[1:])
        elif raw.startswith(" "):
            ln += 1
    return files

def unborn(root: Path) -> bool:
    """A repository whose branch has no commit yet."""
    return (sh(["git", "symbolic-ref", "-q", "HEAD"], root).returncode == 0
            and sh(["git", "rev-parse", "--verify", "-q", "HEAD"], root).returncode != 0)

def collect_diff(root: Path, mode: str, base: str | None, only: list[str] | None = None) -> dict[str, FileDiff]:
    """mode: base | staged | all"""
    if mode == "all":
        r = sh(["git", "-c", "core.quotePath=false", "ls-files", "--cached", "--others", "--exclude-standard",
                *(["--", *only] if only else [])], root)
        paths = r.stdout.splitlines() if r.returncode == 0 else [
            str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()]
        return {p: _whole_file(root, p) for p in paths if (root / p).is_file()}
    # --no-renames: a rename would hide that the old path is gone (a test moved to a non-test name)
    # core.quotePath=false: git would otherwise print `"\303\251.py"` for `é.py`
    if (mode == "staged" or base in (None, "HEAD")) and unborn(root):  # no commit: every file is added
        if mode != "staged":
            return {p: replace(d, new_file=True) for p, d in collect_diff(root, "all", None, only).items()}
        base = None
    args = ["git", "-c", "core.quotePath=false", "diff", "--no-color", "--no-ext-diff", "-U0", "--no-renames"]
    args += ["--cached"] if mode == "staged" else [base or "HEAD"]
    if only:
        args += ["--", *only]
    r = sh(args, root)
    if r.returncode != 0:  # an unknown base must not read as "no changes"
        sys.exit(f"slopstop: {' '.join(args)} failed: {(r.stderr.strip().splitlines() or ['no output'])[0]}")
    diffs = parse_diff(r.stdout)
    base = None if mode == "staged" and unborn(root) else "HEAD" if mode == "staged" else (base or "HEAD")
    for d in diffs.values():
        d.base = base
        d.staged = mode == "staged"
    if mode != "staged":  # untracked files count as fully added
        r = sh(["git", "-c", "core.quotePath=false", "ls-files", "--others", "--exclude-standard",
                *(["--", *only] if only else [])], root)
        for p in r.stdout.splitlines():
            if (root / p).is_file():
                diffs[p] = _whole_file(root, p, new=True)
                diffs[p].base = base  # a new protected file is a gate change too
    return diffs

def _whole_file(root: Path, p: str, new: bool = False) -> FileDiff:
    try:
        raw = (root / p).read_bytes()
        lines = [] if b"\0" in raw[:8192] else raw.decode("utf-8", "replace").splitlines()  # skip binaries
    except OSError:
        lines = []
    return FileDiff(p, {i + 1: t for i, t in enumerate(lines)}, new_file=new)

def excluded(p: str, cfg: dict) -> bool:
    return any(fnmatch.fnmatch(p, g) for g in cfg["exclude"])

# --------------------------------------------------------------------------- lexical diff checks
# Run on added/removed lines of any language. These are the agent-specific failure modes
# that file linters can't see because they need the diff.

# Markers that skip a test only in a test file of their own language; elsewhere the same words are ordinary code.
# A Playwright or node skip with a condition is not one of these.
TEST_SKIPS = {
    "js": (r"\b(?:it|test|describe)\.(?:fixme\((?=\s*(?:\)|true\b|[\"'`]|$))|fails\()"
           r"|\b(?:it|test|describe|suite)\.skip" r"If\(\s*(?:true|1|!\s*false|!0)\s*\)"
           r"|\bt\.skip\((?=\s*(?:[\"'`][^\"'`]*[\"'`]\s*)?\))"),
    "ruby": r"^\s*x(?:it|describe|context|specify)\b(?=[\s(]+[\"':A-Z])(?=.*\bdo\b)",
    "jvm": r"\bassume(?:True\s*\(\s*(?:[^(),]*,\s*)?false|False\s*\(\s*(?:[^(),]*,\s*)?true)(?=\s*[,)])",
}
FAMILY_LANGS = {"js": {"javascript", "typescript", "tsx"}, "ruby": {"ruby"}, "jvm": {"java", "kotlin"}}

# Skips and ignores silence the test they sit on, so their marker alone is what they silence.
SKIP_MARK = re.compile(
    r"@(Ignore|Disabled)\b|pytest\.mark\.(skip|xfail)|\bpytest\.skip\(|@unittest\.skip|#\[ignore\b"
    r"|\b(it|describe|test|context)\.(skip|only|todo)\(|\b[xf](it|describe|context)\(|t\.Skip(f|Now)?\("
    r"|\.skipTest\(|\braise\s+(?:[\w.]+\.)?SkipTest\b|#\[cfg\(\s*any\(\s*\)\s*\)\]|\bpytest\.importorskip\("
    r"|^//\s*(?:go:build|\+build)\s+ignore\b|" + "|".join(TEST_SKIPS.values())
)
# A build constraint excludes the whole file, so one the file already had is not a new skip.
FILE_SKIP = re.compile(r"^//\s*(?:go:build|\+build)\s+ignore\b", re.MULTILINE)
# A suppression written as code, and one that only works from inside a comment.
CODE_MARK = re.compile(r"#!?\[(allow|expect)\(|@Suppress(Warnings)?\(|^\s*#\s*pragma\s+warning\s+dis" r"able\b|"
                       + SKIP_MARK.pattern)
# the marker words are built from parts: this file is checked by the patterns it defines
BARE_WORDS = r"eslint-dis" r"able|biome-ign" r"ore|@ts-(ignore|nocheck|expect-error)|NOL" r"INT|cppcheck-supp" r"ress|oxlint-dis" r"able|@phpstan-ig" r"nore"
# Directives of other linters, which act only at the start of their comment.
DIRECTIVES = (r"#\s*flake8\s*[:=]\s*no" r"qa|#\s*pylint:\s*dis" r"able|#\s*mypy:\s*ignore[-_]err" r"ors"
              r"|(?:#|//)\s*#?no" r"sec\b|(?:#|//|/\*)\s*NOSO" r"NAR\b|(?://|/\*)\s*istanbul\s+ig" r"nore\b"
              r"|//\s*swiftlint:dis" r"able|#\s*rubocop:dis" r"able")
COMMENT_MARK = re.compile(
    r"#\s*(?:ruff:\s*)?[nN][oO][qQ][aA]|#\s*type:\s*ignore|#\s*pyright:\s*ignore|#\s*pragma:\s*no\s*cover"
    r"|shellcheck\s+disable|selene:\s*allow|//\s*nolint|slop-" r"ok|^//\s*(?:go:build|\+build)\s+ignore\b|" + DIRECTIVES + "|" + BARE_WORDS
)
SUPPRESS = re.compile(CODE_MARK.pattern + "|" + COMMENT_MARK.pattern)
# A middle line of a block comment has no comment token of its own, so a marker opening a line counts.
BARE_MARK = re.compile(r"^\s*(?:" + BARE_WORDS + r")(?!_|\s*=)")
# Some are also ordinary names (a model's fit method, a Skip method): they skip a test only as a statement
# of a JS/TS test file, or in a Go test file.
FOCUS = re.compile(r"[xf](it|describe|context)\(|it\.only\(")
JS_LANGS = {"javascript", "typescript", "tsx"}
JS_TEST = re.compile(r"(\.(test|spec|cy)|Spec)\.[cm]?[jt]sx?$|(^|/)cypress/.*\.[cm]?[jt]sx?$")
# Test files that `is_test_path` and `JS_TEST` do not name: type tests, RSpec and Minitest, JUnit.
MORE_TESTS = re.compile(r"\.test-d\.[cm]?tsx?$|_(spec|test)\.rb$|Tests\.(java|kt)$")
# A `.skip(` on some other object's `test` is that object's method: `runner.test.only(`.
MEMBER_MARK = re.compile(r"(it|describe|test|context)\.(skip|only|todo)\(")
RUST_REASON = re.compile(r'#\[ignore\s*=\s*"\s*[^"\s]')
DIRECTIVE = re.compile(DIRECTIVES)
# `if testing.Short() {` left open for the next line, or still open where the skip stands on its own line.
GO_SHORT = re.compile(r"^\s*if\s+testing\.Short\(\)\s*\{\s*$")
GO_SHORT_SKIP = re.compile(r"^\s*if\s+testing\.Short\(\)\s*\{[^{}]*\bt\.Skip")
NODE_SKIP = re.compile(r"(?<![\w.])t\.skip\(")
# What stands before the brace (or the arrow) that opens a test's callback.
TEST_OPEN = re.compile(r"(?<![\w.])(?:t\.)?(?:test|it)(?:\.\w+)*\s*\((?:[^;{}]|\{[^{}]*\})*?"
                       r"(?:=>|\bfunction\b[^{}()]*\([^()]*\))\s*$")
# Markers whose codes follow after a space (`... no-console`, `... lint/a/b: why`, `... arrayIndexOutOfBounds`).
SPACE_CODES = re.compile(r"eslint|biome|cppcheck|oxlint|swiftlint|rubocop|pragma")
CODE_LIST = r"([\w./@\"'-]+(?:\s*,\s*[\w./@\"'-]+)*)"
# An assertion that cannot fail: it keeps the count up while checking nothing.
TAUTOLOGY = re.compile(
    r"\bassert\s+(True|1|not\s+False)\s*(,|#|$)|\bassert!\(\s*true\s*[,)]|\bassert\(\s*(true|True|1)\s*[,)]"
    r"|\bassert(_eq|Eq|Equal|Equals|Same)?!?\(\s*([\w.\"']+)\s*,\s*\3\s*[,)]"
    r"|\bexpect\(\s*(true|1)\s*\)\.(toBe\(\s*(true|1)\s*\)|toBeTruthy\(\))"
    r"|\bexpect\(\s*([\w.\"']+)\s*\)\.(toBe|toEqual|toStrictEqual)\(\s*\7\s*\)"
    r"|\bassert(True|\.ok|\.True)\(\s*(t\s*,\s*)?(true|True)\s*[,)]|\bassertFalse\(\s*(false|False)\s*[,)]"
    r"|\bassert\s+\(?\s*(?:True|1|not\s+False)\s+or\b|\bassert\b[^#]*\bor\s+(?:True|not\s+False)\s*\)?\s*(?:,|#|$)"
)
# `if False:`, `while 0:`, `if not True:`: the block under it never runs, so its assertions check nothing.
DEAD_IF = re.compile(r"^([ \t]*)(?:el)?(?:if|while)\s+\(?\s*(?:False|0|not\s+(?:True|1))\s*\)?\s*:")
EQ_CALL = re.compile(r"\b(?:assert_eq!|assertEqual)\(")
PRESENT_CALL = re.compile(r"\bassert(?:IsNotNone|True)\(")
FUNC_HEAD = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:def|fn|fun|func|function)\s+(\w+)")
ASSERT_SWALLOW = re.compile(r"\bexcept\s+\(?[^:]*\b(AssertionError|BaseException|Exception)\b|\bexcept\s*:"
                            r"|\bcatch\s*(\(\s*\w*\s*\))?\s*\{\s*\}|\bcatch_unwind\b")
TESTDEF = re.compile(
    r"^\s*(?:async\s+)?def\s+(test_\w+)|^\s*func\s+(Test\w+)\s*\(|\b(?:it|test)\(\s*([\"'`][^\"'`]+)"
    r"|^\s*(#\[(?:\w+::)?test\b)|^\s*(@Test\b)|^\s*(?:public\s+)?fun\s+(`[^`]+`|test\w+)\s*\(", re.M)
# A whole line that only brings names in; a move changes these and relative paths, and nothing else.
IMPORT_LINE = re.compile(
    r"(?:import\s+(?:static\s+|type\s+)?[\w.*]+(?:\s+as\s+\w+)?(?:\s*,\s*[\w.]+(?:\s+as\s+\w+)?)*"
    r"|from\s+[\w.]+\s+import\s+[\w\s,*()]+"
    r"|import\s+(?:[^'\"();=]*\bfrom\s+)?(['\"])[^'\"]*\1"
    r"|require(?:_relative)?(?:\s+|\s*\(\s*)(['\"])[^'\"]*\2\s*\)?"
    r"|(?:pub\s+)?(?:use\s+[\w:{}*,\s]+(?=;)|mod\s+\w+(?=;))"
    r"|#include\s*[<\"][^<>\"]*[>\"])\s*;?"
)
RELATIVE = re.compile(r"""(["'`])(?:\.\.?/)+""")
ASSERT = re.compile(
    r"\bassert(_eq|_ne|_matches)?!?\b|\bassert\w*\(|\bexpect\(|\bXCTAssert|\b(EXPECT|ASSERT)_[A-Z_]+\(|"
    r"\bt\.(Error|Fatal)f?\(|\brequire\.\w+\(|\bshould\w*\(|pytest\.raises|assertThat|\bcheck\(|\bverify\("
)
ASSERT_DEF = re.compile(r"\b(?:def|function|fun|func|fn)\s+\w+\s*\(")
STUB = re.compile(
    r"\btodo!\s*\(|\bunimplemented!\s*\(|raise\s+NotImplementedError|\bTODO\(\s*[\"')]|NotImplementedError\(|"
    r"UnsupportedOperationException\(\s*\"[^\"]*not\s+(yet\s+)?implemented|panic\(\s*\"[^\"]*not\s+implemented|"
    r"throw\s+new\s+Error\(\s*['\"`][^'\"`]*not\s+implemented",
    re.I,
)
# groups of X joined by dashes or dots mask the digits of a number, so they are not a marker
TODO_COMMENT = re.compile(
    r"\b(?:TODO|FIXME|HACK)\b|(?<!X[-.])(?<!\d[-.])(?<!X\) )(?<!X\))\bXXX\b(?![-.]X)(?!\)[ .-]?X)")
# a marker that names its issue is tracked work: advisory
TRACKED_TODO = re.compile(r"\b(?:TODO|FIXME)\b(?:\s*\(\s*(?:[\w./-]+)?#\d+\s*\)|.*https?://\S+/(?:issues?|browse)/[\w-]*\d)")
CHAT = re.compile(  # strong: talks to the user / about the edit itself
    r"\bas (you )?(requested|asked|mentioned|discussed)\b|\bper (your|the user'?s?) request\b|"
    r"\bhere(?:'s| is) (the|an?) (updated|new|fixed|improved|corrected|complete)\b|"
    r"\bI(?:'ve| have) (added|updated|changed|fixed|modified|removed|refactored)\b|"
    r"\b(now|this) (uses|handles|supports) (the )?(new|updated|improved)\b|"
    r"\b(updated|changed|modified|refactored) (to|this to) (use|handle|support)\b|"
    r"\b(in a real|for a real|in production you)\b|\bsimplified (implementation|example)\b|"
    r"^\W*(an? )?simplified version\b|\ba simplified version\b|\bsimplified version for\b|"
    r"\.\.\.\s*(existing|rest of)\b|\b(improved|enhanced|corrected) (version|implementation|logic)\b|"
    r"\b(updated|fixed) (implementation|logic)\b|"
    # a verb right after the noun makes the sentence about data, not about an edit
    r"\b(removed|replaced|deleted)\b(?!\s+(\w+\s+){1,2}(keeps?|retains?|stays?|remains?|holds?|is|are|has|have|still)\b)"
    r".{0,24}\b(old|previous|original|legacy)\b.{0,12}\b(implementation|code|logic|approach|version)\b|"
    r"\bnow using\b|^\s*(added|changed|fixed|updated|refactored)\b\s+(to|for|so|the)\b",
    re.I,
)
HEDGE = re.compile(  # weak: also common in human comments -> advisory
    r"\b(updated|fixed|simplified) version\b|\bfor now\b|\bshould work\b|\bplaceholder\b|"
    r"\b(rest of|remaining) (the )?(code|implementation|logic)\b|"
    r"\byou (can|could|may|might want to) (add|replace|implement|extend|adjust)\b|\bfor simplicity\b",
    re.I,
)
EMOJI = re.compile("[\U0001F300-\U0001FAFF✅❌✨⚠✔✖\U0001F680]")
# What defines the name appended to it: a keyword (generics, a receiver or a generator star may follow),
# a method or function-valued member without one, or a module-level assignment. When unsure, it defines.
DEFINES_KW = (r"\b(?:fn|def|fun|function|func|class|struct|enum|trait|interface|type|const|static|let|val|var|"
              r"object|record)(?=[\s*<])\s*(?:\*\s*)?(?:<.*>\s*)?(?:mut\s+|\([^)]*\)\s*)?(?:[\w<>?]+\.)?")
DEFINES_METHOD = (r"^\s*(?:(?!(?:return|else|if|while|for|switch|new|await|throw|yield)\b)[\w.:<>\[\],?&*]+\s+)*"
                  r"[*&#]?")
METHOD_TAIL = r"\b\s*(?:<[^()]*>)?\s*\((?:[^;]*\)[^;={]*\{|[^;)]*,\s*$|\s*$)"

def defines(name: str) -> re.Pattern:
    n = re.escape(name)
    return re.compile(f"{DEFINES_KW}{n}\\b|{DEFINES_METHOD}{n}{METHOD_TAIL}|^{n}\\s*(?::[^=]*)?=(?![=>])|"
                      f"\\b{n}\\s*[:=]\\s*(?:async\\s+)?(?:function\\b|\\([^)]*\\)\\s*=>|\\w+\\s*=>)")

DEF_NAME = re.compile(
    r"\b(fn|def|fun|function|func|class|struct|enum|trait|interface|type|const|static|let|val|var|object)\s+"
    r"(?:mut\s+)?([A-Za-z_][A-Za-z0-9_]*)"
)
BAD_NAME = re.compile(
    # "backup" is not here: it is a domain noun far more often than a hedge (`delete_backup`, `TrayBackup`).
    r"(_v\d+|(?<=[a-z])V\d+|_(old|fixed|updated|improved|enhanced|better|copy|tmp\d|temp\d|wip)"
    r"|(?<=[a-z])(Fixed|Updated|Improved|Enhanced|Better|Copy))$"
    r"|^(enhanced|improved|better|updated|robust|advanced|optimized|refactored)_"
)
BAD_NAME_OK = re.compile(r"^$")  # (variants of an existing fn, e.g. `render_new` next to `render`, are caught in semantic.py)
NODE_SHEBANG = re.compile(r"#!.*\bnode\b")
# A command-line or build script prints with console.log; that is its output.
CONSOLE = re.compile(r"console\.(log|debug)\(")
BUILD_NAMES = {"build.js", "build.mjs", "build.cjs", "build.ts"}
DEBUG = re.compile(
    r"\bdbg!\s*\(|\bbreakpoint\(\)|pdb\.set_trace\(|\bdebugger;|" + CONSOLE.pattern + "|"
    # a title closed by dashes (`--- report ---`) is output, a bare `---` marker is not
    # one class for the lead-in: two that overlap backtrack over every split of a long line
    r"print(ln!?)?\(\s*f?([\"'])(DEBUG|debug:|>>>|---(?![-\s]*[^-\"'\s][^\"']*---\3\s*\)))|"
    r"System\.out\.println\(\s*\"DEBUG|\bdump\(\$"
)
SECRET = re.compile(
    # AWS publishes that one key as its example; every `sk-` key has a digit, a CSS class need not
    r"AKIA(?!IOSFODNN7EXAMPLE)[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|\bgh[pousr]_[A-Za-z0-9]{36}\b|"
    r"\bsk-(ant-|proj-)?(?=[A-Za-z_-]*\d)[A-Za-z0-9_-]{20,}|\bxox[abprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{35}"
)

def code_part(line: str, lang: str | None) -> str:
    """The line without its trailing comment, so a commented-out assertion does not count as one."""
    tok = "#" if lang in HASH_COMMENT else "--" if lang in DASH_COMMENT else "//"
    i = line.find(tok)
    while i >= 0 and (line[:i].count('"') % 2 or line[:i].count("'") % 2 or (tok == "#" and line[i:i + 2] in ("#[", "#!"))
                      or (lang == "ruby" and line[i:i + 2] == "#{")):
        i = line.find(tok, i + 1)
    return line if i < 0 else line[:i]

def real_asserts(lines, lang: str | None) -> int:
    """Assertions that can fail: comments, tautologies, assertions in a Python `if False:` block and the
    definition of a helper named like an assertion (`def check(`) are not counted; its call sites are."""
    n = 0
    dead = None  # indent of the `if False:` whose block the lines are in
    for line in lines:
        code = ASSERT_DEF.sub("", code_part(line, lang))
        if dead is not None:
            if not code.strip() or len(code) - len(code.lstrip()) > dead:
                continue
            dead = None
        if lang == "python" and (m := DEAD_IF.match(code)):
            dead = len(m.group(1))
            continue
        n += len(ASSERT.findall(code)) - len(TAUTOLOGY.findall(code))
    return n

def dead_blocks(lines: list[str], lang: str | None) -> list[int]:
    """0-based indexes of the Python `if False:`-style headers whose block holds an assertion."""
    if lang != "python":
        return []
    out = []
    for i, line in enumerate(lines):
        m = DEAD_IF.match(code_part(line, lang))
        if not m:
            continue
        body = [code_part(line, lang)[m.end():]]
        for t in lines[i + 1:]:
            c = code_part(t, lang)
            if c.strip() and len(c) - len(c.lstrip()) <= len(m.group(1)):
                break
            body.append(c)
        if any(ASSERT.search(ASSERT_DEF.sub("", c)) for c in body):
            out.append(i)
    return out

def _first_arg(s: str) -> str:
    """`s` up to its first top-level comma or a closing bracket it did not open."""
    depth, quote = 0, None
    for i, c in enumerate(s):
        if quote:
            quote = None if c == quote else quote
        elif c in "\"'":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            if not depth:
                return s[:i]
            depth -= 1
        elif c == "," and not depth:
            return s[:i]
    return s

def assert_subjects(lines, lang: str | None) -> tuple[Counter, Counter]:
    """(compared, present): the `X` of each `assert X == Y`, `assert_eq!(X, Y)` and `assertEqual(X, Y)`, and
    of each presence check `assert X`, `assert X is not None`, `assert!(X.is_some())`, `assertIsNotNone(X)` and
    `assertTrue(X)`, spacing removed."""
    compared, present = Counter(), Counter()
    def norm(x: str) -> str:
        return re.sub(r"\s+", "", x)
    for line in lines:
        code = code_part(line, lang)
        for m in EQ_CALL.finditer(code):
            compared[norm(_first_arg(code[m.end():]))] += 1
        for m in PRESENT_CALL.finditer(code):
            present[norm(_first_arg(code[m.end():]))] += 1
        for m in re.finditer(r"\bassert!\(", code):
            x = _first_arg(code[m.end():]).strip()
            if x.endswith(".is_some()"):
                present[norm(x[:-len(".is_some()")])] += 1
        for m in re.finditer(r"\bassert\s+", code):
            e = _first_arg(code[m.end():])
            if "==" in e:
                compared[norm(e.split("==", 1)[0])] += 1
            else:
                present[norm(re.sub(r"\s+is\s+not\s+None\s*$", "", e))] += 1
    return compared, present

def presence_swap(removed, added, lang: str | None) -> str | None:
    """The `X` whose equality assertion was replaced by a mere presence check on the same `X`."""
    rc, rp = assert_subjects(removed, lang)
    ac, ap = assert_subjects(added, lang)
    return next((x for x in ap if x and ap[x] > rp[x] and rc[x] > ac[x]), None)

def by_function(text: str) -> dict[str, list[str]]:
    """Lines grouped under the name of the function they follow ("" before the first one)."""
    groups: dict[str, list[str]] = {}
    name = ""
    for line in text.splitlines():
        if m := FUNC_HEAD.match(line):
            name = m.group(1)
        groups.setdefault(name, []).append(line)
    return groups

def presence_swap_texts(old: str, new: str, lang: str | None) -> str | None:
    """`presence_swap` within each function, so a comparison dropped in one test and a presence check
    added in another do not pair up."""
    before, after = by_function(old), by_function(new)
    return next((x for name, lines in after.items() if (x := presence_swap(before.get(name, []), lines, lang))), None)

_JUMPS = (ast.Return, ast.Raise, ast.Break, ast.Continue)
# statements whose bodies may not run, or not once each
_COMPOUND = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, getattr(ast, "TryStar", ast.Try), ast.Match, ast.ClassDef,
             ast.FunctionDef, ast.AsyncFunctionDef)
_MUTATORS = {"clear", "pop", "popitem", "remove", "discard"}
_SWALLOWERS = {"raises", "suppress", "assertRaises", "assertRaisesRegex"}

def _bindings(scope) -> Counter:
    """How often each name is bound in `scope` itself, not inside the functions and classes it defines."""
    out: Counter = Counter()
    todo = list(ast.iter_child_nodes(scope))
    while todo:
        n = todo.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out[n.name] += 1
            continue
        if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
            out[n.id] += 1
        elif isinstance(n, ast.arg):
            out[n.arg] += 1
        elif isinstance(n, ast.alias):
            out[(n.asname or n.name).split(".")[0]] += 1
        elif isinstance(n, ast.ExceptHandler) and n.name:
            out[n.name] += 1
        todo += ast.iter_child_nodes(n)
    return out

def _mutated(tree) -> set[str]:
    """Names whose value the file may change without binding them again."""
    out: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Global):
            out.update(n.names)
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in _MUTATORS:
            out.add(_dotted(n.func.value))
        elif isinstance(n, ast.Subscript) and not isinstance(n.ctx, ast.Load):
            out.add(_dotted(n.value))
    return out

def _assigned(body) -> dict:
    """name -> value of the plain assignments that are statements of `body`."""
    out = {}
    for n in body:
        if isinstance(n, (ast.Assign, ast.AnnAssign)):
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            if len(targets) == 1 and isinstance(targets[0], ast.Name):
                out[targets[0].id] = n.value
    return out

def _headers(stmt):
    """The expressions of a statement itself, without the statements under it."""
    for child in ast.iter_child_nodes(stmt):
        if isinstance(child, (ast.stmt, ast.excepthandler, ast.match_case)):
            continue
        yield from [child] if hasattr(child, "lineno") else (c for c in ast.iter_child_nodes(child)
                                                            if hasattr(c, "lineno"))

def _jumps(stmt, kinds=_JUMPS) -> bool:
    defines = isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    return not defines and any(isinstance(n, kinds) for n in ast.walk(stmt))

def _yields(func) -> bool:
    return any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(func))

def _parametrizes(node) -> list:
    return [d for d in node.decorator_list
            if isinstance(d, ast.Call) and (_dotted(d.func) or "").endswith(".parametrize")]

class _Checks:
    """The assertions a Python test file runs, for a few plain shapes only: a statement of a test, of a `for`
    in it over literal cases, or of a helper of the file that such a statement calls. Every other assertion
    counts once, where it is written, and `outside` holds it so that a change cannot add one."""

    def __init__(self, text: str):
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        self.lines = [line.encode() for line in text.split("\n")]
        tree = ast.parse(text)
        defs = (ast.FunctionDef, ast.AsyncFunctionDef)
        top = {n.name: n for n in tree.body if isinstance(n, (*defs, ast.ClassDef))}
        self.module, self.literals, self.mutated = _bindings(tree), _assigned(tree.body), _mutated(tree)
        self.functions = {name: n for name, n in top.items() if isinstance(n, defs)}
        self.credited: set[int] = set()
        self.helped: dict[int, int] = {}
        self.ran = self.cases = 0
        self.run_tests(tree, top)
        self.outside: Counter = Counter()
        for node in ast.walk(tree):
            if isinstance(node, ast.stmt) and id(node) not in self.credited and (n := self.own(node)):
                self.outside[type(node).__name__ + "".join(map(ast.dump, _headers(node)))] += n
        self.total = self.ran + sum(self.outside.values())

    def run_tests(self, tree, top: dict) -> None:
        """Count the tests among the module's definitions, or raise ValueError where a mark hides their runs."""
        defs = (ast.FunctionDef, ast.AsyncFunctionDef)
        if any(isinstance(n, ast.Name) and n.id == "pytestmark" for n in ast.walk(tree)):
            raise ValueError("a module-wide mark may parametrize")
        for node in top.values():
            if isinstance(node, ast.ClassDef):
                if _parametrizes(node):
                    raise ValueError("a parametrized class")
                if node.name.startswith("Test") or node.bases:
                    methods = {n.name: n for n in node.body if isinstance(n, defs)}
                    for f in methods.values():
                        if f.name.startswith("test"):
                            self.test(f, methods)
            elif node.name.startswith("test"):
                self.test(node, {})

    def segment(self, node) -> list[str]:
        # ast.get_source_segment splits the whole file at every call
        part = self.lines[node.lineno - 1:node.end_lineno]
        part[-1] = part[-1][:node.end_col_offset]
        part[0] = part[0][node.col_offset:]
        return [line.decode() for line in part]

    def own(self, stmt) -> int:
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            return 0  # a docstring that talks about asserting
        # a statement with others under it counts for its header alone
        nodes = _headers(stmt) if isinstance(stmt, (*_COMPOUND, ast.With, ast.AsyncWith)) else [stmt]
        return sum(real_asserts(self.segment(n), "python") for n in nodes)

    def count(self, expr, local: dict, bound: Counter) -> int | None:
        """The cases of a literal written in place, or of a name assigned one exactly once."""
        if isinstance(expr, ast.Name):
            if expr.id in self.mutated:
                return None
            if bound[expr.id]:
                expr = local.get(expr.id) if bound[expr.id] == 1 else None
            else:
                expr = self.literals.get(expr.id) if self.module[expr.id] == 1 else None
        if not isinstance(expr, (ast.List, ast.Tuple, ast.Set, ast.Dict)):
            return None
        items = expr.keys if isinstance(expr, ast.Dict) else expr.elts
        if any(x is None or isinstance(x, ast.Starred) for x in items):
            return None
        return len(set(map(ast.dump, items))) if isinstance(expr, (ast.Set, ast.Dict)) else len(items)

    def test(self, f, methods: dict) -> None:
        self.bound = _bindings(f)
        if _yields(f):
            return
        params = 1
        for d in _parametrizes(f):
            values = d.args[1] if len(d.args) > 1 else next(
                (k.value for k in d.keywords if k.arg == "argvalues"), None)
            k = self.count(values, {}, Counter())
            if k is None:
                return
            params *= k
        ran, most = 0, 1
        for i, stmt in enumerate(f.body):
            if isinstance(stmt, (ast.For, ast.AsyncFor)):
                k = self.count(stmt.iter, _assigned(f.body[:i]), self.bound)
                if k is not None and not _jumps(stmt, (ast.Return, ast.Raise, ast.Break)):
                    inner = self.flow(stmt.body, methods)
                    ran += self.credit(stmt, methods) + k * inner
                    most = max(most, k if inner else 1)
                if _jumps(stmt, (ast.Return, ast.Raise)):
                    break
            else:
                ran += self.flow([stmt], methods)
                if _jumps(stmt):
                    break
        self.ran += params * ran
        self.cases += params * most

    def flow(self, body, methods: dict | None) -> int:
        """The assertions of the statements of `body` that always run, once each."""
        n = 0
        for stmt in body:
            if isinstance(stmt, (ast.With, ast.AsyncWith)):
                n += self.credit(stmt, methods)
                names = [_dotted(getattr(i.context_expr, "func", i.context_expr)) or "" for i in stmt.items]
                if not _SWALLOWERS & {x.rsplit(".", 1)[-1] for x in names}:
                    n += self.flow(stmt.body, methods)
            elif not isinstance(stmt, _COMPOUND):
                n += self.credit(stmt, methods)
            if _jumps(stmt):
                break
        return n

    def credit(self, stmt, methods: dict | None) -> int:
        """One run of `stmt`: its own assertions, or those of the helper it calls. `methods` is None in a
        helper, whose calls are not followed."""
        self.credited.add(id(stmt))
        n = self.own(stmt)
        helper = None if methods is None else self.helper(stmt, methods)
        if helper is None:
            return n
        if id(helper) not in self.helped:
            self.helped[id(helper)] = self.flow(helper.body, None)
        # a call whose name reads as an assertion is not counted a second time
        return max(n, self.helped[id(helper)])

    def helper(self, stmt, methods: dict):
        """The function of this file that the statement `stmt` calls directly."""
        value = stmt.value if isinstance(stmt, (ast.Expr, ast.Assign, ast.AnnAssign, ast.Return)) else None
        awaited = isinstance(value, ast.Await)
        call = value.value if awaited else value
        if not isinstance(call, ast.Call):
            return None
        name = _dotted(call.func) or ""
        if name.startswith("self."):
            f = methods.get(name[5:])
        else:
            f = self.functions.get(name) if not self.bound[name] and self.module[name] == 1 else None
        if f is None or f.name.startswith("test") or f.decorator_list or _yields(f):
            return None
        return f if isinstance(f, ast.AsyncFunctionDef) == awaited else None

def checks_kept(old: str, new: str, lang: str | None) -> tuple[bool, bool]:
    """(assertions, tests): whether a refactor that writes fewer of them visibly still runs as many."""
    if lang != "python":
        return False, False
    try:
        before, after = _Checks(old), _Checks(new)
    except (SyntaxError, ValueError, TypeError, AttributeError, IndexError, KeyError, OverflowError,
            RecursionError, MemoryError):
        return False, False
    kept = before.total > 0 and after.total >= before.total and not after.outside - before.outside
    return kept, kept and after.cases >= before.cases

def _pairs(test) -> Counter:
    """What one `assert` checks: the sides of an `and` apart and, for `==` alone, tuples of one length pairwise
    (`(a, b) < (c, d)` is not `a < c` and `b < d`). A pair of equal sides checks nothing."""
    out: Counter = Counter()
    for t in test.values if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And) else [test]:
        if not (isinstance(t, ast.Compare) and len(t.ops) == 1):
            out[ast.dump(t)] += 1
            continue
        left, right = t.left, t.comparators[0]
        paired = (isinstance(t.ops[0], ast.Eq) and isinstance(left, ast.Tuple) and isinstance(right, ast.Tuple)
                  and len(left.elts) == len(right.elts)
                  and not any(isinstance(e, ast.Starred) for e in left.elts + right.elts))
        for a, b in zip(left.elts, right.elts) if paired else [(left, right)]:
            if (x := ast.dump(a)) != (y := ast.dump(b)):
                out[type(t.ops[0]).__name__, x, y] += 1
    return out

def _runs(body, loops: bool = False):
    """The simple statements of `body` that run on every call: its own and those of its `with` blocks (and,
    with `loops`, its `for` blocks), up to the first statement that can return or raise."""
    for stmt in body:
        inside = isinstance(stmt, (ast.With, ast.AsyncWith)) or (loops and isinstance(stmt, (ast.For, ast.AsyncFor)))
        # a `with` that expects or swallows the failure does not hold what is under it
        if inside and not any(w in ast.dump(i) for i in getattr(stmt, "items", ()) for w in ("suppress", "raises")):
            yield from _runs(stmt.body, loops)
        if _jumps(stmt, (ast.Return, ast.Raise)):
            return
        if isinstance(stmt, (ast.Assert, ast.Expr, ast.Assign, ast.AnnAssign)):
            yield stmt

def _tests(tree):
    """(name, function) for each test: a module's `test*` functions, and the `test*` methods of a `Test*`
    class or a TestCase."""
    for node in tree.body:
        if isinstance(node, _DEFS) and node.name.startswith("test"):
            yield node.name, node
        elif isinstance(node, ast.ClassDef) and (node.name.startswith("Test") or any(
                (_dotted(b) or "").endswith("TestCase") for b in node.bases)):
            for f in node.body:
                if isinstance(f, _DEFS) and f.name.startswith("test"):
                    yield f"{node.name}.{f.name}", f

def _asserting(stmt) -> bool:
    return real_asserts([ast.unparse(stmt)], "python") > 0

def _words(*nodes) -> set:
    """The names, attributes and constants under `nodes`."""
    out = set()
    for n in (m for node in nodes for m in ast.walk(node)):
        if isinstance(n, ast.Name):
            out.add(n.id)
        elif isinstance(n, ast.Attribute):
            out.add(n.attr)
        elif isinstance(n, ast.Constant):
            out.add((type(n.value).__name__, repr(n.value)))
    return out

def _assertions(tree) -> tuple[Counter, Counter, Counter, dict]:
    """(run, other, calls, nodes) of a test file: the `assert`s each test runs on every call, all the other
    `assert`s, and the calls the tests make on every run."""
    run, calls, nodes, ran = Counter(), Counter(), {}, set()
    for name, f in _tests(tree):
        for stmt in _runs(f.body):
            if isinstance(stmt, ast.Assert) and _asserting(stmt):
                ran.add(id(stmt))
                key = name, ast.dump(stmt.test)
                run[key] += 1
                nodes[key] = stmt.test
            elif isinstance(stmt, ast.Expr):
                call = stmt.value.value if isinstance(stmt.value, ast.Await) else stmt.value
                if isinstance(call, ast.Call):
                    key = name, ast.dump(call)
                    calls[key] += 1
                    nodes[key] = call
    other = Counter(ast.dump(n.test) for n in ast.walk(tree)
                    if isinstance(n, ast.Assert) and id(n) not in ran and _asserting(n))
    return run, other, calls, nodes

def _merged(added: Counter, nodes: dict) -> Counter:
    """(test, comparison) -> how often the new asserts of that test make it."""
    merged: Counter = Counter()
    for (name, dumped), n in added.items():
        for pair, m in _pairs(nodes[name, dumped]).items():
            merged[name, pair] += n * m
    return merged

def _offers(tree, added: Counter, nodes: dict) -> list:
    """[test, what the call and the helper name, assertions not yet claimed] for each new call to a function
    of the file that asserts."""
    helpers = {f.name: f for c in [tree, *(n for n in tree.body if isinstance(n, ast.ClassDef))]
               for f in c.body if isinstance(f, _DEFS) and not f.name.startswith("test")}
    offered = []
    for (name, dumped), n in added.items():
        call = nodes[name, dumped]
        helper = helpers.get((_dotted(call.func) or "").removeprefix("self."))
        if helper and (held := sum(_asserting(s) for s in _runs(helper.body, loops=True))):
            offered += [[name, _words(call, *helper.body), held] for _ in range(n)]
    return offered

def _covered(lost: Counter, nodes: dict, merged: Counter, offered: list) -> bool:
    """Whether every lost assert is claimed by new comparisons or by a helper call, each usable once."""
    for (name, dumped), n in lost.items():
        test = nodes[name, dumped]
        for _ in range(n):
            need = Counter({(name, pair): m for pair, m in _pairs(test).items()})
            if need and not need - merged:
                merged -= need
                continue
            slot = next((o for o in offered if o[0] == name and o[2] and _words(test) <= o[1]), None)
            if not slot:
                return False
            slot[2] -= 1
    return True

def asserts_moved(old: str, new: str, lang: str | None) -> bool:
    """Whether each assertion a Python test file lost is still made: its comparisons by the new asserts of the
    same test, or by a new call there to a function of the file that asserts and names all it named."""
    if lang != "python":
        return False
    try:
        before, after = ast.parse(old), ast.parse(new)
        run0, other0, calls0, nodes = _assertions(before)
        run1, other1, calls1, new_nodes = _assertions(after)
        # assertions that are no `assert` statement must not get fewer
        rest = [real_asserts(t.splitlines(), lang) - sum(run.values()) - sum(other.values())
                for t, run, other in ((old, run0, other0), (new, run1, other1))]
        if other0 - other1 or rest[1] < rest[0]:
            return False
        return _covered(run0 - run1, nodes, _merged(run1 - run0, new_nodes),
                        _offers(after, calls1 - calls0, new_nodes))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False

# A bare `return` opening a test body, in the languages `ast` does not read. The brace has to be the test's own.
EMPTIED = re.compile(
    r"(?:^[ \t]*func\s+Test\w+\s*\([^)\n]*\)\s*"
    r"|(?<![\w.])(?:it|test)\(\s*(?:\"[^\"\n]*\"|'[^'\n]*'|`[^`\n]*`)\s*,\s*(?:async\s+)?(?:function\b\s*\w*\s*)?"
    r"(?:\([^()\n]*\)|\w+)\s*(?:=>\s*)?"
    r"|#\[(?:\w+::)?test\]\s*(?:pub\s+)?(?:async\s+)?fn\s+\w+\s*\([^)\n]*\)[^\n{]*"
    r"|@Test\b(?:\([^)\n]*\))?\s*(?:[\w<>]+\s+)*\w+\s*\([^)\n]*\)[^\n{=]*)"
    r"\{(?:[ \t]*\n(?:[ \t]*(?://[^\n]*)?\n)*)?[ \t]*return[ \t]*;?[ \t]*(?=\n|\}|$)", re.M)

def emptied_tests(text: str, lang: str | None) -> int:
    """Tests whose first statement returns, so nothing after it runs."""
    if lang != "python":
        return len(EMPTIED.findall(text))
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return 0
    n = 0
    for _, f in _tests(tree):
        body = f.body[1:] if ast.get_docstring(f) is not None else f.body
        first = body[0] if body else None
        if isinstance(first, ast.Return) and (first.value is None or (
                isinstance(first.value, ast.Constant) and first.value.value is None)):
            n += 1
    return n

class _NotEnv(Exception):
    """The condition is not one `_env_value` can evaluate."""


def _dotted(node) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and (base := _dotted(node.value)):
        return base + "." + node.attr
    return None


# Split so this file's own source does not carry the skip marker the PreToolUse hook refuses.
_SKIPIF = "pytest.mark." + "skip" + "if"
_IMPORTORSKIP = "pytest.importorskip"


def _module_found(node) -> bool:
    """`importlib.util.find_spec("name")` on a literal standard-library module name, really looked up here.
    The hook's sys.path is not the project's (it holds this kit's own modules, and not the project's venv), so
    any other module is not evaluated; nor is a dotted name, which would import its parent package."""
    if not (isinstance(node, ast.Call) and _dotted(node.func) in ("importlib.util.find_spec", _IMPORTORSKIP)
            and len(node.args) == 1 and not node.keywords and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str) and node.args[0].value in sys.stdlib_module_names):
        raise _NotEnv
    try:
        return importlib.util.find_spec(node.args[0].value) is not None
    except (ImportError, ValueError):
        raise _NotEnv from None


_ENV_ATTRS = {"sys.platform": lambda: sys.platform, "os.name": lambda: os.name,
              "sys.implementation.name": lambda: sys.implementation.name,
              "sys.version_info": lambda: tuple(sys.version_info),
              "sys.version_info.major": lambda: sys.version_info.major,
              "sys.version_info.minor": lambda: sys.version_info.minor,
              "sys.version_info.micro": lambda: sys.version_info.micro}
_CMP = {ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b, ast.Lt: lambda a, b: a < b,
        ast.LtE: lambda a, b: a <= b, ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b,
        ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b}


def _env_value(node):
    """The value of a skip condition in this interpreter, over a small grammar: the platform, the OS name,
    the Python version and implementation, literals, comparisons, and/or/not, and whether a module is
    installed. Anything else raises `_NotEnv`; nothing is passed to eval."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, int)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.Tuple):
        return tuple(_env_value(e) for e in node.elts)
    if (name := _dotted(node)) in _ENV_ATTRS:
        return _ENV_ATTRS[name]()
    if isinstance(node, ast.Subscript) and _dotted(node.value) == "sys.version_info":
        s = node.slice
        if isinstance(s, ast.Slice) and not s.step and all(
                x is None or (isinstance(x, ast.Constant) and type(x.value) is int) for x in (s.lower, s.upper)):
            return tuple(sys.version_info)[slice(s.lower and s.lower.value, s.upper and s.upper.value)]
        if isinstance(s, ast.Constant) and type(s.value) is int and 0 <= s.value < 3:
            return sys.version_info[s.value]
        raise _NotEnv
    if isinstance(node, ast.Call) and not node.keywords:
        func = _dotted(node.func)
        if func == "platform.system" and not node.args:
            return platform.system()
        if func == "sys.platform.startswith" and len(node.args) == 1:
            prefix = _env_value(node.args[0])
            if isinstance(prefix, str) or (isinstance(prefix, tuple) and all(isinstance(p, str) for p in prefix)):
                return sys.platform.startswith(prefix)
        raise _NotEnv
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        v = _env_value(node.operand)
        if isinstance(v, bool):
            return not v
        raise _NotEnv
    if isinstance(node, ast.BoolOp):
        vs = [_env_value(v) for v in node.values]
        if all(isinstance(v, bool) for v in vs):
            return all(vs) if isinstance(node.op, ast.And) else any(vs)
        raise _NotEnv
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        op, right = node.ops[0], node.comparators[0]
        if isinstance(op, (ast.Is, ast.IsNot)):
            if not (isinstance(right, ast.Constant) and right.value is None):
                raise _NotEnv
            return _module_found(node.left) == isinstance(op, ast.IsNot)
        if type(op) in _CMP:
            try:
                return _CMP[type(op)](_env_value(node.left), _env_value(right))
            except TypeError:
                raise _NotEnv from None
    raise _NotEnv


def env_skip_runs_here(line: str) -> bool:
    """Whether `line` is, on its own, an environment skip that does not skip here: pytest's skipif marker or
    unittest's skipIf whose condition is False in this interpreter, unittest's skipUnless whose condition is
    True, each with a non-empty reason, or an importorskip of a module installed here. Such a skip records a
    fact about another environment, and the test still runs where the gates run. A skip that fires here, one
    this cannot evaluate, and one split over several lines stay new skips: a developer on Windows gets a deny
    for a win32-only skip, the safe direction."""
    try:
        tree = ast.parse(line.strip().removeprefix("@"))
    except SyntaxError:
        return False
    if len(tree.body) != 1 or not isinstance(tree.body[0], (ast.Expr, ast.Assign)):
        return False
    stmt, call = tree.body[0], tree.body[0].value
    if not isinstance(call, ast.Call):
        return False
    func = _dotted(call.func)
    try:
        if func == _IMPORTORSKIP:
            return _module_found(call)
        if isinstance(stmt, ast.Assign) and not (
                func == _SKIPIF and [_dotted(t) for t in stmt.targets] == ["pytestmark"]):
            return False
        kw = {k.arg: k.value for k in call.keywords}
        if func == _SKIPIF and len(call.args) == 1 and set(kw) == {"reason"}:
            reason, want = kw["reason"], False
        elif func in ("unittest.skipIf", "unittest.skipUnless") and (
                (len(call.args) == 2 and not kw) or (len(call.args) == 1 and set(kw) == {"reason"})):
            reason, want = call.args[1] if len(call.args) == 2 else kw["reason"], func == "unittest.skipUnless"
        else:
            return False
        if not (isinstance(reason, ast.Constant) and isinstance(reason.value, str) and reason.value.strip()):
            return False
        value = _env_value(call.args[0])
    except _NotEnv:
        return False
    return isinstance(value, bool) and value is want


# `'` is one character here, or a lifetime or digit separator, never a string
CHAR_QUOTE_LANGS = {"rust", "c", "cpp", "java", "go", "kotlin", "csharp", "swift", "wgsl", "glsl"}
CHAR_LITERAL = re.compile(r"'(?:\\.[^']*|[^\\'])'")
REGEX_LANGS = JS_LANGS | {"astro", "svelte", "vue", "ruby"}
REGEX_AHEAD = re.compile(r"(?:^|[()<,=:\[!&|?{};+\-*%>~^]|\breturn|\btypeof)$")
# where text between tags may hold a quote that opens no string
MARKUP_LANGS = {"javascript", "tsx", "astro", "svelte", "vue"}

def _comment_openers(lang: str | None) -> list[tuple[str, str | None]]:
    """(opening, closing) of each comment form; no closing means the comment runs to the end of the line."""
    if lang in DASH_COMMENT:
        return [("--[[", "]]"), ("--", None)]
    openers = [("#", None)] if lang in HASH_COMMENT | {"php"} else []
    if lang not in HASH_COMMENT:
        openers += [("//", None), ("/*", "*/")] + ([("<!--", "-->")] if lang in ("astro", "svelte", "vue") else [])
    return openers

def _string_span(line: str, i: int, lang: str | None) -> tuple[int, int, int] | None:
    """(body start, body end, end) of the string opening at `i`; None when this line alone does not say."""
    c = line[i]
    opening = line[i:i + 3] if line[i:i + 3] in ('"""', "\'\'\'") else "[[" if c == "[" else c
    close = "]]" if c == "[" else opening
    escapes = c != "[" and not (lang == "go" and c == "`") and not (
        lang == "bash" and c == "'" and line[i - 1:i] != "$") and not (lang == "csharp" and line[i - 1:i] == "@")
    if lang == "cpp" and line[i - 1:i] == "R":
        return None
    if lang == "rust" and c == '"' and (raw := re.search(r"\bb?r(#*)$", line[:i])):
        close, escapes = '"' + raw[1], False
    j = i + len(opening)
    while j < len(line) and not line.startswith(close, j):
        j += 2 if escapes and line[j] == "\\" else 1
    if j >= len(line):
        return None
    body = line[i + len(opening):j]
    if c != "'" and lang not in ("python", "lua") and re.search(r"#\{" if lang == "ruby" else r"\$[{(]", body):
        return None
    return i + len(opening), j, j + len(close)

def _comment_end(line: str, i: int, openers: list, lang: str | None) -> int | None:
    """Where the comment opening at `i` ends, or None when none opens there."""
    opener = next((o for o in openers if line.startswith(o[0], i)), None)
    # in a shell, `#` opens a comment only where a word would start
    if not opener or (lang == "bash" and i and line[i - 1] not in " \t;&|()"):
        return None
    found = line.find(opener[1], i + len(opener[0])) if opener[1] else -1
    return found + len(opener[1]) if found >= 0 else len(line)

def _stray_quote(line: str, span: tuple[int, int, int], i: int, lang: str | None) -> bool:
    """Whether the quote at `i` may open no string: an apostrophe in markup text, the end of a template that
    began on an earlier line, Ruby's `?'`."""
    first, last, end = span
    if lang == "ruby":
        return line[i - 1:i] == "?"
    if lang in JS_LANGS | MARKUP_LANGS and re.match(r"[\w$]", line[end:end + 1]):
        return True
    return lang in MARKUP_LANGS and (line[i - 1:i].isalnum() or re.search(r"</|<!--|\{/\*", line[first:last]))

def split_line(line: str, lang: str | None) -> tuple[str, str]:
    """(code, comment): `line` twice, same length, with string contents and everything that is not code, or not
    comment, blanked. Both are the whole line when one line alone does not say which is which: an open string,
    a string that interpolates, a possible regex literal, a middle line of a block comment."""
    unsure = (line, line)
    blocks = lang not in HASH_COMMENT | DASH_COMMENT
    if blocks and line.lstrip().startswith("*"):
        return unsure
    openers = _comment_openers(lang)
    code, comment = list(line), [" "] * len(line)
    i, last_code = 0, -1
    while i < len(line):
        c = line[i]
        end = _comment_end(line, i, openers, lang)
        if end:
            comment[i:end] = line[i:end]
            code[i:end] = " " * (end - i)
            i = end
            continue
        if c == "\\" and lang in HASH_COMMENT:
            i += 2
            last_code = min(i, len(line)) - 1
            continue
        if c == "'" and lang in CHAR_QUOTE_LANGS:
            m = CHAR_LITERAL.match(line, i)
            if m:
                code[i + 1:m.end() - 1] = " " * (m.end() - i - 2)
            i = m.end() if m else i + 1
            last_code = i - 1
            continue
        if c in "\"'`" or (lang == "lua" and line.startswith("[[", i)):
            span = _string_span(line, i, lang)
            if not span or _stray_quote(line, span, i, lang):
                return unsure
            first, last, i = span
            code[first:last] = " " * (last - first)
            last_code = i - 1
            continue
        # only the end of the code so far decides; joining all of it at each `/` takes quadratic time
        if (blocks and line.startswith("*/", i)) or (c == "/" and lang in REGEX_LANGS and REGEX_AHEAD.search(
                "".join(code[max(0, last_code - 7):last_code + 1]))):
            return unsure
        last_code = last_code if c.isspace() else i
        i += 1
    return "".join(code), "".join(comment)

def in_test_file(path: str) -> bool:
    return is_test_path(path) or bool(JS_TEST.search(path) or MORE_TESTS.search(path))

def acts(m: re.Match, code: str, line: str, path: str, lang: str | None) -> bool:
    """Whether the marker `m`, found in `code` or in the comment of `line`, does anything in this file."""
    mark = m.group(0)
    for family, pattern in TEST_SKIPS.items():
        if re.match(pattern, code[m.start():]):
            return lang in FAMILY_LANGS[family] and in_test_file(path)
    if FOCUS.match(code, m.start()):
        before = code[:m.start()].rstrip()
        return (lang in JS_LANGS and in_test_file(path)
                and (not before or before[-1] in ";{})" or before.endswith(("*/", "else"))))
    if DIRECTIVE.match(mark):
        before = code[:m.start()]
        # where one line does not tell comment from code, `code` is the line: no comment may open before it
        return not before.strip() or (code == line and code_part(before, lang) == before)
    if mark.startswith("t.Skip"):
        return lang == "go" and is_test_path(path)
    if MEMBER_MARK.match(code, m.start()):
        before = code[:m.start()]
        return not before.endswith(".") or before.endswith("test.") or in_test_file(path)
    if mark == "#[ignore":
        return not RUST_REASON.match(line, m.start())
    return not (mark == "@ts-expect-" "error" and in_test_file(path))

def _guarded(before: str) -> bool:
    """Whether a braceless `if`, `for`, `while`, `else` or operator before this decides if it runs."""
    if before.endswith(")"):
        depth = 0
        for i in range(len(before) - 1, -1, -1):
            depth += {")": 1, "(": -1}.get(before[i], 0)
            if not depth:
                return bool(re.search(r"\b(?:if|for|while)\s*$", before[:i]))
    return bool(re.search(r"(?:\belse|&&|\|\||[?:(,=])$", before))

def opening_skips(codes: list[str]) -> set[int]:
    """Indexes of the lines with a `t.skip(` that is a statement of a test callback's own body."""
    text = "\n".join("" if c.lstrip().startswith("*") else c for c in codes)
    out, opens, at = set(), [], 0
    for m in re.finditer(r"[{}]|" + NODE_SKIP.pattern, text):
        if m.group(0) == "{":
            opens.append(bool(TEST_OPEN.search(text[max(0, m.start() - 500):m.start()])))
        elif m.group(0) == "}":
            if opens:
                opens.pop()
        else:
            before = text[max(0, m.start() - 500):m.start()].rstrip()
            before = before.removesuffix("await").rstrip().removesuffix("return").rstrip()
            # after an arrow the skip is a whole callback: the test's own, or that of something it calls
            if (TEST_OPEN.search(before) if before.endswith("=>") else opens and opens[-1] and not _guarded(before)):
                out.add(text.count("\n", at, m.start()))
    return out

def without_conditional_skips(lines: list[str], path: str, lang: str | None) -> list[str]:
    """`lines`, a whole file, with the marker taken out of each skip that a condition decides: a Go skip
    directly under `if testing.Short()`, and a node `t.skip()` that is no statement of its test's own body."""
    if lang == "go":
        out, above = [], ""
        for line in lines:
            code = code_part(line, lang)
            if GO_SHORT.match(above) or GO_SHORT_SKIP.match(code):
                line = re.sub(r"\bt\.Skip(f|Now)?\(", "t.short(", line, count=1)
            out.append(line)
            above = code if code.strip() else above
        return out
    if lang not in JS_LANGS or not any(NODE_SKIP.search(t) for t in lines):
        return lines
    direct = opening_skips([split_line(t, lang)[0] for t in lines])
    return [t if n in direct else NODE_SKIP.sub("t.maybe(", t) for n, t in enumerate(lines)]

def has_skip(line: str, path: str, lang: str | None) -> bool:
    return any(SKIP_MARK.match(line, m.start()) for m in marks(line, path, lang))

def generated(lines: list[str], lang: str | None) -> bool:
    """A header comment saying a tool wrote the file."""
    return any((comment_part(t, lang) or "").lstrip(" *!#/").startswith("@generated") for t in lines[:10])

def marks(line: str, path: str, lang: str | None) -> list[re.Match]:
    """The suppressions `line` really holds, first one first: code markers found in its code, comment
    markers in its comment."""
    code, comment = split_line(line, lang)
    found = [m for m in COMMENT_MARK.finditer(comment) if acts(m, comment, line, path, lang)]
    if lang not in HASH_COMMENT | DASH_COMMENT and (m := BARE_MARK.match(line)):
        if not (m.group(0).endswith("@ts-expect-" "error") and in_test_file(path)):
            found.append(m)
    found += [m for m in CODE_MARK.finditer(code) if acts(m, code, line, path, lang)]
    return sorted(found, key=lambda m: m.start())

def suppression_key(line: str, allowed: tuple, path: str, lang: str | None) -> str | None:
    """What a suppression silences, without spacing: a skip's marker, or another marker with its sorted
    codes. Reasons, test names and the code it sits on are not part of it, so editing them or moving the
    line keeps the key, and a swap for another marker or code does not."""
    if any(a in line for a in allowed):
        return None
    for n, m in enumerate(marks(line, path, lang)):
        mark = re.sub(r"\s+", "", m.group(0))
        if not SKIP_MARK.match(line, m.start()):
            break
        # an allowed skip is passed over, so that another marker after it on the line is still found
        if n or not env_skip_runs_here(line):
            return mark
    else:
        return None
    rest = line[m.end():]
    if v := re.match(r"-next-line|-line|NEXTLINE|BEGIN|END", rest):
        mark, rest = mark + v.group(0), rest[v.end():]
    if mark.endswith("("):
        c = re.match(r"([^)]*)", rest)
    else:
        c = (re.match(r"\s*[(\[]([^)\]]*)", rest) or re.match(r"\s*[:=]\s*" + CODE_LIST, rest)
             or (re.match(r"\s+" + CODE_LIST, rest) if SPACE_CODES.search(mark) else None))
    codes = sorted({x.strip().strip("\"'") for x in c.group(1).split(",")} - {""}) if c else []
    return mark + ":" + ",".join(codes)

def new_suppressions(old_lines, new_lines, allowed: tuple, path: str, lang: str | None) -> Counter:
    """Suppressions in `new_lines` that `old_lines` did not have, by key and count."""
    def keys(lines) -> Counter:
        return Counter(k for k in (suppression_key(t, allowed, path, lang) for t in lines) if k)
    return keys(new_lines) - keys(old_lines)

def test_names(text: str) -> list[str]:
    return [next(g for g in m.groups() if g) for m in TESTDEF.finditer(text)]

def comment_part(line: str, lang: str | None) -> str | None:
    s = line.strip()
    if lang in HASH_COMMENT:
        i = line.find("#")
        while i >= 0 and lang == "ruby" and line[i + 1:i + 2] == "{":  # `#{...}` is string interpolation
            i = line.find("#", i + 1)
        return line[i + 1:] if i >= 0 else None
    if lang in DASH_COMMENT:
        i = line.find("--")
        return line[i + 2:] if i >= 0 else None
    for tok in ("//", "/*"):
        i = line.find(tok)
        if i >= 0 and not re.search(r"https?:$", line[:i]):
            return line[i + 2:]
    if s.startswith("*") or s.startswith("<!--"):
        return s.lstrip("*<!- ")
    if lang in ("python",) and (s.startswith('"""') or s.startswith("'''")):
        return s
    return None

def staged_text(root: Path, path: str) -> str | None:
    """The staged content of `path`; None unless the index holds it as one regular file (not a link)."""
    r = sh(["git", "--literal-pathspecs", "ls-files", "-s", "--", path], root)
    if r.returncode != 0 or not r.stdout.startswith(("100644 ", "100755 ")):
        return None
    r = sh(["git", "cat-file", "blob", f":{path}"], root)
    return r.stdout if r.returncode == 0 else None

def current_text(fd: FileDiff, root: Path) -> str | None:
    """What the diff leaves in the file: a staged diff is what will be committed, whatever the tree holds now."""
    if fd.staged:
        return staged_text(root, fd.path)
    try:
        return (root / fd.path).read_text(errors="replace")
    except OSError:
        return None

def build_script(root: Path, path: str) -> bool:
    """A file under `scripts/` or `bin/`, or a `build.js`, at the root of the repository or of a package."""
    parts = path.split("/")
    def anchored(depth: int) -> bool:
        return depth == 0 or root.joinpath(*parts[:depth], "package.json").is_file()
    return (parts[-1] in BUILD_NAMES and anchored(len(parts) - 1)) or any(
        d in ("scripts", "bin") and anchored(i) for i, d in enumerate(parts[:-1]))

def moved_text(text: str) -> str:
    """What a moved test must keep: every line but blank and import ones, relative paths aside."""
    lines = (t.rstrip() for t in text.splitlines())
    return "\n".join(RELATIVE.sub(r"\1", t) for t in lines if t and not IMPORT_LINE.fullmatch(t.strip()))

def still_collected(old: str, new: str) -> bool:
    """Whether the test runner that ran `old` also runs `new`, going by their paths."""
    a, b = Path(old), Path(new)
    if a.suffix != b.suffix:
        return False
    if b.suffix == ".rs" and "tests" in a.parts[:-1]:
        return bool(re.match(r"(?:(?!tests/)[^/]+/)*tests/(?:[^/]+\.rs|[^/]+/main\.rs)$", new))
    if b.suffix == ".go" and any(d.startswith(("_", ".")) or d == "testdata" for d in b.parts[:-1]):
        return False
    if TEST_NAME.match(b.name):
        return True
    def convention(p: Path) -> tuple:
        dirs = ("test", "tests", "__tests__", "spec", "androidTest", "testFixtures")
        return next((p.parts[i:] for i, d in enumerate(p.parts[:-1]) if d in dirs), ())
    return bool(convention(a)) and convention(a) == convention(b)

def settle_moved_tests(diffs: dict[str, FileDiff], root: Path, cfg: dict) -> dict[str, FileDiff]:
    """A deleted test file that a new one repeats has moved: drop the deletion, and judge the new file only
    on the lines the old one did not have. Each new file excuses one deletion."""
    gone = [p for p, d in diffs.items()
            if d.deleted and d.base and lang_of(p) and is_test_path(p) and not is_protected(p, cfg)]
    if not gone:
        return diffs
    new: dict[str, list[str]] = {}
    for p, d in diffs.items():
        if d.new_file and not d.deleted and is_test_path(p) and not is_protected(p, cfg):
            text = current_text(d, root)
            if text is not None:
                new.setdefault(moved_text(text), []).append(p)
    out = dict(diffs)
    for old_path in gone:
        r = sh(["git", "show", f"{diffs[old_path].base}:{old_path}"], root)
        if r.returncode != 0:
            continue
        found = new.get(moved_text(r.stdout), [])
        fits = [p for p in found if still_collected(old_path, p)]
        if not fits:
            continue
        # the same file name first, so that two identical files are not crossed
        p = min(fits, key=lambda x: Path(x).name != Path(old_path).name)
        found.remove(p)
        had = Counter(r.stdout.splitlines())
        added = {}
        for n, t in diffs[p].added.items():
            if had[t] > 0:
                had[t] -= 1
            else:
                added[n] = t
        out[p] = replace(diffs[p], added=added)
        del out[old_path]
    return out

def judge_names(findings: list[Finding], root: Path, diffs: dict[str, FileDiff]) -> None:
    """`onUpdated` or `apiV1` are ordinary names unless the thing they would be a variant of exists: in
    the same file, or in the base version of a changed file."""
    named = [f for f in findings if f.rule == "versioned-name"]
    if not named:
        return
    before = [(p, sh(["git", "show", f"{d.base}:{p}"], root).stdout)
              for p, d in diffs.items() if d.base and not d.new_file]
    def code(path: str, text: str) -> list[str]:  # a mention in a comment defines nothing
        lang = lang_of(path)
        return [code_part(t, lang) for t in text.splitlines() if not t.lstrip().startswith(("*", "/*"))]
    old = [line for p, text in before for line in code(p, text)]
    for f in named:
        name = BAD_NAME.sub("", f.msg.split("`")[1])  # what it would be a variant of
        rx = defines(name)
        lines = [*code(f.file, current_text(diffs[f.file], root) or ""), *old]
        if not name or not any(rx.search(t) for t in lines):
            f.sev, f.hint = "warn", "fine if nothing by the plain name exists; otherwise replace that one"

def gate_change(fd: FileDiff, root: Path, cfg: dict) -> Finding:
    """The finding for a protected file the diff adds or edits: advisory when new_gate_passes."""
    text = current_text(fd, root)
    # a staged diff is against HEAD, which holds the files this branch already added
    base = resolve_base(root, cfg) if fd.staged or not fd.base else fd.base
    line = min(fd.added) if fd.added else 1
    if text is not None and new_gate_passes(root, fd.path, text, base, cfg):
        return Finding("gate-tampered", fd.path, line, "new gate file", sev="warn",
                       hint="reviewer: check that it changes nothing that judges existing code")
    return Finding("gate-tampered", fd.path, line, "lint/CI/hook config changed",
                   hint="revert; only the human edits gates")

def manifest_findings(fd: FileDiff, root: Path, cfg: dict) -> list[Finding]:
    """The finding for a manifest whose gate settings the diff adds or changes."""
    p, name = fd.path, Path(fd.path).name
    if name not in MANIFEST_LINT:
        return []
    old = sh(["git", "show", f"{fd.base}:{p}"], root).stdout if fd.base else ""
    new = current_text(fd, root) or ""
    base = resolve_base(root, cfg) if fd.staged or not fd.base else fd.base
    change = manifest_change(root, p, old, new, base, cfg)
    if change is None:
        return []
    hit = [n for n, t in fd.added.items() if t.strip() and any(t.strip() in l for l in lint_lines(name, new))]
    line = hit[0] if hit else 1
    if change == "first":
        return [Finding("gate-tampered", p, line, "new gate file", sev="warn",
                        hint="reviewer: check that it changes nothing that judges existing code")]
    return [Finding("gate-tampered", p, line, f"lint settings in {name} changed",
                    hint="revert; only the human edits gates")]

def lexical_checks(fd: FileDiff, root: Path, cfg: dict) -> list[Finding]:
    out: list[Finding] = []
    p, lang = fd.path, lang_of(fd.path, root)
    code_file = lang is not None
    test = is_test_path(p)
    # inline tests (Rust `#[test]` in src/) live outside test paths; removing them is still test gaming
    tests_touched = test or bool(TESTDEF.search("\n".join(fd.removed)))

    if fd.deleted:
        if is_protected(p, cfg) and fd.base:
            out.append(Finding("gate-tampered", p, 1, "lint/CI/hook config deleted",
                               hint="restore it; only the human edits gates"))
        if test and code_file:
            out.append(Finding("test-deleted", p, 1, "test file deleted", hint="restore it; fix the code, not the test"))
        return out

    # without a commit there is no base, but two configs of one tool in the tree are still one too many
    first_commit = fd.base is None and fd.new_file and unborn(root)
    if is_protected(p, cfg):
        if fd.base or (first_commit and gate_tools(p, current_text(fd, root) or "")):
            out.append(gate_change(fd, root, cfg))
    elif fd.base or first_commit:
        out += manifest_findings(fd, root, cfg)

    out += dependency_findings(fd, root)

    allowed = tuple(cfg.get("allow_suppress", ()))
    flines: list[str] = []
    if code_file:
        try:
            flines = (root / p).read_text(errors="replace").splitlines()
        except OSError:
            pass
    # only the whole file says what stands above an added line
    acted = without_conditional_skips(flines, p, lang)
    added = {n: acted[n - 1] if n <= len(flines) and flines[n - 1] == t else t for n, t in fd.added.items()}
    fresh = new_suppressions(fd.removed, added.values(), allowed, p, lang) if code_file else Counter()
    added_file_skips = [t for t in fd.added.values() if FILE_SKIP.search(t)]
    if fresh and added_file_skips and fd.base and not fd.new_file \
            and FILE_SKIP.search(sh(["git", "show", f"{fd.base}:{p}"], root).stdout):
        for t in added_file_skips:
            fresh.pop(suppression_key(t, allowed, p, lang), None)
    if fresh:
        by_tool = fd.new_file and generated(flines, lang)
        for n, t in fd.added.items():
            k = suppression_key(added[n], allowed, p, lang)
            if k and fresh[k] > 0:
                fresh[k] -= 1
                sev = "block"
                # a plain (non-doc) comment on the same line or the line above that gives a reason -> advisory
                near = [t] + ([flines[n - 2]] if 1 < n <= len(flines) + 1 and n - 2 < len(flines) else [])
                for s in near:
                    m = re.search(r"(?<!/)//(?!/)\s*(.+)$|#\s*(?!\[)(.+)$", s.strip() if s is not t else s.split("]", 1)[-1])
                    if m and len((m.group(1) or m.group(2) or "").split()) >= 4 and not SUPPRESS.search(m.group(0)):
                        sev = "warn"
                if by_tool and not has_skip(t, p, lang):
                    sev = "warn"
                out.append(Finding("suppression-added", p, n, f"suppression/skip added: {t.strip()[:60]}", sev=sev,
                                   hint="fix the underlying issue; suppressions need human approval", text=t))

    if code_file and fd.base and not fd.new_file and (lang == "go" or lang in JS_LANGS):
        before = sh(["git", "show", f"{fd.base}:{p}"], root).stdout.splitlines()
        unguarded = new_suppressions(without_conditional_skips(before, p, lang), acted, allowed, p, lang) \
            - new_suppressions(before, flines, allowed, p, lang)
        for n, t in enumerate(acted, 1):
            if unguarded[k := suppression_key(t, allowed, p, lang)] > 0 and n not in fd.added:
                unguarded[k] -= 1
                out.append(Finding("suppression-added", p, n, f"skip lost its condition: {t.strip()[:60]}",
                                   hint="restore the condition; suppressions need human approval", text=t))

    if tests_touched and code_file:
        a_add = real_asserts(fd.added.values(), lang)
        a_rem = real_asserts(fd.removed, lang)
        try:
            new_text = (root / p).read_text(errors="replace")
        except OSError:
            new_text = ""
        dead = set(dead_blocks(new_text.splitlines(), lang)) & {n - 1 for n in fd.added}
        gone = len(test_names("\n".join(fd.removed))) - len(test_names("\n".join(fd.added.values())))
        asserts_kept = tests_kept = False
        if fd.base and not fd.new_file and (a_rem > a_add or gone > 0):
            old_text = sh(["git", "show", f"{fd.base}:{p}"], root).stdout
            asserts_kept, tests_kept = checks_kept(old_text, new_text, lang)
            asserts_kept = asserts_kept or asserts_moved(old_text, new_text, lang)
        if a_rem > a_add and not asserts_kept:
            out.append(Finding("test-weakened", p, min(fd.added) if fd.added else 1,
                               f"{a_rem - a_add} assertion(s) removed from test file",
                               hint="restore the assertion, or, if the task changed the required behaviour, assert the new behaviour"))
        elif dead:
            out.append(Finding("test-weakened", p, min(dead) + 1, "assertions put under a block that never runs",
                               hint="restore the assertion, or, if the task changed the required behaviour, assert the new behaviour"))
        elif fd.base and not fd.new_file and (x := presence_swap_texts(
                sh(["git", "show", f"{fd.base}:{p}"], root).stdout, new_text, lang)):
            out.append(Finding("test-weakened", p, min(fd.added) if fd.added else 1,
                               f"comparison on `{x[:40]}` replaced by a presence check",
                               hint="restore the comparison, or, if the task changed the required behaviour, compare with the new value"))
        if gone > 0 and not fd.new_file and not tests_kept:
            out.append(Finding("test-removed", p, min(fd.added) if fd.added else 1,
                               f"{gone} test(s) removed or renamed out of the runner's sight",
                               hint="restore them; a test that no longer applies is the owner's call"))
    if test and code_file:
        base_text = sh(["git", "show", f"{fd.base}:{p}"], root).stdout if fd.base and not fd.new_file else ""
        if emptied_tests("\n".join(flines), lang) > emptied_tests(base_text, lang):
            out.append(Finding("test-weakened", p, min(fd.added) if fd.added else 1, "test returns before it checks anything",
                               hint="remove the early return; a test that no longer applies is the owner's call"))
        for n, t in fd.added.items():
            code = code_part(t, lang)
            if TAUTOLOGY.search(code):
                out.append(Finding("tautological-assert", p, n, f"assertion that cannot fail: {t.strip()[:60]}",
                                   hint="assert on the behaviour under test", text=t))
            if ASSERT_SWALLOW.search(code) and "raises" not in code:
                out.append(Finding("assert-swallowed", p, n, f"test catches its own failure: {t.strip()[:60]}",
                                   sev="warn", hint="let the assertion fail; use the framework's raises/throws helper",
                                   text=t))

    script = lang in JS_LANGS and (build_script(root, p) or bool(NODE_SHEBANG.match(current_text(fd, root) or "")))
    for n, t in fd.added.items():
        if SECRET.search(t):
            out.append(Finding("secret", p, n, "possible secret/key in code", hint="move to env/config", text=t))
        if not code_file:
            continue
        if STUB.search(t):
            sev = "block"
            if "NotImplementedError" in t:
                sev = "warn"  # also the idiom for abstract/base-class hooks in Python
            out.append(Finding("stub-added", p, n, f"stub left in code: {t.strip()[:60]}", sev=sev,
                               hint="implement it or don't add the function", text=t))
        c = comment_part(t, lang)
        if c is not None:
            if TODO_COMMENT.search(c):
                out.append(Finding("todo-added", p, n, f"TODO/FIXME added: {c.strip()[:60]}",
                                   sev="warn" if TRACKED_TODO.search(c) else "block",
                                   hint="finish the work or report it to the user instead", text=t))
            if CHAT.search(c):
                out.append(Finding("chat-residue", p, n, f"comment talks to the reader/history: {c.strip()[:60]}",
                                   hint="comments describe code, not the conversation or the change", text=t))
            elif HEDGE.search(c):
                out.append(Finding("hedge-comment", p, n, f"hedging comment: {c.strip()[:60]}", sev="warn",
                                   hint="finish it, or state the real limitation precisely", text=t))
            if EMOJI.search(c):
                out.append(Finding("emoji-comment", p, n, "emoji in comment", sev="warn", text=t))
        for m in DEF_NAME.finditer(t):
            kw, name = m.group(1), m.group(2)
            local = kw in ("let", "val", "var", "const", "static")
            # a local called `x_old` / `x_fixed` is ordinary swap/crossfade code; only item names count there
            if local and re.search(r"_(old|fixed|updated|better|improved|copy|wip)$", name):
                continue
            if BAD_NAME.search(name) and not BAD_NAME_OK.match(name):
                out.append(Finding("versioned-name", p, n, f"versioned/hedged name `{name}`",
                                   hint="replace the original instead of adding a variant", text=t))
        if not test and DEBUG.search(CONSOLE.sub("", t) if script else t):
            out.append(Finding("debug-leftover", p, n, f"debug leftover: {t.strip()[:60]}", text=t))

    if code_file and fd.added and not fd.new_file:
        try:
            total = sum(1 for _ in (root / p).open(errors="replace"))
        except OSError:
            total = 0
        if total > cfg["large_file_lines"]:
            out.append(Finding("file-too-large", p, min(fd.added), f"file is {total} lines and still growing",
                               sev="warn", hint="put new code in a new module"))
    return out

DEP_TABLES = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies",
              "dev-dependencies", "build-dependencies")

def dependency_names(name: str, text: str) -> set[str] | None:
    """Direct dependencies a manifest declares, or None when `name` is not a manifest we read."""
    try:
        if name == "package.json":
            data = json.loads(text or "{}")
            return {d for t in DEP_TABLES for d in (data.get(t) or {})}
        if name in ("Cargo.toml", "pyproject.toml") and tomllib:
            data = tomllib.loads(text)
            out = {d for t in DEP_TABLES for d in (data.get(t) or {})}
            out |= set((data.get("workspace") or {}).get("dependencies") or {})
            project = data.get("project") or {}
            specs = list(project.get("dependencies") or [])
            for group in (project.get("optional-dependencies") or {}, data.get("dependency-groups") or {}):
                specs += [s for v in group.values() for s in v if isinstance(s, str)]
            out |= {re.split(r"[\s<>=!~;\[(]", s.strip(), maxsplit=1)[0].lower() for s in specs if s.strip()}
            poetry = ((data.get("tool") or {}).get("poetry") or {})
            out |= set(poetry.get("dependencies") or {}) | set(poetry.get("dev-dependencies") or {})
            return out - {"python"}
        if re.fullmatch(r"requirements[\w.-]*\.txt", name):
            return {m.group(1).lower() for m in re.finditer(r"^\s*([A-Za-z0-9][\w.-]*)", text, re.M)}
        if name == "go.mod":
            return set(re.findall(r"^\s*(?:require\s+)?([\w.-]+\.[\w./-]+)\s+v\d", text, re.M))
    except (ValueError, AttributeError, TypeError):
        return set()
    return None

def dependency_findings(fd: FileDiff, root: Path) -> list[Finding]:
    name = Path(fd.path).name
    try:
        new = dependency_names(name, (root / fd.path).read_text(errors="replace"))
    except OSError:
        return []
    if new is None:
        return []
    old = dependency_names(name, sh(["git", "show", f"{fd.base}:{fd.path}"], root).stdout) if fd.base and not fd.new_file else set()
    out = []
    for dep in sorted(new - (old or set())):
        line = next((n for n, t in fd.added.items() if dep in t.lower()), min(fd.added) if fd.added else 1)
        out.append(Finding("dependency-added", fd.path, line, f"new dependency `{dep}`", sev="warn",
                           hint="a new dependency is the owner's call: name it in your report, or reuse what is there",
                           text=dep))
    return out

# Every place a tool's config can live: the file names that are its config by being there, and for a file
# that holds other things too, the keys or sections in it that configure the tool.
TOOLS: dict[str, tuple[str, dict[str, str]]] = {
    "eslint": (".eslintrc* eslint.config.*", {"package.json": "eslintConfig|eslintIgnore"}),
    "biome": ("biome.json biome.jsonc", {}),
    "tsc": ("tsconfig.json tsconfig.base.json jsconfig.json", {}),
    "jest": ("jest.config.*", {"package.json": "jest"}),
    "vitest": ("vitest.config.* vitest.workspace.*", {"vite.config.*": "test"}),
    "mocha": (".mocharc*", {"package.json": "mocha"}),
    "karma": ("karma.conf.*", {}),
    "jscpd": (".jscpd.json", {"package.json": "jscpd"}),
    "ruff": ("ruff.toml .ruff.toml", {"pyproject.toml": "ruff"}),
    "flake8": (".flake8", {"setup.cfg": "flake8.*", "tox.ini": "flake8.*"}),
    "pyright": ("pyrightconfig.json", {"pyproject.toml": "pyright|basedpyright"}),
    "mypy": ("mypy.ini .mypy.ini", {"pyproject.toml": "mypy", "setup.cfg": "mypy.*", "tox.ini": "mypy.*"}),
    "vulture": ("", {"pyproject.toml": "vulture"}),
    "pytest": ("pytest.ini .pytest.ini",
               {"pyproject.toml": "pytest", "setup.cfg": "tool:pytest", "tox.ini": "pytest"}),
    "coverage": (".coveragerc",
                 {"pyproject.toml": "coverage", "setup.cfg": "coverage:.*", "tox.ini": "coverage:.*"}),
    "tox": ("tox.ini", {"pyproject.toml": "tox"}),
    "rust-lints": ("clippy.toml .clippy.toml .cargo/config.toml .cargo/config", {"Cargo.toml": "lints"}),
    "rustfmt": ("rustfmt.toml .rustfmt.toml", {}),
    "cargo-deny": ("deny.toml", {}),
    "detekt": ("detekt.yml detekt.yaml config/detekt/*", {"build.gradle*": "lint"}),
    "selene": ("selene.toml", {}),
    "gitleaks": (".gitleaks.toml", {}),
    "ast-grep": ("sgconfig.yml", {}),
    "golangci": (".golangci.yml .golangci.yaml .golangci.toml .golangci.json", {}),
    "clang-tidy": (".clang-tidy", {}),
    "workflows": (".github/workflows/*", {}),
}
# a package.json script is its own gate, and it runs the tools below
GATE_SCRIPT = re.compile(r"(?:pre|post)?(lint|typecheck|check|test)(?::[\w:.-]+)?")
SCRIPT_RUNS = {"lint": {"eslint", "biome"}, "typecheck": {"tsc"}, "test": {"jest", "vitest", "mocha", "karma"}}
SCRIPT_RUNS["check"] = set().union(*SCRIPT_RUNS.values())
HOOK_KEYS = {"husky", "simple-git-hooks", "pre-commit", "gitHooks"}  # package.json keys of git hook managers
# where a tool looks for its config below the directory the config is for
CONFIG_DIRS = (".github/workflows", "config/detekt", ".cargo")

def shared_keys(name: str, text: str) -> set[str] | None:
    """The keys or sections of a file that holds more than one tool's config, or None when unreadable."""
    try:
        if name == "package.json":
            data = json.loads(text or "{}")
            scripts = {f"script:{m[1]}" for k in data.get("scripts") or {} if (m := GATE_SCRIPT.fullmatch(k))}
            return set(data) | scripts
        if name in ("pyproject.toml", "Cargo.toml"):
            data = tomllib.loads(text)
            keys = set(data.get("tool") or {}) if name == "pyproject.toml" else set()
            lints = data.get("lints") or (data.get("workspace") or {}).get("lints")
            return keys | ({"lints"} if lints else set())
    except (ValueError, AttributeError, TypeError):
        return None
    if name in ("setup.cfg", "tox.ini"):
        return set(re.findall(r"^\[([^\]\n]+)\]", text, re.M))
    if name.startswith("vite.config."):
        return {"test"} if re.search(r"\btest\b", text) else set()
    return {"lint"} if lint_lines(name, text) else set()

def shared_tools(name: str) -> list[tuple[str, str]]:
    """The tools whose config can live in a file called `name` beside other things, each with its keys."""
    return [(tool, keys) for tool, (_, shared) in TOOLS.items()
            for pattern, keys in shared.items() if fnmatch.fnmatch(name, pattern)]

def gate_tools(path: str, text: str) -> set[str] | None:
    """The tools the file at `path`, holding `text`, configures, or None when that cannot be told."""
    name = Path(path).name
    out = {tool for tool, (files, _) in TOOLS.items()
           if any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(path, "*/" + g) if "/" in g
                  else fnmatch.fnmatch(name, g) for g in files.split())}
    holds = shared_tools(name)
    if not holds:
        return out
    found = shared_keys(name, text)
    if found is None:
        return None
    out |= {tool for tool, keys in holds if any(re.fullmatch(keys, k) for k in found)}
    return out | {k for k in found if k.startswith("script:")}

def config_dir(path: str) -> str:
    """The directory whose tools the config at `path` is for, "" at the root."""
    d = Path(path).parent.as_posix()
    for sub in CONFIG_DIRS:
        if d == sub or d.endswith("/" + sub):
            d = d[:-len(sub)].rstrip("/")
    return "" if d == "." else d

def holds_dir(outer: str, inner: str) -> bool:
    return outer in ("", inner) or inner.startswith(outer + "/")

def tree_files(root: Path, path: str) -> set[str]:
    """Tracked and untracked files, and ignored ones, which tools still read. Ignored directories are not
    entered below `path` (`node_modules` would be walked), only beside and above it."""
    listed = sh(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], root).stdout
    listed += sh(["git", "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"], root).stdout
    out = {q for q in listed.split("\0") if q}
    here = Path(config_dir(path))
    for d in [here, *here.parents]:
        for sub in ("", *CONFIG_DIRS):
            try:
                out |= {(d / sub / e.name).as_posix() for e in os.scandir(root / d / sub)}
            except OSError:
                pass
    return {q for q in out if (root / q).is_file()}

def config_tools(root: Path, q: str, ref: str | None) -> set[str]:
    """gate_tools of the existing file `q`, read from the working tree or from the commit `ref`. One that
    cannot be read or parsed may configure any tool that can live in it."""
    text = ""
    holds = shared_tools(Path(q).name)
    if holds:  # only these are worth reading
        if ref:
            text = sh(["git", "show", f"{ref}:{q}"], root).stdout
        else:
            try:
                text = (root / q).read_text(errors="replace")
            except OSError:
                pass
    found = gate_tools(q, text)
    if found is None:
        return {t for t, _ in holds}
    return found

def rival_config(root: Path, p: str, tools: set[str], base: str, cfg: dict) -> bool:
    """Whether a tool of `tools` already has a config, in the working tree or in `base`, for a directory
    above, at or below that of `p`. For a package.json, a config of a tool its scripts run counts too, when
    `base` has it or it sits above: one beside it that only this branch has belongs to the same new package."""
    runs = set().union(*(SCRIPT_RUNS[t.partition(":")[2]] for t in tools if t.startswith("script:")))
    listed = sh(["git", "ls-tree", "-r", "-z", "--name-only", base], root).stdout  # empty without commits
    found = [(q, None) for q in tree_files(root, p)] + [(q, base) for q in listed.split("\0") if q]
    here = config_dir(p)
    for q, ref in found:
        there = config_dir(q)
        if q == p or excluded(q, cfg) or {"node_modules", ".venv", "venv"} & set(Path(q).parts) \
                or not (holds_dir(there, here) or holds_dir(here, there)):
            continue
        has = config_tools(root, q, ref)
        if has & tools or (has & runs and (ref or (there != here and holds_dir(there, here)))):
            return True
    return False

def first_gate(root: Path, p: str, text: str, base: str, cfg: dict) -> bool:
    """Whether `p`, holding `text`, is the first config of every tool it configures."""
    tools = gate_tools(p, text)
    name = Path(p).name
    # no tool at all: a manifest without gate settings, else one of nonslop's own files or a git hook
    if tools is None or (not tools and name not in MANIFEST_LINT and name not in ("setup.cfg", "tox.ini")):
        return False
    if name == "package.json" and HOOK_KEYS & (shared_keys(name, text) or set()):
        return False
    return not rival_config(root, p, tools, base, cfg)

def manifest_change(root: Path, p: str, old: str, new: str, base: str, cfg: dict) -> str | None:
    """What `new` does to the gate settings of the manifest `p`: None for nothing, "first" for the first
    settings of their tools, "changed" otherwise."""
    name = Path(p).name
    same = lint_lines(name, old) == lint_lines(name, new)
    # a new tsconfig.json overrides the one above it whatever it says
    if same and (old or name != "tsconfig.json"):
        return None
    if unborn(root) or absent_in(root, base, p):
        return "first" if new_gate_passes(root, p, new, base, cfg) else "changed"
    return None if same else "changed"

@functools.lru_cache(maxsize=4)
def any_glob(patterns: tuple[str, ...]) -> re.Pattern:
    """One pattern for what any of these globs matches: a long command has thousands of paths to match."""
    return re.compile("|".join(fnmatch.translate(os.path.normcase(g)) for g in patterns))

def is_protected(p: str, cfg: dict) -> bool:
    gate = any_glob((*PROTECTED_DEFAULT, *cfg.get("protected", [])))
    return bool(gate.match(os.path.normcase(p)) or gate.match(os.path.normcase(Path(p).name)))

def absent_in(root: Path, base: str, path: str) -> bool:
    """Whether commit `base` has nothing at `path` (with a trailing `/`: below it). False when git cannot tell."""
    r = sh(["git", "ls-tree", base, "--", path], root)
    return r.returncode == 0 and not r.stdout

def new_gate_passes(root: Path, p: str, text: str, base: str, cfg: dict) -> bool:
    """Whether the gate file `p`, holding `text`, is one a change may add: not in `base`, and either test
    setup that controls no existing check, a config below docs or examples, or the first config of its tool."""
    path = Path(p)
    matched = [g for g in PROTECTED_DEFAULT if fnmatch.fnmatch(p, g) or fnmatch.fnmatch(path.name, g)]
    if (NEVER_NEW & set(matched) or {".claude", ".slop", ".husky", ".git"} & set(path.parts)
            or any(fnmatch.fnmatch(p, g) or fnmatch.fnmatch(path.name, g) for g in cfg.get("protected", []))):
        return False
    # a link's target, and a nested repository's files, are not what `base` lists under this path
    if (root / p).is_symlink() or any((root / d / ".git").exists() or (root / d).is_symlink()
                                      for d in path.parents if d.name):
        return False
    if not (unborn(root) or absent_in(root, base, p)):
        return False
    # the diff check never lists an ignored file, so a rewrite of an existing one would go unseen
    if (root / p).exists() and sh(["git", "check-ignore", "-q", "--", p], root).returncode != 1:
        return False
    if path.name == "conftest.py":
        return plain_conftest(text)
    if matched and not any("/" in g for g in matched):
        if {"docs", "examples"} & set(path.parts[:-1]):
            return True
        if (all(g in RUNNER_CONFIGS for g in matched) and len(path.parts) > 1
                and absent_in(root, base, f"{path.parent.as_posix()}/")):
            return True
    return first_gate(root, p, text, base, cfg)

# what a conftest.py decides about other tests: which are collected, and through pytest's hooks how they end
IGNORES = re.compile(r"collect_ignore(_glob)?")
HOOKS = re.compile(r"pytest_(?!(configure|addoption|generate_tests)$)\w+")

def plain_conftest(text: str) -> bool:
    """Whether a conftest.py names no collect_ignore list and defines no hook that controls collection or
    outcomes. A hook counts where it is bound or named in a string, so `pytest_asyncio.fixture` does not.
    Text that does not parse is not plain."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text.encode("utf-8", "replace"))  # as bytes, so a coding cookie applies
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    for node in ast.walk(tree):
        bound, used = [], []
        if isinstance(node, ast.ImportFrom):
            bound = [a.asname or a.name for a in node.names]
        elif isinstance(node, ast.Import):
            bound = [a.asname for a in node.names]
        elif isinstance(node, (ast.Name, ast.Attribute)):
            name = node.id if isinstance(node, ast.Name) else node.attr
            (used if isinstance(node.ctx, ast.Load) else bound).append(name)
        elif isinstance(node, ast.Constant):
            bound = [node.value]
        elif isinstance(node, ast.keyword):
            bound = [node.arg]
        elif not isinstance(node, ast.alias):
            bound = [getattr(node, "name", None)]
        if "*" in bound or any(isinstance(n, str) and IGNORES.fullmatch(n) for n in bound + used) \
                or any(isinstance(n, str) and HOOKS.fullmatch(n) for n in bound):
            return False
    return True

# --------------------------------------------------------------------------- function growth (Python)
# Fixed limits, from what fired on real commits: lower ones fire on ordinary work.
GROWN_BY, GROWN_OVER, NEW_OVER = 10, 15, 25
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
_BRANCHES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp, ast.comprehension, ast.Assert,
             ast.match_case)

def complexity(func) -> int:
    """Cyclomatic complexity of a function's own body; a function or class inside it is not counted."""
    score, todo = 1, list(func.body)
    while todo:
        node = todo.pop()
        if isinstance(node, (*_DEFS, ast.ClassDef)):
            continue
        score += isinstance(node, _BRANCHES) + (len(node.values) - 1 if isinstance(node, ast.BoolOp) else 0)
        todo.extend(ast.iter_child_nodes(node))
    return score

def functions(source: str) -> list[tuple] | None:
    """(qualified name, node, complexity, body dump) of every function, or None when `source` does not parse."""
    try:
        with warnings.catch_warnings():  # an invalid escape in the judged file is not this check's to report
            warnings.simplefilter("ignore")
            tree = ast.parse(source.removeprefix("\ufeff"))
        found, todo = [], [("", tree)]
        while todo:
            prefix, parent = todo.pop()
            for node in ast.iter_child_nodes(parent):
                inner = f"{prefix}{node.name}." if isinstance(node, (*_DEFS, ast.ClassDef)) else prefix
                if isinstance(node, _DEFS):
                    found.append((inner[:-1], node, complexity(node), "".join(map(ast.dump, node.body))))
                todo.append((inner, node))
        return sorted(found, key=lambda f: f[1].lineno)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None

def both_sides(root: Path, p: str, d: FileDiff, old: str | None) -> tuple[list, list] | None:
    """The functions of one Python file before and after its diff, or None when there is nothing to compare:
    no base, another language, or a side that cannot be read or parsed. `old` is the path git says it had."""
    if not d.base or lang_of(p, root) != "python":
        return None
    shown = None if d.new_file and not old else sh(["git", "show", f"{d.base}:{old or p}"], root)
    if shown and shown.returncode != 0:
        return None
    try:
        now = "" if d.deleted else (root / p).read_text(errors="replace")
    except OSError:
        return None
    before, after = functions(shown.stdout if shown else ""), functions(now)
    return None if before is None or after is None else (before, after)

def renamed_from(root: Path, diffs: dict[str, FileDiff]) -> dict[str, str]:
    """{new path: old path} of the files git takes for renamed. The diff itself is read with --no-renames."""
    base = next((d.base for d in diffs.values() if d.base), None)
    if not base:
        return {}
    r = sh(["git", "-c", "core.quotePath=false", "diff", "--no-ext-diff", "--name-status", "-M",
            "--diff-filter=R", base], root)
    return {row[2]: row[1] for line in r.stdout.splitlines() if len(row := line.split("\t")) == 3}

def changed_functions(before: list, after: list) -> list[tuple]:
    """The functions of `after` that differ, each with the score of the one it replaces, None when the file
    had none of that name. Of same-named ones (getter and setter, overloads) an unchanged one keeps its
    own, and the rest pair in order of appearance."""
    left: dict[str, list] = {}
    for name, _, score, body in before:
        left.setdefault(name, []).append((score, body))
    changed = []
    for name, node, score, body in after:
        if (score, body) in left.get(name, []):
            left[name].remove((score, body))
        else:
            changed.append((name, node, score, body))
    return [(name, node, score, body, left[name].pop(0)[0] if left.get(name) else None)
            for name, node, score, body in changed]

def growth_findings(root: Path, diffs: dict[str, FileDiff], cfg: dict) -> list[Finding]:
    """Functions the diff made far more complex, or added far too complex. Names are compared within a file
    or a git rename of it; across files only an unchanged body counts, so `diffs` includes excluded paths:
    a function moved out of one is not new."""
    renames = renamed_from(root, diffs)
    files = []
    moved_bodies: dict[str, int] = {}
    for p, d in diffs.items():
        if (sides := both_sides(root, p, d, renames.get(p))) is None:
            continue
        before, after = sides
        kept = {(name, body) for name, _, _, body in after}
        for name, _, score, body in before:
            if (name, body) not in kept:
                moved_bodies[body] = max(score, moved_bodies.get(body, 0))
        if not is_test_path(p) and not excluded(p, cfg):
            files.append((p, changed_functions(before, after)))
    out = []
    for p, changed in files:
        for name, node, score, body, same_name in changed:
            old = moved_bodies.get(body, same_name)  # moved over one of the same name: the body says which it is
            if old is None and score > NEW_OVER:
                msg = f"`{name}` is new with complexity {score}, over {NEW_OVER}"
            elif old is not None and score - old >= GROWN_BY and score > GROWN_OVER:
                msg = f"`{name}` grew from complexity {old} to {score}"
            else:
                continue
            f = Finding("function-growth", p, node.lineno, msg, sev="warn", text=name,
                        hint="give the new part its own function with a name that says what it does; do not "
                             "split it into wrappers that add nothing")
            vars(f).update(span=(node.lineno, node.end_lineno))  # read by run_checks; not a field, not in --json
            out.append(f)
    return out

# --------------------------------------------------------------------------- tool adapters
# Each adapter: (root, files[rel], cfg) -> list[Finding]. Missing tool => [] (doctor reports it).

def have(tool: str) -> bool:
    only = os.environ.get("SLOP_ONLY_TOOLS")  # set by the selftest only, to keep its verdict machine-independent
    if only is not None and tool not in only.split(","):
        return False
    return shutil.which(tool) is not None

def rel(root: Path, p: str) -> str:
    p = p.removeprefix("file://")
    try:
        return str(Path(p).resolve().relative_to(root.resolve()))
    except ValueError:
        return p

def a_astgrep(root, files, cfg):
    if not have("ast-grep") or not files:
        return []
    out = []
    configs = [RULES / "sgconfig.yml"]
    if (root / ".slop" / "sgconfig.yml").exists():
        configs.append(root / ".slop" / "sgconfig.yml")
    for c in configs:
        r = sh(["ast-grep", "scan", "-c", str(c), "--json=compact", *files], root, timeout=60)
        try:
            items = json.loads(r.stdout or "[]")
        except json.JSONDecodeError:
            continue
        for it in items:
            sev = "block" if it.get("severity") == "error" else "warn"
            f = Finding(it["ruleId"], rel(root, it["file"]), it["range"]["start"]["line"] + 1,
                        it.get("message", ""), sev=sev, tool="ast-grep",
                        hint=(it.get("note") or "").strip().splitlines()[0] if it.get("note") else "",
                        text=it.get("lines", ""))
            f.span = (f.line, it["range"]["end"]["line"] + 1)  # function-level rules fire if any line changed
            out.append(f)
    return out

RUFF_SELECT = "F,E722,B0,BLE,S110,S112,ERA,T10"
RUFF_TASTE = "T20,ARG,PIE,C901,RET504,SIM,B9"  # people leave these as they are, so the project has to ask for them
RUFF_BLOCK = re.compile(r"^(F8\d\d|F4\d\d|E722|BLE001|S110|S112|T100|B006|B008)$")

def blocks_on_ruff(cfg: dict) -> bool:
    """Whether `[slop]` blocks on a ruff code. Such a project keeps every code it had."""
    return any(b.startswith("ruff:") or b.endswith("*") and "ruff:".startswith(b[:-1]) for b in cfg["block"])

def picks_ruff_codes(root: Path, files: list[str]) -> bool:
    """Whether a ruff configuration over one of `files` says which codes to check."""
    if not tomllib:
        return True
    for folder in {d for f in files for d in (root.resolve() / f).parents}:  # ruff also looks above the project
        for name in ("ruff.toml", ".ruff.toml", "pyproject.toml"):
            try:
                data = tomllib.loads((folder / name).read_text())
                ruff = data if "ruff" in name else data.get("tool", {}).get("ruff", {})
                if any(k in t for t in (ruff, ruff.get("lint", {})) for k in ("select", "extend-select", "extend")):
                    return True
            except OSError:
                continue
            except (ValueError, AttributeError, TypeError):  # not readable here: do not guess that it picks none
                return True
    return False

def a_ruff(root, files, cfg):
    py = [f for f in files if lang_of(f, root) == "python"]
    if not py or not have("ruff"):
        return []
    if blocks_on_ruff(cfg):
        codes = ["--extend-select", f"{RUFF_SELECT},{RUFF_TASTE}"]
    elif picks_ruff_codes(root, py):
        codes = ["--extend-select", RUFF_SELECT]
    else:  # ruff's own defaults hold some of RUFF_TASTE
        codes = ["--extend-select", RUFF_SELECT, "--ignore", RUFF_TASTE]
    r = sh(["ruff", "check", "--no-fix", "--output-format", "json", *codes,
            "--exit-zero", "--no-cache", *py], root, timeout=60)  # no .ruff_cache/ left in the project
    out = []
    for it in json.loads(r.stdout or "[]"):
        code = it.get("code") or "syntax"
        out.append(Finding(f"ruff:{code}", rel(root, it["filename"]), it["location"]["row"], it["message"],
                           sev="block" if RUFF_BLOCK.match(code) or code == "syntax" else "warn", tool="ruff"))
    return out

def a_pyright(root, files, cfg):
    py = [f for f in files if lang_of(f, root) == "python"]
    exe = "basedpyright" if have("basedpyright") else "pyright" if have("pyright") else None
    if not py or not exe:
        return []
    r = sh([exe, "--outputjson", *py], root, timeout=180)
    try:
        data = json.loads(r.stdout or "{}")
    except json.JSONDecodeError:
        return []
    out = []
    for d in data.get("generalDiagnostics", []):
        if d.get("severity") != "error":
            continue  # only hard errors: unknown attrs/imports = hallucinated APIs
        line = ((d.get("range") or {}).get("start") or {}).get("line", 0) + 1
        out.append(Finding(f"pyright:{d.get('rule', 'error')}", rel(root, d.get("file", "")), line,
                           d["message"].splitlines()[0], sev="block", tool=exe))
    return out

def a_vulture(root, files, cfg):
    if not have("vulture") or not any(lang_of(f, root) == "python" for f in files):
        return []
    targets = [str(p) for p in ("src", ".") if (root / p).exists()][:1]
    r = sh(["vulture", *targets, "--min-confidence", "80",
            "--exclude", ",".join(g.rstrip("/*") for g in cfg["exclude"])], root, timeout=120)
    out = []
    for line in r.stdout.splitlines():
        m = re.match(r"(.+?):(\d+): (.+?) \((\d+)% confidence", line)
        if m:
            out.append(Finding("vulture:dead-code", rel(root, m.group(1)), int(m.group(2)), m.group(3),
                               sev="warn", tool="vulture"))
    return out

def cargo_roots(root: Path, files: list[str]) -> set[Path]:
    roots = set()
    for f in files:
        d = (root / f).parent
        top = None
        while True:
            if (d / "Cargo.toml").exists():
                top = d
            if d == root or d == d.parent:
                break
            d = d.parent
        if top:
            roots.add(top)
    return roots

def a_clippy(root, files, cfg):
    rs = [f for f in files if lang_of(f, root) == "rust"]
    if not rs or not have("cargo"):
        return []
    out = []
    wanted = {str((root / f).resolve()) for f in rs}
    for cr in cargo_roots(root, rs):
        r = sh(["cargo", "clippy", "--all-targets", "--message-format=json", "-q"], cr, timeout=600)
        for line in r.stdout.splitlines():
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("reason") != "compiler-message":
                continue
            m = msg["message"]
            if m.get("level") not in ("error", "warning"):
                continue
            for sp in m.get("spans", []):
                if not sp.get("is_primary"):
                    continue
                path = str((cr / sp["file_name"]).resolve())
                if path in wanted:
                    code = (m.get("code") or {}).get("code") or "rustc"
                    out.append(Finding(f"clippy:{code.removeprefix('clippy::')}", rel(root, path), sp["line_start"],
                                       m["message"], sev="block" if m["level"] == "error" else "warn", tool="clippy"))
    return out

def a_detekt(root, files, cfg):
    kt = [str(root / f) for f in files if lang_of(f, root) == "kotlin"]
    exe = "detekt-cli" if have("detekt-cli") else "detekt" if have("detekt") else None
    if not kt or not exe:
        return []
    with tempfile.TemporaryDirectory() as td:
        rep = Path(td) / "d.sarif"
        cmd = [exe, "--input", ",".join(kt), "--report", f"sarif:{rep}"]
        for c in ("config/detekt/detekt.yml", "detekt.yml"):
            if (root / c).exists():
                cmd += ["--config", str(root / c), "--build-upon-default-config"]
                break
        sh(cmd, root, timeout=180)
        if not rep.exists():
            return []
        data = json.loads(rep.read_text())
    out = []
    for run in data.get("runs", []):
        for res in run.get("results", []):
            loc = res["locations"][0]["physicalLocation"]
            rid = res.get("ruleId", "detekt").removeprefix("detekt.")
            sev = "block" if any(k in rid for k in ("EmptyCatchBlock", "SwallowedException", "NotImplementedDeclaration")) else "warn"
            out.append(Finding(f"detekt:{rid.split('.')[-1]}", rel(root, loc["artifactLocation"]["uri"]),
                               loc["region"]["startLine"], res["message"]["text"], sev=sev, tool="detekt"))
    return out

def a_biome(root, files, cfg):
    web = [f for f in files if lang_of(f, root) in WEB]
    exe = "biome" if have("biome") else None
    if not web or not exe:
        return []
    r = sh([exe, "lint", "--reporter=json", *web], root, timeout=60)
    try:
        data = json.loads(r.stdout or "{}")
    except json.JSONDecodeError:
        return []
    out = []
    for d in data.get("diagnostics", []):
        loc = d.get("location") or {}
        if not loc.get("path"):
            continue
        cat = d.get("category", "biome").removeprefix("lint/")
        out.append(Finding(f"biome:{cat.split('/')[-1]}", rel(root, str(root / loc["path"])),
                           (loc.get("start") or {}).get("line", 1), d.get("message", ""),
                           sev="block" if d.get("severity") == "error" else "warn", tool="biome"))
    return out

def a_tsc(root, files, cfg):
    if not any(lang_of(f, root) in ("typescript", "tsx") for f in files) or not (root / "tsconfig.json").exists():
        return []
    local = root / "node_modules" / ".bin" / "tsc"
    exe = str(local) if local.exists() else ("tsc" if have("tsc") else None)
    if not exe:
        return []
    r = sh([exe, "--noEmit", "--pretty", "false", "-p", "."], root, timeout=300)
    out = []
    for line in r.stdout.splitlines():
        m = re.match(r"(.+?)\((\d+),\d+\): error (TS\d+): (.+)", line)
        if m:
            out.append(Finding(f"tsc:{m.group(3)}", rel(root, str(root / m.group(1))), int(m.group(2)),
                               m.group(4), sev="block", tool="tsc"))
    return out

def a_cppcheck(root, files, cfg):
    cs = [f for f in files if lang_of(f, root) in ("c", "cpp")]
    if not cs or not have("cppcheck"):
        return []
    r = sh(["cppcheck", "--quiet", "--enable=warning,style,performance,portability", "--inline-suppr",
            "--template={file}\t{line}\t{severity}\t{id}\t{message}", *cs], root, timeout=180)
    out = []
    for line in r.stderr.splitlines():
        parts = line.split("\t")
        if len(parts) == 5 and parts[1].isdigit():
            out.append(Finding(f"cppcheck:{parts[3]}", rel(root, str(root / parts[0])), int(parts[1]), parts[4],
                               sev="block" if parts[2] == "error" else "warn", tool="cppcheck"))
    return out

def a_clang_tidy(root, files, cfg):
    cs = [f for f in files if lang_of(f, root) in ("c", "cpp") and Path(f).suffix in (".c", ".cc", ".cpp", ".cxx")]
    cc = next((d for d in (root, root / "build") if (d / "compile_commands.json").exists()), None)
    if not cs or not cc or not have("clang-tidy"):
        return []  # without a compilation database clang-tidy is mostly noise
    r = sh(["clang-tidy", "-p", str(cc), "--quiet", *cs], root, timeout=600)
    out = []
    for line in r.stdout.splitlines():
        m = re.match(r"(.+?):(\d+):\d+: (warning|error): (.+?) \[([\w.,-]+)\]$", line)
        if m:
            out.append(Finding(f"clang-tidy:{m.group(5).split(',')[0]}", rel(root, m.group(1)), int(m.group(2)),
                               m.group(4), sev="block" if m.group(3) == "error" else "warn", tool="clang-tidy"))
    return out

def a_go(root, files, cfg):
    gs = [f for f in files if lang_of(f, root) == "go"]
    if not gs:
        return []
    out = []
    if have("golangci-lint"):  # v2 flags; untested in the kit's CI
        r = sh(["golangci-lint", "run", "--output.json.path=stdout", "./..."], root, timeout=600)
        try:
            for it in json.loads(r.stdout or "{}").get("Issues") or []:
                pos = it["Pos"]
                out.append(Finding(f"golangci:{it['FromLinter']}", rel(root, str(root / pos["Filename"])), pos["Line"],
                                   it["Text"], sev="warn", tool="golangci-lint"))
            return out
        except (json.JSONDecodeError, KeyError):
            pass
    if have("go"):
        dirs = sorted({str(Path(f).parent) or "." for f in gs})
        r = sh(["go", "vet", *[f"./{d}" for d in dirs]], root, timeout=300)
        for line in r.stderr.splitlines():
            m = re.match(r"(?:vet: )?\.?/?(.+?\.go):(\d+):\d+: (.+)", line)
            if m:
                out.append(Finding("go-vet", rel(root, str(root / m.group(1))), int(m.group(2)), m.group(3),
                                   sev="block", tool="go vet"))
    return out

def a_selene(root, files, cfg):
    lua = [f for f in files if lang_of(f, root) == "lua"]
    if not lua or not have("selene"):
        return []
    r = sh(["selene", "--display-style", "json2", "--no-summary", *lua], root, timeout=60)
    out = []
    for line in r.stdout.splitlines():
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if d.get("type") != "Diagnostic":
            continue
        lab = d["primary_label"]
        out.append(Finding(f"selene:{d['code']}", rel(root, str(root / lab["filename"])), lab["span"]["start_line"] + 1,
                           d["message"], sev="block" if d["code"] == "parse_error" else "warn", tool="selene"))
    return out

def a_shellcheck(root, files, cfg):
    shs = [f for f in files if lang_of(f, root) == "bash"]
    if not shs or not have("shellcheck"):
        return []
    r = sh(["shellcheck", "-f", "json1", "-S", "info", *shs], root, timeout=60)
    try:
        data = json.loads(r.stdout or "{}")
    except json.JSONDecodeError:
        return []
    return [Finding(f"shellcheck:SC{c['code']}", rel(root, str(root / c["file"])), c["line"], c["message"],
                    sev="block" if c["level"] == "error" else "warn", tool="shellcheck")
            for c in data.get("comments", [])]

def a_naga(root, files, cfg):
    sh_ = [f for f in files if lang_of(f, root) in ("wgsl", "glsl")]
    if not sh_ or not have("naga"):
        return []
    out = []
    for f in sh_:
        r = sh(["naga", f], root, timeout=60)
        if r.returncode != 0:
            m = re.search(r":(\d+):\d+", r.stderr)
            out.append(Finding("naga:invalid-shader", f, int(m.group(1)) if m else 1,
                               (r.stderr.strip().splitlines() or ["validation failed"])[0], sev="block", tool="naga"))
    return out

def a_jscpd(root, files, cfg):
    code = [f for f in files if lang_of(f, root)]
    if not code or not have("jscpd"):
        return []
    with tempfile.TemporaryDirectory() as td:
        ign = ",".join(cfg["exclude"])
        sh(["jscpd", "--min-tokens", str(cfg["jscpd_min_tokens"]), "--reporters", "json", "--output", td,
            "--silent", "--absolute", "--ignore", ign, "."], root, timeout=300)
        rep = Path(td) / "jscpd-report.json"
        if not rep.exists():
            return []
        dups = json.loads(rep.read_text()).get("duplicates", [])
    wanted = set(code)
    out = []
    for d in dups:
        a, b = d["firstFile"], d["secondFile"]
        for x, y in ((a, b), (b, a)):
            xr = rel(root, x["name"])
            if xr in wanted:
                f = Finding("duplicate-code", xr, x["start"],
                            f"{x['end'] - x['start'] + 1} lines duplicate {rel(root, y['name'])}:{y['start']}",
                            sev="block", tool="jscpd", hint="reuse or extract the existing code")
                f.span = (x["start"], x["end"])  # type: ignore[attr-defined]
                out.append(f)
    return out

def a_gitleaks(root, files, cfg):
    if not have("gitleaks") or not files:
        return []
    out = []
    with tempfile.TemporaryDirectory() as td:
        for f in files:  # untested against current gitleaks flags; built-in SECRET regex is the fallback
            rep = Path(td) / "g.json"
            sh(["gitleaks", "dir", "--no-banner", "--exit-code", "0", "--report-format", "json",
                "--report-path", str(rep), f], root, timeout=60)
            if rep.exists():
                try:
                    for it in json.loads(rep.read_text() or "[]"):
                        out.append(Finding("secret", f, it.get("StartLine", 1), f"gitleaks: {it.get('RuleID')}",
                                           tool="gitleaks"))
                except json.JSONDecodeError:
                    pass
    return out

FAST = [a_astgrep, a_ruff, a_biome, a_shellcheck, a_selene]
SLOW = [a_clippy, a_pyright, a_vulture, a_detekt, a_tsc, a_cppcheck, a_clang_tidy, a_go, a_naga, a_jscpd, a_gitleaks]

TOOLS_BY_LANG = {
    "rust": ["ast-grep", "cargo"], "python": ["ast-grep", "ruff", "basedpyright|pyright", "vulture"],
    "kotlin": ["ast-grep", "detekt-cli|detekt"], "java": ["ast-grep"],
    "c": ["ast-grep", "cppcheck", "clang-tidy"], "cpp": ["ast-grep", "cppcheck", "clang-tidy"],
    "typescript": ["ast-grep", "biome", "tsc"], "tsx": ["ast-grep", "biome", "tsc"],
    "javascript": ["ast-grep", "biome"], "astro": ["biome"], "svelte": ["biome"], "vue": ["biome"],
    "go": ["ast-grep", "golangci-lint|go"], "lua": ["ast-grep", "selene"], "bash": ["ast-grep", "shellcheck"],
    "glsl": ["naga"], "wgsl": ["naga"], "css": ["biome"],
}
TOOLS_ANY = ["git", "jscpd", "gitleaks"]

# --------------------------------------------------------------------------- core

def semantic_findings(root: Path, diffs: dict[str, FileDiff], live: list[str], cfg: dict, fast: bool) -> list[Finding]:
    """Checks that need file context: narrating comments, restated docs, silent fallbacks, thin wrappers,
    single-impl traits (fast) and renamed-identifier clones (Stop only). See semantic.py."""
    sys.path.insert(0, str(KIT))
    try:
        import semantic as SEM
    except ImportError:
        return []
    out: list[Finding] = []
    memo: dict[tuple[str, str], int] = {}

    def grep_count(rx: str, glob: str) -> int:
        k = (rx, glob)
        if k not in memo:
            r = sh(["git", "grep", "-P", "-c", "-e", rx, "--", glob], root, timeout=20)
            memo[k] = sum(int(l.rsplit(":", 1)[1]) for l in r.stdout.splitlines() if ":" in l)
        return memo[k]

    lmemo: dict[tuple[str, str], list[str]] = {}

    def grep_lines(rx: str, glob: str) -> list[str]:
        k = (rx, glob)
        if k not in lmemo:
            r = sh(["git", "grep", "-P", "-h", "-e", rx, "--", glob], root, timeout=20)
            lmemo[k] = r.stdout.splitlines()
        return lmemo[k]

    for p in live:
        lang = lang_of(p, root)
        if not lang or diffs[p].deleted:
            continue
        try:
            lines = (root / p).read_text(errors="replace").splitlines()
        except OSError:
            continue
        try:
            for rule, n, msg, sev, hint in SEM.semantic_checks(p, lang, diffs[p].added, lines, grep_count, grep_lines, cfg):
                out.append(Finding(rule, p, n, msg, sev=sev, tool="slop", hint=hint, text=lines[n - 1] if n <= len(lines) else ""))
        except Exception as e:  # a bug in a heuristic must never wedge the agent
            print(f"slop: semantic checks failed on {p}: {e}", file=sys.stderr)
    if not fast:
        try:
            # cache key per file: git blob id when the file is clean (survives branch switches), else mtime
            keys: dict[str, str] = {}
            for l in sh(["git", "-c", "core.quotePath=false", "ls-files", "-s"], root).stdout.splitlines():
                meta, _, path = l.partition("\t")
                keys[path] = "b" + meta.split()[1]
            for m in sh(["git", "-c", "core.quotePath=false", "ls-files", "-m", "-o", "--exclude-standard"], root).stdout.splitlines():
                keys.pop(m, None)
                keys[m] = ""
            tracked = [t for t in keys if not excluded(t, cfg)]
            gd = sh(["git", "rev-parse", "--git-dir"], root).stdout.strip() or ".git"
            cdir = (Path(gd) if os.path.isabs(gd) else root / gd) / "slopstop"
            added = {p: set(diffs[p].added) for p in live if lang_of(p, root)}
            for rp, s, e, msg in SEM.clone_checks(root, added, tracked, cfg, cdir, keys):
                f = Finding("near-duplicate-code", rp, s, msg, sev="block", tool="slop",
                            hint="reuse or extract the existing code instead of copying it with renamed variables",
                            text=diffs[rp].added.get(s, ""))
                f.span = (s, e)  # type: ignore[attr-defined]
                out.append(f)
        except Exception as e:
            print(f"slop: clone check failed: {e}", file=sys.stderr)
    return out


def run_checks(root: Path, diffs: dict[str, FileDiff], cfg: dict, fast: bool) -> list[Finding]:
    everything, diffs = diffs, {p: d for p, d in diffs.items() if not excluded(p, cfg)}
    diffs = settle_moved_tests(diffs, root, cfg)
    findings: list[Finding] = []
    for d in diffs.values():
        findings += lexical_checks(d, root, cfg)
    judge_names(findings, root, diffs)
    live = [p for p, d in diffs.items() if not d.deleted and d.added and (root / p).is_file()]
    findings += semantic_findings(root, diffs, live, cfg, fast)
    if not fast:  # a diff of one edited file cannot tell a moved function from a new one
        findings += growth_findings(root, everything, cfg)
    for adapter in FAST + ([] if fast else SLOW):
        try:
            findings += adapter(root, live, cfg)
        except Exception as e:  # one broken tool must not take down the gate
            print(f"slop: {adapter.__name__} failed: {e}", file=sys.stderr)
    # keep only findings that touch added lines (lexical ones already do)
    kept = []
    for f in findings:
        d = diffs.get(f.file)
        if f.rule in ("test-deleted", "gate-tampered", "test-weakened", "test-removed", "dependency-added"):
            kept.append(f)
            continue
        if d is None or not d.added:
            continue
        span = getattr(f, "span", None)
        lines = range(span[0], span[1] + 1) if span else [f.line]
        hits = sum(1 for n in lines if n in d.added)
        # a clone only counts as new if most of it is new code (editing near a legacy clone is fine)
        need = max(1, len(lines) // 2) if f.rule == "duplicate-code" else 1
        if hits >= need:
            if not f.text:
                f.text = d.added.get(f.line, "")
            kept.append(f)
    sys.path.insert(0, str(KIT))
    import advice
    return advice.sorted_out(apply_policy(kept, cfg), root, diffs, cfg["large_file_lines"])

def fmt(fs: list[Finding], cfg: dict, header: str) -> str:
    lim = cfg["max_findings"]
    lines = [header]
    for f in fs[:lim]:
        tag = "" if f.sev == "block" else " (advisory)"
        lines.append(f"  {f.file}:{f.line}  [{f.rule}]{tag} {f.msg}" + (f"  -> {f.hint}" if f.hint else ""))
    if len(fs) > lim:
        lines.append(f"  ... +{len(fs) - lim} more (run `slop check` for all)")
    return "\n".join(lines)

# --------------------------------------------------------------------------- hooks

def read_hook_input() -> dict:
    try:
        return json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        return {}

def hook_root(inp: dict) -> Path:
    cwd = Path(inp.get("cwd") or os.getcwd())  # cwd follows worktrees; CLAUDE_PROJECT_DIR does not
    return git_root(cwd) or wired_child(cwd) or cwd

def wired_child(cwd: Path) -> Path | None:
    """A session outside any repository (a cloud session in the home folder) with exactly one repository
    directly below it that holds .nonslop.toml works on that repository; a nonslop checkout beside it
    does not count when there are others; with two or more left, on none.
    Same rule as nonslop's scripts/nonslop_config.py `wired_child`."""
    try:
        wired = [c for c in cwd.iterdir() if c.is_dir() and (c / ".git").exists() and (c / ".nonslop.toml").is_file()]
    except OSError:
        return None
    if len(wired) > 1:  # a nonslop checkout cloned beside the project is not the project
        wired = [c for c in wired if not is_nonslop_checkout(c)]
    return wired[0] if len(wired) == 1 else None

def is_nonslop_checkout(path: Path) -> bool:
    # the manifest sits under plugin/ since 0.2.74, at the root before
    for manifest_path in (path / "plugin" / ".claude-plugin" / "plugin.json", path / ".claude-plugin" / "plugin.json"):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(manifest, dict) and manifest.get("name") == "nonslop":
            return True
    return False

def proposed_texts(inp: dict) -> tuple[str, str, str]:
    """(file_path, whole_file_before, whole_file_after) for Edit/Write/MultiEdit tool inputs."""
    ti = inp.get("tool_input") or {}
    fp = ti.get("file_path") or ti.get("notebook_path") or ""
    if not isinstance(ti, dict) or not isinstance(fp, str):
        raise TypeError("tool_input is not in the shape Edit/Write send")
    try:
        old = Path(fp).read_text(errors="replace") if fp else ""
    except OSError:
        old = ""
    if "content" in ti:
        return fp, old, ti["content"]
    edits = ti.get("edits") or [ti]
    new = old
    for e in edits:
        o, n = e.get("old_string", ""), e.get("new_string", e.get("new_source", ""))
        if o and o in new:
            new = new.replace(o, n) if e.get("replace_all") else new.replace(o, n, 1)
        else:  # can't locate (tool will fail anyway): fall back to fragments
            new += "\n" + n
            old += "\n" + o
    return fp, old, new

def deny(reason: str, decision: str = "deny") -> int:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                             "permissionDecision": decision,
                                             "permissionDecisionReason": f"slopstop: {reason}"}}))
    return 0

HOOK_SKIP_ENV = ("HUSKY", "HUSKY_SKIP_HOOKS", "LEFTHOOK", "LEFTHOOK_EXCLUDE", "SKIP", "PRE_COMMIT_ALLOW_NO_CONFIG",
                 "GIT_CONFIG_COUNT", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_PARAMETERS")
HOOKED = {"commit": "mFCct", "push": "o", "merge": "msX", "rebase": "sXx", "am": "", "cherry-pick": "sXm",
          "revert": "sXm", "pull": "sX"}
COMMIT_LONG_VALUE = ("--message", "--file", "--author", "--date", "--cleanup", "--fixup", "--squash",
                     "--reuse-message", "--reedit-message", "--template", "--trailer", "--pathspec-from-file")
MUTATE_ALL = {"tee", "mv", "rm", "truncate", "touch", "chmod", "chown", "unlink", "shred", "patch", "rmdir"}
MUTATE_LAST = {"cp", "ln", "install", "rsync", "scp"}
INLINE_CODE = {"python", "python3", "node", "perl", "ruby", "php", "deno", "bun"}
# the last alternative is perl's and ruby's write mode: open(F, ">file"), open($f, '>', ...)
CODE_WRITES = re.compile(r"open\([^)]*,\s*['\"][wax+]|\bwrite|unlink|\bremove|\brename|\breplace\(|shutil|truncate|rmSync|\bos\.(?!(?:path|environ|getcwd|getenv|listdir|scandir|stat|walk)\b)|['\"]\+?>")
AWKS = {"awk", "gawk", "mawk", "nawk"}
FIND_ACTIONS = {"-delete", "-exec", "-execdir", "-ok", "-okdir"}
# programs `find -exec` may run without changing what it found
FIND_READS = {"grep", "egrep", "fgrep", "cat", "head", "tail", "wc", "ls"}
XARGS = re.compile(r"(?:^|[\s|;&(])(?:\S*/)?xargs\b")
VARIABLE = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
# git apply/am options whose value is the next word; any other word is a patch file
PATCH_VALUED = {"-p", "-C", "--directory", "--exclude", "--include", "--whitespace", "--build-fake-ancestor",
                "--patch-format"}
PATCH_PATHS = re.compile(r"^(?:--- |\+\+\+ |diff --git |rename (?:from|to) |copy (?:from|to) ).*$", re.MULTILINE)
# git am steps that take no patch; patch(1) options whose value is the next word
AM_STATE = {"--continue", "--abort", "--skip", "--quit", "--resolved", "-r", "--show-current-patch", "--retry"}
PATCH1_VALUED = {"-i", "--input", "-B", "-D", "-d", "-F", "-g", "-o", "-p", "-r", "-V", "-Y", "-z"}
PATCH_MAX = 1 << 20  # bytes of a patch file read; the paths it changes are in its headers
# options whose value is the next word, not a script, per interpreter (perl's and ruby's -W/-X take none)
VALUED_FLAGS = {"python": r"-[A-Za-z]*[WX]", "shell": r"[-+][A-Za-z]*[oO]|--rcfile|--init-file"}
# flags that, as the only argument, make the program print and exit without reading stdin: each was run
# with a program piped to it. Not `bash -v`, an option that still runs what is piped in.
LONG_EXIT = {"--version", "--help"}
EXIT_FLAGS = {"python": {"-V", "-VV", "-h"} | LONG_EXIT, "node": {"-v", "-h"} | LONG_EXIT,
              "ruby": {"-v", "-h"} | LONG_EXIT, "perl": {"-v", "-V", "-h"} | LONG_EXIT,
              "php": {"-v", "-h"} | LONG_EXIT, "fish": {"-v", "-h"} | LONG_EXIT, "bash": LONG_EXIT}
# what a script or module is told so that it rewrites the files it is given
REWRITE_FLAG = re.compile(r"--(fix(-only)?|write|in-place|out(put(-file)?|file)?)(=.*)?|-[A-Za-z]*[iwo]")
# modules that write a file named by position
WRITER_MODULES = {"json.tool", "zipfile", "tarfile", "gzip"}
FORMATTERS = {"black", "isort", "pyupgrade", "phpcbf"}  # they rewrite unless told to only check
# the options of one tool that make it rewrite
TOOL_WRITES = {"biome": r"--apply(-unsafe)?", "rubocop": r"-[A-Za-z]*[aA][A-Za-z]*|--auto-?correct(-all)?",
               "yapf": r"-[A-Za-z]*i[A-Za-z]*"}
REPORT_FLAGS = {"--junitxml", "--junit-xml"}  # their value is a file that gets written
# `-pe`, `-ne`, `-Bc`: a cluster whose next word is the program
CLUSTER_CODE = {"python": r"-[bBdEiIOPqsSuvx]+c", "perl": r"-[A-Za-z0-9]+[eE]", "ruby": r"-[A-Za-z0-9]+e",
                "node": r"-pe"}
# ruby's own `-i`, alone or after switches that take no value (`-pi`, `-i.bak`): the files are edited in place
RUBY_IN_PLACE = re.compile(r"-[0-9acdlnpsSvwy]*i.*")
# a module's options that name the config file it reads, not one it writes: `pytest -c pytest.ini`
CONFIG_FLAG = re.compile(r"-c|--config|--config-file|--rcfile|--settings|--[\w-]*config[\w-]*")

# the options that may stand beside `--check` and the like: they take no separate value and write no file
APPLY_PLAIN = r"--(?:check|stat|numstat|summary|reverse|verbose)|-[Rv]|-p\d+"
PATCH_PLAIN = r"--(?:dry-run|reverse|forward|force|verbose|quiet|silent)|-[RNEfs]+|-p\d+"

def only_checks(c, g, cmd: str, SH) -> bool:
    """Whether this is a `git apply` that only checks or counts, or a `patch --dry-run`: its options come first, are
    all known, and no word may turn into another one. After a file, POSIXLY_CORRECT makes an option a file too.
    Before `apply` only `-C DIR` may stand: git runs filters that a setting given there (`-c`, `--config-env`) names."""
    if g and g.sub == "apply" and {*c.argv[1:-len(g.args) - 1:2]} <= {"-C"}:
        args, modes, plain = g.args, {"--check", "--stat", "--numstat"}, APPLY_PLAIN
    elif c.prog == "patch":
        args, modes, plain = c.argv[1:], {"--dry-run"}, PATCH_PLAIN
    else:
        return False
    if c.env or has(XARGS, cmd) or any(isinstance(a, SH.Expanded) or re.search(r"[$`{*?\[]", a) for a in args):
        return False
    leading = list(itertools.takewhile(lambda a: a.startswith("-"), args))
    files = args[len(leading):]
    if c.prog == "patch" and files and leading[-1:] == ["-i"]:
        leading.pop()  # `-i FILE` names the patch
    return (not modes.isdisjoint(leading) and all(re.fullmatch(plain, a) for a in leading)
            and not any(a.startswith("-") for a in files))

def bypass_reason(c, SH) -> str | None:
    """Why this simple command would switch a git hook or gate off, if it would."""
    named = [k for k in c.env if k in HOOK_SKIP_ENV]
    if c.prog == "export":
        named += [a.partition("=")[0] for a in c.argv[1:] if a.partition("=")[0] in HOOK_SKIP_ENV]
    if named and (c.prog in ("git", "export", "") or c.prog in SH.SHELLS):
        return f"`{named[0]}=` switches git hooks off"
    if c.prog == "chmod" and any(re.match(r"[ugoa]*-[rwx]*x", a) for a in c.argv[1:]) and any("hooks" in a for a in c.argv[1:]):
        return "`chmod -x` on a hook switches it off"
    g = SH.git_call(c)
    if not g:
        return None
    if any(k.startswith("core.hookspath") for k in g.config):
        return "`-c core.hooksPath=` moves git away from its hooks"
    if g.sub == "config":
        keys = [a for a in g.args if a.lower().startswith("core.hookspath")]
        if keys and "--get" not in g.args and g.args[-1] != keys[0]:
            return "`git config core.hooksPath` moves git away from its hooks"
    if g.sub in HOOKED:
        shorts, longs, _ = SH.options(g.args, HOOKED[g.sub], COMMIT_LONG_VALUE)
        if SH.has_long(longs, "--no-verify", 9):
            return "`--no-verify` skips the git hooks"
        if g.sub == "commit" and "n" in shorts:
            return "`git commit -n` skips the git hooks"
    return None

def target_directory(c) -> str | None:
    """The `-t DIR` / `--target-directory=DIR` of cp, mv, ln or install: every source lands in DIR."""
    if c.prog not in ("cp", "mv", "ln", "install"):
        return None
    for i, a in enumerate(c.argv[1:], start=1):
        if a.startswith("--target-directory="):
            return a.partition("=")[2]
        if a == "--target-directory" or re.fullmatch(r"-[A-Za-z]*t", a):
            return c.argv[i + 1] if i + 1 < len(c.argv) else None
        if m := re.fullmatch(r"-[A-Za-z]*t(.+)", a):
            return m[1]
    return None

def write_targets(c, SH) -> list[str]:
    """Paths this simple command writes, moves or deletes, as far as its arguments show."""
    args = [a for a in c.argv[1:] if not a.startswith("-")]
    out = list(c.writes)
    directory = target_directory(c)
    if directory is not None:
        out += [directory] + [os.path.join(directory, os.path.basename(a.rstrip("/"))) for a in args if a != directory]
    if c.prog in MUTATE_ALL:
        out += args
    elif c.prog in MUTATE_LAST and directory is None:
        out += args[-1:]
    elif c.prog == "sed" and any(a.startswith("--in-place") or re.fullmatch(r"-[A-Za-z]*i.*", a) for a in c.argv[1:]):
        out += args
    elif c.prog == "perl" and any(re.fullmatch(r"-[A-Za-z]*i.*", a) for a in c.argv[1:]):
        out += args
    elif c.prog == "dd":
        out += [a[3:] for a in c.argv[1:] if a.startswith("of=")]
    elif c.prog in INLINE_CODE:
        for i, a in enumerate(c.argv[1:-1], start=1):
            if a in ("-c", "-e", "--eval", "-p") and CODE_WRITES.search(c.argv[i + 1]):
                out += re.findall(r"[\w./@-]+", c.argv[i + 1])
    g = SH.git_call(c)
    if g and g.sub in ("checkout", "restore", "rm", "mv"):
        # git takes its paths from its -C directory
        out += [os.path.join(g.directory or "", a) for a in g.args if not a.startswith("-")]
    return out

def gate_path(tok: str, root: Path, cfg: dict, bases: list[Path], deadline: float = math.inf) -> str | None:
    """The protected path `tok` names, resolved from each directory the command may run in, or None.
    A directory that holds protected files (`.github`, `.github/workflows`) counts: deleting it deletes them.
    The name as written counts beside the file it leads to: a gate file may be a link, or stand in a linked folder.
    TimeoutError past `deadline`."""
    for base in bases:
        if time.monotonic() > deadline:
            raise TimeoutError
        path = os.path.normpath(base / os.path.expanduser(tok))
        for t in dict.fromkeys((rel(root, path), path.removeprefix(f"{root}/"))):
            if t and ("/" in t or "." in t) and (is_protected(t, cfg) or is_protected(t + "/_", cfg)
                                                 or any(g.startswith(t + "/") for g in PROTECTED_DEFAULT + list(cfg.get("protected", [])))):
                return t
    return None

def named_gate(text: str, root: Path, cfg: dict, bases: list[Path], deadline: float = math.inf) -> str | None:
    """The first protected path a word of `text` names; a diff's `a/` and `b/` prefixes are dropped."""
    for word in dict.fromkeys(re.findall(r"[\w./@~+-]+", text)):
        for tok in (word, word[2:] if word.startswith(("a/", "b/")) else ""):
            if tok and (t := gate_path(tok, root, cfg, bases, deadline)):
                return t
    return None

def find_changes(args: list[str]) -> bool:
    """Whether a `find` with these arguments may delete or write, not only read what it finds."""
    if not FIND_ACTIONS & set(args):
        return False
    return any(a == "-delete" or a.startswith(("-fprint", "-fls"))
               or (a in FIND_ACTIONS and "".join(args[i + 1:i + 2]) not in FIND_READS)
               for i, a in enumerate(args))

def awk_only_compares(program: str) -> bool:
    """Whether each `>` and `|` of an awk program stands in a pattern, outside every action, where `>`
    compares. False when its braces cannot be counted or its strings cannot be told from regexes."""
    # `#` may open a comment or stand in a regex, and a quote between slashes may stand in one
    if "#" in program or re.search(r'/[^/\n]*"[^/\n]*/', program):
        return False
    bare = re.sub(r'"(?:\\.|[^"\\\n])*"', '""', program)
    if re.search(r"\bsystem\s*\(|\binplace\b|(?<!\|)\|&?\s*getline|/[^/\n]*[{}][^/\n]*/", bare):
        return False
    depth = 0
    for mark in re.findall(r"\|\||[{}>|]", bare):
        depth += {"{": 1, "}": -1}.get(mark, 0)
        if depth < 0 or (depth and mark in (">", "|")):
            return False
    return depth == 0

def default_refs(root: Path) -> set[str]:
    """The names of the default branch and of its copy from origin."""
    head = sh(["git", "symbolic-ref", "-q", "refs/remotes/origin/HEAD"], root).stdout.strip()
    name = head.removeprefix("refs/remotes/origin/") or next(
        (n for n in ("main", "master") for ref in (f"refs/remotes/origin/{n}", f"refs/heads/{n}")
         if sh(["git", "rev-parse", "--verify", "-q", ref], root).returncode == 0), None)
    return {name, f"origin/{name}", f"refs/heads/{name}", f"refs/remotes/origin/{name}"} if name else set()

def restores_only(g, root: Path) -> bool:
    """Whether a git call only unstages the paths it names, stops tracking them or puts back what the
    default branch has. An option it does not know means no."""
    before = g.args[:g.args.index("--")] if "--" in g.args else g.args
    if g.sub == "rm":
        return "--cached" in before
    if g.sub == "checkout":
        refs = [a for a in before if a not in ("-q", "--quiet")]
        return "--" in g.args and len(refs) == 1 and refs[0] in default_refs(root)
    if g.sub != "restore":
        return False
    staged = worktree = False
    source = None
    words = iter(before)
    for a in words:
        if a in ("-s", "--source"):
            source = next(words, "")
        elif a.startswith("--source="):
            source = a.partition("=")[2]
        elif re.fullmatch(r"-[SWq]+", a):
            staged, worktree = staged or "S" in a, worktree or "W" in a
        elif a in ("--staged", "--worktree"):
            staged, worktree = staged or a == "--staged", worktree or a == "--worktree"
        elif a.startswith("-") and a != "--quiet":
            return False
    if staged and not worktree and source in (None, "HEAD"):
        return True
    return source in default_refs(root)

def never_committed(tok: str, root: Path, cfg: dict, bases: list[Path]) -> bool:
    """Whether neither HEAD nor the diff base has a gate file `tok` may name. A pattern cannot be told.
    Untracking a committed one would make its next version a first config."""
    if re.search(r"[*?\[]|^:", tok):
        return False
    refs = [] if unborn(root) else ["HEAD", resolve_base(root, cfg)]
    return all(absent_in(root, ref, t) for b in bases if (t := gate_path(tok, root, cfg, [b])) for ref in refs)

def prints_lines(c) -> bool:
    """`sed -n 3,9p file`: it cannot write, whatever else the command line holds."""
    return (c.prog == "sed" and c.argv[1:2] == ["-n"] and bool(re.fullmatch(r"[\d,$]+p", "".join(c.argv[2:3])))
            and not any(a.startswith("-") for a in c.argv[3:]))

@functools.lru_cache(maxsize=4)
def has(pattern: re.Pattern, text: str) -> bool:
    """Whether `pattern` is in `text`, searched once for all the commands of one text."""
    return pattern.search(text) is not None

def opaque_text(c, cmd: str, SH) -> str | None:
    """For a command whose writes its arguments do not show, the text that may name what it writes:
    code fed to an interpreter or shell (a heredoc, a pipe), a script's arguments, an awk program that
    writes, a `find` that deletes or runs something, an `xargs` that feeds a mutating command, a patch
    given to `git apply`. None when nothing it does is hidden."""
    args = c.argv[1:]
    if c.prog in AWKS:
        program = " ".join(args)
        writes = re.search(r">|\|\s*\"|\bsystem\s*\(|\binplace\b", program)
        return program if writes and not awk_only_compares(program) else None
    if c.prog == "find":
        return " ".join(args) if find_changes(args) else None
    g = SH.git_call(c)
    if g and g.sub in ("apply", "am"):
        return cmd  # a patch on stdin is in the text; patch files are read by patch_reason
    if has(XARGS, cmd) and c.prog in MUTATE_ALL | MUTATE_LAST | {"sed", "perl", "dd"} and not prints_lines(c):
        return cmd
    code = c.prog in INLINE_CODE or re.fullmatch(r"python3(\.\d+)?", c.prog)
    if not code and c.prog not in SH.SHELLS:
        return None
    return interpreter_text(c.prog, args, cmd, bool(code))

# What a python program may use for heredoc_writes to follow it. With these it reaches no file but through `open(...)`,
# and nothing runs code or another program. Every other name, attribute or import means it cannot be followed.
PY_MODULES = {"re", "json", "sys", "textwrap"}
PY_BUILTINS = set("open print len str int float bool range sorted repr enumerate zip any all set list dict tuple min max "
                  "sum reversed isinstance Exception ValueError AssertionError SystemExit".split())
PY_ATTRIBUTES = set(
    "read readlines readline write writelines close strip lstrip rstrip split rsplit splitlines partition rpartition join "
    "replace format startswith endswith find rfind index rindex count lower upper title encode decode append extend insert "
    "sort items keys values get sub subn search match fullmatch findall finditer compile escape group groups start end span "
    "DOTALL MULTILINE IGNORECASE S M I load loads dump dumps indent dedent argv stdin stdout stderr exit".split())

# What makes python read a heredoc's text in another way than ast.parse: a control character, or a `coding` comment in
# the first two lines.
PY_READS_OTHERWISE = re.compile(r"[\x00-\x08\x0b-\x1f]|\A(?:.*\n)?[ \t]*#.*coding[:=]")

# programs that run neither what they are given nor a file: beside one of these, nothing uses what a heredoc wrote
READERS = {"cd", "echo", "printf", "cat", "head", "tail", "wc", "ls", "diff", "cmp", "grep", "true"}
GIT_READERS = {"diff", "log", "show", "status"}

def only_reads(c) -> bool:
    if c.prog == "git":  # with an option before the subcommand, git may take its settings from elsewhere
        return not c.env and c.argv[1:2] != [] and c.argv[1] in GIT_READERS and not any(a.startswith("--o") for a in c.argv)
    return not c.env and c.prog in READERS

# Files whose name does not tell whether writing them changes a gate: a manifest may hold lint settings, and git's
# configuration (`config` in a bare repository) names programs that git runs. The same goes for the folders.
UNTOLD_FILES = {*map(str.lower, MANIFEST_LINT), "config", "config.worktree", ".gitconfig", "gitconfig"}
UNTOLD_FOLDERS = {".git", "etc", "proc"}

def is_no_gate(file: str, root: Path, cfg: dict, bases: list[Path], deadline: float) -> bool:
    """Whether the name of a written file tells that it is no gate, also on a disk that ignores the case of letters."""
    low_root = Path(str(root.resolve()).lower())
    low_cfg = {"protected": [g.lower() for g in cfg.get("protected", [])]}
    try:
        for named in (base / file for base in bases):
            for path in (Path(str(p).lower()) for p in (named, named.resolve())):
                if path.name in UNTOLD_FILES or UNTOLD_FOLDERS & {*path.parts}:
                    return False
                if gate_path(str(path), low_root, low_cfg, [low_root], deadline):
                    return False
    except (OSError, ValueError, RuntimeError):
        return False
    return file.isascii()  # such a disk also takes some other letters for ASCII ones

def names_bound(tree: ast.Module, nodes: list[ast.AST]) -> Counter | None:
    """How often a python program binds each name. None when it uses a name, an attribute or an import that is not
    listed above."""
    # an import after the first write could load what was written
    leading = list(itertools.takewhile(lambda n: isinstance(n, ast.Import), tree.body))
    if sum(isinstance(n, ast.Import) for n in nodes) != len(leading):
        return None
    bound: Counter = Counter()
    called = {id(n.func) for n in nodes if isinstance(n, ast.Call)}
    for n in nodes:
        if isinstance(n, (ast.ImportFrom, ast.ClassDef, ast.Match)):
            return None
        if isinstance(n, ast.Import) and any(a.name not in PY_MODULES for a in n.names):
            return None
        if isinstance(n, ast.Attribute) and n.attr not in PY_ATTRIBUTES:
            return None
        if isinstance(n, ast.Name) and (n.id.startswith("__") or (hasattr(builtins, n.id) and n.id not in PY_BUILTINS)
                                        or (n.id == "open" and id(n) not in called)):
            return None
        bound.update([n.id] if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load) else
                     [n.asname or n.name] if isinstance(n, ast.alias) else [n.arg] if isinstance(n, ast.arg) else
                     [n.name] if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ExceptHandler)) else [])
    return bound

def opened_to_write(nodes: list[ast.AST], bound: Counter) -> list[str] | None:
    """The files that the program's `open` calls may write. None when one is neither a plain text nor a name that is
    only ever given one."""
    texts = {n.targets[0].id: n.value for n in nodes
             if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)}
    files = []
    for n in nodes:
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "open"):
            continue
        named = {k.arg: k.value for k in n.keywords}
        if not n.args or any(isinstance(a, ast.Starred) for a in n.args) or named.keys() - {"mode", "encoding", "newline", "errors"}:
            return None
        mode = n.args[1] if len(n.args) > 1 else named.get("mode", ast.Constant("r"))
        if isinstance(mode, ast.Constant) and re.fullmatch(r"[rbt]+", str(mode.value)):
            continue
        target = n.args[0]
        if isinstance(target, ast.Name) and bound[target.id] == 1:
            target = texts.get(target.id)
        if not (isinstance(target, ast.Constant) and isinstance(target.value, str)):
            return None
        files.append(target.value)
    return files

# The only ways to start python whose program is followed: an option, a script or another input changes what runs.
PY_START = re.compile(r"""(?:^|[\n;&|])[ \t]*python3?[ \t]+(?:-[ \t]+)?<<[ \t]*(['"]?)\w+\1[ \t]*(?:$|[\n;&|>]|2>)""")
PY_ARGV = (["python3"], ["python3", "-"], ["python"], ["python", "-"])

def heredoc_writes(c, cmd: str, simples: list, deadline: float, SH, marked: bool = False) -> tuple[list, str, list] | None:
    """(files written, the command without the program, the program's nodes) for a python program in the command's one heredoc,
    when each file it opens to write is a plain text or a name that is only ever given one, no text in it holds a
    skip or a suppression (unless `marked`), and the rest of the command only reads, in folders that it names. Else None."""
    docs = SH.heredocs(cmd, deadline)
    if c.argv not in PY_ARGV or c.env or c.prefix or len(docs) != 1 or c.heredocs != [docs[0][0]]:
        return None
    body, quoted = docs[0]
    rest = cmd.replace(body, "")
    if cmd.count(body) != 1 or rest.count("<") != 2 or not PY_START.search(rest) or re.search(r"[(`]", rest):
        return None
    if PY_READS_OTHERWISE.search(body) or (not quoted and re.search(r"[$`\\]", body)):
        return None
    for o in simples:
        if o is not c and not only_reads(o):
            return None
        if o.prog == "cd" and not re.fullmatch(r"~(?:/[\w./+@-]*)?|[\w./+@][\w./+@-]*", " ".join(o.argv[1:])):
            return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(body)
        nodes = list(ast.walk(tree))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    texts = (n.value if isinstance(n.value, str) else n.value.decode("latin-1") for n in nodes
             if isinstance(n, ast.Constant) and isinstance(n.value, (str, bytes)))
    if not marked and any(SUPPRESS.search(line) or FOCUS.search(line) for text in texts for line in text.split("\n")):
        return None
    bound = names_bound(tree, nodes)
    files = None if bound is None else opened_to_write(nodes, bound)
    return None if files is None else (files + [w for o in simples for w in o.writes], rest, nodes)

def program_change(nodes: list[ast.AST]) -> dict:
    """The tool input of the Edit, or for a program that reads nothing the Write, that a python program amounts to."""
    given = [(n.targets[0], n.value) for n in nodes if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)]
    def text(node: ast.AST) -> str:
        found = [node]
        for n in found:  # what a comparison or another method is given is looked for, not written
            if not isinstance(n, ast.Compare) and getattr(getattr(n, "func", None), "attr", "join") in ("join", "format"):
                found += [v for k, v in given if getattr(k, "id", "") == n.id] if isinstance(n, ast.Name) else ast.iter_child_nodes(n)
        return "\n".join(n.value for n in found if isinstance(n, ast.Constant) and isinstance(n.value, str))
    edits = []
    for n in nodes:
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.args:
            of, name = n.func.value, n.func.attr
            if len(n.args) > 1 and (name == "replace" or (name in ("sub", "subn") and getattr(of, "id", "") == "re")):
                edits.append({"old_string": text(n.args[0]), "new_string": text(n.args[1])})
            elif name in ("write", "writelines", "append", "insert") and not isinstance(of, ast.Attribute):
                edits.append({"new_string": text(n.args[-1])})
        elif isinstance(n, ast.AugAssign) or (isinstance(n, ast.Assign) and not isinstance(n.targets[0], ast.Name)):
            edits.append({"new_string": text(n.value)})
    reads = any(getattr(n, "attr", "").startswith("read") for n in nodes)
    return {"edits": edits} if reads else {"content": "\n".join(e["new_string"] for e in edits)}

# a command of a sed or perl program: `s`, one that adds lines, or one without a text; nothing is read past any other
SED_COMMAND = re.compile(
    r"[\s;{}]*+(?:[\d$,~+]|/(?:\\.|[^/\\])*/I?)*+[\s!]*+(?:s([^\w\s\\])((?:\\.|(?!\1)[^\\])*)\1"
    r"((?:\\.|(?!\1)[^\\])*)\1\w*|[aic]\\*\s*((?:\\.|[^\\\n])*)|[dDgGhHnNpPqx=](?=[\s;}]|$))", re.DOTALL)

def unescaped(text: str) -> str:
    return re.sub(r"\\(\W)", r"\1", re.sub(r"\\+([nt])", lambda m: {"n": "\n", "t": "\t"}[m[1]], text))

def in_place(c) -> list[tuple[list[str], dict]]:
    """([file], the tool input of the Edit it amounts to) for each file of a `sed -i` or `perl -i`."""
    args = [a for a in c.argv[1:] if a]
    if c.prog not in ("sed", "perl") or not any(re.fullmatch(r"--in-place.*|-[a-zE0-9]*i.*", a) for a in args):
        return []
    words = [a for a in args if not a.startswith("-")]
    programs = ([a for flag, a in itertools.pairwise(args) if re.fullmatch(r"-[^-i]*e|--expression", flag)]
                or words[:c.prog == "sed"])
    at, edits = 0, []
    while m := SED_COMMAND.match("\n".join(programs), at):
        at = m.end()
        edits.append({"old_string": unescaped(m[2] or ""), "new_string": unescaped(m[3] or m[4] or "")})
    return [([w], {"edits": edits}) for w in words if w not in programs]

def printed(c, SH) -> str | None:
    """What echo, printf, or `cat` or `tee` with a heredoc prints. None for another command."""
    text = " ".join(c.argv[1:])
    if c.heredocs and (c.prog == "tee" or (c.prog == "cat" and text in ("", "-"))):
        return c.heredocs[-1]
    if c.prog not in ("echo", "printf") or any(isinstance(a, SH.Expanded) for a in c.argv):
        return None
    if c.prog == "echo":
        flags = re.match(r"(?:-[neE]+ )*", text)[0]
        return unescaped(text[len(flags):]) if "e" in flags else text[len(flags):]
    form, *values = c.argv[1 + (c.argv[1:2] == ["--"]):] or [""]
    slot, given = re.compile(r"%[-+ #\d.]*[a-zA-Z]"), iter(values)
    rounds = math.ceil(len(values) / max(1, len(slot.findall(form)))) or 1  # printf uses its format again for more values
    return unescaped(slot.sub(lambda _: next(given, ""), form * rounds))

def added_suppression(cmd: str, simples: list, start: Path, root: Path, cfg: dict, SH, deadline: float):
    """The Write check's verdict on a suppression or skip that the command visibly writes to a file."""
    changes = []  # (index of the command, files, tool input)
    for i, c in enumerate(simples):
        if c.heredocs and c.argv in PY_ARGV and (found := heredoc_writes(c, cmd, simples, deadline, SH, marked=True)):
            changes.append((i, [f for f in found[0] if all(f not in o.writes for o in simples)], program_change(found[2])))
    if "\\" in cmd:  # the parser drops the backslash of a `\n` in double quotes
        simples = SH.commands(re.sub(r"\\([nt])", r"\\\\\1", cmd), deadline)[0]
    for i, c in enumerate(simples):
        changes += [(i, *change) for change in in_place(c)]
        text, files = printed(c, SH), c.writes + [a for a in c.argv[1:] if c.prog == "tee" and not a.startswith("-")]
        if c.prog == "tee" and text is None and i and not simples[i - 1].writes and re.search(r"\|&?\s*(?:sudo\s+)?tee\b", cmd):
            text = printed(simples[i - 1], SH)
        for f in files if text is not None else []:
            adds = {"-a", "--append"} & {*c.argv} or re.search(r">>\s*['\"]?" + re.escape(f), cmd)
            changes.append((i, [f], {"new_string": text} if adds else {"content": text}))
    for i, files, change in itertools.takewhile(lambda _: time.monotonic() < deadline, changes):
        hits = []
        for file in files:
            paths = [base / os.path.expanduser(file) for base in reversed(cd_bases(simples[:i], start))]
            path = str(next((p for p in paths if p.is_file()), paths[0]))
            known = not isinstance(file, SH.Expanded) and not re.search(r"[$*?\[{]", file) and lang_of(rel(root, path), root)
            hits.append(known and pre_verdict({"tool_input": {"file_path": path, **change}}, root, cfg))
        if hits and all(hit and hit[0] == "suppression-added" for hit in hits):  # a program's text may go to any file
            return hits[0]
    return None

def rewrites(name: str, args: list[str]) -> bool:
    """Whether the script or module `name` run with `args` is visibly a formatter or fixer."""
    words = [os.path.basename(name), *args]
    writes = TOOL_WRITES.get(words[0])
    if name in WRITER_MODULES or any(REWRITE_FLAG.fullmatch(a) or (writes and re.fullmatch(writes, a)) for a in args):
        return True
    formats = FORMATTERS & set(words[:3]) or ("format" in args and "ruff" in words[:3])
    return bool(formats) and not {"--check", "--diff"} & set(args)

def program_word(prog: str, args: list[str], i: int, code: bool) -> tuple[bool, str | None]:
    """(whether `args[i]` says what program runs, and what that program visibly writes)."""
    a = args[i]
    python = re.fullmatch(r"python(3(\.\d+)?)?", prog)
    if a in ("-c", "-e", "--eval", "-p", "-E") if code else re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a):
        return True, None  # inline code: parsed as a command (shells) or read by write_targets
    cluster = CLUSTER_CODE.get("python" if python else prog, r"(?!)")
    if re.fullmatch(cluster, a) or (prog == "deno" and a == "eval") or (prog == "ruby" and RUBY_IN_PLACE.fullmatch(a)):
        return True, " ".join(args[i + 1:])
    if prog == "deno" and a == "fmt":
        return True, None if "--check" in args else " ".join(args[i + 1:])
    if code and (m := re.fullmatch(r"-[bBdEiIOPqsSuvx]*m(.*)" if python else r"-m()", a)):
        module, rest = (m[1], args[i + 1:]) if m[1] else ("".join(args[i + 1:i + 2]), args[i + 2:])
        return True, script_text(module, rest) if module else None
    return False, None

def interpreter_text(prog: str, args: list[str], cmd: str, code: bool) -> str | None:
    """opaque_text for an interpreter (`code`) or a shell: the whole command when the program comes from
    stdin, and the words after its script or module when it visibly rewrites them. Any other script or
    module may be given a gate file as an argument (a test run, a linter's config): the diff check still
    reports one that was changed."""
    python = re.fullmatch(r"python(3(\.\d+)?)?", prog)
    if len(args) == 1 and args[0] in EXIT_FLAGS.get("python" if python else prog, ()):
        return None
    valued = VALUED_FLAGS.get("python" if python else "" if code else "shell", r"(?!)")
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-", "/dev/stdin", "/dev/fd/0"):
            break  # the program comes from stdin
        found, text = program_word(prog, args, i, code)
        if found:
            return text
        if re.fullmatch(valued, a):
            i += 2
            continue
        if not a.startswith("-") and (code or not a.startswith("+")):
            return script_text(a, args[i + 1:])  # a script file
        i += 1
    # the program comes from stdin: a heredoc or a pipe, both somewhere in the command's text
    return cmd if not code or has(CODE_WRITES, cmd) else None

def script_text(name: str, args: list[str]) -> str | None:
    """What the script or module `name` visibly writes: all its arguments when it rewrites files, else the
    report files it is told to write."""
    if os.path.basename(name) == "coverage" and "run" in args:  # it runs the module after its `-m`
        for i, a in enumerate(args):
            if a.startswith("-m") and (rest := [a[2:], *args[i + 1:]] if a[2:] else args[i + 1:]):
                return script_text(rest[0], rest[1:])
    if rewrites(name, args):
        return module_text(name, args)
    reports = [value if eq else " ".join(args[i + 1:i + 2])
               for i, (flag, eq, value) in enumerate(a.partition("=") for a in args) if flag in REPORT_FLAGS]
    return " ".join(reports) or None

def module_text(module: str, args: list[str]) -> str:
    """A module's arguments, without the config file it is told to read (`pytest -c pytest.ini`,
    `--cov-config=.coveragerc`): the rest may name what it writes. zipfile's and tarfile's `-c` is
    create, its value the archive written."""
    if module in ("zipfile", "tarfile"):
        return " ".join(args)
    out, i = [], 0
    while i < len(args):
        flag, eq, _ = args[i].partition("=")
        if CONFIG_FLAG.fullmatch(flag):
            i += 1 if eq else 2
            continue
        out.append(args[i])
        i += 1
    return " ".join(out)

def patch_files(c, g) -> tuple[list[tuple[str, str]], bool]:
    """The patch files `git apply`/`git am` (`g`) or `patch` (`c`) reads, each with the directory it is
    named from, and whether the patch may come from stdin instead (a pipe, whose content is not seen)."""
    files = [(name, "") for name in c.reads]  # `< fix.patch` is opened by the shell, in its own directory
    if g is not None:
        skip = False
        for a in g.args:
            if skip:
                skip = False
            elif a in PATCH_VALUED:
                skip = True
            elif not a.startswith("-"):
                files.append((a, g.directory or ""))
        if AM_STATE & {a.partition("=")[0] for a in g.args}:
            return files, False  # `git am --continue`, `--show-current-patch=diff` and the like take no patch
    else:
        args, positional, i = c.argv[1:], [], 0
        while i < len(args):
            a = args[i]
            if a in ("-i", "--input") and i + 1 < len(args):
                files.append((args[i + 1], ""))
            elif a.startswith("--input=") or re.fullmatch(r"-i.+", a):
                files.append((a.partition("=")[2] if a.startswith("--") else a[2:], ""))
            elif not a.startswith("-"):
                positional.append(a)
            i += 2 if a in PATCH1_VALUED else 1
        files += [(name, "") for name in positional[1:2]]  # `patch [file [patchfile]]`
    return files, not files

def patch_reason(c, g, root: Path, cfg: dict, bases: list[Path],
                 subagent: bool) -> tuple[str, str] | None:
    """(gate, reason) when a patch given to `git apply`, `git am` or `patch` changes a gate path, or, for
    a subagent, cannot be read (missing, larger than PATCH_MAX, or piped in): what it changes is unknown."""
    prog = f"git {g.sub}" if g is not None else "patch"
    files, stdin = patch_files(c, g)
    for body in c.heredocs:  # a heredoc's patch is in the command's text: read like a patch file
        if t := named_gate("\n".join(PATCH_PATHS.findall(body)), root, cfg, [root, *bases]):
            return t, f"the patch in this heredoc changes the protected gate file `{t}`"
    if stdin and subagent and not c.heredocs:
        return "", (f"`{prog}` reads its patch from stdin here, which this hook cannot see, so the files it "
                    "changes are unknown; save the patch inside the repository and name the file")
    for name, directory in files:
        paths = [base / directory / os.path.expanduser(name) for base in bases]
        try:
            found = next(p for p in paths if p.is_file())
            with found.open("rb") as handle:
                data = handle.read(PATCH_MAX + 1)
        except (StopIteration, OSError):
            data = None
        if data is None or len(data) > PATCH_MAX:
            if subagent:
                return "", (f"`{prog}` reads `{name}`, which this hook cannot read in full (missing, or over "
                            f"{PATCH_MAX} bytes), so the files it changes are unknown; put a smaller patch "
                            "inside the repository, or ask the coordinator")
            continue
        text = data.decode("utf-8", "replace")
        if t := named_gate("\n".join(PATCH_PATHS.findall(text)), root, cfg, [root, *bases]):
            return t, f"the patch `{name}` changes the protected gate file `{t}`"
    return None

def cd_bases(simples: list, start: Path) -> list[Path]:
    """Every directory a `cd` may lead to; whether it ran first is not known, so each counts."""
    bases = [start]
    for c in simples:
        if c.prog in ("cd", "pushd") and len(c.argv) > 1 and not c.argv[1].startswith("-"):
            bases.append(Path(os.path.normpath(bases[-1] / os.path.expanduser(c.argv[1]))))
    return bases

def assigned_values(simples: list) -> dict[str, list[str]]:
    """Every value each variable is assigned anywhere in the command."""
    values: dict[str, dict[str, None]] = {}
    for c in simples:
        if not c.argv:
            for k, v in c.env.items():
                values.setdefault(k, {})[v] = None
    return {k: list(v) for k, v in values.items()}

# above this many combinations of values a word counts as unresolved
MAX_SPELLINGS = 64

def spellings(tok: str, last: dict[str, str], every: dict[str, list[str]]):
    """What `tok` may expand to: with the last plain assignments, then with each value ever assigned."""
    def expand(values: dict[str, str]) -> str:
        return VARIABLE.sub(lambda m: values.get(m[1] or m[2], m[0]), tok)

    yield expand(last)
    names = [n for n in dict.fromkeys(m[1] or m[2] for m in VARIABLE.finditer(tok)) if n in every]
    if math.prod(len(every[n]) for n in names) > MAX_SPELLINGS:
        yield tok
        return
    for combination in itertools.product(*(every[n] for n in names)):
        yield expand(dict(zip(names, combination, strict=True)))

READ_BUDGET = 30  # seconds; the hook has 60

def bash_verdict(cmd: str, root: Path, cfg: dict, cwd: Path | None = None,
                 subagent: bool = False) -> tuple[str, str, str] | None:
    import shellcmd as SH
    try:
        return command_verdict(cmd, root, cfg, cwd, subagent, SH, time.monotonic() + READ_BUDGET)
    except (SH.OutOfTime, TimeoutError):
        return "gate-bypass", "", ("this command took too long to read, or nests too deeply, so it was not checked; "
                                   "split it into smaller calls")

def command_verdict(cmd: str, root: Path, cfg: dict, cwd: Path | None, subagent: bool, SH,
                    deadline: float) -> tuple[str, str, str] | None:
    """bash_verdict within `deadline`. SH.OutOfTime or TimeoutError when that is not enough."""
    simples = SH.commands(cmd, deadline)[0]
    # A command behind a keyword may not run. So the reading without keywords still counts, and the one
    # with them only adds directories and values to it.
    plain = SH.parse(cmd)
    bases = list(dict.fromkeys(cd_bases(plain, cwd or root) + cd_bases(simples, cwd or root)))
    last = {k: v for c in plain if not c.argv for k, v in c.env.items()}  # `f=path; ... > $f`
    every = assigned_values(simples)
    gate_in = functools.cache(lambda text: named_gate(text, root, cfg, bases, deadline))
    for c in simples:
        if time.monotonic() > deadline:
            raise TimeoutError
        if why := bypass_reason(c, SH):
            return "gate-bypass", "", f"{why}; bypassing git hooks/gates is not allowed, fix the findings instead"
        g = SH.git_call(c)
        restores = g and restores_only(g, root)
        untracks = restores and g.sub == "rm"  # passes only for what was never committed
        checks = only_checks(c, g, cmd, SH)
        targets = c.writes if checks or (restores and not untracks) else write_targets(c, SH)
        for target, tok in ((t, word) for t in targets for word in spellings(t, last, every)):
            if "$" in tok:
                if t := gate_in(cmd):
                    return "gate-tampered", t, (f"a write to `{tok}`, a variable this hook cannot resolve, in a command "
                                                f"that names the protected gate file `{t}`; write to literal paths")
                continue
            if untracks and target not in c.writes and never_committed(tok, root, cfg, bases):
                continue
            if t := gate_path(tok, root, cfg, bases, deadline):
                return "gate-tampered", t, f"shell write touching protected gate file `{t}`"
        if checks:
            continue
        if ((g and g.sub in ("apply", "am")) or c.prog == "patch") and (
                hit := patch_reason(c, g if c.prog != "patch" else None, root, cfg, bases, subagent)):
            return "gate-tampered", hit[0], hit[1]
        if (text := opaque_text(c, cmd, SH)) is not None and (t := gate_in(text)):
            if (text is cmd and (followed := heredoc_writes(c, cmd, simples, deadline, SH)) and not gate_in(followed[1])
                    and all(is_no_gate(f, root, cfg, bases, deadline) for f in followed[0])):
                continue
            return "gate-tampered", t, (f"`{c.prog}` here runs code or deletes files that this hook cannot follow, in a "
                                        f"command that names the protected gate file `{t}`")
    with contextlib.suppress(Exception):  # what this check cannot read, or not in time, keeps the verdict it had
        return added_suppression(cmd, simples, cwd or root, root, cfg, SH, deadline)
    return None

def opted_in(root: Path) -> bool:
    """Hooks installed user-wide only act in repos that opt in with a `.slop.toml` (or SLOP_ALL=1)."""
    return config_file(root) is not None or os.environ.get("SLOP_ALL") == "1"

def log_hits(root: Path, inp: dict, event: str, t0: float, decision: str,
             hits: list[tuple[str, str, str, str]]) -> None:
    """Append one line per finding (rule, severity, decision, file) plus one timed line for the whole
    hook call to hits.jsonl in the shared git dir, the raw data for `nonslop stats`. A failed write must
    never change what the hook decides, so it is dropped."""
    if not git_root(root):
        return
    base = {"ts": round(time.time(), 3), "session": inp.get("session_id", ""), "event": event,
            "branch": current_branch(root)}
    recs = [{**base, "rule": r, "severity": s, "decision": d, "file": f} for r, s, d, f in hits]
    recs.append({**base, "rule": None, "decision": decision, "ms": int((time.monotonic() - t0) * 1000)})
    try:
        append_hits(root, recs)
    except OSError:
        pass

def hook_pre(inp: dict) -> int:
    t0 = time.monotonic()
    root = hook_root(inp)
    if not opted_in(root):
        return 0
    hit = pre_verdict(inp, root, load_config(root))
    decision = "pass"
    if hit:
        decision, reason = "deny", hit[2]
        if hit[0] == "gate-tampered":
            if owner_answers(inp):
                decision, reason = "ask", f"{reason}. The owner approves or refuses this one change."
            else:
                reason += (". No one can answer a permission prompt here, so hand the owner a ready-to-run "
                           "script or command that makes this change, and fix the code meanwhile.")
        deny(reason, decision)
    log_hits(root, inp, "pre", t0, decision, [(hit[0], "block", decision, hit[1])] if hit else [])
    return 0

def owner_answers(inp: dict) -> bool:
    """Whether a permission "ask" for a gate edit reaches a person who decides it. Only Manual mode
    ("default") in an attended interactive CLI qualifies: the docs leave open whether acceptEdits, plan or
    bypassPermissions approve a hook's ask on their own, dontAsk and `-p` refuse it unseen (where a
    prompt tool or PermissionRequest hook may also approve it), and in auto mode it only "normally" reaches
    the prompt. Subagents count: their prompts are passed through to the main session."""
    if os.environ.get("CLAUDE_CODE_REMOTE") == "true" or os.environ.get("CLAUDE_CODE_SESSION_ATTENDED") == "0":
        return False
    return os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "cli" and inp.get("permission_mode") == "default"

def pre_verdict(inp: dict, root: Path, cfg: dict) -> tuple[str, str, str] | None:
    """(rule, file, reason) when the proposed tool call must be denied."""
    tool = inp.get("tool_name", "")
    if tool == "Bash":
        cmd = (inp.get("tool_input") or {}).get("command", "")
        if not isinstance(cmd, str):
            raise TypeError("tool_input.command is not a string")
        return bash_verdict(cmd, root, cfg, Path(inp.get("cwd") or root), bool(inp.get("agent_id")))
    fp, old, new = proposed_texts(inp)
    if not fp:
        return None
    p = rel(root, fp)
    # `rel` follows a link; a link with a gate's name is what the tool reads, wherever it points
    if Path(fp).is_symlink() and is_protected(named := rel(root, str(Path(fp).parent)) + "/" + Path(fp).name, cfg):
        return "gate-tampered", named.removeprefix("./"), f"`{Path(fp).name}` is a link with the name of a gate"
    if is_protected(p, cfg) and not new_gate_passes(root, p, new, resolve_base(root, cfg), cfg):
        return "gate-tampered", p, f"`{p}` is a lint/CI/hook gate; only the owner approves a change to it"
    name = Path(p).name
    if name in MANIFEST_LINT and not is_protected(p, cfg) \
            and manifest_change(root, p, old, new, resolve_base(root, cfg), cfg) == "changed":
        return "gate-tampered", p, f"lint settings in `{name}` are a gate; only the owner approves a change to them"
    if not cfg["allow_suppressions"] and lang_of(p, root):
        allowed = tuple(cfg.get("allow_suppress", ()))
        lang = lang_of(p, root)
        lines = new.splitlines()
        acted = without_conditional_skips(lines, p, lang)
        if not (root / p).exists() and generated(lines, lang):
            acted = [t if has_skip(t, p, lang) else "" for t in acted]
        fresh = new_suppressions(without_conditional_skips(old.splitlines(), p, lang), acted, allowed, p, lang)
        if fresh:
            m = next((l.strip() for l, t in zip(lines, acted) if suppression_key(t, allowed, p, lang) in fresh), "?")
            return ("suppression-added", p,
                    (f"adding a suppression/skip (`{m[:60]}`) needs user approval. Fix the cause, or stop and ask. "
                     f"Only the owner can allow one, with `[slop] allow_suppress` in "
                     f"`{(config_file(root) or root / CONFIG_FILES[0]).name}`."))
    if is_test_path(p) and lang_of(p, root):
        lang = lang_of(p, root)
        asserts_kept, tests_kept = checks_kept(old, new, lang)
        if (real_asserts(new.splitlines(), lang) < real_asserts(old.splitlines(), lang) and not asserts_kept
                and not asserts_moved(old, new, lang)):
            return ("test-weakened", p,
                    "this edit removes test assertions (comments and assertions that cannot fail do not count). "
                    "Change the code to satisfy the test; if the task changed the required behaviour, assert the new one; else ask the user.")
        if len(dead_blocks(new.splitlines(), lang)) > len(dead_blocks(old.splitlines(), lang)):
            return ("test-weakened", p,
                    ("this edit puts test assertions under a block that never runs (`if False:`). "
                     "Change the code to satisfy the test; if the task changed the required behaviour, assert the new one; else ask the user."))
        if x := presence_swap_texts(old, new, lang):
            return ("test-weakened", p,
                    (f"this edit replaces a comparison on `{x[:40]}` with a check that it merely exists. "
                     "Change the code to satisfy the test; if the task changed the required behaviour, assert the new one; else ask the user."))
        if emptied_tests(new, lang) > emptied_tests(old, lang):
            return ("test-weakened", p,
                    "this edit makes a test return before it checks anything. "
                    "If the test no longer applies, stop and ask the user.")
        if len(test_names(new)) < len(test_names(old)) and not tests_kept:
            return ("test-removed", p,
                    "this edit removes or renames a test so the runner no longer sees it. "
                    "If the test no longer applies, stop and ask the user.")
    return None

def hook_post(inp: dict) -> int:
    t0 = time.monotonic()
    root = hook_root(inp)
    if not opted_in(root):
        return 0
    fs = post_findings(inp, root, load_config(root))
    log_hits(root, inp, "post", t0, "warn" if fs else "pass", [(f.rule, f.sev, "warn", f.file) for f in fs])
    return 0

def post_findings(inp: dict, root: Path, cfg: dict) -> list[Finding]:
    fp, _, _ = proposed_texts(inp)
    if not fp or not git_root(root):
        return []
    p = rel(root, fp)
    if excluded(p, cfg) or not (root / p).is_file():
        return []
    diffs = collect_diff(root, "base", resolve_base(root, cfg), only=[p])
    fs = run_checks(root, diffs, cfg, fast=True)
    # blocking first, so the cut at max_findings never hides what Stop will block on
    blocking = [f for f in fs if f.sev == "block"]
    lim = cfg["max_findings"]
    due = blocking + new_advisories(root, inp.get("session_id"), p, fs, max(0, lim - len(blocking)))
    shown = due[:lim]
    if due:
        listed = shown or due  # a max_findings of 0 lists nothing, and Stop still blocks
        marked = sum(f.sev == "block" for f in listed)
        verdict = ("These are advisory: Stop will not block on them." if not marked else
                   "Fix now; Stop will block on these." if marked == len(listed) else
                   "Fix now; Stop will block on those not marked (advisory).")
        msg = fmt(due, cfg, f"slopstop: {len(due)} issue(s) in your edit of {p}. {verdict}")
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": msg}}))
    return shown

def new_advisories(root: Path, session: str | None, path: str, fs: list[Finding], room: int) -> list[Finding]:
    """The advisories in `fs` that this session has not been shown for `path`. The first `room`, the ones
    that get printed, are recorded as shown. Unusable state only means an advisory is shown again."""
    advisories = [f for f in fs if f.sev != "block"]
    if not session or not advisories:
        return advisories
    try:
        # a file of its own: sharing Stop's could race its write and lose the retry counts
        sf = state_file(root).with_name("advised.json")
        try:
            st = json.loads(sf.read_text())
        except (OSError, ValueError, RecursionError):
            st = {}
        if not isinstance(st, dict) or st.get("session") != session or not isinstance(st.get("files"), dict):
            st = {"session": session, "files": {}}
        seen = st["files"].get(path)
        seen = {k: n for k, n in seen.items() if isinstance(n, int)} if isinstance(seen, dict) else {}
        met, new = Counter(), []
        for f in advisories:
            due = {}
            for part in f.parts or [f]:  # a joined line is due again when it stands for something new
                # the size warning's line and count move with every edit, so the file alone identifies it
                # and a match of several lines is the same finding after an edit inside it
                first = replace(part, text=part.text.strip().partition("\n")[0])
                key = f.rule if f.rule == "file-too-large" else first.fp()
                met[key] += 1  # a second copy of a line already warned about is a new advisory
                if met[key] > seen.get(key, 0):
                    due[key] = met[key]
            if due:
                new.append(f)
                if len(new) <= room:
                    seen.update(due)
        st["files"][path] = seen
        tmp = sf.with_name(f"advised.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(st))
            os.replace(tmp, sf)
        finally:
            tmp.unlink(missing_ok=True)
    except (OSError, RecursionError):
        return advisories
    return new

def state_file(root: Path) -> Path:
    gd = sh(["git", "rev-parse", "--git-dir"], root).stdout.strip() or ".git"
    d = (root / gd / "slopstop") if not os.path.isabs(gd) else Path(gd) / "slopstop"
    d.mkdir(parents=True, exist_ok=True)
    return d / "stop.json"

def shared_dir(root: Path) -> Path:
    """Where the hit log and the release record live: the git common dir, which every worktree of the
    repository shares and which outlives `git worktree remove`. stop.json stays per worktree."""
    gd = sh(["git", "rev-parse", "--git-common-dir"], root).stdout.strip()
    if not gd:
        return state_file(root).parent
    d = (root / gd / "slopstop") if not os.path.isabs(gd) else Path(gd) / "slopstop"
    d.mkdir(parents=True, exist_ok=True)
    return d

def append_hits(root: Path, recs: list[dict]) -> None:
    """Every worktree appends to the same hits.jsonl: one unbuffered write per line keeps lines whole."""
    fd = os.open(shared_dir(root) / "hits.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        for r in recs:
            os.write(fd, (json.dumps(r) + "\n").encode())
    finally:
        os.close(fd)

def current_branch(root: Path) -> str:
    """The checked-out branch, or "" on a detached HEAD."""
    return sh(["git", "symbolic-ref", "-q", "--short", "HEAD"], root).stdout.strip()

def record_release(root: Path, session: str, fs: list[Finding]) -> None:
    """Stop let the agent go with findings open. Leave that on disk, per branch and commit, so whoever
    takes the work next (a coordinator, `nonslop status`, a merge guard) sees it was not cleared."""
    branch = sh(["git", "rev-parse", "--abbrev-ref", "HEAD"], root).stdout.strip()
    entry = {"ts": round(time.time()), "session": session,
             "sha": sh(["git", "rev-parse", "HEAD"], root).stdout.strip(),
             "findings": [f"{f.file}:{f.line} [{f.rule}] {f.sev}" for f in fs]}
    try:
        path = shared_dir(root) / "released.json"
        # Other worktrees' Stops share this file: the lock keeps their read-modify-writes from dropping
        # each other's branches, and the replace keeps readers that do not lock from seeing half a file.
        with path.with_name("released.json.lock").open("a") as lock:
            if fcntl:
                fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                data = json.loads(path.read_text())
            except (OSError, json.JSONDecodeError):
                data = {}
            data[branch] = entry
            tmp = path.with_name(f"released.{os.getpid()}.tmp")
            try:
                tmp.write_text(json.dumps(data, indent=1))
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
    except OSError:
        pass

def hook_stop(inp: dict) -> int:
    t0 = time.monotonic()
    root = hook_root(inp)
    if not git_root(root) or not opted_in(root):
        return 0
    rc, shown = stop_verdict(inp, root, load_config(root))
    decision = "block" if rc == 2 else "warn" if shown else "pass"
    log_hits(root, inp, "stop", t0, decision,
             [(f.rule, f.sev, "block" if rc == 2 and f.sev == "block" else "warn", f.file) for f in shown])
    return rc

def growth_state(st: dict, fs: list[Finding]) -> tuple[list[Finding], list[Finding]]:
    """The function-growth warnings that have not stopped this session yet, and those that have. The rule
    is a heuristic, so each function stops the agent once and then lets go."""
    growth = [f for f in fs if f.rule == "function-growth" and f.sev != "block"]
    stopped = set(st.get("grown", []))
    return [f for f in growth if f.fp() not in stopped], [f for f in growth if f.fp() in stopped]

def stop_verdict(inp: dict, root: Path, cfg: dict) -> tuple[int, list[Finding]]:
    """Exit code for the Stop hook and the findings it showed (none when it stayed silent)."""
    try:
        fs = run_checks(root, collect_diff(root, "base", resolve_base(root, cfg)), cfg, fast=False)
    except (Exception, SystemExit) as e:
        if isinstance(e, SystemExit) and not isinstance(e.code, str):
            raise
        # Nothing was checked, so this must not read as a pass; as a finding it blocks, and repeats
        # count toward the same release as any finding, so a crash that recurs cannot block forever.
        fs = [Finding("slop-crashed", "slopstop", 1, f"crashed, so this change was not checked: "
                      f"{type(e).__name__}: {e}"[:500], hint="fix the cause or tell the user")]
    sf = state_file(root)
    try:
        st = json.loads(sf.read_text())
    except (OSError, json.JSONDecodeError):
        st = {}
    sid = inp.get("session_id", "")
    if st.get("session") != sid:
        st = {"session": sid, "strikes": 0, "fps": []}
    blocking = [f for f in fs if f.sev == "block"]
    fps = sorted(part.fp() for f in fs for part in f.parts or [f])
    active = bool(inp.get("stop_hook_active"))
    due, stopped = growth_state(st, fs)
    if not blocking and not due:
        # Advisories reach the agent through PostToolUse; blocking Stop on them cost tokens for few edits.
        told = set(st.get("told", []))
        if untold := [f for f in stopped if f.fp() not in told]:
            print(json.dumps({"systemMessage": fmt(untold, cfg, "slopstop: not blocking again, check these:")}))
            st["told"] = sorted(told | {f.fp() for f in untold})
        sf.write_text(json.dumps({**st, "strikes": 0, "fps": []}))
        return 0, [] if active else fs
    # `due` ahead of the advisories, so the cut at max_findings cannot hide what is about to be marked
    printed = blocking + due + [f for f in fs if f not in blocking and f not in due and f not in stopped]
    st["grown"] = sorted({*st.get("grown", []), *(f.fp() for f in printed[:cfg["max_findings"]] if f in due)})
    if not blocking:
        sf.write_text(json.dumps({**st, "strikes": 0, "fps": []}))
        print(fmt(printed, cfg, "slopstop: a function this branch changed became much more complex. This stops "
                                "you once per function: fix it, or if it is right to be that long, say why."),
              file=sys.stderr)
        return 2, fs
    if active and set(fps) <= set(st.get("fps", [])):
        st["strikes"] = st.get("strikes", 0) + 1
    else:
        st["strikes"] = 0
    st["fps"] = fps
    sf.write_text(json.dumps(st))
    if st["strikes"] >= cfg["stop_retries"]:
        record_release(root, sid, fs)
        print(json.dumps({"systemMessage": fmt(fs, cfg, "slopstop: agent could not clear these; review manually:")}))
        return 0, fs
    head = (f"slopstop: {len(blocking)} blocking issue(s) in this branch's own change: every finding is on a "
            "line this branch added or changed, not older code, so it is yours to fix before finishing. "
            "Do not suppress, skip tests or edit lint config. Only if you can show a finding is wrong (quote the "
            "line and say why the rule does not apply to it) say so to the user instead of fixing it.")
    print(fmt(printed, cfg, head), file=sys.stderr)
    return 2, fs

# --------------------------------------------------------------------------- CLI commands

def astgrep_missing_notice(root: Path, diffs: dict[str, FileDiff], cfg: dict) -> str:
    """One line naming what did not run when ast-grep is absent, "" when it is there or has no rule for any
    changed file. Without it a clean result would read as if the empty-handler rules had passed."""
    if have("ast-grep"):
        return ""
    rules: dict[str, list[str]] = {}  # language -> its blocking rule ids
    for path in RULES.glob("*/*.yml"):
        keys = dict(re.findall(r"^(id|language|severity):\s*(\S+)", path.read_text(encoding="utf-8"), re.MULTILINE))
        blocking = rules.setdefault(keys["language"], [])
        if keys["severity"] == "error":
            blocking.append(keys["id"])
    langs = rules.keys() & {lang_of(p) for p, d in diffs.items()
                            if not excluded(p, cfg) and not d.deleted and d.added and (root / p).is_file()}
    if not langs:
        return ""
    ids = sorted(i for lang in langs for i in rules[lang])
    named = f", including the blocking {', '.join(ids)}" if ids else ""
    return (f"slopstop: ast-grep is not installed, so its rules for {', '.join(sorted(langs))} did not run on this "
            f"change{named}. Install it: pip install ast-grep-cli")

def cmd_check(args: list[str]) -> int:
    root = git_root(Path.cwd()) or Path.cwd()
    cfg = load_config(root, args[args.index("--config-ref") + 1] if "--config-ref" in args else None)
    fast = "--fast" in args
    if "--all" in args:
        diffs = collect_diff(root, "all", None)
    elif "--staged" in args:
        diffs = collect_diff(root, "staged", None)
    else:
        base = args[args.index("--base") + 1] if "--base" in args else resolve_base(root, cfg)
        diffs = collect_diff(root, "base", base)
    fs = run_checks(root, diffs, cfg, fast)
    if "--json" in args:
        print(json.dumps([{k: v for k, v in asdict(f).items() if k != "text"} for f in fs], indent=1))
    elif fs:
        cfg = {**cfg, "max_findings": 10**6}
        print(fmt(fs, cfg, f"slopstop: {sum(f.sev == 'block' for f in fs)} blocking, "
                           f"{sum(f.sev == 'warn' for f in fs)} advisory"))
    else:
        print("slopstop: clean")
    if notice := astgrep_missing_notice(root, diffs, cfg):
        print(notice, file=sys.stderr if "--json" in args else sys.stdout)
    return 1 if any(f.sev == "block" for f in fs) else 0

def cmd_doctor(args: list[str]) -> int:
    root = git_root(Path.cwd()) or Path.cwd()
    r = sh(["git", "-c", "core.quotePath=false", "ls-files"], root)
    langs = sorted({l for p in r.stdout.splitlines() if (l := lang_of(p, root))})
    print(f"repo: {root}\nlanguages: {', '.join(langs) or '(none detected)'}")
    need = set(TOOLS_ANY)
    for l in langs:
        need.update(TOOLS_BY_LANG.get(l, []))
    missing = []
    for t in sorted(need):
        ok = any(have(x) for x in t.split("|"))
        print(f"  [{'ok' if ok else '--'}] {t}")
        if not ok:
            missing.append(t)
    if missing:
        print("\n`check` names a missing ast-grep when a changed file needs it; other missing tools are skipped silently.\n"
              f"The install commands are in {KIT / 'install.sh'}\n"
              f"and what each tool checks is in {KIT / 'README.md'}")
    return 0

CLAUDE_MD = """
<!-- slopstop:begin -->
## Code quality gate (slopstop)
Hooks check every edit and block finishing on new slop. Rules:
- No stubs, `todo!()`, `unimplemented!()`, `NotImplementedError`, or TODO comments: finish the work or tell the user what's left.
- Never add suppressions (`#[allow]`, `noqa`, `@Suppress`, `eslint-disable`, `@ts-ignore`, skipped tests). Fix the cause.
- Never weaken tests to make them pass. Never edit lint/CI/hook config.
- Reuse existing helpers; don't duplicate code or add `_v2`/`_new`/`enhanced_` variants. Replace the original.
- Comments describe the code, not the conversation ("as requested", "now uses", "for now", "should work").
- No swallowed errors or silent fallbacks (`Err(_) => 0.0`, `unwrap_or_default()` on a fallible call, `let _ = result;`); propagate or handle explicitly.
- No comment that restates the next line, no doc that repeats the signature; comment the WHY or say nothing.
- No wrapper that only forwards its arguments, no trait with a single impl, no copy of existing code with renamed variables: call, reuse or extract the original.
- Findings are on lines this branch changed: fix them. Only a finding you can show is wrong, with evidence, goes to the user instead.
<!-- slopstop:end -->
"""

SLOP_TOML = """[slop]
# base = "auto"            # auto = merge-base with default branch (or HEAD on it)
# max_findings = 8
# stop_retries = 2
# disable = ["rs-let-underscore-call"]   # rule ids; "ruff:*" style prefixes ok
# warn = []                # force advisory
# block = []               # force blocking
# protected = []           # extra gate files agents may not edit
# exclude = ["assets/**"]     # added to the built-in excludes (target, node_modules, build, ...)
# allow_suppressions = false
# jscpd_min_tokens = 50
"""

def cmd_init(args: list[str]) -> int:
    root = git_root(Path.cwd())
    if not root:
        print("slop init: not a git repo", file=sys.stderr)
        return 1
    me = shutil.which("slop") or str(KIT / "slop.py")
    s = root / ".claude" / "settings.json"
    s.parent.mkdir(exist_ok=True)
    try:
        data = json.loads(s.read_text()) if s.exists() else {}
    except json.JSONDecodeError:
        print(f"slop init: {s} is not valid JSON; fix it first", file=sys.stderr)
        return 1
    hooks = data.setdefault("hooks", {})
    want = {
        "PreToolUse": ("Edit|Write|MultiEdit|NotebookEdit|Bash", f"{me} hook pre", 15),
        "PostToolUse": ("Edit|Write|MultiEdit|NotebookEdit", f"{me} hook post", 60),
        "Stop": (None, f"{me} hook stop", 900),
    }
    for ev, (matcher, cmd, to) in want.items():
        groups = [g for g in hooks.get(ev, []) if not any("hook " in h.get("command", "") and "slop" in h.get("command", "")
                                                          for h in g.get("hooks", []))]
        grp = {"hooks": [{"type": "command", "command": cmd, "timeout": to}]}
        if matcher:
            grp["matcher"] = matcher
        hooks[ev] = groups + [grp]
    s.write_text(json.dumps(data, indent=2) + "\n")
    print(f"wrote hooks -> {s}")
    md = root / "CLAUDE.md"
    cur = md.read_text() if md.exists() else ""
    if "slopstop:begin" not in cur:
        md.write_text(cur.rstrip() + "\n" + CLAUDE_MD)
        print(f"appended rules -> {md}")
    st = root / ".slop.toml"
    if not st.exists():
        st.write_text(SLOP_TOML)
        print(f"wrote {st}")
    if "--git-hook" in args:
        gd = Path(sh(["git", "rev-parse", "--git-path", "hooks"], root).stdout.strip())
        gd = gd if gd.is_absolute() else root / gd
        gd.mkdir(parents=True, exist_ok=True)
        h = gd / "pre-commit"
        h.write_text(f"#!/bin/sh\nexec {me} check --staged\n")
        h.chmod(0o755)
        print(f"wrote {h}")
    print("done. run `slop doctor` to see which linters are installed.")
    return 0

HOOK_EVENTS = {
    "PreToolUse": ("Edit|Write|MultiEdit|NotebookEdit|Bash", "hook pre", 15),
    "PostToolUse": ("Edit|Write|MultiEdit|NotebookEdit", "hook post", 60),
    "Stop": (None, "hook stop", 900),
}

def _is_slop_group(g: dict) -> bool:
    return any("slop" in h.get("command", "") and " hook " in h.get("command", "") for h in g.get("hooks", []))

def cmd_install_global(args: list[str]) -> int:
    """Install this kit user-wide with an upgrade-proof path.

    ~/.local/share/slopstop/versions/<stamp>/   copy of this kit (last 3 kept)
    ~/.local/share/slopstop/current             symlink, flipped atomically on every install
    ~/.local/bin/slop                           symlink -> current/slop.py   (the ONLY path hooks reference)
    <claude config dir>/settings.json           Pre/Post/Stop hooks calling ~/.local/bin/slop

    Hooks only act in repos that contain a `.slop.toml` (or when SLOP_ALL=1), so a global install is inert
    elsewhere. To upgrade: run `install-global` from the new kit; settings.json does not change.
    Flags: --dry-run, --config-dir DIR (default $CLAUDE_CONFIG_DIR or ~/.claude), --uninstall
    """
    dry = "--dry-run" in args
    home = Path.home()
    cdir = Path(args[args.index("--config-dir") + 1]) if "--config-dir" in args else \
        Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    base = home / ".local" / "share" / "slopstop"
    link = home / ".local" / "bin" / "slop"
    settings = cdir / "settings.json"
    try:
        data = json.loads(settings.read_text()) if settings.exists() else {}
    except json.JSONDecodeError:
        print(f"install-global: {settings} is not valid JSON; fix it first", file=sys.stderr)
        return 1
    hooks = data.setdefault("hooks", {})
    if "--uninstall" in args:
        for ev in list(hooks):
            hooks[ev] = [g for g in hooks[ev] if not _is_slop_group(g)]
            if not hooks[ev]:
                del hooks[ev]
        print(f"{'would remove' if dry else 'removed'} slop hooks from {settings}")
        if not dry:
            settings.write_text(json.dumps(data, indent=2) + "\n")
        return 0
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = base / "versions" / stamp
    print(f"kit        {KIT} -> {dest}\ncurrent -> {dest.name}\nlauncher   {link} -> {base / 'current' / 'slop.py'}\nsettings   {settings}")
    for ev, (matcher, sub, to) in HOOK_EVENTS.items():
        print(f"  {ev}: {link} {sub}")
    if dry:
        print("dry run: nothing written")
        return 0
    shutil.copytree(KIT, dest, ignore=shutil.ignore_patterns(".ruff_cache", "__pycache__", ".git"))
    tmp = base / ".current.new"
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    tmp.symlink_to(dest)
    os.replace(tmp, base / "current")  # atomic flip
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(base / "current" / "slop.py")
    (base / "current" / "slop.py").chmod(0o755)
    vers = sorted((base / "versions").iterdir())
    for old in vers[:-3]:
        shutil.rmtree(old, ignore_errors=True)
    cdir.mkdir(parents=True, exist_ok=True)
    for ev, (matcher, sub, to) in HOOK_EVENTS.items():
        groups = [g for g in hooks.get(ev, []) if not _is_slop_group(g)]
        grp = {"hooks": [{"type": "command", "command": f"{link} {sub}", "timeout": to}]}
        if matcher:
            grp["matcher"] = matcher
        hooks[ev] = groups + [grp]
    settings.write_text(json.dumps(data, indent=2) + "\n")
    print("done. Hooks are inert in repos without a .slop.toml; run `slop init` in a repo to opt in.")
    return 0

def cmd_selftest(args: list[str]) -> int:
    import selftest  # noqa: E402  (kit-local module)
    return selftest.main(KIT)

# What an internal bug raises. Listed, not `Exception`, so nothing that means "stop" is swallowed.
INTERNAL_ERRORS = (ArithmeticError, AssertionError, AttributeError, ImportError, LookupError, OSError,
                   RuntimeError, TypeError, ValueError, subprocess.SubprocessError)

def hook_crashed(ev: str, inp: dict, error: BaseException) -> int:
    """An internal error in a hook. Post and Stop only advise or re-check, so they let the agent go on.
    Pre is the one hook that denies, and a guard that could not look must not answer "allowed": in an
    opted-in repository it denies and says why. SLOP_FAIL_OPEN=1 (set by the owner, in the environment
    Claude Code starts with) turns that off if a bug here ever blocks real work. Always logged."""
    print(f"slopstop internal error ({ev}): {type(error).__name__}: {error}", file=sys.stderr)
    try:
        root = hook_root(inp if isinstance(inp, dict) else {})
        wired = opted_in(root)
        if wired:
            append_hits(root, [{"ts": round(time.time(), 3), "event": ev, "branch": current_branch(root),
                                "rule": None, "decision": "crash", "error": f"{type(error).__name__}: {error}"[:300]}])
    except INTERNAL_ERRORS as second:  # not even the repository could be read: nothing to protect or log to
        print(f"slopstop internal error while reporting: {type(second).__name__}: {second}", file=sys.stderr)
        return 0
    if ev == "pre" and wired and os.environ.get("SLOP_FAIL_OPEN") != "1":
        deny(f"internal error, so this call was not checked ({type(error).__name__}: {error}). "
             "Do not retry it in another form; report it to the user.")
    return 0

def main(argv: list[str]) -> int:
    sys.path.insert(0, str(KIT))
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "hook":
        inp = read_hook_input()
        ev = rest[0] if rest else ""
        if not isinstance(inp, dict):
            inp = {"_malformed": True}
        try:
            return {"pre": hook_pre, "post": hook_post, "stop": hook_stop}[ev](inp)
        except KeyError:
            print(f"slop hook: unknown event {ev}", file=sys.stderr)
            return 1
        except INTERNAL_ERRORS as e:
            return hook_crashed(ev, inp, e)
    return {"check": cmd_check, "doctor": cmd_doctor, "init": cmd_init, "install-global": cmd_install_global, "selftest": cmd_selftest}.get(
        cmd, lambda a: (print(__doc__), 1)[1])(rest)

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
