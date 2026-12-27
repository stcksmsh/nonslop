"""Comparing command line programs from the outside. Run: python3 tests/test_simplify_programs.py"""
import contextlib
import importlib
import io
import json
import os
import subprocess
import sys
import types
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "tools" / "simplify"))
simplify_cli = importlib.import_module("simplify_cli")

passed = failed = 0
OLD = '''import argparse
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("file", nargs="?")
    parser.add_argument("--top", type=int, default=3)
    parser.add_argument("--ignore-case", action="store_true")
    options = parser.parse_args()
    text = open(options.file).read() if options.file else sys.stdin.read()
    if options.ignore_case:
        text = text.lower()
    counts = {}
    for word in text.split():
        if word in counts:
            counts[word] = counts[word] + 1
        else:
            counts[word] = 1
    rows = sorted(counts.items(), key=lambda row: (-row[1], row[0]))
    for word, number in rows[:options.top]:
        print(number, word)
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main())
'''
GOOD = OLD.replace("import argparse\n", "import argparse\nimport collections\n").replace("""    counts = {}
    for word in text.split():
        if word in counts:
            counts[word] = counts[word] + 1
        else:
            counts[word] = 1
""", "    counts = collections.Counter(text.split())\n")
TIES = GOOD.replace("(-row[1], row[0])", "-row[1]")
SLOW = GOOD.replace("collections.Counter(text.split())", "{word: text.split().count(word) for word in text.split()}")
SHELL_OLD = '''if [ "$1" = "-n" ]; then
  shift
  number=yes
fi
if [ ! -f "$1" ]; then
  echo "no file: $1" >&2
  exit 3
fi
if [ "$number" = yes ]; then
  grep -c "" "$1"
else
  cat "$1"
fi
'''
SHELL_BAD = SHELL_OLD.replace("exit 3", "exit 2")
NOISY = "import os\nprint(os.getpid())\n"


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    passed, failed = passed + bool(condition), failed + (not condition)
    print(f"{'ok  ' if condition else 'FAIL'} {name}{'' if condition else f': {detail}'}")


def held_in(cmd: list[str], workdir: Path, *, timeout: float = 300, env: dict[str, str] | None = None,
            **_: object) -> types.SimpleNamespace:
    """Stands in for the sandbox piece, whose agreed interface this follows."""
    done = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True, timeout=timeout, check=False,
                          env={"PATH": os.environ["PATH"], **(env or {})})
    return types.SimpleNamespace(code=done.returncode, out=done.stdout, err=done.stderr, seconds=1.0, timed_out=False,
                                 backend="fake")


def tool(folder: Path, *argv: str, sandbox: tuple[str, ...] = ("--no-sandbox",)) -> tuple[int, dict, str]:
    before, out, err = Path.cwd(), io.StringIO(), io.StringIO()
    os.chdir(folder)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = simplify_cli.cmd_simplify(["--check-only", *argv, *sandbox, "--json"])
    finally:
        os.chdir(before)
    return code, json.loads(out.getvalue())["results"][0] if out.getvalue() else {}, err.getvalue()


def body(work: Path) -> None:
    for name, text in {"old.py": OLD, "good.py": GOOD, "ties.py": TIES, "slow.py": SLOW, "old.sh": SHELL_OLD,
                       "bad.sh": SHELL_BAD, "same.sh": SHELL_OLD.replace("shift\n", "shift 1\n"), "noisy.py": NOISY,
                       "noisy2.py": NOISY.replace("import os\n", "import os\n\n")}.items():
        (work / name).write_text(text, encoding="utf-8")
    python = "python3 {program}"
    code, result, err = tool(work, "old.py", "good.py", "--run", python, "--seconds", "40", "--min-caught", "0.6")
    check("a correct rewrite passes, and planted faults were counted", (code, result.get("verdict")) == (
        0, "no difference found") and result["strength"]["planted"] >= 15, [code, result, err])
    code, result, err = tool(work, "old.py", "ties.py", "--run", python, "--seconds", "20")
    check("another order of ties is found from outside", (code, result.get("verdict")) == (1, "different"), [result, err])
    script = result["differences"][0]["script"] if result.get("differences") else ""
    (work / "repro.sh").write_text(script, encoding="utf-8")
    answers = [subprocess.run(["sh", "repro.sh", str(work / name)], cwd=work, capture_output=True, check=False).stdout
               for name in ("old.py", "ties.py")]
    check("its script shows the difference by itself", answers[0] != answers[1], [script, answers])
    code, result, err = tool(work, "old.py", "ties.py", "--seconds", "10")
    check("the same mistake is found from inside, through arguments and standard input", (code, result.get("verdict"))
          == (1, "different") and "stdin" in result["differences"][0]["input"], [result, err])
    code, result, err = tool(work, "old.py", "good.py", "--seconds", "12")
    check("the correct rewrite raises no alarm from inside", (code, result.get("verdict")) == (0, "no difference found"),
          [result, err])
    code, result, err = tool(work, "old.py", "slow.py", "--run", python, "--seconds", "20")
    check("work that grows with the square of the input is found", (code, result.get("verdict")) == (
        1, "slower"), [code, result.get("verdict"), result.get("reason"), result.get("speed")])
    code, result, err = tool(work, "old.sh", "bad.sh", "--run", "sh {program}", "--seconds", "8")
    check("another exit code of a shell script is found", (code, result.get("verdict")) == (1, "different")
          and result["differences"][0]["what"] == "exit code", [result, err])
    code, result, err = tool(work, "old.sh", "same.sh", "--run", "sh {program}", "--seconds", "8")
    check("a shell script is not given faults outside a sandbox, so it is refused", (code, result.get("verdict"))
          == (1, "refused") and "sandbox" in result["reason"], [result, err])
    fake = types.ModuleType("sandbox")
    vars(fake).update(run=held_in, SandboxUnavailable=OSError)
    sys.modules["sandbox"] = fake
    try:
        code, result, err = tool(work, "old.sh", "same.sh", "--run", "sh {program}", "--seconds", "15", sandbox=())
    finally:
        del sys.modules["sandbox"]
    check("in another language faults are planted too, and those that break the whole program do not count",
          (code, result.get("verdict")) == (0, "no difference found") and 5 <= result["strength"]["planted"] < 25,
          [result, err])
    code, result, err = tool(work, "noisy.py", "noisy2.py", "--run", python, "--seconds", "8")
    check("a program that answers differently each time is refused", (code, result.get("verdict")) == (1, "refused"),
          [result, err])
    code, result, err = tool(work, "old.py", "good.py", "--run", "python3 old.py")
    check("--run without {program} is a usage error", code == 2 and "{program}" in err, err)


if __name__ == "__main__":
    sys.exit(run("simplify-programs", body, lambda: (passed, failed)))
