"""The gates with and without `[queue]`: without it nothing is different, with it unknown means run, and no gate is
ever given the signing key. Run: python3 tests/test_queue_gates.py
"""
import json
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, run
from queuelab import CLEAN, KEY, KEY_NAME, check, commit, git, make_repo, totals, write

PY = sys.executable
# Runs the gates as `slice verify` and the hooks do, then tells what was loaded.
GATES = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import gates, nonslop_config
config, root = nonslop_config.load_config(Path.cwd())
failures = gates.run_gates(config, root, Path(sys.argv[2]), setup=config.get("verify", {}).get("setup"))
print(json.dumps({"failures": failures, "loaded": sorted({"passes", "testpick", "depwatch"} & set(sys.modules))}))
"""
SEEN = "import os; open('.claude/seen', 'a').write(','.join(sorted(n for n in os.environ if 'PASS' in n)) + '|')"
TOML = f"""
[commands]
tests = '''{PY} -c "{SEEN}; print('whole gate ran')"'''
prepare = '''{PY} -c "{SEEN}"'''
[done]
run = ["tests"]
[verify]
setup = ["prepare"]
"""
# The project's own test command: starts every test file it finds, also those that [queue].tests does not name
ALL = """import glob, os, subprocess, sys, time
open(f'.claude/ran/{time.time_ns()}', 'x').write('whole ')
open(f'.claude/keys/{time.time_ns()}', 'x').write(os.environ.get('NONSLOP_PASS_KEY', '-'))
for one in sorted(glob.glob('t/*.py')):
    if subprocess.run([sys.executable, one]).returncode:
        sys.exit(f'{one} failed')
