"""The slop selftest verdict must not change when undeclared optional tools are installed.
Run: python3 tests/test_selftest_hermetic.py"""
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, run

BIN = PLUGIN / "cli" / "nonslop"
passed = failed = 0

FAKE_PYRIGHT = """#!/bin/sh
printf '{"generalDiagnostics":['
sep=""
for f in "$@"; do
  case "$f" in -*) continue;; esac
  printf '%s{"file":"%s","severity":"error","message":"fake","rule":"reportMissingImports","range":{"start":{"line":0,"character":0},"end":{"line":0,"character":1}}}' "$sep" "$f"
  sep=","
done
printf ']}'
exit 1
"""

FAKE_CARGO = """#!/bin/sh
for f in src/filter.rs src/advisory.rs; do
  echo '{"reason":"compiler-message","message":{"level":"error","message":"fake","code":{"code":"clippy::fake"},"spans":[{"file_name":"'$f'","line_start":2,"is_primary":true}]}}'
done
exit 0
"""


def check(name: str, condition: bool, detail: str = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{detail}")


def selftest(path: str) -> tuple[int, str]:
    r = subprocess.run([sys.executable, str(BIN), "slop", "selftest"], capture_output=True, text=True,
                       check=False, env={**os.environ, "PATH": path})
    counts = re.findall(r"\d+ passed, \d+ failed, \d+ skipped", r.stdout)
    return r.returncode, counts[-1] if counts else r.stdout[-400:]


def fake(bindir: Path, name: str, body: str) -> None:
    exe = bindir / name
    exe.write_text(body, encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)


def body(work: Path) -> None:
    base_rc, base = selftest(os.environ["PATH"])
    check("selftest passes without fake tools", base_rc == 0, base)
    for label, tools in (("pyright", {"pyright": FAKE_PYRIGHT, "basedpyright": FAKE_PYRIGHT}),
                         ("clippy", {"cargo": FAKE_CARGO})):
        bindir = work / label
        bindir.mkdir()
        for name, script in tools.items():
            fake(bindir, name, script)
        rc, got = selftest(f"{bindir}{os.pathsep}{os.environ['PATH']}")
        check(f"fake {label} on PATH leaves the selftest verdict unchanged", rc == 0 and got == base,
              f"without: {base}\nwith: {got}")


sys.exit(run("selftest-hermetic-", body, lambda: (passed, failed)))
