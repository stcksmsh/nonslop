"""SessionStart always gets the rules into the context: capped, before any git call, with an unwritable
scratch dir, a hanging git or odd input, and without touching a parent session's files from a subagent.

Builds a throwaway wired repository and feeds the hook the JSON Claude Code would send. No network.
Run: python3 tests/test_session_start.py
"""
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

from harness import PLUGIN, run

SCRIPT = PLUGIN / "scripts" / "session_start.py"
CORE = (PLUGIN / "rules" / "core.md").read_text(encoding="utf-8")
CONFIG = '[state]\nfile = "docs/STATE.md"\n\n[env]\nscratch = ".claude/tmp"\n'
MAX_BYTES = 8000  # session_start.MAX_BYTES
HOOK_TIMEOUT_S = 10  # hooks.json gives SessionStart and the --late hooks ten seconds
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:400]}")


def hook(payload: object, *args: str, env: dict | None = None, cwd: Path | None = None) -> subprocess.CompletedProcess:
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run([sys.executable, str(SCRIPT), *args], input=stdin, capture_output=True, text=True,
                          check=False, env=env, cwd=cwd, timeout=30)


def make_repo(work: Path, name: str, state: str) -> Path:
    repo = work / name
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "STATE.md").write_text(state, encoding="utf-8")
    return repo


def has_rules(out: str) -> bool:
    return out.startswith("# nonslop\n" + CORE)


def test_cap(work: Path) -> None:
    lines = [f"- line {n}: " + "a decision with its reason, kept for the next session to read " * 2
             for n in range(80)]
    repo = make_repo(work, "capped", "# State\n" + "\n".join(lines) + "\n")
    for source in ("startup", "clear"):
        result = hook({"cwd": str(repo), "session_id": "c1", "source": source})
        out = result.stdout
        check(f"H1 {source}: exits 0", result.returncode == 0, result.stderr)
        check(f"H1 {source}: core rules printed", has_rules(out), out[:200])
        check(f"H1 {source}: output within {MAX_BYTES} bytes", len(out.encode()) <= MAX_BYTES, len(out.encode()))
        last = out.rstrip("\n").splitlines()[-1]
        check(f"H1 {source}: ends saying the state was cut and where to read it",
              "nonslop status" in last and "docs/STATE.md" in last, last)
        kept = [line for line in out.splitlines() if line.startswith("- line ")]
        check(f"H1 {source}: cut at a line boundary", bool(kept) and kept[-1] in lines, kept[-1:])
    small = make_repo(work, "small", "# State\n## Next\nShip it.\n")
    out = hook({"cwd": str(small), "session_id": "c2", "source": "startup"}).stdout
    check("H1: a state under the cap is printed whole", "## Next\nShip it.\n" in out and "state cut" not in out,
          out[-300:])
    out = hook({}, "--print", cwd=repo).stdout
    check("H1: `nonslop rules` still prints the first 80 state lines", lines[-2] in out and "state cut" not in out,
          out[-300:])


def test_unwritable_scratch(work: Path) -> None:
    repo = make_repo(work, "readonly", "# State\n## Next\nShip it.\n")
    scratch = repo / ".claude" / "tmp"
    scratch.mkdir(parents=True)
    scratch.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        if os.access(scratch, os.W_OK):  # root ignores the mode: nothing to test here
            check("H5: skipped, scratch stays writable for this user", True)
            return
        for source in ("startup", "compact", "clear"):
            result = hook({"cwd": str(repo), "session_id": "r1", "source": source})
            check(f"H5 {source}: exits 0 without a traceback", result.returncode == 0 and not result.stderr,
                  result.stderr[-400:])
            check(f"H5 {source}: rules printed", has_rules(result.stdout), result.stdout[:200])
        result = hook({"cwd": str(repo), "session_id": "r1", "hook_event_name": "PostToolUse"}, "--late")
        check("H5 --late: exits 0 without a traceback", result.returncode == 0 and not result.stderr,
              result.stderr[-400:])
    finally:
        scratch.chmod(stat.S_IRWXU)


