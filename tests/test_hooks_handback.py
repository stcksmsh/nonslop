"""Run test_hooks.test_handback as its own file so run_all.py can run it in parallel, with the rule R29
cases: a BLOCKED hand-back says what the builder tried and what it needs, and hands the owner a command.

The test_handback cases live in test_hooks.py; this file gives them their own process.
"""
import json
import subprocess
import sys
from pathlib import Path

import test_hooks as t
from harness import PLUGIN, run
from test_hooks import CONFIG, check, test_handback


def test_self_fix(work: Path) -> None:
    """done-check refuses a BLOCKED SubagentHandback without `tried:`, `needs:` and, for an owner action, `run:`."""
    project = work / "self-fix"
    project.mkdir()
    config = project / ".nonslop.toml"
    config.write_text(CONFIG, encoding="utf-8")

    def handback(message: str, n: int) -> tuple[int, str]:
        # Each call is its own agent, so earlier denials do not release a later one.
        payload = {"session_id": "sf", "cwd": str(project), "hook_event_name": "PreToolUse",
                   "tool_name": "SubagentHandback", "tool_input": {"message": message},
                   "tool_use_id": f"toolu_sf{n}", "agent_id": f"sf{n}", "agent_type": "nonslop:builder"}
        result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "done_check.py")],
                                input=json.dumps(payload), capture_output=True, text=True, check=False)
        return result.returncode, result.stderr

    full = "BLOCKED claude/x abc\n  tried: raised BASH_MAX_TIMEOUT_MS, retried twice\n  needs: decision\n"
    code, err = handback("BLOCKED\nopen: which format?", 1)
    check("R29: a bare BLOCKED hand-back is refused naming `tried:` and `needs:`",
          code == 2 and "`tried:`" in err and "`needs:`" in err and "not delivered" in err, (code, err))
    code, err = handback("BLOCKED\nneeds: decision\nopen: which format?", 2)
    check("R29: a BLOCKED hand-back without `tried:` is refused naming it",
          code == 2 and "`tried:`" in err and "`needs:` exactly" not in err, (code, err))
    code, err = handback("BLOCKED\ntried: reran the gate with a longer timeout\nopen: which format?", 3)
    check("R29: a BLOCKED hand-back without `needs:` is refused listing the allowed values",
          code == 2 and "`needs:` exactly one of decision, secret, spend, public, irreversible, physical, scope" in err
          and "`tried:` a line" not in err, (code, err))
    code, err = handback(full, 4)
    check("R29: an indented BLOCKED hand-back with `tried:` and `needs: decision` passes", code == 0, (code, err))
    code, err = handback(full.replace("decision", "scope"), 5)
    check("R29: `needs: scope` passes without `run:`", code == 0, (code, err))
    code, err = handback(full + "run: nonslop status\n", 6)
    check("R29: `run:` with `needs: decision` is allowed", code == 0, (code, err))
    code, err = handback("BLOCKED\nTRIED:\n- raised the timeout\nNeeds: Decision\n", 7)
    check("R29: field names match case-insensitively and `tried:` may be a list below", code == 0, (code, err))
    n = 10
    for need in ("secret", "spend", "public", "irreversible", "physical"):
        bare = full.replace("decision", need)
        code, err = handback(bare, n)
        check(f"R29: `needs: {need}` without `run:` is refused naming `run:`",
              code == 2 and "`run:`" in err and f"needs: {need}" in err, (code, err))
        code, err = handback(bare + "  run: gh secret set TOKEN --body \"$TOKEN\"\n", n + 1)
        check(f"R29: `needs: {need}` with a `run:` line passes", code == 0, (code, err))
        code, err = handback(bare + "run:\n```\n./setup.sh --login\n```\n", n + 2)
        check(f"R29: `needs: {need}` with a fenced `run:` block passes", code == 0, (code, err))
        n += 3
    for given in ("secret, spend", "later", ""):
        code, err = handback(full.replace("decision", given), n)
        check(f"R29: `needs: {given}` is refused listing the allowed values",
              code == 2 and "exactly one of decision, secret" in err, (code, err))
        n += 1
    code, err = handback(full + "needs: secret\n", n)
    check("R29: two `needs:` lines are refused", code == 2 and "exactly one of" in err, (code, err))
    code, err = handback("DONE 1 abc", n + 1)
    check("R29: a DONE report is not held to the BLOCKED fields", "`tried:`" not in err and "`needs:`" not in err,
          (code, err))

    config.write_text(CONFIG + "\n[rules]\nself_fix = false\n", encoding="utf-8")
    code, err = handback("BLOCKED\nopen: which format?", n + 2)
    check("R29: with `[rules] self_fix = false` a bare BLOCKED hand-back passes", code == 0, (code, err))
    config.write_text(CONFIG + "\n[rules]\nself_fix = 'no'\n", encoding="utf-8")
    code, err = handback("BLOCKED\nopen: which format?", n + 3)
    check("R29: a mistyped self_fix keeps the rule on", code == 2 and "`tried:`" in err, (code, err))


def run_tests(work: Path):
    test_handback(work)
    test_self_fix(work)


def main():
    return run("test-hooks-handback-", run_tests, lambda: (t.passed, t.failed))


if __name__ == "__main__":
    sys.exit(main())