"""
WHOLE = f"""
[commands]
tests = "{PY} all.py"
[done]
run = ["tests"]
"""
QUEUE = f"""
[queue]
tests = ["t/test_*.py"]
run = "{PY} {{test}}"
"""
# Each run leaves a new file: a test that adds to an old one uses a file that changes, and is never left out.
RAN = "import os, time\nopen(f'.claude/ran/{time.time_ns()}', 'x').write('%s ')\n"
ONE = RAN % "one" + "open(f'.claude/keys/{time.time_ns()}', 'x').write(os.environ.get('NONSLOP_PASS_KEY', '-'))\n" \
                    "print(open('a.txt').read())\n"
TWO = RAN % "two" + "print(open('b.txt').read())\n"


class Project:
    def __init__(self, folder: Path, toml: str) -> None:
        self.repo = make_repo(folder, {".nonslop.toml": toml, "a.txt": "a", "b.txt": "b", "t/test_one.py": ONE,
                                       "t/test_two.py": TWO, "all.py": ALL})
        self.logs = self.repo / ".claude" / "logs"
        for made in (self.logs, self.repo / ".claude" / "ran", self.repo / ".claude" / "keys"):
            made.mkdir(parents=True)

    def gates(self, key: str | None = KEY) -> dict:
        env = {**CLEAN, "CI": "1", **({} if key is None else {KEY_NAME: key})}
        done = subprocess.run([PY, "-c", GATES, str(PLUGIN / "scripts"), str(self.logs)], cwd=self.repo, env=env,
                              capture_output=True, text=True, check=False)
        lines = done.stdout.splitlines()
        assert len(lines) == 1, ("a hook that runs the gates answers on stdout, so nothing else may print there",
                                 done.stdout, done.stderr)
        return {**json.loads(lines[0]), "err": done.stderr}

    def told(self, name: str) -> str:
        """What the tests wrote to a file since the last look."""
        path, text = self.repo / ".claude" / name, ""
        for one in sorted(path.iterdir()) if path.is_dir() else [path] if path.exists() else []:
            text += one.read_text(encoding="utf-8")
            one.unlink()
        return text


def as_today(work: Path) -> None:
    for name, table in (("none", ""), ("empty", "[queue]\n"), ("described only", QUEUE), ("off", QUEUE + 'select = "off"\n')):
        project = Project(work / name.replace(" ", "-"), TOML + table)
        for key in (KEY, None):
            found = project.gates(key)
            check(f"[queue] {name}: the gate passes and nothing of the queue is loaded or said",
                  found == {"failures": [], "loaded": [], "err": ""}, found)
            check(f"[queue] {name}: neither setup nor gate sees the key", set(project.told("seen").split("|")) == {""})
            check(f"[queue] {name}: no test file was run by itself", project.told("ran") == "")
        log = (project.logs / "gate-tests.log").read_text(encoding="utf-8")
        check(f"[queue] {name}: the gate's own log is there", "whole gate ran" in log, log)
        check(f"[queue] {name}: the gate's pass is remembered for the commit as before",
              (project.logs / "gate-passes.json").exists())
        project.gates()
        check(f"[queue] {name}: and used, so that only setup runs again", project.told("seen") == "|")
        check(f"[queue] {name}: nothing is stored for the queue", not list(project.repo.glob(".claude/**/queue")))

    project = Project(work / "failing", TOML.replace("print('whole gate ran')", "raise SystemExit(3)"))
    found = project.gates()
    check("no [queue]: a failing gate fails as before", len(found["failures"]) == 1
          and found["failures"][0].startswith("gate 'tests' failed (exit 3)"), found)


def chosen(work: Path) -> None:
    trusting = WHOLE + QUEUE + 'trust = ["all.py"]\n'
    project = Project(work / "only", trusting + 'select = "only"\n')
    both = "whole one two"

    def ran() -> str:
        return " ".join(sorted(project.told("ran").split(), key=lambda name: (name != "whole", name)))

    found = project.gates()
    check("only: the first time nothing is known, so the project's own command runs", ran() == both
          and found["failures"] == [], found)
    check("only: nothing that the gate starts sees the key", set(project.told("keys")) == {"-"})
    found = project.gates()
    check("only: then every test file is run by itself once", ran() == "one two" and found["failures"] == [], found)
    found = project.gates()
    check("only: the same code again runs nothing", ran() == "" and found["failures"] == [], found)
    check("only: what was skipped is told, with the reason", found["err"].count("  skipped t/test_") == 2, found["err"])
    commit(project.repo, {"a.txt": "changed"})
    found = project.gates()
    check("only: a change runs the test that reads it, and no other", ran() == "one", found)
    commit(project.repo, {"t/test_new.py": RAN % "new"})
    project.gates()
    check("only: a new test file that the pattern names runs", ran() == "new")
    commit(project.repo, {"t/second_test.py": RAN % "second"})
    found = project.gates()
    check("only: with a new test file that the pattern does not name, the project's own command runs",
          ran() == "whole new one second two" and "t/second_test.py is new" in found["err"], found)
    found = project.gates()
    check("only: and goes on running, because only it uses that file", ran() == "whole new one second two"
          and "it uses t/second_test.py, which none of the test files uses" in found["err"], found)
    commit(project.repo, {"t/second_test.py": "raise SystemExit('second is broken')\n"})
    found = project.gates()
    check("only: so a failure in it fails the gate", len(found["failures"]) == 1 and "second is broken" in found["failures"][0],
          found)
    git(project.repo, "rm", "-q", "t/second_test.py")
    git(project.repo, "commit", "-q", "-m", "gone")
    project.gates()
    project.told("ran")
    commit(project.repo, {"all.py": ALL + "print('new version')\n"})
    found = project.gates()
    check("only: a change to a trusted script that starts the tests runs the project's own command",
          "whole" in ran() and "all.py changed" in found["err"], found)
    (project.repo / "a.txt").unlink()
    found = project.gates()
    check("only: a deleted file fails the test that needs it", len(found["failures"]) == 1
          and "t/test_one.py" in found["failures"][0] and "FileNotFoundError" in found["failures"][0], found)
    git(project.repo, "checkout", "-q", "a.txt")
    project.told("ran")

    plain = Project(work / "untrusted", WHOLE + QUEUE + 'select = "only"\n')
    for _ in "abc":
        plain.told("ran")
        found = plain.gates()
    check("only: a script that starts the tests and is not in `trust` keeps the project's own command running, and is named",
          "whole" in plain.told("ran") and "it uses all.py" in found["err"] and "[queue].trust" in found["err"], found)

    old = Project(work / "old", trusting + 'select = "only"\nfull_every_h = 0\n')
    for _ in "abc":
        old.told("ran")
        old.gates()
    check("only: when a full run is due, the project's own command runs whole, although nothing changed",
          sorted(old.told("ran").split()) == ["one", "two", "whole"])

    for key, word in ((None, "not set"), ("", "empty"), ("short", "shorter than 32")):
        (project.logs / "gate-passes.json").unlink(missing_ok=True)  # the gate's own memory, as without [queue]
        found = project.gates(key)
        told = [line for line in found["err"].splitlines() if KEY_NAME in line]
        check(f"no usable key ({word}): one line says so and how to set it", len(told) == 1 and word in told[0]
              and "openssl rand" in told[0] and (not key or key + " " not in told[0].replace("shorter", "")), found["err"])
        check(f"no usable key ({word}): the whole gate runs", found["failures"] == [] and "whole" in project.told("ran")
              and "skipped" not in found["err"], found)

    first = Project(work / "first", trusting + 'select = "first"\n')
    reuse = Project(work / "reuse", trusting + "reuse = true\n")
    for one in (first, reuse):
        one.gates()
        one.gates()
        one.told("ran")
    first.gates()
    check("first: nothing may be left out, so the project's own command runs", "whole" in first.told("ran"))
    reuse.gates()
    check("reuse: exactly the same code is not run again", reuse.told("ran") == "")
    commit(reuse.repo, {"c.txt": "read by no test"})
    reuse.gates()
    check("reuse alone: any other code runs everything", sorted(reuse.told("ran").split()) == ["one", "two", "whole"])


def the_main_branch_decides(work: Path) -> None:
    """[queue] can leave tests out, so the gate goes by it only as the main branch has it."""
    table = QUEUE + 'trust = ["all.py"]\nselect = "only"\n'
    strict, looser = WHOLE + table, WHOLE + table.replace("t/test_*", "t/test_t*")

    def ends(project: Project, what: str, whole: bool) -> None:
        for _ in "abc":
            project.told("ran")
            (project.logs / "gate-passes.json").unlink(missing_ok=True)  # the gate's own memory, as without [queue]
            found = project.gates()
        check(f"[queue] {what}: {'the gate runs whole, and says why' if whole else 'the gate goes by it'}", found["failures"] == []
              and ("whole" in project.told("ran") and "main branch" in found["err"]) == whole, found)

    project = Project(work / "local", strict)
    ends(project, "as committed", False)
    write(project.repo, {".nonslop.toml": looser})
    ends(project, "changed and not committed", True)
    git(project.repo, "checkout", "-q", "-b", "side")
    commit(project.repo, {".nonslop.toml": looser})
    ends(project, "changed on a branch", True)
    commit(project.repo, {".nonslop.toml": strict})
    ends(project, "on a branch that has it as main has", False)

    git(work, "init", "-q", "--bare", "-b", "main", "origin.git")
    git(project.repo, "remote", "add", "origin", str(work / "origin.git"))
    ends(project, "with an origin whose main branch was never fetched", True)
    git(project.repo, "push", "-q", "origin", "main")
    git(project.repo, "fetch", "-q", "origin")
    ends(project, "as origin has it", False)
    git(project.repo, "checkout", "-q", "main")
    commit(project.repo, {".nonslop.toml": looser})
    ends(project, "changed on the local main branch alone", True)
    commit(project.repo, {".nonslop.toml": "[queue\n"})
    git(project.repo, "push", "-q", "origin", "main")
    write(project.repo, {".nonslop.toml": looser})
    ends(project, "with a file on the main branch that cannot be read", True)


def refused(work: Path) -> None:
    for name, table, word in (("a wrong value", QUEUE + 'select = "some"\n', "select"),
                              ("a list for a table", 'queue = ["x"]\n', "queue"),
                              ("an unknown key", QUEUE + 'select = "only"\nselct = 1\n', "selct"),
                              ("no command for a test", '[queue]\ntests = ["t/*.py"]\nselect = "only"\n', "run"),
                              ("the key as a setting", QUEUE + 'select = "only"\nset_env = {NONSLOP_PASS_KEY = "x"}\n',
                               KEY_NAME)):
        text = table + TOML if table.startswith("queue =") else TOML + table
        project = Project(work / name.replace(" ", "-"), text)
        found = project.gates()
        check(f"{name}: fails the gate and names it", len(found["failures"]) == 1 and word in found["failures"][0], found)

    project = Project(work / "nothing", WHOLE + QUEUE.replace("t/test_", "nowhere/") + 'select = "only"\n')
    for _ in "ab":
        project.told("ran")
        found = project.gates()
    check("a pattern that names no test file leaves the project's own command running", found["failures"] == []
          and "whole" in project.told("ran"), found)

    project = Project(work / "expect", TOML + QUEUE + 'select = "only"\n[done.expect]\ntests = "whole gate ran"\n')
    found = project.gates()
    check("a gate with [done.expect] runs whole, and says so", found["failures"] == [] and "runs whole" in found["err"]
          and project.told("ran") == "", found)

    project = Project(work / "other", TOML + QUEUE + 'select = "only"\ngate = "unit"\n')
    found = project.gates()
    check("a gate [queue] does not name runs whole", found["failures"] == [] and project.told("ran") == "", found)

    project = Project(work / "slow", WHOLE + QUEUE + 'trust = ["all.py"]\nselect = "only"\ntimeout_s = 1\n')
    project.gates()
    write(project.repo, {"t/test_one.py": "import time\ntime.sleep(60)\n"})
    found = project.gates()
    check("a test over its time limit fails the gate", len(found["failures"]) == 1 and "time limit" in found["failures"][0],
          found)


def body(work: Path) -> None:
    as_today(work / "today")
    chosen(work / "chosen")
    the_main_branch_decides(work / "main")
    refused(work / "refused")


if __name__ == "__main__":
    sys.exit(run("queue-gates-", body, totals))