def test_hanging_git(work: Path) -> None:
    repo = make_repo(work, "slowgit", "# State\n## Next\nShip it.\n")
    fake = work / "fakebin"
    fake.mkdir()
    (fake / "git").write_text("#!/bin/sh\nexec sleep 20\n", encoding="utf-8")
    (fake / "git").chmod(stat.S_IRWXU)
    env = {**os.environ, "PATH": f"{fake}{os.pathsep}{os.environ.get('PATH', '')}"}
    payload = json.dumps({"cwd": str(repo), "session_id": "g1", "source": "startup"})

    # Killed while git hangs: what reached stdout by then is what the session gets.
    proc = subprocess.Popen([sys.executable, str(SCRIPT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, env=env)
    proc.stdin.write(payload)
    proc.stdin.close()
    time.sleep(2)
    proc.kill()
    early = proc.stdout.read()
    proc.wait()
    check("H6: rules printed before the first git call", has_rules(early), early[:200])

    began = time.monotonic()
    try:
        result = hook(payload, env=env)
        elapsed = time.monotonic() - began
        check("H6: exits 0 with the rules", result.returncode == 0 and has_rules(result.stdout), result.stderr[-400:])
    except subprocess.TimeoutExpired:
        elapsed = time.monotonic() - began
    check(f"H6: finishes within the {HOOK_TIMEOUT_S} s hook timeout", elapsed < HOOK_TIMEOUT_S, f"{elapsed:.1f} s")

    late = {"cwd": str(repo), "session_id": "g2", "hook_event_name": "PostToolUse"}
    began = time.monotonic()
    first = hook(late, "--late", env=env)
    elapsed = time.monotonic() - began
    check(f"H6 --late: finishes within the {HOOK_TIMEOUT_S} s hook timeout", elapsed < HOOK_TIMEOUT_S,
          f"{elapsed:.1f} s")
    context = json.loads(first.stdout)["hookSpecificOutput"]["additionalContext"] if first.stdout else ""
    check("H6 --late: rules printed", has_rules(context), first.stderr[-400:])
    check("H6 --late: once per session", hook(late, "--late", env=env).stdout == "")


def test_subagent_compaction(work: Path) -> None:
    repo = make_repo(work, "subagent", "# State\n## Next\nShip it.\n")
    sessions = repo / ".claude" / "tmp" / "nonslop" / "sessions"
    sessions.mkdir(parents=True)
    markers = [sessions / f"p1{suffix}" for suffix in (".context", ".late", ".sent")]
    for marker in markers:
        marker.write_text("1", encoding="utf-8")
    result = hook({"cwd": str(repo), "session_id": "p1", "source": "compact", "agent_id": "a1"})
    check("H7: exits 0 with the rules", result.returncode == 0 and has_rules(result.stdout), result.stderr[-400:])
    missing = [marker.name for marker in markers if not marker.exists()]
    check("H7: the parent's markers survive a subagent's compaction", not missing, missing)
    check("H7: no coordinator state printed into the subagent", "## Current state" not in result.stdout,
          result.stdout[-300:])
    hook({"cwd": str(repo), "session_id": "p1", "source": "compact"})
    gone = [marker.name for marker in markers if not marker.exists()]
    check("H7: the session's own compaction still clears them", len(gone) == len(markers), gone)


def test_odd_input(work: Path) -> None:
    repo = make_repo(work, "odd", "# State\n")
    for raw in ("[]", '"x"', "3"):
        for args in ((), ("--late",), ("--subagent",)):
            result = hook(raw, *args, cwd=repo)
            check(f"H10: {raw} on stdin {' '.join(args) or 'SessionStart'}: exits 0",
                  result.returncode == 0 and "AttributeError" not in result.stderr, result.stderr[-400:])


def run_tests(work: Path) -> None:
    test_cap(work)
    test_unwritable_scratch(work)
    test_hanging_git(work)
    test_subagent_compaction(work)
    test_odd_input(work)


def main() -> int:
    return run("test-session-start-", run_tests, lambda: (passed, failed))


if __name__ == "__main__":
    sys.exit(main())
