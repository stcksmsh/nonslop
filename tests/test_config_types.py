"""A wrong-typed key in a table session_start.py and done_check.py read is a ConfigError naming the key,
not an AttributeError, and done-check blocks (exit 2) on it instead of failing open with exit 1.
Run: python3 tests/test_config_types.py
"""
import importlib
import json
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
nonslop_config = importlib.import_module("nonslop_config")

# (toml, text the error names)
WRONG = [
    ("commands = 3", "[commands] must be a table"),
    ("merge = 3", "[merge] must be a table"),
    ("env = 3", "[env] must be a table"),
    ("done = 3", "[done] must be a table"),
    ("rules = 3", "[rules] must be a table"),
    ("state = 3", "[state] must be a table"),
    ("[env]\nscratch = 5", "[env].scratch must be a path string"),
    ("[env]\naudio_sink = 5", "[env].audio_sink must be a string"),
    ("[done]\nbranch_prefix = 5", "[done].branch_prefix must be a string"),
    ("[done]\nmin_free_gb = 'lots'", "[done].min_free_gb must be a number"),
    ("[done]\nrequire = 'pushed'", "[done].require must be a list of check names"),
    ("[done]\nauto_clean = 'yes'", "[done].auto_clean must be true or false"),
    ("[done]\nplain = 'no'", "[done].plain must be true or false"),
    ("[done]\nstop_retries = 'two'", "[done].stop_retries must be a whole number"),
    ("[rules]\nnotes = 'one note'", "[rules].notes must be a list of strings"),
    ("[state]\nfile = 5", "[state].file must be a path string"),
]
FINE = "[commands]\n[merge]\n[env]\n[done]\n[rules]\n[state]\n"
results: list[bool] = []


def check(name: str, condition: bool, detail: object = "") -> None:
    results.append(condition)
    print(f"ok   {name}" if condition else f"FAIL {name} {str(detail)[:400]}")


def project(work: Path, name: str, toml: str) -> Path:
    directory = work / name
    directory.mkdir()
    (directory / ".nonslop.toml").write_text(toml, encoding="utf-8")
    return directory


def shell_operators() -> None:
    gates = importlib.import_module("gates")

    def error(command: str, table: str = "done", key: str = "run") -> str:
        return gates.config_error({"commands": {"t": command}, table: {key: ["t"]}}) or ""

    for command, operator in (("a && b", "&&"), ("a || b", "||"), ("a | tee out", "|"), ("a; b", ";"),
                              ("a > out", ">"), ("a < in", "<"), ("a & b", "&"), ("a 2>&1", ">"),
                              ("a 'x' | b 'y'", "|"), ('a "\\"" && b', "&&")):
        check(f"an unquoted operator is refused: {command!r}", f"holds `{operator}`" in error(command), error(command))
    for command in ('pytest -k "a|b"', "bash -c 'a && b'", "grep a\\|b", 'a "\\" ; "', "a --x='<y>'"):
        check(f"a quoted or escaped operator is legal: {command!r}", not error(command), error(command))
    for command in ("pytest\nruff check", "a 'x'\nb"):
        check(f"an unquoted newline is refused: {command!r}", "holds a newline" in error(command), error(command))
    for command in ("\npytest\n", "pytest \\\n -q", "bash -c 'a\nb'"):
        check(f"a newline that separates nothing is legal: {command!r}", not error(command), error(command))
    check("shell syntax in [verify].setup is refused", "holds `;`" in error("a; b", "verify", "setup"))
    check("shell syntax in a command nothing runs is no error",
          gates.config_error({"commands": {"t": "a && b"}}) is None)


def run_tests(work: Path) -> None:
    shell_operators()
    for n, (toml, message) in enumerate(WRONG):
        directory = project(work, f"w{n}", toml + "\n")
        try:
            nonslop_config.load_checked_config(directory)
            raised = ""
        except nonslop_config.ConfigError as error:
            raised = str(error)
        check(f"H13: load_checked_config raises ConfigError for {toml!r}", message in raised, raised)
        payload = {"cwd": str(directory), "session_id": f"s{n}", "hook_event_name": "Stop", "stop_hook_active": False,
                   "last_assistant_message": "DONE 1 abc"}
        result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "done_check.py")], input=json.dumps(payload),
                                capture_output=True, text=True, check=False)
        check(f"H13: done-check blocks with exit 2 for {toml!r}",
              result.returncode == 2 and message in result.stderr and "Traceback" not in result.stderr,
              (result.returncode, result.stderr[-300:]))
    directory = project(work, "fine", FINE)
    check("H13: empty tables are accepted", nonslop_config.load_checked_config(directory) is not None)
    directory = project(work, "typed", "[done]\nmin_free_gb = 1.5\nstop_retries = 2\nauto_clean = true\n"
                                       "require = ['pushed']\n[env]\nscratch = 'x'\n[rules]\nnotes = ['a']\n")
    check("H13: right-typed keys are accepted", nonslop_config.load_checked_config(directory) is not None)
    check("R29: self_fix is on by default", nonslop_config.self_fix({}) is True
          and nonslop_config.self_fix({"rules": {"notes": []}}) is True)
    check("R29: self_fix = false turns it off", nonslop_config.self_fix({"rules": {"self_fix": False}}) is False)
    try:
        nonslop_config.self_fix({"rules": {"self_fix": "no"}})
        raised = ""
    except nonslop_config.ConfigError as error:
        raised = str(error)
    check("R29: a self_fix that is not a boolean is a ConfigError naming the key",
          "[rules].self_fix must be true or false" in raised, raised)
    check("R1: ci_polling is on by default", nonslop_config.ci_polling({}) is True
          and nonslop_config.ci_polling({"rules": {"notes": []}}) is True)
    check("R1: ci_polling = false turns it off", nonslop_config.ci_polling({"rules": {"ci_polling": False}}) is False)
    try:
        nonslop_config.ci_polling({"rules": {"ci_polling": "no"}})
        raised = ""
    except nonslop_config.ConfigError as error:
        raised = str(error)
    check("R1: a ci_polling that is not a boolean is a ConfigError naming the key",
          "[rules].ci_polling must be true or false" in raised, raised)


if __name__ == "__main__":
    sys.exit(run("test-config-types-", run_tests, lambda: (results.count(True), results.count(False))))
